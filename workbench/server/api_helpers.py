"""HTTP compression, host/CSRF validation, bounded commit diffs, and socket server helpers."""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import json
import mimetypes
import os
import platform
import queue
import re
import selectors
import shutil
import socket
import socketserver
import subprocess
import sys
import time
import unicodedata
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .db import EventQueue
from .transcribe import (
    MAX_AUDIO_BYTES,
    TranscriptionError,
    decode_json_audio_payload,
    parse_multipart_upload,
    transcribe_audio,
)


class _HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
_DISCONNECT_ERRNOS = frozenset({errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED, errno.EBADF})
_SAFE_INLINE_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_SAFE_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$")
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FORBIDDEN_EPHEMERAL_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "SHELL",
        "USER",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "NODE_OPTIONS",
        "NODE_PATH",
        "NODE_EXTRA_CA_CERTS",
        "NODE_TLS_REJECT_UNAUTHORIZED",
        "DOTNET_STARTUP_HOOKS",
        "RUBYOPT",
        "RUBYLIB",
        "PERL5OPT",
        "PERL5LIB",
        "BASH_ENV",
        "ENV",
        "ZDOTDIR",
        "PROMPT_COMMAND",
        "IFS",
        "SSH_AUTH_SOCK",
        "CLAUDECODE",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "ANTHROPIC_BASE_URL",
        "OPENAI_BASE_URL",
        "GOOGLE_GEMINI_BASE_URL",
        "GEMINI_API_BASE",
        "GH_CONFIG_DIR",
        "GH_HOST",
        "XDG_CONFIG_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
    }
)
_FORBIDDEN_EPHEMERAL_ENV_PREFIXES: tuple[str, ...] = ("LD_", "DYLD_", "GIT_")
_GUEST_ALLOWED_PROJECT_PATCH_FIELDS = frozenset(
    {
        "default_backend",
        "default_model",
        "default_effort",
    }
)
_INTERNAL_PROJECT_RELEASE_FIELDS = frozenset(
    {
        "release_status",
        "release_pr_url",
        "release_pending_count",
        "release_last_commit",
        "release_last_at",
        "release_error",
        "release_detail",
        "release_started_at",
    }
)
_ADMIN_PROJECT_MUTATION_FIELDS = frozenset(
    {
        "ship_mode",
        "release_branch",
        "release_mode",
        "default_branch",
        "instructions",
        "verify_cmd",
        "deploy_cmd",
        "path",
        "archived",
        "repo_slug",
        "name",
        "stack",
    }
)
_COMPRESS_MIN_BYTES = 512
_SSE_WRITE_TIMEOUT_SECONDS = 15.0
_COMMIT_DIFF_MAX_BYTES = 256 * 1024
_COMMIT_DIFF_TIMEOUT_SECONDS = 15.0
_NON_COMPRESSIBLE_MIMES = frozenset(
    {
        "application/octet-stream",
        "application/gzip",
        "application/x-gzip",
        "application/zip",
        "application/pdf",
        "font/woff",
        "font/woff2",
    }
)


_VALID_EFFORTS = frozenset({"", "minimal", "low", "medium", "high", "xhigh", "max"})


def _validate_settings_patch(body: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize known Global Defaults fields while preserving other setting keys."""
    out: dict[str, Any] = {}
    for raw_k, v in body.items():
        if not isinstance(raw_k, str) or not raw_k.strip():
            raise ValueError("Setting key must be a non-empty string")
        k = raw_k.strip()
        if k == "default_backend":
            if not isinstance(v, str) or not v.strip():
                raise ValueError("default_backend must be a non-empty string")
            out[k] = v.strip()
        elif k == "default_model":
            if not isinstance(v, str):
                raise ValueError("default_model must be a string")
            out[k] = v.strip()
        elif k == "default_effort":
            if not isinstance(v, str):
                raise ValueError("default_effort must be a string")
            clean_eff = v.strip().lower()
            if clean_eff not in _VALID_EFFORTS:
                raise ValueError(f"Invalid default_effort: {v!r}")
            out[k] = clean_eff
        elif k == "max_parallel_tasks":
            if isinstance(v, bool):
                raise ValueError("max_parallel_tasks must be an integer between 1 and 16")
            if isinstance(v, int):
                n = v
            elif isinstance(v, str) and v.strip().isascii() and v.strip().isdigit():
                n = int(v.strip())
            else:
                raise ValueError("max_parallel_tasks must be an integer between 1 and 16")
            if not (1 <= n <= 16):
                raise ValueError("max_parallel_tasks must be an integer between 1 and 16")
            out[k] = n
        elif k in ("auto_clarify", "auto_decompose"):
            if not isinstance(v, bool):
                raise ValueError(f"{k} must be a boolean")
            out[k] = v
        else:
            out[k] = v
    return out


def _is_compressible_mime(content_type: str) -> bool:
    base = (content_type or "").split(";", 1)[0].strip().lower()
    if not base or base in _NON_COMPRESSIBLE_MIMES:
        return False
    if base.startswith("image/"):
        return base == "image/svg+xml"
    if base.startswith(("audio/", "video/")):
        return False
    return True


def _header_accepts_gzip(accept_encoding: str) -> bool:
    raw = (accept_encoding or "").strip()
    if not raw:
        return False
    for part in raw.split(","):
        tokens = [t.strip().lower() for t in part.split(";") if t.strip()]
        if not tokens or tokens[0] != "gzip":
            continue
        q_val = 1.0
        for param in tokens[1:]:
            if param.startswith("q="):
                try:
                    q_val = float(param[2:].strip())
                except ValueError:
                    q_val = 1.0
        if q_val > 0.0:
            return True
    return False


def _is_disconnect_error(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    if isinstance(exc, _DISCONNECT_ERRORS):
        return True
    if isinstance(exc, OSError) and exc.errno in _DISCONNECT_ERRNOS:
        return True
    return False


def _validate_mime(raw: Any) -> str:
    """Strictly validate an attachment MIME type (reject CRLF, params, control chars)."""
    if not isinstance(raw, str):
        raise ValueError("Invalid attachment MIME type")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch == ";" for ch in raw):
        raise ValueError("Invalid attachment MIME type")
    norm = raw.strip().lower()
    if not _SAFE_MIME_RE.fullmatch(norm):
        raise ValueError("Invalid attachment MIME type")
    return norm


def _sanitize_mime_for_serve(raw: Any) -> str:
    """Return validated MIME type for serving or safe application/octet-stream fallback."""
    try:
        return _validate_mime(raw)
    except ValueError:
        return "application/octet-stream"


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
    ascii_only = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r'[\x00-\x1f\x7f"\\/;]+', "_", ascii_only).strip(" ._")
    return cleaned[:120] or "attachment"


def _parse_host_and_port(raw_host: str) -> tuple[str, int | None]:
    """Parse an HTTP Host header into (lowercase_hostname, optional_port), returning ('', None) if malformed."""
    h = (raw_host or "").strip()
    if not h or any(ch.isspace() or ord(ch) < 32 or ch in ("/", "@", "\\", ",") for ch in h):
        return "", None
    if h.startswith("["):
        end = h.find("]")
        if end <= 1:
            return "", None
        host = h[1:end].lower()
        rest = h[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return "", None
        port_str = rest[1:]
        if not (port_str.isascii() and port_str.isdigit()):
            return "", None
        port = int(port_str)
        if not (1 <= port <= 65535):
            return "", None
        return host, port
    if ":" in h:
        parts = h.split(":")
        if len(parts) != 2 or not parts[0]:
            return "", None
        port_str = parts[1]
        if not (port_str.isascii() and port_str.isdigit()):
            return "", None
        port = int(port_str)
        if not (1 <= port <= 65535):
            return "", None
        return parts[0].lower(), port
    return h.lower(), None


def _extract_host_without_port(raw_host: str) -> str:
    host, _ = _parse_host_and_port(raw_host)
    if host:
        return host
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


def _is_forbidden_ephemeral_env_key(key: str) -> bool:
    ku = (key or "").upper()
    return ku in _FORBIDDEN_EPHEMERAL_ENV_KEYS or ku.startswith(_FORBIDDEN_EPHEMERAL_ENV_PREFIXES)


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
        if _is_forbidden_ephemeral_env_key(k):
            raise ValueError(f"Forbidden environment variable name: {k}")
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


def _commit_range_diff(repo: Path, base: str, head: str) -> dict[str, Any]:
    empty = {"files": [], "stat": "", "diff": "", "commits": [], "additions": 0, "deletions": 0}
    clean_base = (base or "").strip()
    clean_head = (head or "").strip()
    if (
        not repo.is_dir()
        or not clean_base
        or not clean_head
        or clean_base.startswith("-")
        or clean_head.startswith("-")
    ):
        return empty
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    rev_range = f"{clean_base}..{clean_head}"
    try:
        numstat_cp = subprocess.run(
            ["git", "-C", str(repo), "diff", "--numstat", rev_range, "--"],
            capture_output=True,
            text=True,
            timeout=_COMMIT_DIFF_TIMEOUT_SECONDS,
            env=git_env,
        )
        numstat = numstat_cp.stdout.splitlines() if numstat_cp.returncode == 0 else []
    except Exception:
        numstat = []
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

    diff_chunks: list[bytes] = []
    total_read = 0
    truncated = False
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "diff", rev_range, "--"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=git_env,
    )
    sel = selectors.DefaultSelector()
    try:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        sel.register(fd, selectors.EVENT_READ)
        deadline = time.monotonic() + _COMMIT_DIFF_TIMEOUT_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                truncated = True
                proc.kill()
                break
            ready = sel.select(timeout=min(0.25, remaining))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 16384)
            if not chunk:
                break
            need = (_COMMIT_DIFF_MAX_BYTES + 1) - total_read
            if len(chunk) >= need:
                diff_chunks.append(chunk[:need])
                total_read += need
                truncated = True
                proc.kill()
                break
            diff_chunks.append(chunk)
            total_read += len(chunk)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    finally:
        try:
            sel.close()
        except Exception:
            pass
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception:
                pass

    diff_bytes = b"".join(diff_chunks)
    if len(diff_bytes) > _COMMIT_DIFF_MAX_BYTES:
        truncated = True
        diff_bytes = diff_bytes[:_COMMIT_DIFF_MAX_BYTES]
    diff_text = diff_bytes.decode("utf-8", errors="replace")

    try:
        log_cp = subprocess.run(
            ["git", "-C", str(repo), "log", rev_range, "--pretty=format:%h|%s|%an|%ar", "--"],
            capture_output=True,
            text=True,
            timeout=_COMMIT_DIFF_TIMEOUT_SECONDS,
            env=git_env,
        )
        log_raw = log_cp.stdout.splitlines() if log_cp.returncode == 0 else []
    except Exception:
        log_raw = []
    commits = []
    for line in log_raw:
        p = line.split("|", 3)
        if len(p) == 4:
            commits.append({"sha": p[0], "subject": p[1], "author": p[2], "when": p[3]})
    return {
        "head": clean_head,
        "base": clean_base,
        "files": files,
        "stat": "",
        "diff": diff_text,
        "truncated": truncated,
        "commits": commits,
        "additions": add_t,
        "deletions": del_t,
    }


def _reject_ambiguous_framing_request(handler: Any, *, head_only: bool = False) -> bool:
    """Reject duplicate Content-Length or Transfer-Encoding + Content-Length per RFC 9112."""
    te_vals = [v.strip() for v in (handler.headers.get_all("Transfer-Encoding") or []) if (v or "").strip()]
    cl_vals = handler.headers.get_all("Content-Length") or []
    if (te_vals and cl_vals) or len(cl_vals) > 1:
        handler.close_connection = True
        if head_only:
            handler._send_bytes(b"", "application/json; charset=utf-8", status=400, head_only=True)
        else:
            msg = (
                "Conflicting Transfer-Encoding and Content-Length headers"
                if (te_vals and cl_vals)
                else "Duplicate Content-Length header"
            )
            handler._send_json({"error": msg}, 400)
        return True
    return False


def _check_csrf_request(handler: Any, *, require_json_ct: bool = False, allow_transcribe_ct: bool = False) -> bool:
    """Strict Host/Origin & Content-Type CSRF validation on mutating requests."""
    host_vals = handler.headers.get_all("Host") or []
    if len(host_vals) > 1:
        handler.close_connection = True
        handler._send_json({"error": "Invalid Host header"}, 400)
        return False
    raw_host = (host_vals[0] if host_vals else "").strip()
    host_name, host_port = _parse_host_and_port(raw_host)
    is_tailscale_proxy = handler._is_unix_request()

    if raw_host and not host_name:
        handler.close_connection = True
        handler._send_json({"error": "Invalid Host header"}, 400)
        return False

    if host_name and not is_tailscale_proxy and not _is_allowed_local_or_tailscale_host(host_name):
        handler.close_connection = True
        handler._send_json({"error": "Forbidden Host header"}, 403)
        return False

    expected_host, expected_port = host_name, host_port
    if is_tailscale_proxy:
        xfh_vals = handler.headers.get_all("X-Forwarded-Host") or []
        if len(xfh_vals) > 1:
            handler.close_connection = True
            handler._send_json({"error": "Forbidden cross-origin request"}, 403)
            return False
        if len(xfh_vals) == 1:
            raw_xfh = (xfh_vals[0] or "").strip()
            if raw_xfh:
                xfh_host, xfh_port = _parse_host_and_port(raw_xfh)
                if not xfh_host:
                    handler.close_connection = True
                    handler._send_json({"error": "Forbidden cross-origin request"}, 403)
                    return False
                expected_host, expected_port = xfh_host, xfh_port

    origin_vals = handler.headers.get_all("Origin") or []
    if len(origin_vals) > 1:
        handler.close_connection = True
        handler._send_json({"error": "Forbidden cross-origin request"}, 403)
        return False
    origin = (origin_vals[0] if origin_vals else "").strip()
    if origin:
        parsed_origin = urlparse(origin)
        scheme = (parsed_origin.scheme or "").lower()
        origin_host = (parsed_origin.hostname or "").strip().lower()
        try:
            origin_port = parsed_origin.port
        except ValueError:
            handler.close_connection = True
            handler._send_json({"error": "Forbidden cross-origin request"}, 403)
            return False
        if scheme not in ("http", "https") or not origin_host or not expected_host:
            handler.close_connection = True
            handler._send_json({"error": "Forbidden cross-origin request"}, 403)
            return False
        default_port = 443 if scheme == "https" else 80
        origin_eff_port = origin_port if origin_port is not None else default_port
        expected_eff_port = expected_port if expected_port is not None else default_port
        if origin_host != expected_host or origin_eff_port != expected_eff_port:
            handler.close_connection = True
            handler._send_json({"error": "Forbidden cross-origin request"}, 403)
            return False
        if not is_tailscale_proxy and not _is_allowed_local_or_tailscale_host(origin_host):
            handler.close_connection = True
            handler._send_json({"error": "Forbidden cross-origin request"}, 403)
            return False

    if require_json_ct:
        base_ctype = (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if allow_transcribe_ct:
            ct_ok = (
                base_ctype in ("application/json", "multipart/form-data", "application/octet-stream")
                or base_ctype.startswith("audio/")
            )
        else:
            ct_ok = base_ctype == "application/json"
        if not ct_ok:
            handler.close_connection = True
            handler._send_json({"error": "Content-Type must be application/json"}, 403)
            return False
    return True


def _handle_head_request(handler: Any, app: Any, path: str) -> None:
    if path == "/api/profile":
        handler._send_no_content()
        return
    if path in (
        "/api/health",
        "/api/bootstrap",
        "/api/insights",
        "/api/quotas",
        "/api/backends",
        "/api/transcribe/status",
        "/api/settings",
        "/api/learnings",
        "/api/projects",
        "/api/tasks",
        "/api/ask",
        "/api/events",
    ):
        ctype = "text/event-stream; charset=utf-8" if path == "/api/events" else "application/json; charset=utf-8"
        handler._send_bytes(b"", ctype, status=200, head_only=True)
        return
    if path == "/api/projects/scan":
        status = 200 if handler._is_owner() else 403
        handler._send_bytes(b"", "application/json; charset=utf-8", status=status, head_only=True)
        return
    if path.startswith("/api/ask/"):
        aid = path[len("/api/ask/") :].strip("/")
        ok = "/" not in aid and bool(app.db.get_ask_thread(aid, include_messages=False))
        handler._send_bytes(b"", "application/json; charset=utf-8", status=200 if ok else 404, head_only=True)
        return
    if path.startswith("/api/tasks/") and path.endswith("/diff"):
        tid = path[len("/api/tasks/") : -len("/diff")].strip("/")
        ok = "/" not in tid and bool(app.db.get_task(tid))
        handler._send_bytes(b"", "application/json; charset=utf-8", status=200 if ok else 404, head_only=True)
        return
    if path.startswith("/api/tasks/"):
        tid = path[len("/api/tasks/") :].strip("/")
        ok = "/" not in tid and bool(app.db.get_task(tid))
        handler._send_bytes(b"", "application/json; charset=utf-8", status=200 if ok else 404, head_only=True)
        return
    if path.startswith("/api/attachments/"):
        aid = path[len("/api/attachments/") :].strip("/")
        att = app.db.get_attachment(aid) if "/" not in aid else None
        if not att or not Path(att["path"]).is_file():
            handler._send_bytes(b"", "application/json; charset=utf-8", status=404, head_only=True)
            return
        safe_mime = _sanitize_mime_for_serve(att.get("mime", ""))
        handler._send_bytes(
            Path(att["path"]).read_bytes(),
            safe_mime,
            status=200,
            cache="private, max-age=86400",
            extra_headers={"X-Content-Type-Options": "nosniff"},
            head_only=True,
        )
        return
    if path == "/api" or path.startswith("/api/"):
        handler._send_bytes(b"", "application/json; charset=utf-8", status=404, head_only=True)
        return
    _serve_static_file(handler, app, path, head_only=True)


def _handle_transcribe_request(handler: Any, qs: dict[str, list[str]]) -> None:
    try:
        te_vals = [v.strip() for v in (handler.headers.get_all("Transfer-Encoding") or []) if (v or "").strip()]
        cl_vals = handler.headers.get_all("Content-Length") or []
        if te_vals and cl_vals:
            handler.close_connection = True
            handler._send_json({"ok": False, "error": "Conflicting Transfer-Encoding and Content-Length headers"}, 400)
            return
        if te_vals:
            handler.close_connection = True
            handler._send_json({"ok": False, "error": "Transfer-Encoding is not supported"}, 501)
            return
        if len(cl_vals) > 1:
            handler.close_connection = True
            handler._send_json({"ok": False, "error": "Duplicate Content-Length header"}, 400)
            return
        if not cl_vals:
            handler.close_connection = True
            handler._send_json({"ok": False, "error": "Content-Length header is required"}, 411)
            return
        clean_cl = (cl_vals[0] or "").strip()
        if not (clean_cl.isascii() and clean_cl.isdigit()):
            handler.close_connection = True
            handler._send_json({"ok": False, "error": "Invalid Content-Length header"}, 400)
            return
        length = int(clean_cl)
        if length <= 0:
            handler._body_drained = True
            handler._send_json({"ok": False, "error": "Audio payload is empty"}, 400)
            return
        if length > MAX_AUDIO_BYTES:
            handler.close_connection = True
            handler._send_json({"ok": False, "error": "Audio payload too large (max 25 MiB)"}, 413)
            return

        raw = handler.rfile.read(length)
        if len(raw) != length:
            handler.close_connection = True
            handler._send_json({"ok": False, "error": "Incomplete audio payload"}, 400)
            return
        handler._body_drained = True
        ctype = (handler.headers.get("Content-Type") or "").strip()
        base_ctype = ctype.split(";", 1)[0].strip().lower()

        if base_ctype.startswith("audio/") or base_ctype == "application/octet-stream":
            audio_bytes = raw
            mime = (handler.headers.get("X-Audio-Mime") or ctype).strip()
            filename = (handler.headers.get("X-Audio-Filename") or qs.get("filename", [""])[0]).strip()
            model = qs.get("model", [""])[0].strip()
            language = qs.get("language", [""])[0].strip()
        elif base_ctype == "multipart/form-data":
            audio_bytes, mime, filename, model, language = parse_multipart_upload(ctype, raw)
        else:
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                handler._send_json({"ok": False, "error": "Invalid JSON body"}, 400)
                return
            audio_bytes, mime, filename, model, language = decode_json_audio_payload(body)

        result = transcribe_audio(
            audio_bytes,
            mime=mime,
            filename=filename,
            model=model,
            language=language,
        )
        handler._send_json(result, 200)
    except TranscriptionError as exc:
        handler._send_json({"ok": False, "error": exc.message}, exc.status_code)
    except ValueError as exc:
        handler._send_json({"ok": False, "error": str(exc)}, 400)


def _handle_sse_stream(handler: Any, app: Any, qs: dict[str, list[str]] | None = None) -> None:
    over_limit = False
    with app._sse_lock:
        if app._sse_count >= app._sse_max:
            over_limit = True
        else:
            app._sse_count += 1
    if over_limit:
        handler.close_connection = True
        handler._send_bytes(
            json.dumps({"error": "Too many concurrent SSE connections"}).encode("utf-8"),
            "application/json; charset=utf-8",
            status=503,
            extra_headers={"Retry-After": "5", "Connection": "close"},
        )
        return

    q: EventQueue | None = None
    try:
        handler.close_connection = True
        try:
            handler.connection.settimeout(_SSE_WRITE_TIMEOUT_SECONDS)
        except OSError:
            pass
        try:
            if handler.connection.family in (socket.AF_INET, socket.AF_INET6):
                handler.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass

        raw_last_id = (handler.headers.get("Last-Event-ID") or "").strip()
        if not raw_last_id and qs:
            raw_last_id = (qs.get("last_event_id", [""])[0] or "").strip()
        if raw_last_id.isascii() and raw_last_id.isdigit():
            try:
                last_seq = int(raw_last_id)
            except ValueError:
                last_seq = 0
        else:
            last_seq = 0

        q = EventQueue(maxsize=256)
        app.db.subscribe(q)
        handler.send_response(HTTPStatus.OK)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.send_header("X-Accel-Buffering", "no")
        handler.end_headers()
        handler.wfile.write(b": connected\n\n")
        hello_ev = {
            "seq": 0,
            "kind": "server.hello",
            "task_id": "",
            "project_id": "",
            "payload": {"ui_version": app.ui_version},
            "created_at": "",
        }
        handler.wfile.write(f"event: server.hello\ndata: {json.dumps(hello_ev)}\n\n".encode("utf-8"))
        sent_max_seq = last_seq
        if last_seq > 0:
            replayed = app.db.list_events_since(last_seq, limit=200)
            for ev in replayed:
                seq = int(ev.get("seq") or 0)
                id_line = f"id: {seq}\n" if seq > 0 else ""
                frame = f"{id_line}event: {ev['kind']}\ndata: {json.dumps(ev)}\n\n".encode("utf-8")
                handler.wfile.write(frame)
                if seq > sent_max_seq:
                    sent_max_seq = seq
            if len(replayed) == 200 and app.db.latest_event_seq() > sent_max_seq:
                resync_ev = {
                    "seq": 0,
                    "kind": "server.resync",
                    "task_id": "",
                    "project_id": "",
                    "payload": {"reason": "replay_truncated", "last_seq": sent_max_seq},
                    "created_at": "",
                }
                handler.wfile.write(f"event: server.resync\ndata: {json.dumps(resync_ev)}\n\n".encode("utf-8"))
        handler.wfile.flush()
        while True:
            try:
                ev = q.get(timeout=15)
                if ev is None:
                    handler.close_connection = True
                    break
                seq = int(ev.get("seq") or 0)
                if seq > 0 and seq <= sent_max_seq:
                    continue
                if seq > sent_max_seq:
                    sent_max_seq = seq
                id_line = f"id: {seq}\n" if seq > 0 else ""
                frame = f"{id_line}event: {ev['kind']}\ndata: {json.dumps(ev)}\n\n".encode("utf-8")
                handler.wfile.write(frame)
                handler.wfile.flush()
            except queue.Empty:
                handler.wfile.write(b": ping\n\n")
                handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
        handler.close_connection = True
    finally:
        if q is not None:
            app.db.unsubscribe(q)
        with app._sse_lock:
            app._sse_count = max(0, app._sse_count - 1)


def _serve_static_file(handler: Any, app: Any, req_path: str, *, head_only: bool = False) -> None:
    static_root = app.static_dir.resolve()
    rel = req_path.lstrip("/")
    is_asset_path = rel == "assets" or rel.startswith("assets/")

    candidate = (static_root / rel).resolve() if rel else (static_root / "index.html").resolve()
    in_root = candidate.is_relative_to(static_root)

    if is_asset_path:
        if not in_root or not candidate.is_file():
            handler._send_bytes(b"Not Found", "text/plain; charset=utf-8", 404, head_only=head_only)
            return
    elif not in_root or not candidate.is_file():
        candidate = static_root / "index.html"

    if not candidate.is_file():
        handler._send_bytes(
            b"<h1>Workbench UI not built yet</h1><p>Run <code>npm run build</code> in <code>workbench/web</code>.</p>",
            "text/html; charset=utf-8",
            503,
            head_only=head_only,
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
    handler._send_bytes(candidate.read_bytes(), content_type, cache=cache, head_only=head_only)
