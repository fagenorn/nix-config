"""Local zero-cost voice-to-text via eleven-m5 oMLX (/v1/audio/transcriptions).

Fast path: if the browser uploads 16 kHz mono PCM WAV directly as raw binary
(`Content-Type: audio/wav`), bytes are forwarded straight to oMLX with zero
base64 overhead and zero ffmpeg subprocess latency. Non-WAV containers
(WebM/Opus, MP4/AAC, Ogg) fall back to ffmpeg transcoding into 16 kHz mono WAV.
"""

from __future__ import annotations

import base64
from email.parser import BytesParser
from email.policy import default as email_policy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

DEFAULT_OMLX_URL = "http://127.0.0.1:8000"
DEFAULT_STT_MODEL = "parakeet-v3"
MAX_AUDIO_BYTES = 25 * 1024 * 1024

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

    WAV input skips ffmpeg entirely for minimal latency.
    """
    if is_wav_bytes(data):
        return data, "audio.wav", "audio/wav"

    if find_ffmpeg() is not None:
        wav_bytes = transcode_to_wav(data, mime=mime, filename=filename)
        return wav_bytes, "audio.wav", "audio/wav"

    base = _base_mime(mime)
    if base in _DIRECT_FALLBACK_MIMES:
        ext = _MIME_TO_EXT.get(base, ".wav")
        return data, f"audio{ext}", base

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
            model = (part.get_content() or "").strip()
        elif name == "language":
            language = (part.get_content() or "").strip()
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


def check_transcribe_status(
    *,
    omlx_url: str | None = None,
    model: str | None = None,
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Probe local oMLX /health quickly to tell the UI if local STT is reachable."""
    url = (omlx_url or get_omlx_url()).rstrip("/")
    effective_model = (model or get_stt_model()).strip() or DEFAULT_STT_MODEL
    available = False
    try:
        req = urllib.request.Request(f"{url}/health", method="GET", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    info = json.loads(raw) if raw else {}
                except ValueError:
                    info = {}
                available = info.get("status") != "loading"
    except Exception:
        available = False

    return {
        "available": available,
        "provider": "omlx",
        "model": effective_model,
    }


def transcribe_audio(
    data: bytes,
    *,
    mime: str = "",
    filename: str = "",
    model: str = "",
    language: str = "",
    omlx_url: str | None = None,
    api_key: str | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Transcribe audio bytes via local oMLX /v1/audio/transcriptions."""
    if not data:
        raise TranscriptionError("Audio payload is empty", status_code=400)
    if len(data) > MAX_AUDIO_BYTES:
        raise TranscriptionError("Audio payload too large (max 25 MiB)", status_code=413)

    t0 = time.monotonic()
    prepared_bytes, out_filename, out_mime = prepare_audio_for_omlx(data, mime=mime, filename=filename)

    url = (omlx_url or get_omlx_url()).rstrip("/")
    effective_model = (model or get_stt_model()).strip() or DEFAULT_STT_MODEL
    secret = api_key if api_key is not None else resolve_omlx_api_key()

    fields: list[tuple[str, str]] = [("model", effective_model)]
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
            raw_resp = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            parsed_err = json.loads(err_body)
            if isinstance(parsed_err, dict):
                detail = str(parsed_err.get("detail") or parsed_err.get("error") or "").strip()
            if not detail:
                detail = err_body.strip()
        except Exception:
            detail = str(exc.reason or "")
        safe_detail = _scrub_secret(detail[:240], secret)
        status = exc.code if 400 <= exc.code < 600 else 502
        msg = f"oMLX transcription failed (HTTP {exc.code})" + (f": {safe_detail}" if safe_detail else "")
        raise TranscriptionError(msg, status_code=status) from exc
    except urllib.error.URLError as exc:
        reason = _scrub_secret(str(exc.reason or exc), secret)
        raise TranscriptionError(f"Local oMLX server is not reachable ({reason})", status_code=503) from exc
    except TimeoutError as exc:
        raise TranscriptionError("Local oMLX transcription timed out", status_code=504) from exc
    except Exception as exc:
        safe = _scrub_secret(str(exc), secret)
        raise TranscriptionError(f"Transcription error: {safe}", status_code=502) from exc

    text = ""
    try:
        parsed = json.loads(raw_resp)
        if isinstance(parsed, dict):
            text = str(parsed.get("text") or "")
        elif isinstance(parsed, str):
            text = parsed
    except ValueError:
        text = raw_resp

    duration_ms = max(0, int(round((time.monotonic() - t0) * 1000)))
    return {
        "ok": True,
        "text": text.strip(),
        "model": effective_model,
        "duration_ms": duration_ms,
    }
