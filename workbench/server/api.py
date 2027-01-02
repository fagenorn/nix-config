"""Fast, clean dual-listener HTTP + SSE server (TCP localhost + Tailscale Unix socket)."""

from __future__ import annotations

import base64
import gzip
import json
import logging
import math
import mimetypes
import os
import queue
import socket
import stat
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .api_helpers import (
    _ADMIN_PROJECT_MUTATION_FIELDS,
    _COMMIT_DIFF_MAX_BYTES,
    _COMMIT_DIFF_TIMEOUT_SECONDS,
    _COMPRESS_MIN_BYTES,
    _GUEST_ALLOWED_PROJECT_PATCH_FIELDS,
    _INTERNAL_PROJECT_RELEASE_FIELDS,
    _SSE_WRITE_TIMEOUT_SECONDS,
    _HttpError,
    _QuietDisconnectMixin,
    _ThreadingTCPServer,
    _ThreadingUnixStreamServer,
    _check_csrf_request,
    _commit_range_diff,
    _compute_ui_version,
    _extract_host_without_port,
    _handle_head_request,
    _handle_sse_stream,
    _handle_transcribe_request,
    _header_accepts_gzip,
    _host_health,
    _is_allowed_local_or_tailscale_host,
    _is_compressible_mime,
    _is_disconnect_error,
    _is_valid_inline_image,
    _parse_ephemeral_env,
    _parse_host_and_port,
    _reject_ambiguous_framing_request,
    _sanitize_disposition_filename,
    _sanitize_mime_for_serve,
    _serve_static_file,
    _validate_mime,
    _validate_settings_patch,
)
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

_logger = logging.getLogger(__name__)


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
        max_sse_connections: int = 64,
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
        self._sse_lock = threading.Lock()
        self._sse_count = 0
        self._sse_max = max(1, int(max_sse_connections))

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
            self._body_drained = False
            super().setup()

        def send_response(self, code: int, message: str | None = None) -> None:
            self._response_started = True
            super().send_response(code, message)

        def log_message(self, format: str, *args: Any) -> None:
            # Keep server stdout clean; only log errors if needed
            pass

        def _is_unix_request(self) -> bool:
            return bool(getattr(self.server, "is_unix_socket", False))

        def _has_unread_body(self) -> bool:
            if getattr(self, "_body_drained", False):
                return False
            te_vals = self.headers.get_all("Transfer-Encoding") or []
            if any((v or "").strip() for v in te_vals):
                return True
            cl_vals = self.headers.get_all("Content-Length") or []
            if not cl_vals:
                return False
            if len(cl_vals) > 1:
                return True
            raw_cl = (cl_vals[0] or "").strip()
            if not raw_cl:
                return False
            if not (raw_cl.isascii() and raw_cl.isdigit()):
                return True
            return int(raw_cl) > 0

        def _reject_ambiguous_framing(self, *, head_only: bool = False) -> bool:
            return _reject_ambiguous_framing_request(self, head_only=head_only)

        def _handle_internal_error(self, exc: Exception) -> None:
            if _is_disconnect_error(exc):
                self.close_connection = True
                return
            _logger.exception("Unhandled error in %s %s", getattr(self, "command", "?"), getattr(self, "path", "?"))
            if not getattr(self, "_response_started", False):
                self.close_connection = True
                try:
                    self._send_json({"error": "Internal server error"}, 500)
                except Exception:
                    self.close_connection = True

        def _actor(self) -> str:
            ts_user = self.headers.get("Tailscale-User-Login", "").strip()
            if ts_user:
                return ts_user
            if self._is_unix_request():
                return "guest"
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
            if self._is_unix_request():
                # Requests over the Tailscale Unix socket must fail closed if Tailscale-User-Login is absent.
                if not ts_user:
                    return False
                return ts_user in self._owner_logins()
            if not ts_user:
                return True
            return ts_user in self._owner_logins()

        def _require_owner(self) -> bool:
            if self._is_owner():
                return True
            if self._has_unread_body():
                self.close_connection = True
            self._send_json({"error": "Owner permission required for this operation"}, 403)
            return False

        def _check_csrf(self, *, require_json_ct: bool = False, allow_transcribe_ct: bool = False) -> bool:
            return _check_csrf_request(
                self,
                require_json_ct=require_json_ct,
                allow_transcribe_ct=allow_transcribe_ct,
            )

        def _drain_small_body(self) -> None:
            te_vals = [v.strip() for v in (self.headers.get_all("Transfer-Encoding") or []) if (v or "").strip()]
            cl_vals = self.headers.get_all("Content-Length") or []
            if te_vals or len(cl_vals) > 1:
                self.close_connection = True
                return
            raw_cl = (cl_vals[0] if cl_vals else "0").strip()
            if not (raw_cl.isascii() and raw_cl.isdigit()):
                self.close_connection = True
                return
            length = int(raw_cl)
            if length <= 0:
                self._body_drained = True
                return
            if length > 1024 * 1024:
                self.close_connection = True
                return
            try:
                raw = self.rfile.read(length)
                if len(raw) == length:
                    self._body_drained = True
                else:
                    self.close_connection = True
            except OSError:
                self.close_connection = True

        def _send_no_content(self) -> None:
            if getattr(self, "_response_started", False):
                return
            if self._has_unread_body():
                self.close_connection = True
            try:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return

        def _accepts_gzip(self) -> bool:
            return _header_accepts_gzip(self.headers.get("Accept-Encoding") or "")

        def _send_json(self, payload: Any, status: int = 200) -> None:
            if getattr(self, "_response_started", False):
                return
            if self._has_unread_body():
                self.close_connection = True
            body = json.dumps(payload).encode("utf-8")
            compressed = False
            if len(body) >= _COMPRESS_MIN_BYTES and self._accepts_gzip():
                body = gzip.compress(body, compresslevel=6)
                compressed = True
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                if compressed:
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if self.close_connection:
                    self.send_header("Connection", "close")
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
            head_only: bool = False,
        ) -> None:
            if getattr(self, "_response_started", False):
                return
            if self._has_unread_body():
                self.close_connection = True
            if any(ch in content_type for ch in ("\r", "\n", "\x00")):
                raise ValueError("Invalid header value")
            if any(ch in cache for ch in ("\r", "\n", "\x00")):
                raise ValueError("Invalid header value")
            headers_map = dict(extra_headers or {})
            for hk, hv in headers_map.items():
                if any(ch in str(hk) for ch in ("\r", "\n", "\x00")) or any(ch in str(hv) for ch in ("\r", "\n", "\x00")):
                    raise ValueError("Invalid header value")
            lower_keys = {k.lower() for k in headers_map}
            compressed = False
            if (
                not head_only
                and "content-encoding" not in lower_keys
                and len(data) >= _COMPRESS_MIN_BYTES
                and _is_compressible_mime(content_type)
                and self._accepts_gzip()
            ):
                data = gzip.compress(data, compresslevel=6)
                compressed = True
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                if compressed:
                    self.send_header("Content-Encoding", "gzip")
                    if "vary" not in lower_keys:
                        self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache)
                for hk, hv in headers_map.items():
                    self.send_header(hk, hv)
                if self.close_connection and "connection" not in lower_keys:
                    self.send_header("Connection", "close")
                self.end_headers()
                if not head_only:
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return

        def _read_json(self) -> dict[str, Any]:
            te_vals = [v.strip() for v in (self.headers.get_all("Transfer-Encoding") or []) if (v or "").strip()]
            cl_vals = self.headers.get_all("Content-Length") or []
            if te_vals and cl_vals:
                self.close_connection = True
                raise _HttpError(400, "Conflicting Transfer-Encoding and Content-Length headers")
            if te_vals:
                self.close_connection = True
                raise _HttpError(501, "Transfer-Encoding is not supported")
            if len(cl_vals) > 1:
                self.close_connection = True
                raise _HttpError(400, "Duplicate Content-Length header")
            if not cl_vals:
                self._body_drained = True
                return {}
            clean_cl = (cl_vals[0] or "").strip()
            if not (clean_cl.isascii() and clean_cl.isdigit()):
                self.close_connection = True
                raise _HttpError(400, "Invalid Content-Length header")
            length = int(clean_cl)
            if length <= 0:
                self._body_drained = True
                return {}
            if length > 25 * 1024 * 1024:
                self.close_connection = True
                raise _HttpError(413, "Request body too large (max 25 MiB)")
            raw = self.rfile.read(length)
            if len(raw) != length:
                self.close_connection = True
                raise _HttpError(400, "Incomplete request body")
            self._body_drained = True
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _HttpError(400, f"Invalid JSON body: {exc}") from exc
            if not isinstance(parsed, dict):
                raise _HttpError(400, "JSON request body must be an object")
            return parsed

        # --- GET / HEAD ---

        def do_HEAD(self) -> None:
            self._response_started = False
            self._body_drained = False
            path = urlparse(self.path).path
            try:
                if self._reject_ambiguous_framing(head_only=True):
                    return
                _handle_head_request(self, app, path)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
                return
            except Exception as exc:
                self._handle_internal_error(exc)

        def do_GET(self) -> None:
            self._response_started = False
            self._body_drained = False
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            try:
                if self._reject_ambiguous_framing():
                    return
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
                    force = qs.get("refresh", ["0"])[0].lower() in ("1", "true", "yes")
                    # Probe backend statuses BEFORE reading SQLite so slow CLI checks never
                    # return a stale settings/tasks snapshot captured before the probe finished.
                    backends = app.backends.all_statuses(force_refresh=force)
                    settings, settings_version, settings_epoch = app.db.get_settings_with_version()
                    self._send_json(
                        {
                            "actor": self._actor(),
                            "host": _host_health(),
                            "ui_version": app.ui_version,
                            "settings": settings,
                            "settings_version": settings_version,
                            "settings_epoch": settings_epoch,
                            "projects": app.db.list_projects(),
                            "tasks": app.db.list_tasks(include_archived=True, limit=200, compact=True),
                            "open_questions": app.db.list_questions(only_open=True),
                            "backends": backends,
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
                    force = qs.get("refresh", ["0"])[0].lower() in ("1", "true", "yes")
                    self._send_json({"backends": app.backends.all_statuses(force_refresh=force)})
                    return

                if path == "/api/transcribe/status":
                    self._send_json(check_transcribe_status())
                    return

                if path == "/api/settings":
                    settings, settings_version, settings_epoch = app.db.get_settings_with_version()
                    self._send_json(
                        {
                            "settings": settings,
                            "settings_version": settings_version,
                            "settings_epoch": settings_epoch,
                        }
                    )
                    return

                if path == "/api/learnings":
                    pid = qs.get("project_id", [None])[0]
                    self._send_json({"learnings": app.db.list_learnings(project_id=pid, limit=100)})
                    return

                if path == "/api/projects":
                    self._send_json({"projects": app.db.list_projects()})
                    return

                if path == "/api/projects/scan":
                    if not self._require_owner():
                        return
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
                    self._send_json(
                        {"tasks": app.db.list_tasks(project_id=pid, status=st, include_archived=inc_arch, compact=True)}
                    )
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
                    safe_mime = _sanitize_mime_for_serve(att.get("mime", ""))
                    if _is_valid_inline_image(safe_mime, raw_bytes):
                        disp = f'inline; filename="{safe_name}"'
                    else:
                        disp = f'attachment; filename="{safe_name}"'
                    self._send_bytes(
                        raw_bytes,
                        safe_mime,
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
                self._handle_internal_error(exc)

        # --- POST / PATCH / DELETE ---

        def do_POST(self) -> None:
            self._response_started = False
            self._body_drained = False
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if self._reject_ambiguous_framing():
                    return
                # Quiet 204 for legacy Claude Code hook endpoints on port 27184
                if path in ("/api/hooks", "/api/readings"):
                    if not self._check_csrf(require_json_ct=False):
                        return
                    self._drain_small_body()
                    self._send_no_content()
                    return

                if path == "/api/transcribe":
                    if not self._check_csrf(require_json_ct=True, allow_transcribe_ct=True):
                        return
                    self._handle_transcribe(parse_qs(parsed.query))
                    return

                if not self._check_csrf(require_json_ct=True):
                    return

                body = self._read_json()

                if path == "/api/settings":
                    if not self._require_owner():
                        return
                    validated = _validate_settings_patch(body)
                    settings, settings_version, settings_epoch = app.db.set_settings(validated)
                    self._send_json(
                        {
                            "ok": True,
                            "settings": settings,
                            "settings_version": settings_version,
                            "settings_epoch": settings_epoch,
                        }
                    )
                    return

                if path == "/api/learnings":
                    if not self._require_owner():
                        return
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
                    if not self._require_owner():
                        return
                    res = app.backends.agy.start_oauth_login()
                    app.backends.invalidate_status_cache()
                    self._send_json(res)
                    return

                if path == "/api/backends/agy/login/code":
                    if not self._require_owner():
                        return
                    res = app.backends.agy.submit_oauth_code(str(body.get("code", "")))
                    app.backends.invalidate_status_cache()
                    self._send_json(res)
                    return

                if path.startswith("/api/backends/") and path.endswith("/api-key"):
                    if not self._require_owner():
                        return
                    if path == "/api/backends/agy/api-key":
                        res = app.backends.agy.configure_api_key(str(body.get("api_key", "")))
                        app.backends.invalidate_status_cache()
                        self._send_json(res)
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
                    if not self._require_owner():
                        return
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
                    safe_mime = _validate_mime(body.get("mime", "image/png"))
                    b64 = str(body.get("data_base64", ""))
                    if "," in b64 and b64.startswith("data:"):
                        b64 = b64.split(",", 1)[1]
                    raw = base64.b64decode(b64)
                    att = app.db.save_attachment(
                        attachments_dir=app.attachments_dir,
                        filename=str(body.get("filename", "image.png")),
                        mime=safe_mime,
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
                        if app.runner._shutting_down.is_set():
                            self._send_json({"error": "Quick Ask is shutting down"}, 409)
                            return
                        prev_status = existing.get("status", "done")
                        prev_error = existing.get("error", "")
                        prev_backend = existing.get("backend", "")
                        prev_model = existing.get("model", "")
                        added_msg = app.db.add_ask_message(thread_id, "user", question)
                        patch: dict[str, Any] = {"status": "running", "error": ""}
                        if body.get("backend"):
                            patch["backend"] = str(body["backend"])
                        if body.get("model") is not None and str(body.get("model", "")).strip():
                            patch["model"] = str(body["model"]).strip()
                        app.db.update_ask_thread(thread_id, patch)
                        started = app.runner.start_ask(
                            thread_id,
                            question,
                            is_follow_up=True,
                            effort=str(body.get("effort") or "").strip().lower(),
                        )
                        if not started:
                            app.db.delete_ask_message(added_msg["id"])
                            rollback: dict[str, Any] = {"backend": prev_backend, "model": prev_model}
                            if prev_status != "running":
                                rollback["status"] = prev_status
                                rollback["error"] = prev_error
                            app.db.update_ask_thread(thread_id, rollback)
                            self._send_json({"error": "Quick Ask thread is busy — please retry in a moment"}, 409)
                            return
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
                    if app.runner._shutting_down.is_set():
                        self._send_json({"error": "Quick Ask is shutting down"}, 409)
                        return
                    thread = app.db.create_ask_thread(
                        project_id=pid,
                        question=question,
                        backend=str(body.get("backend") or proj.get("default_backend") or ""),
                        model=str(body.get("model") or proj.get("default_model") or ""),
                        created_by=self._actor(),
                    )
                    started = app.runner.start_ask(
                        thread["id"],
                        question,
                        is_follow_up=False,
                        effort=str(body.get("effort") or "").strip().lower(),
                    )
                    if not started:
                        app.db.delete_ask_thread(thread["id"])
                        self._send_json({"error": "Quick Ask thread could not be started"}, 409)
                        return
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
                        if thread.get("status") == "running" and not bool(opts.get("force", False)):
                            self._send_json(
                                {"error": "Quick Ask is still running — wait for it to finish or pass force=true"},
                                409,
                            )
                            return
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
                    raw_att_ids = body.get("attachment_ids")
                    if raw_att_ids is None:
                        attachment_ids: list[str] = []
                    elif not isinstance(raw_att_ids, list) or not all(isinstance(x, str) for x in raw_att_ids):
                        self._send_json({"error": "attachment_ids must be a list of strings"}, 400)
                        return
                    else:
                        attachment_ids = raw_att_ids
                    raw_ephem = body.get("ephemeral_env")
                    if raw_ephem not in (None, {}):
                        if not self._require_owner():
                            return
                    ephem_env = _parse_ephemeral_env(raw_ephem)
                    task = app.db.create_task(
                        project_id=pid,
                        prompt=prompt,
                        title=str(body.get("title", "")),
                        mode=str(body.get("mode", "ship")),
                        backend=str(body.get("backend", "")),
                        model=str(body.get("model", "")),
                        effort=str(body.get("effort", "")),
                        created_by=self._actor(),
                        attachment_ids=attachment_ids,
                    )
                    if ephem_env:
                        app.runner.set_ephemeral_env(task["id"], ephem_env)
                    app.runner.enqueue(task["id"], skip_clarify=bool(body.get("skip_clarify", False)))
                    self._send_json({"ok": True, "task": task}, 201)
                    return

                if path == "/api/tasks/summarize-all":
                    force = bool(body.get("force", False))
                    candidate_ids = [
                        t["id"]
                        for t in app.db.list_tasks(limit=50)
                        if t["status"] in ("ready", "shipped") and (force or not t.get("summary_json"))
                    ]
                    if candidate_ids:
                        def _bg_summarize_all(ids: list[str], force_flag: bool) -> None:
                            for tid in ids:
                                if app.runner._shutting_down.is_set():
                                    break
                                try:
                                    app.runner.summarize_task_sync(tid, force=force_flag)
                                except Exception:
                                    pass

                        try:
                            app.runner._ops_pool.submit(_bg_summarize_all, candidate_ids, force)
                        except RuntimeError:
                            self._send_json({"ok": False, "error": "Server is shutting down"}, 503)
                            return
                    self._send_json({"ok": True, "queued": len(candidate_ids), "task_ids": candidate_ids}, 202)
                    return

                if path == "/api/tasks/archive-completed":
                    pid_opt = str(body.get("project_id") or "").strip() or None
                    older_raw = body.get("older_than_hours")
                    older_h: float | None = None
                    if older_raw is not None and older_raw != "":
                        if isinstance(older_raw, bool):
                            self._send_json({"error": "older_than_hours must be a finite number"}, 400)
                            return
                        try:
                            older_h = float(older_raw)
                        except (TypeError, ValueError):
                            self._send_json({"error": "older_than_hours must be a finite number"}, 400)
                            return
                        if not math.isfinite(older_h) or older_h < 0:
                            self._send_json({"error": "older_than_hours must be a finite non-negative number"}, 400)
                            return
                    keep_raw = body.get("keep_recent")
                    if keep_raw is not None and keep_raw != "":
                        if isinstance(keep_raw, bool):
                            self._send_json({"error": "keep_recent must be an integer"}, 400)
                            return
                        try:
                            keep_n = int(keep_raw)
                        except (TypeError, ValueError):
                            self._send_json({"error": "keep_recent must be an integer"}, 400)
                            return
                    else:
                        keep_n = 0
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
                    if not self._require_owner():
                        return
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
            except _HttpError as exc:
                if not getattr(self, "_response_started", False):
                    self._send_json({"error": exc.message}, exc.status)
            except ValueError as exc:
                if not getattr(self, "_response_started", False):
                    self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                self._handle_internal_error(exc)

        def do_PATCH(self) -> None:
            self._response_started = False
            self._body_drained = False
            path = urlparse(self.path).path
            try:
                if self._reject_ambiguous_framing():
                    return
                if not self._check_csrf(require_json_ct=True):
                    return
                body = self._read_json()
                if path.startswith("/api/projects/"):
                    if any(k not in _GUEST_ALLOWED_PROJECT_PATCH_FIELDS for k in body):
                        if not self._require_owner():
                            return
                    sanitized_body = {
                        k: v for k, v in body.items() if k not in _INTERNAL_PROJECT_RELEASE_FIELDS
                    }
                    pid = path[len("/api/projects/") :].strip("/")
                    proj = app.db.update_project(pid, sanitized_body)
                    if not proj:
                        self._send_json({"error": "Project not found"}, 404)
                        return
                    self._send_json({"ok": True, "project": proj})
                    return
                self._send_json({"error": "Not found"}, 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
                return
            except _HttpError as exc:
                if not getattr(self, "_response_started", False):
                    self._send_json({"error": exc.message}, exc.status)
            except ValueError as exc:
                if not getattr(self, "_response_started", False):
                    self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                self._handle_internal_error(exc)

        def do_DELETE(self) -> None:
            self._response_started = False
            self._body_drained = False
            path = urlparse(self.path).path
            try:
                if self._reject_ambiguous_framing():
                    return
                if not self._check_csrf(require_json_ct=False):
                    return
                if path.startswith("/api/learnings/"):
                    if not self._require_owner():
                        return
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
                self._handle_internal_error(exc)

        def _handle_transcribe(self, qs: dict[str, list[str]]) -> None:
            _handle_transcribe_request(self, qs)

        def _handle_sse(self, qs: dict[str, list[str]] | None = None) -> None:
            _handle_sse_stream(self, app, qs)

        def _serve_static(self, req_path: str, *, head_only: bool = False) -> None:
            _serve_static_file(self, app, req_path, head_only=head_only)

    return Handler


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
        setattr(self._tcp, "is_unix_socket", False)
        self.port = self._tcp.server_address[1]
        t_tcp = threading.Thread(target=self._tcp.serve_forever, name="wb-tcp", daemon=True)
        t_tcp.start()
        self._threads.append(t_tcp)

        if self.unix_socket is not None:
            parent_dir = self.unix_socket.parent
            parent_dir.mkdir(parents=True, exist_ok=True)
            if parent_dir.resolve() not in (Path("/"), Path("/tmp"), Path("/var/tmp"), Path("/private/tmp")):
                try:
                    os.chmod(parent_dir, stat.S_IRWXU)
                except OSError:
                    pass
            if self.unix_socket.exists():
                self.unix_socket.unlink()
            self._unix = _ThreadingUnixStreamServer(str(self.unix_socket), self._handler_cls)
            setattr(self._unix, "is_unix_socket", True)
            # Restrict Unix socket to owner (0600); root tailscaled can still connect, other local users cannot.
            os.chmod(self.unix_socket, stat.S_IRUSR | stat.S_IWUSR)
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
        self.app.db.close_subscribers()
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
        self.app.db.close_subscribers()
        self.app.db.close()
