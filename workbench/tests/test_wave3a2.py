"""Focused behavioral tests for Wave 3A-2: shipping, merge queue, repo locks, verify_proofs, and release/deploy hardening."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from workbench.server import git_ops as git_ops_mod
from workbench.server.backends import (
    AgentBackend,
    AgyBackend,
    BackendRegistry,
    TurnResult,
    _pid_is_alive,
)
from workbench.server.db import Database
from workbench.server.git_ops import (
    _DEPLOY_FAILURE_CONCLUSIONS,
    can_skip_post_rebase_verify,
    cleanup_interrupted_git_state,
    commit_wip_if_dirty,
    complete_merge_and_push,
    count_unreleased_commits,
    create_pull_request,
    ensure_release_pr,
    ensure_worktree,
    get_branch_head,
    inspect_deploy_runs,
    inspect_pull_request,
    is_rebase_cleanly_completed,
    is_shared_build_config_path,
    merge_pull_request,
    release_direct_push,
    repo_git_lock,
    start_rebase_onto_target,
    sync_release_back_to_default,
)
from workbench.server.projects import onboard_local_project
from workbench.server.runner import TaskRunner

TIER = "fast"


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@workbench.local"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Workbench Test"], check=True)
    (path / "README.md").write_text("# Demo\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init", "--no-gpg-sign"], check=True, capture_output=True)
    return path


class _BaseFakeBackend(AgentBackend):
    id = "agy"
    label = "Wave3A2 Fake"

    def binary(self) -> str | None:
        return "/usr/bin/true"

    def status(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": True,
            "version": "1.0",
            "auth_detail": "ok",
            "binary": "/usr/bin/true",
            "models": [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}],
        }

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}]


class Wave3A2HardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-w3a2-"))
        self.data_dir = self.tmp / "data"
        self.db = Database(self.data_dir / "workbench.db")
        self.backends = BackendRegistry()
        self.runner = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        self.runner._recovery_backoff_seconds = 0.01

    def tearDown(self) -> None:
        self.runner.shutdown()
        self.db.close()

    # ------------------------------------------------------------------
    # Part 1: Merge Queue Livelock, Cross-Process Repo Lock, Shell Watchdog & Control-Plane Pool
    # ------------------------------------------------------------------

    def test_pessimistic_merge_lock_on_final_land_attempt_guarantees_progress(self) -> None:
        """On final land attempt (4/4), merge_lock is held BEFORE start_rebase_onto_target through push so busy repos never livelock."""
        repo = _init_repo(self.tmp / "pessimistic-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="pess-demo", verify_cmd="", ship_mode="auto_merge")
        task = self.db.create_task(project_id=proj["id"], title="Starved task", prompt="add file")
        wt, br, base = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=task["id"],
            title=task["title"],
            default_branch="main",
        )
        self.db.update_task(task["id"], {"worktree_path": str(wt), "branch": br, "base_commit": base})
        (wt / "feature.txt").write_text("my feature\n")
        subprocess.run(["git", "-C", str(wt), "add", "feature.txt"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "feature", "--no-gpg-sign"], check=True, capture_output=True)

        orig_start = start_rebase_onto_target
        lock_states: list[bool] = []
        attempt_counter = {"n": 0}

        def _advancing_start_rebase(**kwargs: Any) -> dict[str, Any]:
            attempt_counter["n"] += 1
            lk = self.runner._merge_lock_for(proj["id"])
            # Check if merge_lock is ALREADY held when start_rebase_onto_target begins
            acquired = lk.acquire(blocking=False)
            if acquired:
                lk.release()
            lock_states.append(not acquired)
            rb = orig_start(**kwargs)
            # On optimistic attempts 1..3, simulate a sibling advancing main right after rebase (outside merge_lock!)
            if attempt_counter["n"] < 4:
                (repo / f"sibling_{attempt_counter['n']}.txt").write_text("moved\n")
                subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "commit", "-m", f"sibling {attempt_counter['n']}", "--no-gpg-sign"],
                    check=True,
                    capture_output=True,
                )
            return rb

        with mock.patch("workbench.server.shipping.start_rebase_onto_target", side_effect=_advancing_start_rebase):
            res = self.runner.ship_task_sync(task["id"], push=False, run_deploy=False)

        self.assertTrue(res.get("ok"), res)
        self.assertEqual(lock_states, [False, False, False, True], "Attempts 1..3 optimistic; attempt 4 MUST hold merge_lock")
        self.assertEqual(self.db.get_task(task["id"])["status"], "shipped")
        self.assertTrue((repo / "feature.txt").is_file())

    def test_cross_process_repo_git_lock_and_fetch_failure_guards(self) -> None:
        """repo_git_lock coordinates across processes via fcntl.flock, is reentrant per thread, and failed git fetch never reads stale refs."""
        repo = _init_repo(self.tmp / "lock-repo")
        lock_file = repo / ".git" / "wb-repo.lock"
        acquired_flag = self.tmp / "child_locked"
        released_flag = self.tmp / "child_released"

        # 1. Cross-process exclusion
        child_code = (
            "import fcntl, pathlib, time\n"
            f"fh = open({str(lock_file)!r}, 'a+')\n"
            "fcntl.flock(fh.fileno(), fcntl.LOCK_EX)\n"
            f"pathlib.Path({str(acquired_flag)!r}).write_text('1')\n"
            "time.sleep(0.35)\n"
            f"pathlib.Path({str(released_flag)!r}).write_text(str(time.monotonic()))\n"
            "fcntl.flock(fh.fileno(), fcntl.LOCK_UN)\n"
            "fh.close()\n"
        )
        p = subprocess.Popen([sys.executable, "-c", child_code])
        try:
            deadline = time.monotonic() + 5.0
            while not acquired_flag.is_file() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(acquired_flag.is_file())
            t0 = time.monotonic()
            with repo_git_lock(repo):
                # Reentrant same-thread acquisition must NOT deadlock!
                with repo_git_lock(repo):
                    elapsed = time.monotonic() - t0
                    self.assertTrue(released_flag.is_file(), "Parent must wait until child process unlocks wb-repo.lock")
                    self.assertGreaterEqual(elapsed, 0.25)
        finally:
            p.wait(timeout=5.0)

        # 2. Failed git fetch must NOT silently read stale origin/* refs
        bad_origin = self.tmp / "nonexistent-origin.git"
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(bad_origin)], check=True)
        head_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main", head_sha], check=True)

        self.assertEqual(get_branch_head(repo, "main", fetch=True), "", "Failed fetch must return empty instead of stale origin/main")
        self.assertEqual(count_unreleased_commits(repo, "dev", "main"), (None, []))
        r_push = release_direct_push(repo, "main", "prod")
        self.assertFalse(r_push["ok"])
        self.assertIn("fetch", r_push["error"].lower())
        r_sync = sync_release_back_to_default(repo, "dev", "main")
        self.assertFalse(r_sync["ok"])
        self.assertIn("fetch", r_sync["error"].lower())

        wt, _br, _base = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id="proj_lock",
            task_id="task_fetch_fail",
            title="fetch fail",
            default_branch="main",
        )
        rb = start_rebase_onto_target(repo=repo, wt_dir=wt, default_branch="main", title="fetch fail")
        self.assertFalse(rb["ok"])
        self.assertIn("fetch", rb["error"].lower())

    def test_run_shell_step_eof_watchdog_reaps_detached_grandchild(self) -> None:
        """_run_shell_step kills SIGTERM-ignoring grandchildren and never deadlocks even on a detached (setsid) grandchild holding stdout."""
        # Case A: SIGTERM-ignoring grandchild in same PGID -> killed after EOF grace
        gc_pid_file = self.tmp / "shell_gc.pid"
        cmd = (
            f"{sys.executable} -c "
            "\"import pathlib, subprocess, sys; "
            "gc = 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'; "
            "p = subprocess.Popen([sys.executable, '-c', gc]); "
            f"pathlib.Path({str(gc_pid_file)!r}).write_text(str(p.pid)); "
            "print('SHELL_LEADER_OK', flush=True)\""
        )
        t0 = time.monotonic()
        ok, out, rc = self.runner._run_shell_step(
            "t-eof",
            "p-eof",
            self.tmp,
            cmd,
            "verify",
            threading.Event(),
            {},
            timeout_seconds=15,
            eof_grace_seconds=0.3,
        )
        dur = time.monotonic() - t0
        self.assertTrue(ok, f"Expected ok=True, rc={rc}, out={out}")
        self.assertEqual(rc, 0)
        self.assertIn("SHELL_LEADER_OK", out)
        self.assertLess(dur, 6.0)
        gc_pid = int(gc_pid_file.read_text().strip())
        time.sleep(0.15)
        self.assertFalse(_pid_is_alive(gc_pid), f"SIGTERM-ignoring grandchild {gc_pid} must be SIGKILLed")

        # Case B: Detached (start_new_session=True) grandchild holding stdout open -> does NOT deadlock _run_shell_step!
        det_pid_file = self.tmp / "shell_det_gc.pid"
        cmd_det = (
            f"{sys.executable} -c "
            "\"import pathlib, subprocess, sys; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True); "
            f"pathlib.Path({str(det_pid_file)!r}).write_text(str(p.pid)); "
            "print('DETACHED_LEADER_OK', flush=True)\""
        )
        t1 = time.monotonic()
        try:
            ok2, out2, rc2 = self.runner._run_shell_step(
                "t-eof-det",
                "p-eof",
                self.tmp,
                cmd_det,
                "verify",
                threading.Event(),
                {},
                timeout_seconds=15,
                eof_grace_seconds=0.3,
            )
            self.assertTrue(ok2, f"Expected ok2=True, rc={rc2}, out={out2}")
            self.assertIn("DETACHED_LEADER_OK", out2)
            self.assertLess(time.monotonic() - t1, 5.0, "Detached grandchild holding stdout must not deadlock _run_shell_step")
        finally:
            if det_pid_file.is_file():
                try:
                    import signal as _signal
                    os.kill(int(det_pid_file.read_text().strip()), _signal.SIGKILL)
                except Exception:
                    pass

    def test_ops_pool_isolated_from_task_pool_and_reserves_release_busy(self) -> None:
        """Control-plane work runs on dedicated _ops_pool (not _pool), and poll_releases_once reserves _release_busy before submit."""
        self.assertIsNot(self.runner._ops_pool, self.runner._pool)
        self.assertEqual(self.runner._ops_pool._max_workers, 8)

        repo = _init_repo(self.tmp / "ops-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "a.txt").write_text("1\n")
        subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "v1", "--no-gpg-sign"], check=True, capture_output=True)

        proj = onboard_local_project(self.db, path=str(repo), name="ops-demo", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(proj["id"], {"release_branch": "main", "release_mode": "auto"})
        self.runner._release_debounce_seconds = 0.0

        entered = threading.Event()
        release_go = threading.Event()
        call_threads: list[str] = []

        def _slow_release(pid: str) -> dict[str, Any]:
            call_threads.append(threading.current_thread().name)
            entered.set()
            release_go.wait(timeout=5.0)
            return {"ok": True}

        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["v1"])),
            mock.patch.object(git_ops_mod, "inspect_branch_checks", return_value={"ok": True, "state": "success"}),
            mock.patch.object(self.runner, "trigger_release_sync", side_effect=_slow_release),
        ):
            self.runner.poll_releases_once()
            # Immediately calling poll_releases_once again MUST see pid in _release_busy and NOT double-submit!
            self.assertIn(proj["id"], self.runner._release_busy)
            self.runner.poll_releases_once()
            self.assertTrue(entered.wait(timeout=3.0))
            release_go.set()

        # Wait for worker finally to clear _release_busy
        deadline = time.monotonic() + 3.0
        while proj["id"] in self.runner._release_busy and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(call_threads), 1, "Reserved _release_busy must prevent duplicate release submission")
        self.assertTrue(call_threads[0].startswith("wb-ops"), f"Expected _ops_pool thread, got {call_threads[0]}")

    # ------------------------------------------------------------------
    # Part 2: verify_proofs, devenv quoting, rebase/commit safety & shipping fixes
    # ------------------------------------------------------------------

    def test_verify_proofs_rejects_poisoned_events_and_agy_preserves_tail(self) -> None:
        """_tool_event_passed_verify_cmd requires explicit success signal, exact cmd, matching Cwd; agy keeps head+tail >4000 chars."""
        wt = self.tmp / "wt-proof"
        wt.mkdir()
        other = self.tmp / "other-dir"
        other.mkdir()
        vcmd = "just test-touched"

        # 1. Missing positive success signal (no exit_code, no zero footer, no is_error=False) -> REJECTED
        self.assertFalse(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "parameters": {"CommandLine": vcmd}, "output": "some output without exit code", "error": None},
                vcmd,
                wt_dir=wt,
            )
        )
        # 2. Arbitrary cd / fallback prefix -> REJECTED
        self.assertFalse(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "parameters": {"CommandLine": f"cd /tmp && {vcmd}"}, "exit_code": 0, "error": None},
                vcmd,
                wt_dir=wt,
            )
        )
        self.assertFalse(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "parameters": {"CommandLine": f"false || true && {vcmd}"}, "exit_code": 0, "error": None},
                vcmd,
                wt_dir=wt,
            )
        )
        # 3. Mismatched Cwd -> REJECTED; matching Cwd -> ACCEPTED
        self.assertFalse(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "name": "run_command", "parameters": {"CommandLine": vcmd, "Cwd": str(other)}, "exit_code": 0, "error": None},
                vcmd,
                wt_dir=wt,
            )
        )
        self.assertTrue(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "name": "run_command", "parameters": {"CommandLine": vcmd, "Cwd": str(wt)}, "exit_code": 0, "error": None},
                vcmd,
                wt_dir=wt,
            )
        )
        # 4. Non-zero exit footer in output overrides even missing error -> REJECTED
        self.assertFalse(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "name": "run_command", "parameters": {"CommandLine": vcmd}, "output": "ok\nCommand exited with code 1", "is_error": False, "error": None},
                vcmd,
                wt_dir=wt,
            )
        )
        # 5. devenv shell -- /bin/sh -lc '<verify_cmd>' -> ACCEPTED
        self.assertTrue(
            self.runner._tool_event_passed_verify_cmd(
                {
                    "state": "DONE",
                    "name": "run_command",
                    "parameters": {"CommandLine": f"devenv shell -- /bin/sh -lc '{vcmd}'"},
                    "output": "Command exited with code 0",
                    "error": None,
                },
                vcmd,
                wt_dir=wt,
            )
        )

        # 6. AgyBackend preserves tail of >4000-char tool output so trailing "Command exited with code 1" is never chopped off!
        fake_agy = self.tmp / "fake_agy_tail.py"
        long_output = ("LOG_LINE_PADDING_" * 400) + "\nCommand exited with code 1"
        tool_ev_json = json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "run_command",
                    "tool_info": {"parameters": {"CommandLine": vcmd}, "output": long_output, "error": None},
                },
            }
        )
        result_ev_json = json.dumps(
            {"event": "result", "result": {"conversation_id": "c1", "status": "SUCCESS", "response": "done"}}
        )
        fake_agy.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "_ = sys.stdin.readline()\n"
            f"print({tool_ev_json!r}, flush=True)\n"
            f"print({result_ev_json!r}, flush=True)\n"
        )
        fake_agy.chmod(0o755)
        agy = AgyBackend()
        agy.binary = lambda: str(fake_agy)  # type: ignore[method-assign]
        captured_evs: list[dict[str, Any]] = []
        agy.run_turn(cwd=self.tmp, prompt="run", on_event=captured_evs.append)
        tool_evs = [e for e in captured_evs if e.get("type") == "tool"]
        self.assertEqual(len(tool_evs), 1)
        self.assertIn("Command exited with code 1", tool_evs[0]["output"])
        self.assertFalse(self.runner._tool_event_passed_verify_cmd(tool_evs[0], vcmd, wt_dir=wt))

    def test_devenv_quoting_autofix_fail_fast_and_no_artifact_commit(self) -> None:
        """Compound verify_cmd auto-wraps inside `devenv shell -- /bin/sh -lc '...'`; failed fix stops retrying; untracked verify artifacts stay uncommitted."""
        repo = _init_repo(self.tmp / "verify-quirks")
        (repo / "devenv.nix").write_text("{}\n")
        subprocess.run(["git", "-C", str(repo), "add", "devenv.nix"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "add devenv", "--no-gpg-sign"], check=True, capture_output=True)
        proj = onboard_local_project(self.db, path=str(repo), name="v-quirks", verify_cmd="", ship_mode="manual")

        # 1. devenv shell quoting for compound `a && b`
        t1 = self.db.create_task(project_id=proj["id"], title="Devenv quote", prompt="p")
        wt1, br1, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t1["id"], title=t1["title"], default_branch="main"
        )
        seen_cmds: list[str] = []

        def _fake_shell(_tid: str, _pid: str, _cwd: Path, cmd: str, *_a: Any, **_kw: Any) -> tuple[bool, str, int]:
            seen_cmds.append(cmd)
            if len(seen_cmds) == 1:
                return False, "sh: foo: command not found", 127
            return True, "ok", 0

        with mock.patch.object(self.runner, "_run_shell_step", side_effect=_fake_shell):
            ok, err, _ = self.runner._verify_worktree_with_autofix(
                task_id=t1["id"],
                project=proj,
                task=t1,
                wt_dir=wt1,
                verify_cmd="foo --flag && bar --check",
                cancel_ev=threading.Event(),
                proc_holder={},
            )
        self.assertTrue(ok, err)
        self.assertEqual(len(seen_cmds), 2)
        self.assertEqual(seen_cmds[1], "devenv shell -- /bin/sh -lc 'foo --flag && bar --check'")

        # 2. Failed fix turn (fix_res.ok == False) stops immediately without re-running broken verify_cmd
        t2 = self.db.create_task(project_id=proj["id"], title="Fail fast", prompt="p")
        wt2, _br2, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t2["id"], title=t2["title"], default_branch="main"
        )
        shell_runs = {"n": 0}

        class BrokenFixBackend(_BaseFakeBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                return TurnResult(ok=False, error="auth expired", exit_code=1)

        self.backends._map["agy"] = BrokenFixBackend()
        with mock.patch.object(
            self.runner,
            "_run_shell_step",
            side_effect=lambda *a, **kw: (shell_runs.__setitem__("n", shell_runs["n"] + 1) or (False, "test failed", 1)),
        ):
            ok2, err2, _ = self.runner._verify_worktree_with_autofix(
                task_id=t2["id"],
                project=proj,
                task=t2,
                wt_dir=wt2,
                verify_cmd="pytest",
                cancel_ev=threading.Event(),
                proc_holder={},
                max_fix_attempts=2,
            )
        self.assertFalse(ok2)
        self.assertIn("auto-fix failed", err2)
        self.assertEqual(shell_runs["n"], 1, "Must NOT re-run verify_cmd after fix_res.ok == False")

        # 3. Untracked test/build artifact created by verify_cmd is NOT committed after verify passes
        t3 = self.db.create_task(project_id=proj["id"], title="No artifact commit", prompt="p")
        wt3, _br3, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t3["id"], title=t3["title"], default_branch="main"
        )
        head_before = subprocess.run(["git", "-C", str(wt3), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        ok3, err3, _ = self.runner._verify_worktree_with_autofix(
            task_id=t3["id"],
            project=proj,
            task=t3,
            wt_dir=wt3,
            verify_cmd="echo artifact > coverage.xml",
            cancel_ev=threading.Event(),
            proc_holder={},
        )
        self.assertTrue(ok3, err3)
        head_after = subprocess.run(["git", "-C", str(wt3), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(head_before, head_after, "Untracked artifact from verify_cmd must NOT be committed")
        tracked = subprocess.run(["git", "-C", str(wt3), "ls-files", "coverage.xml"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(tracked, "")

    def test_conflict_validation_commit_wip_and_detached_head_complete_merge(self) -> None:
        """is_rebase_cleanly_completed scans target_ref..HEAD; ship rejects aborted rebase even if ok=True; commit_wip uses --no-verify; complete_merge pushes HEAD."""
        repo = _init_repo(self.tmp / "conflict-val-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="conf-val", verify_cmd="", ship_mode="auto_merge")

        # 1. Conflict markers in a non-stop-1 file committed in target_ref..HEAD must fail is_rebase_cleanly_completed
        wt, br, base = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id="t-conf1", title="conf", default_branch="main"
        )
        (wt / "other.txt").write_text("<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n")
        subprocess.run(["git", "-C", str(wt), "add", "other.txt"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "bad merge", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertFalse(is_rebase_cleanly_completed(wt, "main", conflict_files=["README.md"]))

        # 2. Ship rejects conflict agent that ran `git rebase --abort` even when returning res_fix.ok=True
        (repo / "README.md").write_text("# Upstream change\n")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "upstream", "--no-gpg-sign"], check=True, capture_output=True)

        t_ab = self.db.create_task(project_id=proj["id"], title="Aborting agent", prompt="p")
        wt_ab, br_ab, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_ab["id"], title="ab", default_branch="main"
        )
        # Rewind wt_ab to base and make conflicting edit
        subprocess.run(["git", "-C", str(wt_ab), "reset", "--hard", base], check=True, capture_output=True)
        (wt_ab / "README.md").write_text("# Branch conflict\n")
        subprocess.run(["git", "-C", str(wt_ab), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(wt_ab), "commit", "-m", "conflict", "--no-gpg-sign"], check=True, capture_output=True)
        self.db.update_task(t_ab["id"], {"worktree_path": str(wt_ab), "branch": br_ab, "base_commit": base})

        class AbortingAgent(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, **kwargs: Any) -> TurnResult:
                subprocess.run(["git", "-C", str(cwd), "rebase", "--abort"], check=True, capture_output=True)
                return TurnResult(ok=True, text="Done!")

        self.backends._map["agy"] = AbortingAgent()
        res_ab = self.runner.ship_task_sync(t_ab["id"], push=False, run_deploy=False)
        self.assertFalse(res_ab["ok"], "Agent running git rebase --abort with ok=True MUST be rejected")
        self.assertEqual(self.db.get_task(t_ab["id"])["status"], "ready")

        # 3. commit_wip_if_dirty passes --no-verify (ignores failing pre-commit hook) and handles missing user.name/email
        hook_repo = _init_repo(self.tmp / "hook-repo")
        hooks_dir = hook_repo / ".git" / "hooks"
        pre_commit = hooks_dir / "pre-commit"
        pre_commit.write_text("#!/bin/sh\necho blocked >&2\nexit 1\n")
        pre_commit.chmod(0o755)
        subprocess.run(["git", "-C", str(hook_repo), "config", "--unset", "user.name"], check=False)
        subprocess.run(["git", "-C", str(hook_repo), "config", "--unset", "user.email"], check=False)
        (hook_repo / "wip.txt").write_text("saved\n")
        # Clear global git identity via GIT_CONFIG_NOSYSTEM + HOME override? Just test commit_wip_if_dirty directly:
        new_sha = commit_wip_if_dirty(hook_repo, "WIP save")
        self.assertTrue(new_sha)
        self.assertEqual(
            subprocess.run(["git", "-C", str(hook_repo), "status", "--porcelain"], capture_output=True, text=True).stdout.strip(),
            "",
            "commit_wip_if_dirty must commit cleanly past failing pre-commit hook",
        )

        # 4. complete_merge_and_push rejects non-descendant HEAD, and pushes/merges detached HEAD (not stale branch)
        bare = self.tmp / "bare.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
        r_det = _init_repo(self.tmp / "detached-repo")
        subprocess.run(["git", "-C", str(r_det), "remote", "add", "origin", str(bare)], check=True)
        subprocess.run(["git", "-C", str(r_det), "push", "-u", "origin", "main"], check=True, capture_output=True)
        wt_det, br_det, _ = ensure_worktree(
            repo=r_det, worktrees_root=self.runner.worktrees_root, project_id="p_det", task_id="t_det", title="det", default_branch="main"
        )
        # Detach HEAD in wt_det and commit a new file so HEAD != br_det!
        subprocess.run(["git", "-C", str(wt_det), "checkout", "--detach", "HEAD"], check=True, capture_output=True)
        (wt_det / "detached_fix.txt").write_text("from detached HEAD\n")
        subprocess.run(["git", "-C", str(wt_det), "add", "detached_fix.txt"], check=True)
        subprocess.run(["git", "-C", str(wt_det), "commit", "-m", "detached commit", "--no-gpg-sign"], check=True, capture_output=True)
        det_head = subprocess.run(["git", "-C", str(wt_det), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        br_head = subprocess.run(["git", "-C", str(wt_det), "rev-parse", br_det], check=True, capture_output=True, text=True).stdout.strip()
        self.assertNotEqual(det_head, br_head)

        res_push = complete_merge_and_push(
            repo=r_det,
            wt_dir=wt_det,
            branch=br_det,
            default_branch="main",
            target_ref="origin/main",
            has_origin=True,
            push=True,
        )
        self.assertTrue(res_push["ok"], res_push)
        self.assertEqual(res_push["head"], det_head)
        remote_head = subprocess.run(["git", "-C", str(bare), "rev-parse", "refs/heads/main"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(remote_head, det_head, "Must push HEAD:refs/heads/main, not stale branch ref")

        # Non-descendant HEAD rejected by complete_merge_and_push
        (r_det / "ahead.txt").write_text("ahead\n")
        subprocess.run(["git", "-C", str(r_det), "add", "ahead.txt"], check=True)
        subprocess.run(["git", "-C", str(r_det), "commit", "-m", "ahead", "--no-gpg-sign"], check=True, capture_output=True)
        bad_res = complete_merge_and_push(
            repo=r_det, wt_dir=wt_det, branch=br_det, default_branch="main", target_ref="main", has_origin=False, push=False
        )
        self.assertFalse(bad_res["ok"])
        self.assertIn("descend", bad_res["error"].lower())

    def test_can_skip_post_rebase_verify_fails_closed_and_expanded_shared_configs(self) -> None:
        """Failed diff --name-only sets merge_base_known=False (fail closed); expanded build configs prevent skip."""
        for cfg in (
            "pyproject.toml",
            "Cargo.toml",
            "go.mod",
            "justfile",
            "tsconfig.json",
            "package-lock.json",
            "yarn.lock",
            "build/Common.props",
            "build/Custom.targets",
        ):
            self.assertTrue(is_shared_build_config_path(cfg), f"Expected shared build config: {cfg}")
            skip, reason = can_skip_post_rebase_verify(
                had_conflicts=False, merge_base_known=True, branch_files=[cfg], upstream_files=["src/other.py"]
            )
            self.assertFalse(skip)
            self.assertEqual(reason, "shared_build_config")

        repo = _init_repo(self.tmp / "failclosed-repo")
        wt, _br, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id="p_fc", task_id="t_fc", title="fc", default_branch="main"
        )
        orig_git = git_ops_mod._git

        def _failing_diff(r: Path, *args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
            if len(args) >= 2 and args[0] == "diff" and args[1] == "--name-only":
                return subprocess.CompletedProcess(["git"], 128, stdout="", stderr="fatal: bad object")
            return orig_git(r, *args, **kw)

        with mock.patch.object(git_ops_mod, "_git", side_effect=_failing_diff):
            rb = start_rebase_onto_target(repo=repo, wt_dir=wt, default_branch="main", title="fc")
        self.assertTrue(rb["ok"])
        self.assertFalse(rb["merge_base_known"], "Failed git diff --name-only must fail closed with merge_base_known=False")

    def test_shipping_cancel_sync_cleanup_abort_post_merge_stage4_pr_and_persisted_ci_heal(self) -> None:
        """Covers start_ship_async sync cancel, stopped guard, cleanup abort failure, post-merge lock/cancel, Stage 4 pr_url, and persisted CI heal."""
        repo = _init_repo(self.tmp / "ship-misc-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="ship-misc", verify_cmd="", ship_mode="auto_merge")

        # 1. ship_task_sync refuses to overwrite stopped/failed/shipped status
        t_stop = self.db.create_task(project_id=proj["id"], title="Already stopped", prompt="p")
        wt_s, br_s, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_stop["id"], title="s", default_branch="main"
        )
        self.db.update_task(t_stop["id"], {"status": "stopped", "worktree_path": str(wt_s), "branch": br_s})
        res_stop = self.runner.ship_task_sync(t_stop["id"], push=False, run_deploy=False)
        self.assertFalse(res_stop["ok"])
        self.assertEqual(self.db.get_task(t_stop["id"])["status"], "stopped")

        # 2. start_ship_async registers self._cancels[task_id] synchronously AND reverts status to ready on early failure
        t_early = self.db.create_task(project_id=proj["id"], title="Early fail ship", prompt="p")
        wt_e, br_e, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_early["id"], title="e", default_branch="main"
        )
        self.db.update_task(t_early["id"], {"status": "ready", "worktree_path": str(wt_e), "branch": br_e})
        with mock.patch.object(self.runner, "ship_task_sync", return_value={"ok": False, "error": "worktree disappeared"}):
            r_async = self.runner.start_ship_async(t_early["id"], push=False, run_deploy=False)
            self.assertTrue(r_async["ok"])
            # Poll briefly until _bg_ship finishes and reverts shipping -> ready
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and self.db.get_task(t_early["id"])["status"] == "shipping":
                time.sleep(0.02)
        self.assertEqual(self.db.get_task(t_early["id"])["status"], "ready")
        self.assertIn("worktree disappeared", self.db.get_task(t_early["id"])["error"])

        # 3. _merge_green_pr tracks _shipping_active and restores watching_ci on unexpected exception
        t_mg = self.db.create_task(project_id=proj["id"], title="Green PR exc", prompt="p")
        self.db.update_task(t_mg["id"], {"status": "watching_ci", "pr_url": "https://github.com/o/r/pull/9"})
        saw_shipping_active = {"v": False}

        def _boom_merge(_cwd: Path, _ref: str) -> dict[str, Any]:
            saw_shipping_active["v"] = t_mg["id"] in self.runner._shipping_active
            raise RuntimeError("gh exploded")

        with (
            mock.patch.object(
                git_ops_mod,
                "inspect_pull_request",
                return_value={"ok": True, "state": "OPEN", "merge_state": "CLEAN", "checks_pending": [], "checks_failed": []},
            ),
            mock.patch.object(git_ops_mod, "merge_pull_request", side_effect=_boom_merge),
        ):
            self.runner._merge_green_pr(t_mg["id"], proj, "https://github.com/o/r/pull/9")
        self.assertTrue(saw_shipping_active["v"], "_merge_green_pr must add task_id to _shipping_active")
        self.assertNotIn(t_mg["id"], self.runner._shipping_active)
        self.assertEqual(self.db.get_task(t_mg["id"])["status"], "watching_ci")

        # 4. cleanup_interrupted_git_state fails cleanly without deleting rebase-merge if git rebase --abort fails,
        #    and resume_interrupted marks task ready instead of blindly shipping!
        t_rb = self.db.create_task(project_id=proj["id"], title="Bad rebase abort", prompt="p")
        wt_rb, br_rb, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_rb["id"], title="rb", default_branch="main"
        )
        gdir_r = subprocess.run(["git", "-C", str(wt_rb), "rev-parse", "--git-dir"], check=True, capture_output=True, text=True)
        gdir = Path(gdir_r.stdout.strip())
        if not gdir.is_absolute():
            gdir = (wt_rb / gdir).resolve()
        (gdir / "rebase-merge").mkdir(exist_ok=True)
        self.db.update_task(t_rb["id"], {"status": "shipping", "worktree_path": str(wt_rb), "branch": br_rb})

        orig_git = git_ops_mod._git

        def _fail_abort(r: Path, *args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
            if args == ("rebase", "--abort"):
                return subprocess.CompletedProcess(["git"], 1, stdout="", stderr="cannot abort")
            return orig_git(r, *args, **kw)

        with mock.patch.object(git_ops_mod, "_git", side_effect=_fail_abort):
            res_cl = cleanup_interrupted_git_state(wt_rb)
            self.assertFalse(res_cl["ok"])
            self.assertTrue((gdir / "rebase-merge").exists(), "Must NOT delete rebase-merge on failed rebase --abort")
            self.runner.resume_interrupted()
        t_rb_after = self.db.get_task(t_rb["id"])
        assert t_rb_after is not None
        self.assertEqual(t_rb_after["status"], "ready")
        self.assertIn("could not be aborted cleanly", t_rb_after["error"].lower())

        # 5. _run_post_merge_if_needed passes cancel_event & proc_holder
        t_pm = self.db.create_task(project_id=proj["id"], title="Post merge", prompt="p")
        self.db.add_message(t_pm["id"], "assistant", 'Done.\n```post_merge\n{"instructions": "Run smoke check"}\n```', project_id=proj["id"])
        seen_pm_kwargs: dict[str, Any] = {}

        class PostMergeBackend(_BaseFakeBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                seen_pm_kwargs.update(kwargs)
                return TurnResult(ok=True, text="Smoke ok")

        self.backends._map["agy"] = PostMergeBackend()
        self.runner._run_post_merge_if_needed(t_pm["id"], proj, repo)
        self.assertIsInstance(seen_pm_kwargs.get("cancel_event"), threading.Event)
        self.assertIsInstance(seen_pm_kwargs.get("proc_holder"), dict)

        # 6. Stage 4 routes directly to _enter_auto_pr_mode when task.pr_url is already set
        t_pr = self.db.create_task(project_id=proj["id"], title="Existing PR", prompt="fix ci")
        self.db.update_task(t_pr["id"], {"pr_url": "https://github.com/o/r/pull/77"})

        class EditBackend(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, json_schema: Any = None, **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(ok=True, structured={"headline": "Fixed.", "what_changed": ["Fixed."], "why_it_matters": "Ok.", "status_note": "Ok."})
                (cwd / "ci_fix.txt").write_text("fixed\n")
                subprocess.run(["git", "-C", str(cwd), "add", "ci_fix.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "fix ci", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, text="Fixed CI.")

        self.backends._map["agy"] = EditBackend()
        with (
            mock.patch.object(self.runner, "_enter_auto_pr_mode", return_value={"ok": True}) as mock_pr_mode,
            mock.patch.object(self.runner, "ship_task_sync") as mock_ship,
        ):
            self.runner._execute_pipeline(t_pr["id"], threading.Event(), {}, True, "")
            mock_pr_mode.assert_called_once()
            mock_ship.assert_not_called()

        # 7. Per-task CI fix/rebase counters persist across TaskRunner restarts in SQLite settings
        t_ci = self.db.create_task(project_id=proj["id"], title="Persisted CI", prompt="p")
        self.db.update_task(t_ci["id"], {"status": "watching_ci", "pr_url": "https://github.com/o/r/pull/88", "head_commit": "h1"})
        self.runner._save_ci_heal(t_ci["id"], {"fix_attempts": 3, "rebase_attempts": 5, "handled_head": "h0"})

        runner2 = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        try:
            with mock.patch.object(
                git_ops_mod,
                "inspect_pull_request",
                return_value={
                    "ok": True,
                    "state": "OPEN",
                    "merge_state": "BLOCKED",
                    "checks_pending": [],
                    "checks_failed": [{"name": "Tests", "run_id": "1"}],
                    "summary": "CI failed: Tests",
                },
            ):
                runner2.poll_ci_once()
            t_ci_after = self.db.get_task(t_ci["id"])
            assert t_ci_after is not None
            self.assertEqual(t_ci_after["status"], "ready", "Persisted 3-attempt CI cap must survive restart")
            self.assertIn("3 auto-fix attempts", t_ci_after["error"])
        finally:
            runner2.shutdown()

    # ------------------------------------------------------------------
    # Part 3: Automated Release, Deploy Tracking & gh Timeout Hardening
    # ------------------------------------------------------------------

    def test_gh_timeout_and_oserror_hardening_plus_poll_isolation(self) -> None:
        """All gh wrappers catch TimeoutExpired/OSError; poll_ci_once & poll_releases_once isolate per-item failures."""
        repo = _init_repo(self.tmp / "gh-err-repo")
        wt, br, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id="p_gh", task_id="t_gh", title="gh", default_branch="main"
        )
        for exc in (subprocess.TimeoutExpired(["gh"], 30), OSError("gh exec failed")):
            with (
                mock.patch.object(git_ops_mod.shutil, "which", return_value="/usr/bin/gh"),
                mock.patch.object(git_ops_mod.subprocess, "run", side_effect=exc),
            ):
                self.assertFalse(inspect_pull_request(repo, "1")["ok"])
                self.assertFalse(merge_pull_request(repo, "1")["ok"])
                self.assertFalse(ensure_release_pr(repo=repo, default_branch="dev", release_branch="main", title="t", body="b")["ok"])
            # For create_pull_request, mock _git push succeeding and gh timing out
            with (
                mock.patch.object(git_ops_mod, "_git", return_value=subprocess.CompletedProcess(["git"], 0, stdout="", stderr="")),
                mock.patch.object(git_ops_mod.shutil, "which", return_value="/usr/bin/gh"),
                mock.patch.object(git_ops_mod.subprocess, "run", side_effect=exc),
            ):
                self.assertFalse(
                    create_pull_request(repo=repo, wt_dir=wt, branch=br, default_branch="main", title="t", body="b")["ok"]
                )

        # poll_ci_once isolates an exploding task so task #2 still runs
        proj = onboard_local_project(self.db, path=str(repo), name="iso-proj", verify_cmd="", ship_mode="auto_pr")
        t1 = self.db.create_task(project_id=proj["id"], title="Exploding PR", prompt="1")
        t2 = self.db.create_task(project_id=proj["id"], title="Healthy PR", prompt="2")
        self.db.update_task(t1["id"], {"status": "watching_ci", "pr_url": "https://github.com/o/r/pull/1"})
        self.db.update_task(t2["id"], {"status": "watching_ci", "pr_url": "https://github.com/o/r/pull/2"})

        def _inspect_iso(_cwd: Path, ref: str) -> dict[str, Any]:
            if ref.endswith("/1"):
                raise RuntimeError("boom on PR 1")
            return {"ok": True, "state": "CLOSED"}

        with mock.patch.object(git_ops_mod, "inspect_pull_request", side_effect=_inspect_iso):
            self.runner.poll_ci_once()
        self.assertEqual(self.db.get_task(t2["id"])["status"], "stopped", "Task 2 must still be processed after Task 1 throws")

    def test_deploy_tracking_all_success_timeout_and_direct_push(self) -> None:
        """inspect_deploy_runs requires ALL matched workflows to pass & fails on timed_out; _poll_branch_deploying enforces 45m timeout; direct push enters deploying."""
        self.assertIn("timed_out", _DEPLOY_FAILURE_CONCLUSIONS)

        def _runs(payload: list[dict[str, Any]]) -> dict[str, Any]:
            with (
                mock.patch.object(git_ops_mod, "detect_repo_slug", return_value="org/repo"),
                mock.patch.object(git_ops_mod.shutil, "which", return_value="/usr/bin/gh"),
                mock.patch.object(
                    git_ops_mod.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(payload), stderr=""),
                ),
            ):
                return inspect_deploy_runs(self.tmp, "main", "a" * 40)

        # Partial success + cancelled -> must report "cancelled" (never "success" or "none")
        r_partial = _runs([
            {"databaseId": 1, "workflowName": "Deploy API", "status": "completed", "conclusion": "success", "url": "u1"},
            {"databaseId": 2, "workflowName": "Deploy Web", "status": "completed", "conclusion": "cancelled", "url": "u2"},
        ])
        self.assertEqual(r_partial["state"], "cancelled")

        # All success / skipped / neutral -> "success"
        r_all_ok = _runs([
            {"databaseId": 3, "workflowName": "Deploy API", "status": "completed", "conclusion": "success", "url": "u3"},
            {"databaseId": 4, "workflowName": "Deploy Docs", "status": "completed", "conclusion": "skipped", "url": "u4"},
        ])
        self.assertEqual(r_all_ok["state"], "success")

        # Deploy timeout (45m) in _poll_branch_deploying transitions to needs_attention
        bare = self.tmp / "deploy-to-origin.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
        repo = _init_repo(self.tmp / "deploy-to-repo")
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(bare)], check=True)
        subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "main"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "x.txt").write_text("1\n")
        subprocess.run(["git", "-C", str(repo), "add", "x.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "v1", "--no-gpg-sign"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "dev"], check=True, capture_output=True)

        proj = onboard_local_project(self.db, path=str(repo), name="deploy-to", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(proj["id"], {"release_branch": "main", "release_mode": "auto"})

        # Remote unprotected direct push routes through _enter_branch_deploying (status == "deploying")
        with mock.patch.object(git_ops_mod, "is_branch_protected", return_value=False):
            res = self.runner.trigger_release_sync(proj["id"])
        self.assertTrue(res.get("ok"), res)
        self.assertTrue(res.get("deploying"))
        p_dep = self.db.get_project(proj["id"])
        assert p_dep is not None
        self.assertEqual(p_dep["release_status"], "deploying")

        # Simulate 50 minutes elapsed while deploy workflow is still running -> needs_attention!
        st = self.runner._load_release_heal(proj["id"])
        st["deploy_started_at"] = (datetime.now(timezone.utc) - timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.runner._save_release_heal(proj["id"], st)
        with mock.patch.object(
            git_ops_mod,
            "inspect_deploy_runs",
            return_value={"ok": True, "state": "running", "run_id": "55", "run_url": "https://gh/55", "workflow_name": "Deploy"},
        ):
            self.runner.poll_releases_once()
        p_to = self.db.get_project(proj["id"])
        assert p_to is not None
        self.assertEqual(p_to["release_status"], "needs_attention")
        self.assertIn("timed out", p_to["release_error"].lower())

    def test_pr_dedup_rerun_grace_supersede_guards_and_healing_protection(self) -> None:
        """inspect_pull_request dedupes by timestamp + includes conclusion; rerun grace prevents premature fix; supersede archives/cleans worktree & spares deploy fixes."""
        # 1. inspect_pull_request deduplication by latest timestamp & conclusion field
        rollup_payload = json.dumps({
            "number": 50,
            "url": "https://github.com/o/r/pull/50",
            "state": "OPEN",
            "isDraft": False,
            "mergeStateStatus": "BLOCKED",
            "statusCheckRollup": [
                {"__typename": "CheckRun", "name": "Tests", "status": "COMPLETED", "conclusion": "FAILURE", "completedAt": "2026-12-29T01:00:00Z", "detailsUrl": "https://github.com/o/r/actions/runs/100/job/1"},
                {"__typename": "CheckRun", "name": "Tests", "status": "COMPLETED", "conclusion": "SUCCESS", "completedAt": "2026-12-29T02:00:00Z", "detailsUrl": "https://github.com/o/r/actions/runs/101/job/1"},
                {"__typename": "CheckRun", "name": "Lint", "status": "COMPLETED", "conclusion": "TIMED_OUT", "completedAt": "2026-12-29T02:05:00Z", "detailsUrl": "https://github.com/o/r/actions/runs/102/job/1"},
            ],
        })
        with (
            mock.patch.object(git_ops_mod.shutil, "which", return_value="/usr/bin/gh"),
            mock.patch.object(git_ops_mod.subprocess, "run", return_value=subprocess.CompletedProcess(["gh"], 0, stdout=rollup_payload, stderr="")),
        ):
            info = inspect_pull_request(self.tmp, "50")
        self.assertEqual(info["checks_passed"], ["Tests"])
        self.assertEqual(len(info["checks_failed"]), 1)
        self.assertEqual(info["checks_failed"][0]["name"], "Lint")
        self.assertEqual(info["checks_failed"][0]["conclusion"], "TIMED_OUT")

        # 2. Failed rerun does NOT burn rerun budget; successful rerun activates 60s grace window
        repo = _init_repo(self.tmp / "rerun-grace-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="rerun-grace", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(proj["id"], {"release_branch": "main", "release_mode": "auto", "release_status": "watching_ci", "release_pr_url": "https://github.com/o/r/pull/50"})

        with mock.patch.object(git_ops_mod, "rerun_failed_workflow_run", return_value={"ok": False, "error": "rate limit"}):
            ok_rr = self.runner._try_rerun_infra_failure(
                proj, repo=repo, head_sha="sha1", failed_checks=[{"name": "Lint", "run_id": "102", "conclusion": "TIMED_OUT"}], log_text=""
            )
        self.assertFalse(ok_rr)
        self.assertEqual(self.runner._load_release_heal(proj["id"])["reruns"], [], "Failed rerun must NOT consume rerun budget")

        with mock.patch.object(git_ops_mod, "rerun_failed_workflow_run", return_value={"ok": True}):
            ok_rr2 = self.runner._try_rerun_infra_failure(
                proj, repo=repo, head_sha="sha1", failed_checks=[{"name": "Lint", "run_id": "102", "conclusion": "TIMED_OUT"}], log_text=""
            )
        self.assertTrue(ok_rr2)
        self.assertIn("sha1:102", self.runner._load_release_heal(proj["id"])["reruns"])
        self.assertIn(proj["id"], self.runner._release_rerun_grace_ts)

        # Within 60s grace window, poll_releases_once must NOT spawn an AI fix task
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["x"])),
            mock.patch.object(
                git_ops_mod,
                "inspect_pull_request",
                return_value={"ok": True, "state": "OPEN", "is_draft": False, "merge_state": "BLOCKED", "head_sha": "sha1", "checks_pending": [], "checks_failed": [{"name": "Lint", "run_id": "102", "conclusion": "TIMED_OUT"}]},
            ),
            mock.patch.object(self.runner, "enqueue") as mock_enq,
        ):
            self.runner.poll_releases_once()
            mock_enq.assert_not_called()

        # 3. _has_active_release_fix SQL query finds active fix even with >35 other tasks
        t_rel_fix = self.db.create_task(project_id=proj["id"], title="Fix production deploy failure (Deploy)", prompt="fix", created_by="swarm-release")
        self.db.update_task(t_rel_fix["id"], {"status": "running"})
        for i in range(35):
            t_other = self.db.create_task(project_id=proj["id"], title=f"Other {i}", prompt="x")
            self.db.update_task(t_other["id"], {"status": "shipped"})
        self.assertTrue(self.runner._has_active_release_fix(proj["id"]))

        # 4. _finalize_shipped must NOT clobber release_status == "healing" while active release fix exists
        self.db.update_project(proj["id"], {"release_status": "healing"})
        t_norm = self.db.create_task(project_id=proj["id"], title="Normal feature", prompt="f")
        self.runner._finalize_shipped(t_norm["id"], proj, "abc12345", run_deploy=False)
        self.assertEqual(self.db.get_project(proj["id"])["release_status"], "healing")

        # 5. _supersede_stale_release_tasks: archives, removes worktree, skips _active, and green checks on dev spare deploy fixes
        t_stale = self.db.create_task(project_id=proj["id"], title="Fix dev check failure (Lint)", prompt="fix", created_by="swarm-release")
        wt_st, br_st, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_stale["id"], title="st", default_branch="main"
        )
        self.db.update_task(t_stale["id"], {"status": "ready", "worktree_path": str(wt_st), "branch": br_st})

        t_dep_fix = self.db.create_task(project_id=proj["id"], title="Fix production deploy failure (Prod)", prompt="fix", created_by="swarm-release")
        self.db.update_task(t_dep_fix["id"], {"status": "ready"})

        t_live = self.db.create_task(project_id=proj["id"], title="Live queued fix", prompt="fix", created_by="swarm-release")
        with self.runner._lock:
            self.runner._active.add(t_live["id"])
        try:
            closed = self.runner._supersede_stale_release_tasks(proj["id"], reason="green checks on dev", include_deploy_fixes=False)
        finally:
            with self.runner._lock:
                self.runner._active.discard(t_live["id"])

        self.assertIn(t_stale["id"], closed)
        self.assertNotIn(t_dep_fix["id"], closed, "green checks on dev must NOT close Fix production deploy failure")
        self.assertNotIn(t_live["id"], closed, "Must skip tasks currently in _active")
        stale_after = self.db.get_task(t_stale["id"])
        assert stale_after is not None
        self.assertEqual(stale_after["status"], "stopped")
        self.assertEqual(stale_after["archived"], 1, "Superseded tasks must be archived")
        self.assertFalse(wt_st.exists(), "Superseded task worktree must be removed")

    def test_behind_dirty_merge_failures_heal_reset_detached_helper_and_self_release_gating(self) -> None:
        """BEHIND retry after transient failure, DIRTY -> needs_attention, 3 merge failures -> needs_attention, force reset, detached helper safety, self-release gating."""
        repo = _init_repo(self.tmp / "rel-states-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        proj = onboard_local_project(self.db, path=str(repo), name="rel-states", verify_cmd="", ship_mode="auto_merge")
        pr_url = "https://github.com/o/r/pull/99"
        self.db.update_project(proj["id"], {"default_branch": "dev", "release_branch": "main", "release_mode": "auto", "release_status": "watching_ci", "release_pr_url": pr_url})

        # 1. BEHIND transient failure does NOT lock out _release_updated_heads -> retries next tick
        behind_pr = {"ok": True, "state": "OPEN", "is_draft": False, "merge_state": "BEHIND", "head_sha": "sha-b", "checks_pending": [], "checks_failed": []}
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["c"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=behind_pr),
            mock.patch.object(git_ops_mod, "update_pull_request_branch", side_effect=[{"ok": False, "error": "502"}, {"ok": True}]) as mock_upd,
        ):
            self.runner.poll_releases_once()
            self.assertNotIn(proj["id"], self.runner._release_updated_heads)
            self.runner.poll_releases_once()
            self.assertEqual(mock_upd.call_count, 2)
            self.assertEqual(self.runner._release_updated_heads.get(proj["id"]), "sha-b")

        # 2. DIRTY with no pending checks transitions to needs_attention
        dirty_pr = {"ok": True, "state": "OPEN", "is_draft": False, "merge_state": "DIRTY", "head_sha": "sha-d", "checks_pending": [], "checks_failed": []}
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["c"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=dirty_pr),
        ):
            self.runner.poll_releases_once()
        self.assertEqual(self.db.get_project(proj["id"])["release_status"], "needs_attention")

        # 3. 3 repeated merge_pull_request failures escalate to needs_attention with error
        self.db.update_project(proj["id"], {"release_status": "watching_ci", "release_error": ""})
        clean_pr = {"ok": True, "state": "OPEN", "is_draft": False, "merge_state": "CLEAN", "head_sha": "sha-c", "checks_pending": [], "checks_failed": [], "checks_passed": ["CI"]}
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["c"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=clean_pr),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": False, "error": "required review missing"}),
        ):
            self.runner.poll_releases_once()
            self.assertEqual(self.db.get_project(proj["id"])["release_status"], "watching_ci")
            self.runner.poll_releases_once()
            self.assertEqual(self.db.get_project(proj["id"])["release_status"], "watching_ci")
            self.runner.poll_releases_once()
            p_mfail = self.db.get_project(proj["id"])
            assert p_mfail is not None
            self.assertEqual(p_mfail["release_status"], "needs_attention")
            self.assertIn("required review missing", p_mfail["release_error"])

        # 4. Forced release resets release_heal (including deploy attempts)
        self.runner._record_deploy_fix_attempt(proj["id"], "fail-key")
        self.assertEqual(self.runner._get_deploy_fix_state(proj["id"])[0], 1)
        with mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])):
            self.runner.trigger_release_sync(proj["id"], force=True)
        self.assertEqual(self.runner._get_deploy_fix_state(proj["id"])[0], 0)

        # 5. Live .pid refuses launching a second command release; ok and not advances does not stick in releasing
        cmd_repo = _init_repo(self.tmp / "cmd-pid-repo")
        c1 = subprocess.run(["git", "-C", str(cmd_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        (cmd_repo / "f.txt").write_text("2\n")
        subprocess.run(["git", "-C", str(cmd_repo), "add", "f.txt"], check=True)
        subprocess.run(["git", "-C", str(cmd_repo), "commit", "-m", "c2", "--no-gpg-sign"], check=True, capture_output=True)
        c2 = subprocess.run(["git", "-C", str(cmd_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        cmd_proj = onboard_local_project(self.db, path=str(cmd_repo), name="cmd-pid", verify_cmd="", deploy_cmd="echo ok", ship_mode="manual")
        self.db.update_project(cmd_proj["id"], {"release_mode": "auto", "release_last_commit": c2, "release_status": "releasing"})
        res_dir = self.data_dir / "release-results"
        res_dir.mkdir(parents=True, exist_ok=True)
        # Write our own live PID into .pid -> must refuse launching a second release!
        (res_dir / f"{cmd_proj['id']}.pid").write_text(str(os.getpid()), encoding="utf-8")
        r_dup = self.runner.trigger_release_sync(cmd_proj["id"], force=True)
        self.assertFalse(r_dup["ok"])
        self.assertIn("already running", r_dup["error"].lower())
        (res_dir / f"{cmd_proj['id']}.pid").unlink(missing_ok=True)

        # Result with ok=True and commit=c1 (older than release_last_commit=c2 -> not advances) must exit 'releasing' cleanly!
        (res_dir / f"{cmd_proj['id']}.json").write_text(json.dumps({"ok": True, "commit": c1, "finished_at": "2026-12-29T00:00:00Z"}), encoding="utf-8")
        self.runner.reconcile_command_releases()
        p_noadv = self.db.get_project(cmd_proj["id"])
        assert p_noadv is not None
        self.assertEqual(p_noadv["release_status"], "needs_attention")
        self.assertIn("does not advance", p_noadv["release_error"])

        # 6. Self-release gating excludes watching_ci and dependency-blocked queued tasks from active_on_proj
        t_watch = self.db.create_task(project_id=cmd_proj["id"], title="Watching PR", prompt="p")
        self.db.update_task(t_watch["id"], {"status": "watching_ci"})
        t_prereq = self.db.create_task(project_id=cmd_proj["id"], title="Ready manual", prompt="p")
        self.db.update_task(t_prereq["id"], {"status": "ready"})
        t_dep_q = self.db.create_task(project_id=cmd_proj["id"], title="Blocked wave2", prompt="p", depends_on=[t_prereq["id"]])
        self.assertEqual(self.runner._count_release_blocking_tasks(cmd_proj["id"]), 0)
        # An unblocked running task IS counted
        t_run = self.db.create_task(project_id=cmd_proj["id"], title="Active work", prompt="p")
        self.db.update_task(t_run["id"], {"status": "running"})
        self.assertEqual(self.runner._count_release_blocking_tasks(cmd_proj["id"]), 1)

        # 7. _DETACHED_RELEASE_HELPER aborts failed rebase on pull conflict and handles detached HEAD cleanly
        bare_h = self.tmp / "helper-bare.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_h)], check=True, capture_output=True)
        h_repo = _init_repo(self.tmp / "helper-repo")
        subprocess.run(["git", "-C", str(h_repo), "remote", "add", "origin", str(bare_h)], check=True)
        subprocess.run(["git", "-C", str(h_repo), "push", "-u", "origin", "main"], check=True, capture_output=True)
        # Push a conflicting commit to origin from a second clone
        h_clone = self.tmp / "helper-clone"
        subprocess.run(["git", "clone", str(bare_h), str(h_clone)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(h_clone), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(h_clone), "config", "user.name", "T"], check=True)
        (h_clone / "README.md").write_text("remote-conflict\n")
        subprocess.run(["git", "-C", str(h_clone), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(h_clone), "commit", "-m", "remote", "--no-gpg-sign"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(h_clone), "push", "origin", "main"], check=True, capture_output=True)
        # Local conflicting commit in h_repo
        (h_repo / "README.md").write_text("local-conflict\n")
        subprocess.run(["git", "-C", str(h_repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(h_repo), "commit", "-m", "local", "--no-gpg-sign"], check=True, capture_output=True)

        from workbench.server.release_helper import _DETACHED_RELEASE_HELPER

        h_res = self.tmp / "helper_res.json"
        h_log = self.tmp / "helper.log"
        cp = subprocess.run(
            [sys.executable, "-c", _DETACHED_RELEASE_HELPER, str(h_repo), "main", "echo ok", str(h_res), str(h_log), "30"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertFalse(git_ops_mod.is_rebase_in_progress(h_repo), "Failed pull --rebase MUST run git rebase --abort")
        self.assertTrue(h_res.is_file())
        self.assertFalse(json.loads(h_res.read_text())["ok"])

    # ------------------------------------------------------------------
    # Wave 3A-2b adversarial review regression tests
    # ------------------------------------------------------------------

    def test_w3a2b_fetch_failure_never_marks_active_release_released(self) -> None:
        """Fix 1: Transient git fetch failure in branch & command releases bails out without mutating status, PR URL, heal, or superseding tasks."""
        # A. Branch promotion project with active watching_ci + PR URL + release_heal + open release fix task
        br_repo = _init_repo(self.tmp / "fetch-fail-branch")
        subprocess.run(["git", "-C", str(br_repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(br_repo), "remote", "add", "origin", str(self.tmp / "missing-remote.git")], check=True)
        br_proj = onboard_local_project(self.db, path=str(br_repo), name="ff-branch", verify_cmd="", ship_mode="auto_merge")
        pr_url = "https://github.com/org/ff-branch/pull/77"
        self.db.update_project(
            br_proj["id"],
            {
                "default_branch": "dev",
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": pr_url,
                "release_pending_count": 3,
            },
        )
        self.runner._record_release_fix_attempt(br_proj["id"], "deadbeef")
        br_fix = self.db.create_task(project_id=br_proj["id"], title="Fix dev check failure", prompt="fix", created_by="swarm-release")
        self.db.update_task(br_fix["id"], {"status": "ready"})

        # B. Command release project with active healing + release_heal + open release fix task
        cmd_repo = _init_repo(self.tmp / "fetch-fail-cmd")
        c1 = subprocess.run(["git", "-C", str(cmd_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(cmd_repo), "remote", "add", "origin", str(self.tmp / "missing-cmd-remote.git")], check=True)
        cmd_proj = onboard_local_project(self.db, path=str(cmd_repo), name="ff-cmd", verify_cmd="", deploy_cmd="echo ok", ship_mode="manual")
        self.db.update_project(
            cmd_proj["id"],
            {
                "release_mode": "auto",
                "release_status": "healing",
                "release_last_commit": c1,
                "release_pending_count": 2,
                "release_error": "Auto-fixing release",
            },
        )
        self.runner._record_release_fix_attempt(cmd_proj["id"], "cafebabe")
        cmd_fix = self.db.create_task(project_id=cmd_proj["id"], title="Fix release failure", prompt="fix", created_by="swarm-release")
        self.db.update_task(cmd_fix["id"], {"status": "ready"})

        # Poll under real git fetch failure
        self.runner.poll_releases_once()

        br_after = self.db.get_project(br_proj["id"])
        assert br_after is not None
        self.assertEqual(br_after["release_status"], "watching_ci")
        self.assertEqual(br_after["release_pr_url"], pr_url)
        self.assertEqual(br_after["release_pending_count"], 3)
        self.assertEqual(self.runner._get_release_fix_state(br_proj["id"]), (1, "deadbeef"))
        self.assertEqual(self.db.get_task(br_fix["id"])["status"], "ready")

        cmd_after = self.db.get_project(cmd_proj["id"])
        assert cmd_after is not None
        self.assertEqual(cmd_after["release_status"], "healing")
        self.assertEqual(cmd_after["release_pending_count"], 2)
        self.assertEqual(self.runner._get_release_fix_state(cmd_proj["id"]), (1, "cafebabe"))
        self.assertEqual(self.db.get_task(cmd_fix["id"])["status"], "ready")

        # Manual trigger_release_sync under fetch failure returns ok=False and leaves DB untouched
        r_br = self.runner.trigger_release_sync(br_proj["id"])
        self.assertFalse(r_br["ok"])
        self.assertEqual(self.db.get_project(br_proj["id"])["release_status"], "watching_ci")
        self.assertEqual(self.db.get_project(br_proj["id"])["release_pr_url"], pr_url)

        r_cmd = self.runner.trigger_release_sync(cmd_proj["id"])
        self.assertFalse(r_cmd["ok"])
        self.assertEqual(self.db.get_project(cmd_proj["id"])["release_status"], "healing")

    def test_w3a2b_rebase_whitespace_post_verify_artifacts_and_commit_wip_errors(self) -> None:
        """Fixes 2 & 4: Trailing Markdown whitespace passes is_rebase_cleanly_completed; post-verify untracked artifacts aren't committed on ship; commit_wip_if_dirty_result surfaces errors."""
        repo = _init_repo(self.tmp / "ws-art-repo")
        wt, br, base = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id="p_ws", task_id="t_ws", title="ws", default_branch="main"
        )
        # Markdown 2-space hard line breaks, trailing blank lines, and space-before-tab
        (wt / "DOC.md").write_text("Line one  \nLine two  \n \tindented\n\n\n")
        subprocess.run(["git", "-C", str(wt), "add", "DOC.md"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "markdown breaks", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertTrue(
            is_rebase_cleanly_completed(wt, "main", conflict_files=["DOC.md"]),
            "Trailing Markdown spaces / blank lines must NOT fail is_rebase_cleanly_completed",
        )
        # Actual conflict markers MUST still fail even with whitespace checks disabled
        (wt / "DOC.md").write_text("<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> topic\n")
        subprocess.run(["git", "-C", str(wt), "add", "DOC.md"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "leftover conflict", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertFalse(is_rebase_cleanly_completed(wt, "main", conflict_files=["DOC.md"]))

        # Fix 4a: commit_wip_if_dirty_result surfaces git add / git commit failures instead of silently returning stale HEAD
        (wt / "new.txt").write_text("dirty\n")
        real_git = git_ops_mod._git

        def _fail_commit(r: Path, *args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
            if "commit" in args:
                return subprocess.CompletedProcess(["git", *args], 1, stdout="", stderr="fatal: disk full")
            return real_git(r, *args, **kw)

        with mock.patch.object(git_ops_mod, "_git", side_effect=_fail_commit):
            cm_res = git_ops_mod.commit_wip_if_dirty_result(wt, "msg")
        self.assertFalse(cm_res["ok"])
        self.assertIn("disk full", cm_res["error"])

        with mock.patch.object(git_ops_mod, "_git", side_effect=_fail_commit):
            rb_fail = start_rebase_onto_target(repo=repo, wt_dir=wt, default_branch="main", title="msg", commit_dirty=True)
        self.assertFalse(rb_fail["ok"])
        self.assertIn("disk full", rb_fail["error"])

        # Fix 4b: Stage 3 verify creates untracked artifact -> Stage 4 auto_merge ships with commit_dirty=False so artifact is NEVER committed
        repo2 = _init_repo(self.tmp / "art-ship-repo")
        proj2 = onboard_local_project(
            self.db, path=str(repo2), name="art-ship", verify_cmd="echo artifact > coverage.xml", ship_mode="auto_merge"
        )

        class EditBackend(_BaseFakeBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                cwd = Path(kwargs["cwd"])
                (cwd / "feature.py").write_text("x = 1\n")
                return TurnResult(ok=True, session_id="s-art", text="Implemented feature.")

        self.backends._map["agy"] = EditBackend()
        t_art = self.db.create_task(project_id=proj2["id"], title="Ship clean without verify artifact", prompt="add feature")
        self.runner._execute_pipeline(t_art["id"], threading.Event(), {}, True, "", False, False)
        t_done = self.db.get_task(t_art["id"])
        assert t_done is not None
        self.assertEqual(t_done["status"], "shipped", t_done.get("error"))
        tracked_files = subprocess.run(
            ["git", "-C", str(repo2), "ls-tree", "-r", "--name-only", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.splitlines()
        self.assertIn("feature.py", tracked_files)
        self.assertNotIn("coverage.xml", tracked_files, "Untracked artifact from verify_cmd must NOT be committed during shipping")

    def test_w3a2b_start_ship_async_terminal_guard_stop_race_and_submit_rollback(self) -> None:
        """Fix 3: start_ship_async rejects terminal statuses & shutdown, resists concurrent stop_task, rolls back on submit failure, and _bg_ship respects stop."""
        repo = _init_repo(self.tmp / "ship-race-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="ship-race", verify_cmd="", ship_mode="manual")
        t = self.db.create_task(project_id=proj["id"], title="Race ship", prompt="p")
        wt, br, base = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t["id"], title="race", default_branch="main"
        )
        self.db.update_task(t["id"], {"worktree_path": str(wt), "branch": br, "base_commit": base})

        # 1. Terminal statuses rejected immediately
        for term in ("stopped", "failed", "shipped"):
            self.db.update_task(t["id"], {"status": term})
            r_term = self.runner.start_ship_async(t["id"], push=False, run_deploy=False)
            self.assertFalse(r_term["ok"])
            self.assertEqual(self.db.get_task(t["id"])["status"], term)

        # 2. _ops_pool.submit failure rolls back _shipping_active, _cancels, _procs, and DB status
        self.db.update_task(t["id"], {"status": "ready"})
        with mock.patch.object(self.runner._ops_pool, "submit", side_effect=RuntimeError("pool shutdown")):
            r_sub = self.runner.start_ship_async(t["id"], push=False, run_deploy=False)
        self.assertFalse(r_sub["ok"])
        self.assertEqual(self.db.get_task(t["id"])["status"], "ready")
        with self.runner._lock:
            self.assertNotIn(t["id"], self.runner._shipping_active)
            self.assertNotIn(t["id"], self.runner._cancels)
            self.assertNotIn(t["id"], self.runner._procs)

        # 3. Concurrent stop_task during _bg_ship exception must NOT overwrite "stopped" with "ready"
        entered = threading.Event()
        release = threading.Event()

        def _exploding_ship(tid: str, **_kw: Any) -> dict[str, Any]:
            entered.set()
            release.wait(timeout=5.0)
            raise RuntimeError("boom during ship")

        with mock.patch.object(self.runner, "ship_task_sync", side_effect=_exploding_ship):
            r_ok = self.runner.start_ship_async(t["id"], push=False, run_deploy=False)
            self.assertTrue(r_ok["ok"])
            self.assertTrue(entered.wait(timeout=5.0))
            self.assertTrue(self.runner.stop_task(t["id"]))
            release.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                with self.runner._lock:
                    if t["id"] not in self.runner._shipping_active:
                        break
                time.sleep(0.02)
        self.assertEqual(self.db.get_task(t["id"])["status"], "stopped", "_bg_ship exception must NOT overwrite stopped with ready")

    def test_w3a2b_verify_proofs_negative_exit_anchored_zero_tool_name_codex_cwd_and_truncate(self) -> None:
        """Fix 5: Reject negative exit codes, unanchored zero substrings, non-shell tools; forward Codex cwd; persist all done states; fix _truncate_head_tail."""
        from workbench.server.backends import CodexBackend, _truncate_head_tail

        wt = self.tmp / "wt-vp5"
        wt.mkdir()
        other = self.tmp / "other-vp5"
        other.mkdir()
        vcmd = "pytest -q"

        # 1. Negative / signal exit codes rejected
        for sig_out in ("Command exited with code -9", "exited with status -15", "exit code: -1"):
            self.assertFalse(
                self.runner._tool_event_passed_verify_cmd(
                    {"state": "DONE", "name": "run_command", "parameters": {"CommandLine": vcmd}, "output": sig_out, "is_error": False, "error": None},
                    vcmd,
                    wt_dir=wt,
                ),
                f"Negative exit output must be rejected: {sig_out}",
            )

        # 2. Unanchored "child exited with code 0" in test output must NOT satisfy _ZERO_EXIT_RE
        self.assertFalse(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "name": "run_command", "parameters": {"CommandLine": vcmd}, "output": "test log: child exited with code 0\nstill running", "error": None},
                vcmd,
                wt_dir=wt,
            )
        )
        # Properly anchored exit-code footer DOES pass
        self.assertTrue(
            self.runner._tool_event_passed_verify_cmd(
                {"state": "DONE", "name": "run_command", "parameters": {"CommandLine": vcmd}, "output": "12 passed\nCommand exited with code 0\n", "error": None},
                vcmd,
                wt_dir=wt,
            )
        )

        # 3. Non-shell tool names (read_file, mcp_tool_call, tool) rejected even with exit_code=0
        for bad_name in ("read_file", "mcp_tool_call", "file_change", "tool", ""):
            self.assertFalse(
                self.runner._tool_event_passed_verify_cmd(
                    {"state": "DONE", "name": bad_name, "parameters": {"CommandLine": vcmd}, "exit_code": 0, "error": None},
                    vcmd,
                    wt_dir=wt,
                ),
                f"Non-shell tool {bad_name!r} must be rejected",
            )

        # 4. _stream_handler recognizes COMPLETED / SUCCESS / FINISHED (not only DONE) and records verify proof
        repo = _init_repo(self.tmp / "stream-states-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="stream-st", verify_cmd=vcmd, ship_mode="manual")
        t_st = self.db.create_task(project_id=proj["id"], title="States", prompt="p")
        handler = self.runner._stream_handler(t_st["id"], proj["id"], wt_dir=repo, verify_cmd=vcmd)
        handler({"type": "tool", "state": "COMPLETED", "name": "bash", "parameters": {"command": vcmd}, "exit_code": 0, "error": None})
        tree_sha = git_ops_mod.get_head_tree_sha(repo)
        self.assertTrue(self.runner._has_verify_proof(proj["id"], tree_sha, vcmd))

        # 5. CodexBackend forwards cwd / workdir in command_execution tool events
        fake_codex = self.tmp / "fake_codex_cwd.py"
        ev_json = json.dumps({
            "type": "item.completed",
            "item": {
                "id": "cmd1",
                "type": "command_execution",
                "command": vcmd,
                "cwd": str(other),
                "exit_code": 0,
                "status": "completed",
                "aggregated_output": "ok",
            },
        })
        fake_codex.write_text(f"#!/usr/bin/env python3\nimport sys\n_ = sys.stdin.read()\nprint({ev_json!r}, flush=True)\n")
        fake_codex.chmod(0o755)
        codex = CodexBackend()
        codex.binary = lambda: str(fake_codex)  # type: ignore[method-assign]
        codex_evs: list[dict[str, Any]] = []
        codex.run_turn(cwd=wt, prompt="go", on_event=codex_evs.append)
        cmd_evs = [e for e in codex_evs if e.get("type") == "tool" and e.get("name") == "command_execution"]
        self.assertEqual(len(cmd_evs), 1)
        self.assertEqual(cmd_evs[0]["parameters"].get("cwd"), str(other))
        # Because cwd was forwarded and != wt, verify_proofs rejects it!
        self.assertFalse(self.runner._tool_event_passed_verify_cmd(cmd_evs[0], vcmd, wt_dir=wt))

        # 6. _truncate_head_tail never returns untruncated string when limit <= len(sep) or limit <= 0
        big = "A" * 200 + "TAIL_END"
        self.assertEqual(_truncate_head_tail(big, 0), "")
        self.assertEqual(_truncate_head_tail(big, -5), "")
        small = _truncate_head_tail(big, 10)
        self.assertLessEqual(len(small), 10)
        self.assertTrue(small.endswith("TAIL_END"))
        eq_sep = _truncate_head_tail(big, len("\n... [truncated] ...\n"))
        self.assertLessEqual(len(eq_sep), len("\n... [truncated] ...\n"))

    def test_w3a2b_self_release_fleet_drain_deploy_reset_cancelled_local_and_merge_cap(self) -> None:
        """Fixes 6, 7, 8, 9, 10: Fleet-wide watching_ci/blocked queued drain; deploy_started_at reset on rerun/re-entry; cancelled deploy -> needs_attention; local direct push -> released; merge fail cap."""
        # --- Fix 6: Self-release drain ignores fleet-wide watching_ci, blocked queued, and non-blocking swarming parents ---
        self_repo = _init_repo(self.tmp / "self-drain-repo")
        c1 = subprocess.run(["git", "-C", str(self_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        (self_repo / "a.txt").write_text("v2\n")
        subprocess.run(["git", "-C", str(self_repo), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(self_repo), "commit", "-m", "v2", "--no-gpg-sign"], check=True, capture_output=True)
        self_proj = onboard_local_project(self.db, path=str(self_repo), name="nix-config", verify_cmd="", deploy_cmd="just switch", ship_mode="manual")
        self.db.update_project(self_proj["id"], {"release_mode": "auto", "release_last_commit": c1})
        self.runner._release_debounce_seconds = 0.0
        self.runner._self_release_max_wait_seconds = 600.0

        other_repo = _init_repo(self.tmp / "other-fleet-repo")
        other_proj = onboard_local_project(self.db, path=str(other_repo), name="other-app", verify_cmd="", ship_mode="auto_pr")
        # Create a swarming parent on other_proj with child1=watching_ci and child2=queued(depends_on=[child1])
        parent = self.db.create_task(project_id=other_proj["id"], title="Parent mission", prompt="p")
        self.db.update_task(parent["id"], {"status": "swarming"})
        c_watch = self.db.create_task(project_id=other_proj["id"], title="Wave 1 PR", prompt="p", parent_task_id=parent["id"])
        self.db.update_task(c_watch["id"], {"status": "watching_ci"})
        c_blocked = self.db.create_task(
            project_id=other_proj["id"], title="Wave 2 blocked", prompt="p", parent_task_id=parent["id"], depends_on=[c_watch["id"]]
        )
        with self.runner._lock:
            self.runner._pending_ids.add(c_blocked["id"])
        try:
            self.assertEqual(self.runner._count_release_blocking_tasks(None), 0)
            with mock.patch.object(self.runner, "_submit_auto_release", return_value=True) as mock_sub:
                self.runner.poll_releases_once()
                mock_sub.assert_called_once_with(self_proj["id"])
        finally:
            with self.runner._lock:
                self.runner._pending_ids.discard(c_blocked["id"])

        # --- Fix 7: deploy_started_at persisted timestamp resets on infra rerun AND re-entry from needs_attention ---
        dep_repo = _init_repo(self.tmp / "dep-reset-repo")
        subprocess.run(["git", "-C", str(dep_repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        head_sha = subprocess.run(["git", "-C", str(dep_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        dep_proj = onboard_local_project(self.db, path=str(dep_repo), name="dep-reset", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            dep_proj["id"],
            {
                "default_branch": "dev",
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "deploying",
                "release_last_commit": head_sha,
            },
        )
        old_iso = (datetime.now(timezone.utc) - timedelta(minutes=55)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        st = self.runner._load_release_heal(dep_proj["id"])
        st["deploy_started_at"] = old_iso
        self.runner._save_release_heal(dep_proj["id"], st)
        self.runner._release_deploy_started[dep_proj["id"]] = time.monotonic()

        # Infra rerun resets BOTH in-memory timer and persisted deploy_started_at so next running poll does NOT immediately time out!
        failed_to = {"ok": True, "state": "failure", "run_id": "901", "run_url": "https://gh/901", "workflow_name": "Deploy", "conclusion": "timed_out"}
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value=failed_to),
            mock.patch.object(git_ops_mod, "fetch_failed_run_logs", return_value=""),
            mock.patch.object(git_ops_mod, "rerun_failed_workflow_run", return_value={"ok": True}),
        ):
            self.runner.poll_releases_once()
        st_after = self.runner._load_release_heal(dep_proj["id"])
        self.assertNotEqual(st_after["deploy_started_at"], old_iso)
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value={"ok": True, "state": "running", "run_id": "901", "run_url": "https://gh/901", "workflow_name": "Deploy"}),
        ):
            self.runner.poll_releases_once()
        self.assertEqual(self.db.get_project(dep_proj["id"])["release_status"], "deploying", "Rerun deploy must NOT fire immediate 45m timeout")

        # Re-entry from needs_attention (deploy context) also resets deploy_started_at
        st_after["deploy_started_at"] = old_iso
        self.runner._save_release_heal(dep_proj["id"], st_after)
        self.db.update_project(dep_proj["id"], {"release_status": "needs_attention", "release_pr_url": "https://gh/actions/runs/901", "release_error": "Deploy failed"})
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value={"ok": True, "state": "running", "run_id": "902", "run_url": "https://gh/actions/runs/902", "workflow_name": "Deploy"}),
        ):
            self.runner.poll_releases_once()
        self.assertEqual(self.db.get_project(dep_proj["id"])["release_status"], "deploying")
        self.assertNotEqual(self.runner._load_release_heal(dep_proj["id"])["deploy_started_at"], old_iso)

        # --- Fix 8: Partial multi-workflow deploy (success + cancelled) -> needs_attention (NEVER released) ---
        self.runner._deploy_detect_grace_seconds = 0.0
        cancelled_dinfo = {"ok": True, "state": "cancelled", "run_id": "903", "run_url": "https://gh/actions/runs/903", "workflow_name": "Deploy Web", "conclusion": "cancelled"}
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value=cancelled_dinfo),
        ):
            self.runner.poll_releases_once()
        p_canc = self.db.get_project(dep_proj["id"])
        assert p_canc is not None
        self.assertEqual(p_canc["release_status"], "needs_attention")
        self.assertIn("cancelled", p_canc["release_error"].lower())

        # --- Fix 9: Local-only release_direct_push skips deploying -> released; inspect_deploy_runs returns ok=True/none without slug or gh ---
        local_repo = _init_repo(self.tmp / "local-direct-repo")
        subprocess.run(["git", "-C", str(local_repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (local_repo / "loc.txt").write_text("hi\n")
        subprocess.run(["git", "-C", str(local_repo), "add", "loc.txt"], check=True)
        subprocess.run(["git", "-C", str(local_repo), "commit", "-m", "local commit", "--no-gpg-sign"], check=True, capture_output=True)
        loc_proj = onboard_local_project(self.db, path=str(local_repo), name="local-direct", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(loc_proj["id"], {"default_branch": "dev", "release_branch": "main", "release_mode": "auto"})
        r_loc = self.runner.trigger_release_sync(loc_proj["id"])
        self.assertTrue(r_loc.get("ok"), r_loc)
        self.assertTrue(r_loc.get("released"))
        self.assertEqual(self.db.get_project(loc_proj["id"])["release_status"], "released")
        # inspect_deploy_runs on local repo (no slug) or missing gh -> ok=True, state="none"
        self.assertEqual(inspect_deploy_runs(local_repo, "main", head_sha)["state"], "none")
        self.assertTrue(inspect_deploy_runs(local_repo, "main", head_sha)["ok"])
        with mock.patch.object(git_ops_mod, "detect_repo_slug", return_value="org/repo"), mock.patch.object(git_ops_mod.shutil, "which", return_value=None):
            r_nogh = inspect_deploy_runs(local_repo, "main", head_sha)
            self.assertTrue(r_nogh["ok"])
            self.assertEqual(r_nogh["state"], "none")

        # --- Fix 10: Poll #4 after 3 merge_pull_request failures does NOT spam gh pr merge; new head_sha resets ---
        m_repo = _init_repo(self.tmp / "merge-cap-repo")
        subprocess.run(["git", "-C", str(m_repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        m_proj = onboard_local_project(self.db, path=str(m_repo), name="merge-cap", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            m_proj["id"],
            {
                "default_branch": "dev",
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": "https://github.com/o/r/pull/404",
            },
        )
        clean_sha1 = {"ok": True, "state": "OPEN", "is_draft": False, "merge_state": "CLEAN", "head_sha": "sha-m1", "checks_pending": [], "checks_failed": [], "checks_passed": ["CI"]}
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["c"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=clean_sha1),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": False, "error": "blocked"}) as mock_merge,
        ):
            for _ in range(5):
                self.runner.poll_releases_once()
            self.assertEqual(mock_merge.call_count, 3, "Must stop calling merge_pull_request after 3 failures on same head_sha")
        # New head_sha resets counter and tries again
        clean_sha2 = dict(clean_sha1, head_sha="sha-m2")
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["c"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=clean_sha2),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": False, "error": "blocked"}) as mock_merge2,
        ):
            self.runner.poll_releases_once()
            self.assertEqual(mock_merge2.call_count, 1)

    def test_w3a2b_medium_fixes_dedup_helper_locks_rebase_stop_post_merge_and_shutdown(self) -> None:
        """Fixes 11-17: _release_busy ownership, PR dedup by (workflowName, name) + active zero-ts, helper detached/wrong-branch/worktree flock, TOCTOU supersede, stopped-task guard, post-merge lock scope, summary shutdown."""
        from workbench.server.git_core import _repo_lock_file_path
        from workbench.server.release_helper import _DETACHED_RELEASE_HELPER

        # --- Fix 12: inspect_pull_request keys by (workflowName, name) and active zero-ts supersedes older COMPLETED ---
        rollup = json.dumps({
            "number": 88,
            "url": "https://github.com/o/r/pull/88",
            "state": "OPEN",
            "isDraft": False,
            "mergeStateStatus": "BLOCKED",
            "statusCheckRollup": [
                {"__typename": "CheckRun", "workflowName": "CI", "name": "Test", "status": "COMPLETED", "conclusion": "FAILURE", "completedAt": "2026-12-29T01:00:00Z", "detailsUrl": "https://github.com/o/r/actions/runs/1/job/1"},
                {"__typename": "CheckRun", "workflowName": "CI", "name": "Test", "status": "QUEUED", "conclusion": "", "startedAt": "0001-01-01T00:00:00Z", "completedAt": "0001-01-01T00:00:00Z", "detailsUrl": "https://github.com/o/r/actions/runs/2/job/1"},
                {"__typename": "CheckRun", "workflowName": "Nightly", "name": "Test", "status": "COMPLETED", "conclusion": "SUCCESS", "completedAt": "2026-12-29T01:00:00Z", "detailsUrl": "https://github.com/o/r/actions/runs/3/job/1"},
            ],
        })
        with (
            mock.patch.object(git_ops_mod.shutil, "which", return_value="/usr/bin/gh"),
            mock.patch.object(git_ops_mod.subprocess, "run", return_value=subprocess.CompletedProcess(["gh"], 0, stdout=rollup, stderr="")),
        ):
            pr_info = inspect_pull_request(self.tmp, "88")
        self.assertEqual(pr_info["checks_failed"], [], "Queued rerun with 0001-01-01 timestamp must supersede older COMPLETED failure")
        self.assertEqual(pr_info["checks_pending"], ["Test"])
        self.assertEqual(pr_info["checks_passed"], ["Test"], "Same check name in another workflow must NOT collide")

        # --- Fix 13: Bare repo + worktree lock resolution & DETACHED_RELEASE_HELPER detached HEAD / wrong branch / cross-process flock ---
        bare = self.tmp / "helper-bare2.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
        self.assertEqual(_repo_lock_file_path(bare), bare.resolve() / "wb-repo.lock")

        h_repo = _init_repo(self.tmp / "helper-repo2")
        subprocess.run(["git", "-C", str(h_repo), "remote", "add", "origin", str(bare)], check=True)
        subprocess.run(["git", "-C", str(h_repo), "push", "-u", "origin", "main"], check=True, capture_output=True)
        wt_h, _br_h, _ = ensure_worktree(
            repo=h_repo, worktrees_root=self.runner.worktrees_root, project_id="p_hlp", task_id="t_hlp", title="hlp", default_branch="main"
        )
        self.assertEqual(_repo_lock_file_path(wt_h), h_repo.resolve() / ".git" / "wb-repo.lock")

        # 13a. Detached HEAD with dirty file refuses switching branch cleanly
        subprocess.run(["git", "-C", str(h_repo), "checkout", "--detach", "HEAD"], check=True, capture_output=True)
        (h_repo / "README.md").write_text("dirty-detached\n")
        res_det = self.tmp / "det_res.json"
        log_det = self.tmp / "det.log"
        cp_det = subprocess.run(
            [sys.executable, "-c", _DETACHED_RELEASE_HELPER, str(h_repo), "main", "echo ok", str(res_det), str(log_det), "30"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(cp_det.returncode, 0)
        det_payload = json.loads(res_det.read_text())
        self.assertFalse(det_payload["ok"])
        self.assertIn("detached head", det_payload["error"].lower())

        # 13b. Clean wrong branch switches back to default_branch and coordinates via cross-process flock
        subprocess.run(["git", "-C", str(h_repo), "checkout", "--", "README.md"], check=True)
        subprocess.run(["git", "-C", str(h_repo), "checkout", "-b", "feature-other"], check=True, capture_output=True)
        res_wb = self.tmp / "wb_res.json"
        log_wb = self.tmp / "wb.log"
        t_hold_start = time.monotonic()
        with repo_git_lock(h_repo):
            proc_h = subprocess.Popen(
                [sys.executable, "-c", _DETACHED_RELEASE_HELPER, str(h_repo), "main", "echo ok", str(res_wb), str(log_wb), "30"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.35)
            self.assertFalse(res_wb.exists(), "Detached helper must block on wb-repo.lock while parent holds repo_git_lock")
        proc_h.wait(timeout=15.0)
        self.assertGreaterEqual(time.monotonic() - t_hold_start, 0.3)
        self.assertEqual(proc_h.returncode, 0)
        self.assertTrue(json.loads(res_wb.read_text())["ok"])
        cur_br = subprocess.run(["git", "-C", str(h_repo), "branch", "--show-current"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(cur_br, "main")

        # --- Fix 11: _bg_auto_release finally does NOT clear _release_busy owned by a concurrent release ---
        p_own = onboard_local_project(self.db, path=str(h_repo), name="busy-owner", verify_cmd="", deploy_cmd="echo ok", ship_mode="manual")
        busy_released_mid = threading.Event()
        let_bg_finish = threading.Event()

        def _fake_trigger_sync(pid: str, **_kw: Any) -> dict[str, Any]:
            # Simulate trigger_release_sync releasing the slot and another thread immediately claiming _release_busy
            with self.runner._lock:
                self.runner._release_slot_owner.pop(pid, None)
                self.runner._release_busy.discard(pid)
                self.runner._release_busy.add(pid)
                self.runner._release_slot_owner[pid] = -999
            busy_released_mid.set()
            let_bg_finish.wait(timeout=5.0)
            return {"ok": True}

        with mock.patch.object(self.runner, "trigger_release_sync", side_effect=_fake_trigger_sync):
            self.assertTrue(self.runner._submit_auto_release(p_own["id"]))
            self.assertTrue(busy_released_mid.wait(timeout=5.0))
            let_bg_finish.set()
            time.sleep(0.15)
        with self.runner._lock:
            self.assertIn(p_own["id"], self.runner._release_busy, "_bg_auto_release must NOT discard another owner's _release_busy")
            self.runner._release_busy.discard(p_own["id"])
            self.runner._release_slot_owner.pop(p_own["id"], None)

        # --- Fix 13c: _trigger_command_release_locked checks _release_procs and writes pid_path synchronously ---
        cmd_proj2 = onboard_local_project(self.db, path=str(h_repo), name="cmd-sync-pid", verify_cmd="", deploy_cmd="sleep 2", ship_mode="manual")
        r_launch = self.runner.trigger_release_sync(cmd_proj2["id"], force=True)
        self.assertTrue(r_launch.get("ok"), r_launch)
        pid_file = self.data_dir / "release-results" / f"{cmd_proj2['id']}.pid"
        self.assertTrue(pid_file.is_file(), "pid_path must be written synchronously right after Popen")
        # Immediate second trigger while _release_procs is live must be rejected even if pid_file were unlinked
        pid_file.unlink(missing_ok=True)
        r_dup_live = self.runner.trigger_release_sync(cmd_proj2["id"], force=True)
        self.assertFalse(r_dup_live["ok"])
        self.assertIn("already running", r_dup_live["error"].lower())
        self.runner._terminate_release_proc(cmd_proj2["id"], self.data_dir / "release-results")

        # --- Fix 15: _remediate_pr_rebase & _merge_green_pr never resurrect stopped tasks ---
        proj_s = onboard_local_project(self.db, path=str(h_repo), name="stop-guard", verify_cmd="", ship_mode="auto_pr")
        t_rb = self.db.create_task(project_id=proj_s["id"], title="Stopped during rebase", prompt="p")
        wt_rb, br_rb, _ = ensure_worktree(
            repo=h_repo, worktrees_root=self.runner.worktrees_root, project_id=proj_s["id"], task_id=t_rb["id"], title="rb", default_branch="main"
        )
        self.db.update_task(t_rb["id"], {"status": "watching_ci", "worktree_path": str(wt_rb), "branch": br_rb, "pr_url": "https://gh/pr/1"})

        def _stop_mid_push(**_kw: Any) -> dict[str, Any]:
            self.runner.stop_task(t_rb["id"])
            return {"ok": True, "pr_url": "https://gh/pr/1"}

        with (
            mock.patch.object(git_ops_mod, "start_rebase_onto_target", return_value={"ok": True, "target_ref": "main", "has_origin": False, "conflicts": []}),
            mock.patch.object(git_ops_mod, "create_pull_request", side_effect=_stop_mid_push),
        ):
            self.runner._remediate_pr_rebase(t_rb["id"], proj_s)
        self.assertEqual(self.db.get_task(t_rb["id"])["status"], "stopped")

        # --- Fix 16: _run_post_merge_if_needed does NOT hold repo_git_lock across LLM turn; _merge_green_pr releases merge_lock before _finalize_shipped ---
        t_pm = self.db.create_task(project_id=proj_s["id"], title="Post-merge lock check", prompt="p")
        self.db.add_message(t_pm["id"], "assistant", 'Done.\n```post_merge\n{"instructions": "run verify"}\n```', project_id=proj_s["id"])
        lock_free_in_turn = {"ok": False}

        class LockCheckBackend(_BaseFakeBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                # Verify another thread can acquire repo_git_lock non-blockingly while post-merge LLM turn runs!
                acquired = threading.Event()

                def _try_lock() -> None:
                    with repo_git_lock(h_repo):
                        acquired.set()

                th = threading.Thread(target=_try_lock)
                th.start()
                th.join(timeout=2.0)
                lock_free_in_turn["ok"] = acquired.is_set()
                return TurnResult(ok=True, text="post-merge ok")

        self.backends._map["agy"] = LockCheckBackend()
        self.runner._run_post_merge_if_needed(t_pm["id"], proj_s, h_repo)
        self.assertTrue(lock_free_in_turn["ok"], "repo_git_lock must NOT be held across backend.run_turn()")

        # _merge_green_pr releases merge_lock BEFORE _finalize_shipped
        t_mg = self.db.create_task(project_id=proj_s["id"], title="Merge lock release", prompt="p")
        self.db.update_task(t_mg["id"], {"status": "watching_ci", "pr_url": "https://gh/pr/2"})
        merge_lock_unlocked = {"ok": False}

        def _check_unlocked(*_a: Any, **_kw: Any) -> dict[str, Any]:
            lk = self.runner._merge_lock_for(proj_s["id"])
            got = lk.acquire(blocking=False)
            if got:
                lk.release()
            merge_lock_unlocked["ok"] = got
            return {"ok": True}

        with (
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value={"ok": True, "state": "OPEN", "merge_state": "CLEAN", "checks_pending": [], "checks_failed": []}),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": True}),
            mock.patch.object(git_ops_mod, "sync_local_default_branch"),
            mock.patch.object(self.runner, "_finalize_shipped", side_effect=_check_unlocked),
        ):
            self.runner._merge_green_pr(t_mg["id"], proj_s, "https://gh/pr/2")
        self.assertTrue(merge_lock_unlocked["ok"], "_merge_green_pr must release merge_lock before _finalize_shipped")

        # --- Fix 17: _schedule_layman_summary under shutdown never aborts _finalize_shipped before remove_worktree ---
        t_sd = self.db.create_task(project_id=proj_s["id"], title="Shutdown summary safe", prompt="p")
        wt_sd, br_sd, _ = ensure_worktree(
            repo=h_repo, worktrees_root=self.runner.worktrees_root, project_id=proj_s["id"], task_id=t_sd["id"], title="sd", default_branch="main"
        )
        self.db.update_task(t_sd["id"], {"status": "shipping", "worktree_path": str(wt_sd), "branch": br_sd})
        with mock.patch.object(self.runner._ops_pool, "submit", side_effect=RuntimeError("cannot schedule new futures after shutdown")):
            res_sd = self.runner._finalize_shipped(t_sd["id"], proj_s, "abc12345", run_deploy=False)
        self.assertTrue(res_sd["ok"])
        self.assertFalse(wt_sd.exists(), "Worktree must still be removed even if _ops_pool is shutting down")

    def test_w3a2b_review_fixes_commit_dirty_and_supersede_fresh_status(self) -> None:
        """Wave 3A-2b review fixes: commit_dirty=False on post-rebase verify & PR rebase, and fresh status re-read in _supersede_stale_release_tasks."""
        repo = _init_repo(self.tmp / "w3a2b-rev-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="w3a2b-rev", verify_cmd="true", ship_mode="auto_merge")

        # 1. _verify_worktree_with_autofix(commit_dirty=False) does NOT commit untracked Stage 3 artifacts,
        #    never matches a stale HEAD verify proof while dirty, and DOES skip when clean.
        t1 = self.db.create_task(project_id=proj["id"], title="No dirty commit", prompt="p")
        wt1, br1, base1 = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t1["id"], title="ndc", default_branch="main"
        )
        (wt1 / "stage3_artifact.tmp").write_text("untracked output\n")
        head_before = subprocess.run(["git", "-C", str(wt1), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        head_tree = subprocess.run(["git", "-C", str(wt1), "rev-parse", "HEAD^{tree}"], check=True, capture_output=True, text=True).stdout.strip()
        self.runner._record_verify_proof(proj["id"], head_tree, "true")

        dirty_runs = {"n": 0}

        def _count_verify(*args: Any, **kwargs: Any) -> tuple[bool, str, int]:
            dirty_runs["n"] += 1
            return True, "ok", 0

        with mock.patch.object(self.runner, "_run_shell_step", side_effect=_count_verify):
            ok, err, interrupted = self.runner._verify_worktree_with_autofix(
                task_id=t1["id"],
                project=proj,
                task=t1,
                wt_dir=wt1,
                verify_cmd="true",
                cancel_ev=threading.Event(),
                proc_holder={},
                commit_dirty=False,
            )
        self.assertTrue(ok, err)
        self.assertFalse(interrupted)
        self.assertEqual(dirty_runs["n"], 1, "Dirty worktree must NOT skip via stale HEAD tree proof")
        head_after = subprocess.run(["git", "-C", str(wt1), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(head_before, head_after, "commit_dirty=False must NOT commit untracked Stage 3 artifacts")
        tracked = subprocess.run(["git", "-C", str(wt1), "ls-files", "stage3_artifact.tmp"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(tracked, "")

        # Once the worktree is clean, commit_dirty=False skips via the HEAD tree proof
        (wt1 / "stage3_artifact.tmp").unlink()
        with mock.patch.object(self.runner, "_run_shell_step", side_effect=AssertionError("Clean worktree should skip via HEAD tree proof")):
            ok_clean, err_clean, int_clean = self.runner._verify_worktree_with_autofix(
                task_id=t1["id"],
                project=proj,
                task=t1,
                wt_dir=wt1,
                verify_cmd="true",
                cancel_ev=threading.Event(),
                proc_holder={},
                commit_dirty=False,
            )
        self.assertTrue(ok_clean, err_clean)
        self.assertFalse(int_clean)

        # Verify shipping post-rebase verify passes commit_dirty=False
        (repo / "README.md").write_text("# Upstream\n")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "upstream", "--no-gpg-sign"], check=True, capture_output=True)
        t_ship = self.db.create_task(project_id=proj["id"], title="Ship commit_dirty false", prompt="p")
        wt_s, br_s, base_s = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_ship["id"], title="scdf", default_branch="main"
        )
        subprocess.run(["git", "-C", str(wt_s), "reset", "--hard", base1], check=True, capture_output=True)
        (wt_s / "package.json").write_text("{}\n")
        subprocess.run(["git", "-C", str(wt_s), "add", "package.json"], check=True)
        subprocess.run(["git", "-C", str(wt_s), "commit", "-m", "add pkg", "--no-gpg-sign"], check=True, capture_output=True)
        self.db.update_task(t_ship["id"], {"status": "ready", "worktree_path": str(wt_s), "branch": br_s, "base_commit": base1})

        seen_verify_kwargs: dict[str, Any] = {}

        def _capture_verify(**kw: Any) -> tuple[bool, str, bool]:
            seen_verify_kwargs.update(kw)
            return True, "", False

        with mock.patch.object(self.runner, "_verify_worktree_with_autofix", side_effect=_capture_verify):
            res_s = self.runner.ship_task_sync(t_ship["id"], push=False, run_deploy=False)
        self.assertTrue(res_s.get("ok"), res_s)
        self.assertIs(seen_verify_kwargs.get("commit_dirty"), False)

        # 2. _remediate_pr_rebase passes commit_dirty=False to start_rebase_onto_target
        t_pr = self.db.create_task(project_id=proj["id"], title="PR rebase no dirty commit", prompt="p")
        wt_pr, br_pr, _ = ensure_worktree(
            repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_pr["id"], title="prrb", default_branch="main"
        )
        self.db.update_task(t_pr["id"], {"status": "watching_ci", "worktree_path": str(wt_pr), "branch": br_pr, "pr_url": "https://gh/pr/5"})
        seen_rebase_kwargs: dict[str, Any] = {}

        def _capture_rebase(**kw: Any) -> dict[str, Any]:
            seen_rebase_kwargs.update(kw)
            return {"ok": True, "target_ref": "main", "has_origin": False, "conflicts": []}

        with (
            mock.patch("workbench.server.shipping.start_rebase_onto_target", side_effect=_capture_rebase),
            mock.patch.object(git_ops_mod, "create_pull_request", return_value={"ok": True, "pr_url": "https://gh/pr/5"}),
        ):
            self.runner._remediate_pr_rebase(t_pr["id"], proj)
        self.assertIs(seen_rebase_kwargs.get("commit_dirty"), False)

        # 3. _supersede_stale_release_tasks re-reads fresh status under self._lock and skips tasks that transitioned to running/shipped
        t_stale = self.db.create_task(project_id=proj["id"], title="Stale release fix", prompt="fix", created_by="swarm-release")
        t_keep = self.db.create_task(project_id=proj["id"], title="Transitioned release fix", prompt="fix", created_by="swarm-release")
        stale_snapshot = self.db.list_supersedable_release_tasks(proj["id"])
        # Simulate t_keep transitioning to 'shipped' after list_supersedable_release_tasks() returned it!
        self.db.update_task(t_keep["id"], {"status": "shipped"})

        with mock.patch.object(self.db, "list_supersedable_release_tasks", return_value=stale_snapshot):
            closed = self.runner._supersede_stale_release_tasks(proj["id"], reason="green checks")

        self.assertIn(t_stale["id"], closed)
        self.assertNotIn(t_keep["id"], closed)
        self.assertEqual(self.db.get_task(t_stale["id"])["status"], "stopped")
        self.assertEqual(self.db.get_task(t_keep["id"])["status"], "shipped", "Must NOT overwrite concurrently transitioned task")


if __name__ == "__main__":
    unittest.main()
