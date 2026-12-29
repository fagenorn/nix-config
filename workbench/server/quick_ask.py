"""Fast read-only Quick Ask runner isolated from tasks and worktrees."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from .backends import TokenUsage, TurnResult
from .db import utcnow
from .git_ops import redact_secrets
from .insights import estimate_api_cost_usd
from .prompts import (
    ASK_IDLE_TIMEOUT_SECONDS,
    ASK_TIMEOUT_SECONDS,
    ASK_TOOL_IDLE_TIMEOUT_SECONDS,
    _VALID_ASK_EFFORTS,
    _build_ask_prompt,
    _classify_ask_phase,
    _format_friendly_ask_error,
    _is_session_error,
    _is_transient_backend_error,
    _sanitize_ask_tool_params,
)

_ASK_TERMINAL_TOOL_STATES: frozenset[str] = frozenset(
    {"DONE", "COMPLETED", "ERROR", "FAILED", "SUCCESS", "FINISHED", "CANCELLED", "CANCELED"}
)


def _is_hard_ask_timeout(res: TurnResult, elapsed_seconds: float) -> bool:
    """Return True if Quick Ask already exhausted its ASK_TIMEOUT_SECONDS wall-clock budget."""
    err_low = (res.error or "").lower()
    if "gateway" in err_low or "504" in err_low:
        return False
    if "timed out after" in err_low:
        return True
    if "timed out" in err_low and (
        elapsed_seconds >= ASK_TIMEOUT_SECONDS * 0.85
        or float(res.duration_seconds or 0.0) >= ASK_TIMEOUT_SECONDS * 0.85
    ):
        return True
    return False


class QuickAskMixin:
    def _is_current_ask_gen(self, thread_id: str, turn_gen: int) -> bool:
        with self._ask_lock:
            return self._ask_gen.get(thread_id) == turn_gen

    def reconcile_interrupted_asks(self) -> list[str]:
        """Mark orphaned `running` Quick Ask threads after a restart so the UI never spins forever."""
        rows = self.db.query_all("SELECT id FROM ask_threads WHERE status = 'running'")
        reconciled: list[str] = []
        for row in rows:
            tid = str(row.get("id") or "")
            if not tid:
                continue
            with self._ask_lock:
                if tid in self._ask_active:
                    continue
            self.db.update_ask_thread(
                tid,
                {
                    "status": "error",
                    "error": "Quick Ask was interrupted by a server restart. Click Retry to ask again.",
                },
            )
            reconciled.append(tid)
        return reconciled

    def stop_ask(self, thread_id: str, *, mark_stopped: bool = True) -> bool:
        with self._ask_lock:
            ev = self._ask_cancels.get(thread_id)
            holder = self._ask_procs.get(thread_id)
            if ev:
                ev.set()
            proc = holder.get("proc") if holder else None
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(proc.pid, 15)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        if mark_stopped:
            thread = self.db.get_ask_thread(thread_id, include_messages=False)
            if thread and thread.get("status") == "running":
                self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
                return True
        return bool(ev)

    def start_ask(
        self,
        thread_id: str,
        question: str,
        *,
        is_follow_up: bool = False,
        effort: str = "",
    ) -> bool:
        """Run a read-only Quick Ask turn directly in project['path'] with live SSE streaming."""
        if self._shutting_down.is_set():
            return False

        # If an earlier turn on the same thread is still active, supersede its generation
        # and stop it cleanly without overwriting DB status to 'stopped'.
        superseded_prev_gen: int | None = None
        bumped_gen: int | None = None
        with self._ask_lock:
            already_active = thread_id in self._ask_active
            if already_active:
                superseded_prev_gen = self._ask_gen.get(thread_id, 0)
                bumped_gen = superseded_prev_gen + 1
                self._ask_gen[thread_id] = bumped_gen
        if already_active:
            self.stop_ask(thread_id, mark_stopped=False)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                with self._ask_lock:
                    if thread_id not in self._ask_active:
                        break
                time.sleep(0.05)

        need_stopped_fallback = False
        with self._ask_lock:
            if self._shutting_down.is_set() or thread_id in self._ask_active:
                if superseded_prev_gen is not None and self._ask_gen.get(thread_id) == bumped_gen:
                    self._ask_gen[thread_id] = superseded_prev_gen
                if not self._shutting_down.is_set() and thread_id not in self._ask_active and superseded_prev_gen is not None:
                    need_stopped_fallback = True
                else:
                    return False
            if not need_stopped_fallback:
                turn_gen = self._ask_gen.get(thread_id, 0) + 1
                self._ask_gen[thread_id] = turn_gen
                self._ask_active.add(thread_id)
                cancel_ev = threading.Event()
                proc_holder: dict[str, Any] = {}
                self._ask_cancels[thread_id] = cancel_ev
                self._ask_procs[thread_id] = proc_holder

        if need_stopped_fallback:
            try:
                cur_t = self.db.get_ask_thread(thread_id, include_messages=False)
                if cur_t and cur_t.get("status") == "running":
                    self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
            except Exception:
                pass
            return False

        try:
            cur_thread = self.db.get_ask_thread(thread_id, include_messages=False)
            if cur_thread and cur_thread.get("status") != "running":
                self.db.update_ask_thread(thread_id, {"status": "running", "error": ""})
        except Exception:
            pass

        started_at = utcnow()
        try:
            self._ask_pool.submit(
                self._run_ask_safe,
                thread_id,
                question,
                is_follow_up,
                effort,
                started_at,
                cancel_ev,
                proc_holder,
                turn_gen,
            )
        except RuntimeError:
            with self._ask_lock:
                if self._ask_cancels.get(thread_id) is cancel_ev:
                    self._ask_active.discard(thread_id)
                    self._ask_cancels.pop(thread_id, None)
                    self._ask_procs.pop(thread_id, None)
            try:
                cur_t = self.db.get_ask_thread(thread_id, include_messages=False)
                if cur_t and cur_t.get("status") == "running":
                    self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
            except Exception:
                pass
            return False
        return True

    def _run_ask_safe(
        self,
        thread_id: str,
        question: str,
        is_follow_up: bool,
        explicit_effort: str,
        started_at: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        turn_gen: int = 0,
    ) -> None:
        project_id = ""
        started_mono = time.monotonic()
        finalized = False
        try:
            if self._shutting_down.is_set():
                return
            if cancel_ev.is_set():
                if self._is_current_ask_gen(thread_id, turn_gen):
                    cur_t = self.db.get_ask_thread(thread_id, include_messages=False)
                    if cur_t:
                        project_id = cur_t["project_id"]
                        self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
                        finalized = True
                        updated = self.db.get_ask_thread(thread_id, include_messages=True)
                        self.db.emit(
                            "ask.done",
                            {
                                "thread_id": thread_id,
                                "status": "stopped",
                                "error": "",
                                "message": None,
                                "thread": updated,
                                "started_at": started_at,
                                "duration_seconds": round(max(0.0, time.monotonic() - started_mono), 2),
                            },
                            project_id=project_id,
                            persist=False,
                        )
                return

            thread = self.db.get_ask_thread(thread_id, include_messages=True)
            if not thread:
                return
            project_id = thread["project_id"]
            project = self.db.get_project(project_id)
            if not project:
                if self._is_current_ask_gen(thread_id, turn_gen):
                    self.db.update_ask_thread(thread_id, {"status": "error", "error": "Project not found"})
                    finalized = True
                    self.db.emit(
                        "ask.done",
                        {
                            "thread_id": thread_id,
                            "status": "error",
                            "error": "Project not found",
                            "message": None,
                            "started_at": started_at,
                            "duration_seconds": round(max(0.0, time.monotonic() - started_mono), 2),
                        },
                        project_id=project_id,
                        persist=False,
                    )
                return

            repo = Path(project["path"])
            cwd = repo if repo.is_dir() else self.data_dir
            backend_id = thread.get("backend") or project.get("default_backend") or self.db.get_setting("default_backend", "agy")
            model = thread.get("model") or project.get("default_model") or self.db.get_setting("default_model", "")
            # Default to fast "low" effort for Quick Ask unless caller explicitly requested a higher effort.
            clean_explicit = (explicit_effort or "").strip().lower()
            effort = clean_explicit if clean_explicit in _VALID_ASK_EFFORTS else "low"
            backend = self.backends.get(backend_id)

            resolved_model = model or (backend.default_model() if hasattr(backend, "default_model") else "")
            if resolved_model and not (thread.get("model") or "").strip():
                self.db.update_ask_thread(thread_id, {"model": resolved_model})

            existing_sid = str(thread.get("session_id") or "")
            msgs = list(thread.get("messages") or [])
            # Prior turns (everything before the latest user message we just inserted)
            prior_msgs = msgs[:-1] if (is_follow_up and msgs and msgs[-1].get("role") == "user") else []
            prompt = _build_ask_prompt(
                project,
                question,
                prior_messages=prior_msgs if not existing_sid else None,
                has_session=bool(is_follow_up and existing_sid),
            )

            recorded_tools: list[dict[str, Any]] = []
            pending_tool_idx: dict[str, int] = {}
            current_phase = "searching"
            total_usage = TokenUsage()

            def _emit_status(phase: str, status: str = "running") -> None:
                if not self._is_current_ask_gen(thread_id, turn_gen):
                    return
                self.db.emit(
                    "ask.status",
                    {
                        "thread_id": thread_id,
                        "status": status,
                        "phase": phase,
                        "started_at": started_at,
                    },
                    project_id=project_id,
                    persist=False,
                )

            # Emit immediate initial status so the UI shows live progress with zero dead silence.
            _emit_status(current_phase)

            def _on_ask_event(ev: dict[str, Any]) -> None:
                nonlocal current_phase
                if not self._is_current_ask_gen(thread_id, turn_gen):
                    return
                etype = ev.get("type")
                if etype == "init":
                    init_patch: dict[str, Any] = {}
                    sid = ev.get("session_id")
                    if sid:
                        init_patch["session_id"] = sid
                    init_model = str(ev.get("model") or "").strip()
                    # Never overwrite an existing explicit/resolved thread model with a temporarily downgraded `-low` variant.
                    if init_model and not resolved_model:
                        cur_t = self.db.get_ask_thread(thread_id, include_messages=False)
                        if cur_t and not (cur_t.get("model") or "").strip():
                            init_patch["model"] = init_model
                    if init_patch:
                        self.db.update_ask_thread(thread_id, init_patch)
                elif etype == "text_delta":
                    delta = str(ev.get("delta") or "")
                    if delta:
                        if current_phase != "answering":
                            current_phase = "answering"
                            _emit_status("answering")
                        self.db.emit(
                            "ask.delta",
                            {
                                "thread_id": thread_id,
                                "delta": delta,
                                "state": ev.get("state", ""),
                                "started_at": started_at,
                            },
                            project_id=project_id,
                            persist=False,
                        )
                elif etype == "tool":
                    name = str(ev.get("name") or "tool")
                    state = str(ev.get("state") or "ACTIVE")
                    state_up = state.strip().upper()
                    clean_params = _sanitize_ask_tool_params(ev.get("parameters"))
                    phase = _classify_ask_phase(name, clean_params)
                    dur = ev.get("duration_seconds")
                    safe_out = redact_secrets(str(ev.get("output") or "")[:1000])
                    if phase != current_phase:
                        current_phase = phase
                        _emit_status(phase)

                    sig = f"{name}:{json.dumps(clean_params, sort_keys=True)}"
                    if state_up in _ASK_TERMINAL_TOOL_STATES:
                        idx = pending_tool_idx.pop(sig, None)
                        entry = {
                            "name": name,
                            "parameters": clean_params,
                            "phase": phase,
                            "duration_seconds": dur,
                        }
                        if idx is not None and 0 <= idx < len(recorded_tools):
                            recorded_tools[idx] = entry
                        else:
                            recorded_tools.append(entry)
                    else:
                        if sig not in pending_tool_idx:
                            pending_tool_idx[sig] = len(recorded_tools)
                            recorded_tools.append(
                                {
                                    "name": name,
                                    "parameters": clean_params,
                                    "phase": phase,
                                    "duration_seconds": dur,
                                }
                            )

                    self.db.emit(
                        "ask.tool",
                        {
                            "thread_id": thread_id,
                            "name": name,
                            "state": state,
                            "phase": phase,
                            "parameters": clean_params,
                            "output": safe_out,
                            "duration_seconds": dur,
                            "started_at": started_at,
                        },
                        project_id=project_id,
                        persist=False,
                    )

            def _record_ask_usage(turn_res: TurnResult) -> None:
                u = turn_res.usage
                if any((u.input_tokens, u.output_tokens, u.cache_read_tokens, u.thinking_tokens, u.cost_usd)):
                    turn_cost = float(u.cost_usd or 0.0)
                    if turn_cost <= 0.0 and any((u.input_tokens, u.output_tokens, u.cache_read_tokens, u.thinking_tokens)):
                        turn_cost = estimate_api_cost_usd(
                            backend=backend_id,
                            model=resolved_model or model,
                            input_tokens=u.input_tokens,
                            output_tokens=u.output_tokens,
                            cache_read_tokens=u.cache_read_tokens,
                            thinking_tokens=u.thinking_tokens,
                            reported_cost_usd=0.0,
                        )
                    total_usage.input_tokens += int(u.input_tokens or 0)
                    total_usage.output_tokens += int(u.output_tokens or 0)
                    total_usage.cache_read_tokens += int(u.cache_read_tokens or 0)
                    total_usage.thinking_tokens += int(u.thinking_tokens or 0)
                    total_usage.cost_usd = round(total_usage.cost_usd + turn_cost, 6)
                    try:
                        self.db.add_ask_usage(
                            thread_id,
                            input_tokens=u.input_tokens,
                            output_tokens=u.output_tokens,
                            cache_read_tokens=u.cache_read_tokens,
                            thinking_tokens=u.thinking_tokens,
                            cost_usd=turn_cost,
                        )
                    except Exception:
                        pass

            def _invoke_ask(turn_prompt: str, sid: str) -> TurnResult:
                turn_kwargs: dict[str, Any] = {
                    "cwd": cwd,
                    "prompt": turn_prompt,
                    "session_id": sid,
                    "model": model,
                    "effort": effort,
                    "read_only": True,
                    "timeout_seconds": ASK_TIMEOUT_SECONDS,
                    "idle_timeout_seconds": ASK_IDLE_TIMEOUT_SECONDS,
                    "tool_idle_timeout_seconds": ASK_TOOL_IDLE_TIMEOUT_SECONDS,
                    "on_event": _on_ask_event,
                    "cancel_event": cancel_ev,
                    "proc_holder": proc_holder,
                }
                if self._backend_accepts_kwarg(backend, "active_tool_idle_timeout_seconds"):
                    turn_kwargs["active_tool_idle_timeout_seconds"] = ASK_TIMEOUT_SECONDS
                turn_res = backend.run_turn(**turn_kwargs)
                _record_ask_usage(turn_res)
                return turn_res

            res = _invoke_ask(prompt, existing_sid)
            recovery_attempts = 0

            if (
                res.session_id
                and self._is_current_ask_gen(thread_id, turn_gen)
                and self.db.get_ask_thread(thread_id, include_messages=False)
            ):
                self.db.update_ask_thread(thread_id, {"session_id": res.session_id})

            if (
                not self._shutting_down.is_set()
                and not cancel_ev.is_set()
                and self._is_current_ask_gen(thread_id, turn_gen)
                and not res.ok
                and not _is_hard_ask_timeout(res, time.monotonic() - started_mono)
                and (
                    _is_transient_backend_error(res.error)
                    or (bool(existing_sid) and _is_session_error(res.error))
                )
            ):
                if not (self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds)):
                    if (
                        not self._shutting_down.is_set()
                        and not cancel_ev.is_set()
                        and self._is_current_ask_gen(thread_id, turn_gen)
                        and self.db.get_ask_thread(thread_id, include_messages=False)
                    ):
                        recovery_attempts = 1
                        pending_tool_idx.clear()
                        current_phase = "searching"
                        _emit_status("searching")

                        if existing_sid and _is_session_error(res.error):
                            resume_sid = ""
                            retry_prompt = _build_ask_prompt(
                                project,
                                question,
                                prior_messages=prior_msgs,
                                has_session=False,
                            )
                        else:
                            latest_thread = self.db.get_ask_thread(thread_id, include_messages=False)
                            resume_sid = (
                                res.session_id
                                or (latest_thread.get("session_id") if latest_thread else "")
                                or existing_sid
                                or ""
                            ).strip()
                            retry_prompt = (
                                "Your previous Quick Ask turn was interrupted by a transient connection issue before finishing. "
                                "Pick up where you left off and finish answering the user's question directly and concisely "
                                "(read-only — NEVER edit files or git state):\n\n"
                                f"{question.strip()}"
                                if resume_sid
                                else _build_ask_prompt(
                                    project,
                                    question,
                                    prior_messages=prior_msgs,
                                    has_session=False,
                                )
                            )
                        res = _invoke_ask(retry_prompt, resume_sid)

            if self._shutting_down.is_set():
                return

            if not self._is_current_ask_gen(thread_id, turn_gen):
                # Superseded by a newer follow-up turn; exit silently without clobbering status or emitting stale ask.done.
                return

            if not self.db.get_ask_thread(thread_id, include_messages=False):
                # Thread was deleted while running
                return

            if res.session_id:
                self.db.update_ask_thread(thread_id, {"session_id": res.session_id})

            duration_seconds = round(max(0.0, time.monotonic() - started_mono), 2)

            if cancel_ev.is_set():
                self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
                finalized = True
                updated = self.db.get_ask_thread(thread_id, include_messages=True)
                self.db.emit(
                    "ask.done",
                    {
                        "thread_id": thread_id,
                        "status": "stopped",
                        "error": "",
                        "message": None,
                        "thread": updated,
                        "started_at": started_at,
                        "duration_seconds": duration_seconds,
                    },
                    project_id=project_id,
                    persist=False,
                )
                return

            if res.ok:
                answer = redact_secrets((res.text or "").strip()) or "No answer returned."
                msg = self.db.add_ask_message(
                    thread_id,
                    "assistant",
                    answer,
                    tools=recorded_tools,
                    duration_seconds=duration_seconds,
                    input_tokens=total_usage.input_tokens,
                    output_tokens=total_usage.output_tokens,
                    cache_read_tokens=total_usage.cache_read_tokens,
                    thinking_tokens=total_usage.thinking_tokens,
                    cost_usd=total_usage.cost_usd,
                )
                self.db.update_ask_thread(thread_id, {"status": "done", "error": ""})
                finalized = True
                updated = self.db.get_ask_thread(thread_id, include_messages=True)
                self.db.emit(
                    "ask.done",
                    {
                        "thread_id": thread_id,
                        "status": "done",
                        "error": "",
                        "message": msg,
                        "thread": updated,
                        "started_at": started_at,
                        "duration_seconds": duration_seconds,
                    },
                    project_id=project_id,
                    persist=False,
                )
            else:
                err = _format_friendly_ask_error(
                    res.error or f"Backend `{backend_id}` failed",
                    recovery_attempts=recovery_attempts,
                )
                self.db.update_ask_thread(thread_id, {"status": "error", "error": err})
                finalized = True
                updated = self.db.get_ask_thread(thread_id, include_messages=True)
                self.db.emit(
                    "ask.done",
                    {
                        "thread_id": thread_id,
                        "status": "error",
                        "error": err,
                        "message": None,
                        "thread": updated,
                        "started_at": started_at,
                        "duration_seconds": duration_seconds,
                    },
                    project_id=project_id,
                    persist=False,
                )
        except Exception as exc:
            if self._shutting_down.is_set() or not self._is_current_ask_gen(thread_id, turn_gen):
                return
            err = _format_friendly_ask_error(str(exc))
            if self.db.get_ask_thread(thread_id, include_messages=False):
                self.db.update_ask_thread(thread_id, {"status": "error", "error": err})
                finalized = True
            self.db.emit(
                "ask.done",
                {
                    "thread_id": thread_id,
                    "status": "error",
                    "error": err,
                    "message": None,
                    "started_at": started_at,
                    "duration_seconds": round(max(0.0, time.monotonic() - started_mono), 2),
                },
                project_id=project_id,
                persist=False,
            )
        finally:
            should_mark_stopped = False
            with self._ask_lock:
                if self._ask_cancels.get(thread_id) is cancel_ev:
                    self._ask_active.discard(thread_id)
                    self._ask_cancels.pop(thread_id, None)
                    self._ask_procs.pop(thread_id, None)
                    if not finalized and not self._shutting_down.is_set() and self._ask_gen.get(thread_id) == turn_gen:
                        should_mark_stopped = True
            if should_mark_stopped:
                try:
                    cur_t = self.db.get_ask_thread(thread_id, include_messages=False)
                    if cur_t and cur_t.get("status") == "running":
                        self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
                        updated = self.db.get_ask_thread(thread_id, include_messages=True)
                        self.db.emit(
                            "ask.done",
                            {
                                "thread_id": thread_id,
                                "status": "stopped",
                                "error": "",
                                "message": None,
                                "thread": updated,
                                "started_at": started_at,
                                "duration_seconds": round(max(0.0, time.monotonic() - started_mono), 2),
                            },
                            project_id=project_id or (cur_t.get("project_id") or ""),
                            persist=False,
                        )
                except Exception:
                    pass
