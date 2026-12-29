"""Focused behavioral tests for Wave 3A-1: DAG deadlocks, API races, watchdog/EOF safety, restart recovery, and Codex/agy parity."""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from workbench.server import cli as cli_mod
from workbench.server.api import WorkbenchApp, WorkbenchServer
from workbench.server.backends import (
    AgentBackend,
    AgyBackend,
    BackendRegistry,
    ClaudeBackend,
    CodexBackend,
    TokenUsage,
    TurnResult,
    _clean_env,
    _pid_is_alive,
    _spawn_and_stream,
)
from workbench.server.db import Database
from workbench.server.git_ops import ensure_worktree, get_diff_info, is_commit_strictly_in_branch
from workbench.server.projects import onboard_local_project
from workbench.server.prompts import (
    CLARIFY_SCHEMA,
    SUMMARY_SCHEMA,
    _is_session_error,
    _is_transient_backend_error,
    _normalize_plan,
)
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
    label = "Wave3A1 Fake"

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


class Wave3A1HardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-w3a1-"))
        self.data_dir = self.tmp / "data"
        self.static_dir = self.tmp / "static"
        self.static_dir.mkdir(parents=True, exist_ok=True)
        (self.static_dir / "index.html").write_text("<html>ok</html>")
        self.db = Database(self.data_dir / "workbench.db")
        self.backends = BackendRegistry()
        self.runner = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        self.runner._recovery_backoff_seconds = 0.01
        self.server: WorkbenchServer | None = None

    def tearDown(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None
        else:
            self.runner.shutdown()
            self.db.close()

    def _start_server(self, *, unix_socket: Path | None = None) -> str:
        app = WorkbenchApp(
            db=self.db,
            backends=self.backends,
            runner=self.runner,
            static_dir=self.static_dir,
            data_dir=self.data_dir,
            warmup_stt=False,
        )
        self.server = WorkbenchServer(app, host="127.0.0.1", port=0, unix_socket=unix_socket)
        self.server.start()
        return f"http://127.0.0.1:{self.server.port}"

    def _req(self, base: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, json.loads(raw) if raw else {}

    def _wait_status(self, task_id: str, wanted: set[str], timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = self.db.get_task(task_id)
            if t and t["status"] in wanted:
                return t
            time.sleep(0.04)
        raise AssertionError(f"Task {task_id} did not reach {wanted}; last={self.db.get_task(task_id)}")

    # ------------------------------------------------------------------
    # 1. DAG depends_on Deadlock & Clean 0-File Tasks
    # ------------------------------------------------------------------

    def test_clean_zero_file_auto_merge_task_ships_and_unblocks_wave2_dependent(self) -> None:
        """A clean 0-file auto_merge task transitions to shipped, removes its worktree, and unblocks Wave 2."""
        repo = _init_repo(self.tmp / "repo-0file")
        proj = onboard_local_project(self.db, path=str(repo), name="zero-file-demo", verify_cmd="", ship_mode="auto_merge")
        summary_block = '```summary\n{"headline":"Audit passed cleanly.","what_changed":["Confirmed no changes needed."],"why_it_matters":"Unblocks next step.","status_note":"Done."}\n```'

        class AuditThenEditBackend(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, prompt: str, json_schema: Any = None, **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        structured={
                            "headline": "Done.",
                            "what_changed": ["Completed work."],
                            "why_it_matters": "Ships cleanly.",
                            "status_note": "Verified.",
                        },
                    )
                if "WAVE1_AUDIT" in prompt:
                    # Read-only audit: makes zero repository changes.
                    return TurnResult(ok=True, session_id="s-w1", text=f"Audit complete.\n{summary_block}")
                (cwd / "wave2.txt").write_text("shipped after audit\n")
                subprocess.run(["git", "-C", str(cwd), "add", "wave2.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Wave 2", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="s-w2", text=f"Wave 2 done.\n{summary_block}")

        self.backends._map["agy"] = AuditThenEditBackend()
        parent = self.db.create_task(project_id=proj["id"], title="Swarm Mission", prompt="Audit then edit", mode="swarm")
        self.db.update_task(parent["id"], {"status": "swarming"})
        w1 = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="Wave 1 Audit", prompt="WAVE1_AUDIT")
        w2 = self.db.create_task(
            project_id=proj["id"],
            parent_task_id=parent["id"],
            title="Wave 2 Edit",
            prompt="WAVE2_EDIT",
            depends_on=[w1["id"]],
        )
        self.runner.enqueue(w1["id"], skip_clarify=True)

        w1_done = self._wait_status(w1["id"], {"shipped"})
        self.assertTrue(w1_done["finished_at"])
        self.assertEqual(w1_done["worktree_path"], "")
        self.assertFalse((self.runner.worktrees_root / proj["id"] / w1["id"]).exists())
        msgs = self.db.list_messages(w1["id"])
        self.assertTrue(any("Completed cleanly with no repository changes." in m["content"] for m in msgs))

        w2_done = self._wait_status(w2["id"], {"shipped"})
        self.assertEqual(w2_done["status"], "shipped")
        self.assertTrue((repo / "wave2.txt").is_file())
        parent_done = self._wait_status(parent["id"], {"shipped"})
        self.assertEqual(parent_done["status"], "shipped")

    def test_get_diff_info_detects_mode_only_and_empty_commits(self) -> None:
        """get_diff_info does not misclassify chmod +x mode-only edits or empty commits as empty diffs."""
        repo = _init_repo(self.tmp / "repo-mode")
        wt, _br, base = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id="proj_m",
            task_id="task_m1",
            title="mode-only",
            default_branch="main",
        )
        script = wt / "README.md"
        script.chmod(0o755)
        subprocess.run(["git", "-C", str(wt), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "chmod +x", "--no-gpg-sign"], check=True, capture_output=True)
        diff = get_diff_info(wt, base)
        self.assertTrue(any(f["path"] == "README.md" for f in diff["files"]))
        self.assertEqual(diff["commit_count"], 1)

        wt2, _br2, base2 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id="proj_m",
            task_id="task_m2",
            title="empty-commit",
            default_branch="main",
        )
        subprocess.run(
            ["git", "-C", str(wt2), "commit", "--allow-empty", "-m", "trigger commit", "--no-gpg-sign"],
            check=True,
            capture_output=True,
        )
        diff2 = get_diff_info(wt2, base2)
        self.assertEqual(diff2["commit_count"], 1)
        self.assertEqual(len(diff2["commits"]), 1)

    def test_ready_with_error_blocks_dependents_and_parent_not_stuck_swarming(self) -> None:
        """A ready prerequisite with an error blocks queued dependents; a clean ready prereq unsticks parent from swarming."""
        repo = _init_repo(self.tmp / "repo-dag")
        proj = onboard_local_project(self.db, path=str(repo), name="dag-demo", verify_cmd="", ship_mode="manual")

        # Case A: ready + error -> blocked
        prereq_err = self.db.create_task(project_id=proj["id"], title="Prereq Err", prompt="A")
        dep_a = self.db.create_task(project_id=proj["id"], title="Dep A", prompt="B", depends_on=[prereq_err["id"]])
        self.db.update_task(prereq_err["id"], {"status": "ready", "error": "verify failed"})
        state, ids = self.runner._dependency_state(self.db.get_task(dep_a["id"]))
        self.assertEqual(state, "blocked")
        self.assertEqual(ids, [prereq_err["id"]])
        self.runner._on_task_terminal_state(prereq_err["id"], "ready")
        self.assertEqual(self.db.get_task(dep_a["id"])["status"], "failed")

        # Case B: parent with child1=ready (no error) and child2=queued(depends_on=[child1]) -> parent moves to ready
        parent = self.db.create_task(project_id=proj["id"], title="Manual Swarm", prompt="P", mode="swarm")
        self.db.update_task(parent["id"], {"status": "swarming"})
        c1 = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="C1", prompt="C1")
        c2 = self.db.create_task(
            project_id=proj["id"],
            parent_task_id=parent["id"],
            title="C2",
            prompt="C2",
            depends_on=[c1["id"]],
        )
        self.db.update_task(c1["id"], {"status": "ready", "error": ""})
        self.runner._sync_parent_mission_by_id(parent["id"])
        self.assertEqual(self.db.get_task(parent["id"])["status"], "ready")

    def test_delete_task_fails_dependents_for_ready_prereq_and_cascades_swarm_children(self) -> None:
        """DELETE /api/tasks/<id> notifies dependents even for ready prereqs and cascade-deletes Swarm children."""
        repo = _init_repo(self.tmp / "repo-del")
        proj = onboard_local_project(self.db, path=str(repo), name="del-demo", verify_cmd="", ship_mode="manual")
        base = self._start_server()

        # Deleting a ready prerequisite (stop_task returns False) still fails its queued dependent
        prereq = self.db.create_task(project_id=proj["id"], title="Ready Prereq", prompt="P")
        dep = self.db.create_task(project_id=proj["id"], title="Dependent", prompt="D", depends_on=[prereq["id"]])
        self.db.update_task(prereq["id"], {"status": "ready"})
        code, body = self._req(base, "DELETE", f"/api/tasks/{prereq['id']}")
        self.assertEqual(code, 200)
        self.assertTrue(body.get("ok"))
        self.assertEqual(self.db.get_task(dep["id"])["status"], "failed")

        # Deleting a Swarm parent cascade-stops, cleans worktrees, and deletes children
        parent = self.db.create_task(project_id=proj["id"], title="Swarm Parent", prompt="S", mode="swarm")
        child = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="Child 1", prompt="C")
        wt, br, _base_sha = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=child["id"],
            title=child["title"],
            default_branch="main",
        )
        self.db.update_task(child["id"], {"worktree_path": str(wt), "branch": br})
        self.runner.set_ephemeral_env(child["id"], {"SECRET_KEY": "val"})

        code2, body2 = self._req(base, "DELETE", f"/api/tasks/{parent['id']}")
        self.assertEqual(code2, 200)
        self.assertTrue(body2.get("ok"))
        self.assertIsNone(self.db.get_task(parent["id"]))
        self.assertIsNone(self.db.get_task(child["id"]))
        self.assertFalse(wt.exists())
        self.assertIsNone(self.runner._get_ephemeral_env(child["id"]))

    # ------------------------------------------------------------------
    # 2. Task Lifecycle API Races & SQLite Guards
    # ------------------------------------------------------------------

    def test_interrupt_and_requeue_preserves_ephemeral_env_and_never_fails_dag_dependents(self) -> None:
        """POST /message while running cancels atomically without stopping, preserves ephemeral_env, and keeps DAG sibling alive."""
        repo = _init_repo(self.tmp / "repo-requeue")
        proj = onboard_local_project(self.db, path=str(repo), name="requeue-demo", verify_cmd="", ship_mode="manual")
        base = self._start_server()

        turn1_started = threading.Event()
        seen_turns: list[dict[str, Any]] = []

        class BlockingBackend(_BaseFakeBackend):
            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                cancel_event: threading.Event | None = None,
                extra_env: dict[str, str] | None = None,
                json_schema: Any = None,
                **kwargs: Any,
            ) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        structured={"headline": "Ok.", "what_changed": ["Updated."], "why_it_matters": "Ok.", "status_note": "Ok."},
                    )
                seen_turns.append({"prompt": prompt, "extra_env": dict(extra_env or {})})
                if len(seen_turns) == 1:
                    turn1_started.set()
                    if cancel_event is not None:
                        cancel_event.wait(timeout=5.0)
                    return TurnResult(ok=False, error="Stopped by user", exit_code=-15)
                (cwd / "followup.txt").write_text("from turn 2\n")
                subprocess.run(["git", "-C", str(cwd), "add", "followup.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "turn 2", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="s-2", text="Done with follow-up.")

        self.backends._map["agy"] = BlockingBackend()
        task = self.db.create_task(project_id=proj["id"], title="Active Task", prompt="Initial work")
        dependent = self.db.create_task(project_id=proj["id"], title="Wave 2 Sibling", prompt="Wait", depends_on=[task["id"]])
        self.runner.set_ephemeral_env(task["id"], {"RUNTIME_TOKEN": "ephemeral-secret"})
        self.runner.enqueue(task["id"], skip_clarify=True)
        self.assertTrue(turn1_started.wait(timeout=5.0))

        # Send follow-up message while turn 1 is actively running
        code, resp = self._req(base, "POST", f"/api/tasks/{task['id']}/message", {"content": "Please also add tests"})
        self.assertEqual(code, 200, resp)
        self.assertTrue(resp.get("ok"))

        done = self._wait_status(task["id"], {"ready"})
        self.assertEqual(done["status"], "ready")
        self.assertEqual(len(seen_turns), 2)
        self.assertIn("Please also add tests", seen_turns[1]["prompt"])
        self.assertEqual(seen_turns[1]["extra_env"].get("RUNTIME_TOKEN"), "ephemeral-secret")
        # DAG dependent must remain queued — NEVER cascade-failed!
        self.assertEqual(self.db.get_task(dependent["id"])["status"], "queued")

        # /approve rejects disallowed status (ready) with 409
        code_app, _ = self._req(base, "POST", f"/api/tasks/{task['id']}/approve", {})
        self.assertEqual(code_app, 409)

    def test_retry_answer_archive_guards_and_mutual_exclusion(self) -> None:
        """Validate 409 on retry/archive, answer task_id scoping & schema validation, open question dismissal, and shipping mutex."""
        repo = _init_repo(self.tmp / "repo-api")
        proj = onboard_local_project(self.db, path=str(repo), name="api-demo", verify_cmd="", ship_mode="manual")
        base = self._start_server()

        # 1. /retry 409 on shipped or active/shipping tasks
        t_shipped = self.db.create_task(project_id=proj["id"], title="Shipped", prompt="S")
        self.db.update_task(t_shipped["id"], {"status": "shipped"})
        c1, _ = self._req(base, "POST", f"/api/tasks/{t_shipped['id']}/retry", {})
        self.assertEqual(c1, 409)

        t_ship = self.db.create_task(project_id=proj["id"], title="Shipping", prompt="S")
        self.db.update_task(t_ship["id"], {"status": "shipping"})
        c2, _ = self._req(base, "POST", f"/api/tasks/{t_ship['id']}/retry", {})
        self.assertEqual(c2, 409)

        # /archive rejects shipping task with 409
        c_arch_ship, _ = self._req(base, "POST", f"/api/tasks/{t_ship['id']}/archive", {"archived": True})
        self.assertEqual(c_arch_ship, 409)

        # /archive stops an active/queued task before archiving
        t_q = self.db.create_task(project_id=proj["id"], title="Queued", prompt="Q")
        c_arch_q, body_arch_q = self._req(base, "POST", f"/api/tasks/{t_q['id']}/archive", {"archived": True})
        self.assertEqual(c_arch_q, 200)
        self.assertTrue(body_arch_q["archived"])
        self.assertEqual(self.db.get_task(t_q["id"])["status"], "stopped")

        # 2. /answer scoping, validation, and status guard
        t_a = self.db.create_task(project_id=proj["id"], title="Task A", prompt="A")
        t_b = self.db.create_task(project_id=proj["id"], title="Task B", prompt="B")
        self.db.update_task(t_a["id"], {"status": "needs_input"})
        self.db.update_task(t_b["id"], {"status": "needs_input"})
        qa = self.db.add_questions(t_a["id"], [{"question": "Q A?", "options": ["Yes", "No"]}], project_id=proj["id"])
        qb = self.db.add_questions(t_b["id"], [{"question": "Q B?", "options": ["Yes", "No"]}], project_id=proj["id"])

        # Task A trying to answer Task B's question must fail with 400 and leave Task B's question unanswered
        c_cross, _ = self._req(base, "POST", f"/api/tasks/{t_a['id']}/answer", {"answers": {qb[0]["id"]: "Yes"}})
        self.assertEqual(c_cross, 400)
        self.assertEqual(len(self.db.list_questions(task_id=t_b["id"], only_open=True)), 1)

        # Invalid payload shapes return 400
        c_bad1, _ = self._req(base, "POST", f"/api/tasks/{t_a['id']}/answer", {"answers": ["not-a-dict"]})  # type: ignore[dict-item]
        self.assertEqual(c_bad1, 400)
        c_bad2, _ = self._req(base, "POST", f"/api/tasks/{t_a['id']}/answer", {"answers": {qa[0]["id"]: 123}})  # type: ignore[dict-item]
        self.assertEqual(c_bad2, 400)
        c_bad3, _ = self._req(base, "POST", f"/api/tasks/{t_a['id']}/answer", {"answers": {}})
        self.assertEqual(c_bad3, 400)

        # Answering on a ready task does NOT enqueue it
        t_ready = self.db.create_task(project_id=proj["id"], title="Ready Task", prompt="R")
        self.db.update_task(t_ready["id"], {"status": "ready"})
        qr = self.db.add_questions(t_ready["id"], [{"question": "Stale?", "options": ["Ok"]}], project_id=proj["id"])
        with mock.patch.object(self.runner, "enqueue", return_value=True) as mock_enq:
            c_ready_ans, _ = self._req(base, "POST", f"/api/tasks/{t_ready['id']}/answer", {"answers": {qr[0]["id"]: "Ok"}})
            self.assertEqual(c_ready_ans, 200)
            mock_enq.assert_not_called()

        # /retry dismisses open questions on failed task
        t_fail = self.db.create_task(project_id=proj["id"], title="Failed Task", prompt="F")
        self.db.add_questions(t_fail["id"], [{"question": "Old Q?", "options": ["A"]}], project_id=proj["id"])
        self.db.update_task(t_fail["id"], {"status": "failed", "error": "boom"})
        with mock.patch.object(self.runner, "enqueue", return_value=True):
            c_retry, _ = self._req(base, "POST", f"/api/tasks/{t_fail['id']}/retry", {})
            self.assertEqual(c_retry, 200)
        qs_after = self.db.list_questions(task_id=t_fail["id"])
        self.assertTrue(all(q["answer"] for q in qs_after))

        # 3. Mutual exclusion between _active and _shipping_active | _shipping_inflight | _ci_remediating
        t_mx = self.db.create_task(project_id=proj["id"], title="Mutex Task", prompt="M")
        wt_mx, br_mx, _ = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t_mx["id"],
            title=t_mx["title"],
            default_branch="main",
        )
        self.db.update_task(t_mx["id"], {"worktree_path": str(wt_mx), "branch": br_mx})
        with self.runner._lock:
            self.runner._shipping_active.add(t_mx["id"])
        try:
            self.assertFalse(self.runner.enqueue(t_mx["id"], skip_clarify=True))
        finally:
            with self.runner._lock:
                self.runner._shipping_active.discard(t_mx["id"])

        with self.runner._lock:
            self.runner._active.add(t_mx["id"])
        try:
            ship_res = self.runner.start_ship_async(t_mx["id"])
            self.assertFalse(ship_res["ok"])
        finally:
            with self.runner._lock:
                self.runner._active.discard(t_mx["id"])

    def test_db_archived_counts_status_ordering_nested_tx_and_events_index(self) -> None:
        """Archived tasks/projects excluded from active/shipping counts; swarming/watching_ci ranked; nested tx savepoints & index exist."""
        repo1 = _init_repo(self.tmp / "repo-db1")
        repo2 = _init_repo(self.tmp / "repo-db2")
        p1 = onboard_local_project(self.db, path=str(repo1), name="active-proj")
        p2 = onboard_local_project(self.db, path=str(repo2), name="archived-proj")

        t_live_ship = self.db.create_task(project_id=p1["id"], title="Live Ship", prompt="x")
        self.db.update_task(t_live_ship["id"], {"status": "shipping"})
        t_arch_ship = self.db.create_task(project_id=p1["id"], title="Arch Ship", prompt="x")
        self.db.update_task(t_arch_ship["id"], {"status": "shipping", "archived": 1})
        t_arch_proj = self.db.create_task(project_id=p2["id"], title="Arch Proj Ship", prompt="x")
        self.db.update_task(t_arch_proj["id"], {"status": "shipping"})
        self.db.update_project(p2["id"], {"archived": 1})

        self.assertEqual(self.db.count_shipping_tasks(), 1)
        self.assertEqual(self.db.count_active_tasks(), 1)

        # list_tasks CASE ordering puts swarming (2) & watching_ci (6) ahead of queued (7) & ready (8)
        t_ready = self.db.create_task(project_id=p1["id"], title="Ready", prompt="x")
        self.db.update_task(t_ready["id"], {"status": "ready"})
        t_queued = self.db.create_task(project_id=p1["id"], title="Queued", prompt="x")
        t_watch = self.db.create_task(project_id=p1["id"], title="WatchCI", prompt="x")
        self.db.update_task(t_watch["id"], {"status": "watching_ci"})
        t_swarm = self.db.create_task(project_id=p1["id"], title="Swarm", prompt="x")
        self.db.update_task(t_swarm["id"], {"status": "swarming"})

        ordered_ids = [t["id"] for t in self.db.list_tasks(project_id=p1["id"])]
        self.assertLess(ordered_ids.index(t_swarm["id"]), ordered_ids.index(t_watch["id"]))
        self.assertLess(ordered_ids.index(t_watch["id"]), ordered_ids.index(t_queued["id"]))
        self.assertLess(ordered_ids.index(t_queued["id"]), ordered_ids.index(t_ready["id"]))

        # Nested tx() uses SAVEPOINT: inner rollback does not break outer commit
        with self.db.tx() as outer_conn:
            outer_conn.execute(
                "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                ("outer_ok", '"yes"', "2026-01-01T00:00:00Z"),
            )
            with self.assertRaises(RuntimeError):
                with self.db.tx() as inner_conn:
                    inner_conn.execute(
                        "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                        ("inner_rolled_back", '"no"', "2026-01-01T00:00:00Z"),
                    )
                    raise RuntimeError("abort inner")
        self.assertEqual(self.db.get_setting("outer_ok"), "yes")
        self.assertIsNone(self.db.get_setting("inner_rolled_back"))

        # idx_events_kind_task index exists
        idxs = {r["name"] for r in self.db.query_all("PRAGMA index_list(events)")}
        self.assertIn("idx_events_kind_task", idxs)

    # ------------------------------------------------------------------
    # 3. Watchdog, stdout EOF Deadlocks, Orphan Kills, shutdown() & cli/api
    # ------------------------------------------------------------------

    def test_spawn_and_stream_utf8_replace_bounded_stderr_and_non_tool_stderr_spam(self) -> None:
        """_spawn_and_stream handles non-UTF8 bytes, bounds stderr to ~64KiB, and ignores non-tool stderr spam for liveness."""
        bad_bytes_script = self.tmp / "bad_bytes.py"
        bad_bytes_script.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "sys.stdout.buffer.write(b'hello\\xff\\xfeworld\\n')\n"
            "sys.stdout.buffer.flush()\n"
            "sys.stderr.buffer.write(b'A' * 100000 + b'\\nTAIL_MARKER\\n')\n"
            "sys.stderr.buffer.flush()\n"
        )
        lines: list[str] = []
        rc, stderr_text, _ = _spawn_and_stream(
            [sys.executable, str(bad_bytes_script)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=10,
            on_line=lines.append,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(lines), 1)
        self.assertIn("TAIL_MARKER", stderr_text)
        self.assertLessEqual(len(stderr_text), 70_000)

        # Repetitive stderr spam when tool_active=False must NOT keep a hung turn alive
        spam_script = self.tmp / "stderr_spam.py"
        spam_script.write_text(
            "#!/usr/bin/env python3\n"
            "import sys, time\n"
            "while True:\n"
            "    sys.stderr.write('retrying...\\n')\n"
            "    sys.stderr.flush()\n"
            "    time.sleep(0.1)\n"
        )
        rc2, err2, dur2 = _spawn_and_stream(
            [sys.executable, str(spam_script)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=15,
            on_line=lambda _l: None,
            idle_timeout_seconds=1,
            is_tool_active=lambda: False,
        )
        self.assertEqual(rc2, -9)
        self.assertIn("Stalled", err2)
        self.assertLess(dur2, 6.0)

    def test_spawn_and_stream_stdout_eof_deadlock_kills_sigterm_ignoring_grandchild(self) -> None:
        """When leader exits leaving a SIGTERM-ignoring grandchild holding stdout open, watchdog kills it after EOF grace."""
        pid_file = self.tmp / "grandchild.pid"
        leader = self.tmp / "eof_leader.py"
        leader.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, subprocess, sys\n"
            "gc_code = (\n"
            "    'import signal, time; '\n"
            "    'signal.signal(signal.SIGTERM, signal.SIG_IGN); '\n"
            "    'time.sleep(60)'\n"
            ")\n"
            "p = subprocess.Popen([sys.executable, '-c', gc_code])\n"
            f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))\n"
            "print('LEADER_DONE', flush=True)\n"
        )
        lines: list[str] = []
        rc, _err, dur = _spawn_and_stream(
            [sys.executable, str(leader)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=20,
            on_line=lines.append,
            eof_grace_seconds=0.3,
        )
        self.assertIn("LEADER_DONE", lines)
        self.assertEqual(rc, 0)
        self.assertLess(dur, 8.0)
        gc_pid = int(pid_file.read_text().strip())
        time.sleep(0.1)
        self.assertFalse(_pid_is_alive(gc_pid), f"Grandchild {gc_pid} should have been SIGKILLed")

    def test_watchdog_gating_consecutive_probes_external_cancel_and_nondict_guards(self) -> None:
        """Non-tool turns never extend on children; tool turns tolerate brief sleep across <N probes; external cancel & non-dict JSON safe."""
        # 1. Non-tool turn with a busy child MUST still stall at idle_timeout_seconds (no descendant extension)
        non_tool_busy = self.tmp / "non_tool_busy.py"
        non_tool_busy.write_text(
            "#!/usr/bin/env python3\n"
            "import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; end=time.monotonic()+20; x=0\\nwhile time.monotonic()<end: x=(x+1)%997'])\n"
            "p.wait()\n"
        )
        rc_nt, err_nt, dur_nt = _spawn_and_stream(
            [sys.executable, str(non_tool_busy)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=20,
            on_line=lambda _l: None,
            idle_timeout_seconds=1,
            tool_idle_timeout_seconds=1,
            active_tool_idle_timeout_seconds=15,
            is_tool_active=lambda: False,
            descendant_probe_interval=0.25,
        )
        self.assertEqual(rc_nt, -9)
        self.assertIn("Stalled", err_nt)
        self.assertLess(dur_nt, 5.0)

        # 2. Tool turn whose child sleeps briefly across 1-2 probes then finishes survives when stall_consecutive_probes=5
        brief_sleep_tool = self.tmp / "brief_sleep_tool.py"
        brief_sleep_tool.write_text(
            "#!/usr/bin/env python3\n"
            "import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(1.4)'])\n"
            "p.wait()\n"
            "print('RECOVERED_AFTER_IO_WAIT', flush=True)\n"
        )
        lines: list[str] = []
        rc_ok, err_ok, _ = _spawn_and_stream(
            [sys.executable, str(brief_sleep_tool)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=15,
            on_line=lines.append,
            idle_timeout_seconds=0.5,
            tool_idle_timeout_seconds=0.5,
            active_tool_idle_timeout_seconds=10,
            is_tool_active=lambda: True,
            descendant_probe_interval=0.35,
            stall_consecutive_probes=5,
        )
        self.assertEqual(rc_ok, 0, f"Transient I/O wait should survive <5 probes: {err_ok}")
        self.assertIn("RECOVERED_AFTER_IO_WAIT", lines)

        # 3. External cancel race + on_line exception safety
        cancel_ev = threading.Event()
        cancel_ev.set()
        rc_c, err_c, _ = _spawn_and_stream(
            [sys.executable, "-c", "print('hi', flush=True)"],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=10,
            on_line=lambda _l: (_ for _ in ()).throw(RuntimeError("callback boom")),
            cancel_event=cancel_ev,
        )
        self.assertEqual(rc_c, -15)
        self.assertEqual(err_c, "Stopped by user")

        # 4. Non-dict JSON lines safely ignored across all 3 backends
        for cls, final_json in (
            (AgyBackend, json.dumps({"event": "result", "result": {"conversation_id": "a1", "status": "SUCCESS", "response": "ok"}})),
            (ClaudeBackend, json.dumps({"type": "result", "session_id": "c1", "result": "ok", "is_error": False})),
            (CodexBackend, json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "ok"}})),
        ):
            fake = self.tmp / f"fake_nondict_{cls.id}.py"
            fake.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "_ = sys.stdin.read()\n"
                "for ln in ['null', '[1,2,3]', '\"str\"', '42', '{\"step_update\": 123, \"message\": \"bad\", \"item\": []}']:\n"
                "    print(ln, flush=True)\n"
                f"print({final_json!r}, flush=True)\n"
            )
            fake.chmod(0o755)
            b = cls()
            b.binary = lambda f=str(fake): f  # type: ignore[method-assign]
            res = b.run_turn(cwd=self.tmp, prompt="hi", timeout_seconds=10)
            self.assertTrue(res.ok, f"{cls.id} failed on non-dict lines: {res.error}")

    def test_deep_thinking_idle_timeout_and_shutdown_sigkill_and_clock_flush(self) -> None:
        """Deep-thinking models get 600s idle timeout; shutdown() SIGKILLs stubborn procs, joins CI thread, and flushes clocks."""
        self.assertEqual(TaskRunner._execution_idle_timeout_seconds("gemini-4-carbon-high", "high"), 600)
        self.assertEqual(TaskRunner._execution_idle_timeout_seconds("gemini-4-neon-xhigh", "medium"), 600)
        self.assertEqual(TaskRunner._execution_idle_timeout_seconds("gemini-4-neon-low", "low"), 300)

        repo = _init_repo(self.tmp / "repo-shut")
        proj = onboard_local_project(self.db, path=str(repo), name="shut-demo")
        task = self.db.create_task(project_id=proj["id"], title="Clocked", prompt="work")
        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.db.update_task(task["id"], {"status": "running", "active_since": past, "active_seconds": 0.0})

        stubborn = subprocess.Popen(
            [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"],
            start_new_session=True,
        )
        with self.runner._lock:
            self.runner._procs[task["id"]] = {"proc": stubborn}
        self.runner.shutdown()
        self.assertIsNotNone(stubborn.poll(), "shutdown() must escalate SIGTERM-ignoring proc to SIGKILL")
        self.assertFalse(self.runner._ci_thread.is_alive())
        t_after = self.db.get_task(task["id"])
        assert t_after is not None
        self.assertEqual(t_after["active_since"], "")
        self.assertGreaterEqual(float(t_after["active_seconds"]), 9.0)

    def test_unix_socket_inode_guard_and_cli_signal_registration_order(self) -> None:
        """WorkbenchServer.stop() only unlinks unix_socket when inode matches; cli.py registers signals before server.start()."""
        sock_dir = Path(tempfile.mkdtemp(prefix="wbs-"))
        sock_path = sock_dir / "guest.sock"
        try:
            self._start_server(unix_socket=sock_path)
            assert self.server is not None
            self.assertTrue(sock_path.exists())
            # Simulate a newer server instance replacing the socket path with a new inode
            sock_path.unlink()
            sock_path.write_text("replacement-socket-inode")
            new_ino = sock_path.stat().st_ino

            self.server.stop()
            self.server = None
            self.assertTrue(sock_path.exists(), "Old server.stop() must NOT unlink replacement socket with different inode")
            self.assertEqual(sock_path.stat().st_ino, new_ino)
        finally:
            try:
                sock_path.unlink(missing_ok=True)
                sock_dir.rmdir()
            except OSError:
                pass

        # Verify cli.py registers SIGINT/SIGTERM before server.start() and calls server.stop() even if start() raises
        order: list[str] = []

        class _FakeServer:
            port = 27184

            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def start(self) -> None:
                order.append("start")
                raise RuntimeError("boom during start")

            def stop(self) -> None:
                order.append("stop")

        with (
            mock.patch.object(cli_mod.signal, "signal", side_effect=lambda s, _h: order.append(f"sig:{s}")),
            mock.patch.object(cli_mod, "WorkbenchServer", _FakeServer),
            mock.patch.object(cli_mod, "seed_from_legacy_fleet"),
        ):
            with self.assertRaises(RuntimeError):
                cli_mod.main(["--data-dir", str(self.tmp / "cli-data"), "--port", "0"])
        self.assertIn("start", order)
        self.assertIn("stop", order)
        self.assertLess(order.index(f"sig:{signal.SIGTERM}"), order.index("start"))
        self.assertGreater(order.index("stop"), order.index("start"))

    # ------------------------------------------------------------------
    # 4. Restart Recovery Prompt Preservation, Model Resolution & Codex Parity
    # ------------------------------------------------------------------

    def test_recovery_preserves_full_fresh_prompt_and_conflict_turn_does_not_overwrite_session_or_model(self) -> None:
        """Fresh-session fallback preserves full prompt/plan/Q&A; save_session=False protects task.model & task.session_id."""
        repo = _init_repo(self.tmp / "repo-fresh")
        proj = onboard_local_project(self.db, path=str(repo), name="fresh-demo", verify_cmd="", ship_mode="manual")
        seen_prompts: list[tuple[str, str]] = []

        class SessionFailThenSucceedBackend(_BaseFakeBackend):
            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                session_id: str = "",
                json_schema: Any = None,
                on_event: Any = None,
                **kwargs: Any,
            ) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        structured={"headline": "Ok.", "what_changed": ["Done."], "why_it_matters": "Ok.", "status_note": "Ok."},
                    )
                seen_prompts.append((session_id, prompt))
                if session_id == "old-expired-sid":
                    return TurnResult(ok=False, error="session old-expired-sid not found", exit_code=1)
                if on_event:
                    on_event({"type": "init", "session_id": "fresh-sid-2", "model": "gemini-4-neon-medium"})
                (cwd / "out.txt").write_text("ok\n")
                subprocess.run(["git", "-C", str(cwd), "add", "out.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "done", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="fresh-sid-2", text="Done.")

        self.backends._map["agy"] = SessionFailThenSucceedBackend()
        task = self.db.create_task(
            project_id=proj["id"],
            title="Important Feature",
            prompt="ORIGINAL_REQUIREMENT_XYZ",
            model="gemini-4-neon-high",
        )
        qs = self.db.add_questions(task["id"], [{"question": "Which region?", "options": ["US", "EU"]}], project_id=proj["id"])
        self.db.answer_question(qs[0]["id"], "EU", answered_by="owner", task_id=task["id"])
        self.db.update_task(task["id"], {"plan_text": "APPROVED_PLAN_STEPS_123", "session_id": "old-expired-sid"})

        self.runner.enqueue(task["id"], skip_clarify=True, follow_up_prompt="FOLLOW_UP_CONTINUATION")
        self._wait_status(task["id"], {"ready"})
        self.assertEqual(len(seen_prompts), 2)
        self.assertEqual(seen_prompts[0][0], "old-expired-sid")
        self.assertEqual(seen_prompts[1][0], "")
        fresh_prompt_sent = seen_prompts[1][1]
        self.assertIn("ORIGINAL_REQUIREMENT_XYZ", fresh_prompt_sent)
        self.assertIn("APPROVED_PLAN_STEPS_123", fresh_prompt_sent)
        self.assertIn("EU", fresh_prompt_sent)
        self.assertIn("FOLLOW_UP_CONTINUATION", fresh_prompt_sent)

        # Now verify save_session=False never overwrites task.model or task.session_id
        self.db.update_task(task["id"], {"model": "gemini-4-carbon-high", "session_id": "keep-this-sid"})
        res, _ = self.runner._run_turn_with_recovery(
            task_id=task["id"],
            project_id=proj["id"],
            backend=SessionFailThenSucceedBackend(),
            cwd=repo,
            prompt="resolve conflict",
            session_id="",
            model="gemini-4-carbon-high",
            effort="medium",
            timeout_seconds=60,
            cancel_ev=threading.Event(),
            proc_holder={},
            save_session=False,
        )
        self.assertTrue(res.ok)
        after = self.db.get_task(task["id"])
        assert after is not None
        self.assertEqual(after["model"], "gemini-4-carbon-high")
        self.assertEqual(after["session_id"], "keep-this-sid")

    def test_resume_interrupted_fixes_and_plan_mode_never_bypasses_on_triage_error(self) -> None:
        """resume_interrupted checks pr_url before worktree, uses strict commit check, preserves swarm-release skip_clarify, reconciles clocks; plan mode never bypasses."""
        repo = _init_repo(self.tmp / "repo-res")
        proj = onboard_local_project(self.db, path=str(repo), name="res-demo", verify_cmd="", ship_mode="manual")

        # 1. shipping + pr_url + existing worktree -> transitions to watching_ci (NOT ship_task_sync!)
        t_pr = self.db.create_task(project_id=proj["id"], title="PR Shipping", prompt="P")
        wt_pr, br_pr, _ = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t_pr["id"],
            title=t_pr["title"],
            default_branch="main",
        )
        self.db.update_task(
            t_pr["id"],
            {"status": "shipping", "pr_url": "https://github.com/org/repo/pull/42", "worktree_path": str(wt_pr), "branch": br_pr},
        )

        # 2. shipping + missing worktree + nonexistent/GC'd commit -> NOT falsely marked shipped!
        t_gc = self.db.create_task(project_id=proj["id"], title="GC Commit", prompt="G")
        self.db.update_task(
            t_gc["id"],
            {"status": "shipping", "head_commit": "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef", "worktree_path": ""},
        )
        self.assertFalse(is_commit_strictly_in_branch(repo, "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef", "HEAD"))

        # 3. queued swarm-release task preserves skip_clarify=True
        t_rel = self.db.create_task(project_id=proj["id"], title="Release Fix", prompt="Fix CI", created_by="swarm-release")

        # 4. stale active_since reconciled up to updated_at (not now!)
        t_clk = self.db.create_task(project_id=proj["id"], title="Stale Clock", prompt="C")
        t0 = "2026-01-01T00:00:00.000000Z"
        t1 = "2026-01-01T00:01:00.000000Z"
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'ready', active_seconds = 5.0, active_since = ?, updated_at = ? WHERE id = ?",
                (t0, t1, t_clk["id"]),
            )

        enq_calls: list[tuple[str, dict[str, Any]]] = []
        with mock.patch.object(self.runner, "enqueue", side_effect=lambda tid, **kw: enq_calls.append((tid, kw)) or True):
            self.runner.resume_interrupted()

        self.assertEqual(self.db.get_task(t_pr["id"])["status"], "watching_ci")
        self.assertEqual(self.db.get_task(t_gc["id"])["status"], "ready")
        rel_call = [kw for tid, kw in enq_calls if tid == t_rel["id"]]
        self.assertEqual(len(rel_call), 1)
        self.assertTrue(rel_call[0].get("skip_clarify"))

        clk_after = self.db.get_task(t_clk["id"])
        assert clk_after is not None
        self.assertEqual(clk_after["active_since"], "")
        # Should be 5.0 + 60.0 = 65.0s (NOT thousands of hours up to `now`!)
        self.assertAlmostEqual(float(clk_after["active_seconds"]), 65.0, places=1)

        # 5. mode="plan" task MUST NOT bypass into Stage 2 when Stage 1 triage fails
        stage2_called = False

        class FailingTriageBackend(_BaseFakeBackend):
            def run_turn(self, *, read_only: bool = False, **kwargs: Any) -> TurnResult:
                nonlocal stage2_called
                if not read_only:
                    stage2_called = True
                return TurnResult(ok=False, error="backend error 500", exit_code=1)

        self.backends._map["agy"] = FailingTriageBackend()
        t_plan = self.db.create_task(project_id=proj["id"], title="Plan Only", prompt="Plan this", mode="plan")
        self.runner.enqueue(t_plan["id"], skip_clarify=False)
        plan_done = self._wait_status(t_plan["id"], {"failed"})
        self.assertEqual(plan_done["status"], "failed")
        self.assertFalse(stage2_called, "mode='plan' must NEVER bypass failed triage into Stage 2 execution")

    def test_agy_model_resolution_claude_codex_parity_and_prompt_helpers(self) -> None:
        """Verify Agy model fallback, Claude effort='none'/cache_creation_input_tokens, Codex parity, schemas, and regexes."""
        # 1. AgyBackend._resolve_model_and_effort with _models_cache=None never fabricates nonexistent IDs
        agy = AgyBackend()
        agy._models_cache = None
        self.assertEqual(agy._resolve_model_and_effort("gemini-helium-high", "low"), ("gemini-helium-high", ""))
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-high", "low"), ("gemini-4-neon-low", ""))
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-carbon-high", "low"), ("gemini-4-carbon-low", ""))

        # 2. _clean_env sets GIT_TERMINAL_PROMPT=0
        self.assertEqual(_clean_env().get("GIT_TERMINAL_PROMPT"), "0")

        # 3. ClaudeBackend ignores effort='none' and adds cache_creation_input_tokens to input_tokens
        cl_argv_file = self.tmp / "cl_argv.json"
        fake_cl = self.tmp / "fake_cl_w3a1.py"
        fake_cl.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "_ = sys.stdin.read()\n"
            f"pathlib.Path({str(cl_argv_file)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "print(json.dumps({'type':'result','session_id':'cl-1','result':'ok','is_error':False,"
            "'usage':{'input_tokens':100,'cache_creation_input_tokens':250,'cache_read_input_tokens':40,'output_tokens':25},'total_cost_usd':0.02}), flush=True)\n"
        )
        fake_cl.chmod(0o755)
        cl = ClaudeBackend()
        cl.binary = lambda: str(fake_cl)  # type: ignore[method-assign]
        res_cl = cl.run_turn(cwd=self.tmp, prompt="hi", effort="none")
        self.assertTrue(res_cl.ok)
        self.assertNotIn("--effort", json.loads(cl_argv_file.read_text()))
        self.assertEqual(res_cl.usage.input_tokens, 350)
        self.assertEqual(res_cl.usage.cache_read_tokens, 40)

        # 4. CodexBackend: reasoning effort, --skip-git-repo-check, --output-schema on resume, error/turn.failed, exit_code/error on tools
        cx_argv_file = self.tmp / "cx_argv.json"
        fake_cx = self.tmp / "fake_cx_w3a1.py"
        fake_cx.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "_ = sys.stdin.read()\n"
            f"pathlib.Path({str(cx_argv_file)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "print(json.dumps({'type':'item.completed','item':{'id':'cmd1','type':'command_execution','command':'pytest','exit_code':2,'aggregated_output':'FAIL'}}), flush=True)\n"
            "print(json.dumps({'type':'turn.failed','error':{'message':'Model quota exceeded'}}), flush=True)\n"
        )
        fake_cx.chmod(0o755)
        cx = CodexBackend()
        cx.binary = lambda: str(fake_cx)  # type: ignore[method-assign]
        seen_events: list[dict[str, Any]] = []
        res_cx = cx.run_turn(
            cwd=self.tmp,
            prompt="check",
            session_id="prev-thread-1",
            effort="high",
            json_schema=SUMMARY_SCHEMA,
            on_event=seen_events.append,
        )
        argv_cx = json.loads(cx_argv_file.read_text())
        self.assertIn("--skip-git-repo-check", argv_cx)
        self.assertIn("--output-schema", argv_cx)
        self.assertIn("-c", argv_cx)
        self.assertEqual(argv_cx[argv_cx.index("-c") + 1], "model_reasoning_effort=high")
        self.assertFalse(res_cx.ok)
        self.assertIn("Model quota exceeded", res_cx.error)
        tool_evs = [e for e in seen_events if e.get("type") == "tool"]
        self.assertEqual(len(tool_evs), 1)
        self.assertEqual(tool_evs[0].get("exit_code"), 2)
        self.assertIsNotNone(tool_evs[0].get("error"))

        # Also test Codex `error` JSONL event
        fake_cx_err = self.tmp / "fake_cx_err.py"
        fake_cx_err.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "_ = sys.stdin.read()\n"
            "print(json.dumps({'type':'error','message':'Stream failed hard'}), flush=True)\n"
        )
        fake_cx_err.chmod(0o755)
        cx.binary = lambda: str(fake_cx_err)  # type: ignore[method-assign]
        res_cx_err = cx.run_turn(cwd=self.tmp, prompt="check")
        self.assertFalse(res_cx_err.ok)
        self.assertIn("Stream failed hard", res_cx_err.error)

        # 5. CLARIFY_SCHEMA & SUMMARY_SCHEMA strict OpenAI/Codex schema compliance
        def _assert_strict_objects(schema: dict[str, Any]) -> None:
            if schema.get("type") == "object":
                self.assertIs(schema.get("additionalProperties"), False)
                props = set((schema.get("properties") or {}).keys())
                req = set(schema.get("required") or [])
                self.assertEqual(props, req)
                for sub in (schema.get("properties") or {}).values():
                    if isinstance(sub, dict):
                        _assert_strict_objects(sub)
            elif schema.get("type") == "array" and isinstance(schema.get("items"), dict):
                _assert_strict_objects(schema["items"])

        _assert_strict_objects(CLARIFY_SCHEMA)
        _assert_strict_objects(SUMMARY_SCHEMA)
        self.assertIn("depends_on", CLARIFY_SCHEMA["properties"]["subtasks"]["items"]["required"])

        # 6. _normalize_plan whitespace-only fallback_summary, _is_session_error & _CONN_DROP_RE tightening
        self.assertIsNone(_normalize_plan({}, fallback_summary="   \n\t  "))
        self.assertFalse(_is_session_error("bash: foo: command not found"))
        self.assertFalse(_is_session_error("RuntimeError: worker thread exited"))
        self.assertTrue(_is_session_error("conversation expired-123 not found"))
        self.assertTrue(_is_session_error("Failed to resume session abc"))
        self.assertFalse(_is_transient_backend_error("bash: syntax error near unexpected token `EOF`"))
        self.assertTrue(_is_transient_backend_error("unexpected EOF while reading stream"))


if __name__ == "__main__":
    unittest.main()
