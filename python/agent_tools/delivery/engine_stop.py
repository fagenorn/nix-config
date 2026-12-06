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
that times out or fails is a poll that found nothing new, except before the first signals: a root whose first
`DISCOVERY_RETRIES` walks all fail is kept frozen and walked again (each retry a poll counted in the grace), so a
root that dies on SIGTERM cannot leave a child nobody has named. A first walk that finds nothing alive (a root already
reaped with no group member left) returns at once with no pid. A TERM handler may fork a child into a session of its own
and exit before the next walk, which leaves the child to init with no link to the tree: a walk that finds a known pid
gone since the last one therefore also takes every process that began since that walk (it was not in it), has init
(pid 1) for its parent, leads a group of its own or is in a group a known pid leads, and carries this engine's
`OWNER_ENV` token in its environment, and it gets the same two signals. The token is set in `os.environ` when this
module is imported (a token already there, as in an engine nested in a step, is kept; `engine_batch` starts each
engine, and `suite_runner` each member, without its token, so engines or members running side by side never share one), so every step the engine launches with the
environment it inherited hands it down to whatever it forks: a process some other program started in that interval (an
app opened from the Dock, a LaunchAgent, a daemonizing tool) has no link to the step and is never taken. The
environment is read from `/proc/<pid>/environ`, else `ps -E -ww` (the `_owned` reading, bounded by `WALK_SECONDS`), only
for the processes that began since the walk and have init for their parent; one whose environment cannot be read is not
taken, and a launch given an environment of its own without the token is not covered; a reaper other than pid 1 is not
recognised. The grace ends early once no known pid is alive. Every
survivor of a last walk then gets SIGKILL. `END_SECONDS` is the worst case of one call (every walk at its bound, every
poll slept); `end_tree` never reads it as a deadline, it is for callers that budget wall time. `end_group` is the
caller's end of a child it owns: `end_tree`, then the leader's reap and the pipes' close, returning the ended pids.

The walk and the grace are shared. `end_trees(roots)` freezes each root on the caller's thread and hands it to the one
poller thread, started when work arrives and gone when it has none (at most one is ever alive, under a lock), then waits
on a per-root event for at most `END_SECONDS` plus `WAIT_SLACK_SECONDS`; it returns {root: sorted pids signalled}. Each
poll reads the process table once for every root in hand, and each root counts its own `GRACE_POLLS` from the walk it
joined at (a root that joins between polls is first walked at the next one, up to `POLL_SECONDS` later), so the
signals and the grace are those described above. A failure inside the poller SIGKILLs the known pids of every root in
hand and wakes every waiter. `end_tree(root)` is `end_trees([root])[root]`, so every caller shares the poller. The
poller holds at most `MAX_ROOTS` roots; the roots of one call offered past that are ended by the caller at once, with
no grace, no wait and no thread, so a pile-up is bounded: each is frozen, shared walks of the table (at most
`OVERFLOW_WALKS`, each freezing the members it finds) name the tree of every one of them, whatever session a member
runs in, and then every member and each group gets SIGKILL; the sorted members are returned. A root already in hand is
shared, not added twice. A root that is not
a positive `int` (0, a negative pid and a bool mean a group or a broadcast to `kill`) is never signalled and returns
no pid.

The group is always signalled by its id as well, whether or not the table was read: `killpg(root)` with SIGTERM and
SIGCONT beside the first per-pid signals and with SIGKILL beside the last (and when the first walk finds nothing), a
`ProcessLookupError` or `PermissionError` ignored. So a walk that timed out or failed, or a root already gone while its
group lives on, still reaches every member of the group.

`began_by` is the looser reading `engine_shell._adopt_started` uses: the pid is alive and began no later than the
recorded `started` plus the slack, however long before it.

The module imports no other engine module, so `engine_commands` and `engine_session` can use it."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import random
import secrets
import signal
import string
import subprocess
import threading
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Callable, Iterable, Iterator, Mapping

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
WAIT_SLACK_SECONDS = 3
MAX_ROOTS = 64
OVERFLOW_WALKS = 3  # walks (each freezing what it finds) that name the trees of the roots past `MAX_ROOTS`
DISCOVERY_RETRIES = 2  # walks that may fail before the root is signalled unread, the root frozen meanwhile
OWNER_ENV = "ENGINE_STOP_OWNER"
OWNER = os.environ.setdefault(OWNER_ENV, secrets.token_hex(8))  # inherited by everything a step forks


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


def tree_of(table: dict[int, tuple[int, int]], root: int) -> set[int]:
    """What `end_tree(root)` reaches in `table` ({pid: (ppid, pgid)}): `root`, its group and their descendants."""
    return _tree(table, root, {root})


def _owned(pids: Iterable[int]) -> set[int]:
    """The `pids` whose environment carries this engine's `OWNER_ENV` token; one whose environment cannot be read is not."""
    wanted = f"{OWNER_ENV}={OWNER}"
    owned: set[int] = set()
    for pid in sorted(pids):
        try:
            text = Path(f"/proc/{pid}/environ").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            try:
                done = subprocess.run(["ps", "-E", "-ww", "-o", "command=", "-p", str(pid)], stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=WALK_SECONDS, check=False)
            except (OSError, subprocess.SubprocessError):
                continue
            text = done.stdout if done.returncode == 0 else ""
        if wanted in text.split():
            owned.add(pid)
    return owned


def _send(pids, signum: int) -> None:
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signum)


def _send_group(root: int, signum: int) -> None:
    """`signum` to the group whose id is `root`, read or not: gone, or only zombies left, is ignored."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(root, signum)


class _Root:
    """One root in the poller's hand: the pids it knows, how many walks it has had, whether it has been signalled
    and the event its waiter sleeps on."""

    def __init__(self, root: int) -> None:
        self.root = root
        self.known: set[int] = set()
        self.alive: set[int] = set()  # the known pids the last walk found alive
        self.walks = 0
        self.signalled = False
        self.done = threading.Event()

    def ended(self) -> tuple[int, ...]:
        return tuple(sorted(self.known))


_poll_lock = threading.Lock()
_roots: list[_Root] = []
_poller: threading.Thread | None = None


def _step(job: _Root, table: dict[int, tuple[int, int]] | None, orphans: frozenset[int] | set[int] = frozenset()) -> bool:
    """Advance one root by one walk of the shared table; True when the root is done.

    `orphans` is what began since the walk before, has init for its parent and carries the engine's `OWNER_ENV` token:
    taken when a known pid ended meanwhile."""
    known = job.known
    if table is None and not job.signalled and job.walks < DISCOVERY_RETRIES:
        job.walks += 1  # the root stays frozen: signalled now, it could end and leave a detached child nobody names
        return False
    fresh = set() if table is None else _tree(table, job.root, known) - known
    if table is not None and job.signalled and any(pid not in table for pid in job.alive):
        # a handler's child left to init by its parent's exit: one that leads a group of its own or is in a known pid's
        fresh |= {pid for pid in orphans - known if table[pid][1] == pid or table[pid][1] in known}
    known.update(fresh)
    if table is not None:
        job.alive = {pid for pid in known if pid in table}
    first = not job.signalled
    job.signalled = True
    job.walks += 1
    if first:
        if not known:  # nothing of the tree is left: a step that ended by itself without a trace
            _send_group(job.root, signal.SIGKILL)  # a group the table did not show (unread, or a root long gone)
            return True
        _send(known, signal.SIGTERM)
        _send(known, signal.SIGCONT)
        _send_group(job.root, signal.SIGTERM)
        _send_group(job.root, signal.SIGCONT)
        return False
    _send(fresh, signal.SIGTERM)
    _send(fresh, signal.SIGCONT)
    if table is not None and not any(pid in table for pid in known):
        return True
    if job.walks > GRACE_POLLS:  # the grace is over: every survivor of this walk gets SIGKILL
        _send([pid for pid in known if table is None or pid in table], signal.SIGKILL)
        _send_group(job.root, signal.SIGKILL)
        return True
    return False


def _poll() -> None:
    """The poller thread: one walk per cycle for every root in hand, until none is left."""
    global _poller
    previous: set[int] | None = None  # the pids of the last walk that was read
    try:
        while True:
            with _poll_lock:
                hand = list(_roots)
            table = _walk()
            orphans: set[int] = set()
            if table is not None:
                if previous is not None:
                    orphans = _owned({pid for pid, (ppid, _) in table.items() if ppid == 1 and pid not in previous})
                previous = set(table)
            for job in hand:
                if _step(job, table, orphans):
                    with _poll_lock:
                        _roots.remove(job)
                    job.done.set()
            with _poll_lock:
                if not _roots:  # decided under the lock that `end_trees` adds roots under, so none is stranded
                    _poller = None
                    return
            time.sleep(POLL_SECONDS)
    except BaseException:  # a failure wakes every waiter, the roots' known pids killed as the last resort
        with _poll_lock:
            stranded = list(_roots)
            _roots.clear()
            _poller = None
        for job in stranded:
            _send(job.known, signal.SIGKILL)
            job.done.set()
        raise


def _overflow(roots: list[int]) -> dict[int, tuple[int, ...]]:
    """The roots past `MAX_ROOTS`: frozen, their trees named by shared walks (each freezing what it finds), then every
    member and group SIGKILLed on this thread, with no grace and no wait. A table that cannot be read names the root."""
    known = {root: {root} for root in roots}
    _send(roots, signal.SIGSTOP)
    for _ in range(OVERFLOW_WALKS):
        table = _walk()
        if table is None:
            break
        fresh = {root: _tree(table, root, known[root]) - known[root] for root in roots}
        if not any(fresh.values()):
            break
        for root, pids in fresh.items():
            known[root] |= pids
            _send(pids, signal.SIGSTOP)  # a frozen member forks nothing before the next walk
    for root in roots:
        _send(known[root], signal.SIGKILL)
        _send_group(root, signal.SIGKILL)
    return {root: tuple(sorted(pids)) for root, pids in known.items()}


def end_trees(roots: Iterable[int]) -> dict[int, tuple[int, ...]]:
    """End each root, its group and every descendant of either, whatever session each runs in.

    Returns {root: the sorted pids signalled}; the module docstring describes the poller, the grace, the cap and
    `END_SECONDS`."""
    global _poller
    held: dict[int, _Root] = {}
    ended: dict[int, tuple[int, ...]] = {}
    overflowing: list[int] = []
    for root in dict.fromkeys(roots):
        if type(root) is not int or root <= 0:  # 0 and a negative pid are a group or a broadcast to `kill`
            ended[root] = ()
            continue
        with _poll_lock:
            job = next((one for one in _roots if one.root == root), None)  # a root already in hand is shared
            if job is None and len(_roots) >= MAX_ROOTS:
                overflow = True
            else:
                overflow = False
                if job is None:
                    job = _Root(root)
                    with contextlib.suppress(ProcessLookupError, PermissionError):  # gone, or a zombie (macOS)
                        os.kill(root, signal.SIGSTOP)
                        job.known.add(root)
                    _roots.append(job)
                    if _poller is None:
                        _poller = threading.Thread(target=_poll, name="end-trees", daemon=True)
                        _poller.start()
        if overflow:
            overflowing.append(root)
        else:
            held[root] = job
    if overflowing:
        ended.update(_overflow(overflowing))
    deadline = time.monotonic() + END_SECONDS + WAIT_SLACK_SECONDS
    for root, job in held.items():
        job.done.wait(max(0.0, deadline - time.monotonic()))
        ended[root] = job.ended()
    return ended


def end_tree(root: int) -> tuple[int, ...]:
    """End `root`'s tree through the shared poller; the sorted pids signalled."""
    return end_trees([root])[root]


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
