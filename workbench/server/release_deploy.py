"""Release heal persistence, post-merge deploy tracking, and stale release-task superseding."""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import git_ops
from .db import _parse_iso_ts, utcnow
from .git_ops import remove_worktree
from .prompts import _release_mechanism


class ReleaseDeployMixin:
    def _release_heal_key(self, pid: str) -> str:
        return f"release_heal:{pid}"

    def _load_release_heal(self, pid: str) -> dict[str, Any]:
        raw = self.db.get_setting(self._release_heal_key(pid), None)
        state: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
        return {
            "fix_attempts": int(state.get("fix_attempts") or 0),
            "fixed_head": str(state.get("fixed_head") or ""),
            "deploy_fix_attempts": int(state.get("deploy_fix_attempts") or 0),
            "deploy_fixed_key": str(state.get("deploy_fixed_key") or ""),
            "deploy_started_at": str(state.get("deploy_started_at") or ""),
            "reruns": [str(x) for x in (state.get("reruns") or []) if str(x)],
        }

    def _save_release_heal(self, pid: str, state: dict[str, Any]) -> None:
        clean = {
            "fix_attempts": int(state.get("fix_attempts") or 0),
            "fixed_head": str(state.get("fixed_head") or ""),
            "deploy_fix_attempts": int(state.get("deploy_fix_attempts") or 0),
            "deploy_fixed_key": str(state.get("deploy_fixed_key") or ""),
            "deploy_started_at": str(state.get("deploy_started_at") or ""),
            "reruns": [str(x) for x in (state.get("reruns") or []) if str(x)][-32:],
        }
        try:
            self.db.set_setting(self._release_heal_key(pid), clean)
        except Exception:
            pass

    def _clear_release_heal(self, pid: str, *, include_deploy: bool = False) -> None:
        self._release_fix_attempts.pop(pid, None)
        self._release_fixed_heads.pop(pid, None)
        self._release_updated_heads.pop(pid, None)
        self._release_merge_fail_counts.pop(pid, None)
        self._release_merge_fail_heads.pop(pid, None)
        self._release_rerun_grace_ts.pop(pid, None)
        if include_deploy:
            self._release_deploy_started.pop(pid, None)
            self._release_deploy_fix_attempts.pop(pid, None)
            self._release_deploy_fixed_commits.pop(pid, None)
        state = self._load_release_heal(pid)
        state["fix_attempts"] = 0
        state["fixed_head"] = ""
        if include_deploy:
            state["deploy_fix_attempts"] = 0
            state["deploy_fixed_key"] = ""
            state["deploy_started_at"] = ""
            state["reruns"] = []
        self._save_release_heal(pid, state)

    def _get_release_fix_state(self, pid: str) -> tuple[int, str]:
        st = self._load_release_heal(pid)
        attempts = max(int(self._release_fix_attempts.get(pid, 0)), st["fix_attempts"])
        fixed_head = self._release_fixed_heads.get(pid) or st["fixed_head"]
        return attempts, fixed_head

    def _record_release_fix_attempt(self, pid: str, head_sha: str) -> int:
        st = self._load_release_heal(pid)
        nxt = max(int(self._release_fix_attempts.get(pid, 0)), st["fix_attempts"]) + 1
        self._release_fix_attempts[pid] = nxt
        if head_sha:
            self._release_fixed_heads[pid] = head_sha
            st["fixed_head"] = head_sha
        st["fix_attempts"] = nxt
        self._save_release_heal(pid, st)
        return nxt

    def _get_deploy_fix_state(self, pid: str) -> tuple[int, str]:
        st = self._load_release_heal(pid)
        attempts = max(int(self._release_deploy_fix_attempts.get(pid, 0)), st["deploy_fix_attempts"])
        fixed_key = self._release_deploy_fixed_commits.get(pid) or st["deploy_fixed_key"]
        return attempts, fixed_key

    def _record_deploy_fix_attempt(self, pid: str, fail_key: str) -> int:
        st = self._load_release_heal(pid)
        nxt = max(int(self._release_deploy_fix_attempts.get(pid, 0)), st["deploy_fix_attempts"]) + 1
        self._release_deploy_fix_attempts[pid] = nxt
        self._release_deploy_fixed_commits[pid] = fail_key
        st["deploy_fix_attempts"] = nxt
        st["deploy_fixed_key"] = fail_key
        self._save_release_heal(pid, st)
        return nxt

    def _try_rerun_infra_failure(
        self,
        proj: dict[str, Any],
        *,
        repo: Path,
        head_sha: str,
        failed_checks: list[dict[str, Any]],
        log_text: str,
        conclusion: str = "",
        target_status: str = "watching_ci",
        started_at: str = "",
    ) -> bool:
        """Detect infra/runner/timeout CI failures and run `gh run rerun <run_id> --failed` once per (project, sha, run_id)."""
        pid = proj["id"]
        run_ids: list[str] = []
        for chk in failed_checks:
            rid = str(chk.get("run_id") or "").strip()
            if rid and rid not in run_ids:
                run_ids.append(rid)
        if not run_ids:
            return False
        is_infra, _reason = git_ops.is_likely_infra_ci_failure(
            checks_failed=failed_checks,
            log_text=log_text,
            conclusion=conclusion,
            has_run_id=True,
        )
        if not is_infra:
            return False
        st = self._load_release_heal(pid)
        reruns: list[str] = list(st["reruns"])
        to_rerun = [rid for rid in run_ids[:2] if f"{head_sha}:{rid}" not in reruns]
        if not to_rerun:
            return False
        any_ok = False
        for rid in to_rerun:
            r = git_ops.rerun_failed_workflow_run(repo, rid)
            if r.get("ok"):
                reruns.append(f"{head_sha}:{rid}")
                any_ok = True
        if not any_ok:
            return False
        st["reruns"] = reruns[-32:]
        self._save_release_heal(pid, st)
        self._release_rerun_grace_ts[pid] = time.monotonic()
        patch: dict[str, Any] = {
            "release_status": target_status,
            "release_error": "",
            "release_detail": "Re-running failed CI jobs after runner issue…",
        }
        if started_at:
            patch["release_started_at"] = started_at
        self._update_release_fields_if_changed(proj, patch)
        return True

    def _supersede_stale_release_tasks(
        self,
        project_id: str,
        *,
        reason: str,
        include_deploy_fixes: bool = True,
        before_ts: str = "",
    ) -> list[str]:
        """Auto-close & archive stale open swarm-release tasks once a project releases or checks turn green."""
        stale = self.db.list_supersedable_release_tasks(project_id)
        if not stale:
            return []
        cutoff_raw = (before_ts or "").strip() or utcnow()
        cutoff_epoch = _parse_iso_ts(cutoff_raw)
        proj = self.db.get_project(project_id)
        proj_repo = Path(proj["path"]) if proj and proj.get("path") else None

        closed_ids: list[str] = []
        dismiss_reason = f"Superseded by {reason}."
        sys_msg = f"Automatically closed — superseded by {reason}."
        for t in stale:
            tid = t["id"]
            if not include_deploy_fixes and "fix production deploy failure" in (t.get("title") or "").lower():
                continue
            created_raw = (t.get("created_at") or "").strip()
            if created_raw:
                created_epoch = _parse_iso_ts(created_raw)
                if cutoff_epoch is not None and created_epoch is not None:
                    if created_epoch > cutoff_epoch:
                        continue
                elif created_raw > cutoff_raw:
                    continue
            with self._lock:
                if (
                    tid in self._active
                    or tid in self._shipping_active
                    or tid in self._shipping_inflight
                    or tid in self._ci_remediating
                ):
                    continue
                fresh = self.db.get_task(tid)
                if not fresh or fresh.get("status") not in ("queued", "needs_input", "awaiting_approval", "ready"):
                    continue
                if tid in self._pending_ids:
                    self._pending = deque(x for x in self._pending if x[0] != tid)
                    self._pending_ids.discard(tid)
                self.db.update_task(
                    tid,
                    {
                        "status": "stopped",
                        "archived": 1,
                        "worktree_path": "",
                        "error": "",
                        "finished_at": utcnow(),
                    },
                )
            self.clear_ephemeral_env(tid)
            wt_str = (fresh.get("worktree_path") or "").strip()
            if wt_str and proj_repo and proj_repo.is_dir():
                try:
                    remove_worktree(proj_repo, Path(wt_str), fresh.get("branch") or "")
                except Exception:
                    pass
            self.db.dismiss_open_questions(tid, dismiss_reason, answered_by="system")
            self.db.add_message(tid, "system", sys_msg, project_id=project_id)
            self._sync_parent_mission(tid)
            self._on_task_terminal_state(tid, "stopped")
            closed_ids.append(tid)
        return closed_ids

    def _has_active_release_fix(self, project_id: str) -> bool:
        """Return True if an unarchived autonomous swarm-release fix task is already queued or running."""
        return self.db.has_active_release_fix(project_id)

    def _is_task_release_blocking(self, row: dict[str, Any]) -> bool:
        """Return True iff `row` actively blocks a release (excludes `watching_ci`, dependency-blocked `queued`, and non-blocking `swarming` parents)."""
        st = row.get("status") or ""
        if st not in ("queued", "triaging", "planning", "swarming", "running", "verifying", "shipping"):
            return False
        if st == "queued":
            dep_state, _ = self._dependency_state(row)
            return dep_state not in ("waiting", "blocked")
        if st == "swarming":
            children = [c for c in self.db.list_child_tasks(row["id"]) if not c.get("archived")]
            if not children:
                return True
            return any(self._is_task_release_blocking(c) for c in children)
        return True

    def _count_release_blocking_tasks(self, project_id: str | None = None) -> int:
        """Count release-blocking tasks on `project_id` (or fleet-wide when `project_id` is None).

        Excludes `watching_ci`, dependency-blocked `queued`, and `swarming` parents whose only active
        children are `watching_ci` or dependency-blocked `queued`.
        """
        if project_id is not None:
            rows = self.db.query_all(
                """
                SELECT id, status, depends_on_json FROM tasks
                WHERE project_id = ?
                  AND archived = 0
                  AND status IN ('queued', 'triaging', 'planning', 'swarming', 'running', 'verifying', 'shipping')
                """,
                (project_id,),
            )
        else:
            rows = self.db.query_all(
                """
                SELECT t.id, t.status, t.depends_on_json
                FROM tasks t
                JOIN projects p ON p.id = t.project_id
                WHERE t.archived = 0
                  AND p.archived = 0
                  AND t.status IN ('queued', 'triaging', 'planning', 'swarming', 'running', 'verifying', 'shipping')
                """
            )
        return sum(1 for row in rows if self._is_task_release_blocking(row))

    def _reset_deploy_started(self, pid: str, now_m: float | None = None) -> None:
        """Reset both in-memory monotonic timer and persisted `deploy_started_at` ISO timestamp."""
        self._release_deploy_started[pid] = time.monotonic() if now_m is None else now_m
        st = self._load_release_heal(pid)
        st["deploy_started_at"] = utcnow()
        self._save_release_heal(pid, st)

    def _finalize_branch_released(self, pid: str, *, pending_count: int = 0) -> None:
        self._clear_release_heal(pid, include_deploy=True)
        self.db.update_project(
            pid,
            {
                "release_status": "released",
                "release_pending_count": pending_count,
                "release_pr_url": "",
                "release_last_at": utcnow(),
                "release_error": "",
                "release_detail": "",
                "release_started_at": "",
            },
        )
        self._supersede_stale_release_tasks(pid, reason="successful production release")

    def _enter_branch_deploying(
        self,
        proj: dict[str, Any],
        *,
        repo: Path,
        def_branch: str,
        rel_branch: str,
        started_at: str = "",
    ) -> None:
        pid = proj["id"]
        check_ts = utcnow()
        try:
            git_ops.sync_release_back_to_default(repo, def_branch, rel_branch)
        except Exception:
            pass
        merge_sha = git_ops.get_branch_head(repo, rel_branch, fetch=True)
        prev_commit = (proj.get("release_last_commit") or "").strip()
        is_new_merge = bool(merge_sha and merge_sha != prev_commit)
        self._clear_release_heal(pid, include_deploy=is_new_merge)
        # Persist the actual deploy-phase start timestamp separately from PR `created_at`
        # so the 45m deploy timeout measures deploy duration (surviving restarts accurately).
        self._reset_deploy_started(pid)
        eff_started = (started_at or proj.get("release_started_at") or "").strip() or utcnow()
        self.db.update_project(
            pid,
            {
                "release_status": "deploying",
                "release_pending_count": 0,
                "release_last_commit": merge_sha,
                "release_pr_url": "",
                "release_error": "",
                "release_detail": "Waiting for production deploy…",
                "release_started_at": eff_started,
            },
        )
        self._supersede_stale_release_tasks(pid, reason=f"release PR merge to {rel_branch}", before_ts=check_ts)

    def _deploy_elapsed_seconds(self, pid: str, now_m: float) -> float:
        started_m = self._release_deploy_started.setdefault(pid, now_m)
        mono_elapsed = max(0.0, now_m - started_m)
        st = self._load_release_heal(pid)
        iso_started = st.get("deploy_started_at") or ""
        started_epoch = _parse_iso_ts(iso_started) if iso_started else None
        if started_epoch is not None:
            wall_elapsed = max(0.0, datetime.now(timezone.utc).timestamp() - started_epoch)
            return max(mono_elapsed, wall_elapsed)
        return mono_elapsed

    def _poll_branch_deploying(
        self,
        proj: dict[str, Any],
        *,
        repo: Path,
        def_branch: str,
        rel_branch: str,
        rel_mode: str,
        now_m: float,
        pending_count: int = 0,
    ) -> None:
        pid = proj["id"]
        merge_sha = (proj.get("release_last_commit") or "").strip()
        if not merge_sha:
            merge_sha = git_ops.get_branch_head(repo, rel_branch, fetch=True)
            if merge_sha:
                self.db.update_project(pid, {"release_last_commit": merge_sha})
                proj = dict(proj, release_last_commit=merge_sha)

        if not merge_sha:
            started_m = self._release_deploy_started.setdefault(pid, now_m)
            if (now_m - started_m) >= self._deploy_detect_grace_seconds:
                self._finalize_branch_released(pid, pending_count=pending_count)
            return

        started_at = (proj.get("release_started_at") or "").strip() or utcnow()
        started_m = self._release_deploy_started.setdefault(pid, now_m)
        deploy_elapsed_s = self._deploy_elapsed_seconds(pid, now_m)

        dinfo = git_ops.inspect_deploy_runs(repo, rel_branch, merge_sha)
        if not dinfo.get("ok"):
            if deploy_elapsed_s >= self._deploy_timeout_seconds:
                self._release_deploy_started.pop(pid, None)
                self.db.update_project(
                    pid,
                    {
                        "release_status": "needs_attention",
                        "release_error": f"Production deploy timed out after {int(self._deploy_timeout_seconds // 60)}m.",
                        "release_detail": "Deploy timed out",
                        "release_started_at": "",
                    },
                )
            return

        dstate = dinfo.get("state", "none")
        run_id = str(dinfo.get("run_id") or "").strip()
        run_url = str(dinfo.get("run_url") or "").strip()
        wf_name = str(dinfo.get("workflow_name") or "").strip()

        if dstate == "running":
            if deploy_elapsed_s >= self._deploy_timeout_seconds:
                label = wf_name or "Deploy"
                self._release_deploy_started.pop(pid, None)
                self.db.update_project(
                    pid,
                    {
                        "release_status": "needs_attention",
                        "release_pr_url": run_url,
                        "release_error": f"Production deploy `{label}` timed out after {int(self._deploy_timeout_seconds // 60)}m.",
                        "release_detail": f"Deploy timed out: {label}",
                        "release_started_at": "",
                    },
                )
                return
            detail = f"Deploying to production ({wf_name})…" if wf_name else "Deploying to production…"
            self._update_release_fields_if_changed(
                proj,
                {
                    "release_status": "deploying",
                    "release_pr_url": run_url,
                    "release_detail": detail,
                    "release_error": "",
                    "release_started_at": started_at,
                },
            )
            return

        if dstate == "success":
            self._finalize_branch_released(pid, pending_count=pending_count)
            return

        if dstate == "cancelled":
            label = wf_name or "Deploy"
            self._release_deploy_started.pop(pid, None)
            self.db.update_project(
                pid,
                {
                    "release_status": "needs_attention",
                    "release_pr_url": run_url,
                    "release_error": f"Production deploy `{label}` was cancelled before completing.",
                    "release_detail": f"Deploy cancelled: {label}",
                    "release_started_at": "",
                },
            )
            return

        if dstate == "failure":
            label = wf_name or "Deploy"
            self._release_deploy_started.pop(pid, None)
            if rel_mode == "auto":
                if self._has_active_release_fix(pid):
                    self._update_release_fields_if_changed(
                        proj,
                        {
                            "release_status": "healing",
                            "release_pr_url": run_url,
                            "release_error": f"Auto-fixing production deploy failure: {label}",
                            "release_detail": f"Auto-fixing deploy ({label})…",
                            "release_started_at": started_at,
                        },
                    )
                    return
                last_rerun = self._release_rerun_grace_ts.get(pid, 0.0)
                if last_rerun > 0 and (now_m - last_rerun) < self._release_rerun_grace_seconds:
                    self._reset_deploy_started(pid, now_m)
                    self._update_release_fields_if_changed(
                        proj,
                        {
                            "release_status": "deploying",
                            "release_pr_url": run_url,
                            "release_error": "",
                            "release_detail": "Waiting for rerun deploy jobs to start…",
                            "release_started_at": started_at,
                        },
                    )
                    return
                attempts, fixed_key = self._get_deploy_fix_state(pid)
                fail_key = run_id or merge_sha
                log_txt = git_ops.fetch_failed_run_logs(repo, run_id) if run_id else ""
                if self._try_rerun_infra_failure(
                    proj,
                    repo=repo,
                    head_sha=merge_sha,
                    failed_checks=[{"name": label, "run_id": run_id, "conclusion": str(dinfo.get("conclusion") or "")}],
                    log_text=log_txt,
                    conclusion=str(dinfo.get("conclusion") or ""),
                    target_status="deploying",
                    started_at=started_at,
                ):
                    self._reset_deploy_started(pid, now_m)
                    return
                if attempts < 3 and fixed_key != fail_key:
                    new_attempt = self._record_deploy_fix_attempt(pid, fail_key)
                    fix_task = self.db.create_task(
                        project_id=pid,
                        title=f"Fix production deploy failure ({label})",
                        prompt=(
                            f"Post-merge production deploy workflow `{label}` failed on `{rel_branch}` at commit `{merge_sha[:12]}`"
                            f"{f' ({run_url})' if run_url else ''}.\n\n"
                            f"Failed deploy log excerpt:\n```\n{log_txt or '(inspect failing workflow run via gh)'}\n```\n\n"
                            f"Diagnose and fix the root cause cleanly on `{def_branch}`, verify locally, and commit so the next release deploys cleanly to `{rel_branch}`."
                        ),
                        mode="ship",
                        created_by="swarm-release",
                    )
                    self.enqueue(fix_task["id"], skip_clarify=True)
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "healing",
                            "release_pr_url": run_url,
                            "release_error": f"Auto-fixing production deploy failure ({new_attempt}/3): {label}",
                            "release_detail": f"Auto-fixing deploy ({new_attempt}/3)…",
                            "release_started_at": started_at,
                        },
                    )
                    return
                self.db.update_project(
                    pid,
                    {
                        "release_status": "needs_attention",
                        "release_pr_url": run_url,
                        "release_error": f"Production deploy `{label}` failed after {attempts} auto-fix attempt(s).",
                        "release_detail": f"Deploy failed: {label}",
                        "release_started_at": "",
                    },
                )
                return

            self.db.update_project(
                pid,
                {
                    "release_status": "needs_attention",
                    "release_pr_url": run_url,
                    "release_error": f"Production deploy `{label}` failed.",
                    "release_detail": f"Deploy failed: {label}",
                    "release_started_at": "",
                },
            )
            return

        # dstate == "none": wait short grace window so GitHub Actions can register push-triggered Deploy workflow
        if (now_m - started_m) >= self._deploy_detect_grace_seconds:
            self._finalize_branch_released(pid, pending_count=pending_count)

    def reconcile_deploying_releases(self) -> None:
        """Preserve and immediately re-check any Branch Promotion projects in `deploying` across restarts."""
        now_m = time.monotonic()
        any_deploying = False
        for proj in self.db.list_projects():
            if _release_mechanism(proj) != "branch":
                continue
            if (proj.get("release_status") or "") != "deploying":
                continue
            repo = Path(proj["path"])
            if not repo.is_dir():
                continue
            pid = proj["id"]
            self._release_deploy_started.setdefault(pid, now_m)
            def_branch = (proj.get("default_branch") or "main").strip()
            rel_branch = (proj.get("release_branch") or "").strip()
            rel_mode = (proj.get("release_mode") or "none").strip()
            self._poll_branch_deploying(
                proj,
                repo=repo,
                def_branch=def_branch,
                rel_branch=rel_branch,
                rel_mode=rel_mode,
                now_m=now_m,
                pending_count=int(proj.get("release_pending_count") or 0),
            )
            fresh = self.db.get_project(pid)
            if fresh and fresh.get("release_status") == "deploying":
                any_deploying = True
        if any_deploying:
            self._ci_wake.set()
