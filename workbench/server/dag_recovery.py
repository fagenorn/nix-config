"""DAG dependency scheduler, parent mission rollup, and restart recovery mixin for TaskRunner."""

from __future__ import annotations

import threading
from collections import deque
from pathlib import Path
from typing import Any

from .db import parse_depends_on, utcnow
from .git_ops import (
    cleanup_interrupted_git_state,
    get_branch_head,
    is_commit_strictly_in_branch,
)
from .projects import upgrade_weak_verify_commands


_RESUME_CONTINUATION_PROMPT = (
    "Swarm restarted cleanly after a system update. "
    "Inspect your current worktree (`git status`) and continue right where you left off "
    "without redoing completed work."
)


class DagRecoveryMixin:
    def _dependency_state(self, task: dict[str, Any] | None) -> tuple[str, list[str]]:
        """Evaluate prerequisite tasks in `depends_on_json`: returns ('ready'|'waiting'|'blocked', ids)."""
        if not task:
            return "ready", []
        dep_ids = parse_depends_on(task.get("depends_on_json"))
        if not dep_ids:
            return "ready", []
        blocked: list[str] = []
        waiting: list[str] = []
        for dep_id in dep_ids:
            dep = self.db.get_task(dep_id)
            if not dep or dep.get("status") in ("failed", "stopped"):
                blocked.append(dep_id)
            elif dep.get("status") == "ready" and (dep.get("error") or "").strip():
                blocked.append(dep_id)
            elif dep.get("status") != "shipped":
                waiting.append(dep_id)
        if blocked:
            return "blocked", blocked
        if waiting:
            return "waiting", waiting
        return "ready", []

    def _fail_blocked_task(self, task: dict[str, Any], blocked_ids: list[str]) -> None:
        """Fail a queued dependent task cleanly when one or more prerequisite tasks failed or stopped."""
        tid = task["id"]
        fresh = self.db.get_task(tid)
        if not fresh or fresh.get("status") != "queued":
            return
        labels: list[str] = []
        for bid in blocked_ids[:3]:
            bt = self.db.get_task(bid)
            if bt:
                labels.append(f"{bt['title']} ({bt['status']})")
            else:
                labels.append(f"{bid} (missing)")
        err = f"Blocked: prerequisite task did not ship ({', '.join(labels)})."
        self.clear_ephemeral_env(tid)
        self.db.update_task(tid, {"status": "failed", "error": err, "finished_at": utcnow()})
        self.db.dismiss_open_questions(tid, "Dismissed: task failed.", answered_by="system")
        self.db.add_message(tid, "system", err, project_id=fresh["project_id"])
        self._sync_parent_mission(tid)
        self._on_task_terminal_state(tid, "failed")

    def _on_task_terminal_state(self, task_id: str, _terminal_status: str) -> None:
        """Unblock ready wave dependents or cleanly fail blocked dependents when a prerequisite finishes."""
        if self._shutting_down.is_set():
            return
        dependents = self.db.list_dependent_tasks(task_id)
        if not dependents:
            return
        need_dispatch = False
        for dep in dependents:
            if dep.get("status") != "queued":
                continue
            state, ids = self._dependency_state(dep)
            did = dep["id"]
            if state == "blocked":
                with self._lock:
                    if did in self._pending_ids:
                        self._pending = deque(x for x in self._pending if x[0] != did)
                        self._pending_ids.discard(did)
                self._fail_blocked_task(dep, ids)
            elif state == "ready":
                self.db.add_message(
                    did,
                    "system",
                    "All prerequisite tasks shipped — starting dependent wave task.",
                    project_id=dep["project_id"],
                )
                with self._lock:
                    in_pending = did in self._pending_ids
                if in_pending:
                    need_dispatch = True
                else:
                    self.enqueue(did, skip_clarify=True)
        if need_dispatch:
            self._dispatch_pending()

    def _resume_ship_safe(self, task_id: str) -> None:
        try:
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            self.ship_task_sync(task_id, push=True)
        except Exception as exc:
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            task = self.db.get_task(task_id)
            pid = task["project_id"] if task else ""
            self.db.update_task(task_id, {"status": "ready", "error": f"Resume ship error: {exc}"})
            self.db.add_message(task_id, "system", f"Resume ship failed: {exc}", project_id=pid)
        finally:
            with self._lock:
                self._shipping_active.discard(task_id)
            if not self._shutting_down.is_set():
                self._sync_parent_mission(task_id)
                latest = self.db.get_task(task_id)
                if latest and latest.get("status") == "ready" and (latest.get("error") or "").strip():
                    self._on_task_terminal_state(task_id, "ready")

    def resume_interrupted(self) -> list[str]:
        """Reconcile detached releases and losslessly recover all tasks interrupted by a restart/switch."""
        try:
            self.db.reconcile_stale_active_clocks()
        except Exception:
            pass
        try:
            upgrade_weak_verify_commands(self.db)
        except Exception:
            pass
        try:
            self.reconcile_command_releases()
        except Exception:
            pass
        try:
            self.reconcile_deploying_releases()
        except Exception:
            pass
        try:
            self.reconcile_interrupted_asks()
        except Exception:
            pass
        self._cleanup_stale_worktree_trash()
        resumed: list[str] = []
        seen: set[str] = set()

        for status in ("shipping", "verifying", "running", "planning", "triaging", "queued"):
            for t in self.db.list_tasks(status=status, limit=500):
                tid = t["id"]
                if tid in seen:
                    continue
                seen.add(tid)
                wt_str = (t.get("worktree_path") or "").strip()
                wt_path = Path(wt_str) if wt_str else None
                has_worktree = bool(wt_path and wt_path.is_dir())
                has_session = bool((t.get("session_id") or "").strip())

                def _fail_dirty_restart(clean_res: dict[str, Any]) -> None:
                    err = (
                        f"Interrupted git state could not be aborted cleanly after restart: "
                        f"{clean_res.get('error') or 'git abort failed'} — please inspect worktree before retrying."
                    )
                    self.db.update_task(tid, {"status": "ready", "error": err, "finished_at": utcnow()})
                    self.db.add_message(tid, "system", err, project_id=t["project_id"])
                    self._sync_parent_mission(tid)
                    self._on_task_terminal_state(tid, "ready")

                if status == "shipping":
                    if t.get("pr_url"):
                        if has_worktree and wt_path is not None:
                            clean_res = cleanup_interrupted_git_state(wt_path)
                            if not clean_res.get("ok", True):
                                _fail_dirty_restart(clean_res)
                                continue
                        self.db.update_task(tid, {"status": "watching_ci", "error": ""})
                        self._ci_wake.set()
                        resumed.append(tid)
                    elif has_worktree and wt_path is not None:
                        clean_res = cleanup_interrupted_git_state(wt_path)
                        if not clean_res.get("ok", True):
                            _fail_dirty_restart(clean_res)
                            continue
                        with self._lock:
                            if (
                                tid in self._active
                                or tid in self._pending_ids
                                or tid in self._shipping_active
                                or tid in self._shipping_inflight
                                or tid in self._ci_remediating
                            ):
                                continue
                            self._shipping_active.add(tid)
                        self._ops_pool.submit(self._resume_ship_safe, tid)
                        resumed.append(tid)
                    else:
                        project = self.db.get_project(t["project_id"])
                        head = (t.get("head_commit") or "").strip()
                        if project and head:
                            repo = Path(project["path"])
                            def_head = get_branch_head(repo, project["default_branch"], fetch=False)
                            if def_head and is_commit_strictly_in_branch(repo, head, def_head):
                                self._finalize_shipped(tid, project, head, run_deploy=True)
                                resumed.append(tid)
                                continue
                        self.db.update_task(
                            tid,
                            {
                                "status": "ready",
                                "error": "Worktree missing after restart while shipping — please review or retry.",
                            },
                        )
                        self._sync_parent_mission(tid)
                        self._on_task_terminal_state(tid, "ready")
                elif status == "verifying":
                    if has_worktree and wt_path is not None:
                        clean_res = cleanup_interrupted_git_state(wt_path)
                        if not clean_res.get("ok", True):
                            _fail_dirty_restart(clean_res)
                            continue
                        if self.enqueue(tid, skip_clarify=True, verify_only=True):
                            resumed.append(tid)
                    else:
                        skip_c = (
                            has_session
                            or has_worktree
                            or bool(t.get("parent_task_id"))
                            or t.get("created_by") == "swarm-release"
                        )
                        if self.enqueue(tid, skip_clarify=skip_c):
                            resumed.append(tid)
                elif status == "running":
                    if has_worktree and wt_path is not None:
                        clean_res = cleanup_interrupted_git_state(wt_path)
                        if not clean_res.get("ok", True):
                            _fail_dirty_restart(clean_res)
                            continue
                    if has_session and has_worktree:
                        if self.enqueue(tid, skip_clarify=True, follow_up_prompt=_RESUME_CONTINUATION_PROMPT):
                            resumed.append(tid)
                    else:
                        skip_c = (
                            has_session
                            or has_worktree
                            or bool(t.get("parent_task_id"))
                            or t.get("created_by") == "swarm-release"
                        )
                        if self.enqueue(tid, skip_clarify=skip_c):
                            resumed.append(tid)
                elif status == "planning":
                    has_plan = bool((t.get("plan_text") or "").strip() or (t.get("plan_json") or "").strip())
                    if has_plan:
                        user_msgs = [
                            m
                            for m in self.db.list_messages(tid)
                            if m.get("role") == "user" and (m.get("content") or "").strip()
                        ]
                        latest_feedback = user_msgs[-1]["content"].strip() if len(user_msgs) > 1 else ""
                        if latest_feedback:
                            if self.enqueue(tid, skip_clarify=True, follow_up_prompt=latest_feedback, revise_plan=True):
                                resumed.append(tid)
                        else:
                            self.db.update_task(tid, {"status": "awaiting_approval", "error": ""})
                            resumed.append(tid)
                    else:
                        if self.enqueue(tid, skip_clarify=False):
                            resumed.append(tid)
                else:
                    # queued / triaging
                    if status == "queued":
                        dep_state, dep_ids = self._dependency_state(t)
                        if dep_state == "blocked":
                            self._fail_blocked_task(t, dep_ids)
                            continue
                        if dep_state == "waiting":
                            continue
                    skip_c = (
                        has_session
                        or bool(t.get("parent_task_id"))
                        or t.get("created_by") == "swarm-release"
                    )
                    if self.enqueue(tid, skip_clarify=skip_c):
                        resumed.append(tid)

        # Re-sync parent mission rollup for any swarming parent tasks once children recover.
        for parent in self.db.list_tasks(status="swarming", limit=500):
            self._sync_parent_mission_by_id(parent["id"])

        return resumed

    def _cleanup_stale_worktree_trash(self) -> None:
        """Sweep any leftover `.trash-*` directories from prior crashed cleanups in a background thread."""
        root = self.worktrees_root
        if not root.is_dir():
            return

        def _sweep() -> None:
            import shutil

            try:
                for p in root.glob("*/.trash-*"):
                    shutil.rmtree(p, ignore_errors=True)
            except Exception:
                pass

        threading.Thread(target=_sweep, name="wb-wt-sweep", daemon=True).start()

    def _sync_parent_mission(self, child_task_id: str) -> None:
        """Roll up child worker status onto parent Swarm mission automatically."""
        child = self.db.get_task(child_task_id)
        if not child or not child.get("parent_task_id"):
            return
        self._sync_parent_mission_by_id(child["parent_task_id"])

    def _sync_parent_mission_by_id(self, parent_id: str) -> None:
        parent = self.db.get_task(parent_id)
        if not parent or parent.get("status") == "stopped":
            return
        children = self.db.list_child_tasks(parent_id)
        if not children:
            if parent.get("status") == "swarming":
                self.db.update_task(
                    parent_id,
                    {
                        "status": "stopped",
                        "diff_summary": "0/0 workers done",
                        "finished_at": utcnow(),
                    },
                )
                self.clear_ephemeral_env(parent_id)
            return
        statuses = [c["status"] for c in children]
        total = len(children)
        shipped = sum(1 for s in statuses if s == "shipped")
        ready = sum(1 for s in statuses if s == "ready")
        failed_children = [c for c in children if c["status"] == "failed"]
        failed = len(failed_children)
        needs = sum(1 for s in statuses if s in ("needs_input", "awaiting_approval"))

        # Only count children that are actively executing or genuinely runnable (not queued children
        # parked behind `ready`, `needs_input`, or `awaiting_approval` prerequisites).
        executing_statuses = ("triaging", "planning", "running", "verifying", "watching_ci", "shipping")
        paused_statuses = ("ready", "needs_input", "awaiting_approval")
        child_by_id = {c["id"]: c for c in children}
        active_child_ids: set[str] = {c["id"] for c in children if c["status"] in executing_statuses}
        queued_children = [c for c in children if c["status"] == "queued"]
        for c in queued_children:
            dep_state, _ = self._dependency_state(c)
            if dep_state == "ready":
                active_child_ids.add(c["id"])
        changed = True
        while changed:
            changed = False
            for c in queued_children:
                cid = c["id"]
                if cid in active_child_ids:
                    continue
                dep_state, dep_ids = self._dependency_state(c)
                if dep_state != "waiting":
                    continue
                has_paused_dep = False
                has_active_dep = False
                for did in dep_ids:
                    dep_task = child_by_id.get(did) or self.db.get_task(did)
                    dst = dep_task.get("status") if dep_task else ""
                    if dst in paused_statuses:
                        has_paused_dep = True
                        break
                    if did in active_child_ids or dst in executing_statuses:
                        has_active_dep = True
                if not has_paused_dep and has_active_dep:
                    active_child_ids.add(cid)
                    changed = True
        active = len(active_child_ids)

        summary = f"{shipped + ready}/{total} workers done"
        patch: dict[str, Any] = {}
        if shipped == total:
            new_status = "shipped"
            patch["error"] = ""
        elif active > 0:
            new_status = "swarming"
            patch["error"] = ""
        elif needs > 0:
            new_status = "needs_input"
        elif failed > 0:
            new_status = "failed"
            names = ", ".join(c["title"] for c in failed_children[:3])
            summary = f"{shipped + ready}/{total} workers done ({failed} failed)"
            if (shipped + ready) > 0:
                patch["error"] = f"{failed}/{total} worker(s) failed ({names}); {shipped} shipped."
            else:
                patch["error"] = f"All {failed}/{total} worker(s) failed ({names})."
        elif (shipped + ready) > 0:
            new_status = "ready"
        else:
            new_status = "stopped"

        patch["status"] = new_status
        patch["diff_summary"] = summary
        if new_status in ("shipped", "ready", "failed", "stopped"):
            patch["finished_at"] = utcnow()
        self.db.update_task(parent_id, patch)
        if new_status in ("shipped", "ready", "failed", "stopped"):
            self.clear_ephemeral_env(parent_id)
        if new_status == "failed":
            self.db.dismiss_open_questions(parent_id, "Dismissed: task failed.", answered_by="system")
