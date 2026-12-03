"""The stop request of `engine stop` and the polled wait that obeys it (#1524).

A stop request is the file `stop-request` in a run directory, a strict JSON object holding the `pid` and `started` of
the lock holder it names (`engine_shell.lock_holder`) and the time it was written. `requested` answers true only for
that holder, so a request left by an earlier engine never ends a later one. `write_request` publishes it atomically
with mode 0600; `clear` removes it.

`communicate` is `Popen.communicate` that, given a `stop` predicate, waits in `POLL_SECONDS` slices and raises `Stopped`
once `stop()` is true, also when the process ended inside the first slice: a request made before the process ended is
never graded past. It kills nothing: the caller's handler calls `end_group`. The input goes to the child's stdin from a
daemon thread that closes it after the last byte, never through a retried `communicate`: before Python 3.13 a retry
that carries input is refused and one that carries none stops writing, so a prompt larger than the pipe would never be
delivered. `pause` is `time.sleep` that polls `stop` the same way, in slices of at most `POLL_SECONDS`.
Given `drain`, `communicate` also returns once the process has exited and the pipes held nothing more for `drain`
seconds, so a descendant holding a pipe never holds the caller (the agent slot of #1522).
`requested` treats only a missing file as no request; any other read error propagates.

`publication` is the exclusive flock on the run directory that orders a request's publication
against the engine's recording of the stop and removal of the file (`engine_shell.request_stop`).
`sigterm_exits` makes a SIGTERM to the engine raise `SystemExit` while a process group runs.

A leftover process group is the one a killed engine left running (`engine_shell._end_leftover`). It is the
recorded process only when `same_process` finds the pid alive with the start time `ps -o lstart=` reports
(read with `TZ=UTC` and `LC_ALL=C`, so in UTC) within `START_SLACK_SECONDS` of the recorded `started`; a start
time that cannot be read is no match, and a process that does not match is never signalled. `end_leftover`
ends the group through `end_tree`.

`end_tree(root)` ends a whole process tree and returns the sorted pids it signalled. It freezes `root` with SIGSTOP
(a root already gone is skipped), then reads the process table with `ps -A -o pid=,ppid=,pgid=,stat=` (the walk,
bounded by `WALK_SECONDS`; zombies are left out). The tree is every descendant of `root`, whatever session it runs
in, every member of `root`'s group and their descendants, so a root that has already exited still has its group
ended. Each gets SIGTERM and then SIGCONT, so a frozen process runs its handler. The grace is counted in polls, not
seconds: `GRACE_POLLS` polls `POLL_SECONDS` apart, each walking the table again from every pid already known and
adding any new one (a child reparented to init, one forked during the grace), which gets the same two signals. A walk
that times out or fails is a poll that found nothing new. A first walk that finds nothing alive (a root already
reaped with no group member left) returns at once with no pid. The grace ends early once no known pid is alive. Every
survivor of a last walk then gets SIGKILL. `END_SECONDS` is the worst case of one call (every walk at its bound, every
poll slept); `end_tree` never reads it as a deadline, it is for callers that budget wall time. `end_group` is the
caller's end of a child it owns: `end_tree`, then the leader's reap and the pipes' close, returning the ended pids.

`began_by` is the looser reading `engine_shell._adopt_started` uses: the pid is alive and began no later than the
recorded `started` plus the slack, however long before it.

The module imports no other engine module, so `engine_commands` and `engine_session` can use it."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import random
import signal
import string
import subprocess
import threading
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Callable, Iterator, Mapping

from agent_tools.canonical import (
    parse_rfc3339_utc, reject_duplicate_keys, reject_nonfinite_literal,
)

REQUEST_NAME = "stop-request"
STOPPED_BY_REQUEST = "stopped-by-request"
STOP_NEED = "retry"
POLL_SECONDS = 0.5
START_SLACK_SECONDS = 5
GRACE_POLLS = 10
WALK_SECONDS = 1
END_SECONDS = (GRACE_POLLS + 2) * WALK_SECONDS + GRACE_POLLS * POLL_SECONDS


class Stopped(Exception):
    """A stop request ended the step's process group."""


def request_path(run_dir: Path) -> Path:
    return Path(run_dir) / REQUEST_NAME


def write_request(run_dir: Path, holder: Mapping[str, object]) -> Path:
    document = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "pid": holder["pid"], "started": holder["started"]}
    text = json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n"
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    temporary = Path(run_dir) / f".{REQUEST_NAME}.{os.getpid()}.{suffix}.tmp"
    published = False
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, request_path(run_dir))
        published = True
        directory = os.open(run_dir, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if not published:
            temporary.unlink(missing_ok=True)
    return request_path(run_dir)


def requested(run_dir: Path, holder: Mapping[str, object]) -> bool:
    try:
        raw = request_path(run_dir).read_bytes()
    except FileNotFoundError:
        return False
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
        return False
    return (isinstance(document, dict) and type(document.get("pid")) is int
            and document["pid"] == holder["pid"] and document.get("started") == holder["started"])


def clear(run_dir: Path) -> None:
    request_path(run_dir).unlink(missing_ok=True)


@contextlib.contextmanager
def publication(run_dir: Path) -> Iterator[None]:
    """Hold the run directory's exclusive flock: a request is published or removed one at a time."""
    descriptor = os.open(run_dir, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _terminate(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


@contextlib.contextmanager
def sigterm_exits() -> Iterator[None]:
    """A SIGTERM raises `SystemExit(143)` inside the block; the previous handler returns after."""
    try:
        previous = signal.signal(signal.SIGTERM, _terminate)
    except ValueError:  # not the main thread: no handler can be installed
        previous = None
    try:
        yield
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def end_group(process: subprocess.Popen) -> tuple[int, ...]:
    """End `process`'s tree through `end_tree`, reap its leader and close its pipes, waiting for no EOF.

    Returns the sorted pids `end_tree` signalled. A descendant that left the group may still hold a pipe's far end;
    closing ours frees the caller."""
    ended = end_tree(process.pid)
    process.wait()
    for pipe in (process.stdin, process.stdout, process.stderr):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()
    return ended


def process_started_at(pid: int) -> datetime | None:
    """The UTC start time of process `pid` as `ps` reports it, or None when it cannot be read."""
    try:
        done = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)],
                              env={**os.environ, "TZ": "UTC", "LC_ALL": "C"},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    text = " ".join(done.stdout.split())
    if done.returncode != 0 or not text:
        return None
    try:
        return datetime.strptime(text, "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def same_process(pid: int, started: str) -> bool:
    """Whether `pid` is alive and began within `START_SLACK_SECONDS` of the recorded `started`."""
    if pid <= 0:
        return False
    try:
        recorded = parse_rfc3339_utc(started)
    except ValueError:
        return False
    actual = process_started_at(pid)
    return actual is not None and abs((recorded - actual).total_seconds()) <= START_SLACK_SECONDS


def began_by(pid: int, started: str) -> bool:
    """Whether `pid` is alive and its process start is no later than `started` plus `START_SLACK_SECONDS`.

    A `started` taken long after the process start (an exec'd engine keeps its pid) still matches; one that precedes
    the process start beyond the slack (a reused pid) does not."""
    if pid <= 0:
        return False
    try:
        recorded = parse_rfc3339_utc(started)
    except ValueError:
        return False
    actual = process_started_at(pid)
    return actual is not None and (actual - recorded).total_seconds() <= START_SLACK_SECONDS


def _walk() -> dict[int, tuple[int, int]] | None:
    """The live processes as {pid: (ppid, pgid)}, or None when `ps` timed out or failed."""
    try:
        done = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,stat="], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=WALK_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    table: dict[int, tuple[int, int]] = {}
    for line in done.stdout.splitlines():
        words = line.split()
        if len(words) == 4 and all(word.isdigit() for word in words[:3]) and not words[3].startswith("Z"):
            table[int(words[0])] = (int(words[1]), int(words[2]))
    return table


def _tree(table: dict[int, tuple[int, int]], root: int, known: set[int]) -> set[int]:
    """`known`, `root`'s group and every descendant of either, as `table` shows them."""
    children: dict[int, list[int]] = {}
    for pid, (ppid, _) in table.items():
        children.setdefault(ppid, []).append(pid)
    found = set(known)
    pending = list(known) + [pid for pid, (_, pgid) in table.items() if pgid == root]
    while pending:
        pid = pending.pop()
        if pid in table:
            found.add(pid)
        for child in children.get(pid, []):
            if child not in found:
                found.add(child)
                pending.append(child)
    return found


def _send(pids, signum: int) -> None:
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signum)


def end_tree(root: int) -> tuple[int, ...]:
    """End `root`, its group and every descendant of either, whatever session each runs in.

    Returns the sorted pids signalled; the module docstring describes the walk, the grace and `END_SECONDS`."""
    known: set[int] = set()
    try:
        os.kill(root, signal.SIGSTOP)
        known.add(root)
    except (ProcessLookupError, PermissionError):  # gone, or a leader left unreaped as a zombie (macOS)
        pass

    def grow(table: dict[int, tuple[int, int]] | None) -> set[int]:
        fresh = set() if table is None else _tree(table, root, known) - known
        known.update(fresh)
        return fresh

    grow(_walk())
    if not known:  # nothing of the tree is left: a step that ended by itself without a trace
        return ()
    for signum in (signal.SIGTERM, signal.SIGCONT):
        _send(known, signum)
    for _ in range(GRACE_POLLS):
        time.sleep(POLL_SECONDS)
        table = _walk()
        fresh = grow(table)
        for signum in (signal.SIGTERM, signal.SIGCONT):
            _send(fresh, signum)
        if table is not None and not any(pid in table for pid in known):
            return tuple(sorted(known))
    table = _walk()
    grow(table)
    _send([pid for pid in known if table is None or pid in table], signal.SIGKILL)
    return tuple(sorted(known))


def end_leftover(pid: int) -> None:
    """End the leftover process group `pid` and its descendants through `end_tree`."""
    end_tree(pid)


def communicate(process: subprocess.Popen, data: bytes | None, *,
                stop: Callable[[], bool] | None,
                timeout: float | None = None,
                drain: float | None = None) -> tuple[bytes, bytes | None]:
    """`process.communicate(data, timeout=timeout)`, raising `Stopped` once `stop()` is true.

    With `drain`, the process's exit ends the wait too, not only the end of its pipes: a slice that
    finds the process ended gives the pipes `drain` seconds more, then closes them and returns what
    was read, so a descendant that outlives the process and holds a pipe cannot hold the caller."""
    if stop is None and drain is None:
        return process.communicate(data, timeout=timeout)
    if data and process.stdin is not None:
        feeder = threading.Thread(target=_feed, args=(process.stdin, data), daemon=True)
        process.stdin = None  # `communicate` leaves stdin to the feeder
        feeder.start()
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        wait = POLL_SECONDS if deadline is None else max(
            0, min(POLL_SECONDS, deadline - time.monotonic()))
        try:
            output = process.communicate(None, timeout=wait)
        except subprocess.TimeoutExpired:
            if stop is not None and stop():
                raise Stopped from None
            if drain is not None and process.poll() is not None:
                output = _drained(process, drain)
                if stop is not None and stop():
                    raise Stopped from None
                return output
            if deadline is not None and time.monotonic() >= deadline:
                raise
        else:
            if stop is not None and stop():
                raise Stopped
            return output


def _drained(process: subprocess.Popen, seconds: float) -> tuple[bytes, bytes | None]:
    """What an ended process printed: its pipes read for at most `seconds`, then closed."""
    try:
        return process.communicate(None, timeout=seconds)
    except subprocess.TimeoutExpired as late:  # a descendant outside the group holds a pipe
        output = late.output or b"", late.stderr or b""
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        process.wait()
        return output


def _feed(stdin, data: bytes) -> None:
    """Write `data` to `stdin` and close it; a child that left or closed its end ends the write."""
    try:
        stdin.write(data)
        stdin.flush()
    except (OSError, ValueError):
        pass
    finally:
        with contextlib.suppress(OSError, ValueError):
            stdin.close()


def pause(seconds: float, stop: Callable[[], bool] | None) -> None:
    """`time.sleep(seconds)`, raising `Stopped` as soon as `stop()` is true, before each slice and after the last."""
    if stop is None:
        time.sleep(seconds)
        return
    left = seconds
    while True:
        if stop():
            raise Stopped
        if left <= 0:
            return
        piece = min(POLL_SECONDS, left)
        time.sleep(piece)
        left -= piece
