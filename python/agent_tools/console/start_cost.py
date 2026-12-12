"""What one start of the console spent, in one stderr line (issue 2728).

A pure module of the standard library and `process_programs`. A `Start(started, monotonic, memory_reader, thread_cpu_clock, boot)`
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

The service's use (#2728). `ConsoleService` makes the record at construction with `started` (the stamp `console.py` takes first, default
`monotonic` at construction), `boot` (`process_cpu_clock` when construction begins) and `memory_reader` (default
`memory_reader_for(sys.platform)`). It marks `state_read` at the first answered state read of either door, `view` at the first version
bump and `spend` at the first spend read (`mark(name, at=...)`: `at` is the moment the spend became readable, so the read of memory runs
after the service's lock is let go). `add_pass(inside)` adds the inside seconds of each pass and `first_view_built()` moves what the passes
so far added to `first_view`, so `passes` counts the passes after it. `begin(stop, process_clock, first)` starts, at the top of construction and before the store's replay and the first polls, the thread named
`THREAD`, which waits for the record's age to reach `TWO_MINUTES`, independent of the poll rounds, and writes the line; `write(end,
process_clock, first)` is the one writer, steps `boot`, `first_view`, `passes` and the meter's own (`store`, `fold`, `first_polls`, the
`outside` parts of `first()`). A console that closes first writes it with `end=closed`. A line that cannot be written is lost, and the
close goes on.

State. A `Start` holds the first-hit marks (each mark's age and bytes), the boot, first-view and passes seconds, the accumulated
measuring cost (the thread seconds of its memory reads) and the once-only written flag. All of it is in memory only. It lives from the record's making, at service
construction, until the line is written; after that the record is inert, marks are ignored and read no memory, until the
process ends. It is lost on restart and nothing is persisted. A mark is set by its first hit and never overwritten. The
written flag is set once, under the record's lock, by the first `close`, and is never reset: every later `close` returns None.
The claimed flag is set once too, by the first `write`, before it takes the meter's tally: a later `write` returns at once.
Nothing clears or rebuilds the record.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping

from agent_tools.system.process_programs import PS

MARKS = ("state_read", "view", "spend")  # the order the line names them in
NAMED_STEPS = 4  # the steps the line names; the rest of the process seconds is one figure
PS_SECONDS = 2.0  # the bound on one `ps` read
TWO_MINUTES = 120.0  # the age at which the thread writes the line
THREAD = "console-start"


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
    def __init__(self, started: float | None, monotonic: Callable[[], float],
                 memory_reader: Callable[[], int | None] | None, thread_cpu_clock: Callable[[], float], boot: float = 0.0):
        self._started = monotonic() if started is None else started
        self._monotonic = monotonic
        self._reader = memory_reader
        self._clock = thread_cpu_clock
        self._lock = threading.Lock()
        self._marks: dict[str, tuple[float, int | None]] = {}
        self._cost = 0.0
        self._written = False
        self._claimed = False  # the writer that will consume the meter's tally, once (#2728)
        self._boot, self._first_view, self._passes = boot, 0.0, 0.0
        self._thread: threading.Thread | None = None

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

    def mark(self, name: str, at: float | None = None) -> None:
        """Keep the age and resident bytes of the first hit of `name`; a later hit, or any after the line, does nothing.

        `at` is the `monotonic` reading of the moment, when the caller took it earlier than it calls `mark`."""
        with self._lock:
            if self._written or name in self._marks:
                return
            age = (self._monotonic() if at is None else at) - self._started
            self._marks[name] = (age, self._read())

    def add_pass(self, inside: float) -> None:
        """Add the inside seconds of one pass to the passes the line counts; none after the line."""
        with self._lock:
            if not self._written:
                self._passes += inside

    def first_view_built(self) -> None:
        """What the passes added so far is the first view's; the passes counted from now on are `passes`."""
        with self._lock:
            self._first_view, self._passes = self._passes, 0.0

    def begin(self, stop: threading.Event, process_clock: Callable[[], float], first: Callable[[], object]) -> None:
        """Start the thread that writes the line, with `end=two_minutes`, once the record is `TWO_MINUTES` old, unless `stop` is set first."""
        def run() -> None:
            while True:
                remaining = TWO_MINUTES - (self._monotonic() - self._started)
                if remaining <= 0:
                    return None if stop.is_set() else self.write("two_minutes", process_clock, first)
                if stop.wait(remaining):
                    return None

        self._thread = threading.Thread(target=run, name=THREAD, daemon=True)
        self._thread.start()

    def join(self) -> None:
        if self._thread is not None:
            self._thread.join()

    def write(self, end: str, process_clock: Callable[[], float], first: Callable[[], object]) -> None:
        """Write the line once to stderr: `first` is the meter's `first()` (its `start` and `outside` parts are the steps), never raising.

        The writer claims the line before it consumes the meter's one tally, so a second writer arriving meanwhile returns at once
        and never takes an empty tally to the line."""
        try:
            with self._lock:
                if self._claimed:
                    return
                self._claimed = True
                steps = {"boot": self._boot, "first_view": self._first_view, "passes": self._passes}
            taken = first()
            for group in ("start", "outside"):
                for name, seconds in taken.totals.get(group, {}).items():  # type: ignore[attr-defined]
                    steps[name] = steps.get(name, 0.0) + seconds
            line = self.close(end, process_clock(), steps, taken.cost, taken.count)  # type: ignore[attr-defined]
            if line is not None:
                print(line, file=sys.stderr)
        except Exception:  # noqa: BLE001 -- a broken stderr or a failing meter must not stop the close or the thread
            pass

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
