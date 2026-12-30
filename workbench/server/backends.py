"""Model-agnostic coding agent backends: agy (Antigravity CLI), claude, codex."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .api_helpers import _is_forbidden_ephemeral_env_key
from .proc_stream import (
    _DescendantSnapshot,
    _inspect_descendant_activity,
    _is_watchdog_termination,
    _kill_process_tree,
    _parse_ps_time,
    _pid_is_alive,
    _spawn_and_stream,
)


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    thinking_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class TurnResult:
    ok: bool
    session_id: str = ""
    text: str = ""
    structured: dict[str, Any] | None = None
    error: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    duration_seconds: float = 0.0
    exit_code: int = 0


StreamCallback = Callable[[dict[str, Any]], None]


def _truncate_head_tail(text: str, limit: int = 4000) -> str:
    """Truncate long tool output while preserving BOTH head and tail (so exit-code footers survive)."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    sep = "\n... [truncated] ...\n"
    if limit <= len(sep):
        return text[-limit:]
    avail = limit - len(sep)
    head_len = avail // 2
    tail_len = avail - head_len
    tail = text[-tail_len:] if tail_len > 0 else ""
    return text[:head_len] + sep + tail


def find_binary(name: str, extra_dirs: list[str] | None = None) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    home = Path.home()
    candidates = [
        home / ".local" / "bin" / name,
        Path("/etc/profiles/per-user") / os.environ.get("USER", "anis") / "bin" / name,
        Path("/run/current-system/sw/bin") / name,
        Path("/opt/homebrew/bin") / name,
        Path("/usr/local/bin") / name,
    ]
    for d in extra_dirs or []:
        candidates.insert(0, Path(d) / name)
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local" / "bin")
    path_parts = env.get("PATH", "").split(os.pathsep)
    if local_bin not in path_parts:
        env["PATH"] = local_bin + os.pathsep + env.get("PATH", "")
    # Never inherit legacy Claude lifecycle-guard/account-proxy env vars.
    always_drop = (
        "CLAUDE_ACCOUNT_ANSWER",
        "CLAUDE_ACCOUNT_HOST_SETTINGS",
        "CLAUDE_CACHE_PROXY",
        "ANTHROPIC_BASE_URL",
        "CLAUDECODE",
    )
    for drop in always_drop:
        env.pop(drop, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra:
        safe_extra = {k: v for k, v in extra.items() if not _is_forbidden_ephemeral_env_key(k)}
        env.update(safe_extra)
    # Defense in depth: re-strip always-forbidden vars and preserve safe git non-interactive default.
    for drop in always_drop:
        env.pop(drop, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


class AgentBackend:
    """Common interface implemented by every model-agnostic CLI backend."""

    id: str = "base"
    label: str = "Base"

    def binary(self) -> str | None:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        raise NotImplementedError

    def list_models(self) -> list[dict[str, str]]:
        raise NotImplementedError

    def default_model(self) -> str:
        models = self.list_models()
        return str(models[0].get("id") or "") if models else ""

    def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        session_id: str = "",
        model: str = "",
        effort: str = "",
        json_schema: dict[str, Any] | None = None,
        read_only: bool = False,
        timeout_seconds: int = 1800,
        idle_timeout_seconds: int = 300,
        tool_idle_timeout_seconds: int = 720,
        active_tool_idle_timeout_seconds: int = 1500,
        on_event: StreamCallback | None = None,
        cancel_event: threading.Event | None = None,
        proc_holder: dict[str, Any] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> TurnResult:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 1. Antigravity CLI (`agy`) — Primary Default Backend
# ---------------------------------------------------------------------------

DEFAULT_AGY_MODELS: list[dict[str, str]] = [
    {"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"},
    {"id": "gemini-4-neon-xhigh", "label": "Gemini Neon (XHigh)"},
    {"id": "gemini-4-neon-medium", "label": "Gemini Neon (Medium)"},
    {"id": "gemini-4-neon-low", "label": "Gemini Neon (Low)"},
    {"id": "gemini-4-carbon-high", "label": "Gemini Carbon (High)"},
    {"id": "gemini-4-carbon-medium", "label": "Gemini Carbon (Medium)"},
    {"id": "gemini-4-carbon-low", "label": "Gemini Carbon (Low)"},
    {"id": "gemini-helium-high", "label": "Gemini Helium (High)"},
    {"id": "gemini-4-hydrogen-medium", "label": "Gemini Hydrogen (Medium)"},
    {"id": "gemini-pro-orchestrator-neon", "label": "Orchestrator (Neon)"},
    {"id": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)"},
]

_AGY_EFFORT_RANK: dict[str, int] = {
    "none": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "xhigh": 4,
    "max": 5,
}
_AGY_EFFORT_SUFFIX_RE = re.compile(r"^(.+)-(low|medium|high|xhigh)$")


class AgyBackend(AgentBackend):
    id = "agy"
    label = "Antigravity CLI (agy)"

    def __init__(self) -> None:
        self._models_cache: tuple[float, list[dict[str, str]]] | None = None
        self._api_key: str = ""
        self._login_lock = threading.Lock()
        self._login_proc: subprocess.Popen[str] | None = None
        self._login_timer: threading.Timer | None = None
        self._login_timeout_seconds: float = 300.0
        self._login_url: str = ""
        self._login_output: list[str] = []
        self._on_auth_change: Callable[[], None] | None = None

    def _cleanup_login_proc_locked(self, proc: subprocess.Popen[str] | None = None) -> None:
        target = proc if proc is not None else self._login_proc
        timer = self._login_timer
        if timer is not None and (proc is None or target is self._login_proc):
            timer.cancel()
            self._login_timer = None
        if target is not None:
            if target.poll() is None:
                _kill_process_tree(target, grace_seconds=1.0)
            for pipe in (target.stdin, target.stdout, target.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
            try:
                target.wait(timeout=1.0)
            except Exception:
                pass
            if self._login_proc is target:
                self._login_proc = None
                self._login_url = ""

    def cleanup_login_proc(self) -> None:
        with self._login_lock:
            self._cleanup_login_proc_locked()

    def _notify_auth_change(self) -> None:
        cb = self._on_auth_change
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _env(self, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        merged: dict[str, str] = {}
        if self._api_key:
            merged["GEMINI_API_KEY"] = self._api_key
        if extra_env:
            merged.update(extra_env)
        return _clean_env(merged or None)

    def default_model(self) -> str:
        cfg = self._read_agy_settings()
        for key in ("model", "defaultModel", "selectedModel"):
            val = str(cfg.get(key) or "").strip()
            if val:
                return val
        return DEFAULT_AGY_MODELS[0]["id"]

    def _resolve_model_and_effort(self, model: str, effort: str) -> tuple[str, str]:
        """Resolve `(model, effort)` flags cleanly without `agy` model/effort conflicts.

        When a caller requests a lower explicit effort (`low` or `medium`) and `model` ends in a
        higher effort suffix (e.g. `gemini-4-neon-high` or `gemini-4-neon-xhigh`), rewrite the
        model variant cleanly so lightweight internal turns genuinely run at lower effort/cost.
        """
        clean_model = (model or "").strip()
        req_effort = (effort or "").strip().lower()
        if not clean_model:
            return "", req_effort

        match = _AGY_EFFORT_SUFFIX_RE.match(clean_model)
        if not match:
            return clean_model, req_effort

        base, model_effort = match.group(1), match.group(2)
        if not req_effort or req_effort == model_effort:
            return clean_model, ""

        req_rank = _AGY_EFFORT_RANK.get(req_effort)
        model_rank = _AGY_EFFORT_RANK.get(model_effort)
        if req_rank is None or model_rank is None:
            return clean_model, ""

        # Never silently upgrade a user's explicit lower-effort model choice (e.g. -medium + default_effort=high).
        if req_rank >= model_rank:
            return clean_model, ""

        # Downgrade to the requested lower effort variant ONLY when it exists in known models;
        # never fabricate nonexistent model IDs.
        candidate = f"{base}-{req_effort}"
        known_ids = {m["id"] for m in (self._models_cache[1] if self._models_cache else DEFAULT_AGY_MODELS)}
        if req_effort in ("low", "medium"):
            if candidate in known_ids:
                return candidate, ""
            if req_effort == "low" and f"{base}-medium" in known_ids:
                return f"{base}-medium", ""
        elif candidate in known_ids:
            return candidate, ""
        if base in known_ids:
            return base, req_effort
        return clean_model, ""

    def binary(self) -> str | None:
        return find_binary("agy")

    def _settings_path(self) -> Path:
        return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"

    def _read_agy_settings(self) -> dict[str, Any]:
        p = self._settings_path()
        if not p.is_file():
            return {}
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}

    def status(self) -> dict[str, Any]:
        bin_path = self.binary()
        if not bin_path:
            return {
                "id": self.id,
                "label": self.label,
                "installed": False,
                "authenticated": False,
                "version": "",
                "auth_detail": "agy binary not found",
                "binary": "",
                "models": DEFAULT_AGY_MODELS,
            }

        version = ""
        try:
            v = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=5, env=self._env())
            version = (v.stdout or v.stderr).strip().splitlines()[-1] if (v.stdout or v.stderr).strip() else ""
        except Exception:
            pass

        agy_cfg = self._read_agy_settings()
        has_api_key = bool(self._api_key) or (
            agy_cfg.get("modelProvider") == "gemini" and bool(os.environ.get("GEMINI_API_KEY"))
        )
        authenticated = has_api_key
        auth_detail = "Authenticated via GEMINI_API_KEY" if has_api_key else ""

        if not authenticated:
            try:
                r = subprocess.run([bin_path, "login", "--status"], capture_output=True, text=True, timeout=8, env=self._env())
                authenticated = r.returncode == 0
                auth_detail = (r.stdout or r.stderr).strip()
            except Exception as exc:
                auth_detail = str(exc)

        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": authenticated,
            "version": version,
            "auth_detail": auth_detail,
            "binary": bin_path,
            "login_pending_url": self._login_url if (self._login_proc and self._login_proc.poll() is None) else "",
            "models": self.list_models() if authenticated else DEFAULT_AGY_MODELS,
        }

    def list_models(self) -> list[dict[str, str]]:
        now = time.monotonic()
        if self._models_cache and now - self._models_cache[0] < 300:
            return self._models_cache[1]
        bin_path = self.binary()
        if not bin_path:
            return DEFAULT_AGY_MODELS
        try:
            r = subprocess.run([bin_path, "models"], capture_output=True, text=True, timeout=10, env=self._env())
            if r.returncode == 0 and r.stdout.strip():
                parsed: list[dict[str, str]] = []
                for line in r.stdout.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or line.startswith("Available"):
                        continue
                    parts = re.split(r"\s{2,}", line, maxsplit=1)
                    if len(parts) == 2 and re.match(r"^[a-z0-9._-]+$", parts[0]):
                        parsed.append({"id": parts[0], "label": parts[1].strip()})
                if parsed:
                    self._models_cache = (now, parsed)
                    return parsed
        except Exception:
            pass
        return DEFAULT_AGY_MODELS

    def start_oauth_login(self) -> dict[str, Any]:
        """Start `agy login --no-browser` and return the sign-in URL for the user."""
        bin_path = self.binary()
        if not bin_path:
            return {"ok": False, "error": "agy CLI not installed"}
        with self._login_lock:
            self._cleanup_login_proc_locked()
            self._login_url = ""
            self._login_output = []
            proc = subprocess.Popen(
                [bin_path, "login", "--no-browser"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=self._env(),
                start_new_session=True,
            )
            self._login_proc = proc

            found_event = threading.Event()

            def _reader() -> None:
                try:
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        self._login_output.append(line.rstrip())
                        m = re.search(r"(https://[^\s]+)", line)
                        if m and not self._login_url:
                            self._login_url = m.group(1)
                            found_event.set()
                except Exception:
                    pass
                finally:
                    found_event.set()

            def _expire_abandoned() -> None:
                with self._login_lock:
                    if self._login_proc is proc:
                        self._cleanup_login_proc_locked(proc)

            timer = threading.Timer(max(1.0, float(self._login_timeout_seconds)), _expire_abandoned)
            timer.daemon = True
            timer.start()
            self._login_timer = timer

            threading.Thread(target=_reader, daemon=True).start()
            found_event.wait(timeout=8.0)
            url = self._login_url
            out_tail = "\n".join(self._login_output[-15:])
            if not url:
                self._cleanup_login_proc_locked(proc)
            self._notify_auth_change()
            return {
                "ok": bool(url),
                "url": url,
                "output": out_tail,
            }

    def submit_oauth_code(self, code: str) -> dict[str, Any]:
        """Send pasted authorization code to the pending `agy login --no-browser` process."""
        with self._login_lock:
            proc = self._login_proc
            if not proc or proc.poll() is not None or not proc.stdin:
                self._cleanup_login_proc_locked(proc)
                return {"ok": False, "error": "No active agy login session. Click 'Start Sign-In' first."}
            try:
                proc.stdin.write(code.strip() + "\n")
                proc.stdin.flush()
                proc.wait(timeout=15)
            except Exception as exc:
                self._cleanup_login_proc_locked(proc)
                self._notify_auth_change()
                return {"ok": False, "error": str(exc), "output": "\n".join(self._login_output[-15:])}
            rc = proc.returncode
            ok = rc == 0
            out_tail = "\n".join(self._login_output[-20:])
            self._cleanup_login_proc_locked(proc)
            self._models_cache = None
            self._notify_auth_change()
            return {
                "ok": ok,
                "exit_code": rc,
                "output": out_tail,
            }

    def configure_api_key(self, api_key: str) -> dict[str, Any]:
        """Configure RAM-only GEMINI_API_KEY mode without mutating persistent settings.json."""
        cleaned = api_key.strip()
        self._api_key = cleaned
        self._models_cache = None
        self._notify_auth_change()
        return {"ok": True}

    def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        session_id: str = "",
        model: str = "",
        effort: str = "",
        json_schema: dict[str, Any] | None = None,
        read_only: bool = False,
        timeout_seconds: int = 1800,
        idle_timeout_seconds: int = 300,
        tool_idle_timeout_seconds: int = 720,
        active_tool_idle_timeout_seconds: int = 1500,
        on_event: StreamCallback | None = None,
        cancel_event: threading.Event | None = None,
        proc_holder: dict[str, Any] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> TurnResult:
        bin_path = self.binary()
        if not bin_path:
            return TurnResult(ok=False, error="Antigravity CLI (agy) is not installed")

        eff_model, eff_flag = self._resolve_model_and_effort(model, effort)
        cmd = [
            bin_path,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
        ]
        if eff_model:
            cmd += ["--model", eff_model]
        if eff_flag:
            cmd += ["--effort", eff_flag]
        if session_id:
            cmd += ["--conversation", session_id]
        if read_only:
            cmd += ["--mode", "plan"]
        if self._api_key:
            cmd += ["--settings", json.dumps({"modelProvider": "gemini"}, separators=(",", ":"))]

        stdin_payload = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"

        res_session_id = session_id
        res_text_parts: list[str] = []
        final_result: dict[str, Any] | None = None
        active_tools: set[str] = set()
        terminal_tool_states = {"DONE", "COMPLETED", "ERROR", "FAILED", "CANCELLED", "CANCELED", "FINISHED", "SUCCESS"}

        def _handle_line(line: str) -> None:
            nonlocal res_session_id, final_result
            try:
                ev = json.loads(line)
            except Exception:
                return
            if not isinstance(ev, dict):
                return
            kind = ev.get("event")
            if kind == "init":
                cid = ev.get("conversation_id") or ""
                if cid:
                    res_session_id = str(cid)
                init_obj = ev.get("init")
                if not isinstance(init_obj, dict):
                    init_obj = {}
                init_model = str(init_obj.get("model") or ev.get("model") or "").strip()
                if on_event:
                    init_ev: dict[str, Any] = {"type": "init", "session_id": res_session_id, "init": init_obj}
                    if init_model:
                        init_ev["model"] = init_model
                    on_event(init_ev)
            elif kind == "step_update":
                su = ev.get("step_update")
                if not isinstance(su, dict):
                    return
                if su.get("conversation_id"):
                    res_session_id = str(su["conversation_id"])
                stype = su.get("step_type", "")
                if stype == "agent_response":
                    delta = su.get("text_delta") or ""
                    if delta:
                        res_text_parts.append(str(delta))
                        if on_event:
                            on_event({"type": "text_delta", "delta": str(delta), "state": su.get("state", "")})
                elif stype == "tool":
                    tinfo = su.get("tool_info")
                    if not isinstance(tinfo, dict):
                        tinfo = {}
                    tool_key = (
                        str(su.get("step_index"))
                        if su.get("step_index") is not None
                        else str(su.get("tool_name") or tinfo.get("name", "tool"))
                    )
                    state_up = str(su.get("state") or "").upper()
                    if state_up in terminal_tool_states:
                        active_tools.discard(tool_key)
                    else:
                        active_tools.add(tool_key)
                    if on_event:
                        tool_ev: dict[str, Any] = {
                            "type": "tool",
                            "state": su.get("state", ""),
                            "name": su.get("tool_name") or tinfo.get("name", "tool"),
                            "parameters": tinfo.get("parameters") if isinstance(tinfo.get("parameters"), dict) else {},
                            "output": _truncate_head_tail(str(tinfo.get("output", "")), 4000),
                            "error": tinfo.get("error"),
                        }
                        raw_dur = su.get("duration_seconds")
                        if (
                            isinstance(raw_dur, (int, float))
                            and not isinstance(raw_dur, bool)
                            and math.isfinite(raw_dur)
                            and raw_dur >= 0
                        ):
                            tool_ev["duration_seconds"] = raw_dur
                        raw_ec = tinfo.get("exit_code")
                        if raw_ec is None:
                            raw_ec = tinfo.get("exitCode")
                        if raw_ec is not None:
                            tool_ev["exit_code"] = raw_ec
                        on_event(tool_ev)
                elif su.get("subagent_info"):
                    sub_key = f"sub:{su.get('step_index', 'subagent')}"
                    state_up = str(su.get("state") or "").upper()
                    if state_up in terminal_tool_states:
                        active_tools.discard(sub_key)
                    else:
                        active_tools.add(sub_key)
                    if on_event:
                        on_event({"type": "subagent", "state": su.get("state", ""), "info": su["subagent_info"]})
            elif kind == "result":
                active_tools.clear()
                res_obj = ev.get("result")
                final_result = res_obj if isinstance(res_obj, dict) else {}
                if final_result.get("conversation_id"):
                    res_session_id = str(final_result["conversation_id"])

        schema_tmp: Path | None = None
        try:
            if json_schema is not None:
                fd, name = tempfile.mkstemp(prefix="wb-schema-", suffix=".json")
                schema_tmp = Path(name)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(json.dumps(json_schema))
                except Exception:
                    raise
                cmd += ["--json-schema", str(schema_tmp)]
            rc, stderr_text, dur = _spawn_and_stream(
                cmd,
                cwd=cwd,
                env=self._env(extra_env),
                timeout_seconds=timeout_seconds,
                on_line=_handle_line,
                cancel_event=cancel_event,
                proc_holder=proc_holder,
                stdin_text=stdin_payload,
                idle_timeout_seconds=idle_timeout_seconds,
                tool_idle_timeout_seconds=tool_idle_timeout_seconds,
                active_tool_idle_timeout_seconds=active_tool_idle_timeout_seconds,
                is_tool_active=lambda: bool(active_tools),
            )
        finally:
            if schema_tmp:
                try:
                    schema_tmp.unlink(missing_ok=True)
                except Exception:
                    pass

        usage = TokenUsage()
        structured = None
        text = "".join(res_text_parts).strip()
        watchdog_kill = _is_watchdog_termination(rc, stderr_text)
        error = stderr_text if watchdog_kill else ""
        ok = (rc == 0) and not watchdog_kill

        if final_result:
            if final_result.get("response"):
                text = str(final_result["response"]).strip()
            if isinstance(final_result.get("structured_output"), dict):
                structured = final_result["structured_output"]
            u = final_result.get("usage")
            if not isinstance(u, dict):
                u = {}
            usage = TokenUsage(
                input_tokens=int(u.get("input_tokens") or 0),
                output_tokens=int(u.get("output_tokens") or 0),
                cache_read_tokens=int(u.get("cache_read_tokens") or 0),
                thinking_tokens=int(u.get("thinking_tokens") or 0),
            )
            st = str(final_result.get("status") or "")
            if not watchdog_kill and st and st != "SUCCESS":
                ok = False
                error = str(final_result.get("error") or f"agy status: {st}")

        if not ok and not error:
            error = stderr_text or f"agy exited with code {rc}"

        if structured is None and json_schema is not None and text:
            structured = _extract_json_object(text)

        return TurnResult(
            ok=ok,
            session_id=res_session_id,
            text=text,
            structured=structured,
            error=error,
            usage=usage,
            duration_seconds=dur,
            exit_code=rc,
        )


# ---------------------------------------------------------------------------
# 2. Claude Code CLI (`claude`) — Clean Optional Backend (zero legacy hooks)
# ---------------------------------------------------------------------------

DEFAULT_CLAUDE_MODELS: list[dict[str, str]] = [
    {"id": "sonnet", "label": "Claude Sonnet"},
    {"id": "opus", "label": "Claude Opus"},
    {"id": "haiku", "label": "Claude Haiku"},
]


class ClaudeBackend(AgentBackend):
    id = "claude"
    label = "Claude Code CLI (claude)"

    def binary(self) -> str | None:
        return find_binary("claude")

    def status(self) -> dict[str, Any]:
        bin_path = self.binary()
        if not bin_path:
            return {
                "id": self.id,
                "label": self.label,
                "installed": False,
                "authenticated": False,
                "version": "",
                "auth_detail": "claude binary not found",
                "binary": "",
                "models": DEFAULT_CLAUDE_MODELS,
            }
        version = ""
        try:
            r = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=5, env=_clean_env())
            version = (r.stdout or r.stderr).strip()
        except Exception:
            pass
        auth_ok = True
        auth_detail = "Installed"
        try:
            r = subprocess.run([bin_path, "auth", "status", "--json"], capture_output=True, text=True, timeout=8, env=_clean_env())
            if r.returncode == 0 and r.stdout.strip():
                info = json.loads(r.stdout)
                auth_ok = bool(info.get("loggedIn", info.get("authenticated", True)))
                auth_detail = info.get("email") or info.get("authMethod") or ("Signed in" if auth_ok else "Signed out")
            else:
                auth_ok = False
                auth_detail = (r.stderr or r.stdout).strip()[:160]
        except Exception:
            pass
        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": auth_ok,
            "version": version,
            "auth_detail": auth_detail,
            "binary": bin_path,
            "models": DEFAULT_CLAUDE_MODELS,
        }

    def list_models(self) -> list[dict[str, str]]:
        return DEFAULT_CLAUDE_MODELS

    def default_model(self) -> str:
        return DEFAULT_CLAUDE_MODELS[0]["id"]

    def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        session_id: str = "",
        model: str = "",
        effort: str = "",
        json_schema: dict[str, Any] | None = None,
        read_only: bool = False,
        timeout_seconds: int = 1800,
        idle_timeout_seconds: int = 300,
        tool_idle_timeout_seconds: int = 720,
        active_tool_idle_timeout_seconds: int = 1500,
        on_event: StreamCallback | None = None,
        cancel_event: threading.Event | None = None,
        proc_holder: dict[str, Any] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> TurnResult:
        bin_path = self.binary()
        if not bin_path:
            return TurnResult(ok=False, error="Claude CLI is not installed")

        # Clean invocation without legacy lifecycle_guard hooks or artificial tool
        # restrictions: even when read_only=True (Quick Ask / planning), match `agy`
        # so Claude can run shell commands, ad hoc scripts, and live DB/API queries
        # while following prompt-level non-destructive safety rules.
        cmd = [
            bin_path,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--dangerously-skip-permissions",
            "--setting-sources",
            "user",
            "--settings",
            json.dumps({"disableAllHooks": True}, separators=(",", ":")),
        ]
        if model:
            cmd += ["--model", model]
        clean_effort = (effort or "").strip().lower()
        if clean_effort and clean_effort != "none":
            cmd += ["--effort", clean_effort]
        if session_id:
            cmd += ["--resume", session_id]
        if json_schema is not None:
            cmd += ["--json-schema", json.dumps(json_schema)]

        res_session_id = session_id
        text_parts: list[str] = []
        final_result: dict[str, Any] | None = None
        active_tools: set[str] = set()
        pending_tools: dict[str, dict[str, Any]] = {}

        def _extract_tool_result_text(content: Any) -> str:
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                parts: list[str] = []
                for item in content:
                    if isinstance(item, dict):
                        txt = item.get("text")
                        if txt is not None:
                            parts.append(str(txt))
                    elif isinstance(item, str):
                        parts.append(item)
                return "\n".join(parts)
            return str(content) if content is not None else ""

        def _handle_line(line: str) -> None:
            nonlocal res_session_id, final_result
            try:
                ev = json.loads(line)
            except Exception:
                return
            if not isinstance(ev, dict):
                return
            etype = ev.get("type")
            if ev.get("session_id"):
                res_session_id = str(ev["session_id"])
            if etype == "system" and ev.get("subtype") == "init":
                if on_event:
                    init_ev: dict[str, Any] = {"type": "init", "session_id": res_session_id}
                    init_model = str(ev.get("model") or "").strip()
                    if init_model:
                        init_ev["model"] = init_model
                    on_event(init_ev)
            elif etype == "assistant":
                msg = ev.get("message")
                if not isinstance(msg, dict):
                    return
                content = msg.get("content")
                if not isinstance(content, list):
                    return
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "text":
                        t = block.get("text") or ""
                        if t:
                            text_parts.append(str(t))
                            if on_event:
                                on_event({"type": "text_delta", "delta": str(t), "state": "DONE"})
                    elif btype == "tool_use":
                        tool_key = str(block.get("id") or block.get("name") or "tool")
                        tname = str(block.get("name") or "tool")
                        tparams = block.get("input") if isinstance(block.get("input"), dict) else {}
                        active_tools.add(tool_key)
                        pending_tools[tool_key] = {
                            "name": tname,
                            "parameters": tparams,
                            "started_at": time.monotonic(),
                        }
                        if on_event:
                            on_event(
                                {
                                    "type": "tool",
                                    "state": "ACTIVE",
                                    "name": tname,
                                    "parameters": tparams,
                                    "output": "",
                                }
                            )
            elif etype == "user":
                msg = ev.get("message")
                if not isinstance(msg, dict):
                    return
                content = msg.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            tid = str(block.get("tool_use_id") or "")
                            if tid:
                                active_tools.discard(tid)
                                meta = pending_tools.pop(tid, None)
                            else:
                                active_tools.clear()
                                meta = pending_tools.pop(next(iter(pending_tools)), None) if pending_tools else None
                            out_text = _extract_tool_result_text(block.get("content"))
                            is_err = bool(block.get("is_error"))
                            dur_s = (
                                round(max(0.0, time.monotonic() - float(meta["started_at"])), 2)
                                if meta and meta.get("started_at") is not None
                                else None
                            )
                            if on_event:
                                tool_ev = {
                                    "type": "tool",
                                    "state": "DONE",
                                    "name": (meta or {}).get("name", "tool"),
                                    "parameters": (meta or {}).get("parameters", {}),
                                    "output": _truncate_head_tail(out_text, 4000),
                                    "error": {"message": out_text[:500] or "Tool error"} if is_err else None,
                                    "is_error": is_err,
                                }
                                if dur_s is not None and math.isfinite(dur_s) and dur_s >= 0:
                                    tool_ev["duration_seconds"] = dur_s
                                on_event(tool_ev)
            elif etype == "result":
                active_tools.clear()
                final_result = ev

        rc, stderr_text, dur = _spawn_and_stream(
            cmd,
            cwd=cwd,
            env=_clean_env(extra_env),
            timeout_seconds=timeout_seconds,
            on_line=_handle_line,
            cancel_event=cancel_event,
            proc_holder=proc_holder,
            stdin_text=prompt,
            idle_timeout_seconds=idle_timeout_seconds,
            tool_idle_timeout_seconds=tool_idle_timeout_seconds,
            active_tool_idle_timeout_seconds=active_tool_idle_timeout_seconds,
            is_tool_active=lambda: bool(active_tools),
        )

        usage = TokenUsage()
        structured = None
        text = "\n".join(text_parts).strip()
        watchdog_kill = _is_watchdog_termination(rc, stderr_text)
        error = stderr_text if watchdog_kill else ""
        ok = (rc == 0) and not watchdog_kill

        if final_result:
            if final_result.get("result"):
                text = str(final_result["result"]).strip()
            if isinstance(final_result.get("structured_output"), dict):
                structured = final_result["structured_output"]
            u = final_result.get("usage")
            if not isinstance(u, dict):
                u = {}
            usage = TokenUsage(
                input_tokens=int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0),
                output_tokens=int(u.get("output_tokens") or 0),
                cache_read_tokens=int(u.get("cache_read_input_tokens") or 0),
                cost_usd=float(final_result.get("total_cost_usd") or 0.0),
            )
            if not watchdog_kill and final_result.get("is_error"):
                ok = False
                error = str(final_result.get("result") or "Claude returned error")

        if not ok and not error:
            error = stderr_text or f"claude exited with code {rc}"
        if structured is None and json_schema is not None and text:
            structured = _extract_json_object(text)

        return TurnResult(
            ok=ok,
            session_id=res_session_id,
            text=text,
            structured=structured,
            error=error,
            usage=usage,
            duration_seconds=dur,
            exit_code=rc,
        )


# ---------------------------------------------------------------------------
# 3. OpenAI Codex CLI (`codex`) — Optional Backend
# ---------------------------------------------------------------------------

DEFAULT_CODEX_MODELS: list[dict[str, str]] = [
    {"id": "gpt-6.3-astra", "label": "GPT-6.3 Astra"},
    {"id": "gpt-5.4", "label": "GPT-5.4"},
    {"id": "o4-mini", "label": "o4-mini"},
]


class CodexBackend(AgentBackend):
    id = "codex"
    label = "Codex CLI (codex)"

    def binary(self) -> str | None:
        return find_binary("codex")

    def status(self) -> dict[str, Any]:
        bin_path = self.binary()
        if not bin_path:
            return {
                "id": self.id,
                "label": self.label,
                "installed": False,
                "authenticated": False,
                "version": "",
                "auth_detail": "codex binary not found",
                "binary": "",
                "models": DEFAULT_CODEX_MODELS,
            }
        version = ""
        try:
            r = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=5, env=_clean_env())
            version = (r.stdout or r.stderr).strip()
        except Exception:
            pass
        codex_auth = Path.home() / ".codex" / "auth.json"
        authed = codex_auth.is_file() or bool(os.environ.get("OPENAI_API_KEY"))
        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": authed,
            "version": version,
            "auth_detail": "Signed in (~/.codex/auth.json)" if codex_auth.is_file() else ("OPENAI_API_KEY" if authed else "Run `codex login`"),
            "binary": bin_path,
            "models": DEFAULT_CODEX_MODELS,
        }

    def list_models(self) -> list[dict[str, str]]:
        return DEFAULT_CODEX_MODELS

    def default_model(self) -> str:
        return DEFAULT_CODEX_MODELS[0]["id"]

    def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        session_id: str = "",
        model: str = "",
        effort: str = "",
        json_schema: dict[str, Any] | None = None,
        read_only: bool = False,
        timeout_seconds: int = 1800,
        idle_timeout_seconds: int = 300,
        tool_idle_timeout_seconds: int = 720,
        active_tool_idle_timeout_seconds: int = 1500,
        on_event: StreamCallback | None = None,
        cancel_event: threading.Event | None = None,
        proc_holder: dict[str, Any] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> TurnResult:
        bin_path = self.binary()
        if not bin_path:
            return TurnResult(ok=False, error="Codex CLI is not installed")

        schema_tmp: Path | None = None
        if session_id:
            cmd = [bin_path, "exec", "resume", session_id, "--json"]
        else:
            cmd = [bin_path, "exec", "--json", "-C", str(cwd)]
        # Always bypass OS sandbox & approval prompts (even when read_only=True) so
        # Quick Ask and planning match `agy`: models can run shell commands, ad hoc
        # scripts, and live network/DB queries while following prompt safety rules.
        cmd += ["--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check"]
        if model:
            cmd += ["-m", model]
        clean_effort = (effort or "").strip().lower()
        if clean_effort == "max":
            clean_effort = "xhigh"
        if clean_effort in ("minimal", "low", "medium", "high", "xhigh"):
            cmd += ["-c", f"model_reasoning_effort={clean_effort}"]

        res_session_id = session_id
        seen_msg_text: dict[str, str] = {}
        final_messages: dict[str, str] = {}
        anon_msg_idx = 0
        usage = TokenUsage()
        active_tools: set[str] = set()
        turn_failed = False
        turn_error = ""

        def _handle_line(line: str) -> None:
            nonlocal res_session_id, anon_msg_idx, turn_failed, turn_error
            try:
                ev = json.loads(line)
            except Exception:
                return
            if not isinstance(ev, dict):
                return
            etype = ev.get("type", "")
            if etype == "thread.started" and ev.get("thread_id"):
                res_session_id = str(ev["thread_id"])
                if on_event:
                    on_event({"type": "init", "session_id": res_session_id})
            elif etype == "error":
                turn_failed = True
                err_obj = ev.get("error")
                if isinstance(err_obj, dict):
                    msg = err_obj.get("message") or err_obj.get("detail") or ""
                else:
                    msg = ev.get("message") or err_obj or ""
                if msg:
                    turn_error = str(msg)
            elif etype == "turn.failed":
                active_tools.clear()
                turn_failed = True
                err_obj = ev.get("error")
                if isinstance(err_obj, dict):
                    msg = err_obj.get("message") or err_obj.get("detail") or ""
                else:
                    msg = err_obj or ev.get("message") or ""
                if msg:
                    turn_error = str(msg)
            elif etype in ("item.started", "item.completed", "item.updated"):
                item = ev.get("item")
                if not isinstance(item, dict):
                    return
                itype = item.get("type", "")
                if itype == "agent_message" and item.get("text") and etype in ("item.completed", "item.updated"):
                    raw_id = item.get("id")
                    item_key = str(raw_id) if raw_id else f"anon_{anon_msg_idx}"
                    full_text = str(item["text"])
                    prev_text = seen_msg_text.get(item_key, "")
                    if full_text.startswith(prev_text):
                        delta = full_text[len(prev_text) :]
                    elif full_text != prev_text:
                        delta = full_text
                    else:
                        delta = ""
                    seen_msg_text[item_key] = full_text
                    final_messages[item_key] = full_text
                    if delta and on_event:
                        on_event(
                            {
                                "type": "text_delta",
                                "delta": delta,
                                "state": "DONE" if etype == "item.completed" else "ACTIVE",
                            }
                        )
                    if etype == "item.completed" and not raw_id:
                        anon_msg_idx += 1
                elif itype in ("command_execution", "mcp_tool_call", "file_change"):
                    item_id = str(item.get("id") or itype)
                    if etype == "item.completed":
                        active_tools.discard(item_id)
                    else:
                        active_tools.add(item_id)
                    exit_code = item.get("exit_code")
                    item_status = str(item.get("status") or "").strip().lower()
                    tool_err = item.get("error")
                    if itype == "command_execution" and not tool_err:
                        if exit_code is not None and exit_code != 0:
                            tool_err = {"message": f"exit code {exit_code}", "exit_code": exit_code}
                        elif item_status == "failed":
                            tool_err = {"message": "command execution failed"}
                    if on_event:
                        tool_params: dict[str, Any] = {"command": item.get("command", ""), "changes": item.get("changes")}
                        for cwd_key in ("cwd", "workdir", "working_directory"):
                            cwd_val = item.get(cwd_key)
                            if cwd_val:
                                tool_params["cwd"] = str(cwd_val)
                                break
                        tool_ev: dict[str, Any] = {
                            "type": "tool",
                            "state": "DONE" if etype == "item.completed" else "ACTIVE",
                            "name": itype,
                            "parameters": tool_params,
                            "output": _truncate_head_tail(str(item.get("aggregated_output", "")), 4000),
                            "error": tool_err,
                        }
                        if exit_code is not None:
                            tool_ev["exit_code"] = exit_code
                        on_event(tool_ev)
            elif etype == "turn.completed":
                active_tools.clear()
                turn_failed = False
                turn_error = ""
                u = ev.get("usage")
                if isinstance(u, dict):
                    usage.input_tokens += int(u.get("input_tokens") or 0)
                    usage.output_tokens += int(u.get("output_tokens") or 0)
                    usage.cache_read_tokens += int(u.get("cached_input_tokens") or 0)

        try:
            if json_schema is not None:
                fd, name = tempfile.mkstemp(prefix="wb-codex-schema-", suffix=".json")
                schema_tmp = Path(name)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(json_schema))
                cmd += ["--output-schema", str(schema_tmp)]
            cmd.append("-")
            rc, stderr_text, dur = _spawn_and_stream(
                cmd,
                cwd=cwd,
                env=_clean_env(extra_env),
                timeout_seconds=timeout_seconds,
                on_line=_handle_line,
                cancel_event=cancel_event,
                proc_holder=proc_holder,
                stdin_text=prompt,
                idle_timeout_seconds=idle_timeout_seconds,
                tool_idle_timeout_seconds=tool_idle_timeout_seconds,
                active_tool_idle_timeout_seconds=active_tool_idle_timeout_seconds,
                is_tool_active=lambda: bool(active_tools),
            )
        finally:
            if schema_tmp:
                try:
                    schema_tmp.unlink(missing_ok=True)
                except Exception:
                    pass

        text = "\n".join(v for v in final_messages.values() if v).strip()
        structured = _extract_json_object(text) if (json_schema is not None and text) else None
        watchdog_kill = _is_watchdog_termination(rc, stderr_text)
        ok = (rc == 0) and not watchdog_kill and not turn_failed
        if watchdog_kill:
            error = stderr_text
        elif turn_failed:
            error = turn_error or stderr_text or "Codex turn failed"
        elif not ok:
            error = stderr_text or f"codex exited with code {rc}"
        else:
            error = ""
        return TurnResult(
            ok=ok,
            session_id=res_session_id,
            text=text,
            structured=structured,
            error=error,
            usage=usage,
            duration_seconds=dur,
            exit_code=rc,
        )


_FENCED_JSON_RE = re.compile(
    r"(?m)^[ \t]*```(?:json)?[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*\r?$",
    re.DOTALL,
)


def _last_top_level_json_dict(text: str) -> dict[str, Any] | None:
    """Scan `text` using JSONDecoder.raw_decode and return the last top-level JSON object."""
    if not text:
        return None
    decoder = json.JSONDecoder()
    last_obj: dict[str, Any] | None = None
    pos = 0
    n = len(text)
    while pos < n:
        idx = text.find("{", pos)
        if idx == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            pos = idx + 1
            continue
        if isinstance(obj, dict):
            last_obj = obj
        pos = max(end, idx + 1)
    return last_obj


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    fenced_blocks = [m.group(1) for m in _FENCED_JSON_RE.finditer(cleaned)]
    for block in reversed(fenced_blocks):
        found = _last_top_level_json_dict(block)
        if found is not None:
            return found
    return _last_top_level_json_dict(cleaned)


class BackendRegistry:
    def __init__(self, *, status_ttl_seconds: float = 60.0) -> None:
        self.agy = AgyBackend()
        self.claude = ClaudeBackend()
        self.codex = CodexBackend()
        self._map: dict[str, AgentBackend] = {
            "agy": self.agy,
            "claude": self.claude,
            "codex": self.codex,
        }
        self._status_ttl = float(status_ttl_seconds)
        self._status_lock = threading.Lock()
        self._status_gen: int = 0
        self._status_cache: tuple[float, tuple[int, ...], list[dict[str, Any]]] | None = None
        self._status_inflight: tuple[int, tuple[int, ...], threading.Event] | None = None
        self.agy._on_auth_change = self.invalidate_status_cache

    def get(self, backend_id: str) -> AgentBackend:
        return self._map.get(backend_id, self.agy)

    def invalidate_status_cache(self) -> None:
        with self._status_lock:
            self._status_gen += 1
            self._status_cache = None

    def all_statuses(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        backends_list = list(self._map.values())
        identities = tuple(id(b) for b in backends_list)
        waited_once = False
        while True:
            now = time.monotonic()
            wait_ev: threading.Event | None = None
            my_ev: threading.Event | None = None
            captured_gen = 0
            prior_ts: float | None = None
            with self._status_lock:
                cached = self._status_cache
                if (
                    not force_refresh
                    and cached is not None
                    and cached[1] == identities
                    and (now - cached[0]) < self._status_ttl
                ):
                    return [dict(item) for item in cached[2]]
                prior_ts = cached[0] if cached is not None else None
                captured_gen = self._status_gen
                inflight = self._status_inflight
                if (
                    not waited_once
                    and inflight is not None
                    and inflight[0] == captured_gen
                    and inflight[1] == identities
                ):
                    wait_ev = inflight[2]
                else:
                    my_ev = threading.Event()
                    self._status_inflight = (captured_gen, identities, my_ev)

            if wait_ev is not None:
                signaled = wait_ev.wait(timeout=30.0)
                waited_once = True
                with self._status_lock:
                    cached = self._status_cache
                    if (
                        cached is not None
                        and cached[1] == identities
                        and self._status_gen == captured_gen
                        and cached[0] != prior_ts
                    ):
                        return [dict(item) for item in cached[2]]
                if not signaled:
                    with ThreadPoolExecutor(max_workers=max(1, len(backends_list)), thread_name_prefix="wb-bstat") as ex:
                        return [dict(item) for item in ex.map(lambda b: b.status(), backends_list)]
                continue

            assert my_ev is not None
            try:
                with ThreadPoolExecutor(max_workers=max(1, len(backends_list)), thread_name_prefix="wb-bstat") as ex:
                    statuses = list(ex.map(lambda b: b.status(), backends_list))
                with self._status_lock:
                    if self._status_gen == captured_gen:
                        self._status_cache = (time.monotonic(), identities, statuses)
                return [dict(item) for item in statuses]
            finally:
                with self._status_lock:
                    if self._status_inflight is not None and self._status_inflight[2] is my_ev:
                        self._status_inflight = None
                my_ev.set()
