"""Worktree verification, shell step watchdog, verify-proof caching, and executive summaries."""

from __future__ import annotations

import codecs
import json
import os
import re
import selectors
import shlex
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from .backends import TurnResult
from .git_ops import (
    commit_wip_if_dirty,
    commit_wip_if_dirty_result,
    get_head_tree_sha,
    is_worktree_clean,
    redact_secrets,
)
from .insights import estimate_api_cost_usd
from .proc_stream import _kill_process_tree
from .prompts import (
    SUMMARY_SCHEMA,
    _build_execute_prompt,
    _extract_raw_summary_block,
    _is_clean_layman_summary,
    _shell_env,
    _strip_control_blocks,
)


_NONZERO_EXIT_RE = re.compile(
    r"(?i)(?:command\s+exited\s+with\s+(?:code|status)|exit(?:ed)?\s+(?:with\s+)?(?:code|status))\s*[:=]?\s*(-?[1-9]\d*)\b"
)
_ZERO_EXIT_RE = re.compile(
    r"(?im)^\s*(?:command\s+exited\s+with\s+(?:code|status)|process\s+completed\s+with\s+exit\s+code|exit\s+(?:code|status))\s*[:=]?\s*0\.?\s*$"
)
_DONE_TOOL_STATES = frozenset({"DONE", "COMPLETED", "SUCCESS", "FINISHED"})
_SHELL_TOOL_NAMES = frozenset({
    "run_command",
    "bash",
    "sh",
    "shell",
    "command_execution",
    "execute_command",
    "exec_command",
    "terminal",
})


class VerifySummaryMixin:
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
    def _matches_exact_verify_command(cls, raw_cmd: str, norm_verify: str) -> bool:
        """Return True iff `raw_cmd` executes `norm_verify` directly (or via `devenv shell`), with no arbitrary prefixes."""
        norm_cmd = cls._normalize_verify_cmd(raw_cmd)
        if not norm_cmd:
            return False
        if norm_cmd == norm_verify or norm_cmd == f"devenv shell -- {norm_verify}":
            return True
        if norm_cmd.startswith("devenv shell -- "):
            try:
                parts = shlex.split(raw_cmd)
            except ValueError:
                return False
            if (
                len(parts) == 6
                and parts[0] == "devenv"
                and parts[1] == "shell"
                and parts[2] == "--"
                and parts[3] in ("/bin/sh", "sh", "/bin/bash", "bash")
                and parts[4] in ("-c", "-lc")
                and cls._normalize_verify_cmd(parts[5]) == norm_verify
            ):
                return True
        return False

    @classmethod
    def _tool_event_passed_verify_cmd(
        cls,
        ev: dict[str, Any],
        verify_cmd: str,
        wt_dir: Path | None = None,
    ) -> bool:
        """Return True iff a completed shell tool event ran and passed the exact `verify_cmd` in `wt_dir`."""
        norm_verify = cls._normalize_verify_cmd(verify_cmd)
        if not norm_verify:
            return False
        if ev.get("error"):
            return False
        state_up = str(ev.get("state") or "").strip().upper()
        if state_up not in _DONE_TOOL_STATES:
            return False
        tool_name = str(ev.get("name") or "").strip().lower()
        if tool_name not in _SHELL_TOOL_NAMES:
            return False
        params = ev.get("parameters") or {}
        if not isinstance(params, dict):
            return False
        raw_cmd = str(params.get("CommandLine") or params.get("command") or params.get("cmd") or "").strip()
        if not raw_cmd:
            return False
        if not cls._matches_exact_verify_command(raw_cmd, norm_verify):
            return False

        raw_cwd = str(params.get("Cwd") or params.get("cwd") or params.get("workdir") or "").strip()
        if raw_cwd and wt_dir is not None:
            try:
                if Path(raw_cwd).expanduser().resolve() != wt_dir.resolve():
                    return False
            except OSError:
                return False

        output = str(ev.get("output") or "")
        if _NONZERO_EXIT_RE.search(output):
            return False

        # Require an explicit positive success signal so truncated/ambiguous tool results never poison verify_proofs.
        if "exit_code" in ev and ev.get("exit_code") is not None:
            ec = ev.get("exit_code")
            if isinstance(ec, bool):
                return False
            try:
                return int(ec) == 0
            except (TypeError, ValueError):
                return False

        if _ZERO_EXIT_RE.search(output):
            return True
        if ev.get("is_error") is False:
            return True
        if str(ev.get("status") or "").strip().lower() in ("success", "succeeded", "ok"):
            return True
        return False

    def _record_usage(
        self,
        task_id: str,
        res: TurnResult,
        *,
        backend: str = "",
        model: str = "",
    ) -> None:
        u = res.usage
        if any((u.input_tokens, u.output_tokens, u.cache_read_tokens, u.thinking_tokens, u.cost_usd)):
            turn_cost = float(u.cost_usd or 0.0)
            if turn_cost <= 0.0 and any((u.input_tokens, u.output_tokens, u.cache_read_tokens, u.thinking_tokens)):
                b_id = (backend or "").strip()
                m_id = (model or "").strip()
                if not b_id or not m_id:
                    task = self.db.get_task(task_id)
                    if task:
                        b_id = b_id or str(task.get("backend") or "agy")
                        m_id = m_id or str(task.get("model") or "")
                turn_cost = estimate_api_cost_usd(
                    backend=b_id or "agy",
                    model=m_id,
                    input_tokens=u.input_tokens,
                    output_tokens=u.output_tokens,
                    cache_read_tokens=u.cache_read_tokens,
                    thinking_tokens=u.thinking_tokens,
                    reported_cost_usd=0.0,
                )
            self.db.add_usage(
                task_id,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_tokens,
                thinking_tokens=u.thinking_tokens,
                cost_usd=turn_cost,
            )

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
        commit_dirty: bool = True,
    ) -> tuple[bool, str, bool]:
        """Run `verify_cmd` in `wt_dir` (skipping when a matching `(tree_sha, verify_cmd)` proof already exists).

        Auto-wraps `devenv shell` on exit 127 and lets the agent auto-fix failures.
        Returns `(ok, error_message, interrupted_or_cancelled)`.
        """
        effective_verify = verify_cmd
        if not commit_dirty:
            cur_tree = get_head_tree_sha(wt_dir) if is_worktree_clean(wt_dir) else ""
        elif is_worktree_clean(wt_dir):
            cur_tree = get_head_tree_sha(wt_dir)
        else:
            cm = commit_wip_if_dirty_result(wt_dir, task["title"])
            if not cm["ok"]:
                err_msg = f"Failed to commit changes before verification: {cm['error']}"
                self.db.add_message(task_id, "system", err_msg, project_id=project["id"])
                return False, err_msg, False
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
            pre_verify_tree = get_head_tree_sha(wt_dir) if is_worktree_clean(wt_dir) else ""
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
                effective_verify = f"devenv shell -- /bin/sh -lc {shlex.quote(effective_verify)}"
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
                # All agent changes were already committed before verify_cmd ran; avoid calling
                # commit_wip_if_dirty here so untracked test/build artifacts are never committed.
                passed_tree = get_head_tree_sha(wt_dir) if is_worktree_clean(wt_dir) else pre_verify_tree
                if passed_tree and get_head_tree_sha(wt_dir) == passed_tree:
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
            if not fix_res.ok:
                fix_err = (fix_res.error or "agent fix turn failed").strip()
                self.db.add_message(
                    task_id,
                    "system",
                    f"{retry_prefix}: auto-fix turn failed ({fix_err}) — stopping verification retries.",
                    project_id=project["id"],
                )
                return False, f"{retry_prefix}: auto-fix failed ({fix_err})", False
            cm_fix = commit_wip_if_dirty_result(wt_dir, task["title"])
            if not cm_fix["ok"]:
                err_msg = f"{retry_prefix}: failed to commit auto-fix changes ({cm_fix['error']})"
                self.db.add_message(task_id, "system", err_msg, project_id=project["id"])
                return False, err_msg, False
            if update_task_status:
                self.db.update_task(task_id, {"status": "verifying"})
        return False, f"Verification command failed: {effective_verify}", False

    # --- Layman Executive Summary Translator ---

    def _schedule_layman_summary(self, task_id: str, latest_text: str = "") -> None:
        raw = _extract_raw_summary_block(latest_text)
        if _is_clean_layman_summary(raw):
            self.db.update_task(task_id, {"summary_json": json.dumps(raw)})
            return
        if self._shutting_down.is_set():
            return
        try:
            self._ops_pool.submit(self.summarize_task_sync, task_id, False)
        except RuntimeError:
            pass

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
        self._record_usage(task_id, res, backend=backend_id, model=model)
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
        eof_grace_seconds: float = 5.0,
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
            bufsize=0,
            env=_shell_env(),
            start_new_session=True,
        )
        proc_holder["proc"] = proc

        timed_out = False
        cancelled = False
        done_reading = threading.Event()
        abort_reading = threading.Event()
        kill_lock = threading.Lock()

        def _kill_shell_group(*, grace_seconds: float = 3.0) -> None:
            with kill_lock:
                _kill_process_tree(proc, grace_seconds=grace_seconds)

        def _shell_watchdog() -> None:
            nonlocal timed_out, cancelled
            deadline = t0 + timeout_seconds
            exited_at: float | None = None
            while not done_reading.is_set():
                if cancel_ev.is_set() or self._shutting_down.is_set():
                    cancelled = True
                    _kill_shell_group()
                    abort_reading.set()
                    return
                now = time.monotonic()
                if proc.poll() is not None:
                    if exited_at is None:
                        exited_at = now
                    elif (now - exited_at) >= max(0.1, float(eof_grace_seconds)):
                        _kill_shell_group(grace_seconds=1.0)
                        abort_reading.set()
                        return
                    done_reading.wait(timeout=0.1)
                    continue
                if now > deadline:
                    timed_out = True
                    _kill_shell_group()
                    abort_reading.set()
                    return
                done_reading.wait(timeout=0.1)

        wd = threading.Thread(target=_shell_watchdog, daemon=True)
        wd.start()

        tail_chunks: deque[str] = deque()
        buffered_chars = 0
        cap = max(4096, int(max_output_chars))

        def _append_out(chunk: str) -> None:
            nonlocal buffered_chars
            if not chunk:
                return
            if len(chunk) > cap:
                chunk = chunk[-cap:]
            tail_chunks.append(chunk)
            buffered_chars += len(chunk)
            while buffered_chars > cap and len(tail_chunks) > 1:
                buffered_chars -= len(tail_chunks.popleft())

        assert proc.stdout is not None
        out_sel = selectors.DefaultSelector()
        try:
            out_fd = proc.stdout.fileno()
            out_sel.register(out_fd, selectors.EVENT_READ)
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while True:
                if abort_reading.is_set() or cancel_ev.is_set() or self._shutting_down.is_set():
                    break
                events = out_sel.select(timeout=0.15)
                if not events:
                    if abort_reading.is_set() or cancel_ev.is_set() or self._shutting_down.is_set():
                        break
                    continue
                try:
                    raw = os.read(out_fd, 8192)
                except OSError:
                    break
                if not raw:
                    break
                _append_out(decoder.decode(raw, final=False))
            tail = decoder.decode(b"", final=True)
            if tail:
                _append_out(tail)
        except Exception:
            _kill_shell_group()
        finally:
            try:
                out_sel.close()
            except Exception:
                pass
            done_reading.set()
            wd.join(timeout=5.0)
            if (cancel_ev.is_set() or self._shutting_down.is_set()) and not cancelled:
                cancelled = True
                _kill_shell_group()
            elif not timed_out and not cancelled and not abort_reading.is_set():
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            # Always tear down the process group and any surviving descendants in finally.
            _kill_shell_group(grace_seconds=0.2 if proc.poll() is not None else 2.0)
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
