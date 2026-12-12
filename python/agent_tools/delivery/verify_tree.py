"""The peak footprint of a verify run's process tree, read with macOS `footprint(1)` while the run goes.

`verify-slot run` and `build-slot run` start a `TreePeak` for their command's child. It reads the tree on
a fixed schedule measured from `start()`: the first read `TREE_FIRST_SECONDS` (5.0) after it, then one every
`TREE_SECONDS` (30.0), so at 5, 35, 65 s and on, and none at `start()` itself, so a run shorter than the
first delay records no peak. `VERIFY_SLOT_TREE_SECONDS=<first>,<interval>` (two positive finite numbers, else
the defaults) is a test seam that `schedule()` reads, so a test gets a reading from a sub-second command.
The reads go on until `stop()`, and nothing is read once `stop()` has returned.
One read never runs beside another: the next due time is the first grid point strictly after the moment the previous
read returned, so a tick that came due during a slow read is skipped, neither made up nor run beside it.
`stop()` waits for a read in flight, which `TREE_TIMEOUT_SECONDS` bounds, and a thread that cannot be
started leaves the run unmeasured. One read is exactly

    footprint -p <pid> -t -f bytes --noCategories -j <path>

with `<path>` in a fresh temporary directory, no stdin and no output, and a limit of
`TREE_TIMEOUT_SECONDS`. `<pid>` is the command's child, never `verify-slot`'s own pid, so footprint is
not in the tree it reads. `-t` adds the child's descendants, and footprint de-duplicates memory the
processes share, so the report's `total footprint` is the tree's figure; the processes' own figures
are never added up.

A report is a reading only when its JSON is an object whose `unit` is `"byte"`, whose `bytes per unit`
is the integer 1, whose `total footprint` is an integer of at least 0 (a bool is refused) and whose
`errors` is an empty list. Anything else, a non-zero exit, a timeout, an `OSError` or a missing file
is no reading and the run goes on. A `footprint` that is not an executable file is never run, so a
host without one (Linux) records nothing. footprint needs root only for another account's
processes; a run measures its own child, so every account can measure its own runs.

`TreePeak` takes an optional `on_reading` callback, called with each reading in bytes on the sampler's thread, after the peak is
kept (`build-slot run` and `verify-slot run` publish it as the use of their slot's claim, `build_slot.publish_use`).

The peak is the largest reading and `at` is the UTC time of the read that first reached it
(`%Y-%m-%dT%H:%M:%SZ`); a later equal reading keeps the earlier time. With no reading both are None.
`VERIFY_SLOT_FOOTPRINT` names another footprint program, a test seam.

One sampler reads a tree. A runner that starts a sampler exports `AGENT_TREE_SAMPLED=<its own pid>` (`SAMPLED_ENV`,
`sampled_env`) to its command, and a descendant `build-slot run` or `verify-slot run` that finds the variable naming a live pid
(`outer_sampled`) starts no sampler: the outer `footprint -t` already covers its tree. It still writes its history
line, with null peak keys and `tree_peak_outer` true. A pid that is not alive, for example a daemon that kept the
variable after its outer run ended, or a value that is no pid, is ignored and the run samples. The cost is that a pid
reused by an unrelated process leaves a later run unmeasured; walking the process ancestry instead would read the
process table on every run.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import json
import math
import os
import subprocess
import tempfile
import threading
import time

TREE_FIRST_SECONDS = 5.0
TREE_SECONDS = 30.0
SCHEDULE_ENV = "VERIFY_SLOT_TREE_SECONDS"
TREE_TIMEOUT_SECONDS = 10
JOIN_SECONDS = TREE_TIMEOUT_SECONDS + 1
FOOTPRINT_ENV = "VERIFY_SLOT_FOOTPRINT"
SAMPLED_ENV = "AGENT_TREE_SAMPLED"
DEFAULT_FOOTPRINT = "/usr/bin/footprint"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def footprint_path() -> str:
    """The footprint program: `VERIFY_SLOT_FOOTPRINT` when set and non-empty, else `DEFAULT_FOOTPRINT`."""
    return os.environ.get(FOOTPRINT_ENV) or DEFAULT_FOOTPRINT


def schedule(environ: Mapping[str, str] | None = None) -> tuple[float, float]:
    """The first-read delay and the interval: `VERIFY_SLOT_TREE_SECONDS` as `<first>,<interval>` when both are
    positive finite numbers, else `(TREE_FIRST_SECONDS, TREE_SECONDS)`."""
    environ = os.environ if environ is None else environ
    parts = environ.get(SCHEDULE_ENV, "").split(",")
    if len(parts) == 2:
        try:
            first, interval = float(parts[0]), float(parts[1])
        except ValueError:
            return TREE_FIRST_SECONDS, TREE_SECONDS
        if all(math.isfinite(value) and value > 0 for value in (first, interval)):
            return first, interval
    return TREE_FIRST_SECONDS, TREE_SECONDS


def outer_sampled(environ: Mapping[str, str] | None = None) -> bool:
    """True when `SAMPLED_ENV` names a pid that is alive: an outer run's sampler reads this process's tree."""
    environ = os.environ if environ is None else environ
    try:
        pid = int(environ.get(SAMPLED_ENV, ""))
        if pid <= 0:
            return False
        os.kill(pid, 0)
    except (ValueError, OverflowError, ProcessLookupError):
        return False
    except PermissionError:  # alive, owned by another account
        return True
    return True


def sampled_env(environ: Mapping[str, str], pid: int) -> dict[str, str]:
    """A copy of `environ` that names `pid`, the runner whose sampler reads the command's tree, as the outer sampler."""
    return {**environ, SAMPLED_ENV: str(pid)}


def parse_tree(document: object) -> int | None:
    """The tree's `total footprint` in bytes when `document` is a complete byte report, else None."""
    if not isinstance(document, dict):
        return None
    total = document.get("total footprint")
    scale = document.get("bytes per unit")
    if (document.get("unit") != "byte" or type(scale) is not int or scale != 1
            or type(total) is not int or total < 0 or document.get("errors") != []):
        return None
    return total


def read_tree(footprint: str, pid: int) -> int | None:
    """One reading of `pid`'s tree in bytes, or None when footprint gave no complete report."""
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tree.json")
            result = subprocess.run(
                [footprint, "-p", str(pid), "-t", "-f", "bytes", "--noCategories", "-j", path],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=TREE_TIMEOUT_SECONDS)
            if result.returncode != 0:
                return None
            with open(path, encoding="utf-8") as handle:
                document = json.load(handle)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        return None
    return parse_tree(document)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TreePeak:
    """Reads one process's tree on a background thread and keeps the largest reading and its time."""

    def __init__(self, pid: int, footprint: str, first: float = TREE_FIRST_SECONDS, interval: float = TREE_SECONDS,
                 clock: Callable[[], datetime] | None = None, monotonic: Callable[[], float] = time.monotonic,
                 wait: Callable[[float], bool] | None = None, on_reading: Callable[[int], None] | None = None) -> None:
        self._pid = pid
        self._on_reading = on_reading
        self._footprint = footprint
        self._first = first
        self._interval = interval
        self._clock = clock or _utc_now
        self._monotonic = monotonic
        self._stopped = threading.Event()
        self._wait = wait or self._stopped.wait  # answers True once stop() has been called
        self._lock = threading.Lock()
        self._peak: int | None = None
        self._at: str | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not os.access(self._footprint, os.X_OK):
            return
        thread = threading.Thread(target=self._loop, daemon=True)
        try:
            thread.start()
        except (RuntimeError, OSError):
            return
        self._thread = thread

    def stop(self) -> tuple[int | None, str | None]:
        """End the reads and answer the peak and its time, waiting for a read in flight to finish or time out."""
        self._stopped.set()
        if self._thread is not None:
            self._thread.join(JOIN_SECONDS)
        with self._lock:
            return self._peak, self._at

    def _loop(self) -> None:
        origin = self._monotonic()
        due = self._first
        while not self._wait(max(0.0, origin + due - self._monotonic())):
            reading = read_tree(self._footprint, self._pid)
            if reading is not None:
                self._keep(reading)
                if self._on_reading is not None:
                    self._on_reading(reading)
            # The next due time is the first grid point strictly after now: a tick that came due during the read is skipped.
            elapsed = self._monotonic() - origin
            due += self._interval * max(1, math.floor((elapsed - due) / self._interval) + 1)

    def _keep(self, reading: int) -> None:
        at = self._clock().strftime(TIME_FORMAT)
        with self._lock:
            if self._peak is None or reading > self._peak:
                self._peak, self._at = reading, at
