"""Zero-bureaucracy SOTA task runner: fast clarify -> direct execute -> local verify -> ship."""

from __future__ import annotations

import inspect
import json
import os
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import git_ops
from .backends import BackendRegistry, TurnResult, _inspect_descendant_activity, _kill_process_tree
from .db import Database, parse_depends_on, utcnow
from .git_ops import (
    cleanup_interrupted_git_state,
    commit_wip_if_dirty,
    commit_wip_if_dirty_result,
    ensure_worktree,
    get_branch_head,
    get_diff_info,
    is_commit_ancestor_or_equal,
    is_commit_strictly_in_branch,
    redact_secrets,
    remove_worktree,
    snapshot_worktree_tree_sha,
)
from .projects import upgrade_weak_verify_commands
from .prompts import (
    CLARIFY_SCHEMA,
    SUMMARY_SCHEMA,
    _build_ask_prompt,
    _build_clarify_prompt,
    _build_execute_prompt,
    _build_plan_revision_prompt,
    _extract_learnings,
    _extract_needs_input,
    _format_friendly_execution_error,
    _format_plan_text,
    _is_auth_error,
    _is_session_error,
    _is_transient_backend_error,
    _normalize_plan,
    _normalize_questions,
    _sanitize_subtask_dag,
    _shell_env,
    _strip_control_blocks,
    build_sprint_from_ask_thread,
    derive_sprint_title_from_ask,
)
from .dag_recovery import DagRecoveryMixin, _RESUME_CONTINUATION_PROMPT
from .quick_ask import QuickAskMixin
from .releases import ReleaseMixin
from .shipping import ShippingMixin
from .verify_summary import _DONE_TOOL_STATES

__all__ = [
    "CLARIFY_SCHEMA",
    "SUMMARY_SCHEMA",
    "TaskRunner",
    "_build_ask_prompt",
    "_build_execute_prompt",
    "build_sprint_from_ask_thread",
    "derive_sprint_title_from_ask",
]


_SHUTDOWN_CHECKPOINT_MSG = "Paused cleanly for system update — will resume automatically on startup."
_STALL_RESUME_PROMPT = (
    "The previous turn stalled due to a transient connection hang. "
    "Inspect git status and continue cleanly from where you left off without redoing completed work."
)
_CONFLICT_STALL_RESUME_PROMPT = (
    "The previous git rebase conflict resolution turn was interrupted by a transient connection issue. "
    "Inspect `git status`, finish resolving any remaining conflict markers, stage the resolved files (`git add`), "
    "and complete `GIT_EDITOR=true git rebase --continue`. "
    "Do NOT run full test suites during this conflict-resolution turn — Swarm automatically runs post-rebase verification right after."
)



class TaskRunner(DagRecoveryMixin, ReleaseMixin, ShippingMixin, QuickAskMixin):
    """Concurrent background task executor with bounded parallelism, MergeQueue, and autonomous CIWatcher."""

    def __init__(
        self,
        db: Database,
        backends: BackendRegistry,
        data_dir: Path,
        *,
        ci_poll_interval: float = 25.0,
    ) -> None:
        self.db = db
        self.backends = backends
        self.data_dir = Path(data_dir)
        self.worktrees_root = self.data_dir / "worktrees"
        self.worktrees_root.mkdir(parents=True, exist_ok=True)
        self._pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="wb-task")
        self._ops_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="wb-ops")
        self._ask_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="wb-ask")
        self._lock = threading.Lock()
        self._shutting_down = threading.Event()
        self._shutdown_notified: set[str] = set()
        self._cancels: dict[str, threading.Event] = {}
        self._procs: dict[str, dict[str, Any]] = {}
        self._active: set[str] = set()
        self._requeue_after_cancel: dict[str, tuple[bool, str, bool, bool]] = {}
        self._shipping_active: set[str] = set()
        self._shipping_inflight: set[str] = set()
        self._verify_proofs: set[tuple[str, str, str]] = set()
        self._ephemeral_env: dict[str, dict[str, str]] = {}
        self._ask_lock = threading.Lock()
        self._ask_cancels: dict[str, threading.Event] = {}
        self._ask_procs: dict[str, dict[str, Any]] = {}
        self._ask_active: set[str] = set()
        self._ask_gen: dict[str, int] = {}
        self._ask_active_gen: dict[str, int] = {}
        self._pending: deque[tuple[str, bool, str, bool, bool]] = deque()
        self._pending_ids: set[str] = set()
        self._merge_locks: dict[str, threading.Lock] = {}
        self._fetch_locks: dict[str, threading.Lock] = {}
        # Autonomous CI watcher & ReleaseManager state
        self._ci_poll_interval = max(0.5, ci_poll_interval)
        self._release_debounce_seconds = 45.0
        self._deploy_detect_grace_seconds = 45.0
        self._deploy_timeout_seconds = 2700.0
        self._release_rerun_grace_seconds = 60.0
        self._release_stuck_timeout_seconds = 1200.0
        self._self_release_max_wait_seconds = 600.0
        self._recovery_backoff_seconds = 3.0
        self._ci_stop = threading.Event()
        self._ci_wake = threading.Event()
        self._ci_fix_attempts: dict[str, int] = {}
        self._ci_rebase_attempts: dict[str, int] = {}
        self._ci_handled_head: dict[str, str] = {}
        self._ci_remediating: set[str] = set()
        self._post_merge_done: set[str] = set()
        self._release_last_ship_ts: dict[str, float] = {}
        self._release_wait_since: dict[str, float] = {}
        self._release_deploy_started: dict[str, float] = {}
        self._release_deploy_fix_attempts: dict[str, int] = {}
        self._release_deploy_fixed_commits: dict[str, str] = {}
        self._release_busy: set[str] = set()
        self._release_slot_owner: dict[str, int] = {}
        self._release_procs: dict[str, subprocess.Popen[Any]] = {}
        self._release_fixed_heads: dict[str, str] = {}
        self._release_fix_attempts: dict[str, int] = {}
        self._release_updated_heads: dict[str, str] = {}
        self._release_rerun_grace_ts: dict[str, float] = {}
        self._release_merge_fail_counts: dict[str, int] = {}
        self._release_merge_fail_heads: dict[str, str] = {}
        self._release_last_poll_ts: float = 0.0
        self._ci_thread = threading.Thread(target=self._ci_watch_loop, name="wb-ci-watch", daemon=True)
        self._ci_thread.start()

    def _merge_lock_for(self, project_id: str) -> threading.Lock:
        with self._lock:
            lk = self._merge_locks.get(project_id)
            if lk is None:
                lk = threading.Lock()
                self._merge_locks[project_id] = lk
            return lk

    def _fetch_lock_for(self, project_id: str) -> threading.Lock:
        with self._lock:
            lk = self._fetch_locks.get(project_id)
            if lk is None:
                lk = threading.Lock()
                self._fetch_locks[project_id] = lk
            return lk

    def _max_parallel(self) -> int:
        try:
            n = int(self.db.get_setting("max_parallel_tasks", 6))
            return max(1, min(16, n))
        except Exception:
            return 6

    def set_ephemeral_env(self, task_id: str, env_vars: dict[str, str]) -> None:
        """Hold memory-only run env vars strictly in RAM keyed by task_id (never persisted or logged)."""
        if not task_id or not env_vars:
            return
        with self._lock:
            self._ephemeral_env[task_id] = dict(env_vars)

    def _get_ephemeral_env(self, task_id: str) -> dict[str, str] | None:
        with self._lock:
            stored = self._ephemeral_env.get(task_id)
            return dict(stored) if stored else None

    def clear_ephemeral_env(self, task_id: str) -> None:
        with self._lock:
            stored = self._ephemeral_env.pop(task_id, None)
            if stored is not None:
                for k in list(stored.keys()):
                    stored[k] = ""
                stored.clear()

    def _record_shutdown_checkpoint(self, task_id: str) -> None:
        """Post a single quiet checkpoint note during graceful shutdown without altering task status."""
        with self._lock:
            if task_id in self._shutdown_notified:
                return
            self._shutdown_notified.add(task_id)
        try:
            self.db.flush_active_seconds(task_id)
            task = self.db.get_task(task_id)
            if task and task["status"] in ("queued", "triaging", "planning", "running", "verifying", "shipping"):
                self.db.add_message(
                    task_id,
                    "system",
                    _SHUTDOWN_CHECKPOINT_MSG,
                    project_id=task["project_id"],
                )
        except Exception:
            pass

    def shutdown(self) -> None:
        self._shutting_down.set()
        self._ci_stop.set()
        self._ci_wake.set()
        tracked_procs: list[tuple[subprocess.Popen[Any], set[int]]] = []
        with self._lock:
            self._pending.clear()
            self._pending_ids.clear()
            self._requeue_after_cancel.clear()
            for stored in self._ephemeral_env.values():
                for k in list(stored.keys()):
                    stored[k] = ""
                stored.clear()
            self._ephemeral_env.clear()
            active_task_ids = list(self._active | self._shipping_active | self._ci_remediating)
            for ev in self._cancels.values():
                ev.set()
            for holder in self._procs.values():
                proc = holder.get("proc")
                if proc is not None:
                    snap = _inspect_descendant_activity(proc.pid)
                    desc = set(snap.pids) if snap else set()
                    tracked_procs.append((proc, desc))
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                    for dpid in desc:
                        try:
                            os.kill(dpid, signal.SIGTERM)
                        except Exception:
                            pass
        with self._ask_lock:
            for ev in self._ask_cancels.values():
                ev.set()
            for holder in self._ask_procs.values():
                proc = holder.get("proc")
                if proc is not None:
                    snap = _inspect_descendant_activity(proc.pid)
                    desc = set(snap.pids) if snap else set()
                    tracked_procs.append((proc, desc))
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                    for dpid in desc:
                        try:
                            os.kill(dpid, signal.SIGTERM)
                        except Exception:
                            pass

        # Record quiet pause checkpoints while SQLite is still open; never mark tasks cancelled/failed.
        for tid in active_task_ids:
            self._record_shutdown_checkpoint(tid)

        # Wait briefly (up to 2s) for child processes to terminate cleanly on SIGTERM
        # and active worker turns to unwind before escalating survivors to SIGKILL.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            procs_alive = any(p.poll() is None for p, _ in tracked_procs)
            with self._lock:
                workers_alive = bool(self._active or self._shipping_active or self._ci_remediating)
            with self._ask_lock:
                asks_alive = bool(self._ask_active)
            if not procs_alive and not workers_alive and not asks_alive:
                break
            time.sleep(0.05)

        # Escalate any surviving tracked process groups and descendants to SIGKILL and wait up to 1s for reaping.
        for proc, desc in tracked_procs:
            _kill_process_tree(proc, extra_pids=desc, grace_seconds=0.0)
        reap_deadline = time.monotonic() + 1.0
        for proc, _ in tracked_procs:
            remaining = reap_deadline - time.monotonic()
            if remaining <= 0:
                break
            if proc.poll() is None:
                try:
                    proc.wait(timeout=remaining)
                except Exception:
                    pass

        # Join CI watcher briefly before closing the DB.
        if self._ci_thread.is_alive():
            self._ci_thread.join(timeout=2.0)

        # Flush any active execution clocks while SQLite is still open.
        try:
            open_clocks = self.db.query_all("SELECT id FROM tasks WHERE active_since != ''")
            for row in open_clocks:
                self.db.flush_active_seconds(str(row["id"]))
        except Exception:
            pass

        self._pool.shutdown(wait=False)
        self._ops_pool.shutdown(wait=False)
        self._ask_pool.shutdown(wait=False)
        try:
            if hasattr(self.backends, "agy") and hasattr(self.backends.agy, "cleanup_login_proc"):
                self.backends.agy.cleanup_login_proc()
        except Exception:
            pass

    def _dispatch_pending(self) -> None:
        jobs: list[tuple[str, bool, str, bool, bool, threading.Event, dict[str, Any]]] = []
        blocked_to_fail: list[tuple[dict[str, Any], list[str]]] = []
        with self._lock:
            while not self._shutting_down.is_set() and len(self._active) < self._max_parallel():
                job = self._pop_next_locked(blocked_to_fail)
                if job is None:
                    break
                jobs.append(job)
        for task, b_ids in blocked_to_fail:
            self._fail_blocked_task(task, b_ids)
        for nid, sc, fu, rp, vo, ev, holder in jobs:
            self._pool.submit(self._run_safe, nid, ev, holder, sc, fu, rp, vo)

    def _clear_active_and_dispatch(self, task_id: str) -> bool:
        """Clear active state; atomically re-enqueue if interrupted for requeue. Returns True if requeued."""
        requeued = False
        with self._lock:
            requeue_spec = self._requeue_after_cancel.pop(task_id, None)
            if (
                requeue_spec is not None
                and not self._shutting_down.is_set()
                and task_id not in self._pending_ids
                and task_id not in self._shipping_active
                and task_id not in self._shipping_inflight
                and task_id not in self._ci_remediating
            ):
                # Reset DB status to "queued" BEFORE publishing task_id into _pending
                # and BEFORE releasing self._lock (while task_id is still excluded from _pop_next_locked).
                try:
                    cur = self.db.get_task(task_id)
                    if cur and cur.get("status") != "queued":
                        self.db.update_task(
                            task_id,
                            {"status": "queued", "error": "", "finished_at": ""},
                            emit_event=False,
                        )
                except Exception:
                    pass
                sc, fu, rp, vo = requeue_spec
                self._pending.append((task_id, sc, fu, rp, vo))
                self._pending_ids.add(task_id)
                requeued = True
            self._active.discard(task_id)
            self._cancels.pop(task_id, None)
            self._procs.pop(task_id, None)
        self._dispatch_pending()
        return requeued

    def _pop_next_locked(
        self,
        blocked_to_fail: list[tuple[dict[str, Any], list[str]]] | None = None,
    ) -> tuple[str, bool, str, bool, bool, threading.Event, dict[str, Any]] | None:
        if self._shutting_down.is_set() or len(self._active) >= self._max_parallel():
            return None
        kept: deque[tuple[str, bool, str, bool, bool]] = deque()
        picked: tuple[str, bool, str, bool, bool, threading.Event, dict[str, Any]] | None = None
        while self._pending:
            item = self._pending.popleft()
            tid, sc, fu, rp, vo = item
            if (
                tid in self._active
                or tid in self._shipping_active
                or tid in self._shipping_inflight
                or tid in self._ci_remediating
            ):
                self._pending_ids.discard(tid)
                continue
            task = self.db.get_task(tid)
            if not task or task.get("status") in ("stopped", "failed", "shipped"):
                self._pending_ids.discard(tid)
                continue
            dep_state, dep_ids = self._dependency_state(task)
            if dep_state == "blocked":
                self._pending_ids.discard(tid)
                if blocked_to_fail is not None:
                    blocked_to_fail.append((task, dep_ids))
                continue
            if dep_state == "waiting":
                kept.append(item)
                continue
            self._pending_ids.discard(tid)
            self._active.add(tid)
            ev = threading.Event()
            holder: dict[str, Any] = {}
            self._cancels[tid] = ev
            self._procs[tid] = holder
            picked = (tid, sc, fu, rp, vo, ev, holder)
            break
        if kept:
            kept.extend(self._pending)
            self._pending = kept
        return picked

    def is_shipping(self, task_id: str) -> bool:
        with self._lock:
            return (
                task_id in self._shipping_active
                or task_id in self._shipping_inflight
                or task_id in self._ci_remediating
            )

    def is_running(self, task_id: str) -> bool:
        with self._lock:
            return (
                task_id in self._active
                or task_id in self._shipping_active
                or task_id in self._shipping_inflight
                or task_id in self._ci_remediating
            )

    def interrupt_and_requeue(
        self,
        task_id: str,
        *,
        skip_clarify: bool = False,
        follow_up_prompt: str = "",
        revise_plan: bool = False,
        verify_only: bool = False,
        reset_status: bool = False,
    ) -> bool:
        """Cancel an active turn WITHOUT marking it stopped or clearing ephemeral_env, atomically re-enqueuing on exit."""
        if self._shutting_down.is_set():
            return False
        need_dispatch = False
        with self._lock:
            if self._shutting_down.is_set():
                return False
            if (
                task_id in self._shipping_active
                or task_id in self._shipping_inflight
                or task_id in self._ci_remediating
            ):
                return False
            if task_id in self._active:
                self._requeue_after_cancel[task_id] = (skip_clarify, follow_up_prompt, revise_plan, verify_only)
                ev = self._cancels.get(task_id)
                holder = self._procs.get(task_id)
                if ev:
                    ev.set()
                proc = holder.get("proc") if holder else None
                if proc is not None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                return True
            if task_id in self._pending_ids:
                if reset_status:
                    self.db.update_task(task_id, {"status": "queued", "error": "", "finished_at": ""})
                self._pending = deque(x for x in self._pending if x[0] != task_id)
                self._pending.append((task_id, skip_clarify, follow_up_prompt, revise_plan, verify_only))
                need_dispatch = True
        if need_dispatch:
            self._dispatch_pending()
            return True
        return self.enqueue(
            task_id,
            skip_clarify=skip_clarify,
            follow_up_prompt=follow_up_prompt,
            revise_plan=revise_plan,
            verify_only=verify_only,
            reset_status=reset_status,
        )

    def stop_task(self, task_id: str, *, _cascade: bool = False) -> bool:
        self.clear_ephemeral_env(task_id)
        with self._lock:
            self._requeue_after_cancel.pop(task_id, None)
            if task_id in self._pending_ids:
                self._pending = deque(x for x in self._pending if x[0] != task_id)
                self._pending_ids.discard(task_id)
            ev = self._cancels.get(task_id)
            holder = self._procs.get(task_id)
            if ev:
                ev.set()
            proc = holder.get("proc") if holder else None
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        task = self.db.get_task(task_id)
        if not task:
            return False
        stoppable = (
            "queued",
            "triaging",
            "planning",
            "swarming",
            "running",
            "verifying",
            "watching_ci",
            "shipping",
            "needs_input",
            "awaiting_approval",
        )
        if task["status"] not in stoppable:
            return False

        was_swarming = task["status"] == "swarming"
        # Mark parent stopped FIRST so concurrent child exit rollups never overwrite user stop.
        self.db.update_task(task_id, {"status": "stopped", "error": "Stopped by user", "finished_at": utcnow()})
        self.db.dismiss_open_questions(task_id, "Dismissed: task stopped by user.", answered_by="system")
        self.db.add_message(task_id, "system", "Task stopped by user.", project_id=task["project_id"])
        if was_swarming and not _cascade:
            children = self.db.list_child_tasks(task_id)
            # Stop queued children BEFORE cancelling running children so a cancelled child's
            # exit handler never fails a sibling queued dependent with a prereq-blocked error.
            for child in children:
                if child.get("status") == "queued":
                    self.stop_task(child["id"], _cascade=True)
            for child in children:
                if child.get("status") in stoppable and child.get("status") != "queued":
                    self.stop_task(child["id"], _cascade=True)
        if not _cascade:
            self._sync_parent_mission(task_id)
            self._on_task_terminal_state(task_id, "stopped")
        return True

    def enqueue(
        self,
        task_id: str,
        *,
        skip_clarify: bool = False,
        follow_up_prompt: str = "",
        revise_plan: bool = False,
        verify_only: bool = False,
        reset_status: bool = False,
    ) -> bool:
        """Schedule a task on the bounded concurrent pool; excess or dependency-gated tasks wait cleanly."""
        if self._shutting_down.is_set():
            return False
        task = self.db.get_task(task_id)
        if task and task.get("status") == "queued":
            dep_state, dep_ids = self._dependency_state(task)
            if dep_state == "blocked":
                self._fail_blocked_task(task, dep_ids)
                return False
        with self._lock:
            if self._shutting_down.is_set():
                return False
            if (
                task_id in self._active
                or task_id in self._pending_ids
                or task_id in self._shipping_active
                or task_id in self._shipping_inflight
                or task_id in self._ci_remediating
            ):
                return False
            if reset_status:
                self.db.update_task(task_id, {"status": "queued", "error": "", "finished_at": ""})
            self._pending.append((task_id, skip_clarify, follow_up_prompt, revise_plan, verify_only))
            self._pending_ids.add(task_id)
        self._dispatch_pending()
        return True

    def _run_safe(
        self,
        task_id: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        skip_clarify: bool,
        follow_up_prompt: str,
        revise_plan: bool = False,
        verify_only: bool = False,
    ) -> None:
        try:
            self._execute_pipeline(task_id, cancel_ev, proc_holder, skip_clarify, follow_up_prompt, revise_plan, verify_only)
        except Exception as exc:
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            if cancel_ev.is_set():
                return
            task = self.db.get_task(task_id)
            pid = task["project_id"] if task else ""
            self.db.update_task(task_id, {"status": "failed", "error": str(exc), "finished_at": utcnow()})
            self.db.dismiss_open_questions(task_id, "Dismissed: task failed.", answered_by="system")
            self.db.add_message(task_id, "system", f"Unexpected runner error: {exc}", project_id=pid)
        finally:
            requeued = self._clear_active_and_dispatch(task_id)
            if not self._shutting_down.is_set() and not requeued:
                self._sync_parent_mission(task_id)
                latest = self.db.get_task(task_id)
                if latest is None or latest.get("status") in ("ready", "shipped", "failed", "stopped"):
                    self.clear_ephemeral_env(task_id)
                if latest and (
                    latest.get("status") in ("failed", "stopped")
                    or (latest.get("status") == "ready" and (latest.get("error") or "").strip())
                ):
                    self._on_task_terminal_state(task_id, latest["status"])

    def _resolve_backend_model(self, project: dict[str, Any], task: dict[str, Any]) -> tuple[str, str, str]:
        backend_id = task.get("backend") or project.get("default_backend") or self.db.get_setting("default_backend", "agy")
        model = task.get("model") or project.get("default_model") or self.db.get_setting("default_model", "")
        effort = task.get("effort") or project.get("default_effort") or self.db.get_setting("default_effort", "high")
        return backend_id, model, effort

    def _stream_handler(
        self,
        task_id: str,
        project_id: str,
        *,
        save_session: bool = True,
        wt_dir: Path | None = None,
        verify_cmd: str = "",
    ):
        def _on_event(ev: dict[str, Any]) -> None:
            etype = ev.get("type")
            if etype == "text_delta":
                self.db.emit("stream.delta", ev, task_id=task_id, project_id=project_id, persist=False)
            elif etype == "tool":
                # Persist completed tool calls for replay; stream active ones live
                persist = str(ev.get("state") or "").strip().upper() in _DONE_TOOL_STATES
                self.db.emit("stream.tool", ev, task_id=task_id, project_id=project_id, persist=persist)
                if persist and wt_dir is not None and verify_cmd and self._tool_event_passed_verify_cmd(ev, verify_cmd, wt_dir=wt_dir):
                    tree_sha = snapshot_worktree_tree_sha(wt_dir)
                    if tree_sha:
                        self._record_verify_proof(project_id, tree_sha, verify_cmd)
            elif etype == "subagent":
                self.db.emit("stream.subagent", ev, task_id=task_id, project_id=project_id, persist=True)
            elif etype == "init" and save_session:
                init_patch: dict[str, Any] = {}
                sid = ev.get("session_id")
                if sid:
                    init_patch["session_id"] = sid
                init_model = str(ev.get("model") or "").strip()
                if init_model:
                    init_patch["model"] = init_model
                if init_patch:
                    self.db.update_task(task_id, init_patch, emit_event=False)
        return _on_event

    @staticmethod
    def _execution_idle_timeout_seconds(model: str, effort: str) -> int:
        """Give deep-thinking/high/carbon models a wider non-tool idle window (600s vs 300s)."""
        m_low = (model or "").strip().lower()
        e_low = (effort or "").strip().lower()
        if any(tok in m_low for tok in ("carbon", "xhigh", "-high", "thinking", "opus")) or e_low in ("high", "xhigh", "max"):
            return 600
        return 300

    @staticmethod
    def _backend_accepts_kwarg(backend: Any, kwarg_name: str) -> bool:
        try:
            sig = inspect.signature(backend.run_turn)
            if kwarg_name in sig.parameters:
                return True
            return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        except Exception:
            return False

    def _run_turn_with_recovery(
        self,
        *,
        task_id: str,
        project_id: str,
        backend: Any,
        cwd: Path,
        prompt: str,
        session_id: str,
        model: str,
        effort: str,
        timeout_seconds: int,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        preserve_rebase: bool = False,
        early_done_check: Callable[[], bool] | None = None,
        verify_cmd: str = "",
        fresh_prompt: str = "",
        save_session: bool = True,
        idle_timeout_seconds: int | None = None,
    ) -> tuple[TurnResult, int]:
        """Run an execution turn with up to 2 automatic recovery attempts on stall/interrupt/transient errors.

        Attempt 1 resumes the same session_id in the existing worktree.
        Attempt 2 falls back to a fresh session (session_id='') in the same worktree so a wedged session
        never permanently fails a task.
        When `preserve_rebase=True`, stale git lock files are cleared without aborting the active rebase.
        When `early_done_check` returns True after a failed turn, recovery short-circuits immediately.
        """
        base_fresh_prompt = (fresh_prompt or prompt).strip()
        effective_idle_timeout = (
            idle_timeout_seconds
            if idle_timeout_seconds is not None
            else self._execution_idle_timeout_seconds(model, effort)
        )

        def _invoke(turn_prompt: str, sid: str) -> TurnResult:
            turn_kwargs: dict[str, Any] = {
                "cwd": cwd,
                "prompt": turn_prompt,
                "session_id": sid,
                "model": model,
                "effort": effort,
                "timeout_seconds": timeout_seconds,
                "on_event": self._stream_handler(
                    task_id,
                    project_id,
                    save_session=save_session,
                    wt_dir=cwd if verify_cmd else None,
                    verify_cmd=verify_cmd,
                ),
                "cancel_event": cancel_ev,
                "proc_holder": proc_holder,
            }
            if effective_idle_timeout is not None and self._backend_accepts_kwarg(backend, "idle_timeout_seconds"):
                turn_kwargs["idle_timeout_seconds"] = effective_idle_timeout
            ephem_env = self._get_ephemeral_env(task_id)
            if ephem_env:
                turn_kwargs["extra_env"] = ephem_env
            turn_res = backend.run_turn(**turn_kwargs)
            self._record_usage(task_id, turn_res, backend=getattr(backend, "id", ""), model=model)
            if save_session and turn_res.session_id:
                try:
                    self.db.update_task(task_id, {"session_id": turn_res.session_id}, emit_event=False)
                except Exception:
                    pass
            return turn_res

        def _fresh_session_prompt() -> str:
            if preserve_rebase:
                return (
                    f"{base_fresh_prompt}\n\n"
                    "The previous session was interrupted mid-rebase, so you are continuing in a fresh session "
                    "inside the same worktree. Inspect `git status`, finish resolving any remaining conflict markers, "
                    "and complete `GIT_EDITOR=true git rebase --continue` without running full test suites."
                )
            return (
                f"{base_fresh_prompt}\n\n"
                "The previous session could not be resumed, so you are continuing "
                "in a fresh session inside the same worktree. Inspect git status and continue cleanly "
                "from where it left off without redoing completed work."
            )

        res = _invoke(prompt, session_id)
        if self._shutting_down.is_set() or cancel_ev.is_set():
            return res, 0
        if res.ok:
            return res, 0
        if early_done_check is not None and early_done_check():
            return res, 0

        # Attempt 0 stale/expired session fallback (matching Quick Ask): switch immediately to a fresh session.
        if bool(session_id) and _is_session_error(res.error):
            self.db.add_message(
                task_id,
                "system",
                "Previous session expired or unavailable — starting a fresh session in the same workspace…",
                project_id=project_id,
            )
            if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
                return res, 1
            if self._shutting_down.is_set() or cancel_ev.is_set():
                return res, 1
            cleanup_interrupted_git_state(cwd, abort_in_progress=not preserve_rebase)
            if save_session:
                try:
                    self.db.update_task(task_id, {"session_id": ""}, emit_event=False)
                except Exception:
                    pass
            res = _invoke(_fresh_session_prompt(), "")
            if self._shutting_down.is_set() or cancel_ev.is_set() or res.ok:
                return res, 1
            if early_done_check is not None and early_done_check():
                return res, 1
            if not _is_transient_backend_error(res.error):
                return res, 1
            # One additional transient retry in the same fresh-session worktree
            self.db.add_message(
                task_id,
                "system",
                "Temporary connection hiccup — retrying automatically in the same workspace…",
                project_id=project_id,
            )
            if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
                return res, 2
            if self._shutting_down.is_set() or cancel_ev.is_set():
                return res, 2
            cleanup_interrupted_git_state(cwd, abort_in_progress=not preserve_rebase)
            res = _invoke(_fresh_session_prompt(), "")
            return res, 2

        if not _is_transient_backend_error(res.error):
            return res, 0

        # Recovery Attempt 1: keep task running, resume same session_id in existing worktree
        low_err = (res.error or "").lower()
        if "stalled" in low_err:
            note1 = "Connection stalled — resuming automatically from where it left off…"
        elif "interrupted" in low_err:
            note1 = "Connection interrupted — resuming automatically from where it left off…"
        else:
            note1 = "Temporary connection hiccup — resuming automatically from where it left off…"
        self.db.add_message(task_id, "system", note1, project_id=project_id)

        if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
            return res, 1
        if self._shutting_down.is_set() or cancel_ev.is_set():
            return res, 1

        cleanup_interrupted_git_state(cwd, abort_in_progress=not preserve_rebase)
        latest_task = self.db.get_task(task_id) if save_session else None
        resume_sid = (
            res.session_id
            or (latest_task.get("session_id") if latest_task else "")
            or session_id
            or ""
        ).strip()
        resume_hint = _CONFLICT_STALL_RESUME_PROMPT if preserve_rebase else _STALL_RESUME_PROMPT
        attempt1_prompt = (
            resume_hint
            if resume_sid
            else f"{base_fresh_prompt}\n\n{resume_hint}"
        )
        res = _invoke(attempt1_prompt, resume_sid)
        if self._shutting_down.is_set() or cancel_ev.is_set() or res.ok:
            return res, 1
        if early_done_check is not None and early_done_check():
            return res, 1

        # Recovery Attempt 2: fallback to a fresh session (session_id="") in the SAME worktree
        if not (_is_transient_backend_error(res.error) or (bool(resume_sid) and _is_session_error(res.error))):
            return res, 1

        self.db.add_message(
            task_id,
            "system",
            "Previous session stopped responding — starting a fresh session in the same workspace to finish…",
            project_id=project_id,
        )
        if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
            return res, 2
        if self._shutting_down.is_set() or cancel_ev.is_set():
            return res, 2

        cleanup_interrupted_git_state(cwd, abort_in_progress=not preserve_rebase)
        if save_session:
            try:
                self.db.update_task(task_id, {"session_id": ""}, emit_event=False)
            except Exception:
                pass
        res = _invoke(_fresh_session_prompt(), "")
        return res, 2

    def _revise_plan_readonly(
        self,
        task_id: str,
        project: dict[str, Any],
        task: dict[str, Any],
        backend: Any,
        model: str,
        effort: str,
        feedback: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
    ) -> None:
        """Fast read-only plan revision in place without creating a worktree."""
        repo = Path(project["path"])
        self.db.update_task(task_id, {"status": "planning", "error": ""})
        rev_prompt = _build_plan_revision_prompt(project, task, self.db, feedback)
        rev_res = backend.run_turn(
            cwd=repo,
            prompt=rev_prompt,
            session_id="",
            model=model,
            effort="medium" if effort in ("high", "xhigh", "max", "") else effort,
            json_schema=CLARIFY_SCHEMA,
            read_only=True,
            timeout_seconds=120,
            on_event=self._stream_handler(task_id, project["id"], save_session=False),
            cancel_event=cancel_ev,
            proc_holder=proc_holder,
        )
        self._record_usage(task_id, rev_res, backend=getattr(backend, "id", ""), model=model)
        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return
        if cancel_ev.is_set():
            return

        if rev_res.ok and isinstance(rev_res.structured, dict):
            s = rev_res.structured
            plan = _normalize_plan(s.get("plan"), s.get("plan_summary", ""))
            plan_text = _format_plan_text(plan, s.get("plan_summary", ""))
            patch: dict[str, Any] = {"error": ""}
            if s.get("title"):
                patch["title"] = str(s["title"])[:100]
            if plan:
                patch["plan_json"] = json.dumps(plan)
            if plan_text:
                patch["plan_text"] = plan_text

            questions = _normalize_questions(s.get("questions"))
            if not s.get("clear", True) and questions:
                self.db.update_task(task_id, patch)
                self.db.add_questions(task_id, questions, project_id=project["id"])
                self.db.add_message(
                    task_id,
                    "assistant",
                    "Quick question before finalizing the updated plan:",
                    metadata={"plan_summary": plan_text},
                    project_id=project["id"],
                )
                self.db.update_task(task_id, {"status": "needs_input"})
                return

            patch["status"] = "awaiting_approval"
            self.db.update_task(task_id, patch)
            self.db.add_message(
                task_id,
                "assistant",
                f"### Updated Plan\n\n{plan_text or 'Plan updated and ready for your approval.'}",
                metadata={"plan_updated": True},
                project_id=project["id"],
            )
            return

        # Keep task in awaiting_approval with prior plan intact if revision failed;
        # if no plan exists yet, mark failed so we never offer Approve on an empty plan.
        has_prior_plan = bool((task.get("plan_text") or "").strip() or (task.get("plan_json") or "").strip())
        err = rev_res.error or "Could not update the plan — please try again."
        fail_status = "awaiting_approval" if has_prior_plan else "failed"
        fail_patch: dict[str, Any] = {"status": fail_status, "error": err}
        if fail_status == "failed":
            fail_patch["finished_at"] = utcnow()
        self.db.update_task(task_id, fail_patch)
        self.db.add_message(task_id, "system", f"Plan update failed: {err}", project_id=project["id"])

    def _execute_pipeline(
        self,
        task_id: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        skip_clarify: bool,
        follow_up_prompt: str,
        revise_plan: bool = False,
        verify_only: bool = False,
    ) -> None:
        task = self.db.get_task(task_id)
        if not task:
            return
        project = self.db.get_project(task["project_id"])
        if not project:
            return
        repo = Path(project["path"])
        backend_id, model, effort = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)

        start_patch: dict[str, Any] = {}
        if not task.get("started_at"):
            start_patch["started_at"] = utcnow()
        resolved_model = model or (backend.default_model() if hasattr(backend, "default_model") else "")
        if resolved_model and not (task.get("model") or "").strip():
            start_patch["model"] = resolved_model
        if backend_id and task.get("backend") != backend_id:
            start_patch["backend"] = backend_id
        if start_patch:
            task = self.db.update_task(task_id, start_patch) or task

        # Fast read-only plan iteration: never spin up a worktree while awaiting approval
        if revise_plan:
            self._revise_plan_readonly(
                task_id, project, task, backend, model, effort, follow_up_prompt, cancel_ev, proc_holder
            )
            return

        # --- Stage 1: Fast Read-Only Clarify / Plan / Adaptive Swarm Fan-Out ---
        auto_clarify = bool(self.db.get_setting("auto_clarify", True))
        auto_decompose = bool(self.db.get_setting("auto_decompose", True))
        is_child = bool(task.get("parent_task_id"))
        should_triage = (
            not verify_only
            and not skip_clarify
            and not follow_up_prompt
            and not task.get("session_id")
            and not is_child
            and (auto_clarify or task["mode"] in ("plan", "swarm"))
        )

        if should_triage:
            self.db.update_task(task_id, {"status": "triaging", "error": ""})
            allow_swarm = auto_decompose or task["mode"] == "swarm"
            triage_prompt = _build_clarify_prompt(project, task, self.db, allow_swarm=allow_swarm)
            triage_effort = "medium" if effort in ("high", "xhigh", "max", "") else effort
            triage_res = backend.run_turn(
                cwd=repo,
                prompt=triage_prompt,
                model=model,
                effort=triage_effort,
                json_schema=CLARIFY_SCHEMA,
                read_only=True,
                timeout_seconds=180,
                on_event=self._stream_handler(task_id, project["id"], save_session=False),
                cancel_event=cancel_ev,
                proc_holder=proc_holder,
            )
            self._record_usage(task_id, triage_res, backend=backend_id, model=model)
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            if cancel_ev.is_set():
                return

            triage_recovered = 0
            if not triage_res.ok and _is_transient_backend_error(triage_res.error):
                triage_recovered = 1
                self.db.add_message(
                    task_id,
                    "system",
                    "Connection hiccup while reviewing the request — retrying automatically…",
                    project_id=project["id"],
                )
                if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
                    if self._shutting_down.is_set():
                        self._record_shutdown_checkpoint(task_id)
                    return
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return
                triage_res = backend.run_turn(
                    cwd=repo,
                    prompt=triage_prompt,
                    model=model,
                    effort=triage_effort,
                    json_schema=CLARIFY_SCHEMA,
                    read_only=True,
                    timeout_seconds=180,
                    on_event=self._stream_handler(task_id, project["id"], save_session=False),
                    cancel_event=cancel_ev,
                    proc_holder=proc_holder,
                )
                self._record_usage(task_id, triage_res, backend=backend_id, model=model)
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return
                if cancel_ev.is_set():
                    return

            if triage_res.ok and isinstance(triage_res.structured, dict):
                s = triage_res.structured
                plan = _normalize_plan(s.get("plan"), s.get("plan_summary", ""))
                plan_text = _format_plan_text(plan, s.get("plan_summary", ""))
                patch: dict[str, Any] = {}
                if s.get("title"):
                    patch["title"] = str(s["title"])[:100]
                if plan:
                    patch["plan_json"] = json.dumps(plan)
                if plan_text:
                    patch["plan_text"] = plan_text
                if patch:
                    task = self.db.update_task(task_id, patch) or task

                questions = _normalize_questions(s.get("questions"))
                if not s.get("clear", True) and questions:
                    self.db.add_questions(task_id, questions, project_id=project["id"])
                    self.db.add_message(
                        task_id,
                        "assistant",
                        "Quick clarification needed before getting started:",
                        metadata={"plan_summary": plan_text},
                        project_id=project["id"],
                    )
                    self.db.update_task(task_id, {"status": "needs_input"})
                    return

                if task["mode"] == "plan" or bool(s.get("needs_plan_approval", False)):
                    self.db.add_message(
                        task_id,
                        "assistant",
                        f"### Proposed Plan\n\n{plan_text or 'Ready to implement.'}",
                        project_id=project["id"],
                    )
                    self.db.update_task(task_id, {"status": "awaiting_approval"})
                    return

                # Adaptive Swarm DAG Fan-Out (2..5 workers in isolated worktrees with wave gating!)
                raw_subs = [
                    sub
                    for sub in (s.get("subtasks") or [])
                    if isinstance(sub, dict) and sub.get("title") and sub.get("prompt")
                ][:5]
                if allow_swarm and s.get("scope") == "swarm" and len(raw_subs) >= 2:
                    dag_deps = _sanitize_subtask_dag(raw_subs)
                    parent_att_ids = [a["id"] for a in self.db.list_attachments(task_id)]
                    self.db.update_task(
                        task_id,
                        {"status": "swarming", "diff_summary": f"0/{len(raw_subs)} workers done"},
                    )
                    bullet_lines: list[str] = []
                    for idx, sub in enumerate(raw_subs):
                        if dag_deps[idx]:
                            wait_names = ", ".join(str(raw_subs[d]["title"])[:40] for d in dag_deps[idx])
                            bullet_lines.append(f"- **{sub['title']}** _(waits for: {wait_names})_")
                        else:
                            bullet_lines.append(f"- **{sub['title']}**")
                    has_waves = any(dag_deps)
                    header = (
                        f"Swarming **{len(raw_subs)} wave-ordered worker agents** in isolated worktrees:"
                        if has_waves
                        else f"Swarming **{len(raw_subs)} parallel worker agents** in isolated worktrees:"
                    )
                    self.db.add_message(
                        task_id,
                        "assistant",
                        f"{header}\n\n" + "\n".join(bullet_lines),
                        project_id=project["id"],
                    )
                    parent_ephem = self._get_ephemeral_env(task_id)
                    created_children: list[dict[str, Any]] = []
                    for sub in raw_subs:
                        child = self.db.create_task(
                            project_id=project["id"],
                            parent_task_id=task_id,
                            title=str(sub["title"])[:100],
                            prompt=str(sub["prompt"]),
                            mode="ship",
                            backend=backend_id,
                            model=model,
                            effort=effort,
                            created_by=task.get("created_by", "owner"),
                            attachment_ids=parent_att_ids,
                        )
                        if parent_ephem:
                            self.set_ephemeral_env(child["id"], parent_ephem)
                        created_children.append(child)
                    for idx, child in enumerate(created_children):
                        if dag_deps[idx]:
                            dep_task_ids = [created_children[d]["id"] for d in dag_deps[idx]]
                            self.db.update_task(child["id"], {"depends_on_json": json.dumps(dep_task_ids)})
                    for idx, child in enumerate(created_children):
                        if not dag_deps[idx]:
                            self.enqueue(child["id"], skip_clarify=True)
                    return
            elif not triage_res.ok:
                if _is_auth_error(triage_res.error) or task.get("mode") == "plan":
                    friendly_err = _format_friendly_execution_error(triage_res.error, recovery_attempts=triage_recovered)
                    self.db.update_task(
                        task_id,
                        {"status": "failed", "error": friendly_err, "finished_at": utcnow()},
                    )
                    self.db.dismiss_open_questions(task_id, "Dismissed: task failed.", answered_by="system")
                    self.db.add_message(task_id, "system", friendly_err, project_id=project["id"])
                    return
                # Graceful degradation: if triage timed out or hit a backend error after retry,
                # continue directly into single-agent Stage 2 execution instead of failing the task.
                triage_reason = "timed out" if "timed out" in (triage_res.error or "").lower() else "hit a backend error"
                self.db.add_message(
                    task_id,
                    "system",
                    f"Initial request review {triage_reason} — proceeding directly to implementation.",
                    project_id=project["id"],
                )
            elif task.get("mode") == "plan":
                # Never bypass explicit plan mode even if triage returned unstructured text.
                plan_text = _strip_control_blocks(triage_res.text) or "Ready to implement."
                self.db.update_task(task_id, {"plan_text": plan_text, "status": "awaiting_approval"})
                self.db.add_message(
                    task_id,
                    "assistant",
                    f"### Proposed Plan\n\n{plan_text}",
                    project_id=project["id"],
                )
                return

        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return
        if cancel_ev.is_set():
            return

        # --- Stage 2: Isolated Worktree Execution ---
        task = self.db.get_task(task_id) or task
        existing_wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        can_skip_to_verify = verify_only and bool(existing_wt and existing_wt.is_dir() and (existing_wt / ".git").exists())

        if not can_skip_to_verify:
            self.db.update_task(task_id, {"status": "running", "error": ""})

        with self._fetch_lock_for(project["id"]):
            existing_wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
            if existing_wt and existing_wt.is_dir() and (existing_wt / ".git").exists():
                wt_dir = existing_wt
                cur_br = subprocess.run(
                    ["git", "-C", str(wt_dir), "branch", "--show-current"],
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                branch = cur_br or task.get("branch") or ""
                base_commit = task.get("base_commit") or get_branch_head(repo, project["default_branch"], fetch=False)
            else:
                wt_dir, branch, base_commit = ensure_worktree(
                    repo=repo,
                    worktrees_root=self.worktrees_root,
                    project_id=project["id"],
                    task_id=task_id,
                    title=task["title"],
                    default_branch=project["default_branch"],
                )
        task = (
            self.db.update_task(
                task_id,
                {
                    "worktree_path": str(wt_dir),
                    "branch": branch,
                    "base_commit": task.get("base_commit") or base_commit,
                },
            )
            or task
        )

        res_text = ""
        if can_skip_to_verify:
            res_text = self._latest_public_summary(task_id)
        else:
            answered_qa = [
                q
                for q in self.db.list_questions(task_id)
                if q.get("answer") and q.get("answered_by") != "system"
            ]
            full_execute_prompt = _build_execute_prompt(project, task, self.db, answered_qa=answered_qa)
            existing_sid = (task.get("session_id") or "").strip()
            if follow_up_prompt:
                fresh_fallback_prompt = (
                    f"{full_execute_prompt}\n\nLatest follow-up / continuation instructions:\n{follow_up_prompt}"
                )
                exec_prompt = follow_up_prompt if existing_sid else fresh_fallback_prompt
            else:
                exec_prompt = full_execute_prompt
                fresh_fallback_prompt = full_execute_prompt

            exec_idle_timeout = self._execution_idle_timeout_seconds(
                model or task.get("model") or "",
                effort,
            )
            res, recovery_attempts = self._run_turn_with_recovery(
                task_id=task_id,
                project_id=project["id"],
                backend=backend,
                cwd=wt_dir,
                prompt=exec_prompt,
                fresh_prompt=fresh_fallback_prompt,
                session_id=task.get("session_id", ""),
                model=model,
                effort=effort,
                timeout_seconds=3600,
                idle_timeout_seconds=exec_idle_timeout,
                cancel_ev=cancel_ev,
                proc_holder=proc_holder,
                verify_cmd=(project.get("verify_cmd") or "").strip(),
            )
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            if cancel_ev.is_set():
                return

            if not res.ok:
                friendly_err = _format_friendly_execution_error(res.error, recovery_attempts=recovery_attempts)
                self.db.update_task(task_id, {"status": "failed", "error": friendly_err, "finished_at": utcnow()})
                self.db.dismiss_open_questions(task_id, "Dismissed: task failed.", answered_by="system")
                self.db.add_message(task_id, "system", friendly_err, project_id=project["id"])
                return

            res_text = res.text
            if res.text:
                self.db.add_message(
                    task_id,
                    "assistant",
                    res.text,
                    metadata={"duration_seconds": round(res.duration_seconds, 1), "backend": backend_id},
                    project_id=project["id"],
                )
                self._capture_learnings(res.text, project_id=project["id"], task_id=task_id, wt_dir=wt_dir)

            # Did the agent ask for human input mid-run?
            mid_questions = _extract_needs_input(res.text)
            if mid_questions:
                self.db.add_questions(task_id, mid_questions, project_id=project["id"])
                self.db.update_task(task_id, {"status": "needs_input"})
                return

        # --- Stage 3: Fast Local Verification Sensor (devenv-aware, up to 2 auto-fix retries) ---
        verify_cmd = (project.get("verify_cmd") or "").strip()
        if verify_cmd:
            self.db.update_task(task_id, {"status": "verifying"})
            ok_v, v_err, v_interrupted = self._verify_worktree_with_autofix(
                task_id=task_id,
                project=project,
                task=task,
                wt_dir=wt_dir,
                verify_cmd=verify_cmd,
                cancel_ev=cancel_ev,
                proc_holder=proc_holder,
                label="verify",
                max_fix_attempts=2,
                update_task_status=True,
            )
            if v_interrupted:
                return
            if not ok_v:
                head = git_ops._git(wt_dir, "rev-parse", "HEAD", check=False).stdout.strip()
                diff = get_diff_info(wt_dir, task.get("base_commit") or base_commit)
                self.db.update_task(
                    task_id,
                    {
                        "status": "ready",
                        "head_commit": head,
                        "diff_summary": f"+{diff['additions']} -{diff['deletions']} ({len(diff['files'])} files) · verify failed",
                        "error": v_err or f"Verification command failed: {verify_cmd}",
                        "finished_at": utcnow(),
                    },
                )
                return

        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return
        if cancel_ev.is_set():
            return

        # --- Stage 4: Finalize Diff & Autonomous End-to-End Delivery ---
        # When Stage 3 ran and passed, all agent edits were already committed before verify_cmd executed;
        # avoid running commit_wip_if_dirty again so untracked test/build artifacts are not committed.
        if verify_cmd:
            head = git_ops._git(wt_dir, "rev-parse", "HEAD", check=False).stdout.strip()
        else:
            cm = commit_wip_if_dirty_result(wt_dir, task["title"])
            if not cm["ok"]:
                err_msg = f"Failed to commit changes: {cm['error']}"
                self.db.update_task(task_id, {"status": "ready", "error": err_msg, "finished_at": utcnow()})
                self.db.add_message(task_id, "system", err_msg, project_id=project["id"])
                return
            head = cm["head"]
        task = self.db.get_task(task_id) or task
        diff = get_diff_info(wt_dir, task.get("base_commit") or base_commit)
        diff_summary = f"+{diff['additions']} -{diff['deletions']} ({len(diff['files'])} files)"
        self.db.update_task(task_id, {"head_commit": head, "diff_summary": diff_summary})

        ship_mode = project.get("ship_mode", "auto_merge")
        pr_body = _strip_control_blocks(res_text)
        has_repo_changes = bool(diff["files"] or diff.get("commits") or diff.get("commit_count"))
        already_committed = bool(verify_cmd)
        if ship_mode in ("auto_merge", "auto_pr") and not has_repo_changes:
            # Clean 0-file completion (e.g. read-only audit/research worker): transition to shipped
            # so downstream DAG `depends_on` workers unblock immediately instead of deadlocking in `ready`.
            self.clear_ephemeral_env(task_id)
            self.db.update_task(
                task_id,
                {
                    "status": "shipped",
                    "worktree_path": "",
                    "error": "",
                    "finished_at": utcnow(),
                },
            )
            self.db.add_message(
                task_id,
                "system",
                "Completed cleanly with no repository changes.",
                project_id=project["id"],
            )
            try:
                remove_worktree(repo, wt_dir, branch)
            except Exception:
                pass
            self._schedule_layman_summary(task_id, res_text)
            self._sync_parent_mission(task_id)
            self._on_task_terminal_state(task_id, "shipped")
            self._dispatch_pending()
        elif ship_mode == "auto_merge" and has_repo_changes:
            if (task.get("pr_url") or "").strip():
                self._enter_auto_pr_mode(task_id, pr_body=pr_body, commit_dirty=not already_committed)
            else:
                self.ship_task_sync(
                    task_id,
                    push=True,
                    run_deploy=True,
                    pr_body=pr_body,
                    commit_dirty=not already_committed,
                )
        elif ship_mode == "auto_pr" and has_repo_changes:
            self._enter_auto_pr_mode(task_id, pr_body=pr_body, commit_dirty=not already_committed)
        elif ship_mode == "pr" and has_repo_changes:
            pr_res = git_ops.create_pull_request(
                repo=repo,
                wt_dir=wt_dir,
                branch=branch,
                default_branch=project["default_branch"],
                title=task["title"],
                body=pr_body,
                commit_dirty=not already_committed,
            )
            if pr_res.get("ok"):
                self.db.update_task(
                    task_id,
                    {"status": "ready", "pr_url": pr_res["pr_url"], "finished_at": utcnow()},
                )
                self.db.add_message(task_id, "system", f"Opened PR: {pr_res['pr_url']}", project_id=project["id"])
            else:
                self.db.update_task(
                    task_id,
                    {"status": "ready", "error": pr_res.get("error", ""), "finished_at": utcnow()},
                )
        else:
            self.db.update_task(task_id, {"status": "ready", "finished_at": utcnow()})
            self._schedule_layman_summary(task_id, res_text)

    def _capture_learnings(self, text: str, *, project_id: str, task_id: str, wt_dir: Path | None = None) -> None:
        items = _extract_learnings(text)
        if not items:
            return
        sha = ""
        if wt_dir and wt_dir.is_dir():
            r = subprocess.run(["git", "-C", str(wt_dir), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
            if r.returncode == 0:
                sha = r.stdout.strip()
        for it in items[:3]:
            scope_pid = "" if it.get("scope") == "global" else project_id
            saved = self.db.add_learning(
                rule=redact_secrets(it["rule"]),
                project_id=scope_pid,
                commit_sha=sha,
                source_task_id=task_id,
            )
            if saved:
                label = "global" if not scope_pid else "project"
                self.db.add_message(
                    task_id,
                    "system",
                    f"Captured {label} learning: {saved['rule']}",
                    project_id=project_id,
                )
