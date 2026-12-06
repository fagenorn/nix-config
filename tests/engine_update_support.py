"""The helpers the engine-update modules share (`tests/test_engine_update_continue_on_dotnet.py`, `tests/test_engine_update_reload_on_dotnet.py`):
the digests of a copy of the procedures and the stamp their hand-written events carry."""

from __future__ import annotations

import hashlib
from pathlib import Path

NOW = "2026-11-29T00:00:00Z"


def sums_digest(directory: Path) -> str:
    """The sha256 of the `SHA256SUMS` a copy of the procedures in `directory` holds."""
    return hashlib.sha256((directory / "SHA256SUMS").read_bytes()).hexdigest()


def source_digest(directory: Path) -> str:
    """The same digest, computed from the procedure files of a directory that holds no `SHA256SUMS`."""
    lines = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                    for path in sorted(directory.iterdir()) if path.suffix in (".json", ".md"))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()
