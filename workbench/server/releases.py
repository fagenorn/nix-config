"""Unified production release orchestration (Branch Promotion and detached Command Activation)."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import git_ops
from .db import utcnow
from .git_ops import (
    count_commits_since,
    get_branch_head,
    is_branch_protected,
    is_commit_ancestor_or_equal,
    redact_secrets,
)
from .proc_stream import _pid_is_alive
from .prompts import (
    _detect_release_kind,
    _is_self_restarting_project,
    _release_mechanism,
    _shell_env,
)
from .release_deploy import ReleaseDeployMixin
from .release_helper import (
    _DETACHED_RELEASE_HELPER,
    fetch_prioritized_failure_logs,
    format_branch_release_detail,
    terminate_release_process,
)

logger = logging.getLogger(__name__)


class ReleaseMixin(ReleaseDeployMixin):
    def _terminate_release_proc(self, pid: str, res_dir: Path) -> None:
        """Terminate any wedged detached release process group cleanly."""
        with self._lock:
            proc = self._release_procs.pop(pid, None)
        terminate_release_process(proc, pid, res_dir)

    def _fetch_prioritized_failure_logs(self, repo: Path, failed: list[dict[str, str]]) -> str:
        """Fetch failed run logs from up to 2 distinct root-cause checks (concrete jobs first)."""
        return fetch_prioritized_failure_logs(repo, failed)


    def _acquire_release_slot(self, project_id: str) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        project = self.db.get_project(project_id)
        if not project:
            return None, "", {"ok": False, "error": "Project not found"}
        kind = _detect_release_kind(project)
        if not kind:
            return None, "", {"ok": False, "error": "No production release branch or deploy command configured for this project"}
        with self._lock:
            if project_id in self._release_busy:
                if self._release_slot_owner.get(project_id) != threading.get_ident():
                    return None, "", {"ok": False, "error": "Release is already in progress"}
            else:
                self._release_busy.add(project_id)
        return project, kind, None

    def _trigger_release_locked(self, project: dict[str, Any], kind: str, *, force: bool = False) -> dict[str, Any]:
        if force:
            self._clear_release_heal(project["id"], include_deploy=True)
        return self._trigger_command_release_locked(project, force=force) if kind == "command" else self._trigger_branch_release_locked(project)

    def _submit_auto_release(self, project_id: str) -> bool:
        """Reserve `_release_busy` synchronously and dispatch `trigger_release_sync` on `_ops_pool`."""
        with self._lock:
            if project_id in self._release_busy:
                return False
            self._release_busy.add(project_id)

        def _bg_auto_release() -> None:
            my_tid = threading.get_ident()
            with self._lock:
                self._release_slot_owner[project_id] = my_tid
            try:
                self.trigger_release_sync(project_id)
            except Exception:
                logger.exception("Auto release failed for project %s", project_id)
            finally:
                with self._lock:
                    if self._release_slot_owner.get(project_id) == my_tid:
                        self._release_slot_owner.pop(project_id, None)
                        self._release_busy.discard(project_id)

        try:
            self._ops_pool.submit(_bg_auto_release)
        except Exception:
            with self._lock:
                self._release_busy.discard(project_id)
            return False
        return True

    def start_release_async(self, project_id: str, *, force: bool = True) -> dict[str, Any]:
        """Validate and dispatch a production release asynchronously so HTTP handlers never block."""
        if self._shutting_down.is_set():
            return {"ok": False, "error": "Server is shutting down"}
        project, kind, err = self._acquire_release_slot(project_id)
        if err is not None or project is None:
            return err or {"ok": False, "error": "Project not found"}

        def _bg_release() -> None:
            try:
                self._trigger_release_locked(self.db.get_project(project_id) or project, kind, force=force)
            except Exception as exc:
                if not self._shutting_down.is_set():
                    try:
                        self.db.update_project(project_id, {"release_status": "needs_attention", "release_error": str(exc)[:500]})
                    except Exception:
                        pass
            finally:
                with self._lock:
                    self._release_busy.discard(project_id)

        try:
            self._ops_pool.submit(_bg_release)
        except Exception as exc:
            with self._lock:
                self._release_busy.discard(project_id)
            return {"ok": False, "error": f"Failed to queue release: {exc}"}
        return {"ok": True, "releasing": True, "queued": True, "project_id": project_id, "mechanism": kind}

    def trigger_release_sync(self, project_id: str, *, force: bool = False) -> dict[str, Any]:
        """Execute a production release via Branch Promotion (release_branch) or detached Command Activation (deploy_cmd)."""
        project, kind, err = self._acquire_release_slot(project_id)
        if err is not None or project is None:
            return err or {"ok": False, "error": "Project not found"}
        try:
            return self._trigger_release_locked(project, kind, force=force)
        finally:
            with self._lock:
                self._release_slot_owner.pop(project_id, None)
                self._release_busy.discard(project_id)

    def _trigger_command_release_locked(self, project: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
        project_id = project["id"]
        deploy_cmd = (project.get("deploy_cmd") or "").strip()
        def_branch = (project.get("default_branch") or "main").strip()
        repo = Path(project["path"])
        if not repo.is_dir():
            return {"ok": False, "error": f"Project directory does not exist: {repo}"}

        if not force and (project.get("release_status") or "") == "releasing":
            return {"ok": False, "error": "Release is already in progress"}

        last_commit = (project.get("release_last_commit") or "").strip()
        cnt, _, head_sha = count_commits_since(repo, def_branch, last_commit, fetch=True)
        if cnt is None or not head_sha:
            return {"ok": False, "error": f"Failed to fetch or resolve `{def_branch}` from origin"}
        if not force and last_commit and cnt == 0:
            self.db.update_project(
                project_id,
                {
                    "release_pending_count": 0,
                    "release_status": "",
                    "release_error": "",
                    "release_detail": "",
                    "release_started_at": "",
                },
            )
            return {"ok": True, "already_up_to_date": True, "pending_count": 0}

        log_dir = self.data_dir / "release-logs"
        res_dir = self.data_dir / "release-results"
        log_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            existing_proc = self._release_procs.get(project_id)
        if existing_proc is not None and existing_proc.poll() is None:
            return {"ok": False, "error": f"Release command is already running (pid {existing_proc.pid})"}
        pid_path = res_dir / f"{project_id}.pid"
        if pid_path.is_file():
            try:
                existing_pid = int(pid_path.read_text(encoding="utf-8").strip())
            except Exception:
                existing_pid = 0
            if existing_pid > 1 and _pid_is_alive(existing_pid):
                return {"ok": False, "error": f"Release command is already running (pid {existing_pid})"}
            pid_path.unlink(missing_ok=True)
        log_path = log_dir / f"{project_id}.log"
        result_path = res_dir / f"{project_id}.json"
        result_path.unlink(missing_ok=True)

        self.db.update_project(
            project_id,
            {
                "release_pending_count": cnt if cnt > 0 else int(project.get("release_pending_count") or 0),
                "release_status": "releasing",
                "release_error": "",
                "release_detail": "Activating update…",
                "release_started_at": utcnow(),
            },
        )

        try:
            with open(log_path, "wb") as log_f:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        _DETACHED_RELEASE_HELPER,
                        str(repo),
                        def_branch,
                        deploy_cmd,
                        str(result_path),
                        str(log_path),
                        str(max(5, int(self._release_stuck_timeout_seconds))),
                    ],
                    cwd=str(repo),
                    stdin=subprocess.DEVNULL,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    env=_shell_env(),
                    start_new_session=True,
                    close_fds=True,
                )
            with self._lock:
                self._release_procs[project_id] = proc
            try:
                pid_path.write_text(str(proc.pid), encoding="utf-8")
            except OSError:
                pass
        except Exception as exc:
            err = f"Failed to launch release command: {exc}"
            self.db.update_project(
                project_id,
                {"release_status": "needs_attention", "release_error": err, "release_detail": "", "release_started_at": ""},
            )
            return {"ok": False, "error": err}

        self._ci_wake.set()
        return {
            "ok": True,
            "releasing": True,
            "mechanism": "command",
            "pending_count": cnt,
            "commit": head_sha,
            "log_path": str(log_path),
            "result_path": str(result_path),
        }

    def _trigger_branch_release_locked(self, project: dict[str, Any]) -> dict[str, Any]:
        project_id = project["id"]
        rel_branch = (project.get("release_branch") or "").strip()
        def_branch = (project.get("default_branch") or "main").strip()
        repo = Path(project["path"])

        cnt, subjects = git_ops.count_unreleased_commits(repo, def_branch, rel_branch)
        if cnt is None:
            return {"ok": False, "error": f"Failed to fetch `{def_branch}` / `{rel_branch}` from origin"}
        if cnt == 0:
            self.db.update_project(
                project_id,
                {
                    "release_pending_count": 0,
                    "release_status": "",
                    "release_error": "",
                    "release_detail": "",
                    "release_started_at": "",
                },
            )
            return {"ok": True, "already_up_to_date": True, "pending_count": 0}

        started_at = (project.get("release_started_at") or "").strip() or utcnow()
        self.db.update_project(
            project_id,
            {
                "release_pending_count": cnt,
                "release_status": "releasing",
                "release_error": "",
                "release_detail": f"Preparing release to {rel_branch}…",
                "release_started_at": started_at,
            },
        )

        protected = is_branch_protected(project.get("repo_slug", ""), rel_branch)
        if not protected:
            dr = git_ops.release_direct_push(repo, def_branch, rel_branch)
            if dr.get("ok"):
                if dr.get("has_origin") is False:
                    merge_sha = git_ops.get_branch_head(repo, rel_branch, fetch=False)
                    if merge_sha:
                        self.db.update_project(project_id, {"release_last_commit": merge_sha})
                    self._finalize_branch_released(project_id, pending_count=0)
                    return {"ok": True, "released": True, "count": cnt}
                self._enter_branch_deploying(
                    project,
                    repo=repo,
                    def_branch=def_branch,
                    rel_branch=rel_branch,
                    started_at=started_at,
                )
                self._ci_wake.set()
                return {"ok": True, "deploying": True, "count": cnt}
            if not dr.get("protected"):
                err = dr.get("error", "Release push failed")
                self.db.update_project(
                    project_id,
                    {"release_status": "needs_attention", "release_error": err, "release_detail": "", "release_started_at": ""},
                )
                return {"ok": False, "error": err}

        # Protected production branch (e.g. jarbird/main, nodocom/main): open/reuse release PR and watch CI!
        bullets = "\n".join(f"- {s}" for s in subjects[:15])
        title = f"Release to {rel_branch} ({cnt} {'update' if cnt == 1 else 'updates'})"
        body = f"### Changes included in this release ({cnt})\n\n{bullets}"
        pr = git_ops.ensure_release_pr(
            repo=repo,
            default_branch=def_branch,
            release_branch=rel_branch,
            title=title,
            body=body,
        )
        if not pr.get("ok"):
            err = pr.get("error", "Could not create release PR")
            self.db.update_project(
                project_id,
                {"release_status": "needs_attention", "release_error": err, "release_detail": "", "release_started_at": ""},
            )
            return {"ok": False, "error": err}

        self.db.update_project(
            project_id,
            {
                "release_pending_count": cnt,
                "release_status": "watching_ci",
                "release_pr_url": pr["pr_url"],
                "release_error": "",
                "release_detail": "Waiting for checks to start…",
                "release_started_at": started_at,
            },
        )
        self._ci_wake.set()
        return {"ok": True, "watching_ci": True, "pr_url": pr["pr_url"], "count": cnt}

    def _handle_command_release_failure(
        self,
        proj: dict[str, Any],
        *,
        commit: str,
        err_tail: str,
        rel_mode: str,
        deploy_cmd: str,
        def_branch: str,
    ) -> None:
        pid = proj["id"]
        repo = Path(proj["path"])
        clean_err = err_tail[-3000:] if err_tail else f"Release command `{deploy_cmd}` failed."
        summary_line = clean_err.splitlines()[-1][:200] if clean_err else deploy_cmd

        if rel_mode != "auto":
            self.db.update_project(
                pid,
                {
                    "release_status": "needs_attention",
                    "release_error": clean_err[-500:],
                    "release_detail": "",
                    "release_started_at": "",
                },
            )
            return

        if self._has_active_release_fix(pid):
            if (proj.get("release_status") or "") != "healing":
                self.db.update_project(
                    pid,
                    {
                        "release_status": "healing",
                        "release_error": f"Auto-fixing release failure: {summary_line}",
                        "release_detail": "Auto-fixing release…",
                    },
                )
            return

        head_sha = commit or get_branch_head(repo, def_branch, fetch=False)
        attempts, fixed_head = self._get_release_fix_state(pid)
        if attempts < 3 and (not head_sha or fixed_head != head_sha):
            new_attempt = self._record_release_fix_attempt(pid, head_sha)
            fix_task = self.db.create_task(
                project_id=pid,
                title=f"Fix release failure ({deploy_cmd[:48]})",
                prompt=(
                    f"Production release command `{deploy_cmd}` failed for project `{proj['name']}` on `{def_branch}`.\n\n"
                    f"Failure log tail:\n```\n{clean_err}\n```\n\n"
                    "Diagnose and fix the root cause cleanly, verify locally, and commit so the next automated release succeeds."
                ),
                mode="ship",
                created_by="swarm-release",
            )
            self.enqueue(fix_task["id"], skip_clarify=True)
            self.db.update_project(
                pid,
                {
                    "release_status": "healing",
                    "release_error": f"Auto-fixing release failure ({new_attempt}/3): {summary_line}",
                    "release_detail": f"Auto-fixing release ({new_attempt}/3)…",
                },
            )
            return

        self.db.update_project(
            pid,
            {
                "release_status": "needs_attention",
                "release_error": f"Release command failed after {attempts} auto-fix attempt(s): {clean_err[-500:]}",
                "release_detail": "",
                "release_started_at": "",
            },
        )

    def reconcile_command_releases(self) -> None:
        """Consume completed detached command-release result files and guard against stuck releasing states."""
        res_dir = self.data_dir / "release-results"
        projects = self.db.list_projects()
        now_dt = datetime.now(timezone.utc)
        for proj in projects:
            pid = proj["id"]
            if _detect_release_kind(proj) != "command":
                continue
            repo = Path(proj["path"])
            def_branch = (proj.get("default_branch") or "main").strip()
            deploy_cmd = (proj.get("deploy_cmd") or "").strip()
            rel_mode = (proj.get("release_mode") or "none").strip()
            result_path = res_dir / f"{pid}.json"

            if result_path.is_file():
                with self._lock:
                    proc = self._release_procs.pop(pid, None)
                if proc is not None:
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                try:
                    raw = json.loads(result_path.read_text(encoding="utf-8"))
                except Exception:
                    raw = {"ok": False, "error": "Malformed release result JSON"}
                finally:
                    result_path.unlink(missing_ok=True)

                ok = bool(raw.get("ok"))
                commit = str(raw.get("commit") or "").strip()
                finished_at = str(raw.get("finished_at") or utcnow()).strip()
                err_raw = redact_secrets(str(raw.get("error") or "").strip())

                if ok:
                    last_c = (proj.get("release_last_commit") or "").strip()
                    advances = (
                        not last_c
                        or not commit
                        or commit == last_c
                        or (repo.is_dir() and is_commit_ancestor_or_equal(repo, last_c, commit))
                    )
                    if advances:
                        self._clear_release_heal(pid)
                        patch: dict[str, Any] = {
                            "release_status": "released",
                            "release_pending_count": 0,
                            "release_last_at": finished_at,
                            "release_error": "",
                            "release_detail": "",
                            "release_started_at": "",
                        }
                        if commit:
                            patch["release_last_commit"] = commit
                        self.db.update_project(pid, patch)
                        self._supersede_stale_release_tasks(pid, reason="successful production release")
                    else:
                        self.db.update_project(
                            pid,
                            {
                                "release_status": "needs_attention",
                                "release_error": (
                                    f"Release finished on commit {commit[:12]}, which does not advance past "
                                    f"last released commit {last_c[:12]}."
                                ),
                                "release_detail": "",
                                "release_started_at": "",
                            },
                        )
                else:
                    self._handle_command_release_failure(
                        proj,
                        commit=commit,
                        err_tail=err_raw,
                        rel_mode=rel_mode,
                        deploy_cmd=deploy_cmd,
                        def_branch=def_branch,
                    )
                continue

            # Guard against stuck "releasing" state using release_started_at (immune to projects.updated_at mutations!)
            if (proj.get("release_status") or "") == "releasing":
                started_raw = (proj.get("release_started_at") or proj.get("updated_at") or "").strip()
                if started_raw:
                    try:
                        clean = started_raw[:-1] + "+00:00" if started_raw.endswith("Z") else started_raw
                        age_s = (now_dt - datetime.fromisoformat(clean)).total_seconds()
                        if age_s > self._release_stuck_timeout_seconds:
                            self._terminate_release_proc(pid, res_dir)
                            self.db.update_project(
                                pid,
                                {
                                    "release_status": "needs_attention",
                                    "release_error": f"Release command `{deploy_cmd}` timed out after {int(self._release_stuck_timeout_seconds // 60)}m without writing a result.",
                                    "release_detail": "",
                                    "release_started_at": "",
                                },
                            )
                    except Exception:
                        pass

    def _update_release_fields_if_changed(self, proj: dict[str, Any], updates: dict[str, Any]) -> None:
        """Persist only changed release fields so polling doesn't emit noisy SSE updates."""
        diff = {k: v for k, v in updates.items() if proj.get(k) != v}
        if diff:
            self.db.update_project(proj["id"], diff)

    @staticmethod
    def _format_branch_release_detail(
        info: dict[str, Any],
        *,
        rel_branch: str,
        fallback: str = "",
    ) -> str:
        return format_branch_release_detail(info, rel_branch=rel_branch, fallback=fallback)

    def poll_releases_once(self) -> None:
        """Poll all release-enabled projects (Branch Promotion OR Command Activation): reconcile results, batch, drain, self-heal, and release."""
        try:
            self.reconcile_command_releases()
        except Exception:
            logger.exception("reconcile_command_releases failed")
        projects = self.db.list_projects()
        total_active = self._count_release_blocking_tasks(None)
        shipping_active = self.db.count_shipping_tasks()
        with self._lock:
            in_mem_ids = set(self._active | self._shipping_active)
            pending_snapshot = set(self._pending_ids)
            in_mem_shipping = len(self._shipping_active)
        for pending_tid in pending_snapshot:
            t_row = self.db.get_task(pending_tid)
            if t_row and not self._is_task_release_blocking(t_row):
                continue
            in_mem_ids.add(pending_tid)
        total_active = max(total_active, len(in_mem_ids))
        shipping_active = max(shipping_active, in_mem_shipping)
        now_m = time.monotonic()

        for proj in projects:
            if self._ci_stop.is_set():
                return
            pid = proj["id"]
            try:
                self._poll_single_project_release(
                    proj,
                    total_active=total_active,
                    shipping_active=shipping_active,
                    now_m=now_m,
                )
            except Exception:
                logger.exception("poll_releases_once failed for project %s", pid)

    def _poll_single_project_release(
        self,
        proj: dict[str, Any],
        *,
        total_active: int,
        shipping_active: int,
        now_m: float,
    ) -> None:
        pid = proj["id"]
        mech = _release_mechanism(proj)
        if not mech:
            return
        with self._lock:
            if pid in self._release_busy:
                return
        repo = Path(proj["path"])
        if not repo.is_dir():
            return

        rel_mode = (proj.get("release_mode") or "none").strip()
        def_branch = (proj.get("default_branch") or "main").strip()
        cur_status = proj.get("release_status") or ""
        # Exclude `watching_ci` and dependency-blocked `queued` tasks from release gating.
        active_on_proj = self._count_release_blocking_tasks(pid)

        # --- Mechanism B: Command Activation (detached self-safe deploy_cmd) ---
        if mech == "command":
            if cur_status == "releasing":
                self._release_wait_since.pop(pid, None)
                return

            last_commit = (proj.get("release_last_commit") or "").strip()
            cnt, _, head_sha = count_commits_since(repo, def_branch, last_commit, fetch=True)
            if cnt is None or not head_sha:
                # Transient fetch/ref error — bail out without mutating release state or superseding tasks.
                return

            # First initialization on an untouched repo: anchor baseline to current HEAD so no surprise deploy runs
            if not last_commit:
                if head_sha:
                    init_patch: dict[str, Any] = {"release_last_commit": head_sha, "release_pending_count": 0}
                    if cur_status == "batching":
                        init_patch["release_status"] = ""
                        init_patch["release_error"] = ""
                    self.db.update_project(pid, init_patch)
                return

            patch: dict[str, Any] = {}
            if cnt != int(proj.get("release_pending_count") or 0):
                patch["release_pending_count"] = cnt

            if cur_status == "released":
                self._supersede_stale_release_tasks(pid, reason="successful production release")

            if cnt == 0:
                if cur_status in ("batching", "healing", "needs_attention"):
                    patch.update(
                        {
                            "release_status": "released" if cur_status == "healing" else "",
                            "release_error": "",
                            "release_detail": "",
                            "release_started_at": "",
                        }
                    )
                self._clear_release_heal(pid)
                self._release_wait_since.pop(pid, None)
                if patch:
                    self.db.update_project(pid, patch)
                if cur_status in ("batching", "healing", "needs_attention", "released"):
                    self._supersede_stale_release_tasks(pid, reason="successful production release")
                return

            if patch:
                self.db.update_project(pid, patch)

            if cur_status == "healing":
                self._release_wait_since.pop(pid, None)
                if self._has_active_release_fix(pid):
                    return
                _, fixed_head = self._get_release_fix_state(pid)
                if head_sha and fixed_head != head_sha:
                    self.db.update_project(
                        pid,
                        {"release_status": "batching", "release_error": "", "release_detail": ""},
                    )
                    cur_status = "batching"
                else:
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "needs_attention",
                            "release_error": proj.get("release_error") or "Auto-fix sprint ended without resolving the release failure.",
                            "release_detail": "",
                            "release_started_at": "",
                        },
                    )
                    return

            if rel_mode == "auto" and cur_status not in ("releasing", "healing", "needs_attention"):
                self_restarting = _is_self_restarting_project(proj)
                last_ship = self._release_last_ship_ts.get(pid, 0.0)
                in_debounce = last_ship > 0 and (now_m - last_ship) < self._release_debounce_seconds

                if not self_restarting:
                    if active_on_proj > 0 or in_debounce:
                        if cur_status != "batching":
                            self.db.update_project(pid, {"release_status": "batching"})
                    else:
                        self._submit_auto_release(pid)
                    return

                # Self-restarting project: prefer clean fleet-wide drain, NEVER interrupt own tasks or any shipping task,
                # and proceed safely after max wait expires once shipping == 0 and active_on_proj == 0.
                if active_on_proj > 0 or in_debounce:
                    self._release_wait_since.pop(pid, None)
                    wait_msg = (
                        "Waiting for active sprints on this project to finish before applying update."
                        if active_on_proj > 0
                        else "Batching recent updates before applying system update."
                    )
                    if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                        self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                    return

                if shipping_active > 0:
                    self._release_wait_since.setdefault(pid, now_m)
                    wait_msg = "Waiting for an in-flight git ship to complete before applying system update."
                    if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                        self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                    return

                if total_active > 0:
                    wait_since = self._release_wait_since.setdefault(pid, now_m)
                    waited = now_m - wait_since
                    if waited < self._self_release_max_wait_seconds:
                        rem_s = max(1, int(round(self._self_release_max_wait_seconds - waited)))
                        rem_label = f"{(rem_s + 59) // 60}m" if rem_s >= 60 else f"{rem_s}s"
                        other_label = "1 active sprint" if total_active == 1 else f"{total_active} active sprints"
                        wait_msg = (
                            f"Waiting for {other_label} on other projects to finish cleanly "
                            f"(will safely pause & auto-resume after {rem_label})."
                        )
                        if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                            self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                        return

                # Either fleet drained to 0, or max wait elapsed with 0 shipping tasks and 0 tasks on this project
                self._release_wait_since.pop(pid, None)
                self._submit_auto_release(pid)
            return

        # --- Mechanism A: Branch Promotion (default_branch -> release_branch) ---
        rel_branch = (proj.get("release_branch") or "").strip()
        cnt, _ = git_ops.count_unreleased_commits(repo, def_branch, rel_branch)
        if cnt is None:
            # Transient git fetch failure — bail out without mutating release state, wiping PR URL, or superseding tasks.
            return
        patch = {}
        if cnt != int(proj.get("release_pending_count") or 0):
            patch["release_pending_count"] = cnt

        pr_url = proj.get("release_pr_url") or ""
        is_run_url = "/actions/runs/" in pr_url

        # 0. Track post-merge GitHub Actions Deploy workflows even when cnt == 0!
        if cur_status == "deploying":
            if patch:
                self.db.update_project(pid, patch)
                proj = dict(proj, **patch)
            self._poll_branch_deploying(
                proj,
                repo=repo,
                def_branch=def_branch,
                rel_branch=rel_branch,
                rel_mode=rel_mode,
                now_m=now_m,
                pending_count=cnt,
            )
            return

        if cnt == 0:
            # If a release PR was merged externally and synced dev==main, still enter deploying!
            if pr_url and not is_run_url and cur_status in ("watching_ci", "healing", "needs_attention"):
                info = git_ops.inspect_pull_request(repo, pr_url)
                if info.get("ok"):
                    st = info.get("state", "")
                    if st == "MERGED":
                        self._enter_branch_deploying(
                            proj,
                            repo=repo,
                            def_branch=def_branch,
                            rel_branch=rel_branch,
                        )
                        return
                    if st == "CLOSED":
                        self._clear_release_heal(pid)
                        self.db.update_project(
                            pid,
                            {
                                "release_status": "",
                                "release_pending_count": 0,
                                "release_pr_url": "",
                                "release_error": "",
                                "release_detail": "",
                                "release_started_at": "",
                            },
                        )
                        return

            is_deploy_failure_ctx = is_run_url or ("deploy" in (proj.get("release_error") or "").lower())
            if cur_status == "healing":
                if self._has_active_release_fix(pid):
                    if patch:
                        self.db.update_project(pid, patch)
                    return
                if is_deploy_failure_ctx:
                    merge_sha = (proj.get("release_last_commit") or "").strip()
                    if merge_sha:
                        dinfo = git_ops.inspect_deploy_runs(repo, rel_branch, merge_sha)
                        if dinfo.get("ok"):
                            if dinfo.get("state") == "success":
                                self._finalize_branch_released(pid, pending_count=0)
                                return
                            if dinfo.get("state") == "running":
                                self._reset_deploy_started(pid, now_m)
                                wf_name = str(dinfo.get("workflow_name") or "").strip()
                                self.db.update_project(
                                    pid,
                                    {
                                        "release_status": "deploying",
                                        "release_pending_count": 0,
                                        "release_pr_url": str(dinfo.get("run_url") or pr_url),
                                        "release_detail": (
                                            f"Deploying to production ({wf_name})…"
                                            if wf_name
                                            else "Deploying to production…"
                                        ),
                                        "release_error": "",
                                    },
                                )
                                return
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "needs_attention",
                            "release_pending_count": 0,
                            "release_error": proj.get("release_error")
                            or "Auto-fix sprint ended without resolving the production deploy failure.",
                            "release_detail": "Deploy failed",
                            "release_started_at": "",
                        },
                    )
                    return

            if cur_status == "needs_attention" and is_deploy_failure_ctx:
                merge_sha = (proj.get("release_last_commit") or "").strip()
                if merge_sha:
                    dinfo = git_ops.inspect_deploy_runs(repo, rel_branch, merge_sha)
                    if dinfo.get("ok"):
                        if dinfo.get("state") == "success":
                            self._finalize_branch_released(pid, pending_count=0)
                            return
                        if dinfo.get("state") == "running":
                            self._reset_deploy_started(pid, now_m)
                            wf_name = str(dinfo.get("workflow_name") or "").strip()
                            self.db.update_project(
                                pid,
                                {
                                    "release_status": "deploying",
                                    "release_pending_count": 0,
                                    "release_pr_url": str(dinfo.get("run_url") or pr_url),
                                    "release_detail": (
                                        f"Deploying to production ({wf_name})…"
                                        if wf_name
                                        else "Deploying to production…"
                                    ),
                                    "release_error": "",
                                    "release_started_at": utcnow(),
                                },
                            )
                            return
                if patch:
                    self.db.update_project(pid, patch)
                return

            if cur_status in ("batching", "watching_ci", "healing", "needs_attention") or pr_url:
                patch.update(
                    {
                        "release_status": "released" if cur_status in ("watching_ci", "healing") else "",
                        "release_pr_url": "",
                        "release_error": "",
                        "release_detail": "",
                        "release_started_at": "",
                    }
                )
            self._clear_release_heal(pid)
            if patch:
                self.db.update_project(pid, patch)
            if cur_status in ("watching_ci", "healing", "released") or patch.get("release_status") == "released":
                self._supersede_stale_release_tasks(pid, reason="successful production release")
            return

        if cur_status == "released":
            self._supersede_stale_release_tasks(pid, reason="successful production release")

        if patch:
            self.db.update_project(pid, patch)

        # 1. Watch an active release PR -> auto-sync BEHIND, auto-merge when green, auto-heal on failure in auto mode!
        if pr_url and not is_run_url and cur_status in ("watching_ci", "healing", "needs_attention"):
            # In manual mode, don't auto-heal a failed PR; still detect if user/CI turned it green or merged it.
            check_ts = utcnow()
            info = git_ops.inspect_pull_request(repo, pr_url)
            if not info.get("ok"):
                return
            st = info.get("state", "")
            if st == "MERGED":
                self._enter_branch_deploying(
                    proj,
                    repo=repo,
                    def_branch=def_branch,
                    rel_branch=rel_branch,
                )
                return
            if st == "CLOSED":
                self._clear_release_heal(pid)
                self.db.update_project(
                    pid,
                    {
                        "release_status": "",
                        "release_pr_url": "",
                        "release_error": "",
                        "release_detail": "",
                        "release_started_at": "",
                    },
                )
                return

            pending = info.get("checks_pending") or []
            failed = info.get("checks_failed") or []
            merge_state = info.get("merge_state", "UNKNOWN")
            head_sha = (info.get("head_sha") or "").strip() or get_branch_head(repo, def_branch, fetch=False)
            started_at = (
                (proj.get("release_started_at") or "").strip()
                or (info.get("created_at") or "").strip()
                or utcnow()
            )

            if head_sha and self._release_merge_fail_heads.get(pid) not in ("", None, head_sha):
                self._release_merge_fail_counts.pop(pid, None)
                self._release_merge_fail_heads.pop(pid, None)

            if not pending and not failed and (info.get("checks_passed") or merge_state in ("CLEAN", "HAS_HOOKS")):
                self._supersede_stale_release_tasks(pid, reason="green checks on release PR", before_ts=check_ts)

            if not pending and not failed and not info.get("is_draft") and merge_state in ("CLEAN", "HAS_HOOKS"):
                if self._release_merge_fail_counts.get(pid, 0) >= 3:
                    return
                mres = git_ops.merge_pull_request(repo, pr_url, delete_branch=False)
                if mres.get("ok"):
                    self._release_merge_fail_counts.pop(pid, None)
                    self._release_merge_fail_heads.pop(pid, None)
                    self._enter_branch_deploying(
                        proj,
                        repo=repo,
                        def_branch=def_branch,
                        rel_branch=rel_branch,
                        started_at=started_at,
                    )
                else:
                    fails = self._release_merge_fail_counts.get(pid, 0) + 1
                    self._release_merge_fail_counts[pid] = fails
                    if head_sha:
                        self._release_merge_fail_heads[pid] = head_sha
                    m_err = redact_secrets(str(mres.get("error") or "Release PR merge failed"))[:300]
                    if fails >= 3:
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "needs_attention",
                                "release_error": f"Release PR merge failed {fails} times: {m_err}",
                                "release_detail": "Merge failed",
                                "release_started_at": started_at,
                            },
                        )
                    else:
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "watching_ci",
                                "release_error": "",
                                "release_detail": f"Waiting to merge release (retry {fails}/3)…",
                                "release_started_at": started_at,
                            },
                        )
                return

            # Strict branch protection BEHIND check: auto-sync base branch into head branch (once per head SHA on success)
            if (
                merge_state == "BEHIND"
                and not failed
                and not info.get("is_draft")
                and (rel_mode == "auto" or not pending)
            ):
                sync_detail = f"Syncing branch with {rel_branch}…"
                sha_key = head_sha or pr_url
                if self._release_updated_heads.get(pid) != sha_key:
                    upd = git_ops.update_pull_request_branch(repo, pr_url)
                    if upd.get("ok"):
                        self._release_updated_heads[pid] = sha_key
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "watching_ci",
                                "release_error": "",
                                "release_detail": sync_detail,
                                "release_started_at": started_at,
                            },
                        )
                    else:
                        err_txt = redact_secrets(str(upd.get("error") or "Could not update release branch"))
                        low_err = err_txt.lower()
                        if "conflict" in low_err or "not mergeable" in low_err:
                            self._update_release_fields_if_changed(
                                proj,
                                {
                                    "release_status": "needs_attention",
                                    "release_error": f"Branch sync conflict with {rel_branch}: {err_txt[:300]}",
                                    "release_detail": f"Merge conflict with {rel_branch}",
                                    "release_started_at": started_at,
                                },
                            )
                        else:
                            self._update_release_fields_if_changed(
                                proj,
                                {
                                    "release_status": "watching_ci",
                                    "release_error": "",
                                    "release_detail": sync_detail,
                                    "release_started_at": started_at,
                                },
                            )
                else:
                    detail = self._format_branch_release_detail(info, rel_branch=rel_branch, fallback=sync_detail)
                    self._update_release_fields_if_changed(
                        proj,
                        {
                            "release_status": "watching_ci",
                            "release_error": "",
                            "release_detail": detail,
                            "release_started_at": started_at,
                        },
                    )
                return

            # Checks are actively running again (e.g. after an auto-fix or branch sync pushed to dev) -> watching_ci!
            if pending:
                detail = self._format_branch_release_detail(info, rel_branch=rel_branch)
                updates: dict[str, Any] = {
                    "release_detail": detail,
                    "release_started_at": started_at,
                }
                if cur_status in ("healing", "needs_attention") and rel_mode == "auto":
                    updates["release_status"] = "watching_ci"
                    updates["release_error"] = ""
                self._update_release_fields_if_changed(proj, updates)
                return

            if failed and not pending:
                prioritized = git_ops.prioritize_failed_checks(failed)
                names = ", ".join(f["name"] for f in prioritized[:3])
                if rel_mode != "auto":
                    self._update_release_fields_if_changed(
                        proj,
                        {
                            "release_status": "needs_attention",
                            "release_error": f"Release check failed: {names}",
                            "release_detail": f"Check failed: {names}",
                            "release_started_at": started_at,
                        },
                    )
                    return

                # Auto mode: NEVER leave the user with a manual Retry while we can self-heal!
                if self._has_active_release_fix(pid):
                    self._update_release_fields_if_changed(
                        proj,
                        {
                            "release_status": "healing",
                            "release_error": f"Auto-fixing release checks: {names}",
                            "release_detail": "Auto-fixing failing checks…",
                            "release_started_at": started_at,
                        },
                    )
                    return

                # Grace window right after a fix ships to default_branch while GitHub queues fresh CI checks
                last_ship = self._release_last_ship_ts.get(pid, 0.0)
                if last_ship > 0 and (now_m - last_ship) < 45.0:
                    self._update_release_fields_if_changed(
                        proj,
                        {
                            "release_status": "watching_ci",
                            "release_error": "",
                            "release_detail": "Waiting for new checks…",
                            "release_started_at": started_at,
                        },
                    )
                    return

                # Grace window right after an infra rerun while GitHub transitions jobs to pending/in_progress
                last_rerun = self._release_rerun_grace_ts.get(pid, 0.0)
                if last_rerun > 0 and (now_m - last_rerun) < self._release_rerun_grace_seconds:
                    self._update_release_fields_if_changed(
                        proj,
                        {
                            "release_status": "watching_ci",
                            "release_error": "",
                            "release_detail": "Waiting for rerun CI jobs to start…",
                            "release_started_at": started_at,
                        },
                    )
                    return

                attempts, fixed_head = self._get_release_fix_state(pid)
                log_txt = self._fetch_prioritized_failure_logs(repo, prioritized)
                if self._try_rerun_infra_failure(
                    proj,
                    repo=repo,
                    head_sha=head_sha,
                    failed_checks=prioritized,
                    log_text=log_txt,
                    target_status="watching_ci",
                    started_at=started_at,
                ):
                    return

                # Spawn an autonomous fix sprint (up to 3 consecutive attempts per release cycle, once per failing head SHA)
                if head_sha and fixed_head != head_sha and attempts < 3:
                    self._record_release_fix_attempt(pid, head_sha)
                    fix_task = self.db.create_task(
                        project_id=pid,
                        title=f"Fix release check failure ({names})",
                        prompt=(
                            f"Production release PR ({pr_url}) from `{def_branch}` to `{rel_branch}` failed CI checks ({names}).\n\n"
                            f"Failed log excerpt:\n```\n{log_txt or '(inspect failing workflow run via gh)'}\n```\n\n"
                            "Fix the root cause cleanly, verify locally (including lint and affected tests), and commit so the release PR turns green and deploys automatically."
                        ),
                        mode="ship",
                        created_by="swarm-release",
                    )
                    self.enqueue(fix_task["id"], skip_clarify=True)
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "healing",
                            "release_error": f"Auto-fixing release checks: {names}",
                            "release_detail": "Auto-fixing failing checks…",
                            "release_started_at": started_at,
                        },
                    )
                elif cur_status != "needs_attention":
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "needs_attention",
                            "release_error": f"Release check still failing after {attempts} auto-fix attempt(s): {names}",
                            "release_detail": f"Check failed: {names}",
                            "release_started_at": started_at,
                        },
                    )
                return

            # Merge conflict on release PR with no pending checks -> escalate cleanly to needs_attention
            if merge_state == "DIRTY" and not pending:
                self._update_release_fields_if_changed(
                    proj,
                    {
                        "release_status": "needs_attention",
                        "release_error": f"Release PR has merge conflicts with `{rel_branch}` and requires resolution.",
                        "release_detail": f"Merge conflict with {rel_branch}",
                        "release_started_at": started_at,
                    },
                )
                return

            # Non-pending, non-failed, non-mergeable intermediate state (e.g. UNKNOWN / BLOCKED / draft)
            detail = self._format_branch_release_detail(info, rel_branch=rel_branch)
            self._update_release_fields_if_changed(
                proj,
                {
                    "release_detail": detail,
                    "release_started_at": started_at,
                },
            )
            return

        # 1b. If a pre-release default_branch or deploy auto-fix finished without opening a PR, recover or escalate cleanly
        if (not pr_url or is_run_url) and cur_status == "healing":
            if self._has_active_release_fix(pid):
                return
            head_sha = get_branch_head(repo, def_branch, fetch=False)
            _, fixed_head = self._get_release_fix_state(pid)
            if head_sha and fixed_head != head_sha:
                self.db.update_project(
                    pid,
                    {"release_status": "batching", "release_pr_url": "", "release_error": "", "release_detail": ""},
                )
                cur_status = "batching"
            else:
                self.db.update_project(
                    pid,
                    {
                        "release_status": "needs_attention",
                        "release_error": proj.get("release_error")
                        or f"Auto-fix sprint ended without resolving `{def_branch}` check failures.",
                    },
                )
                return

        # 2. Smart Auto-Release with Batching + Integration-Branch CI Readiness Gate
        if rel_mode == "auto" and cur_status not in ("releasing", "watching_ci", "deploying", "healing", "needs_attention"):
            last_ship = self._release_last_ship_ts.get(pid, 0.0)
            if active_on_proj > 0 or (last_ship > 0 and (now_m - last_ship) < self._release_debounce_seconds):
                if cur_status != "batching":
                    self.db.update_project(pid, {"release_status": "batching"})
            else:
                # Check default_branch push CI before opening a release PR:
                # - pending -> wait cleanly (avoids double runner load & Dev tip green churn)
                # - failed  -> self-heal default_branch before opening a doomed release PR
                # - success/none -> open/promote the release PR immediately!
                check_ts = utcnow()
                bchk = git_ops.inspect_branch_checks(repo, def_branch)
                bstate = bchk.get("state", "none") if bchk.get("ok") else "none"
                if bstate == "success":
                    self._supersede_stale_release_tasks(
                        pid,
                        reason=f"green checks on {def_branch}",
                        include_deploy_fixes=False,
                        before_ts=check_ts,
                    )
                if bstate == "pending":
                    wait_msg = f"Waiting for `{def_branch}` checks to pass before releasing."
                    if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                        self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                    return
                if bstate == "failed":
                    prioritized = git_ops.prioritize_failed_checks(bchk.get("checks_failed") or [])
                    names = ", ".join(f["name"] for f in prioritized[:3]) or "CI"
                    if self._has_active_release_fix(pid):
                        self.db.update_project(
                            pid,
                            {"release_status": "healing", "release_error": f"Fixing `{def_branch}` checks before release: {names}"},
                        )
                        return
                    last_rerun = self._release_rerun_grace_ts.get(pid, 0.0)
                    if last_rerun > 0 and (now_m - last_rerun) < self._release_rerun_grace_seconds:
                        wait_msg = f"Waiting for rerun `{def_branch}` CI jobs to start…"
                        if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                            self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                        return
                    head_sha = (bchk.get("sha") or "").strip() or get_branch_head(repo, def_branch, fetch=False)
                    attempts, fixed_head = self._get_release_fix_state(pid)
                    log_txt = self._fetch_prioritized_failure_logs(repo, prioritized)
                    if self._try_rerun_infra_failure(
                        proj,
                        repo=repo,
                        head_sha=head_sha,
                        failed_checks=prioritized,
                        log_text=log_txt,
                        target_status="batching",
                    ):
                        return
                    if head_sha and fixed_head != head_sha and attempts < 3:
                        self._record_release_fix_attempt(pid, head_sha)
                        fix_task = self.db.create_task(
                            project_id=pid,
                            title=f"Fix {def_branch} check failure ({names})",
                            prompt=(
                                f"Integration branch `{def_branch}` failed CI checks ({names}) before promotion to `{rel_branch}`.\n\n"
                                f"Failed log excerpt:\n```\n{log_txt or '(inspect failing workflow run via gh)'}\n```\n\n"
                                f"Fix the root cause cleanly on `{def_branch}`, verify locally, and commit so `{def_branch}` turns green and releases cleanly."
                            ),
                            mode="ship",
                            created_by="swarm-release",
                        )
                        self.enqueue(fix_task["id"], skip_clarify=True)
                        self.db.update_project(
                            pid,
                            {"release_status": "healing", "release_error": f"Fixing `{def_branch}` checks before release: {names}"},
                        )
                    else:
                        self.db.update_project(
                            pid,
                            {
                                "release_status": "needs_attention",
                                "release_error": f"`{def_branch}` check still failing after {attempts} auto-fix attempt(s): {names}",
                            },
                        )
                    return
                self._submit_auto_release(pid)
