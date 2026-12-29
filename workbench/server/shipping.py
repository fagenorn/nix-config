"""Task shipping, PR lifecycle, CI watcher auto-healing, and executive summaries."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from . import git_ops
from .db import utcnow
from .git_ops import (
    abort_rebase,
    can_skip_post_rebase_verify,
    commit_wip_if_dirty,
    complete_merge_and_push,
    get_branch_head,
    get_head_tree_sha,
    is_rebase_cleanly_completed,
    is_rebase_in_progress,
    is_worktree_clean,
    redact_secrets,
    remove_worktree,
    start_rebase_onto_target,
    sync_local_default_branch,
)
from .prompts import (
    SUMMARY_SCHEMA,
    _build_execute_prompt,
    _extract_post_merge,
    _extract_raw_summary_block,
    _format_friendly_conflict_error,
    _is_clean_layman_summary,
    _release_mechanism,
    _shell_env,
    _strip_control_blocks,
)


_NONZERO_EXIT_RE = re.compile(r"(?i)(?:command\s+exited\s+with\s+code|exit\s+code)\s+([1-9]\d*)")


class ShippingMixin:
    @staticmethod
    def _normalize_verify_cmd(cmd: str) -> str:
        return " ".join((cmd or "").strip().split())

    def _record_verify_proof(self, project_id: str, tree_sha: str, verify_cmd: str) -> None:
        norm = self._normalize_verify_cmd(verify_cmd)
        sha = (tree_sha or "").strip()
        if not project_id or not sha or not norm:
            return
        with self._lock:
            self._verify_proofs.add((project_id, sha, norm))
        try:
            self.db.record_verify_proof(project_id, sha, norm)
        except Exception:
            pass

    def _has_verify_proof(self, project_id: str, tree_sha: str, verify_cmd: str) -> bool:
        norm = self._normalize_verify_cmd(verify_cmd)
        sha = (tree_sha or "").strip()
        if not project_id or not sha or not norm:
            return False
        with self._lock:
            if (project_id, sha, norm) in self._verify_proofs:
                return True
        try:
            if self.db.has_verify_proof(project_id, sha, norm):
                with self._lock:
                    self._verify_proofs.add((project_id, sha, norm))
                return True
        except Exception:
            pass
        return False

    @classmethod
    def _tool_event_passed_verify_cmd(cls, ev: dict[str, Any], verify_cmd: str) -> bool:
        """Return True iff a completed shell tool event ran and passed the exact `verify_cmd`."""
        norm_verify = cls._normalize_verify_cmd(verify_cmd)
        if not norm_verify:
            return False
        if ev.get("error"):
            return False
        params = ev.get("parameters") or {}
        if not isinstance(params, dict):
            return False
        raw_cmd = str(params.get("CommandLine") or params.get("command") or params.get("cmd") or "").strip()
        if not raw_cmd:
            return False
        norm_cmd = cls._normalize_verify_cmd(raw_cmd)
        matched = (
            norm_cmd == norm_verify
            or norm_cmd == f"devenv shell -- {norm_verify}"
            or norm_cmd.endswith(f" && {norm_verify}")
            or norm_cmd.endswith(f" && devenv shell -- {norm_verify}")
        )
        if not matched:
            return False
        output = str(ev.get("output") or "")
        if _NONZERO_EXIT_RE.search(output):
            return False
        return True

    def _verify_worktree_with_autofix(
        self,
        *,
        task_id: str,
        project: dict[str, Any],
        task: dict[str, Any],
        wt_dir: Path,
        verify_cmd: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        label: str = "verify",
        max_fix_attempts: int = 2,
        context_note: str = "",
        update_task_status: bool = False,
        timeout_seconds: int = 1500,
    ) -> tuple[bool, str, bool]:
        """Run `verify_cmd` in `wt_dir` (skipping when a matching `(tree_sha, verify_cmd)` proof already exists).

        Auto-wraps `devenv shell` on exit 127 and lets the agent auto-fix failures.
        Returns `(ok, error_message, interrupted_or_cancelled)`.
        """
        effective_verify = verify_cmd
        # Check `(tree_sha, verify_cmd)` proof on a clean worktree before running verify_cmd redundantly.
        if is_worktree_clean(wt_dir):
            cur_tree = get_head_tree_sha(wt_dir)
        else:
            commit_wip_if_dirty(wt_dir, task["title"])
            cur_tree = get_head_tree_sha(wt_dir) if is_worktree_clean(wt_dir) else ""
        if cur_tree and self._has_verify_proof(project["id"], cur_tree, verify_cmd):
            skip_prefix = "Post-rebase verification" if label == "verify-after-rebase" else "Verification"
            self.db.add_message(
                task_id,
                "system",
                f"{skip_prefix} already passed for current tree (`{verify_cmd}`) — skipping redundant re-run.",
                project_id=project["id"],
            )
            return True, "", False

        backend_id, model, effort = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)
        max_rounds = max(1, max_fix_attempts + 1)

        for attempt in range(1, max_rounds + 1):
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return False, "Paused for system update", True
            if cancel_ev.is_set():
                return False, "Stopped by user", True
            ok_v, v_out, v_rc = self._run_shell_step(
                task_id,
                project["id"],
                wt_dir,
                effective_verify,
                label,
                cancel_ev,
                proc_holder,
                timeout_seconds=timeout_seconds,
            )
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return False, "Paused for system update", True
            if cancel_ev.is_set():
                return False, "Stopped by user", True
            if (
                not ok_v
                and (v_rc == 127 or "command not found" in v_out.lower())
                and (wt_dir / "devenv.nix").is_file()
                and not effective_verify.lstrip().startswith("devenv")
            ):
                effective_verify = f"devenv shell -- {effective_verify}"
                self.db.add_message(
                    task_id,
                    "system",
                    "Detected `devenv.nix` after `command not found` — retrying verification inside `devenv shell`...",
                    project_id=project["id"],
                )
                ok_v, v_out, v_rc = self._run_shell_step(
                    task_id,
                    project["id"],
                    wt_dir,
                    effective_verify,
                    label,
                    cancel_ev,
                    proc_holder,
                    timeout_seconds=timeout_seconds,
                )
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return False, "Paused for system update", True
                if cancel_ev.is_set():
                    return False, "Stopped by user", True
            if ok_v:
                commit_wip_if_dirty(wt_dir, task["title"])
                if is_worktree_clean(wt_dir):
                    passed_tree = get_head_tree_sha(wt_dir)
                    if passed_tree:
                        self._record_verify_proof(project["id"], passed_tree, verify_cmd)
                        if effective_verify != verify_cmd:
                            self._record_verify_proof(project["id"], passed_tree, effective_verify)
                passed_prefix = "Post-rebase verification passed" if label == "verify-after-rebase" else "Verification passed"
                self.db.add_message(
                    task_id,
                    "system",
                    f"{passed_prefix} (`{effective_verify}`).",
                    metadata={"verify_output": v_out[-3000:]},
                    project_id=project["id"],
                )
                return True, "", False
            if attempt == max_rounds:
                fail_prefix = (
                    "Post-rebase verification failed"
                    if label == "verify-after-rebase"
                    else "Verification failed"
                )
                self.db.add_message(
                    task_id,
                    "system",
                    f"{fail_prefix} after {max_fix_attempts} auto-fix attempts (`{effective_verify}`):\n```\n{v_out[-3000:]}\n```",
                    project_id=project["id"],
                )
                return False, f"{fail_prefix}: {effective_verify}", False

            retry_prefix = (
                "Post-rebase verification failed"
                if label == "verify-after-rebase"
                else "Verification failed"
            )
            self.db.add_message(
                task_id,
                "system",
                f"{retry_prefix} (attempt {attempt}), asking agent to fix...",
                metadata={"verify_output": v_out[-2000:]},
                project_id=project["id"],
            )
            if update_task_status:
                self.db.update_task(task_id, {"status": "running"})
            ctx_line = f"{context_note}\n\n" if context_note else ""
            fix_prompt = (
                f"{ctx_line}"
                f"The verification command `{effective_verify}` failed with this output:\n\n"
                f"```\n{v_out[-6000:]}\n```\n\n"
                "Please fix the failure cleanly, verify it passes, and commit your fix."
            )
            task = self.db.get_task(task_id) or task
            answered_qa = [
                q
                for q in self.db.list_questions(task_id)
                if q.get("answer") and q.get("answered_by") != "system"
            ]
            full_fix_fresh = (
                f"{_build_execute_prompt(project, task, self.db, answered_qa=answered_qa)}\n\n"
                f"Latest verification failure to fix:\n{fix_prompt}"
            )
            fix_sid = (task.get("session_id") or "").strip()
            fix_res, _ = self._run_turn_with_recovery(
                task_id=task_id,
                project_id=project["id"],
                backend=backend,
                cwd=wt_dir,
                prompt=fix_prompt if fix_sid else full_fix_fresh,
                fresh_prompt=full_fix_fresh,
                session_id=fix_sid,
                model=model,
                effort=effort,
                timeout_seconds=1800,
                cancel_ev=cancel_ev,
                proc_holder=proc_holder,
            )
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return False, "Paused for system update", True
            if cancel_ev.is_set():
                return False, "Stopped by user", True
            if fix_res.text:
                self.db.add_message(task_id, "assistant", fix_res.text, project_id=project["id"])
                self._capture_learnings(fix_res.text, project_id=project["id"], task_id=task_id, wt_dir=wt_dir)
            commit_wip_if_dirty(wt_dir, task["title"])
            if update_task_status:
                self.db.update_task(task_id, {"status": "verifying"})
        return False, f"Verification command failed: {effective_verify}", False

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
                        "worktree_path": "",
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
                self._sync_parent_mission(task_id)
                self._on_task_terminal_state(task_id, "shipped")
                if wt:
                    try:
                        remove_worktree(repo, wt, task.get("branch", ""))
                    except Exception:
                        pass
                return {"ok": True, "head": head, "deploy_ok": False, "deploy_output": d_out[-2000:]}
            self.db.add_message(task_id, "system", f"Deployed via `{deploy_cmd}`.", project_id=project["id"])

        # Mark shipped FIRST so a post-merge or worktree cleanup hiccup can NEVER revert an already-pushed commit.
        self.clear_ephemeral_env(task_id)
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
        self._on_task_terminal_state(task_id, "shipped")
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

        try:
            self._run_post_merge_if_needed(task_id, project, repo)
        except Exception:
            pass
        if wt:
            try:
                remove_worktree(repo, wt, task.get("branch", ""))
            except Exception:
                pass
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
            self._sync_parent_mission(task_id)
            self._on_task_terminal_state(task_id, "ready")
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
        def _is_busy_locked(task_id: str) -> bool:
            return (
                task_id in self._active
                or task_id in self._pending_ids
                or task_id in self._shipping_active
                or task_id in self._shipping_inflight
                or task_id in self._ci_remediating
            )

        def _still_watching_unbusy(task_id: str, *, claim_remediating: bool = False) -> dict[str, Any] | None:
            with self._lock:
                if _is_busy_locked(task_id):
                    return None
                fresh = self.db.get_task(task_id)
                if not fresh or fresh.get("status") != "watching_ci":
                    return None
                if claim_remediating:
                    self._ci_remediating.add(task_id)
                return fresh

        watching = self.db.list_tasks(status="watching_ci", limit=100)
        for task in watching:
            if self._ci_stop.is_set():
                return
            tid = task["id"]
            with self._lock:
                if _is_busy_locked(tid):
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
                fresh = _still_watching_unbusy(tid, claim_remediating=True)
                if fresh is None:
                    continue
                try:
                    sync_local_default_branch(repo, project["default_branch"])
                    self._finalize_shipped(
                        tid,
                        project,
                        fresh.get("head_commit") or head,
                        run_deploy=True,
                        via_pr=info.get("url") or pr_ref,
                    )
                finally:
                    with self._lock:
                        self._ci_remediating.discard(tid)
                continue

            if state == "CLOSED":
                if _still_watching_unbusy(tid) is None:
                    continue
                self.db.update_task(tid, {"status": "stopped", "error": "PR closed externally", "finished_at": utcnow()})
                self.db.add_message(tid, "system", "PR was closed externally — stopped watching CI.", project_id=project["id"])
                self._sync_parent_mission(tid)
                self._on_task_terminal_state(tid, "stopped")
                continue

            fresh = _still_watching_unbusy(tid)
            if fresh is None:
                continue
            head = fresh.get("head_commit") or head

            # Update live CI summary suffix on diff_summary when it changes
            base_diff = (fresh.get("diff_summary") or "").split(" · CI")[0].strip()
            new_summary = f"{base_diff} · {summary}" if base_diff else summary
            if summary and new_summary != fresh.get("diff_summary"):
                self.db.update_task(tid, {"diff_summary": new_summary})

            # 1. Failed CI check -> self-heal automatically (up to 3 rounds)
            if failed and self._ci_handled_head.get(tid) != head:
                if _still_watching_unbusy(tid) is None:
                    continue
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
                    self._on_task_terminal_state(tid, "ready")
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
                if _still_watching_unbusy(tid) is None:
                    continue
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
                    if _still_watching_unbusy(tid) is None:
                        continue
                    err = f"PR remained {merge_state} after 5 automatic rebase attempts"
                    self.db.update_task(tid, {"status": "ready", "error": err, "finished_at": utcnow()})
                    self.db.add_message(tid, "system", err, project_id=project["id"])
                    self._sync_parent_mission(tid)
                    self._on_task_terminal_state(tid, "ready")
                    continue
                if _still_watching_unbusy(tid, claim_remediating=True) is None:
                    continue
                self._ci_rebase_attempts[tid] = rb_attempts
                self._pool.submit(self._remediate_pr_rebase, tid, project)
                continue

            # 3. All green & mergeable -> serialized auto-merge!
            if not pending and not failed and not info.get("is_draft") and merge_state in ("CLEAN", "HAS_HOOKS"):
                if _still_watching_unbusy(tid, claim_remediating=True) is None:
                    continue
                self._pool.submit(self._merge_green_pr, tid, project, info.get("url") or pr_ref)

    def _remediate_pr_rebase(self, task_id: str, project: dict[str, Any]) -> None:
        added_shipping = False
        created_cancel = False
        created_proc = False
        with self._lock:
            if task_id not in self._shipping_active:
                self._shipping_active.add(task_id)
                added_shipping = True
            pr_cancel = self._cancels.get(task_id)
            if pr_cancel is None:
                pr_cancel = threading.Event()
                if self._shutting_down.is_set():
                    pr_cancel.set()
                self._cancels[task_id] = pr_cancel
                created_cancel = True
            pr_proc = self._procs.get(task_id)
            if pr_proc is None:
                pr_proc = {}
                self._procs[task_id] = pr_proc
                created_proc = True
        try:
            task = self.db.get_task(task_id)
            if not task or task.get("status") != "watching_ci" or pr_cancel.is_set() or self._shutting_down.is_set():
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
                    conflict_effort = "low" if effort == "low" else "medium"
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
                        session_id="",
                        model=model,
                        effort=conflict_effort,
                        timeout_seconds=1200,
                        cancel_ev=pr_cancel,
                        proc_holder=pr_proc,
                        preserve_rebase=True,
                        save_session=False,
                        early_done_check=lambda: is_rebase_cleanly_completed(
                            wt,
                            rb["target_ref"],
                            conflict_files=conflicts,
                        ),
                    )
                    if self._shutting_down.is_set():
                        self._record_shutdown_checkpoint(task_id)
                        return
                    if pr_cancel.is_set():
                        abort_rebase(wt)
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
                            self._sync_parent_mission(task_id)
                            self._on_task_terminal_state(task_id, "ready")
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
                        self._sync_parent_mission(task_id)
                        self._on_task_terminal_state(task_id, "ready")
                        return
                else:
                    abort_rebase(wt)
                    return

            if pr_cancel.is_set() or self._shutting_down.is_set():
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
                if added_shipping:
                    self._shipping_active.discard(task_id)
                if created_cancel:
                    self._cancels.pop(task_id, None)
                if created_proc:
                    self._procs.pop(task_id, None)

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

    def start_ship_async(
        self,
        task_id: str,
        *,
        push: bool = True,
        run_deploy: bool = True,
    ) -> dict[str, Any]:
        """Validate and dispatch shipping on the worker pool so HTTP requests return immediately."""
        if self._shutting_down.is_set():
            return {"ok": False, "interrupted": True, "error": "Server is shutting down"}
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        if not wt or not wt.is_dir():
            return {"ok": False, "error": "Task has no active worktree to ship"}

        with self._lock:
            if (
                task_id in self._active
                or task_id in self._pending_ids
                or task_id in self._ci_remediating
            ):
                return {"ok": False, "error": "Task is currently active or queued"}
            if task_id in self._shipping_inflight or task_id in self._shipping_active:
                return {"ok": True, "shipping": True, "already_shipping": True, "task_id": task_id}
            self._shipping_active.add(task_id)

        self.db.update_task(task_id, {"status": "shipping", "error": ""})

        def _bg_ship() -> None:
            try:
                self.ship_task_sync(task_id, push=push, run_deploy=run_deploy)
            except Exception as exc:
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return
                self.db.update_task(task_id, {"status": "ready", "error": f"Ship error: {exc}", "finished_at": utcnow()})
                self.db.add_message(task_id, "system", f"Ship failed: {exc}", project_id=project["id"])
                self._sync_parent_mission(task_id)
                self._on_task_terminal_state(task_id, "ready")
            finally:
                with self._lock:
                    self._shipping_active.discard(task_id)

        self._pool.submit(_bg_ship)
        return {"ok": True, "shipping": True, "task_id": task_id}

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
            if task_id in self._shipping_inflight:
                return {"ok": False, "already_shipping": True, "error": "Task is already being shipped"}
            self._shipping_inflight.add(task_id)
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

        def _pause_or_fail_ship(err_msg: str, *, log_prefix: str = "Ship paused") -> dict[str, Any]:
            self.db.update_task(task_id, {"status": "ready", "error": err_msg, "finished_at": utcnow()})
            self.db.add_message(task_id, "system", f"{log_prefix}: {err_msg}", project_id=project["id"])
            self._sync_parent_mission(task_id)
            self._on_task_terminal_state(task_id, "ready")
            return {"ok": False, "error": err_msg}

        try:
            self.db.update_task(task_id, {"status": "shipping", "error": ""})
            repo = Path(project["path"])
            merge_lock = self._merge_lock_for(project["id"])
            verify_cmd = (project.get("verify_cmd") or "").strip()
            max_land_attempts = 4
            shipped_head = ""

            # Optimistic concurrency loop: rebase, conflict resolution, and post-rebase verification
            # run OUTSIDE merge_lock; merge_lock is held briefly ONLY for the final ref-check & push!
            for attempt in range(1, max_land_attempts + 1):
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}
                if ship_cancel.is_set():
                    return {"ok": False, "error": "Stopped by user"}

                rb = start_rebase_onto_target(
                    repo=repo,
                    wt_dir=wt,
                    default_branch=project["default_branch"],
                    title=task["title"],
                )
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}
                if ship_cancel.is_set():
                    abort_rebase(wt)
                    return {"ok": False, "error": "Stopped by user"}

                had_conflicts = False
                if not rb["ok"]:
                    conflicts = rb.get("conflicts") or []
                    if conflicts:
                        had_conflicts = True
                        self.db.add_message(
                            task_id,
                            "system",
                            f"Rebase onto `{rb['target_ref']}` hit conflicts in {', '.join(conflicts)} — auto-resolving with agent...",
                            project_id=project["id"],
                        )
                        backend_id, model, effort = self._resolve_backend_model(project, task)
                        backend = self.backends.get(backend_id)
                        conflict_effort = "low" if effort == "low" else "medium"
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
                            session_id="",
                            model=model,
                            effort=conflict_effort,
                            timeout_seconds=1200,
                            cancel_ev=ship_cancel,
                            proc_holder=ship_proc,
                            preserve_rebase=True,
                            save_session=False,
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
                                return _pause_or_fail_ship(err, log_prefix="Ship paused")
                        elif is_rebase_in_progress(wt):
                            abort_rebase(wt)
                            err = _format_friendly_conflict_error(
                                "",
                                conflicts=conflicts,
                                recovery_attempts=conflict_recovery_attempts,
                            )
                            return _pause_or_fail_ship(err, log_prefix="Ship paused")
                    else:
                        abort_rebase(wt)
                        err = f"Rebase onto {rb['target_ref']} failed: {rb.get('error', '')}"
                        return _pause_or_fail_ship(err, log_prefix="Ship failed")

                # Post-rebase verification guard (outside merge_lock):
                # Skip on clean rebases when changed files on upstream vs task branch are strictly
                # disjoint and neither touches shared build/root config files.
                if verify_cmd and (rb.get("rebased") or had_conflicts):
                    skip_verify, _skip_reason = can_skip_post_rebase_verify(
                        had_conflicts=had_conflicts,
                        merge_base_known=bool(rb.get("merge_base_known")),
                        branch_files=rb.get("branch_files") or [],
                        upstream_files=rb.get("upstream_files") or [],
                    )
                    if skip_verify:
                        self.db.add_message(
                            task_id,
                            "system",
                            f"Rebased cleanly onto `{rb['target_ref']}` with disjoint files — skipping redundant post-rebase verification.",
                            project_id=project["id"],
                        )
                    else:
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
                            self.db.update_task(task_id, {"status": "ready", "error": v_err, "finished_at": utcnow()})
                            self._sync_parent_mission(task_id)
                            self._on_task_terminal_state(task_id, "ready")
                            return {"ok": False, "error": v_err}

                # Brief lock ONLY for ref freshness check + fast-forward merge/push
                need_retry = False
                with merge_lock:
                    if self._shutting_down.is_set():
                        self._record_shutdown_checkpoint(task_id)
                        return {"ok": False, "interrupted": True, "error": "Paused for system update"}
                    if ship_cancel.is_set():
                        return {"ok": False, "error": "Stopped by user"}

                    expected_sha = (rb.get("target_sha") or "").strip()
                    current_sha = get_branch_head(
                        repo,
                        project["default_branch"],
                        fetch=bool(push and rb.get("has_origin")),
                    )
                    if expected_sha and current_sha and current_sha != expected_sha:
                        if attempt < max_land_attempts:
                            self.db.add_message(
                                task_id,
                                "system",
                                f"`{rb['target_ref']}` advanced while verifying (attempt {attempt}/{max_land_attempts}) — rebasing onto latest commit...",
                                project_id=project["id"],
                            )
                            need_retry = True
                        else:
                            err = f"`{project['default_branch']}` kept advancing during {max_land_attempts} land attempts — please retry shipping."
                            return _pause_or_fail_ship(err, log_prefix="Ship paused")
                    else:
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
                                self.db.add_message(
                                    task_id,
                                    "system",
                                    f"`{project['default_branch']}` is branch-protected on GitHub — automatically switching to PR → CI → Auto-Merge.",
                                    project_id=project["id"],
                                )
                                return self._enter_auto_pr_mode(task_id, pr_body=pr_body)
                            err_low = (res.get("error") or "").lower()
                            if attempt < max_land_attempts and any(
                                tok in err_low for tok in ("non-fast-forward", "fetch first", "rejected", "stale info")
                            ):
                                self.db.add_message(
                                    task_id,
                                    "system",
                                    f"Remote `{project['default_branch']}` updated concurrently (attempt {attempt}/{max_land_attempts}) — rebasing and retrying...",
                                    project_id=project["id"],
                                )
                                need_retry = True
                            else:
                                return _pause_or_fail_ship(res.get("error", "Merge failed"), log_prefix="Ship failed")
                        else:
                            shipped_head = res["head"]
                if not need_retry:
                    break

            return self._finalize_shipped(task_id, project, shipped_head, run_deploy=run_deploy)
        finally:
            with self._lock:
                self._shipping_inflight.discard(task_id)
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

    def _run_shell_step(
        self,
        task_id: str,
        project_id: str,
        cwd: Path,
        command: str,
        label: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        timeout_seconds: int = 300,
        max_output_chars: int = 65536,
    ) -> tuple[bool, str, int]:
        self.db.emit(
            "stream.tool",
            {"type": "tool", "state": "ACTIVE", "name": label, "parameters": {"command": command}, "output": ""},
            task_id=task_id,
            project_id=project_id,
            persist=False,
        )
        t0 = time.monotonic()
        proc = subprocess.Popen(
            ["/bin/sh", "-lc", command],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=_shell_env(),
            start_new_session=True,
        )
        proc_holder["proc"] = proc

        timed_out = False
        cancelled = False

        def _kill_shell_group() -> None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        def _shell_watchdog() -> None:
            nonlocal timed_out, cancelled
            deadline = t0 + timeout_seconds
            while proc.poll() is None:
                if cancel_ev.is_set() or self._shutting_down.is_set():
                    cancelled = True
                    _kill_shell_group()
                    return
                if time.monotonic() > deadline:
                    timed_out = True
                    _kill_shell_group()
                    return
                time.sleep(0.1)

        wd = threading.Thread(target=_shell_watchdog, daemon=True)
        wd.start()

        tail_chunks: deque[str] = deque()
        buffered_chars = 0
        cap = max(4096, int(max_output_chars))
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if len(line) > cap:
                    line = line[-cap:]
                tail_chunks.append(line)
                buffered_chars += len(line)
                while buffered_chars > cap and len(tail_chunks) > 1:
                    buffered_chars -= len(tail_chunks.popleft())
            proc.wait(timeout=5)
        except Exception:
            _kill_shell_group()
        finally:
            wd.join(timeout=2)
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            proc_holder.pop("proc", None)

        out = "".join(tail_chunks)
        if timed_out:
            rc = -9
            out = (out + f"\n[timed out after {timeout_seconds}s]").strip()
        elif cancelled:
            rc = -15
        else:
            rc = proc.returncode if proc.returncode is not None else -1
        ok = rc == 0 and not timed_out and not cancelled and not cancel_ev.is_set() and not self._shutting_down.is_set()
        if not self._shutting_down.is_set():
            err_msg = f"timed out after {timeout_seconds}s" if timed_out else f"exit code {rc}"
            self.db.emit(
                "stream.tool",
                {
                    "type": "tool",
                    "state": "DONE",
                    "name": label,
                    "parameters": {"command": command},
                    "output": out[-4000:],
                    "duration_seconds": round(time.monotonic() - t0, 1),
                    "error": None if ok else {"message": err_msg},
                },
                task_id=task_id,
                project_id=project_id,
                persist=True,
            )
        return ok, out, rc
