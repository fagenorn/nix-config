"""Focused behavioral tests for Wave 2A: Swarm DAG waves, non-blocking merge queue, verify cache, and smart release reruns."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workbench.server import git_ops as git_ops_mod
from workbench.server.backends import AgentBackend, BackendRegistry, TurnResult
from workbench.server.db import Database, parse_depends_on
from workbench.server.git_ops import (
    _DEPLOY_FAILURE_CONCLUSIONS,
    _git,
    can_skip_post_rebase_verify,
    ensure_worktree,
    is_likely_infra_ci_failure,
    is_shared_build_config_path,
    remove_worktree,
)
from workbench.server.projects import onboard_local_project
from workbench.server.prompts import CLARIFY_SCHEMA, _build_clarify_prompt, _sanitize_subtask_dag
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
    label = "Wave2A Fake"

    def binary(self) -> str | None:
        return "/usr/bin/true"

    def status(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

    def list_models(self) -> list[dict[str, str]]:
        return []


class Wave2AArchitectureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-w2a-"))
        self.data_dir = self.tmp / "data"
        self.db = Database(self.data_dir / "workbench.db")
        self.backends = BackendRegistry()
        self.runner = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        self.runner._recovery_backoff_seconds = 0.02

    def tearDown(self) -> None:
        self.runner.shutdown()
        self.db.close()

    def _wait_status(self, task_id: str, wanted: set[str], timeout: float = 15.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = self.db.get_task(task_id)
            if t and t["status"] in wanted:
                return t
            time.sleep(0.05)
        raise AssertionError(f"Task {task_id} did not reach {wanted}; last={self.db.get_task(task_id)}")

    # ------------------------------------------------------------------
    # 1. Swarm Dependency DAG (`depends_on` / Waves) & Mission Lifecycle
    # ------------------------------------------------------------------

    def test_db_migrates_legacy_tasks_table_with_depends_on_json(self) -> None:
        """Opening Database on an existing DB without depends_on_json safely adds the column."""
        legacy_path = self.tmp / "legacy.db"
        conn = sqlite3.connect(str(legacy_path))
        conn.execute(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE tasks (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
                prompt TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
        conn.close()

        migrated = Database(legacy_path)
        try:
            cols = {r["name"] for r in migrated.query_all("PRAGMA table_info(tasks)")}
            self.assertIn("depends_on_json", cols)
        finally:
            migrated.close()

    def test_clarify_schema_and_dag_sanitizer_guard_cycles_and_invalid_indices(self) -> None:
        """CLARIFY_SCHEMA exposes depends_on and _sanitize_subtask_dag rejects cycles, self-deps, bools, and OOB indices."""
        sub_props = CLARIFY_SCHEMA["properties"]["subtasks"]["items"]["properties"]
        self.assertIn("depends_on", sub_props)
        self.assertEqual(sub_props["depends_on"]["items"]["type"], "integer")

        raw_subs = [
            {"title": "A", "prompt": "a", "depends_on": [0, 99, -1, True, "bad", 2]},  # 0->2 kept first
            {"title": "B", "prompt": "b", "depends_on": [0, 0]},  # deduped -> [0]
            {"title": "C", "prompt": "c", "depends_on": [1]},  # 2->1->0->2 cycle! must be dropped
            {"title": "D", "prompt": "d", "depends_on": [1, 2]},  # acyclic -> [1, 2]
        ]
        sanitized = _sanitize_subtask_dag(raw_subs)
        self.assertEqual(sanitized[0], [2])
        self.assertEqual(sanitized[1], [0])
        self.assertEqual(sanitized[2], [])  # cyclic edge 2->1 dropped
        self.assertEqual(sanitized[3], [1, 2])

        repo = _init_repo(self.tmp / "prompt-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="prompt-demo", verify_cmd="")
        t = self.db.create_task(project_id=proj["id"], title="Big change", prompt="Build feature + QA", mode="swarm")
        prompt = _build_clarify_prompt(proj, t, self.db, allow_swarm=True)
        self.assertIn("depends_on", prompt)

    def test_swarm_dag_waves_gate_dependent_children_and_propagate_attachments(self) -> None:
        """Wave 2 stays queued until Wave 1 ships, sees Wave 1 files, inherits parent attachments, and parent ships."""
        repo = _init_repo(self.tmp / "dag-waves-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="dag-waves", verify_cmd="", ship_mode="auto_merge")

        att = self.db.save_attachment(
            attachments_dir=self.data_dir / "attachments",
            filename="spec.txt",
            mime="text/plain",
            data=b"important spec",
        )
        parent = self.db.create_task(
            project_id=proj["id"],
            title="Full feature mission",
            prompt="Build backend, frontend, then wire integration",
            mode="swarm",
            attachment_ids=[att["id"]],
        )

        wave1_started = threading.Event()
        release_wave1 = threading.Event()
        seen_wave2_files: list[bool] = []
        seen_child_prompts: dict[str, str] = {}
        wave1_count = 0
        count_lock = threading.Lock()

        class WaveBackend(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, **kwargs: Any) -> TurnResult:
                nonlocal wave1_count
                if json_schema is CLARIFY_SCHEMA:
                    return TurnResult(
                        ok=True,
                        structured={
                            "clear": True,
                            "needs_plan_approval": False,
                            "title": "Wave Mission",
                            "plan_summary": "Two waves",
                            "plan": {"summary": "Two waves", "steps": [{"title": "Build", "detail": "Do it"}], "impact": "Done", "risks": []},
                            "scope": "swarm",
                            "subtasks": [
                                {"title": "Track A", "prompt": "Create a.txt"},
                                {"title": "Track B", "prompt": "Create b.txt"},
                                {"title": "Integration", "prompt": "Wire a.txt and b.txt", "depends_on": [0, 1]},
                            ],
                            "questions": [],
                        },
                    )
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        structured={"headline": "Done", "what_changed": ["Shipped"], "why_it_matters": "Good", "status_note": "OK"},
                    )
                if "Create a.txt" in prompt:
                    seen_child_prompts["A"] = prompt
                    with count_lock:
                        wave1_count += 1
                        if wave1_count >= 2:
                            wave1_started.set()
                    release_wave1.wait(timeout=5.0)
                    (cwd / "a.txt").write_text("from-A\n")
                elif "Create b.txt" in prompt:
                    seen_child_prompts["B"] = prompt
                    with count_lock:
                        wave1_count += 1
                        if wave1_count >= 2:
                            wave1_started.set()
                    release_wave1.wait(timeout=5.0)
                    (cwd / "b.txt").write_text("from-B\n")
                elif "Wire a.txt and b.txt" in prompt:
                    seen_child_prompts["C"] = prompt
                    # Wave 2 MUST see BOTH Wave 1 files already landed on main!
                    seen_wave2_files.append((cwd / "a.txt").is_file() and (cwd / "b.txt").is_file())
                    (cwd / "wired.txt").write_text("wired\n")
                subprocess.run(["git", "-C", str(cwd), "add", "-A"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "work", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, text="Done")

        self.backends._map["agy"] = WaveBackend()
        self.runner.enqueue(parent["id"])

        # Wait until both Wave 1 children are actively running
        self.assertTrue(wave1_started.wait(timeout=10.0), "Wave 1 children should start immediately")
        children = self.db.list_child_tasks(parent["id"])
        self.assertEqual(len(children), 3)
        by_title = {c["title"]: c for c in children}

        # Verify parent attachment kept AND propagated to every child
        self.assertEqual(len(self.db.list_attachments(parent["id"])), 1)
        for c in children:
            catts = self.db.list_attachments(c["id"])
            self.assertEqual(len(catts), 1, f"Child {c['title']} missing propagated attachment")
            self.assertEqual(catts[0]["filename"], "spec.txt")

        # Verify Wave 2 has mapped task IDs in depends_on_json and stays queued while Wave 1 runs!
        wave2 = by_title["Integration"]
        self.assertEqual(
            set(parse_depends_on(wave2["depends_on_json"])),
            {by_title["Track A"]["id"], by_title["Track B"]["id"]},
        )
        self.assertEqual(wave2["status"], "queued")
        self.assertFalse(self.runner.is_running(wave2["id"]))

        # Release Wave 1 -> both ship -> Wave 2 automatically dispatches and ships -> parent rolls up to shipped!
        release_wave1.set()
        parent_done = self._wait_status(parent["id"], {"shipped"}, timeout=15.0)
        self.assertEqual(parent_done["status"], "shipped")
        self.assertEqual(seen_wave2_files, [True], "Wave 2 must branch AFTER Wave 1 shipped onto main")
        self.assertIn("spec.txt", seen_child_prompts["C"])
        self.assertTrue((repo / "wired.txt").is_file())

    def test_failed_prereq_fails_dependents_cleanly_and_parent_surfaces_failure(self) -> None:
        """If a Wave 1 prereq fails, dependent Wave 2 fails cleanly (not queued forever) and parent rolls up to failed (not ready)."""
        repo = _init_repo(self.tmp / "dag-fail-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="dag-fail", verify_cmd="", ship_mode="auto_merge")

        parent = self.db.create_task(project_id=proj["id"], title="Mission", prompt="Two tracks + integration", mode="swarm")
        self.db.update_task(parent["id"], {"status": "swarming"})
        c1 = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="Good track", prompt="succeed")
        c2 = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="Broken track", prompt="fail")
        c3 = self.db.create_task(
            project_id=proj["id"],
            parent_task_id=parent["id"],
            title="Wave 2 integration",
            prompt="wire",
            depends_on=[c1["id"], c2["id"]],
        )
        c4 = self.db.create_task(
            project_id=proj["id"],
            parent_task_id=parent["id"],
            title="Wave 3 QA",
            prompt="qa",
            depends_on=[c3["id"]],
        )

        class PartialFailBackend(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(ok=True, structured={"headline": "Ok", "what_changed": ["Done"], "why_it_matters": "Yes", "status_note": "OK"})
                if "Broken track" in prompt:
                    return TurnResult(ok=False, error="hard failure", exit_code=1)
                (cwd / "good.txt").write_text("ok\n")
                subprocess.run(["git", "-C", str(cwd), "add", "-A"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "good", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, text="Good")

        self.backends._map["agy"] = PartialFailBackend()
        self.runner.enqueue(c1["id"], skip_clarify=True)
        self.runner.enqueue(c2["id"], skip_clarify=True)

        parent_final = self._wait_status(parent["id"], {"failed", "ready", "shipped"}, timeout=15.0)
        self.assertEqual(parent_final["status"], "failed", "Partial failure MUST surface as failed, never hidden under ready")
        self.assertIn("failed", parent_final["error"].lower())

        c3_final = self.db.get_task(c3["id"])
        c4_final = self.db.get_task(c4["id"])
        assert c3_final is not None and c4_final is not None
        self.assertEqual(c3_final["status"], "failed")
        self.assertIn("prerequisite", c3_final["error"].lower())
        self.assertEqual(c4_final["status"], "failed")

    def test_stop_task_stops_swarming_parent_and_cascades_to_children(self) -> None:
        """stop_task accepts swarming parents and cascades stop to active and queued children."""
        repo = _init_repo(self.tmp / "cascade-stop-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="cascade-stop", verify_cmd="")

        parent = self.db.create_task(project_id=proj["id"], title="Swarm Parent", prompt="p", mode="swarm")
        self.db.update_task(parent["id"], {"status": "swarming"})
        c1 = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="Active child", prompt="wait")
        c2 = self.db.create_task(
            project_id=proj["id"],
            parent_task_id=parent["id"],
            title="Queued dependent child",
            prompt="later",
            depends_on=[c1["id"]],
        )

        entered = threading.Event()
        cancelled_seen = threading.Event()

        class WaitingBackend(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, prompt: str, cancel_event=None, **kwargs: Any) -> TurnResult:
                entered.set()
                assert cancel_event is not None
                if cancel_event.wait(timeout=5.0):
                    cancelled_seen.set()
                return TurnResult(ok=False, error="cancelled", exit_code=-15)

        self.backends._map["agy"] = WaitingBackend()
        self.runner.enqueue(c1["id"], skip_clarify=True)
        self.assertTrue(entered.wait(timeout=5.0))

        stopped = self.runner.stop_task(parent["id"])
        self.assertTrue(stopped)
        self.assertTrue(cancelled_seen.wait(timeout=5.0))

        p_after = self.db.get_task(parent["id"])
        c1_after = self.db.get_task(c1["id"])
        c2_after = self.db.get_task(c2["id"])
        assert p_after and c1_after and c2_after
        self.assertEqual(p_after["status"], "stopped")
        self.assertEqual(c1_after["status"], "stopped")
        self.assertEqual(c2_after["status"], "stopped")

    # ------------------------------------------------------------------
    # 2. Non-Blocking Merge Queue, Verification Cache & Crash-Safe Cleanup
    # ------------------------------------------------------------------

    def test_non_blocking_merge_lock_and_optimistic_concurrency_retry(self) -> None:
        """Conflict resolution and verify-after-rebase run OUTSIDE merge_lock; concurrent ship succeeds and first task retries."""
        repo = _init_repo(self.tmp / "opt-conc-repo")
        (repo / "shared.txt").write_text("base\n")
        subprocess.run(["git", "-C", str(repo), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "base shared", "--no-gpg-sign"], check=True, capture_output=True)

        proj = onboard_local_project(self.db, path=str(repo), name="opt-conc", verify_cmd="", ship_mode="auto_merge")
        t1 = self.db.create_task(project_id=proj["id"], title="First", prompt="edit shared")
        t2 = self.db.create_task(project_id=proj["id"], title="Conflicting", prompt="edit shared conflict")
        t3 = self.db.create_task(project_id=proj["id"], title="Fast sibling", prompt="add fast.txt")

        wt1, br1, b1 = ensure_worktree(repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t1["id"], title=t1["title"], default_branch="main")
        wt2, br2, b2 = ensure_worktree(repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t2["id"], title=t2["title"], default_branch="main")
        wt3, br3, b3 = ensure_worktree(repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t3["id"], title=t3["title"], default_branch="main")
        self.db.update_task(t1["id"], {"worktree_path": str(wt1), "branch": br1, "base_commit": b1})
        self.db.update_task(t2["id"], {"worktree_path": str(wt2), "branch": br2, "base_commit": b2})
        self.db.update_task(t3["id"], {"worktree_path": str(wt3), "branch": br3, "base_commit": b3})

        # Land t1 on main so t2 conflicts on shared.txt
        (wt1 / "shared.txt").write_text("base\nfrom-1\n")
        subprocess.run(["git", "-C", str(wt1), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(wt1), "commit", "-m", "t1", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertTrue(self.runner.ship_task_sync(t1["id"], push=False, run_deploy=False)["ok"])

        (wt2 / "shared.txt").write_text("base\nfrom-2\n")
        subprocess.run(["git", "-C", str(wt2), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(wt2), "commit", "-m", "t2", "--no-gpg-sign"], check=True, capture_output=True)

        (wt3 / "fast.txt").write_text("fast-sibling\n")
        subprocess.run(["git", "-C", str(wt3), "add", "fast.txt"], check=True)
        subprocess.run(["git", "-C", str(wt3), "commit", "-m", "t3", "--no-gpg-sign"], check=True, capture_output=True)

        in_conflict = threading.Event()
        allow_conflict_finish = threading.Event()
        lock_was_free = False

        class SlowConflictBackend(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, **kwargs: Any) -> TurnResult:
                nonlocal lock_was_free
                if json_schema is not None:
                    return TurnResult(ok=True, structured={"headline": "Merged", "what_changed": ["Resolved"], "why_it_matters": "Fast", "status_note": "OK"})
                # merge_lock MUST NOT be held during AI conflict resolution!
                lk = self.runner_ref._merge_lock_for(proj["id"])
                acquired = lk.acquire(blocking=False)
                if acquired:
                    lock_was_free = True
                    lk.release()
                in_conflict.set()
                allow_conflict_finish.wait(timeout=5.0)
                (cwd / "shared.txt").write_text("base\nfrom-1\nfrom-2\n")
                subprocess.run(["git", "-C", str(cwd), "add", "shared.txt"], check=True)
                subprocess.run(
                    ["git", "-C", str(cwd), "rebase", "--continue"],
                    check=True,
                    env={**os.environ, "GIT_EDITOR": "true"},
                    capture_output=True,
                )
                return TurnResult(ok=True, text="Resolved")

        be = SlowConflictBackend()
        be.runner_ref = self.runner  # type: ignore[attr-defined]
        self.backends._map["agy"] = be

        t2_res: dict[str, Any] = {}
        t2_thread = threading.Thread(
            target=lambda: t2_res.update(self.runner.ship_task_sync(t2["id"], push=False, run_deploy=False))
        )
        t2_thread.start()
        self.assertTrue(in_conflict.wait(timeout=5.0))
        self.assertTrue(lock_was_free, "_merge_lock_for MUST NOT be held during AI conflict resolution")

        # While t2 is paused resolving conflicts, t3 ships completely unblocked and advances main!
        res3 = self.runner.ship_task_sync(t3["id"], push=False, run_deploy=False)
        self.assertTrue(res3["ok"], res3)
        self.assertTrue((repo / "fast.txt").is_file())

        # Also deduplicate concurrent ship_task_sync on t2 while t2 is already shipping
        dup = self.runner.ship_task_sync(t2["id"], push=False, run_deploy=False)
        self.assertFalse(dup["ok"])
        self.assertTrue(dup.get("already_shipping"))

        # Now let t2 finish conflict resolution -> detects main moved -> rebases onto t3 -> ships cleanly!
        allow_conflict_finish.set()
        t2_thread.join(timeout=10.0)
        self.assertTrue(t2_res.get("ok"), t2_res)
        self.assertTrue((repo / "fast.txt").is_file())
        self.assertIn("from-2", (repo / "shared.txt").read_text())

    def test_disjoint_clean_rebase_skips_verify_but_overlapping_or_config_runs_it(self) -> None:
        """Strictly disjoint clean rebases skip verify-after-rebase; overlapping files or shared config changes run it."""
        self.assertTrue(is_shared_build_config_path("package.json"))
        self.assertTrue(is_shared_build_config_path("web/package.json"))
        self.assertTrue(is_shared_build_config_path("Directory.Build.props"))
        self.assertTrue(is_shared_build_config_path("devenv.nix"))
        self.assertTrue(is_shared_build_config_path(".github/workflows/ci.yml"))
        self.assertTrue(is_shared_build_config_path("src/App.csproj"))
        self.assertFalse(is_shared_build_config_path("src/foo.py"))

        self.assertEqual(
            can_skip_post_rebase_verify(
                had_conflicts=False, merge_base_known=True, branch_files=["a.py"], upstream_files=["b.py"]
            )[0],
            True,
        )
        self.assertEqual(
            can_skip_post_rebase_verify(
                had_conflicts=True, merge_base_known=True, branch_files=["a.py"], upstream_files=["b.py"]
            )[0],
            False,
        )
        self.assertEqual(
            can_skip_post_rebase_verify(
                had_conflicts=False, merge_base_known=True, branch_files=["a.py"], upstream_files=["a.py"]
            )[0],
            False,
        )
        self.assertEqual(
            can_skip_post_rebase_verify(
                had_conflicts=False, merge_base_known=True, branch_files=["a.py"], upstream_files=["flake.nix"]
            )[0],
            False,
        )

        # End-to-end check on real git repo: disjoint clean rebase skips verify_cmd, overlapping non-conflicting runs it
        repo = _init_repo(self.tmp / "disjoint-rebase-repo")
        (repo / "overlap.txt").write_text("\n".join(f"line-{i}" for i in range(1, 30)) + "\n")
        verify_log = self.tmp / "verify_runs.log"
        subprocess.run(["git", "-C", str(repo), "add", "overlap.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "add overlap", "--no-gpg-sign"], check=True, capture_output=True)

        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="disjoint-demo",
            verify_cmd=f"echo ran >> {verify_log}",
            ship_mode="auto_merge",
        )
        t1 = self.db.create_task(project_id=proj["id"], title="Touch A", prompt="a")
        t2 = self.db.create_task(project_id=proj["id"], title="Touch B disjoint", prompt="b")
        t3 = self.db.create_task(project_id=proj["id"], title="Touch overlap bottom", prompt="o")
        for t in (t1, t2, t3):
            wt, br, base = ensure_worktree(repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t["id"], title=t["title"], default_branch="main")
            self.db.update_task(t["id"], {"worktree_path": str(wt), "branch": br, "base_commit": base})

        # Ship t1 modifying top of overlap.txt
        wt1 = Path(self.db.get_task(t1["id"])["worktree_path"])  # type: ignore[index]
        lines1 = (wt1 / "overlap.txt").read_text().splitlines()
        lines1[0] = "line-1-from-t1"
        (wt1 / "overlap.txt").write_text("\n".join(lines1) + "\n")
        subprocess.run(["git", "-C", str(wt1), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(wt1), "commit", "-m", "t1", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertTrue(self.runner.ship_task_sync(t1["id"], push=False, run_deploy=False)["ok"])
        self.assertFalse(verify_log.exists(), "Unrebased first task skips verify-after-rebase")

        # Ship t2 modifying strictly disjoint file b.txt -> clean rebase -> MUST skip verify-after-rebase!
        wt2 = Path(self.db.get_task(t2["id"])["worktree_path"])  # type: ignore[index]
        (wt2 / "b.txt").write_text("disjoint\n")
        subprocess.run(["git", "-C", str(wt2), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(wt2), "commit", "-m", "t2", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertTrue(self.runner.ship_task_sync(t2["id"], push=False, run_deploy=False)["ok"])
        self.assertFalse(verify_log.exists(), "Disjoint clean rebase must skip redundant verify-after-rebase")

        # Ship t3 modifying bottom of overlap.txt (clean rebase, ZERO git conflict, but OVERLAPPING file!) -> MUST run verify-after-rebase!
        wt3 = Path(self.db.get_task(t3["id"])["worktree_path"])  # type: ignore[index]
        lines3 = (wt3 / "overlap.txt").read_text().splitlines()
        lines3[-1] = "line-29-from-t3"
        (wt3 / "overlap.txt").write_text("\n".join(lines3) + "\n")
        subprocess.run(["git", "-C", str(wt3), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(wt3), "commit", "-m", "t3", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertTrue(self.runner.ship_task_sync(t3["id"], push=False, run_deploy=False)["ok"])
        self.assertTrue(verify_log.is_file(), "Overlapping-file clean rebase MUST run verify-after-rebase")
        self.assertEqual(len(verify_log.read_text().splitlines()), 1)

    def test_verify_proof_cache_skips_redundant_stage3_when_stage2_verified_same_tree(self) -> None:
        """If Stage 2 already ran and passed exact verify_cmd on the final tree, Stage 3 skips re-running it; editing invalidates the proof."""
        repo = _init_repo(self.tmp / "verify-cache-repo")
        stage3_marker = self.tmp / "stage3_ran.log"
        verify_cmd = f"echo verified >> {stage3_marker}"
        proj = onboard_local_project(self.db, path=str(repo), name="verify-cache", verify_cmd=verify_cmd, ship_mode="manual")

        class Stage2VerifiedBackend(_BaseFakeBackend):
            def __init__(self, modify_after_verify: bool) -> None:
                self.modify_after_verify = modify_after_verify

            def run_turn(self, *, cwd: Path, prompt: str, on_event=None, json_schema=None, **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(ok=True, structured={"headline": "Done", "what_changed": ["Added file"], "why_it_matters": "Fast", "status_note": "OK"})
                (cwd / "feature.txt").write_text("v1\n")
                subprocess.run(["git", "-C", str(cwd), "add", "-A"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "add feature", "--no-gpg-sign"], check=True, capture_output=True)
                # Emit completed shell tool event matching exact verify_cmd with no error
                if on_event:
                    on_event({
                        "type": "tool",
                        "state": "DONE",
                        "name": "run_command",
                        "parameters": {"CommandLine": verify_cmd},
                        "output": "Command exited with code 0",
                        "error": None,
                    })
                if self.modify_after_verify:
                    (cwd / "feature.txt").write_text("v2-unverified\n")
                    subprocess.run(["git", "-C", str(cwd), "add", "-A"], check=True)
                    subprocess.run(["git", "-C", str(cwd), "commit", "-m", "edit after verify", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, text="Implemented and verified.")

        # Case 1: Tree unchanged after Stage 2 passed verify_cmd -> Stage 3 skips redundant run!
        self.backends._map["agy"] = Stage2VerifiedBackend(modify_after_verify=False)
        t1 = self.db.create_task(project_id=proj["id"], title="Cached verify", prompt="do work")
        self.runner.enqueue(t1["id"], skip_clarify=True)
        done1 = self._wait_status(t1["id"], {"ready", "failed"}, timeout=10.0)
        self.assertEqual(done1["status"], "ready")
        self.assertFalse(stage3_marker.exists(), "Stage 3 should skip verify_cmd when Stage 2 verified the exact tree")
        msgs1 = [m["content"] for m in self.db.list_messages(t1["id"]) if m["role"] == "system"]
        self.assertTrue(any("skipping redundant re-run" in m for m in msgs1), msgs1)

        # Case 2: File modified AFTER Stage 2's verify_cmd -> tree SHA changed -> Stage 3 MUST run verify_cmd!
        self.backends._map["agy"] = Stage2VerifiedBackend(modify_after_verify=True)
        t2 = self.db.create_task(project_id=proj["id"], title="Invalidated verify", prompt="do work")
        self.runner.enqueue(t2["id"], skip_clarify=True)
        done2 = self._wait_status(t2["id"], {"ready", "failed"}, timeout=10.0)
        self.assertEqual(done2["status"], "ready")
        self.assertTrue(stage3_marker.is_file(), "Stage 3 MUST run verify_cmd when tree changed after Stage 2 verify")

    def test_finalize_shipped_succeeds_even_if_worktree_removal_raises_and_git_handles_timeout(self) -> None:
        """_finalize_shipped persists status='shipped' before worktree cleanup; remove_worktree & _git handle errors/timeouts safely."""
        repo = _init_repo(self.tmp / "finalize-safe-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="finalize-safe", verify_cmd="", ship_mode="auto_merge")
        t = self.db.create_task(project_id=proj["id"], title="Safe ship", prompt="work")
        wt, br, base = ensure_worktree(repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t["id"], title=t["title"], default_branch="main")
        self.db.update_task(t["id"], {"worktree_path": str(wt), "branch": br, "base_commit": base})
        (wt / "ok.txt").write_text("shipped\n")
        subprocess.run(["git", "-C", str(wt), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "ship", "--no-gpg-sign"], check=True, capture_output=True)

        with mock.patch("workbench.server.shipping.remove_worktree", side_effect=subprocess.TimeoutExpired(["git"], 120)):
            res = self.runner.ship_task_sync(t["id"], push=False, run_deploy=False)
        self.assertTrue(res["ok"], res)
        final = self.db.get_task(t["id"])
        assert final is not None
        self.assertEqual(final["status"], "shipped")
        self.assertTrue(bool(final["finished_at"]))

        # Real remove_worktree atomically moves wt_dir out of the way synchronously
        remove_worktree(repo, wt, br)
        self.assertFalse(wt.exists())

        # _git(..., check=False) catches TimeoutExpired cleanly
        with mock.patch.object(git_ops_mod.subprocess, "run", side_effect=subprocess.TimeoutExpired(["git"], 15)):
            cp = _git(repo, "status", check=False, timeout=15)
        self.assertEqual(cp.returncode, 124)
        self.assertIn("timed out", cp.stderr)

    def test_ship_cancel_checked_after_merge_lock_and_pr_rebase_tracked_and_cancellable(self) -> None:
        """ship_cancel set while waiting on merge_lock aborts before pushing; _remediate_pr_rebase tracks _shipping_active & respects stop_task."""
        repo = _init_repo(self.tmp / "cancel-ship-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="cancel-ship", verify_cmd="", ship_mode="auto_merge")
        t = self.db.create_task(project_id=proj["id"], title="Cancel mid-ship", prompt="work")
        wt, br, base = ensure_worktree(repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t["id"], title=t["title"], default_branch="main")
        self.db.update_task(t["id"], {"worktree_path": str(wt), "branch": br, "base_commit": base})
        (wt / "unpushed.txt").write_text("should-not-land\n")
        subprocess.run(["git", "-C", str(wt), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "work", "--no-gpg-sign"], check=True, capture_output=True)

        # Hold merge_lock so ship_task_sync waits right before acquiring it, then cancel via stop_task!
        lk = self.runner._merge_lock_for(proj["id"])
        lk.acquire()
        ship_res: dict[str, Any] = {}
        th = threading.Thread(target=lambda: ship_res.update(self.runner.ship_task_sync(t["id"], push=False, run_deploy=False)))
        th.start()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and t["id"] not in self.runner._shipping_inflight:
            time.sleep(0.02)
        time.sleep(0.15)  # allow rebase to finish and block on merge_lock
        self.runner.stop_task(t["id"])
        lk.release()
        th.join(timeout=5.0)

        self.assertFalse(ship_res.get("ok"), ship_res)
        self.assertFalse((repo / "unpushed.txt").exists(), "Cancelled task must NEVER land on default branch after acquiring merge_lock")

        # Verify _remediate_pr_rebase tracks _shipping_active and respects stop_task cancel event
        t_pr = self.db.create_task(project_id=proj["id"], title="PR rebase", prompt="pr")
        wt_pr, br_pr, b_pr = ensure_worktree(repo=repo, worktrees_root=self.runner.worktrees_root, project_id=proj["id"], task_id=t_pr["id"], title=t_pr["title"], default_branch="main")
        self.db.update_task(t_pr["id"], {"status": "watching_ci", "worktree_path": str(wt_pr), "branch": br_pr, "base_commit": b_pr})
        (repo / "README.md").write_text("# Main change\n")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "main edit", "--no-gpg-sign"], check=True, capture_output=True)
        (wt_pr / "README.md").write_text("# PR conflict\n")
        subprocess.run(["git", "-C", str(wt_pr), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(wt_pr), "commit", "-m", "pr edit", "--no-gpg-sign"], check=True, capture_output=True)

        pr_entered = threading.Event()
        pr_cancelled = threading.Event()
        was_in_shipping_active = False

        class PRConflictCancelBackend(_BaseFakeBackend):
            def run_turn(self, *, cwd: Path, prompt: str, cancel_event=None, **kwargs: Any) -> TurnResult:
                nonlocal was_in_shipping_active
                was_in_shipping_active = t_pr["id"] in self.runner_ref._shipping_active
                pr_entered.set()
                if cancel_event is not None and cancel_event.wait(timeout=5.0):
                    pr_cancelled.set()
                return TurnResult(ok=False, error="cancelled", exit_code=-15)

        be_pr = PRConflictCancelBackend()
        be_pr.runner_ref = self.runner  # type: ignore[attr-defined]
        self.backends._map["agy"] = be_pr
        pr_thread = threading.Thread(target=self.runner._remediate_pr_rebase, args=(t_pr["id"], proj))
        pr_thread.start()
        self.assertTrue(pr_entered.wait(timeout=5.0))
        self.assertTrue(was_in_shipping_active, "_remediate_pr_rebase must track task in _shipping_active")
        self.runner.stop_task(t_pr["id"])
        self.assertTrue(pr_cancelled.wait(timeout=5.0), "_remediate_pr_rebase must respect task cancel event")
        pr_thread.join(timeout=5.0)
        self.assertNotIn(t_pr["id"], self.runner._shipping_active)

    # ------------------------------------------------------------------
    # 3. Smart Release Self-Healing
    # ------------------------------------------------------------------

    def test_release_infra_failure_reruns_once_before_spawning_coding_sprint_and_persists_caps(self) -> None:
        """Infra/runner/timeout CI failures trigger `gh run rerun --failed` once first, never loop, and persist retry caps across restarts."""
        self.assertNotIn("cancelled", _DEPLOY_FAILURE_CONCLUSIONS)
        self.assertNotIn("timed_out", _DEPLOY_FAILURE_CONCLUSIONS)
        self.assertIn("failure", _DEPLOY_FAILURE_CONCLUSIONS)

        self.assertTrue(is_likely_infra_ci_failure(checks_failed=[{"name": "Tests", "run_id": "10", "conclusion": "TIMED_OUT"}])[0])
        self.assertTrue(is_likely_infra_ci_failure(checks_failed=[{"name": "Tests", "run_id": "10", "conclusion": "STARTUP_FAILURE"}])[0])
        self.assertTrue(is_likely_infra_ci_failure(checks_failed=[{"name": "Tests", "run_id": "10", "conclusion": "FAILURE"}], log_text="")[0])
        self.assertTrue(
            is_likely_infra_ci_failure(
                checks_failed=[{"name": "Tests", "run_id": "10", "conclusion": "FAILURE"}],
                log_text="Error: The runner has received a shutdown signal. Process completed with exit code 137",
            )[0]
        )
        self.assertFalse(
            is_likely_infra_ci_failure(
                checks_failed=[{"name": "Tests", "run_id": "10", "conclusion": "FAILURE"}],
                log_text="AssertionError: expected 200 got 500 in test_api.py",
            )[0]
        )

        repo = _init_repo(self.tmp / "release-rerun-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "app.txt").write_text("v1\n")
        subprocess.run(["git", "-C", str(repo), "add", "app.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "v1", "--no-gpg-sign"], check=True, capture_output=True)
        head_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        proj = onboard_local_project(self.db, path=str(repo), name="release-rerun", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            proj["id"],
            {
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": "https://github.com/org/release-rerun/pull/12",
            },
        )

        infra_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "BLOCKED",
            "head_sha": head_sha,
            "checks_pending": [],
            "checks_failed": [{"name": "Tests", "run_id": "7777", "conclusion": "TIMED_OUT"}],
        }

        # 1st poll: infra failure -> calls rerun_failed_workflow_run("7777") and spawns ZERO swarm-release coding tasks!
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["v1"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=infra_pr),
            mock.patch.object(git_ops_mod, "fetch_failed_run_logs", return_value=""),
            mock.patch.object(git_ops_mod, "rerun_failed_workflow_run", return_value={"ok": True}) as mock_rerun,
            mock.patch.object(self.runner, "enqueue") as mock_enq,
        ):
            self.runner.poll_releases_once()
            mock_rerun.assert_called_once_with(repo.resolve(), "7777")
            self.assertEqual(mock_enq.call_count, 0, "First infra failure must rerun instead of spawning coding sprint")
            p1 = self.db.get_project(proj["id"])
            assert p1 is not None
            self.assertEqual(p1["release_status"], "watching_ci")

        # Simulate Workbench restart with a brand-new TaskRunner on the same SQLite DB!
        runner2 = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        runner2._ci_stop.set()
        runner2._ci_wake.set()
        runner2._ci_thread.join(timeout=2.0)
        runner2._ci_stop.clear()
        try:
            # 2nd poll on SAME (project, head_sha, run_id="7777") after restart -> persisted rerun history prevents infinite rerun loop and escalates to coding sprint!
            with (
                mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["v1"])),
                mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=infra_pr),
                mock.patch.object(git_ops_mod, "fetch_failed_run_logs", return_value="AssertionError: real bug"),
                mock.patch.object(git_ops_mod, "rerun_failed_workflow_run", return_value={"ok": True}) as mock_rerun2,
                mock.patch.object(runner2, "enqueue") as mock_enq2,
            ):
                runner2.poll_releases_once()
                self.assertEqual(mock_rerun2.call_count, 0, "Must NOT rerun the same (project, sha, run_id) twice across restarts")
                self.assertEqual(mock_enq2.call_count, 1, "Persistent failure after rerun escalates to swarm-release fix task")

            # Verify fix attempt counter is persisted in SQLite across yet another restart
            for t in self.db.list_tasks(project_id=proj["id"]):
                if t.get("created_by") == "swarm-release":
                    self.db.update_task(t["id"], {"status": "failed"})
            runner2._record_release_fix_attempt(proj["id"], "sha-a")
            runner2._record_release_fix_attempt(proj["id"], "sha-b")  # now at cap = 3!
        finally:
            runner2.shutdown()

        runner3 = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        runner3._ci_stop.set()
        runner3._ci_wake.set()
        runner3._ci_thread.join(timeout=2.0)
        runner3._ci_stop.clear()
        try:
            new_sha_pr = dict(infra_pr, head_sha="new-sha-after-3-attempts", checks_failed=[{"name": "Tests", "run_id": "8888", "conclusion": "FAILURE"}])
            self.db.update_project(proj["id"], {"release_status": "watching_ci"})
            with (
                mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["v1"])),
                mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=new_sha_pr),
                mock.patch.object(git_ops_mod, "fetch_failed_run_logs", return_value="AssertionError: still broken"),
                mock.patch.object(runner3, "enqueue") as mock_enq3,
            ):
                runner3.poll_releases_once()
                self.assertEqual(mock_enq3.call_count, 0, "Persisted 3-attempt cap must survive Workbench restart")
                p_cap = self.db.get_project(proj["id"])
                assert p_cap is not None
                self.assertEqual(p_cap["release_status"], "needs_attention")
        finally:
            runner3.shutdown()

    def test_reconcile_command_releases_uses_release_started_at_and_terminates_wedged_proc(self) -> None:
        """reconcile_command_releases detects stuck releases via release_started_at even after create_task mutates updated_at, and kills wedged procs."""
        repo = _init_repo(self.tmp / "cmd-stuck-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="cmd-stuck", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            proj["id"],
            {
                "deploy_cmd": "sleep 60",
                "release_mode": "auto",
                "release_status": "releasing",
                "release_started_at": "2020-01-01T00:00:00.000000Z",
            },
        )
        # Mutate projects.updated_at to NOW via create_task — must NOT mask stuck release_started_at!
        self.db.create_task(project_id=proj["id"], title="Unrelated task", prompt="touches updated_at")

        # Attach a live wedged subprocess to _release_procs
        wedged = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=True,
        )
        self.runner._release_procs[proj["id"]] = wedged
        try:
            self.runner.reconcile_command_releases()
            p_after = self.db.get_project(proj["id"])
            assert p_after is not None
            self.assertEqual(p_after["release_status"], "needs_attention")
            self.assertIn("timed out", p_after["release_error"])
            self.assertEqual(p_after["release_started_at"], "")
            self.assertIsNotNone(wedged.wait(timeout=3.0), "Wedged release process must be terminated on timeout")
        finally:
            if wedged.poll() is None:
                wedged.kill()
                wedged.wait(timeout=2.0)

        # Also verify _DETACHED_RELEASE_HELPER enforces its command timeout cleanly
        (repo / "change.txt").write_text("v2\n")
        subprocess.run(["git", "-C", str(repo), "add", "change.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "v2", "--no-gpg-sign"], check=True, capture_output=True)
        self.runner._release_stuck_timeout_seconds = 5.0
        self.db.update_project(proj["id"], {"deploy_cmd": "sleep 30", "release_status": "", "release_last_commit": ""})
        res = self.runner.trigger_release_sync(proj["id"], force=True)
        self.assertTrue(res.get("ok"), res)
        res_file = self.data_dir / "release-results" / f"{proj['id']}.json"
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline and not res_file.is_file():
            time.sleep(0.15)
        self.assertTrue(res_file.is_file(), "_DETACHED_RELEASE_HELPER should time out and write result JSON")
        payload = json.loads(res_file.read_text(encoding="utf-8"))
        self.assertFalse(payload["ok"])
        self.assertIn("timed out", payload["error"].lower())
        proc_helper = self.runner._release_procs.pop(proj["id"], None)
        if proc_helper is not None:
            proc_helper.wait(timeout=5.0)


if __name__ == "__main__":
    unittest.main()
