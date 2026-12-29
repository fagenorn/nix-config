"""HTTP compression, host/CSRF validation, bounded commit diffs, and socket server helpers."""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import os
import platform
import re
import selectors
import shutil
import socket
import socketserver
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
_DISCONNECT_ERRNOS = frozenset({errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED, errno.EBADF})
_SAFE_INLINE_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ADMIN_PROJECT_MUTATION_FIELDS = frozenset({"verify_cmd", "deploy_cmd", "path"})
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
