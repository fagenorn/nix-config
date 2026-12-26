"""Model-agnostic coding agent backends: agy (Antigravity CLI), claude, codex."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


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
    for drop in (
        "CLAUDE_ACCOUNT_ANSWER",
        "CLAUDE_ACCOUNT_HOST_SETTINGS",
        "CLAUDE_CACHE_PROXY",
        "ANTHROPIC_BASE_URL",
        "CLAUDECODE",
    ):
        env.pop(drop, None)
    if extra:
        env.update(extra)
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


@dataclass(frozen=True)
class _DescendantSnapshot:
    pids: frozenset[int]
    cpu_seconds: float
    has_active_state: bool


def _parse_ps_time(raw: str) -> float:
    """Parse BSD/POSIX `ps` CPU time (`MM:SS.cc`, `HH:MM:SS`, `D-HH:MM:SS`) into seconds."""
    text = (raw or "").strip()
    if not text:
        return 0.0
    days = 0
    if "-" in text:
        d_part, text = text.split("-", 1)
        try:
            days = int(d_part)
        except ValueError:
            return 0.0
    parts = text.split(":")
    try:
        if len(parts) == 2:
            return days * 86400.0 + int(parts[0]) * 60.0 + float(parts[1])
        if len(parts) == 3:
            return days * 86400.0 + int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
        return float(text)
    except ValueError:
        return 0.0


def _inspect_descendant_activity(root_pid: int) -> _DescendantSnapshot | None:
    """Return a lightweight snapshot of live descendant processes under `root_pid` (by PGID or PPID)."""
    try:
        r = subprocess.run(
            ["ps", "-ax", "-o", "pid=,ppid=,pgid=,stat=,time="],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except Exception:
        return None
    if r.returncode != 0:
        return None

    rows: list[tuple[int, int, int, str, float]] = []
    children_by_ppid: dict[int, list[int]] = {}
    by_pid: dict[int, tuple[int, int, str, float]] = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            pgid = int(parts[2])
        except ValueError:
            continue
        stat = parts[3]
        cpu = _parse_ps_time(parts[4])
        rows.append((pid, ppid, pgid, stat, cpu))
        children_by_ppid.setdefault(ppid, []).append(pid)
        by_pid[pid] = (ppid, pgid, stat, cpu)

    # Walk both the process group (pgid == root_pid) and the PPID tree rooted at root_pid.
    seen: set[int] = {root_pid}
    queue: list[int] = [root_pid]
    for pid, _ppid, pgid, _stat, _cpu in rows:
        if pgid == root_pid and pid not in seen:
            seen.add(pid)
            queue.append(pid)
    while queue:
        cur = queue.pop()
        for child in children_by_ppid.get(cur, ()):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    seen.discard(root_pid)

    live_pids: set[int] = set()
    total_cpu = 0.0
    has_active = False
    for pid in seen:
        info = by_pid.get(pid)
        if not info:
            continue
        _ppid, _pgid, stat, cpu = info
        lead = stat[:1].upper()
        if lead in ("Z", "T"):
            continue
        live_pids.add(pid)
        total_cpu += cpu
        if lead in ("R", "U", "D"):
            has_active = True

    return _DescendantSnapshot(
        pids=frozenset(live_pids),
        cpu_seconds=total_cpu,
        has_active_state=has_active,
    )


def _is_watchdog_termination(rc: int, stderr_text: str) -> bool:
    """True when `_spawn_and_stream` itself terminated the subprocess due to cancel, stall, or timeout."""
    if rc == -15 and stderr_text == "Stopped by user":
        return True
    if rc == -9 and (stderr_text.startswith("Stalled (") or stderr_text.startswith("Timed out after ")):
        return True
    return False


def _spawn_and_stream(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    on_line: Callable[[str], None],
    cancel_event: threading.Event | None = None,
    proc_holder: dict[str, Any] | None = None,
    stdin_text: str | None = None,
    idle_timeout_seconds: int | float = 300,
    tool_idle_timeout_seconds: int | float = 720,
    active_tool_idle_timeout_seconds: int | float = 1500,
    is_tool_active: Callable[[], bool] | None = None,
    descendant_probe_interval: float | None = None,
) -> tuple[int, str, float]:
    t0 = time.monotonic()
    last_activity = t0
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    if proc_holder is not None:
        proc_holder["proc"] = proc

    stderr_chunks: list[str] = []

    def _read_stderr() -> None:
        nonlocal last_activity
        assert proc.stderr is not None
        for line in proc.stderr:
            last_activity = time.monotonic()
            stderr_chunks.append(line)

    err_thread = threading.Thread(target=_read_stderr, daemon=True)
    err_thread.start()

    stdin_thread: threading.Thread | None = None
    if stdin_text is not None and proc.stdin is not None:
        def _write_stdin() -> None:
            assert proc.stdin is not None
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.flush()
            except Exception:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        stdin_thread = threading.Thread(target=_write_stdin, daemon=True)
        stdin_thread.start()

    def _kill_proc_group() -> None:
        try:
            os.killpg(proc.pid, 15)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                os.killpg(proc.pid, 9)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    timed_out = False
    stalled_seconds = 0
    cancelled = False

    def _watchdog() -> None:
        nonlocal timed_out, stalled_seconds, cancelled
        deadline = t0 + timeout_seconds
        seen_activity = last_activity
        last_snap: _DescendantSnapshot | None = None
        last_probe_ts = 0.0
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _kill_proc_group()
                return
            now = time.monotonic()
            if now > deadline:
                timed_out = True
                _kill_proc_group()
                return
            if last_activity != seen_activity:
                seen_activity = last_activity
                last_snap = None
                last_probe_ts = 0.0
            tool_active = False
            if is_tool_active is not None:
                try:
                    tool_active = bool(is_tool_active())
                except Exception:
                    tool_active = False
            idle_limit = tool_idle_timeout_seconds if tool_active else idle_timeout_seconds
            idle_elapsed = now - last_activity
            if idle_limit > 0 and idle_elapsed >= idle_limit:
                active_ceiling = max(idle_limit, active_tool_idle_timeout_seconds)
                if idle_elapsed >= active_ceiling:
                    if proc.poll() is None:
                        stalled_seconds = max(1, int(idle_elapsed))
                        _kill_proc_group()
                    return
                probe_interval = (
                    descendant_probe_interval
                    if descendant_probe_interval is not None
                    else max(0.4, min(5.0, idle_limit * 0.25))
                )
                if last_snap is None:
                    snap = _inspect_descendant_activity(proc.pid)
                    if snap is None or not snap.pids:
                        if proc.poll() is None:
                            stalled_seconds = max(1, int(idle_elapsed))
                            _kill_proc_group()
                        return
                    last_snap = snap
                    last_probe_ts = now
                elif (now - last_probe_ts) >= probe_interval:
                    snap = _inspect_descendant_activity(proc.pid)
                    if snap is None or not snap.pids:
                        if proc.poll() is None:
                            stalled_seconds = max(1, int(idle_elapsed))
                            _kill_proc_group()
                        return
                    making_progress = (
                        snap.has_active_state
                        or (snap.cpu_seconds > last_snap.cpu_seconds + 1e-6)
                        or (snap.pids != last_snap.pids)
                    )
                    if making_progress:
                        last_snap = snap
                        last_probe_ts = now
                    else:
                        if proc.poll() is None:
                            stalled_seconds = max(1, int(idle_elapsed))
                            _kill_proc_group()
                        return
            time.sleep(0.25)

    wd_thread = threading.Thread(target=_watchdog, daemon=True)
    wd_thread.start()

    assert proc.stdout is not None
    try:
        for raw in proc.stdout:
            last_activity = time.monotonic()
            line = raw.rstrip("\r\n")
            if line:
                on_line(line)
    finally:
        proc.wait()
        err_thread.join(timeout=2)
        if stdin_thread is not None:
            stdin_thread.join(timeout=2)
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass
        if proc_holder is not None:
            proc_holder.pop("proc", None)

    dur = time.monotonic() - t0
    stderr_text = "".join(stderr_chunks).strip()
    if cancelled:
        return -15, "Stopped by user", dur
    if stalled_seconds:
        return -9, f"Stalled (no activity for {stalled_seconds}s)", dur
    if timed_out:
        return -9, f"Timed out after {timeout_seconds}s", dur
    return proc.returncode, stderr_text, dur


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
        self._login_url: str = ""
        self._login_output: list[str] = []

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

        # Downgrade to the requested lower effort variant when valid (or fall back to base + --effort).
        candidate = f"{base}-{req_effort}"
        known_ids = {m["id"] for m in self._models_cache[1]} if self._models_cache else None
        if req_effort in ("low", "medium"):
            if known_ids is None or candidate in known_ids:
                return candidate, ""
            if req_effort == "low" and f"{base}-medium" in known_ids:
                return f"{base}-medium", ""
            return base, req_effort
        return base, req_effort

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
        has_api_key = agy_cfg.get("modelProvider") == "gemini" and bool(self._api_key or os.environ.get("GEMINI_API_KEY"))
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
            if self._login_proc and self._login_proc.poll() is None:
                try:
                    self._login_proc.terminate()
                except Exception:
                    pass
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
            )
            self._login_proc = proc

            found_event = threading.Event()

            def _reader() -> None:
                assert proc.stdout is not None
                for line in proc.stdout:
                    self._login_output.append(line.rstrip())
                    m = re.search(r"(https://[^\s]+)", line)
                    if m and not self._login_url:
                        self._login_url = m.group(1)
                        found_event.set()
                found_event.set()

            threading.Thread(target=_reader, daemon=True).start()
            found_event.wait(timeout=8.0)
            return {
                "ok": bool(self._login_url),
                "url": self._login_url,
                "output": "\n".join(self._login_output[-15:]),
            }

    def submit_oauth_code(self, code: str) -> dict[str, Any]:
        """Send pasted authorization code to the pending `agy login --no-browser` process."""
        with self._login_lock:
            proc = self._login_proc
            if not proc or proc.poll() is not None or not proc.stdin:
                return {"ok": False, "error": "No active agy login session. Click 'Start Sign-In' first."}
            try:
                proc.stdin.write(code.strip() + "\n")
                proc.stdin.flush()
                proc.wait(timeout=15)
            except Exception as exc:
                return {"ok": False, "error": str(exc), "output": "\n".join(self._login_output[-15:])}
            ok = proc.returncode == 0
            self._login_url = ""
            self._models_cache = None
            return {
                "ok": ok,
                "exit_code": proc.returncode,
                "output": "\n".join(self._login_output[-20:]),
            }

    def configure_api_key(self, api_key: str) -> dict[str, Any]:
        """Configure GEMINI_API_KEY mode in ~/.gemini/antigravity-cli/settings.json without polluting os.environ."""
        p = self._settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        cfg = self._read_agy_settings()
        cleaned = api_key.strip()
        if cleaned:
            cfg["modelProvider"] = "gemini"
            self._api_key = cleaned
        else:
            cfg.pop("modelProvider", None)
            self._api_key = ""
        p.write_text(json.dumps(cfg, indent=2) + "\n")
        self._models_cache = None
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

        stdin_payload = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"

        schema_tmp: Path | None = None
        if json_schema is not None:
            fd, name = tempfile.mkstemp(prefix="wb-schema-", suffix=".json")
            os.close(fd)
            schema_tmp = Path(name)
            schema_tmp.write_text(json.dumps(json_schema))
            cmd += ["--json-schema", str(schema_tmp)]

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
            kind = ev.get("event")
            if kind == "init":
                cid = ev.get("conversation_id") or ""
                if cid:
                    res_session_id = cid
                init_obj = ev.get("init") or {}
                init_model = str(init_obj.get("model") or ev.get("model") or "").strip()
                if on_event:
                    init_ev: dict[str, Any] = {"type": "init", "session_id": res_session_id, "init": init_obj}
                    if init_model:
                        init_ev["model"] = init_model
                    on_event(init_ev)
            elif kind == "step_update":
                su = ev.get("step_update") or {}
                if su.get("conversation_id"):
                    res_session_id = su["conversation_id"]
                stype = su.get("step_type", "")
                if stype == "agent_response":
                    delta = su.get("text_delta") or ""
                    if delta:
                        res_text_parts.append(delta)
                        if on_event:
                            on_event({"type": "text_delta", "delta": delta, "state": su.get("state", "")})
                elif stype == "tool":
                    tinfo = su.get("tool_info") or {}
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
                        on_event(
                            {
                                "type": "tool",
                                "state": su.get("state", ""),
                                "name": su.get("tool_name") or tinfo.get("name", "tool"),
                                "parameters": tinfo.get("parameters", {}),
                                "output": str(tinfo.get("output", ""))[:4000],
                                "error": tinfo.get("error"),
                                "duration_seconds": su.get("duration_seconds"),
                            }
                        )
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
                final_result = ev.get("result") or {}
                if final_result.get("conversation_id"):
                    res_session_id = final_result["conversation_id"]

        try:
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
            u = final_result.get("usage") or {}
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
        if effort:
            cmd += ["--effort", effort]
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
            etype = ev.get("type")
            if ev.get("session_id"):
                res_session_id = ev["session_id"]
            if etype == "system" and ev.get("subtype") == "init":
                if on_event:
                    init_ev: dict[str, Any] = {"type": "init", "session_id": res_session_id}
                    init_model = str(ev.get("model") or "").strip()
                    if init_model:
                        init_ev["model"] = init_model
                    on_event(init_ev)
            elif etype == "assistant":
                msg = ev.get("message") or {}
                for block in msg.get("content") or []:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "text":
                        t = block.get("text") or ""
                        if t:
                            text_parts.append(t)
                            if on_event:
                                on_event({"type": "text_delta", "delta": t, "state": "DONE"})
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
                msg = ev.get("message") or {}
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
                                on_event(
                                    {
                                        "type": "tool",
                                        "state": "DONE",
                                        "name": (meta or {}).get("name", "tool"),
                                        "parameters": (meta or {}).get("parameters", {}),
                                        "output": out_text[:4000],
                                        "error": {"message": out_text[:500] or "Tool error"} if is_err else None,
                                        "duration_seconds": dur_s,
                                    }
                                )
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
            u = final_result.get("usage") or {}
            usage = TokenUsage(
                input_tokens=int(u.get("input_tokens") or 0),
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
        cmd += ["--dangerously-bypass-approvals-and-sandbox"]
        if model:
            cmd += ["-m", model]
        if json_schema is not None and not session_id:
            fd, name = tempfile.mkstemp(prefix="wb-codex-schema-", suffix=".json")
            os.close(fd)
            schema_tmp = Path(name)
            schema_tmp.write_text(json.dumps(json_schema))
            cmd += ["--output-schema", str(schema_tmp)]
        cmd.append("-")

        res_session_id = session_id
        seen_msg_text: dict[str, str] = {}
        final_messages: dict[str, str] = {}
        anon_msg_idx = 0
        usage = TokenUsage()
        active_tools: set[str] = set()

        def _handle_line(line: str) -> None:
            nonlocal res_session_id, anon_msg_idx
            try:
                ev = json.loads(line)
            except Exception:
                return
            etype = ev.get("type", "")
            if etype == "thread.started" and ev.get("thread_id"):
                res_session_id = ev["thread_id"]
                if on_event:
                    on_event({"type": "init", "session_id": res_session_id})
            elif etype in ("item.started", "item.completed", "item.updated"):
                item = ev.get("item") or {}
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
                    if on_event:
                        on_event(
                            {
                                "type": "tool",
                                "state": "DONE" if etype == "item.completed" else "ACTIVE",
                                "name": itype,
                                "parameters": {"command": item.get("command", ""), "changes": item.get("changes")},
                                "output": str(item.get("aggregated_output", ""))[:4000],
                            }
                        )
            elif etype == "turn.completed":
                active_tools.clear()
                u = ev.get("usage") or {}
                usage.input_tokens += int(u.get("input_tokens") or 0)
                usage.output_tokens += int(u.get("output_tokens") or 0)
                usage.cache_read_tokens += int(u.get("cached_input_tokens") or 0)

        try:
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
        ok = rc == 0
        error = "" if ok else (stderr_text or f"codex exited with code {rc}")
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


def _extract_json_object(text: str) -> dict[str, Any] | None:
    text = text.strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


class BackendRegistry:
    def __init__(self) -> None:
        self.agy = AgyBackend()
        self.claude = ClaudeBackend()
        self.codex = CodexBackend()
        self._map: dict[str, AgentBackend] = {
            "agy": self.agy,
            "claude": self.claude,
            "codex": self.codex,
        }

    def get(self, backend_id: str) -> AgentBackend:
        return self._map.get(backend_id, self.agy)

    def all_statuses(self) -> list[dict[str, Any]]:
        return [b.status() for b in self._map.values()]
