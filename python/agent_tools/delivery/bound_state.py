"""What the machine looks like at a moment: its load, its disk counters, its held slots and the switch-on marker (issue 2716).

`verify-slot run` reads this when a short command reaches its bound, for the run's history line. Every reader answers `None`
(or a `Reading` of `None` fields) on any error and never raises, so a value that cannot be read costs the line that value and
nothing else.

`counters()` is one `Reading`: the 1-minute load (`os.getloadavg`) and the cumulative disk bytes read and written since boot, with
the monotonic second it was taken at. On darwin the bytes are the sum of the `Bytes (Read)` and `Bytes (Write)` statistics of
`ioreg -c IOBlockStorageDriver`; on Linux they are the sectors of the whole disks of `/proc/diskstats` times 512 (a partition, a
loop, ram, device-mapper, md and zram device is left out, as its bytes are a whole disk's again). Each subprocess has a
`TIMEOUT_SECONDS` timeout. `VERIFY_SLOT_MACHINE` names a program that prints one JSON object `{"load_1min", "read_bytes",
"written_bytes"}` instead of all of that, a test seam beside `VERIFY_SLOT_FOOTPRINT`; a program that fails, times out or prints
something else gives `None` for each of the three.

`rates(first, second)` is the bytes per second read and written between two readings, over their monotonic times, `None` for a
rate either reading lacks or when the time did not pass.

`held_slots(verify_dir, build_dir, build_count)` is `[{"slot", "kind"}]` for each held slot: `verify-long` and `verify-short` from
`verify_queue.read_holders` of the verify directory, with the `kind` of `verify_history.job_kind` for the holder's repository and
command words (`None` for a holder nobody described), then `build` from `build_slot.held_claims` of the first `build_count`
slot files of the build directory, with the claim's kind or `None`. A `build_count` of `None` reads no build slot.

`switch_on(build_dir)` is whether a process holds `build_slot.ACTIVATION_MARKER`, which the console's switch-on holds through its
platform rebuild, and not the activation step proper nor a hand `just switch`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from agent_tools.delivery import verify_history, verify_queue
from agent_tools.hosts import build_slot

MACHINE_ENV = "VERIFY_SLOT_MACHINE"
TIMEOUT_SECONDS = 1.5
IOREG = "/usr/sbin/ioreg"
SECTOR_BYTES = 512
DISKSTATS = "/proc/diskstats"
SYS_BLOCK = "/sys/block"
_NOT_DISKS = ("loop", "ram", "dm-", "md", "zram")
_IOREG_BYTES = re.compile(r'"Bytes \((Read|Write)\)"=(\d+)')


@dataclass(frozen=True)
class Reading:
    """The 1-minute load and the cumulative bytes read and written, each `None` when unreadable, at the monotonic second `at`."""

    load_1min: float | None
    read_bytes: int | None
    written_bytes: int | None
    at: float


def counters() -> Reading:
    """Read the machine now; a value that cannot be read is `None`."""
    at = time.monotonic()
    try:
        program = os.environ.get(MACHINE_ENV)
        if program:
            return _seam(program, at)
        disk = _disk_bytes()
        return Reading(_load(), *(disk if disk is not None else (None, None)), at)
    except Exception:  # a reader never raises
        return Reading(None, None, None, at)


def rates(first: Reading | None, second: Reading | None) -> tuple[float | None, float | None]:
    """Bytes per second read and written between two readings, `None` for a rate that cannot be worked out."""
    try:
        seconds = second.at - first.at
        if seconds <= 0:
            return None, None
        return tuple(  # type: ignore[return-value]
            None if (a is None or b is None or b < a) else (b - a) / seconds
            for a, b in ((first.read_bytes, second.read_bytes), (first.written_bytes, second.written_bytes)))
    except Exception:
        return None, None


def held_slots(verify_dir: Path, build_dir: Path, build_count: int | None) -> list[dict[str, str | None]] | None:
    """The held verify slots of both lanes and the held build slots, each with its kind; `None` when they cannot be read."""
    try:
        held: list[dict[str, str | None]] = []
        for lane in verify_queue.LANES:
            for holder in verify_queue.read_holders(verify_dir, lane):
                kind = verify_history.job_kind(holder.repository, holder.command.split()) if holder.known else None
                held.append({"slot": f"verify-{lane}", "kind": kind})
        if build_count:
            held.extend({"slot": "build", "kind": claim.kind}
                        for claim in build_slot.held_claims(build_dir, build_count))
        return held
    except Exception:
        return None


def switch_on(build_dir: Path) -> bool | None:
    """Whether a process holds the build slots' activation marker, `None` when that cannot be read."""
    try:
        return build_slot.activation_held(build_dir)
    except Exception:
        return None


def _run(argv: list[str]) -> str:
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                            check=True)
    return result.stdout


def _seam(program: str, at: float) -> Reading:
    try:
        document = json.loads(_run([program]))
        load, read, written = (document[name] for name in ("load_1min", "read_bytes", "written_bytes"))
        return Reading(_number(load, float), _number(read, int), _number(written, int), at)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return Reading(None, None, None, at)


def _number(value: object, kind: type) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return kind(value)


def _load() -> float | None:
    try:
        return os.getloadavg()[0]
    except OSError:
        return None


def _disk_bytes() -> tuple[int, int] | None:
    try:
        if sys.platform == "darwin":
            return _darwin_bytes()
        if sys.platform.startswith("linux"):
            return _linux_bytes()
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def _darwin_bytes() -> tuple[int, int] | None:
    totals = {"Read": 0, "Write": 0}
    found = False
    for kind, amount in _IOREG_BYTES.findall(_run([IOREG, "-c", "IOBlockStorageDriver", "-r", "-w0"])):
        totals[kind] += int(amount)
        found = True
    return (totals["Read"], totals["Write"]) if found else None


def _linux_bytes() -> tuple[int, int] | None:
    read = written = 0
    found = False
    with open(DISKSTATS, encoding="ascii") as handle:
        for line in handle:
            fields = line.split()
            if len(fields) < 10 or fields[2].startswith(_NOT_DISKS) or not os.path.isdir(f"{SYS_BLOCK}/{fields[2]}"):
                continue
            read += int(fields[5]) * SECTOR_BYTES
            written += int(fields[9]) * SECTOR_BYTES
            found = True
    return (read, written) if found else None
