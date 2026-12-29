"""Local zero-cost voice-to-text via eleven-m5 oMLX (/v1/audio/transcriptions).

Fast path: if the browser uploads 16 kHz mono PCM WAV directly as raw binary
(`Content-Type: audio/wav`), bytes are forwarded straight to oMLX with zero
base64 overhead and zero ffmpeg subprocess latency. Non-WAV containers
(WebM/Opus, MP4/AAC, Ogg) fall back to ffmpeg transcoding into 16 kHz mono WAV.
"""

from __future__ import annotations

import array
import base64
from collections import OrderedDict
from email.parser import BytesParser
from email.policy import default as email_policy
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave

DEFAULT_OMLX_URL = "http://127.0.0.1:8000"
DEFAULT_STT_MODEL = "parakeet-v3"
DEFAULT_STT_MODEL_ID = "parakeet-tdt-0.6b-v3"
MAX_AUDIO_BYTES = 25 * 1024 * 1024
LONG_WAV_CHUNK_SECONDS = 22.0
LONG_WAV_OVERLAP_SECONDS = 1.0
LONG_WAV_SEARCH_WINDOW_SECONDS = 4.0

DOWNLOADING_MESSAGE = "Voice model is finishing its one-time download — try again in a moment."

_MODEL_ALIASES: dict[str, tuple[str, ...]] = {
    "parakeet-v3": (DEFAULT_STT_MODEL_ID, DEFAULT_STT_MODEL),
    "parakeet-tdt-0.6b-v3": (DEFAULT_STT_MODEL_ID, DEFAULT_STT_MODEL),
    "mlx-community/parakeet-tdt-0.6b-v3": (DEFAULT_STT_MODEL_ID, DEFAULT_STT_MODEL),
}

_LOCK_GUARD = threading.Lock()
_MAX_MODEL_LOCKS = 64
_MODEL_LOCKS: OrderedDict[tuple[str, str], threading.Lock] = OrderedDict()
_LOAD_POLL_INTERVAL_SECONDS = 0.2
_MAX_CLIP_RELOADS = 3

_DIRECT_FALLBACK_MIMES = frozenset({
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/mpeg",
    "audio/mp3",
    "audio/flac",
    "audio/x-flac",
})

_MIME_TO_EXT = {
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/webm": ".webm",
    "audio/mp4": ".m4a",
    "audio/m4a": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/flac": ".flac",
}


class TranscriptionError(RuntimeError):
    """Sanitized transcription failure with an HTTP status code."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def get_omlx_url() -> str:
    raw = os.environ.get("SWARM_OMLX_URL", "").strip()
    return (raw or DEFAULT_OMLX_URL).rstrip("/")


def get_stt_model() -> str:
    raw = os.environ.get("SWARM_STT_MODEL", "").strip()
    return raw or DEFAULT_STT_MODEL


def resolve_omlx_api_key(settings_path: Path | None = None) -> str:
    """Resolve the local oMLX API key from env or ~/.omlx/settings.json.

    Never logs or prints the key.
    """
    for env_name in ("SWARM_OMLX_API_KEY", "OMLX_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val

    candidate = settings_path if settings_path is not None else (Path.home() / ".omlx" / "settings.json")
    try:
        if candidate.is_file():
            parsed = json.loads(candidate.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                auth = parsed.get("auth")
                if isinstance(auth, dict):
                    key = auth.get("api_key")
                    if isinstance(key, str) and key.strip():
                        return key.strip()
    except (OSError, ValueError):
        pass
    return ""


def _scrub_secret(text: str, secret: str) -> str:
    if secret and len(secret) >= 4:
        return text.replace(secret, "[REDACTED]")
    return text


def is_wav_bytes(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _base_mime(mime: str) -> str:
    return (mime or "").split(";", 1)[0].strip().lower()


def _input_suffix(mime: str, filename: str) -> str:
    ext = Path(filename).suffix.lower() if filename else ""
    if ext and len(ext) <= 8 and ext[1:].isalnum():
        return ext
    return _MIME_TO_EXT.get(_base_mime(mime), ".webm")


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in ("/run/current-system/sw/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def transcode_to_wav(data: bytes, *, mime: str = "", filename: str = "") -> bytes:
    """Transcode arbitrary browser audio container to 16 kHz mono 16-bit PCM WAV via ffmpeg."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise TranscriptionError("ffmpeg is not available to transcode audio", status_code=503)

    suffix = _input_suffix(mime, filename)
    with tempfile.TemporaryDirectory(prefix="swarm-stt-") as tmpdir:
        in_path = Path(tmpdir) / f"input{suffix}"
        out_path = Path(tmpdir) / "output.wav"
        in_path.write_bytes(data)
        try:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(in_path),
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-f",
                    "wav",
                    "-acodec",
                    "pcm_s16le",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TranscriptionError("Audio conversion timed out", status_code=504) from exc
        except OSError as exc:
            raise TranscriptionError(f"Failed to invoke ffmpeg: {exc}", status_code=503) from exc

        if proc.returncode != 0 or not out_path.is_file():
            detail = (proc.stderr or "").strip().splitlines()
            msg = detail[-1] if detail else "invalid or unsupported audio"
            raise TranscriptionError(f"Audio conversion failed: {msg}", status_code=400)

        wav_bytes = out_path.read_bytes()
        if not wav_bytes:
            raise TranscriptionError("Audio conversion produced empty output", status_code=400)
        return wav_bytes


def prepare_audio_for_omlx(data: bytes, *, mime: str = "", filename: str = "") -> tuple[bytes, str, str]:
    """Return (bytes, filename, content_type) ready for oMLX /v1/audio/transcriptions.

    Only standard 16 kHz mono 16-bit PCM WAV skips ffmpeg; stereo, 24-bit, float32,
    and non-16 kHz WAVs are transcoded via ffmpeg.
    """
    parsed_wav = _parse_pcm16_mono_wav(data)
    if parsed_wav is not None and parsed_wav[0] == 16000:
        return data, "audio.wav", "audio/wav"

    if find_ffmpeg() is not None:
        wav_bytes = transcode_to_wav(data, mime=mime, filename=filename)
        return wav_bytes, "audio.wav", "audio/wav"

    base = _base_mime(mime)
    if base in _DIRECT_FALLBACK_MIMES or is_wav_bytes(data):
        out_mime = base if base in _DIRECT_FALLBACK_MIMES else "audio/wav"
        ext = _MIME_TO_EXT.get(out_mime, ".wav")
        return data, f"audio{ext}", out_mime

    raise TranscriptionError("ffmpeg is required to transcode non-WAV audio", status_code=503)


def encode_multipart_form(
    *,
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, str, bytes]],
) -> tuple[bytes, str]:
    """Build a standard multipart/form-data request body using only stdlib."""
    boundary = f"swarmstt-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    for field_name, fname, content_type, payload in files:
        safe_fname = (fname or "audio.wav").replace('"', "").replace("\r", "").replace("\n", "")
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fname}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        chunks.append(payload)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def parse_multipart_upload(content_type: str, body: bytes) -> tuple[bytes, str, str, str, str]:
    """Parse multipart/form-data body returning (audio_bytes, mime, filename, model, language)."""
    header_block = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = BytesParser(policy=email_policy).parsebytes(header_block + body)
    if not msg.is_multipart():
        raise TranscriptionError("Invalid multipart/form-data body", status_code=400)

    def _part_text(part: Any) -> str:
        try:
            content = part.get_content()
        except Exception:
            content = part.get_payload(decode=True)
        if isinstance(content, (bytes, bytearray)):
            return bytes(content).decode("utf-8", errors="replace").strip()
        return str(content or "").strip()

    audio_bytes = b""
    mime = ""
    filename = ""
    model = ""
    language = ""
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name == "file":
            audio_bytes = part.get_payload(decode=True) or b""
            mime = part.get_content_type() or ""
            filename = part.get_filename() or ""
        elif name == "model":
            model = _part_text(part)
        elif name == "language":
            language = _part_text(part)
    return audio_bytes, mime, filename, model, language


def decode_json_audio_payload(body: dict[str, Any]) -> tuple[bytes, str, str, str, str]:
    """Extract (audio_bytes, mime, filename, model, language) from a JSON body."""
    raw_b64 = str(body.get("audio_base64") or body.get("data_base64") or body.get("audio") or "").strip()
    mime = str(body.get("mime") or "").strip()
    filename = str(body.get("filename") or "").strip()
    model = str(body.get("model") or "").strip()
    language = str(body.get("language") or "").strip()

    if not raw_b64:
        raise TranscriptionError("Audio data is required", status_code=400)

    if raw_b64.startswith("data:") and "," in raw_b64:
        meta, raw_b64 = raw_b64.split(",", 1)
        if not mime:
            # data:audio/webm;codecs=opus;base64
            mime_part = meta[len("data:") :].split(";base64", 1)[0].strip()
            if mime_part:
                mime = mime_part

    try:
        audio_bytes = base64.b64decode(raw_b64, validate=False)
    except Exception as exc:
        raise TranscriptionError(f"Invalid base64 audio payload: {exc}", status_code=400) from exc

    return audio_bytes, mime, filename, model, language


def get_omlx_home(omlx_home: Path | None = None) -> Path:
    if omlx_home is not None:
        return Path(omlx_home)
    raw = os.environ.get("SWARM_OMLX_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".omlx"


def _canonical_model_name(requested: str) -> str:
    clean = (requested or DEFAULT_STT_MODEL).strip() or DEFAULT_STT_MODEL
    low = clean.lower()
    aliases = _MODEL_ALIASES.get(low)
    if aliases:
        return aliases[0].lower()
    if "/" in low:
        tail = low.rsplit("/", 1)[-1]
        aliases_tail = _MODEL_ALIASES.get(tail)
        if aliases_tail:
            return aliases_tail[0].lower()
    return low


def _get_model_lock(url: str, model: str) -> threading.Lock:
    key = (url.rstrip("/"), _canonical_model_name(model))
    with _LOCK_GUARD:
        lock = _MODEL_LOCKS.get(key)
        if lock is not None:
            _MODEL_LOCKS.move_to_end(key)
            return lock
        if len(_MODEL_LOCKS) >= _MAX_MODEL_LOCKS:
            for old_key in list(_MODEL_LOCKS.keys()):
                if not _MODEL_LOCKS[old_key].locked():
                    _MODEL_LOCKS.pop(old_key, None)
                    if len(_MODEL_LOCKS) < _MAX_MODEL_LOCKS:
                        break
        lock = threading.Lock()
        _MODEL_LOCKS[key] = lock
        return lock


def _candidate_model_names(requested: str) -> list[str]:
    clean = (requested or DEFAULT_STT_MODEL).strip() or DEFAULT_STT_MODEL
    out: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        n = name.strip()
        if not n:
            return
        low = n.lower()
        if low not in seen:
            seen.add(low)
            out.append(n)

    _add(clean)
    for alias in _MODEL_ALIASES.get(clean.lower(), ()):
        _add(alias)
    if "/" in clean:
        _add(clean.rsplit("/", 1)[-1])
    return out


def _find_model_dir_on_disk(candidates: list[str], omlx_home: Path) -> str | None:
    models_dir = omlx_home / "models"
    if not models_dir.is_dir():
        return None

    # Prefer canonical directory names (e.g. parakeet-tdt-0.6b-v3) over short aliases.
    ordered = sorted(
        candidates,
        key=lambda c: (0 if c == DEFAULT_STT_MODEL_ID else 1, -len(c)),
    )
    for name in ordered:
        direct = models_dir / name
        if direct.is_dir():
            return name

    cand_lower = {c.lower() for c in candidates}
    try:
        for child in sorted(models_dir.iterdir()):
            if not child.is_dir():
                continue
            if child.name.lower() in cand_lower:
                return child.name
            # Support nested org/model directories (e.g. mlx-community/parakeet-tdt-0.6b-v3)
            for grand in sorted(child.iterdir()):
                if grand.is_dir() and grand.name.lower() in cand_lower:
                    return f"{child.name}/{grand.name}"
    except OSError:
        pass
    return None


def _is_model_downloading_on_disk(candidates: list[str], omlx_home: Path) -> bool:
    if _find_model_dir_on_disk(candidates, omlx_home) is not None:
        return False
    downloads_dir = omlx_home / "downloads"
    if not downloads_dir.is_dir():
        return False

    cand_lower = {c.lower() for c in candidates}
    for name in candidates:
        if (downloads_dir / name).exists():
            return True
    try:
        for child in downloads_dir.iterdir():
            if child.name.lower() in cand_lower:
                return True
    except OSError:
        pass
    return False


def _omlx_json_request(
    url: str,
    *,
    method: str = "GET",
    api_key: str = "",
    body: bytes | None = None,
    content_type: str | None = None,
    timeout: float = 3.0,
) -> tuple[int, Any, str]:
    """Execute an HTTP request against oMLX, returning (status_code, parsed_json_or_None, error_detail)."""
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if content_type:
        headers["Content-Type"] = content_type
    elif body is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except ValueError:
                parsed = raw
            return int(resp.status), parsed, ""
    except urllib.error.HTTPError as exc:
        detail = ""
        parsed = None
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(err_body) if err_body.strip() else None
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                detail = str(parsed.get("detail") or parsed.get("error") or parsed.get("message") or "").strip()
            if not detail:
                detail = err_body.strip()
        except Exception:
            detail = str(exc.reason or "")
        return int(exc.code), parsed, _scrub_secret(detail[:240], api_key)
    except Exception as exc:
        return 0, None, _scrub_secret(str(exc), api_key)


def _match_model_entry(entry: dict[str, Any], cand_lower: set[str]) -> tuple[bool, str]:
    mid = str(entry.get("id") or entry.get("model_id") or "").strip()
    alias = str(entry.get("model_alias") or entry.get("alias") or "").strip()
    base_mid = mid.rsplit("/", 1)[-1] if "/" in mid else mid
    for value in (mid, alias, base_mid):
        if value and value.lower() in cand_lower:
            return True, mid or alias
    return False, ""


def discover_stt_model(
    *,
    omlx_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    omlx_home: Path | None = None,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """Query oMLX /v1/models/status, /v1/models, and ~/.omlx/models to resolve the STT model."""
    url = (omlx_url or get_omlx_url()).rstrip("/")
    effective_model = (model or get_stt_model()).strip() or DEFAULT_STT_MODEL
    secret = api_key if api_key is not None else resolve_omlx_api_key()
    home_dir = get_omlx_home(omlx_home)
    candidates = _candidate_model_names(effective_model)
    cand_lower = {c.lower() for c in candidates}

    on_disk_id = _find_model_dir_on_disk(candidates, home_dir)
    downloading = _is_model_downloading_on_disk(candidates, home_dir)

    status_endpoint_ok = False

    # 1. Query /v1/models/status first (includes hidden models like parakeet-tdt-0.6b-v3 and load state).
    code_st, data_st, err_st = _omlx_json_request(f"{url}/v1/models/status", api_key=secret, timeout=timeout)
    if code_st == 200 and isinstance(data_st, (dict, list)):
        status_endpoint_ok = True
        items = data_st.get("models") if isinstance(data_st, dict) else data_st
        if isinstance(items, list):
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                matched, resolved_id = _match_model_entry(entry, cand_lower)
                if matched:
                    raw_status = str(entry.get("status") or "").strip().lower()
                    loaded = bool(entry.get("loaded")) or raw_status in ("loaded", "ready")
                    is_loading = bool(entry.get("is_loading")) or raw_status == "loading"
                    return {
                        "found": True,
                        "resolved_id": resolved_id,
                        "loaded": loaded,
                        "is_loading": is_loading,
                        "on_disk_id": on_disk_id or "",
                        "downloading": False,
                        "status_endpoint_ok": True,
                        "status_endpoint_missing": False,
                        "status_codes": (code_st, 0),
                        "status_error": "",
                        "source": "status",
                    }

    # 2. Fallback: query OpenAI-compatible /v1/models.
    code_m, data_m, err_m = _omlx_json_request(f"{url}/v1/models", api_key=secret, timeout=timeout)
    if code_m == 200 and isinstance(data_m, (dict, list)):
        status_endpoint_ok = True
        if isinstance(data_m, dict):
            items = data_m.get("data") if isinstance(data_m.get("data"), list) else data_m.get("models")
        else:
            items = data_m
        if isinstance(items, list):
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                matched, resolved_id = _match_model_entry(entry, cand_lower)
                if matched:
                    raw_status = str(entry.get("status") or "").strip().lower()
                    # /v1/models often omits `loaded`; only claim loaded if explicitly reported.
                    loaded = bool(entry.get("loaded")) or raw_status in ("loaded", "ready")
                    is_loading = bool(entry.get("is_loading")) or raw_status == "loading"
                    return {
                        "found": True,
                        "resolved_id": resolved_id,
                        "loaded": loaded,
                        "is_loading": is_loading,
                        "on_disk_id": on_disk_id or "",
                        "downloading": False,
                        "status_endpoint_ok": True,
                        "status_endpoint_missing": False,
                        "status_codes": (code_st, code_m),
                        "status_error": "",
                        "source": "models",
                    }

    missing_codes = (404, 405, 501)
    status_endpoint_missing = (not status_endpoint_ok) and (code_st in missing_codes) and (code_m in missing_codes)
    return {
        "found": False,
        "resolved_id": "",
        "loaded": False,
        "is_loading": False,
        "on_disk_id": on_disk_id or "",
        "downloading": downloading,
        "status_endpoint_ok": status_endpoint_ok,
        "status_endpoint_missing": status_endpoint_missing,
        "status_codes": (code_st, code_m),
        "status_error": err_st or err_m,
        "source": "disk" if on_disk_id else "none",
    }


def _try_load_model(url: str, model_id: str, api_key: str, timeout: float) -> tuple[bool, int, str]:
    """Call POST /v1/models/{id}/load with fallback to POST /admin/api/models/{id}/load."""
    quoted = urllib.parse.quote(model_id, safe="")
    endpoints = (
        f"{url}/v1/models/{quoted}/load",
        f"{url}/admin/api/models/{quoted}/load",
    )
    last_code = 0
    last_err = ""
    for ep in endpoints:
        code, _parsed, err = _omlx_json_request(
            ep,
            method="POST",
            api_key=api_key,
            body=b"{}",
            timeout=timeout,
        )
        last_code, last_err = code, err
        if code in (200, 201, 202):
            return True, code, ""
        if code == 409:
            # Model is already loading concurrently in oMLX; treat as load-in-progress/ok.
            return True, code, err
        if code not in (404, 405, 501):
            break
    return False, last_code, last_err


def ensure_stt_model_loaded(
    *,
    model: str | None = None,
    omlx_url: str | None = None,
    api_key: str | None = None,
    omlx_home: Path | None = None,
    force: bool = False,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Ensure the configured STT model is discovered and loaded in oMLX.

    Serialized per (omlx_url, model) so concurrent requests never stampede reload/load.
    """
    url = (omlx_url or get_omlx_url()).rstrip("/")
    effective_model = (model or get_stt_model()).strip() or DEFAULT_STT_MODEL
    secret = api_key if api_key is not None else resolve_omlx_api_key()
    home_dir = get_omlx_home(omlx_home)
    candidates = _candidate_model_names(effective_model)

    lock = _get_model_lock(url, effective_model)
    with lock:
        load_deadline = time.monotonic() + max(0.2, float(timeout))
        if _is_model_downloading_on_disk(candidates, home_dir):
            return {
                "ok": False,
                "state": "downloading",
                "loaded": False,
                "model": effective_model,
                "resolved_id": "",
                "reloaded": False,
                "message": DOWNLOADING_MESSAGE,
            }

        rem_init = load_deadline - time.monotonic()
        info = discover_stt_model(
            omlx_url=url,
            model=effective_model,
            api_key=secret,
            omlx_home=home_dir,
            timeout=max(0.1, min(rem_init, 3.0)),
        )

        if info["found"] and info["loaded"] and not force:
            return {
                "ok": True,
                "state": "ready",
                "loaded": True,
                "model": effective_model,
                "resolved_id": info["resolved_id"],
                "reloaded": False,
                "message": "",
            }

        reloaded = False

        # If model isn't listed by oMLX yet (e.g. freshly downloaded to ~/.omlx/models/),
        # trigger a safe hot-reload without restarting oMLX or dropping active LLMs.
        if not info["found"] and (info["on_disk_id"] or force) and time.monotonic() < load_deadline:
            rem_reload = load_deadline - time.monotonic()
            r_code, _r_data, _r_err = _omlx_json_request(
                f"{url}/admin/api/reload",
                method="POST",
                api_key=secret,
                body=b"{}",
                timeout=max(0.1, min(rem_reload, 15.0)),
            )
            if r_code in (200, 201, 202, 204):
                reloaded = True
            rem_disc = load_deadline - time.monotonic()
            if rem_disc > 0:
                info = discover_stt_model(
                    omlx_url=url,
                    model=effective_model,
                    api_key=secret,
                    omlx_home=home_dir,
                    timeout=max(0.1, min(rem_disc, 3.0)),
                )
                if info["found"] and info["loaded"] and not force:
                    return {
                        "ok": True,
                        "state": "ready",
                        "loaded": True,
                        "model": effective_model,
                        "resolved_id": info["resolved_id"],
                        "reloaded": reloaded,
                        "message": "",
                    }

        def _ordered_load_ids(cur_info: dict[str, Any]) -> list[str]:
            ids: list[str] = []
            seen: set[str] = set()
            for item in (
                cur_info.get("resolved_id") or "",
                cur_info.get("on_disk_id") or "",
                *candidates,
            ):
                clean = str(item).strip()
                if clean and clean.lower() not in seen:
                    seen.add(clean.lower())
                    ids.append(clean)
            return ids

        def _finalize_load_result(
            target_id: str,
            code: int,
            did_reload: bool,
            deadline_ts: float,
            cur_info: dict[str, Any],
        ) -> dict[str, Any]:
            if code not in (202, 409):
                return {
                    "ok": True,
                    "state": "ready",
                    "loaded": True,
                    "model": effective_model,
                    "resolved_id": target_id,
                    "reloaded": did_reload,
                    "message": "",
                }
            if cur_info.get("status_endpoint_missing"):
                # Minimal server has no status endpoint to poll; avoid spinning until timeout.
                return {
                    "ok": True,
                    "state": "ready",
                    "loaded": True,
                    "model": effective_model,
                    "resolved_id": target_id,
                    "reloaded": did_reload,
                    "message": "",
                }
            # Asynchronous/in-progress load (202/409): poll discover_stt_model until loaded=True or timeout.
            while True:
                remaining = deadline_ts - time.monotonic()
                if remaining <= 0:
                    return {
                        "ok": False,
                        "state": "loading",
                        "loaded": False,
                        "model": effective_model,
                        "resolved_id": target_id,
                        "reloaded": did_reload,
                        "message": "Timed out waiting for local voice model to finish loading",
                    }
                polled = discover_stt_model(
                    omlx_url=url,
                    model=effective_model,
                    api_key=secret,
                    omlx_home=home_dir,
                    timeout=max(0.1, min(remaining, 2.0)),
                )
                if polled["found"] and polled["loaded"]:
                    return {
                        "ok": True,
                        "state": "ready",
                        "loaded": True,
                        "model": effective_model,
                        "resolved_id": polled["resolved_id"] or target_id,
                        "reloaded": did_reload,
                        "message": "",
                    }
                if polled.get("status_endpoint_missing"):
                    return {
                        "ok": True,
                        "state": "ready",
                        "loaded": True,
                        "model": effective_model,
                        "resolved_id": target_id,
                        "reloaded": did_reload,
                        "message": "",
                    }
                sleep_for = min(_LOAD_POLL_INTERVAL_SECONDS, max(0.0, deadline_ts - time.monotonic()))
                if sleep_for > 0:
                    time.sleep(sleep_for)

        last_err = ""
        for target_id in _ordered_load_ids(info):
            remaining = load_deadline - time.monotonic()
            if remaining <= 0:
                last_err = last_err or "Timed out waiting for local voice model to load"
                break
            ok, code, err = _try_load_model(url, target_id, secret, max(0.1, remaining))
            if ok:
                return _finalize_load_result(target_id, code, reloaded, load_deadline, info)
            last_err = err or (f"HTTP {code}" if code else "load failed")

        # Last-resort reload if we didn't reload yet and load returned 404/failure.
        if not reloaded and time.monotonic() < load_deadline:
            rem_lr = load_deadline - time.monotonic()
            r_code, _r_data, _r_err = _omlx_json_request(
                f"{url}/admin/api/reload",
                method="POST",
                api_key=secret,
                body=b"{}",
                timeout=max(0.1, min(rem_lr, 15.0)),
            )
            if r_code in (200, 201, 202, 204):
                reloaded = True
                rem_disc2 = load_deadline - time.monotonic()
                if rem_disc2 > 0:
                    info = discover_stt_model(
                        omlx_url=url,
                        model=effective_model,
                        api_key=secret,
                        omlx_home=home_dir,
                        timeout=max(0.1, min(rem_disc2, 3.0)),
                    )
                for target_id in _ordered_load_ids(info):
                    remaining = load_deadline - time.monotonic()
                    if remaining <= 0:
                        last_err = last_err or "Timed out waiting for local voice model to load"
                        break
                    ok, code, err = _try_load_model(url, target_id, secret, max(0.1, remaining))
                    if ok:
                        return _finalize_load_result(target_id, code, reloaded, load_deadline, info)
                    last_err = err or (f"HTTP {code}" if code else "load failed")

        return {
            "ok": False,
            "state": "unavailable",
            "loaded": False,
            "model": effective_model,
            "resolved_id": info.get("resolved_id") or "",
            "reloaded": reloaded,
            "message": _scrub_secret(last_err, secret) or "Could not load local voice model",
        }


def check_transcribe_status(
    *,
    omlx_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    omlx_home: Path | None = None,
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Probe local oMLX health, model status, and disk download state for the UI."""
    url = (omlx_url or get_omlx_url()).rstrip("/")
    effective_model = (model or get_stt_model()).strip() or DEFAULT_STT_MODEL
    secret = api_key if api_key is not None else resolve_omlx_api_key()
    home_dir = get_omlx_home(omlx_home)
    candidates = _candidate_model_names(effective_model)

    if _is_model_downloading_on_disk(candidates, home_dir):
        return {
            "available": False,
            "state": "downloading",
            "loaded": False,
            "provider": "omlx",
            "model": effective_model,
            "message": DOWNLOADING_MESSAGE,
        }

    health_ok = False
    health_loading = False
    try:
        health_headers = {"Accept": "application/json"}
        if secret:
            health_headers["Authorization"] = f"Bearer {secret}"
        req = urllib.request.Request(f"{url}/health", method="GET", headers=health_headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    info = json.loads(raw) if raw else {}
                except ValueError:
                    info = {}
                if isinstance(info, dict) and info.get("status") == "loading":
                    health_loading = True
                else:
                    health_ok = True
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            info = json.loads(raw) if raw else {}
            if isinstance(info, dict) and info.get("status") == "loading":
                health_loading = True
        except Exception:
            pass
    except Exception:
        health_ok = False

    if not health_ok:
        return {
            "available": False,
            "state": "loading" if health_loading else "unavailable",
            "loaded": False,
            "provider": "omlx",
            "model": effective_model,
            "message": "Local voice server is starting up…" if health_loading else "Local voice server is not reachable.",
        }

    disc = discover_stt_model(
        omlx_url=url,
        model=effective_model,
        api_key=secret,
        omlx_home=home_dir,
        timeout=timeout,
    )

    if disc["found"]:
        if disc["loaded"]:
            return {
                "available": True,
                "state": "ready",
                "loaded": True,
                "provider": "omlx",
                "model": effective_model,
                "resolved_model": disc["resolved_id"],
                "message": "",
            }
        if disc["is_loading"]:
            return {
                "available": True,
                "state": "loading",
                "loaded": False,
                "provider": "omlx",
                "model": effective_model,
                "resolved_model": disc["resolved_id"],
                "message": "Voice model is loading into memory…",
            }
        return {
            "available": True,
            "state": "standby",
            "loaded": False,
            "provider": "omlx",
            "model": effective_model,
            "resolved_model": disc["resolved_id"],
            "message": "",
        }

    if not disc["status_endpoint_ok"] and not disc.get("status_endpoint_missing"):
        codes = disc.get("status_codes") or (0, 0)
        auth_rejected = any(c in (401, 403) for c in codes)
        msg = (
            "Local voice server rejected authentication."
            if auth_rejected
            else (disc.get("status_error") or "Local voice server model status check failed.")
        )
        return {
            "available": False,
            "state": "unavailable",
            "loaded": False,
            "provider": "omlx",
            "model": effective_model,
            "message": msg,
        }

    if disc["on_disk_id"]:
        return {
            "available": True,
            "state": "standby",
            "loaded": False,
            "provider": "omlx",
            "model": effective_model,
            "resolved_model": disc["on_disk_id"],
            "message": "",
        }

    if disc["status_endpoint_ok"]:
        return {
            "available": False,
            "state": "missing",
            "loaded": False,
            "provider": "omlx",
            "model": effective_model,
            "message": "Voice model is not installed yet.",
        }

    # Minimal oMLX server where /health succeeded and /v1/models/status + /v1/models returned 404/405/501.
    return {
        "available": True,
        "state": "ready",
        "loaded": True,
        "provider": "omlx",
        "model": effective_model,
        "message": "",
    }


_MODEL_UNAVAILABLE_TOKENS = (
    "not loaded",
    "not found",
    "unloaded",
    "is not ready",
    "no model",
    "unknown model",
    "model does not exist",
    "model_not_found",
    "invalid model",
)


def _should_auto_load_and_retry(status_code: int, detail: str) -> bool:
    if status_code in (404, 503):
        return True
    low = (detail or "").lower()
    if status_code == 400:
        return any(token in low for token in _MODEL_UNAVAILABLE_TOKENS)
    return any(token in low for token in _MODEL_UNAVAILABLE_TOKENS)


def _post_transcription_once(
    *,
    url: str,
    model_name: str,
    language: str,
    out_filename: str,
    out_mime: str,
    prepared_bytes: bytes,
    secret: str,
    timeout: float,
) -> tuple[bool, str, int, str]:
    """Send a single POST /v1/audio/transcriptions request.

    Returns (ok, raw_resp_or_empty, http_status_or_0, error_detail).
    """
    fields: list[tuple[str, str]] = [("model", model_name)]
    if language.strip():
        fields.append(("language", language.strip()))

    body, content_type = encode_multipart_form(
        fields=fields,
        files=[("file", out_filename, out_mime, prepared_bytes)],
    )

    headers = {
        "Content-Type": content_type,
        "Accept": "application/json",
    }
    if secret:
        headers["Authorization"] = f"Bearer {secret}"

    req = urllib.request.Request(
        f"{url}/v1/audio/transcriptions",
        data=body,
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, resp.read().decode("utf-8", errors="replace"), int(resp.status), ""
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed_err = json.loads(err_body)
            except ValueError:
                parsed_err = None
            if isinstance(parsed_err, dict):
                detail = str(parsed_err.get("detail") or parsed_err.get("error") or "").strip()
            if not detail:
                detail = err_body.strip()
        except Exception:
            detail = str(exc.reason or "")
        safe_detail = _scrub_secret(detail[:240], secret)
        return False, "", int(exc.code), safe_detail
    except urllib.error.URLError as exc:
        reason = _scrub_secret(str(exc.reason or exc), secret)
        raise TranscriptionError(f"Local oMLX server is not reachable ({reason})", status_code=503) from exc
    except TimeoutError as exc:
        raise TranscriptionError("Local oMLX transcription timed out", status_code=504) from exc
    except Exception as exc:
        safe = _scrub_secret(str(exc), secret)
        raise TranscriptionError(f"Transcription error: {safe}", status_code=502) from exc


def _parse_pcm16_mono_wav(data: bytes) -> tuple[int, bytes] | None:
    """Parse standard 16-bit mono PCM WAV returning (sample_rate, pcm_frames) or None."""
    if not is_wav_bytes(data):
        return None
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getcomptype() != "NONE":
                return None
            rate = wf.getframerate()
            if rate <= 0:
                return None
            frames = wf.readframes(wf.getnframes())
            return rate, frames
    except (wave.Error, EOFError, ValueError):
        return None


def _encode_pcm16_mono_wav(sample_rate: int, pcm_frames: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_frames)
    return buf.getvalue()


def _find_low_energy_split_sample(
    samples: array.array,
    min_sample: int,
    max_sample: int,
    sample_rate: int,
    window_ms: int = 160,
) -> int:
    """Locate the center of the lowest-energy trough in [min_sample, max_sample] using strided RMS."""
    total = len(samples)
    lo = max(0, min(min_sample, total))
    hi = max(lo, min(max_sample, total))
    win = max(160, int(round((window_ms / 1000.0) * sample_rate)))
    hop = max(80, int(round(0.02 * sample_rate)))
    if hi - lo <= win:
        return hi

    stride = max(1, sample_rate // 2000)
    strided_len = ((hi - lo) + stride - 1) // stride
    win_s = max(1, win // stride)
    hop_s = max(1, hop // stride)
    if strided_len <= win_s:
        return hi

    best_center = hi
    best_energy: float | None = None
    # Prefix sum of strided squared sample values over [lo, hi) for fast low-GIL energy scan.
    prefix = [0.0] * (strided_len + 1)
    acc = 0.0
    for j, pos in enumerate(range(lo, hi, stride)):
        v = float(samples[pos])
        acc += v * v
        prefix[j + 1] = acc

    for start_s in range(0, strided_len - win_s + 1, hop_s):
        energy = (prefix[start_s + win_s] - prefix[start_s]) / win_s
        if best_energy is None or energy <= best_energy:
            best_energy = energy
            best_center = lo + (start_s * stride) + (win // 2)
    return max(lo, min(hi, best_center))


def split_long_wav_chunks(
    data: bytes,
    *,
    max_chunk_seconds: float = LONG_WAV_CHUNK_SECONDS,
    overlap_seconds: float = LONG_WAV_OVERLAP_SECONDS,
    search_window_seconds: float = LONG_WAV_SEARCH_WINDOW_SECONDS,
) -> list[bytes]:
    """Split long 16-bit mono PCM WAV audio into <= max_chunk_seconds low-energy chunks.

    Short WAV files (<= max_chunk_seconds) and non-PCM16-mono payloads return `[data]`
    untouched with zero re-encoding overhead. Long recordings are split at low-energy
    pauses with brief overlap so unchunked Parakeet v3 inference never truncates or
    degrades early speech.
    """
    parsed = _parse_pcm16_mono_wav(data)
    if parsed is None:
        return [data]

    sample_rate, pcm_frames = parsed
    total_samples = len(pcm_frames) // 2
    max_samples = max(sample_rate, int(round(max_chunk_seconds * sample_rate)))
    if total_samples <= max_samples:
        return [data]

    overlap_samples = max(0, min(max_samples // 4, int(round(overlap_seconds * sample_rate))))
    search_samples = max(0, min(max_samples // 2, int(round(search_window_seconds * sample_rate))))

    samples = array.array("h")
    samples.frombytes(pcm_frames[: total_samples * 2])
    # WAV PCM16 is little-endian; byteswap on big-endian hosts.
    if array.array("H", [1]).tobytes() != b"\x01\x00":
        samples.byteswap()

    chunks: list[bytes] = []
    start = 0
    while start < total_samples:
        remaining = total_samples - start
        if remaining <= max_samples:
            end = total_samples
        else:
            target_end = start + max_samples
            min_split = max(start + overlap_samples + sample_rate, target_end - search_samples)
            end = _find_low_energy_split_sample(samples, min_split, target_end, sample_rate)
            if end <= start + overlap_samples:
                end = target_end

        chunk_bytes = pcm_frames[start * 2 : end * 2]
        if chunk_bytes:
            chunks.append(_encode_pcm16_mono_wav(sample_rate, chunk_bytes))

        if end >= total_samples:
            break
        next_start = max(start + 1, end - overlap_samples)
        start = next_start

    return chunks or [data]


_WORD_RE = re.compile(r"\S+")
_EDGE_PUNCT_RE = re.compile(r"^(?:[^\w'’]|_)+|(?:[^\w'’]|_)+$", re.UNICODE)


def _norm_word(raw: str) -> str:
    cleaned = unicodedata.normalize("NFC", raw.casefold()).replace("’", "'")
    return _EDGE_PUNCT_RE.sub("", cleaned)


def merge_chunk_transcripts(parts: list[str]) -> str:
    """Join overlapping chunk transcripts while stripping duplicated boundary words."""
    merged = ""
    for raw_part in parts:
        piece = (raw_part or "").strip()
        if not piece:
            continue
        if not merged:
            merged = piece
            continue

        prev_words = [_norm_word(m.group(0)) for m in _WORD_RE.finditer(merged)]
        prev_words = [w for w in prev_words if w]
        next_tokens = [(m, _norm_word(m.group(0))) for m in _WORD_RE.finditer(piece)]

        cut_text = piece
        max_k = min(12, len(prev_words), len(next_tokens))
        for k in range(max_k, 0, -1):
            # Anchor strictly from token 0 so leading non-ASCII/symbol tokens are never deleted.
            if any(not next_tokens[i][1] for i in range(k)):
                continue
            if all(prev_words[len(prev_words) - k + i] == next_tokens[i][1] for i in range(k)):
                if k == 1 and len(next_tokens[0][1]) < 4:
                    continue
                cut_text = piece[next_tokens[k - 1][0].end() :].strip()
                break

        if not cut_text:
            continue
        if re.match(r"^[,.;:!?)\]}]", cut_text):
            merged = f"{merged}{cut_text}"
        else:
            merged = f"{merged} {cut_text}"
    return merged.strip()


def _extract_transcription_text(raw_resp: str) -> str:
    try:
        parsed = json.loads(raw_resp)
        if isinstance(parsed, dict):
            return str(parsed.get("text") or "").strip()
        if isinstance(parsed, str):
            return parsed.strip()
    except ValueError:
        return raw_resp.strip()
    return ""


def transcribe_audio(
    data: bytes,
    *,
    mime: str = "",
    filename: str = "",
    model: str = "",
    language: str = "",
    omlx_url: str | None = None,
    api_key: str | None = None,
    omlx_home: Path | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Transcribe audio bytes via local oMLX /v1/audio/transcriptions.

    Long 16-bit mono WAV recordings (>22 s) are automatically split at low-energy
    pauses with brief overlap and stitched back together so Parakeet v3 never
    truncates or drops early speech on multi-minute clips.

    If oMLX reports the model is not loaded / not found (or HTTP 400/404/503),
    automatically reloads/loads the model via ensure_stt_model_loaded(force=True)
    and retries once seamlessly.
    """
    if not data:
        raise TranscriptionError("Audio payload is empty", status_code=400)
    if len(data) > MAX_AUDIO_BYTES:
        raise TranscriptionError("Audio payload too large (max 25 MiB)", status_code=413)

    t0 = time.monotonic()
    prepared_bytes, out_filename, out_mime = prepare_audio_for_omlx(data, mime=mime, filename=filename)

    url = (omlx_url or get_omlx_url()).rstrip("/")
    effective_model = (model or get_stt_model()).strip() or DEFAULT_STT_MODEL
    secret = api_key if api_key is not None else resolve_omlx_api_key()
    home_dir = get_omlx_home(omlx_home)
    candidates = _candidate_model_names(effective_model)

    if _is_model_downloading_on_disk(candidates, home_dir):
        raise TranscriptionError(DOWNLOADING_MESSAGE, status_code=503)

    wav_chunks = split_long_wav_chunks(prepared_bytes) if out_mime == "audio/wav" else [prepared_bytes]
    used_model = effective_model
    reload_count = 0
    deadline = t0 + max(0.05, float(timeout))
    chunk_texts: list[str] = []

    for chunk_bytes in wav_chunks:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TranscriptionError("Local oMLX transcription timed out", status_code=504)

        ok, raw_resp, err_code, err_detail = _post_transcription_once(
            url=url,
            model_name=used_model,
            language=language,
            out_filename=out_filename,
            out_mime=out_mime,
            prepared_bytes=chunk_bytes,
            secret=secret,
            timeout=remaining,
        )

        if not ok and reload_count < _MAX_CLIP_RELOADS and _should_auto_load_and_retry(err_code, err_detail):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TranscriptionError("Local oMLX transcription timed out", status_code=504)
            reload_count += 1
            ensure_res = ensure_stt_model_loaded(
                model=effective_model,
                omlx_url=url,
                api_key=secret,
                omlx_home=home_dir,
                force=True,
                timeout=min(remaining, 45.0),
            )
            if ensure_res.get("state") == "downloading":
                raise TranscriptionError(DOWNLOADING_MESSAGE, status_code=503)
            if ensure_res.get("ok"):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TranscriptionError("Local oMLX transcription timed out", status_code=504)
                used_model = str(ensure_res.get("resolved_id") or effective_model).strip() or effective_model
                ok, raw_resp, err_code, err_detail = _post_transcription_once(
                    url=url,
                    model_name=used_model,
                    language=language,
                    out_filename=out_filename,
                    out_mime=out_mime,
                    prepared_bytes=chunk_bytes,
                    secret=secret,
                    timeout=remaining,
                )

        if not ok:
            status = err_code if 400 <= err_code < 600 else 502
            msg = f"oMLX transcription failed (HTTP {err_code})" + (f": {err_detail}" if err_detail else "")
            raise TranscriptionError(msg, status_code=status)

        chunk_texts.append(_extract_transcription_text(raw_resp))

    text = merge_chunk_transcripts(chunk_texts) if len(chunk_texts) > 1 else (chunk_texts[0] if chunk_texts else "")
    duration_ms = max(0, int(round((time.monotonic() - t0) * 1000)))
    result: dict[str, Any] = {
        "ok": True,
        "text": text.strip(),
        "model": used_model,
        "duration_ms": duration_ms,
    }
    if len(wav_chunks) > 1:
        result["chunks"] = len(wav_chunks)
    return result
