"""Task shipping, PR lifecycle, CI watcher auto-healing, and executive summaries."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import git_ops
from .db import utcnow
from .git_ops import (
    abort_rebase,
    commit_wip_if_dirty,
    complete_merge_and_push,
    is_rebase_cleanly_completed,
    is_rebase_in_progress,
    redact_secrets,
    remove_worktree,
    start_rebase_onto_target,
    sync_local_default_branch,
)
from .prompts import (
    SUMMARY_SCHEMA,
    _extract_post_merge,
    _extract_raw_summary_block,
    _format_friendly_conflict_error,
    _is_clean_layman_summary,
    _release_mechanism,
    _strip_control_blocks,
)


class ShippingMixin:
    def _latest_public_summary(self, task_id: str) -> str:
        msgs = self.db.list_messages(task_id)
        for m in reversed(msgs):
            if m.get("role") == "assistant" and m.get("content"):
                cleaned = _strip_control_blocks(m["content"])
                if cleaned:
                    return cleaned
        return ""

    def _latest_post_merge_instructions(self, task_id: str) -> str:
        msgs = self.db.list_messages(task_id)
        for m in reversed(msgs):
            if m.get("role") == "assistant" and m.get("content"):
                inst = _extract_post_merge(m["content"])
                if inst:
                    return inst
        return ""

    def _run_post_merge_if_needed(self, task_id: str, project: dict[str, Any], repo: Path) -> None:
        if task_id in self._post_merge_done:
            return
        inst = self._latest_post_merge_instructions(task_id)
        if not inst:
            return
        self._post_merge_done.add(task_id)
        task = self.db.get_task(task_id)
        if not task:
            return
        self.db.add_message(
            task_id,
            "system",
            f"Running post-merge completion steps:\n{inst}",
            project_id=project["id"],
        )
        backend_id, model, effort = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)
        res = backend.run_turn(
            cwd=repo,
            prompt=(
                f"Your code changes for '{task['title']}' are now merged into `{project['default_branch']}`.\n\n"
                f"Complete these post-merge steps cleanly and report concise verification results:\n{inst}"
            ),
            session_id=task.get("session_id", ""),
            model=model,
            effort=effort,
            timeout_seconds=600,
            on_event=self._stream_handler(task_id, project["id"]),
        )
        self._record_usage(task_id, res)
        if res.text:
            self.db.add_message(task_id, "assistant", res.text, project_id=project["id"])
        if not res.ok:
            self.db.add_message(
                task_id,
                "system",
                f"Post-merge step hit an issue: {res.error}",
                project_id=project["id"],
            )

    def _finalize_shipped(
        self,
        task_id: str,
        project: dict[str, Any],
        head: str,
        *,
        run_deploy: bool = True,
        via_pr: str = "",
    ) -> dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        repo = Path(project["path"])
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None

        deploy_cmd = (project.get("deploy_cmd") or "").strip()
        rel_mode = (project.get("release_mode") or "none").strip()
        if run_deploy and deploy_cmd and rel_mode == "none":
            ev = threading.Event()
            ok_d, d_out, _ = self._run_shell_step(task_id, project["id"], repo, deploy_cmd, "deploy", ev, {})
            if not ok_d:
                self.db.update_task(
                    task_id,
                    {
                        "status": "shipped",
                        "head_commit": head,
                        "error": f"Merged, but deploy failed: {d_out[-500:]}",
                        "finished_at": utcnow(),
                    },
                )
                self.db.add_message(
                    task_id,
                    "system",
                    f"Merged (`{head[:8]}`), but deploy command failed:\n```\n{d_out[-2000:]}\n```",
                    project_id=project["id"],
                )
                return {"ok": True, "head": head, "deploy_ok": False, "deploy_output": d_out[-2000:]}
            self.db.add_message(task_id, "system", f"Deployed via `{deploy_cmd}`.", project_id=project["id"])

        self._run_post_merge_if_needed(task_id, project, repo)

        if wt:
            remove_worktree(repo, wt, task.get("branch", ""))
        self._ci_fix_attempts.pop(task_id, None)
        self._ci_rebase_attempts.pop(task_id, None)
        self._ci_handled_head.pop(task_id, None)
        self.db.update_task(
            task_id,
            {
                "status": "shipped",
                "head_commit": head,
                "worktree_path": "",
                "error": "",
                "finished_at": utcnow(),
            },
        )
        suffix = f" via {via_pr}" if via_pr else ""
        self.db.add_message(
            task_id,
            "system",
            f"Shipped cleanly to `{project['default_branch']}` (`{head[:8]}`){suffix}.",
            project_id=project["id"],
        )
        self._sync_parent_mission(task_id)
        self._schedule_layman_summary(task_id, "")
        # Notify unified ReleaseManager (Branch Promotion or Command Activation)
        fresh_proj = self.db.get_project(project["id"]) or project
        mech = _release_mechanism(fresh_proj)
        if mech:
            self._release_last_ship_ts[project["id"]] = time.monotonic()
            rel_patch: dict[str, Any] = {}
            if mech == "command" and not (fresh_proj.get("release_last_commit") or "").strip():
                base_c = (task.get("base_commit") or "").strip()
                if base_c and base_c != head:
                    rel_patch["release_last_commit"] = base_c
                elif head:
                    prev_r = subprocess.run(
                        ["git", "-C", str(repo), "rev-parse", "--verify", f"{head}~1"],
                        capture_output=True,
                        text=True,
                    )
                    if prev_r.returncode == 0 and prev_r.stdout.strip():
                        rel_patch["release_last_commit"] = prev_r.stdout.strip()
            if fresh_proj.get("release_mode") == "auto" and fresh_proj.get("release_status") in ("healing", "needs_attention"):
                pr_u = fresh_proj.get("release_pr_url") or ""
                has_open_pr = mech == "branch" and bool(pr_u) and "/actions/runs/" not in pr_u
                next_st = "watching_ci" if has_open_pr else "batching"
                rel_patch["release_status"] = next_st
                rel_patch["release_error"] = ""
                if mech == "branch" and not has_open_pr and pr_u:
                    rel_patch["release_pr_url"] = ""
                rel_patch["release_detail"] = "Waiting for checks to start…" if next_st == "watching_ci" else ""
            if rel_patch:
                self.db.update_project(project["id"], rel_patch)
            self._ci_wake.set()
        else:
            # Even if this project has no release, finishing a sprint may unblock a fleet-draining release
            self._ci_wake.set()
        return {"ok": True, "head": head}

    # --- Layman Executive Summary Translator ---

    def _schedule_layman_summary(self, task_id: str, latest_text: str = "") -> None:
        raw = _extract_raw_summary_block(latest_text)
        if _is_clean_layman_summary(raw):
            self.db.update_task(task_id, {"summary_json": json.dumps(raw)})
            return
        self._pool.submit(self.summarize_task_sync, task_id, False)

    def summarize_task_sync(self, task_id: str, force: bool = False) -> dict[str, Any]:
        """Generate a crystal-clear, zero-jargon Executive Summary for non-technical readers."""
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        if not force and task.get("summary_json"):
            try:
                existing = json.loads(task["summary_json"])
                if _is_clean_layman_summary(existing):
                    return {"ok": True, "summary": existing}
            except Exception:
                pass
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}

        msgs = self.db.list_messages(task_id)
        user_req = redact_secrets(task.get("prompt") or "")[:1500]
        assistant_notes = "\n\n---\n\n".join(
            _strip_control_blocks(m["content"])[:1800]
            for m in msgs
            if m.get("role") == "assistant" and m.get("content")
        )[-4500:]
        if not assistant_notes:
            return {"ok": False, "error": "No assistant output to summarize yet"}

        # Check if the latest assistant message already contains a clean structured summary
        if not force:
            for m in reversed(msgs):
                if m.get("role") == "assistant":
                    raw = _extract_raw_summary_block(m.get("content", ""))
                    if _is_clean_layman_summary(raw):
                        self.db.update_task(task_id, {"summary_json": json.dumps(raw)})
                        return {"ok": True, "summary": raw}

        repo = Path(project["path"])
        backend_id, model, _ = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)

        stage_label = (
            "Published to staging"
            if (task.get("status") == "shipped" and project.get("release_branch"))
            else "Published"
            if task.get("status") == "shipped"
            else "Ready to publish"
            if task.get("status") == "ready"
            else task.get("status", "")
        )
        prompt = f"""You are writing a concise, standalone product update for a NON-TECHNICAL business colleague who knows NOTHING about software engineering, git, branches, commits, worktrees, or CI.

Project: {project['name']}
Task title: {task['title']}
Current state: {stage_label}

Original request:
{user_req}

Engineer's notes:
{assistant_notes}

Write a crystal-clear JSON summary that makes complete sense on its own:
- `headline`: ONE crisp plain-English sentence stating what was built, fixed, or improved (e.g. "Added Wokey.ai as a new AI provider so JarBird can route requests through it.").
- `what_changed`: 2 to 4 short, easy-to-scan plain-English bullets explaining the concrete user-facing or operational changes (under 18 words each).
- `why_it_matters`: ONE short plain sentence explaining why this helps the business, users, or team.
- `status_note`: ONE short plain phrase on verification & readiness (e.g. "All automated tests passed — ready for production release.").

STRICT RULES (never violate):
- ZERO commit hashes (never write 7-character hex codes).
- ZERO git/branch/worktree jargon (never mention `wb/...`, `dev`, `HEAD`, `worktree`, `rebase`, `diff`, `PR #...`, `local-only merge`, or file paths like `Foo.cs`).
- ZERO raw secrets, API keys, or passwords.
- Focus ONLY on what was actually built/accomplished and why — ignore any meta-chatter about rechecks or environment quirks.
"""
        res = backend.run_turn(
            cwd=repo if repo.is_dir() else self.data_dir,
            prompt=prompt,
            model=model,
            effort="low",
            json_schema=SUMMARY_SCHEMA,
            read_only=True,
            timeout_seconds=90,
        )
        self._record_usage(task_id, res)
        if res.ok and isinstance(res.structured, dict) and res.structured.get("headline"):
            clean = {
                "headline": redact_secrets(str(res.structured["headline"])).strip(),
                "what_changed": [
                    redact_secrets(str(x)).strip()
                    for x in (res.structured.get("what_changed") or [])
                    if str(x).strip()
                ][:4],
                "why_it_matters": redact_secrets(str(res.structured.get("why_it_matters") or "")).strip(),
                "status_note": redact_secrets(str(res.structured.get("status_note") or "")).strip(),
            }
            self.db.update_task(task_id, {"summary_json": json.dumps(clean)})
            return {"ok": True, "summary": clean}
        return {"ok": False, "error": res.error or "Summary generation failed"}

    def _enter_auto_pr_mode(self, task_id: str, *, pr_body: str = "") -> dict[str, Any]:
        """Push branch, create/update secret-safe PR, and hand off to zero-slot-cost CIWatcher."""
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        if not wt or not wt.is_dir():
            return {"ok": False, "error": "Task has no active worktree"}
        repo = Path(project["path"])

        body_text = pr_body or self._latest_public_summary(task_id)
        pr_res = git_ops.create_pull_request(
            repo=repo,
            wt_dir=wt,
            branch=task["branch"],
            default_branch=project["default_branch"],
            title=task["title"],
            body=body_text,
        )
        if not pr_res.get("ok"):
            err = pr_res.get("error", "PR creation failed")
            self.db.update_task(task_id, {"status": "ready", "error": err, "finished_at": utcnow()})
            self.db.add_message(task_id, "system", f"PR creation failed: {err}", project_id=project["id"])
            return {"ok": False, "error": err}

        head = commit_wip_if_dirty(wt, task["title"])
        self.db.update_task(
            task_id,
            {
                "status": "watching_ci",
                "pr_url": pr_res["pr_url"],
                "head_commit": head,
                "error": "",
            },
        )
        self.db.add_message(
            task_id,
            "system",
            f"PR ready ({pr_res['pr_url']}) — watching CI and will auto-rebase, self-heal, and merge automatically.",
            project_id=project["id"],
        )
        self._ci_wake.set()
        return {"ok": True, "pr_url": pr_res["pr_url"], "watching_ci": True}

    def _ci_watch_loop(self) -> None:
        while not self._ci_stop.is_set():
            try:
                self.poll_ci_once()
                if (time.monotonic() - self._release_last_poll_ts) >= max(self._ci_poll_interval, 20.0):
                    self._release_last_poll_ts = time.monotonic()
                    self.poll_releases_once()
            except Exception:
                pass
            self._ci_wake.wait(timeout=self._ci_poll_interval)
            self._ci_wake.clear()

    def poll_ci_once(self) -> None:
        """Single deterministic pass over all `watching_ci` tasks (also callable directly from tests)."""
        watching = self.db.list_tasks(status="watching_ci", limit=100)
        for task in watching:
            if self._ci_stop.is_set():
                return
            tid = task["id"]
            with self._lock:
                if tid in self._active or tid in self._pending_ids or tid in self._ci_remediating:
                    continue
            project = self.db.get_project(task["project_id"])
            if not project:
                continue
            repo = Path(project["path"])
            wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
            cwd = wt if (wt and wt.is_dir()) else repo
            pr_ref = task.get("pr_url") or task.get("branch")
            if not pr_ref or not cwd.is_dir():
                continue

            info = git_ops.inspect_pull_request(cwd, pr_ref)
            if not info.get("ok"):
                continue

            state = info.get("state", "")
            merge_state = info.get("merge_state", "UNKNOWN")
            pending = info.get("checks_pending") or []
            failed = info.get("checks_failed") or []
            summary = info.get("summary") or ""
            head = task.get("head_commit") or ""

            if state == "MERGED":
                sync_local_default_branch(repo, project["default_branch"])
                self._finalize_shipped(tid, project, head, run_deploy=True, via_pr=info.get("url") or pr_ref)
                continue

            if state == "CLOSED":
                self.db.update_task(tid, {"status": "stopped", "error": "PR closed externally", "finished_at": utcnow()})
                self.db.add_message(tid, "system", "PR was closed externally — stopped watching CI.", project_id=project["id"])
                self._sync_parent_mission(tid)
                continue

            # Update live CI summary suffix on diff_summary when it changes
            base_diff = (task.get("diff_summary") or "").split(" · CI")[0].strip()
            new_summary = f"{base_diff} · {summary}" if base_diff else summary
            if summary and new_summary != task.get("diff_summary"):
                self.db.update_task(tid, {"diff_summary": new_summary})

            # 1. Failed CI check -> self-heal automatically (up to 3 rounds)
            if failed and self._ci_handled_head.get(tid) != head:
                attempts = self._ci_fix_attempts.get(tid, 0) + 1
                if attempts > 3:
                    names = ", ".join(f["name"] for f in failed[:4])
                    err = f"CI failed after 3 auto-fix attempts ({names})"
                    self.db.update_task(tid, {"status": "ready", "error": err, "finished_at": utcnow()})
                    self.db.add_message(
                        tid,
                        "system",
                        f"{err}. PR: {info.get('url') or pr_ref}",
                        project_id=project["id"],
                    )
                    self._sync_parent_mission(tid)
                    continue

                self._ci_fix_attempts[tid] = attempts
                self._ci_handled_head[tid] = head
                logs_parts: list[str] = []
                for f in failed[:2]:
                    run_id = f.get("run_id") or ""
                    log_txt = git_ops.fetch_failed_run_logs(cwd, run_id) if run_id else ""
                    header = f"Check `{f['name']}` failed ({f.get('details_url', '')})"
                    logs_parts.append(f"{header}\n```\n{log_txt or '(no log output available)'}\n```")
                joined_logs = "\n\n".join(logs_parts)
                self.db.add_message(
                    tid,
                    "system",
                    f"CI check failed (auto-fix {attempts}/3): {', '.join(f['name'] for f in failed[:3])} — resuming agent to fix...",
                    project_id=project["id"],
                )
                fix_prompt = (
                    f"GitHub CI failed on PR {info.get('url') or pr_ref} (attempt {attempts}/3).\n\n"
                    f"{joined_logs}\n\n"
                    "Please diagnose and fix the failure cleanly, verify locally, and commit your fix so Swarm can push and re-run CI."
                )
                self.enqueue(tid, skip_clarify=True, follow_up_prompt=fix_prompt)
                continue

            # 2. Branch BEHIND or DIRTY -> auto-rebase (with AI conflict resolution) + push
            if merge_state in ("BEHIND", "DIRTY") and (merge_state == "DIRTY" or not pending):
                rb_attempts = self._ci_rebase_attempts.get(tid, 0) + 1
                if rb_attempts > 5:
                    err = f"PR remained {merge_state} after 5 automatic rebase attempts"
                    self.db.update_task(tid, {"status": "ready", "error": err, "finished_at": utcnow()})
                    self.db.add_message(tid, "system", err, project_id=project["id"])
                    self._sync_parent_mission(tid)
                    continue
                self._ci_rebase_attempts[tid] = rb_attempts
                with self._lock:
                    self._ci_remediating.add(tid)
                self._pool.submit(self._remediate_pr_rebase, tid, project)
                continue

            # 3. All green & mergeable -> serialized auto-merge!
            if not pending and not failed and not info.get("is_draft") and merge_state in ("CLEAN", "HAS_HOOKS"):
                with self._lock:
                    self._ci_remediating.add(tid)
                self._pool.submit(self._merge_green_pr, tid, project, info.get("url") or pr_ref)

    def _remediate_pr_rebase(self, task_id: str, project: dict[str, Any]) -> None:
        try:
            task = self.db.get_task(task_id)
            if not task or task.get("status") != "watching_ci":
                return
            wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
            if not wt or not wt.is_dir():
                return
            repo = Path(project["path"])
            self.db.add_message(
                task_id,
                "system",
                f"PR branch is behind `{project['default_branch']}` — rebasing automatically...",
                project_id=project["id"],
            )
            rb = start_rebase_onto_target(
                repo=repo,
                wt_dir=wt,
                default_branch=project["default_branch"],
                title=task["title"],
            )
            if not rb["ok"]:
                conflicts = rb.get("conflicts") or []
                if conflicts:
                    backend_id, model, effort = self._resolve_backend_model(project, task)
                    backend = self.backends.get(backend_id)
                    pr_proc: dict[str, Any] = {}
                    pr_resolve_prompt = (
                        f"Rebasing your PR onto `{rb['target_ref']}` hit a git rebase conflict in: {', '.join(conflicts)}.\n\n"
                        "Keep this turn strictly focused and fast:\n"
                        "1. Resolve the conflict markers cleanly, preserving both sets of changes.\n"
                        "2. Ensure no conflict markers remain (`git diff --check`) and the working tree is clean.\n"
                        "3. Stage the resolved files (`git add`) and finish `GIT_EDITOR=true git rebase --continue`.\n"
                        "4. Do NOT run full test suites during this conflict-resolution turn."
                    )
                    res_fix, conflict_recovery_attempts = self._run_turn_with_recovery(
                        task_id=task_id,
                        project_id=project["id"],
                        backend=backend,
                        cwd=wt,
                        prompt=pr_resolve_prompt,
                        session_id=task.get("session_id", ""),
                        model=model,
                        effort=effort,
                        timeout_seconds=1200,
                        cancel_ev=self._shutting_down,
                        proc_holder=pr_proc,
                        preserve_rebase=True,
                        early_done_check=lambda: is_rebase_cleanly_completed(
                            wt,
                            rb["target_ref"],
                            conflict_files=conflicts,
                        ),
                    )
                    if self._shutting_down.is_set():
                        self._record_shutdown_checkpoint(task_id)
                        return
                    if res_fix.text:
                        self.db.add_message(task_id, "assistant", res_fix.text, project_id=project["id"])
                    if not res_fix.ok:
                        if is_rebase_cleanly_completed(wt, rb["target_ref"], conflict_files=conflicts):
                            self.db.add_message(
                                task_id,
                                "system",
                                f"Conflict-resolution turn ended after `git rebase --continue` already completed cleanly onto `{rb['target_ref']}` — pushing updated PR branch.",
                                project_id=project["id"],
                            )
                        else:
                            abort_rebase(wt)
                            err = _format_friendly_conflict_error(
                                res_fix.error,
                                conflicts=conflicts,
                                recovery_attempts=conflict_recovery_attempts,
                            )
                            self.db.update_task(task_id, {"status": "ready", "error": err, "finished_at": utcnow()})
                            self.db.add_message(task_id, "system", err, project_id=project["id"])
                            return
                    elif is_rebase_in_progress(wt):
                        abort_rebase(wt)
                        err = _format_friendly_conflict_error(
                            "",
                            conflicts=conflicts,
                            recovery_attempts=conflict_recovery_attempts,
                        )
                        self.db.update_task(task_id, {"status": "ready", "error": err, "finished_at": utcnow()})
                        self.db.add_message(task_id, "system", err, project_id=project["id"])
                        return
                else:
                    abort_rebase(wt)
                    return

            # Push updated branch back to the open PR
            pr_res = git_ops.create_pull_request(
                repo=repo,
                wt_dir=wt,
                branch=task["branch"],
                default_branch=project["default_branch"],
                title=task["title"],
                body=self._latest_public_summary(task_id),
            )
            if pr_res.get("ok"):
                head = commit_wip_if_dirty(wt, task["title"])
                self.db.update_task(task_id, {"head_commit": head, "status": "watching_ci", "error": ""})
                self.db.add_message(
                    task_id,
                    "system",
                    f"Rebased onto `{project['default_branch']}` and pushed `{head[:8]}` — waiting for CI.",
                    project_id=project["id"],
                )
        finally:
            with self._lock:
                self._ci_remediating.discard(task_id)

    def _merge_green_pr(self, task_id: str, project: dict[str, Any], pr_ref: str) -> None:
        try:
            merge_lock = self._merge_lock_for(project["id"])
            with merge_lock:
                task = self.db.get_task(task_id)
                if not task or task.get("status") != "watching_ci":
                    return
                repo = Path(project["path"])
                wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
                cwd = wt if (wt and wt.is_dir()) else repo

                # Re-check right inside MergeQueue lock in case a sibling PR just merged
                recheck = git_ops.inspect_pull_request(cwd, pr_ref)
                if not recheck.get("ok"):
                    return
                if recheck.get("state") == "MERGED":
                    sync_local_default_branch(repo, project["default_branch"])
                    self._finalize_shipped(task_id, project, task.get("head_commit", ""), run_deploy=True, via_pr=pr_ref)
                    return
                if recheck.get("merge_state") in ("BEHIND", "DIRTY") or recheck.get("checks_pending") or recheck.get("checks_failed"):
                    return

                self.db.update_task(task_id, {"status": "shipping", "error": ""})
                mres = git_ops.merge_pull_request(cwd, pr_ref)
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return
                if not mres.get("ok"):
                    # Might have raced with another merge; return to watching_ci so next tick rebases cleanly
                    self.db.update_task(task_id, {"status": "watching_ci"})
                    self.db.add_message(
                        task_id,
                        "system",
                        f"Auto-merge deferred ({mres.get('error', 'retry next tick')}) — continuing to watch PR.",
                        project_id=project["id"],
                    )
                    return

                sync_local_default_branch(repo, project["default_branch"])
                self._finalize_shipped(task_id, project, task.get("head_commit", ""), run_deploy=True, via_pr=pr_ref)
        finally:
            with self._lock:
                self._ci_remediating.discard(task_id)

    def ship_task_sync(
        self,
        task_id: str,
        *,
        push: bool = True,
        run_deploy: bool = True,
        pr_body: str = "",
    ) -> dict[str, Any]:
        """Serialize per-project landing via MergeQueue, with AI conflict resolution and protected-branch PR fallback."""
        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return {"ok": False, "interrupted": True, "error": "Paused for system update"}
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        if not wt or not wt.is_dir():
            return {"ok": False, "error": "Task has no active worktree to ship"}

        added_shipping = False
        created_cancel = False
        created_proc = False
        with self._lock:
            if task_id not in self._shipping_active:
                self._shipping_active.add(task_id)
                added_shipping = True
            ship_cancel = self._cancels.get(task_id)
            if ship_cancel is None:
                ship_cancel = threading.Event()
                self._cancels[task_id] = ship_cancel
                created_cancel = True
            ship_proc = self._procs.get(task_id)
            if ship_proc is None:
                ship_proc = {}
                self._procs[task_id] = ship_proc
                created_proc = True

        try:
            self.db.update_task(task_id, {"status": "shipping", "error": ""})
            repo = Path(project["path"])
            merge_lock = self._merge_lock_for(project["id"])

            with merge_lock:
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                rb = start_rebase_onto_target(
                    repo=repo,
                    wt_dir=wt,
                    default_branch=project["default_branch"],
                    title=task["title"],
                )
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                verify_cmd = (project.get("verify_cmd") or "").strip()
                had_conflicts = False
                if not rb["ok"]:
                    conflicts = rb.get("conflicts") or []
                    if conflicts:
                        had_conflicts = True
                        # Automatic AI-assisted conflict resolution inside the isolated worktree!
                        self.db.add_message(
                            task_id,
                            "system",
                            f"Rebase onto `{rb['target_ref']}` hit conflicts in {', '.join(conflicts)} — auto-resolving with agent...",
                            project_id=project["id"],
                        )
                        backend_id, model, effort = self._resolve_backend_model(project, task)
                        backend = self.backends.get(backend_id)
                        resolve_prompt = (
                            f"Another concurrent task merged onto `{rb['target_ref']}` while you worked, "
                            f"causing a git rebase conflict in: {', '.join(conflicts)}.\n\n"
                            "Keep this turn strictly focused and fast:\n"
                            "1. Inspect the conflict markers in those files and resolve them cleanly, preserving BOTH the newly merged changes AND your task's changes.\n"
                            "2. Ensure no conflict markers remain (`git diff --check`) and the working tree is clean.\n"
                            "3. Stage the resolved files (`git add <files>`) and complete the rebase (`GIT_EDITOR=true git rebase --continue`).\n"
                            "4. Do NOT run full test suites or slow builds during this conflict-resolution turn — "
                            "Swarm automatically runs post-rebase verification (`_verify_worktree_with_autofix`) right after the rebase finishes.\n"
                            "Keep your response concise."
                        )
                        res_fix, conflict_recovery_attempts = self._run_turn_with_recovery(
                            task_id=task_id,
                            project_id=project["id"],
                            backend=backend,
                            cwd=wt,
                            prompt=resolve_prompt,
                            session_id=task.get("session_id", ""),
                            model=model,
                            effort=effort,
                            timeout_seconds=1200,
                            cancel_ev=ship_cancel,
                            proc_holder=ship_proc,
                            preserve_rebase=True,
                            early_done_check=lambda: is_rebase_cleanly_completed(
                                wt,
                                rb["target_ref"],
                                conflict_files=conflicts,
                            ),
                        )
                        if self._shutting_down.is_set():
                            self._record_shutdown_checkpoint(task_id)
                            return {"ok": False, "interrupted": True, "error": "Paused for system update"}
                        if ship_cancel.is_set():
                            abort_rebase(wt)
                            return {"ok": False, "error": "Stopped by user"}
                        if res_fix.text:
                            self.db.add_message(task_id, "assistant", res_fix.text, project_id=project["id"])
                        if not res_fix.ok:
                            if is_rebase_cleanly_completed(wt, rb["target_ref"], conflict_files=conflicts):
                                self.db.add_message(
                                    task_id,
                                    "system",
                                    f"Conflict-resolution turn ended after `git rebase --continue` already completed cleanly onto `{rb['target_ref']}` — proceeding with post-rebase verification.",
                                    project_id=project["id"],
                                )
                            else:
                                abort_rebase(wt)
                                err = _format_friendly_conflict_error(
                                    res_fix.error,
                                    conflicts=conflicts,
                                    recovery_attempts=conflict_recovery_attempts,
                                )
                                self.db.update_task(task_id, {"status": "ready", "error": err})
                                self.db.add_message(task_id, "system", f"Ship paused: {err}", project_id=project["id"])
                                return {"ok": False, "error": err}
                        elif is_rebase_in_progress(wt):
                            abort_rebase(wt)
                            err = _format_friendly_conflict_error(
                                "",
                                conflicts=conflicts,
                                recovery_attempts=conflict_recovery_attempts,
                            )
                            self.db.update_task(task_id, {"status": "ready", "error": err})
                            self.db.add_message(task_id, "system", f"Ship paused: {err}", project_id=project["id"])
                            return {"ok": False, "error": err}
                    else:
                        abort_rebase(wt)
                        err = f"Rebase onto {rb['target_ref']} failed: {rb.get('error', '')}"
                        self.db.update_task(task_id, {"status": "ready", "error": err})
                        self.db.add_message(task_id, "system", f"Ship failed: {err}", project_id=project["id"])
                        return {"ok": False, "error": err}

                # Post-rebase verification guard: whenever rebase actually replayed commits onto a
                # newer target (even with zero git text conflicts), re-verify the integrated tree
                # and auto-fix semantic mismatches (e.g. sibling UI label or migration changes)
                # inside the isolated worktree BEFORE pushing to default_branch!
                if verify_cmd and (rb.get("rebased") or had_conflicts):
                    reverify_msg = (
                        f"Conflicts resolved on `{rb['target_ref']}` — verifying integrated changes before landing..."
                        if had_conflicts
                        else f"Rebased onto newer `{rb['target_ref']}` — re-verifying integrated changes before landing..."
                    )
                    self.db.add_message(task_id, "system", reverify_msg, project_id=project["id"])
                    ok_v, v_err, v_interrupted = self._verify_worktree_with_autofix(
                        task_id=task_id,
                        project=project,
                        task=task,
                        wt_dir=wt,
                        verify_cmd=verify_cmd,
                        cancel_ev=ship_cancel,
                        proc_holder=ship_proc,
                        label="verify-after-rebase",
                        max_fix_attempts=2,
                        context_note=(
                            f"Your branch was rebased onto the latest `{rb['target_ref']}` (another concurrent task landed while you worked). "
                            "A semantic integration mismatch was detected during post-rebase verification."
                        ),
                        update_task_status=False,
                    )
                    if v_interrupted:
                        if self._shutting_down.is_set():
                            return {"ok": False, "interrupted": True, "error": "Paused for system update"}
                        return {"ok": False, "error": v_err or "Stopped by user"}
                    if not ok_v:
                        self.db.update_task(task_id, {"status": "ready", "error": v_err})
                        return {"ok": False, "error": v_err}

                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                res = complete_merge_and_push(
                    repo=repo,
                    wt_dir=wt,
                    branch=task["branch"],
                    default_branch=project["default_branch"],
                    target_ref=rb["target_ref"],
                    has_origin=rb["has_origin"],
                    push=push,
                )
                if self._shutting_down.is_set() and not res.get("ok"):
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                if not res.get("ok"):
                    if res.get("protected"):
                        # Branch is protected on GitHub: seamlessly hand off to autonomous PR -> CI -> Auto-Merge!
                        self.db.add_message(
                            task_id,
                            "system",
                            f"`{project['default_branch']}` is branch-protected on GitHub — automatically switching to PR → CI → Auto-Merge.",
                            project_id=project["id"],
                        )
                        return self._enter_auto_pr_mode(task_id, pr_body=pr_body)
                    self.db.update_task(task_id, {"status": "ready", "error": res.get("error", "Merge failed")})
                    self.db.add_message(task_id, "system", f"Ship failed: {res.get('error')}", project_id=project["id"])
                    return res

            return self._finalize_shipped(task_id, project, res["head"], run_deploy=run_deploy)
        finally:
            with self._lock:
                if added_shipping:
                    self._shipping_active.discard(task_id)
                if created_cancel:
                    self._cancels.pop(task_id, None)
                if created_proc:
                    self._procs.pop(task_id, None)

    def open_pr_sync(self, task_id: str) -> dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        if not wt or not wt.is_dir():
            return {"ok": False, "error": "Task has no active worktree"}
        body_text = self._latest_public_summary(task_id) or redact_secrets(task.get("plan_text") or "")
        res = git_ops.create_pull_request(
            repo=Path(project["path"]),
            wt_dir=wt,
            branch=task["branch"],
            default_branch=project["default_branch"],
            title=task["title"],
            body=body_text,
        )
        if res.get("ok"):
            self.db.update_task(task_id, {"pr_url": res["pr_url"], "error": ""})
            self.db.add_message(task_id, "system", f"Pull request ready: {res['pr_url']}", project_id=project["id"])
        return res
