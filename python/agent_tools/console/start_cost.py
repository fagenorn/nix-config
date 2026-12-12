"""What one start of the console spent, in one stderr line (issue 2728).

A pure module of the standard library and `process_programs`. A `Start(started, monotonic, memory_reader, thread_cpu_clock)`
keeps the first hit of each named mark, the age (`monotonic` less `started`) and the resident bytes `memory_reader` gave at
that moment, and writes one line, `console: start <end> at=<s> state_read=<s> view=<s> spend=<s> cpu process=<s>
<step>=<s>,...,rest=<s> held state_read=<b> view=<b> spend=<b> end=<b> meter <s> timings <n>`:

- `end` is how the line came to be written (`two_minutes` or `closed`) and `at` the age then. The marks are `MARKS`, in that
  order; a mark never reached reads `-`, in its age and in its bytes.
- `cpu` is the process seconds the caller gives, then the four largest named `steps` largest first (ties by name) and
  `rest`, the process seconds less those four. Two decimals each, the rest taken from the unrounded figures.
- `held` is the resident bytes at each mark and at the end, `-` where the read failed or the mark was not reached.
- `meter` is the measuring's own cost: the seconds the caller gives for its meter plus the thread seconds (`thread_cpu_clock`)
  of this record's memory reads, one at each first mark and one at the end; `timings` is the count the caller gives.

`memory_reader_for(platform)` returns the reader: on Linux `/proc/self/statm` (resident pages times the page size), on
darwin the system `ps` (`process_programs.PS -o rss= -p <pid>`, KiB times 1024), and None on any other platform. A reader
never raises: a read that fails gives None. A `Start` made with no reader reads every figure as `-` and spends nothing.

State. A `Start` holds the first-hit marks (each mark's age and bytes), the accumulated measuring cost (the thread seconds of
its memory reads) and the once-only written flag. All of it is in memory only. It lives from the record's making, at service
construction, until the line is written; after that the record is inert, marks are ignored and read no memory, until the
process ends. It is lost on restart and nothing is persisted. A mark is set by its first hit and never overwritten. The
written flag is set once, under the record's lock, by the first `close`, and is never reset: every later `close` returns None.
Nothing clears or rebuilds the record.
"""
from __future__ import annotations

import os
import subprocess
import threading
from collections.abc import Callable, Mapping

from agent_tools.system.process_programs import PS

MARKS = ("state_read", "view", "spend")  # the order the line names them in
NAMED_STEPS = 4  # the steps the line names; the rest of the process seconds is one figure
PS_SECONDS = 2.0  # the bound on one `ps` read


def _statm_bytes() -> int | None:
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            return int(statm.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def _ps_bytes() -> int | None:
    try:
        done = subprocess.run([PS, "-o", "rss=", "-p", str(os.getpid())], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=PS_SECONDS, check=False)
        return int(done.stdout.split()[0]) * 1024 if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def memory_reader_for(platform: str) -> Callable[[], int | None] | None:
    """The reader of this process's resident bytes on `platform` (`sys.platform`), or None when there is none."""
    if platform.startswith("linux"):
        return _statm_bytes
    if platform == "darwin":
        return _ps_bytes
    return None


class Start:
    def __init__(self, started: float, monotonic: Callable[[], float],
                 memory_reader: Callable[[], int | None] | None, thread_cpu_clock: Callable[[], float]):
        self._started = started
        self._monotonic = monotonic
        self._reader = memory_reader
        self._clock = thread_cpu_clock
        self._lock = threading.Lock()
        self._marks: dict[str, tuple[float, int | None]] = {}
        self._cost = 0.0
        self._written = False

    def _read(self) -> int | None:
        """The resident bytes now, never raising, its thread seconds added to the cost. Called under the lock."""
        if self._reader is None:
            return None
        before = self._clock()
        try:
            held = self._reader()
        except Exception:  # noqa: BLE001 -- a reader must never fail the console
            held = None
        self._cost += self._clock() - before
        return held

    def mark(self, name: str) -> None:
        """Keep the age and resident bytes of the first hit of `name`; a later hit, or any after the line, does nothing."""
        with self._lock:
            if self._written or name in self._marks:
                return
            age = self._monotonic() - self._started
            self._marks[name] = (age, self._read())

    def close(self, end: str, process: float, steps: Mapping[str, float], meter: float = 0.0, timings: int = 0) -> str | None:
        """Return the line once, `end` naming how it came to be written, and None on every later call.

        `process` is the process's processor seconds, `steps` the seconds of each named step, `meter` and `timings` the
        caller's own measuring cost and count, to which this record's memory reads are added."""
        with self._lock:
            if self._written:
                return None
            self._written = True
            age = self._monotonic() - self._started
            held = self._read()
            cost = meter + self._cost
        marks = self._marks
        named = sorted(steps.items(), key=lambda item: (-item[1], item[0]))[:NAMED_STEPS]
        rest = process - sum(seconds for _, seconds in named)
        parts = ",".join([*(f"{name}={seconds:.2f}" for name, seconds in named), f"rest={rest:.2f}"])
        ages = " ".join(f"{name}={marks[name][0]:.2f}" if name in marks else f"{name}=-" for name in MARKS)

        def bytes_of(value: int | None) -> str:
            return "-" if value is None else str(value)

        bytes_at = " ".join(f"{name}={bytes_of(marks[name][1]) if name in marks else '-'}" for name in MARKS)
        return (f"console: start {end} at={age:.2f} {ages} cpu process={process:.2f} {parts}"
                f" held {bytes_at} end={bytes_of(held)} meter {cost:.2f} timings {timings}")
