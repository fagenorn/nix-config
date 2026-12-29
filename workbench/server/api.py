"""Fast, clean dual-listener HTTP + SSE server (TCP localhost + Tailscale Unix socket)."""

from __future__ import annotations

import base64
import errno
import hashlib
import ipaddress
import json
import mimetypes
import os
import platform
import queue
import re
import shutil
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .backends import BackendRegistry
from .db import Database, EventQueue
from .git_ops import get_diff_info, remove_worktree
from .insights import InsightsService, compute_duration_seconds, estimate_api_cost_usd
from .projects import (
    STACK_TEMPLATES,
    bootstrap_new_project,
    clone_and_onboard_github,
    onboard_local_project,
    scan_local_repos,
)
from .runner import TaskRunner, build_sprint_from_ask_thread
from .transcribe import (
    MAX_AUDIO_BYTES,
    TranscriptionError,
    check_transcribe_status,
    decode_json_audio_payload,
    ensure_stt_model_loaded,
    parse_multipart_upload,
    transcribe_audio,
)

mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")


_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
_DISCONNECT_ERRNOS = frozenset({errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED, errno.EBADF})
_SAFE_INLINE_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ADMIN_PROJECT_MUTATION_FIELDS = frozenset({"verify_cmd", "deploy_cmd", "path"})


def _is_disconnect_error(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    if isinstance(exc, _DISCONNECT_ERRORS):
        return True
    if isinstance(exc, OSError) and exc.errno in _DISCONNECT_ERRNOS:
        return True
    return False


def _is_valid_inline_image(mime: str, data: bytes) -> bool:
    base_mime = (mime or "").split(";", 1)[0].strip().lower()
    if base_mime not in _SAFE_INLINE_IMAGE_MIMES:
        return False
    if base_mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if base_mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if base_mime == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if base_mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _sanitize_disposition_filename(filename: str) -> str:
    base = os.path.basename(filename or "attachment")
    cleaned = re.sub(r'[\r\n"\\/;]+', "_", base).strip(" ._")
    return cleaned[:120] or "attachment"


def _extract_host_without_port(raw_host: str) -> str:
    h = (raw_host or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end != -1 else h.strip("[]")
    if ":" in h:
        return h.split(":", 1)[0]
    return h


def _is_allowed_local_or_tailscale_host(hostname: str) -> bool:
    h = (hostname or "").strip().lower().strip("[]")
    if not h:
        return False
    if h in ("127.0.0.1", "localhost", "::1"):
        return True
    if h.endswith(".ts.net") or h.endswith(".local"):
        return True
    local_hn = socket.gethostname().strip().lower()
    if h == local_hn or (local_hn and h == local_hn.split(".", 1)[0]):
        return True
    extra = os.environ.get("SWARM_ALLOWED_HOSTS", "")
    if extra:
        allowed = {x.strip().lower() for x in extra.split(",") if x.strip()}
        if h in allowed:
            return True
    try:
        ip = ipaddress.ip_address(h)
        if ip.is_loopback or (isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_CGNAT):
            return True
    except ValueError:
        pass
    return False


def _parse_ephemeral_env(raw: Any) -> dict[str, str]:
    """Validate optional memory-only run env vars; never logged or persisted."""
    if raw is None or raw == {}:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("ephemeral_env must be a JSON object of KEY: VALUE string pairs")
    if len(raw) > 64:
        raise ValueError("ephemeral_env supports at most 64 variables per run")
    clean: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not _ENV_KEY_RE.match(k):
            raise ValueError(f"Invalid environment variable name: {k!r}")
        if not isinstance(v, str):
            raise ValueError(f"Environment variable value for {k} must be a string")
        if len(v) > 32768:
            raise ValueError(f"Environment variable value for {k} exceeds 32 KiB limit")
        clean[k] = v
    return clean


class _QuietDisconnectMixin:
    def handle_error(self, request: Any, client_address: Any) -> None:
        _, exc, _ = sys.exc_info()
        if _is_disconnect_error(exc):
            return
        super().handle_error(request, client_address)  # type: ignore[misc]


class _ThreadingTCPServer(_QuietDisconnectMixin, socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ThreadingUnixStreamServer(_QuietDisconnectMixin, socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def _host_health() -> dict[str, Any]:
    load1, load5, load15 = (0.0, 0.0, 0.0)
    try:
        load1, load5, load15 = os.getloadavg()
    except Exception:
        pass
    disk = shutil.disk_usage(str(Path.home()))
    return {
        "hostname": socket.gethostname(),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpus": os.cpu_count() or 1,
        "load": [round(load1, 2), round(load5, 2), round(load15, 2)],
        "disk_free_gb": round(disk.free / (1024**3), 1),
        "disk_total_gb": round(disk.total / (1024**3), 1),
        "disk_used_pct": round((disk.used / disk.total) * 100, 1) if disk.total else 0.0,
    }


def _compute_ui_version(static_dir: Path) -> str:
    """Compute a deterministic UI version fingerprint from the built index.html."""
    index_path = Path(static_dir) / "index.html"
    try:
        if index_path.is_file():
            return hashlib.sha256(index_path.read_bytes()).hexdigest()[:12]
    except OSError:
        pass
    return ""


class WorkbenchApp:
    def __init__(
        self,
        *,
        db: Database,
        backends: BackendRegistry,
        runner: TaskRunner,
        static_dir: Path,
        data_dir: Path,
        warmup_stt: bool = True,
    ) -> None:
        self.db = db
        self.backends = backends
        self.runner = runner
        self.insights = InsightsService(db, backends)
        self.static_dir = Path(static_dir)
        self.ui_version = _compute_ui_version(self.static_dir)
        self.data_dir = Path(data_dir)
        self.attachments_dir = self.data_dir / "attachments"
        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        self.started_at = time.time()
        self.warmup_stt = warmup_stt
        self._stt_warmup_started = False

    def start_stt_warmup(self) -> threading.Thread | None:
        """Kick off a non-blocking daemon thread to warm Parakeet v3 in oMLX."""
        if not self.warmup_stt or self._stt_warmup_started:
            return None
        if os.environ.get("SWARM_STT_WARMUP", "1").strip().lower() in ("0", "false", "no", "off"):
            return None
        self._stt_warmup_started = True

        def _warmup() -> None:
            try:
                ensure_stt_model_loaded()
            except Exception:
                pass

        t = threading.Thread(target=_warmup, name="wb-stt-warmup", daemon=True)
        t.start()
        return t


def _make_handler(app: WorkbenchApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def setup(self) -> None:
            self._response_started = False
            super().setup()

        def send_response(self, code: int, message: str | None = None) -> None:
            self._response_started = True
            super().send_response(code, message)

        def log_message(self, format: str, *args: Any) -> None:
            # Keep server stdout clean; only log errors if needed
            pass

        def _actor(self) -> str:
            ts_user = self.headers.get("Tailscale-User-Login", "").strip()
            if ts_user:
                return ts_user
            return "owner"

        def _owner_logins(self) -> set[str]:
            owners: set[str] = set()
            for env_name in ("SWARM_OWNER_LOGINS", "WORKBENCH_OWNER_LOGINS"):
                raw = os.environ.get(env_name, "")
                for part in raw.split(","):
                    p = part.strip().lower()
                    if p:
                        owners.add(p)
            cfg = app.db.get_setting("owner_logins", [])
            if isinstance(cfg, str):
                for part in cfg.split(","):
                    p = part.strip().lower()
                    if p:
                        owners.add(p)
            elif isinstance(cfg, (list, tuple)):
                for item in cfg:
                    p = str(item or "").strip().lower()
                    if p:
                        owners.add(p)
            return owners

        def _is_owner(self) -> bool:
            ts_user = self.headers.get("Tailscale-User-Login", "").strip().lower()
            if not ts_user:
                return True
            return ts_user in self._owner_logins()

        def _require_owner(self) -> bool:
            if self._is_owner():
                return True
            self._send_json({"error": "Owner permission required for this operation"}, 403)
            return False

        def _check_csrf(self) -> bool:
            """Lightweight Host/Origin CSRF validation on mutating requests (zero friction for localhost, Tailscale, CLI)."""
            origin = (self.headers.get("Origin") or "").strip()
            req_host = _extract_host_without_port(self.headers.get("Host") or "")
            is_tailscale_proxy = bool(self.headers.get("Tailscale-User-Login", "").strip())
            if origin:
                parsed_origin = urlparse(origin)
                origin_host = (parsed_origin.hostname or "").strip().lower()
                same_tailscale_host = bool(is_tailscale_proxy and req_host and origin_host == req_host)
                if not (_is_allowed_local_or_tailscale_host(origin_host) or same_tailscale_host):
                    self._send_json({"error": "Forbidden cross-origin request"}, 403)
                    return False
            if req_host and not is_tailscale_proxy and not _is_allowed_local_or_tailscale_host(req_host):
                self._send_json({"error": "Forbidden Host header"}, 403)
                return False
            return True

        def _drain_small_body(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            if length <= 0:
                return
            if length > 1024 * 1024:
                self.close_connection = True
                return
            try:
                self.rfile.read(length)
            except OSError:
                self.close_connection = True

        def _send_no_content(self) -> None:
            if getattr(self, "_response_started", False):
                return
            try:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            if getattr(self, "_response_started", False):
                return
            body = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return

        def _send_bytes(
            self,
            data: bytes,
            content_type: str,
            status: int = 200,
            cache: str = "no-store",
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            if getattr(self, "_response_started", False):
                return
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache)
                for hk, hv in (extra_headers or {}).items():
                    self.send_header(hk, hv)
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            if length > 25 * 1024 * 1024:
                raise ValueError("Request body too large (max 25 MiB)")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        # --- GET / HEAD ---

        def do_HEAD(self) -> None:
            self._response_started = False
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return

        def do_GET(self) -> None:
            self._response_started = False
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            try:
                if path == "/api/profile":
                    self._send_no_content()
                    return
                if path == "/api/health":
                    self._send_json(
                        {
                            "ok": True,
                            "uptime_seconds": round(time.time() - app.started_at, 1),
                            "ui_version": app.ui_version,
                            "actor": self._actor(),
                            "host": _host_health(),
                        }
                    )
                    return

                if path == "/api/bootstrap":
                    self._send_json(
                        {
                            "actor": self._actor(),
                            "host": _host_health(),
                            "ui_version": app.ui_version,
                            "settings": app.db.get_settings(),
                            "projects": app.db.list_projects(),
                            "tasks": app.db.list_tasks(include_archived=True, limit=200),
                            "open_questions": app.db.list_questions(only_open=True),
                            "backends": app.backends.all_statuses(),
                            "templates": STACK_TEMPLATES,
                        }
                    )
                    return

                if path == "/api/events":
                    self._handle_sse(qs)
                    return

                if path == "/api/insights":
                    days_raw = qs.get("days", [None])[0]
                    days = int(days_raw) if (days_raw and days_raw.isdigit()) else None
                    pid = qs.get("project_id", [None])[0] or None
                    force = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(
                        {
                            "quotas": app.insights.get_quotas(force_refresh=force),
                            "analytics": app.insights.get_analytics(days=days, project_id=pid),
                        }
                    )
                    return

                if path == "/api/quotas":
                    force = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(app.insights.get_quotas(force_refresh=force))
                    return

                if path == "/api/backends":
                    self._send_json({"backends": app.backends.all_statuses()})
                    return

                if path == "/api/transcribe/status":
                    self._send_json(check_transcribe_status())
                    return

                if path == "/api/settings":
                    self._send_json({"settings": app.db.get_settings()})
                    return

                if path == "/api/learnings":
                    pid = qs.get("project_id", [None])[0]
                    self._send_json({"learnings": app.db.list_learnings(project_id=pid, limit=100)})
                    return

                if path == "/api/projects":
                    self._send_json({"projects": app.db.list_projects()})
                    return

                if path == "/api/projects/scan":
                    existing = {p["path"] for p in app.db.list_projects(include_archived=True)}
                    found = scan_local_repos()
                    for item in found:
                        item["already_added"] = item["path"] in existing
                    self._send_json({"repos": found, "templates": STACK_TEMPLATES})
                    return

                if path == "/api/tasks":
                    pid = qs.get("project_id", [None])[0]
                    st = qs.get("status", [None])[0]
                    inc_arch = qs.get("include_archived", ["0"])[0].lower() in ("1", "true", "yes")
                    self._send_json({"tasks": app.db.list_tasks(project_id=pid, status=st, include_archived=inc_arch)})
                    return

                if path == "/api/ask":
                    pid = qs.get("project_id", [None])[0] or None
                    lim_raw = qs.get("limit", ["50"])[0]
                    lim = int(lim_raw) if lim_raw.isdigit() else 50
                    self._send_json({"asks": app.db.list_ask_threads(project_id=pid, limit=min(200, max(1, lim)))})
                    return

                if path.startswith("/api/ask/"):
                    aid = path[len("/api/ask/") :].strip("/")
                    if "/" not in aid:
                        thread = app.db.get_ask_thread(aid, include_messages=True)
                        if not thread:
                            self._send_json({"error": "Ask thread not found"}, 404)
                            return
                        self._send_json({"ask": thread})
                        return

                if path.startswith("/api/tasks/") and path.endswith("/diff"):
                    tid = path[len("/api/tasks/") : -len("/diff")].strip("/")
                    task = app.db.get_task(tid)
                    if not task:
                        self._send_json({"error": "Task not found"}, 404)
                        return
                    wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
                    if wt and wt.is_dir():
                        diff = get_diff_info(wt, task.get("base_commit", ""))
                    elif task.get("head_commit") and task.get("base_commit") and task.get("project_path"):
                        # Shipped task: show diff from repo git history
                        repo = Path(task["project_path"])
                        diff = _commit_range_diff(repo, task["base_commit"], task["head_commit"])
                    else:
                        diff = {"files": [], "stat": "", "diff": "", "commits": [], "additions": 0, "deletions": 0}
                    self._send_json(diff)
                    return

                if path.startswith("/api/tasks/"):
                    tid = path[len("/api/tasks/") :].strip("/")
                    if "/" not in tid:
                        task = app.db.get_task(tid)
                        if not task:
                            self._send_json({"error": "Task not found"}, 404)
                            return
                        task["duration_seconds"] = compute_duration_seconds(task)
                        task["estimated_cost_usd"] = estimate_api_cost_usd(
                            backend=task.get("backend", "agy"),
                            model=task.get("model", ""),
                            input_tokens=int(task.get("input_tokens") or 0),
                            output_tokens=int(task.get("output_tokens") or 0),
                            cache_read_tokens=int(task.get("cache_read_tokens") or 0),
                            thinking_tokens=int(task.get("thinking_tokens") or 0),
                            reported_cost_usd=float(task.get("cost_usd") or 0.0),
                        )
                        self._send_json(
                            {
                                "task": task,
                                "messages": app.db.list_messages(tid),
                                "questions": app.db.list_questions(task_id=tid),
                                "attachments": app.db.list_attachments(tid),
                                "events": app.db.list_events(task_id=tid, limit=150),
                            }
                        )
                        return

                if path.startswith("/api/attachments/"):
                    aid = path[len("/api/attachments/") :].strip("/")
                    att = app.db.get_attachment(aid)
                    if not att or not Path(att["path"]).is_file():
                        self._send_json({"error": "Attachment not found"}, 404)
                        return
                    raw_bytes = Path(att["path"]).read_bytes()
                    safe_name = _sanitize_disposition_filename(att.get("filename") or aid)
                    if _is_valid_inline_image(att.get("mime", ""), raw_bytes):
                        disp = f'inline; filename="{safe_name}"'
                    else:
                        disp = f'attachment; filename="{safe_name}"'
                    self._send_bytes(
                        raw_bytes,
                        att["mime"],
                        cache="private, max-age=86400",
                        extra_headers={
                            "X-Content-Type-Options": "nosniff",
                            "Content-Disposition": disp,
                        },
                    )
                    return

                if path == "/api" or path.startswith("/api/"):
                    self._send_json({"error": "Not found"}, 404)
                    return

                # Static SPA files
                self._serve_static(path)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
                return
            except Exception as exc:
                if _is_disconnect_error(exc):
                    self.close_connection = True
                    return
                if not getattr(self, "_response_started", False):
                    try:
                        self._send_json({"error": str(exc)}, 500)
                    except Exception:
                        self.close_connection = True

        # --- POST / PATCH / DELETE ---

        def do_POST(self) -> None:
            self._response_started = False
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if not self._check_csrf():
                    return

                # Quiet 204 for legacy Claude Code hook endpoints on port 27184
                if path in ("/api/hooks", "/api/readings"):
                    self._drain_small_body()
                    self._send_no_content()
                    return

                if path == "/api/transcribe":
                    self._handle_transcribe(parse_qs(parsed.query))
                    return

                body = self._read_json()

                if path == "/api/settings":
                    if not self._require_owner():
                        return
                    for k, v in body.items():
                        app.db.set_setting(k, v)
                    self._send_json({"ok": True, "settings": app.db.get_settings()})
                    return

                if path == "/api/learnings":
                    lrn = app.db.add_learning(
                        rule=str(body.get("rule", "")),
                        project_id=str(body.get("project_id", "")),
                        commit_sha=str(body.get("commit_sha", "")),
                    )
                    if not lrn:
                        self._send_json({"error": "rule is required"}, 400)
                        return
                    self._send_json({"ok": True, "learning": lrn}, 201)
                    return

                if path == "/api/backends/agy/login/start":
                    self._send_json(app.backends.agy.start_oauth_login())
                    return

                if path == "/api/backends/agy/login/code":
                    self._send_json(app.backends.agy.submit_oauth_code(str(body.get("code", ""))))
                    return

                if path.startswith("/api/backends/") and path.endswith("/api-key"):
                    if not self._require_owner():
                        return
                    if path == "/api/backends/agy/api-key":
                        self._send_json(app.backends.agy.configure_api_key(str(body.get("api_key", ""))))
                        return
                    self._send_json({"error": "Not found"}, 404)
                    return

                if path == "/api/projects/onboard":
                    if not self._require_owner():
                        return
                    proj = onboard_local_project(
                        app.db,
                        path=str(body.get("path", "")),
                        name=str(body.get("name", "")),
                        verify_cmd=body.get("verify_cmd"),
                        deploy_cmd=body.get("deploy_cmd"),
                        ship_mode=body.get("ship_mode"),
                        default_backend=str(body.get("default_backend", "")),
                        default_model=str(body.get("default_model", "")),
                        instructions=str(body.get("instructions", "")),
                    )
                    self._send_json({"ok": True, "project": proj}, 201)
                    return

                if path == "/api/projects/clone":
                    if not self._require_owner():
                        return
                    proj = clone_and_onboard_github(
                        app.db,
                        repo_url_or_slug=str(body.get("repo", "")),
                        name=str(body.get("name", "")),
                        ship_mode=body.get("ship_mode"),
                        default_backend=str(body.get("default_backend", "")),
                        default_model=str(body.get("default_model", "")),
                    )
                    self._send_json({"ok": True, "project": proj}, 201)
                    return

                if path == "/api/projects/bootstrap":
                    proj = bootstrap_new_project(
                        app.db,
                        name=str(body.get("name", "")),
                        description=str(body.get("description", "")),
                        template=str(body.get("template", "blank")),
                        create_github_repo=bool(body.get("create_github_repo", False)),
                        github_org=str(body.get("github_org", "")),
                        private=bool(body.get("private", True)),
                        ship_mode=str(body.get("ship_mode", "auto_merge")),
                        default_backend=str(body.get("default_backend", "")),
                        default_model=str(body.get("default_model", "")),
                    )
                    initial_task = None
                    if body.get("initial_prompt") or body.get("description"):
                        prompt = str(body.get("initial_prompt") or f"Scaffold and implement the initial working version of {proj['name']}:\n\n{body.get('description', '')}")
                        initial_task = app.db.create_task(
                            project_id=proj["id"],
                            prompt=prompt,
                            title=f"Bootstrap {proj['name']}",
                            mode="ship",
                            backend=proj.get("default_backend") or "",
                            model=proj.get("default_model") or "",
                            created_by=self._actor(),
                        )
                        app.runner.enqueue(initial_task["id"], skip_clarify=True)
                    self._send_json({"ok": True, "project": proj, "task": initial_task}, 201)
                    return

                if path == "/api/attachments":
                    b64 = str(body.get("data_base64", ""))
                    if "," in b64 and b64.startswith("data:"):
                        b64 = b64.split(",", 1)[1]
                    raw = base64.b64decode(b64)
                    att = app.db.save_attachment(
                        attachments_dir=app.attachments_dir,
                        filename=str(body.get("filename", "image.png")),
                        mime=str(body.get("mime", "image/png")),
                        data=raw,
                        task_id=str(body.get("task_id", "")),
                    )
                    self._send_json({"ok": True, "attachment": att}, 201)
                    return

                if path == "/api/ask":
                    question = str(body.get("question") or body.get("prompt") or "").strip()
                    thread_id = str(body.get("thread_id") or "").strip()
                    if not question:
                        self._send_json({"error": "question is required"}, 400)
                        return

                    if thread_id:
                        existing = app.db.get_ask_thread(thread_id, include_messages=False)
                        if not existing:
                            self._send_json({"error": "Ask thread not found"}, 404)
                            return
                        app.db.add_ask_message(thread_id, "user", question)
                        patch: dict[str, Any] = {"status": "running", "error": ""}
                        if body.get("backend"):
                            patch["backend"] = str(body["backend"])
                        if body.get("model") is not None and str(body.get("model", "")).strip():
                            patch["model"] = str(body["model"]).strip()
                        app.db.update_ask_thread(thread_id, patch)
                        app.runner.start_ask(
                            thread_id,
                            question,
                            is_follow_up=True,
                            effort=str(body.get("effort") or "").strip().lower(),
                        )
                        thread = app.db.get_ask_thread(thread_id, include_messages=True)
                        self._send_json({"ok": True, "ask": thread}, 200)
                        return

                    pid = str(body.get("project_id") or "").strip()
                    if not pid:
                        self._send_json({"error": "project_id is required"}, 400)
                        return
                    proj = app.db.get_project(pid)
                    if not proj:
                        self._send_json({"error": "Project not found"}, 404)
                        return
                    thread = app.db.create_ask_thread(
                        project_id=pid,
                        question=question,
                        backend=str(body.get("backend") or proj.get("default_backend") or ""),
                        model=str(body.get("model") or proj.get("default_model") or ""),
                        created_by=self._actor(),
                    )
                    app.runner.start_ask(
                        thread["id"],
                        question,
                        is_follow_up=False,
                        effort=str(body.get("effort") or "").strip().lower(),
                    )
                    self._send_json({"ok": True, "ask": thread}, 201)
                    return

                aparts = [p for p in path.split("/") if p]
                if len(aparts) == 4 and aparts[0] == "api" and aparts[1] == "ask":
                    aid, action = aparts[2], aparts[3]
                    if action == "stop":
                        if not app.db.get_ask_thread(aid, include_messages=False):
                            self._send_json({"error": "Ask thread not found"}, 404)
                            return
                        stopped = app.runner.stop_ask(aid)
                        self._send_json({"ok": True, "stopped": stopped})
                        return

                    if action == "to-sprint":
                        thread = app.db.get_ask_thread(aid, include_messages=True)
                        if not thread:
                            self._send_json({"error": "Ask thread not found"}, 404)
                            return
                        opts = body if isinstance(body, dict) else {}
                        instructions = str(opts.get("instructions") or "").strip()
                        title, sprint_prompt = build_sprint_from_ask_thread(
                            thread,
                            instructions=instructions,
                        )
                        proj = app.db.get_project(thread["project_id"]) or {}
                        req_backend = str(opts.get("backend") or "").strip()
                        req_model = str(opts.get("model") or "").strip()
                        if req_backend:
                            sprint_backend = req_backend
                            sprint_model = req_model
                        else:
                            sprint_backend = str(
                                thread.get("backend") or proj.get("default_backend") or ""
                            ).strip()
                            sprint_model = (
                                req_model
                                or str(thread.get("model") or proj.get("default_model") or "").strip()
                            )
                        task = app.db.create_task(
                            project_id=thread["project_id"],
                            prompt=sprint_prompt,
                            title=title,
                            mode="ship",
                            backend=sprint_backend,
                            model=sprint_model,
                            created_by=self._actor(),
                        )
                        app.runner.enqueue(
                            task["id"],
                            skip_clarify=bool(opts.get("skip_clarify", False)),
                        )
                        self._send_json({"ok": True, "task": task}, 201)
                        return

                if path == "/api/tasks":
                    pid = str(body.get("project_id", ""))
                    prompt = str(body.get("prompt", "")).strip()
                    if not pid or not prompt:
                        self._send_json({"error": "project_id and prompt are required"}, 400)
                        return
                    if not app.db.get_project(pid):
                        self._send_json({"error": "Project not found"}, 404)
                        return
                    ephem_env = _parse_ephemeral_env(body.get("ephemeral_env"))
                    task = app.db.create_task(
                        project_id=pid,
                        prompt=prompt,
                        title=str(body.get("title", "")),
                        mode=str(body.get("mode", "ship")),
                        backend=str(body.get("backend", "")),
                        model=str(body.get("model", "")),
                        effort=str(body.get("effort", "")),
                        created_by=self._actor(),
                        attachment_ids=body.get("attachment_ids") or [],
                    )
                    if ephem_env:
                        app.runner.set_ephemeral_env(task["id"], ephem_env)
                    app.runner.enqueue(task["id"], skip_clarify=bool(body.get("skip_clarify", False)))
                    self._send_json({"ok": True, "task": task}, 201)
                    return

                if path == "/api/tasks/summarize-all":
                    summarized = []
                    for t in app.db.list_tasks(limit=50):
                        if t["status"] in ("ready", "shipped") and (body.get("force") or not t.get("summary_json")):
                            res = app.runner.summarize_task_sync(t["id"], force=bool(body.get("force", False)))
                            summarized.append({"id": t["id"], "ok": bool(res.get("ok"))})
                    self._send_json({"ok": True, "results": summarized})
                    return

                if path == "/api/tasks/archive-completed":
                    pid_opt = str(body.get("project_id") or "").strip() or None
                    older_raw = body.get("older_than_hours")
                    older_h = float(older_raw) if older_raw is not None and str(older_raw) != "" else None
                    keep_raw = body.get("keep_recent")
                    keep_n = int(keep_raw) if keep_raw is not None and str(keep_raw) != "" else 0
                    archived_ids = app.db.archive_completed_tasks(
                        project_id=pid_opt,
                        older_than_hours=older_h,
                        keep_recent=max(0, keep_n),
                    )
                    self._send_json({"ok": True, "archived_count": len(archived_ids), "task_ids": archived_ids})
                    return

                # Project actions: /api/projects/<id>/release (non-blocking async dispatch)
                pparts = [p for p in path.split("/") if p]
                if len(pparts) == 4 and pparts[0] == "api" and pparts[1] == "projects" and pparts[3] == "release":
                    res = app.runner.start_release_async(pparts[2], force=True)
                    self._send_json(res, 202 if res.get("ok") else 400)
                    return

                # Task actions: /api/tasks/<id>/<action>
                parts = [p for p in path.split("/") if p]
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "tasks":
                    tid, action = parts[2], parts[3]
                    task = app.db.get_task(tid)
                    if not task:
                        self._send_json({"error": "Task not found"}, 404)
                        return

                    if action == "answer":
                        raw_answers = body.get("answers")
                        answers: dict[str, str] = {}
                        if raw_answers is not None:
                            if not isinstance(raw_answers, dict):
                                self._send_json({"error": "answers must be an object mapping question_id to answer string"}, 400)
                                return
                            for k, v in raw_answers.items():
                                if not isinstance(k, str) or not isinstance(v, str):
                                    self._send_json({"error": "answers must map string question IDs to string values"}, 400)
                                    return
                                answers[k] = v
                        if body.get("question_id") is not None and body.get("answer") is not None:
                            if not isinstance(body["question_id"], str) or not isinstance(body["answer"], str):
                                self._send_json({"error": "question_id and answer must be strings"}, 400)
                                return
                            answers[body["question_id"]] = body["answer"]
                        if not answers:
                            self._send_json({"error": "answers must be a non-empty object of question_id: answer strings"}, 400)
                            return
                        actor = self._actor()
                        summary_lines = []
                        for qid, ans in answers.items():
                            q = app.db.answer_question(qid, ans, answered_by=actor, task_id=tid)
                            if q:
                                summary_lines.append(f"**{q['prompt']}** → {ans}")
                        if not summary_lines:
                            self._send_json({"error": "No matching questions found for this task"}, 400)
                            return
                        app.db.add_message(
                            tid,
                            "user",
                            "\n".join(summary_lines),
                            author=actor,
                            project_id=task["project_id"],
                        )
                        still_open = app.db.list_questions(task_id=tid, only_open=True)
                        if not still_open and task["status"] in ("needs_input", "awaiting_approval"):
                            if task.get("mode") == "plan" and not task.get("worktree_path"):
                                follow = "User answered your clarifying questions:\n" + "\n".join(summary_lines)
                                enq_ok = app.runner.interrupt_and_requeue(
                                    tid, revise_plan=True, follow_up_prompt=follow, reset_status=True
                                )
                            elif task.get("session_id"):
                                follow = "Here are the user's answers to your questions:\n" + "\n".join(summary_lines) + "\n\nPlease proceed cleanly and finish implementing."
                                enq_ok = app.runner.interrupt_and_requeue(
                                    tid, skip_clarify=True, follow_up_prompt=follow, reset_status=True
                                )
                            else:
                                enq_ok = app.runner.interrupt_and_requeue(tid, skip_clarify=True, reset_status=True)
                            if not enq_ok:
                                self._send_json({"error": "Task could not be queued right now"}, 409)
                                return
                        self._send_json({"ok": True, "open_questions": len(still_open)})
                        return

                    if action == "approve":
                        if task["status"] not in ("awaiting_approval", "planning"):
                            self._send_json(
                                {"error": f"Cannot approve task in status '{task['status']}'"},
                                409,
                            )
                            return
                        if app.runner.is_shipping(tid):
                            self._send_json({"error": "Task is currently shipping"}, 409)
                            return
                        app.db.add_message(tid, "user", "Plan approved — proceed!", author=self._actor(), project_id=task["project_id"])
                        enq_ok = app.runner.interrupt_and_requeue(tid, skip_clarify=True, reset_status=True)
                        if not enq_ok:
                            self._send_json({"error": "Task could not be queued right now"}, 409)
                            return
                        self._send_json({"ok": True})
                        return

                    if action == "message":
                        content = str(body.get("content", "")).strip()
                        if not content:
                            self._send_json({"error": "Message content required"}, 400)
                            return
                        if task["status"] == "shipping" or app.runner.is_shipping(tid):
                            self._send_json({"error": "Cannot send follow-up message while task is shipping"}, 409)
                            return
                        is_plan_iteration = (
                            not task.get("worktree_path")
                            and (
                                task["status"] in ("awaiting_approval", "planning")
                                or task.get("mode") == "plan"
                            )
                        )
                        app.db.dismiss_open_questions(tid, "Dismissed: user sent a follow-up message.", answered_by="system")
                        app.db.add_message(tid, "user", content, author=self._actor(), project_id=task["project_id"])
                        if is_plan_iteration:
                            enq_ok = app.runner.interrupt_and_requeue(
                                tid, revise_plan=True, follow_up_prompt=content, reset_status=True
                            )
                            if not enq_ok:
                                self._send_json({"error": "Task could not be queued right now"}, 409)
                                return
                            self._send_json({"ok": True, "mode": "plan_revision"})
                            return
                        enq_ok = app.runner.interrupt_and_requeue(
                            tid, skip_clarify=True, follow_up_prompt=content, reset_status=True
                        )
                        if not enq_ok:
                            self._send_json({"error": "Task could not be queued right now"}, 409)
                            return
                        self._send_json({"ok": True})
                        return

                    if action == "stop":
                        stopped = app.runner.stop_task(tid)
                        self._send_json({"ok": True, "stopped": stopped})
                        return

                    if action == "retry":
                        if (
                            app.runner.is_running(tid)
                            or app.runner.is_shipping(tid)
                            or task["status"] in ("shipping", "shipped", "swarming")
                        ):
                            self._send_json(
                                {"error": f"Cannot retry task in status '{task['status']}' while active, swarming, or shipped"},
                                409,
                            )
                            return
                        is_unstarted_plan = task.get("mode") == "plan" and not task.get("worktree_path")
                        default_skip = False if is_unstarted_plan else True
                        skip_clarify = bool(body.get("skip_clarify", default_skip))
                        app.db.dismiss_open_questions(tid, "Dismissed: task retried.", answered_by="system")
                        enq_ok = app.runner.enqueue(tid, skip_clarify=skip_clarify, reset_status=True)
                        if not enq_ok:
                            self._send_json({"error": "Task could not be queued right now"}, 409)
                            return
                        self._send_json({"ok": True})
                        return

                    if action == "ship":
                        res = app.runner.start_ship_async(
                            tid,
                            push=bool(body.get("push", True)),
                            run_deploy=bool(body.get("run_deploy", True)),
                        )
                        self._send_json(res, 202 if res.get("ok") else 400)
                        return

                    if action == "pr":
                        res = app.runner.open_pr_sync(tid)
                        self._send_json(res, 200 if res.get("ok") else 400)
                        return

                    if action == "summarize":
                        res = app.runner.summarize_task_sync(tid, force=bool(body.get("force", True)))
                        self._send_json(res, 200 if res.get("ok") else 400)
                        return

                    if action == "archive":
                        if "archived" in body:
                            new_val = 1 if bool(body["archived"]) else 0
                        else:
                            new_val = 0 if int(task.get("archived") or 0) else 1
                        if new_val == 1:
                            if task["status"] == "shipping" or app.runner.is_shipping(tid):
                                self._send_json({"error": "Cannot archive a task while it is shipping"}, 409)
                                return
                            if app.runner.is_running(tid) or task["status"] in (
                                "queued",
                                "triaging",
                                "planning",
                                "swarming",
                                "running",
                                "verifying",
                                "watching_ci",
                            ):
                                app.runner.stop_task(tid)
                        updated = app.db.update_task(tid, {"archived": new_val}, touch_updated_at=False)
                        self._send_json({"ok": True, "archived": bool(new_val), "task": updated})
                        return

                self._send_json({"error": "Not found"}, 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
                return
            except ValueError as exc:
                if not getattr(self, "_response_started", False):
                    self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                if _is_disconnect_error(exc):
                    self.close_connection = True
                    return
                if not getattr(self, "_response_started", False):
                    try:
                        self._send_json({"error": str(exc)}, 500)
                    except Exception:
                        self.close_connection = True

        def do_PATCH(self) -> None:
            self._response_started = False
            path = urlparse(self.path).path
            try:
                if not self._check_csrf():
                    return
                body = self._read_json()
                if path.startswith("/api/learnings/"):
                    lid = path[len("/api/learnings/") :].strip("/")
                    ok = app.db.delete_learning(lid)
                    self._send_json({"ok": ok}, 200 if ok else 404)
                    return
                if path.startswith("/api/projects/"):
                    if any(k in body for k in _ADMIN_PROJECT_MUTATION_FIELDS):
                        if not self._require_owner():
                            return
                    pid = path[len("/api/projects/") :].strip("/")
                    proj = app.db.update_project(pid, body)
                    if not proj:
                        self._send_json({"error": "Project not found"}, 404)
                        return
                    self._send_json({"ok": True, "project": proj})
                    return
                self._send_json({"error": "Not found"}, 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
                return
            except Exception as exc:
                if _is_disconnect_error(exc):
                    self.close_connection = True
                    return
                if not getattr(self, "_response_started", False):
                    try:
                        self._send_json({"error": str(exc)}, 500)
                    except Exception:
                        self.close_connection = True

        def do_DELETE(self) -> None:
            self._response_started = False
            path = urlparse(self.path).path
            try:
                if not self._check_csrf():
                    return
                if path.startswith("/api/learnings/"):
                    lid = path[len("/api/learnings/") :].strip("/")
                    ok = app.db.delete_learning(lid)
                    self._send_json({"ok": ok}, 200 if ok else 404)
                    return
                if path.startswith("/api/projects/"):
                    if not self._require_owner():
                        return
                    pid = path[len("/api/projects/") :].strip("/")
                    ok = app.db.delete_project(pid)
                    self._send_json({"ok": ok}, 200 if ok else 404)
                    return
                if path.startswith("/api/ask/"):
                    aid = path[len("/api/ask/") :].strip("/")
                    if not app.db.get_ask_thread(aid, include_messages=False):
                        self._send_json({"error": "Ask thread not found"}, 404)
                        return
                    app.runner.stop_ask(aid)
                    ok = app.db.delete_ask_thread(aid)
                    self._send_json({"ok": ok})
                    return
                if path.startswith("/api/tasks/"):
                    tid = path[len("/api/tasks/") :].strip("/")
                    task = app.db.get_task(tid)
                    if not task:
                        self._send_json({"error": "Task not found"}, 404)
                        return
                    children = app.db.list_child_tasks(tid)
                    # Stop queued children before running children so sibling DAG handlers don't race.
                    ordered_children = [c for c in children if c.get("status") == "queued"] + [
                        c for c in children if c.get("status") != "queued"
                    ]
                    for child in ordered_children:
                        cid = child["id"]
                        app.runner.stop_task(cid, _cascade=True)
                        app.runner.clear_ephemeral_env(cid)
                        if child.get("worktree_path") and task.get("project_path"):
                            remove_worktree(
                                Path(task["project_path"]),
                                Path(child["worktree_path"]),
                                child.get("branch", ""),
                            )
                        app.db.delete_task(cid)
                        app.runner._on_task_terminal_state(cid, "stopped")
                    app.runner.stop_task(tid)
                    app.runner.clear_ephemeral_env(tid)
                    if task.get("worktree_path") and task.get("project_path"):
                        remove_worktree(Path(task["project_path"]), Path(task["worktree_path"]), task.get("branch", ""))
                    ok = app.db.delete_task(tid)
                    # Always notify DAG dependents even if stop_task() returned False (e.g. deleting a `ready` prerequisite).
                    app.runner._on_task_terminal_state(tid, "stopped")
                    if task.get("parent_task_id"):
                        app.runner._sync_parent_mission_by_id(task["parent_task_id"])
                    self._send_json({"ok": ok})
                    return
                self._send_json({"error": "Not found"}, 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
                return
            except Exception as exc:
                if _is_disconnect_error(exc):
                    self.close_connection = True
                    return
                if not getattr(self, "_response_started", False):
                    try:
                        self._send_json({"error": str(exc)}, 500)
                    except Exception:
                        self.close_connection = True

        def _handle_transcribe(self, qs: dict[str, list[str]]) -> None:
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    self._send_json({"ok": False, "error": "Audio payload is empty"}, 400)
                    return
                if length > MAX_AUDIO_BYTES:
                    self._send_json({"ok": False, "error": "Audio payload too large (max 25 MiB)"}, 413)
                    return

                raw = self.rfile.read(length)
                ctype = (self.headers.get("Content-Type") or "").strip()
                base_ctype = ctype.split(";", 1)[0].strip().lower()

                if base_ctype.startswith("audio/") or base_ctype == "application/octet-stream":
                    audio_bytes = raw
                    mime = (self.headers.get("X-Audio-Mime") or ctype).strip()
                    filename = (self.headers.get("X-Audio-Filename") or qs.get("filename", [""])[0]).strip()
                    model = qs.get("model", [""])[0].strip()
                    language = qs.get("language", [""])[0].strip()
                elif base_ctype == "multipart/form-data":
                    audio_bytes, mime, filename, model, language = parse_multipart_upload(ctype, raw)
                else:
                    body = json.loads(raw.decode("utf-8"))
                    if not isinstance(body, dict):
                        self._send_json({"ok": False, "error": "Invalid JSON body"}, 400)
                        return
                    audio_bytes, mime, filename, model, language = decode_json_audio_payload(body)

                result = transcribe_audio(
                    audio_bytes,
                    mime=mime,
                    filename=filename,
                    model=model,
                    language=language,
                )
                self._send_json(result, 200)
            except TranscriptionError as exc:
                self._send_json({"ok": False, "error": exc.message}, exc.status_code)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)

        def _handle_sse(self, qs: dict[str, list[str]] | None = None) -> None:
            try:
                self.connection.settimeout(None)
            except OSError:
                pass
            raw_last_id = (self.headers.get("Last-Event-ID") or "").strip()
            if not raw_last_id and qs:
                raw_last_id = (qs.get("last_event_id", [""])[0] or "").strip()
            last_seq = int(raw_last_id) if raw_last_id.isdigit() else 0

            q = EventQueue(maxsize=256)
            app.db.subscribe(q)
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.wfile.write(b": connected\n\n")
                hello_ev = {
                    "seq": 0,
                    "kind": "server.hello",
                    "task_id": "",
                    "project_id": "",
                    "payload": {"ui_version": app.ui_version},
                    "created_at": "",
                }
                self.wfile.write(f"event: server.hello\ndata: {json.dumps(hello_ev)}\n\n".encode("utf-8"))
                sent_max_seq = last_seq
                if last_seq > 0:
                    for ev in app.db.list_events_since(last_seq, limit=200):
                        seq = int(ev.get("seq") or 0)
                        id_line = f"id: {seq}\n" if seq > 0 else ""
                        frame = f"{id_line}event: {ev['kind']}\ndata: {json.dumps(ev)}\n\n".encode("utf-8")
                        self.wfile.write(frame)
                        if seq > sent_max_seq:
                            sent_max_seq = seq
                self.wfile.flush()
                while True:
                    try:
                        ev = q.get(timeout=15)
                        seq = int(ev.get("seq") or 0)
                        if seq > 0 and seq <= sent_max_seq:
                            continue
                        if seq > sent_max_seq:
                            sent_max_seq = seq
                        id_line = f"id: {seq}\n" if seq > 0 else ""
                        frame = f"{id_line}event: {ev['kind']}\ndata: {json.dumps(ev)}\n\n".encode("utf-8")
                        self.wfile.write(frame)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
            finally:
                app.db.unsubscribe(q)

        def _serve_static(self, req_path: str) -> None:
            static_root = app.static_dir.resolve()
            rel = req_path.lstrip("/")
            is_asset_path = rel == "assets" or rel.startswith("assets/")

            candidate = (static_root / rel).resolve() if rel else (static_root / "index.html").resolve()
            in_root = candidate.is_relative_to(static_root)

            if is_asset_path:
                if not in_root or not candidate.is_file():
                    self._send_bytes(b"Not Found", "text/plain; charset=utf-8", 404)
                    return
            elif not in_root or not candidate.is_file():
                candidate = static_root / "index.html"

            if not candidate.is_file():
                self._send_bytes(
                    b"<h1>Workbench UI not built yet</h1><p>Run <code>npm run build</code> in <code>workbench/web</code>.</p>",
                    "text/html; charset=utf-8",
                    503,
                )
                return

            mime, _ = mimetypes.guess_type(str(candidate))
            content_type = mime or "application/octet-stream"
            if content_type == "text/html":
                content_type = "text/html; charset=utf-8"
            if is_asset_path:
                cache = "public, max-age=31536000, immutable"
            elif candidate.name == "index.html" or content_type.startswith("text/html"):
                cache = "no-cache, no-store, must-revalidate"
            else:
                cache = "no-cache"
            self._send_bytes(candidate.read_bytes(), content_type, cache=cache)

    return Handler


def _commit_range_diff(repo: Path, base: str, head: str) -> dict[str, Any]:
    if not repo.is_dir():
        return {"files": [], "stat": "", "diff": "", "commits": [], "additions": 0, "deletions": 0}
    numstat = subprocess.run(["git", "-C", str(repo), "diff", "--numstat", f"{base}..{head}"], capture_output=True, text=True).stdout.splitlines()
    files = []
    add_t, del_t = 0, 0
    for line in numstat:
        parts = line.split("\t")
        if len(parts) == 3:
            a = int(parts[0]) if parts[0].isdigit() else 0
            d = int(parts[1]) if parts[1].isdigit() else 0
            add_t += a
            del_t += d
            files.append({"path": parts[2], "additions": a, "deletions": d})
    diff_raw = subprocess.run(["git", "-C", str(repo), "diff", f"{base}..{head}"], capture_output=True, text=True).stdout
    log_raw = subprocess.run(["git", "-C", str(repo), "log", f"{base}..{head}", "--pretty=format:%h|%s|%an|%ar"], capture_output=True, text=True).stdout.splitlines()
    commits = []
    for line in log_raw:
        p = line.split("|", 3)
        if len(p) == 4:
            commits.append({"sha": p[0], "subject": p[1], "author": p[2], "when": p[3]})
    return {
        "head": head,
        "base": base,
        "files": files,
        "stat": "",
        "diff": diff_raw[:250_000],
        "truncated": len(diff_raw) > 250_000,
        "commits": commits,
        "additions": add_t,
        "deletions": del_t,
    }


class WorkbenchServer:
    """Runs TCP localhost HTTP server and optional Tailscale Unix socket server together."""

    def __init__(
        self,
        app: WorkbenchApp,
        *,
        host: str = "127.0.0.1",
        port: int = 27184,
        unix_socket: Path | None = None,
    ) -> None:
        self.app = app
        self.host = host
        self.port = port
        self.unix_socket = Path(unix_socket) if unix_socket else None
        self._handler_cls = _make_handler(app)
        self._tcp: _ThreadingTCPServer | None = None
        self._unix: _ThreadingUnixStreamServer | None = None
        self._unix_socket_id: tuple[int, int] | None = None
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        self._tcp = _ThreadingTCPServer((self.host, self.port), self._handler_cls)
        self.port = self._tcp.server_address[1]
        t_tcp = threading.Thread(target=self._tcp.serve_forever, name="wb-tcp", daemon=True)
        t_tcp.start()
        self._threads.append(t_tcp)

        if self.unix_socket is not None:
            self.unix_socket.parent.mkdir(parents=True, exist_ok=True)
            if self.unix_socket.exists():
                self.unix_socket.unlink()
            self._unix = _ThreadingUnixStreamServer(str(self.unix_socket), self._handler_cls)
            # Tailscale Serve runs as root (`tailscaled`) and connects to this Unix socket.
            os.chmod(self.unix_socket, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH)
            try:
                st = self.unix_socket.stat()
                self._unix_socket_id = (st.st_dev, st.st_ino)
            except OSError:
                self._unix_socket_id = None
            t_unix = threading.Thread(target=self._unix.serve_forever, name="wb-unix", daemon=True)
            t_unix.start()
            self._threads.append(t_unix)

        self.app.start_stt_warmup()

    def stop(self) -> None:
        if self._tcp:
            self._tcp.shutdown()
            self._tcp.server_close()
        if self._unix:
            self._unix.shutdown()
            self._unix.server_close()
            if self.unix_socket and self._unix_socket_id is not None:
                try:
                    st = self.unix_socket.stat()
                    if (st.st_dev, st.st_ino) == self._unix_socket_id:
                        self.unix_socket.unlink()
                except FileNotFoundError:
                    pass
                except Exception:
                    pass
        self.app.runner.shutdown()
        self.app.db.close()
