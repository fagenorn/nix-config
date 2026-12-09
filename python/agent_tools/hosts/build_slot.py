"""The host's build slots (#2447): how many builds the host admits at once, across every run, sprint and account.

The host declaration names the count as `build_slots`; `declared()` reads it, and a
host that declares none, or has no declaration, has no build bound (None). The module lives in the Hosts package,
outside the engine package `size_caps` measures (ADR-delivery-042, ADR-delivery-028). The slots live in one directory for the
host, `$BUILD_SLOT_DIR` when set (a seam for tests) else `DEFAULT_SLOT_DIR`, made with mode 1777 with files of mode
0666, so every account shares them. A slot is an exclusive non-blocking `flock` on `slot-<i>.lock`. The files are
never removed, hold nothing and are opened as `verify_queue.open_shared` does (no link followed, one regular file, no
`O_CREAT` on an existing file).

`hold` takes a slot for a block and exports `AGENT_BUILD_SLOT=<file>:<descriptor>` to its descendants while it holds.
The lock belongs to the open file description, so every process that inherits the descriptor (a spawn passes it with
`pass_fds=fds()`) shares it: the slot frees only when the holder and every descendant that kept it have ended, and a
killed holder's surviving work keeps its slot. A process counts as already holding a slot (`inherited`) only when the
descriptor the variable names, in its own table, is that very file and still carries the lock, so a nested start never
takes a second slot or waits on its parent, and nothing readable in the files or the environment lets another process
skip admission: a same-valued variable in a process that never inherited the descriptor names a descriptor of its own,
which cannot hold a lock another process has. With every slot taken `hold` calls `on_wait` once, polls every
`POLL_SECONDS`, and calls `on_waited` once when the wait ends, by a slot or by any exception (a signal's exit included); when `wait_limit` seconds pass first it raises
`NoBuildSlot`, and a `stop` that comes true raises `WaitStopped`.

Arrival order (issue 2492, ADR-delivery-042, applying ADR-delivery-022). Waiters are granted slots in the order they
arrived, because a first-free-poller-wins race passed a waiter for 30 minutes on 8 Dec: a waiter that polled just
after each release was always beaten by a later one whose poll fell right after it. A waiter `join`s the line first:
under `queue.lock` it takes a numbered `ticket-<12 digits>.lock` (`verify_queue.join`; the content is its `key`,
the caller's identity, by default its pid, and its `live` flag) and holds an exclusive `flock` on it while it waits, so a
ticket whose holder died is no waiter and the next queue read removes it. `try_admit` runs under `queue.lock`: the
waiters in service order (`verify_queue.service_order`: live first, then ticket number) and the waiter's `place` in it
decide, and a slot is taken only when that place is within the number of free slots; a free slot with nobody ahead is
taken at once. `leave` removes the ticket. A live-fault run keeps its priority through the ticket's `live` flag, and
every waiter in line also holds `LIVE_MARKER` shared, so an ordinary waiter of an older module of this file, which
polls the slot files directly, gives a slot it took back rather than pass the line; an older live waiter can still
take one ahead of it."""

from __future__ import annotations

import contextlib
import fcntl
from dataclasses import dataclass
import os
import re
import stat
import time
from pathlib import Path
from typing import Callable, Iterator, Mapping

from agent_tools.delivery import host_admission, verify_history, verify_queue

DEFAULT_SLOT_DIR = "/tmp/agent-build-slots"
DIR_ENV = "BUILD_SLOT_DIR"
ENV = "AGENT_BUILD_SLOT"
LIVE_MARKER = "live-waiting.lock"
POLL_SECONDS = 0.2
QUEUE_RETRY_SECONDS = 0.01
_SLOT_NAME = re.compile(r"slot-\d+\.lock")


class NoBuildSlot(Exception):
    """Every one of the `count` build slots stayed taken for the whole `wait_limit`."""

    def __init__(self, count: int, wait_limit: float | None) -> None:
        super().__init__(f"no build slot of {count} came free within {wait_limit}s")
        self.count = count


class WaitStopped(Exception):
    """The caller's `stop` came true while every build slot was taken; `on_waited` has been called."""


def slot_dir() -> Path:
    """The host's build slot directory, made (sticky, world-writable) when absent."""
    directory = Path(os.environ.get(DIR_ENV) or DEFAULT_SLOT_DIR)
    directory.parent.mkdir(parents=True, exist_ok=True)
    old = os.umask(0)
    try:
        os.mkdir(directory, 0o1777)
    except FileExistsError:
        pass
    finally:
        os.umask(old)
    status = os.lstat(directory)
    if not stat.S_ISDIR(status.st_mode):
        raise NotADirectoryError(f"{directory} is not a directory")
    if status.st_uid == os.getuid() and stat.S_IMODE(status.st_mode) != 0o1777:
        os.chmod(directory, 0o1777)
    return directory


def declared() -> int | None:
    """The host's declared build slot count, or None when it declares none (no build bound)."""
    declaration = host_admission.load_optional_declaration()
    return None if declaration is None else count(declaration)


def count(declaration: dict) -> int | None:
    """The host's declared build slot count, None when it declares none; `declaration` is one `validate_declaration`
    accepted."""
    return declaration.get("build_slots")


def inherited(environ: Mapping[str, str]) -> bool:
    """True when `environ` names a descriptor of this process that holds a slot of the configured directory.

    The descriptor must be the slot file itself, never a link, and the file must be locked by someone: a fresh probe
    that gets the lock proves none holds it. The lock must then be this descriptor's own: a lock another description
    holds refuses this process's `LOCK_EX` attempt on it, and a lock this description holds is already ours, so the
    attempt changes nothing."""
    value = environ.get(ENV)
    if not value or ":" not in value:
        return False
    name, number = value.rsplit(":", 1)
    directory = os.environ.get(DIR_ENV) or DEFAULT_SLOT_DIR
    path = Path(name)
    if not number.isdecimal() or str(path.parent) != str(Path(directory)) or not _SLOT_NAME.fullmatch(path.name):
        return False
    try:
        named, held = os.lstat(path), os.fstat(int(number))
        if not stat.S_ISREG(named.st_mode) or (named.st_dev, named.st_ino) != (held.st_dev, held.st_ino):
            return False
        probe = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False  # the probe got the lock, so no holder has it, and a descriptor of this file alone is none
        except BlockingIOError:
            pass
        finally:
            os.close(probe)
        fcntl.flock(int(number), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, OverflowError):
        return False
    return True


def fds() -> tuple[int, ...]:
    """The descriptor of the slot this process holds or inherited, empty when it has none: a spawn's `pass_fds`."""
    return (int(os.environ[ENV].rsplit(":", 1)[1]),) if inherited(os.environ) else ()


def _take(directory: Path, count: int) -> tuple[Path, int] | None:
    """`(file, descriptor)` of the first slot of `count` that is free, else None."""
    for index in range(count):
        path = directory / f"slot-{index}.lock"
        descriptor = verify_queue.open_shared(path)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
        except BaseException:
            os.close(descriptor)
            raise
        else:
            return path, descriptor
    return None


def _register(directory: Path) -> int | None:
    """The marker descriptor holding a shared lock, `None` while a probe holds it exclusively."""
    marker = verify_queue.open_shared(directory / LIVE_MARKER)
    try:
        fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(marker)
        return None
    except BaseException:
        os.close(marker)
        raise
    return marker


@dataclass
class Waiting:
    """One waiter's place in the line: its ticket (None once it has left) and its shared `LIVE_MARKER` descriptor."""

    ticket: verify_queue.Ticket | None
    marker: int | None = None


@contextlib.contextmanager
def _queue(directory: Path) -> Iterator[None]:
    """Hold `queue.lock` for the block; the lock is held only for a moment, so a taken lock is retried."""
    while True:
        lock = verify_queue.lock_queue(directory)
        if lock is not None:
            break
        time.sleep(QUEUE_RETRY_SECONDS)
    try:
        yield
    finally:
        os.close(lock)


def _free(directory: Path, count: int) -> int:
    """How many of the `count` slots nobody holds now (a probe takes a free slot's lock for a moment, shared)."""
    free = 0
    for index in range(count):
        descriptor = verify_queue.open_shared(directory / f"slot-{index}.lock")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            free += 1
        except BlockingIOError:
            pass
        finally:
            os.close(descriptor)
    return free


def join(directory: Path, key: str, live: bool) -> Waiting:
    """Join the line behind every waiter already in it: number a ticket under `queue.lock` and register in line."""
    with _queue(directory):
        while True:
            try:
                ticket = verify_queue.join(directory, key, live, None, time.time())
                break
            except BlockingIOError:  # `place` probed the new ticket before it was locked: its probe is over in a moment
                time.sleep(QUEUE_RETRY_SECONDS)
    waiting = Waiting(ticket)
    try:
        waiting.marker = _register(directory)
    except BaseException:
        leave(waiting)
        raise
    return waiting


def try_admit(directory: Path, count: int, waiting: Waiting) -> tuple[Path, int] | None:
    """`(file, descriptor)` of the slot this waiter takes now, else None; a waiter that takes one has left the line.

    Under `queue.lock`: the waiter's place in service order must be within the free slot count, so a waiter never
    passes one that arrived before it, whatever the order of their polls."""
    ticket = waiting.ticket
    if ticket is None:
        raise ValueError("this waiter has left the line")
    if waiting.marker is None:
        waiting.marker = _register(directory)
    with _queue(directory):
        queue = verify_queue.waiters(directory, ticket, time.time())
        if verify_queue.place(queue, ticket.seq) > _free(directory, count):
            return None
        taken = _take(directory, count)
        if taken is not None:
            leave(waiting)
        return taken


def leave(waiting: Waiting) -> None:
    """Remove the waiter's ticket and its marker; a second call does nothing."""
    ticket, waiting.ticket = waiting.ticket, None
    marker, waiting.marker = waiting.marker, None
    try:
        if ticket is not None:
            verify_queue.leave(ticket)
    finally:
        if marker is not None:
            os.close(marker)


def place(key: str) -> int | None:
    """The 1-based place in line of the waiter named `key`, or None when no waiter of that name is in line.

    A read-only reader for `engine status`: it takes no `queue.lock`, creates no directory or file and removes
    nothing. It lists the tickets whose lock another process holds (a ticket nobody holds is no waiter; the next
    queue read of a waiter removes it) in service order. The only side effect is a shared `flock` probe held for
    an instant, which `join` outlasts by retrying (the reader holds no `queue.lock`, so it can probe a ticket in the
    moment between its creation and its lock)."""
    directory = Path(os.environ.get(DIR_ENV) or DEFAULT_SLOT_DIR)
    waiters = []
    try:
        listed = verify_queue._tickets(directory)
    except OSError:
        return None
    for seq, path in listed:
        try:
            descriptor = verify_history.regular_descriptor(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), path)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                record = verify_queue._parse(descriptor)
                if record is not None and record["reserved_until"] is None:
                    waiters.append(verify_queue.Waiter(seq, record["live"], record["repository"], record["key"]))
            except OSError:
                pass
        finally:
            os.close(descriptor)
    for index, waiter in enumerate(verify_queue.service_order(waiters)):
        if waiter.key == key:
            return index + 1
    return None


@contextlib.contextmanager
def hold(count: int | None, *, on_wait: Callable[[], None], on_waited: Callable[[], None],
         wait_limit: float | None = None, stop: Callable[[], bool] | None = None, live: bool = False,
         key: str | None = None) -> Iterator[None]:
    """Hold one of the host's `count` build slots for the block, waiting in line for a free one.

    Yields at once when `count` is None or the environment names a descriptor that holds a slot. Waiters are granted
    slots in arrival order (`join`, `try_admit`, `leave`), a `live` one first. `key` names the waiter in the line
    (default: its pid). Raises `NoBuildSlot` when `wait_limit` seconds pass without a slot (a `wait_limit` of 0 joins,
    tries once and leaves), and `WaitStopped` when `stop()` is true on a poll while no slot came. `on_waited` is called
    once on every way out of a wait that `on_wait` began (the slot taken, or any exception, a `SystemExit` from a signal
    handler included), before the ticket is removed."""
    if count is None or inherited(os.environ):
        yield
        return
    directory = slot_dir()
    deadline = None if wait_limit is None else time.monotonic() + wait_limit
    waited = False
    waiting = join(directory, str(os.getpid()) if key is None else key, live)
    try:
        while True:
            taken = try_admit(directory, count, waiting)
            if taken is not None:
                break
            if not waited:
                waited = True
                on_wait()
            if stop is not None and stop():
                raise WaitStopped("a stop was requested while every build slot was taken")
            pause = POLL_SECONDS
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise NoBuildSlot(count, wait_limit)
                pause = min(pause, remaining)
            time.sleep(pause)
    except BaseException:  # a stop, the limit, an error or a signal ended the wait: it is reported before the line is left
        if waited:
            on_waited()
        raise
    finally:
        leave(waiting)
    path, descriptor = taken
    previous = os.environ.get(ENV)
    try:
        os.environ[ENV] = f"{path}:{descriptor}"
        if waited:
            on_waited()
        yield
    finally:
        if previous is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = previous
        os.close(descriptor)
