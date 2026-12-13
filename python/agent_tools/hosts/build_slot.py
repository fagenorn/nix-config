"""The host's build slots (#2447): how many builds the host admits at once, across every run, sprint and account.

The host declaration names the count as `build_slots`; `declared()` reads it, and a
host that declares none, or has no declaration, has no build bound (None). The module lives in the Hosts package,
outside the engine package `size_caps` measures (ADR-delivery-042, ADR-delivery-028). The slots live in one directory for the
host, `$BUILD_SLOT_DIR` when set (a seam for tests) else `DEFAULT_SLOT_DIR`, made with mode 1777 with files of mode
0666, so every account shares them. A slot is an exclusive non-blocking `flock` on `slot-<i>.lock`. The files are
never removed, hold nothing and are opened as `verify_queue.open_shared` does (no link followed, one regular file, no
`O_CREAT` on an existing file).

`take` takes a slot for a block and yields it (a `Slot`: file and descriptor), the inherited slot when the environment
names one, or None when no bound is declared. It never writes to `os.environ`, so threads of one process each take a slot of
their own, and the caller passes the slot to the one process that needs it. `hold` is `take` plus the export: it sets
`AGENT_BUILD_SLOT=<file>:<descriptor>` for its descendants while it holds, for a caller that is one process
(`verify-slot`, `fail-proof`).
The lock belongs to the open file description, so every process that inherits the descriptor (a spawn passes it with
`pass_fds=fds()`) shares it, and a block that took a slot unlocks it as the block ends (#2511), so the slot is free the moment the
run or command that took it ends, whatever a detached child kept open; a holder that is killed never reaches that, so its
surviving work keeps its slot. A process counts as already holding a slot (`inherited`) only when the
descriptor the variable names, in its own table, is that very file and still carries the lock, so a nested start never
takes a second slot or waits on its parent, and nothing readable in the files or the environment lets another process
skip admission: a same-valued variable in a process that never inherited the descriptor names a descriptor of its own,
which cannot hold a lock another process has. With every slot taken `take` calls `on_wait` once, polls every
`POLL_SECONDS`, and calls `on_waited` once when the wait ends, by a slot or by any exception (a signal's exit included); when `wait_limit` seconds pass first it raises
`NoBuildSlot`, and a `stop` that comes true raises `WaitStopped`.

Arrival order (issue 2492, ADR-delivery-042, applying ADR-delivery-022). Waiters are granted slots in the order they
arrived, because a first-free-poller-wins race passed a waiter for 30 minutes on 8 Dec: a waiter that polled just
after each release was always beaten by a later one whose poll fell right after it. A waiter first `announce`s its
arrival (an exclusively locked `arriving-<rank>-<stamp>-<pid>.lock`, taken without `queue.lock`, the stamp being the
host's monotonic clock) and then `join`s the line: under `queue.lock` it takes a numbered `ticket-<12 digits>.lock`
(`verify_queue.join`; the content is its `key`, the caller's identity, by default its pid, its `live` flag and its
arrival stamp) and holds an exclusive `flock` on it while it waits, so a ticket whose holder died is no waiter and the
next queue read removes it (a queue read probes with a shared lock, so a status reader's own shared probe never makes a
dead ticket look held). Service order is an activation first, then live, then arrival stamp (`verify_queue.service_order`), so a waiter that
found `queue.lock` taken and got its ticket late is still ahead of those who arrived after it. `try_admit` runs under
`queue.lock`: the waiter's `place` in that order decides, and only the first waiter takes a slot, when one is free (so
several slots freed at once still go in arrival order, one poll apart), and none while an announced waiter ahead of it
has no ticket yet; a free slot with nobody ahead is taken at once. An activation (issue 2634, ADR-delivery-042: the
`activation` flag of its ticket, announced as `arriving-2-...`) takes the next free slot ahead of every waiter, live
ones included, and skips the `LIVE_MARKER` check; it still takes only a free slot and ends no holder. One activation at a time: it also takes an exclusive `flock` on
`activation-holding.lock` (`ACTIVATION_MARKER`, under `queue.lock`) and keeps it until its slot is freed or its process dies; while another
process holds it, an activation takes nothing and activation waiters and announcements are left out of the order, so
the deliveries behind it are not blocked. A waiter is reported waiting (`on_wait`) only once it
has its ticket. A `queue.lock` another process holds is never waited for: `join` and `try_admit` give up that poll, so
the limit and the stop are seen even while its holder is suspended. `leave` removes the ticket. A live-fault run keeps
its priority through the ticket's `live` flag, and holds `LIVE_MARKER` shared while it waits, so an ordinary waiter of
an older module of this file, which polls the slot files directly, gives a slot it took back rather than pass it; an
ordinary waiter of this module likewise takes none while the marker is held, because the holder is then a live waiter
of an older module that has no ticket. An older live waiter can still take a slot ahead of an ordinary waiter that
polls first, and an older ordinary waiter can take one ahead of the line.

The start rule of a pool host (issue 2787, ADR-delivery-051). On a host whose declaration states `memory_budget_gib`, which is only the
switch that makes the host a pool host (nothing reads its figure), `count` is `POOL_SLOTS`, the pool `slot-0..11.lock`, and `try_admit` applies one
rule under `queue.lock` (`_admit_by_floor`): only the first waiter in service order may start (an activation, then a live-fault run, then ordinary jobs by arrival: the line is first come first served within those classes, ADR-delivery-042), and only when
- fewer than `POOL_SLOTS` slot files are locked;
- the `last-start` stamp is at least `START_SPACING_SECONDS` old, or ahead of now (a clock that stepped back blocks no one);
- `verify_slot.memory_wait(MemoryRule(floor_record, START_ROOM_GIB), now)` answers None: a floor record at most 60 s old shows `START_ROOM_GIB`
  free above the floor (`verify_memory.floor_record` of the declaration), and its stamp is later than the `last-start` stamp (a start waits for
  the next sample rather than ride a reading already used; a `last-start` stamp ahead of now bars no reading).
The taker writes the JSON `kind`, `admitted_at`, ticket `arrived` stamp and ticket `key` (the caller's `key`, by default its pid) of its claim into the slot file it took (a count-only taker leaves it
empty) and rewrites the `last-start` stamp, the epoch second of this start, in the same pass; `kind` is a report label that admission never reads.
`last-start` is a file of the slot directory opened as the other pool files are (`verify_queue.open_shared`); it is never removed. A stamp that cannot be written
frees the slot just taken and raises its `OSError`: no start is admitted without its stamp.
A nested start (`inherited`) never waits and changes nothing in its holder's claim.
When the floor record cannot be read (missing, unreadable, malformed, stamped ahead of the clock or stale) or the declaration cannot be read at a later poll of a
wait (a caller that cannot read it as it begins, `build-slot run`, runs with no bound: `build_slot_run`), admission falls back to `FALLBACK_COUNT` holders at a time (those of every file of the pool counted, a new one taking one of the first
four files), still `START_SPACING_SECONDS` apart, and the process prints one stderr line naming what cannot be read (`FALLBACK_LINE`, once per
process: `_fallback_said` lives as long as the process).
A waiter that is refused says what blocks it in one line (`WAITING_LINE`): the room free above the floor against `START_ROOM_GIB`, the seconds since
the last start, or the cap of `POOL_SLOTS` holders; then `STILL_WAITING_LINE` gives the time waited every `REPORT_SECONDS`. An engine heavy
step or session says them on stderr."""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
import re
import signal
import stat
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, Mapping, Sequence

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import host_admission, procedure_terms, verify_history, verify_queue
from agent_tools.hosts import slot_ancestry

if TYPE_CHECKING:
    from agent_tools.delivery.engine_ledger import RunState

DEFAULT_SLOT_DIR = "/tmp/agent-build-slots"
POOL_SLOTS = 12
START_ROOM_GIB = 8  # the memory a start needs free above the floor
START_SPACING_SECONDS = 10  # no start comes sooner than this after the last one
FALLBACK_COUNT = 4  # the holders at a time while the floor record cannot be read
LAST_START = "last-start"
DIR_ENV = "BUILD_SLOT_DIR"
ENV = slot_ancestry.ENV
HANDED_ENV = slot_ancestry.HANDED_ENV
LIVE_MARKER = "live-waiting.lock"
ACTIVATION_MARKER = "activation-holding.lock"
ACTIVATION_ENV = "AGENT_BUILD_ACTIVATION"
POLL_SECONDS = 0.2
REPORT_SECONDS = 60.0
WAITING_LINE = "waiting to start on this host: {blocked}"
STILL_WAITING_LINE = "still waiting to start on this host: waited {seconds:.1f}s"
FALLBACK_LINE = "build-slot: the floor record is {why}; admitting four at a time, 10 s apart, until it can be read"
UNREAD_WHY = {"future": "stamped ahead of the clock"}
BLOCKED_WHY = {  # what a pool waiter says when it is refused before the start rule is read
    "queue": "another job holds the line's lock; trying again",
    "activation": "another activation holds the line",
    "announced": "a job that arrived earlier is still joining the line",
    "live": "a live-fault run waits ahead of it"}
_fallback_said = False
# No compiler server (VBCSCompiler), no MSBuild server and no reused MSBuild node: each would outlive a .NET build and keep
# the slot's descriptor, and with it the slot (leftover VBCSCompiler servers held slots four times on 9 Dec, #2511).
# Every command started inside a held slot gets these.
DOTNET_ENV = {"UseSharedCompilation": "false", "MSBUILDDISABLENODEREUSE": "1", "DOTNET_CLI_USE_MSBUILD_SERVER": "0"}
QUEUE_RETRY_SECONDS = 0.01
ARRIVING = "arriving-{rank:1d}-{stamp:020d}-{pid}.lock"
_ARRIVING = re.compile(r"arriving-([012])-(\d{20})-\d+\.lock")
ORDINARY_RANK, LIVE_RANK, ACTIVATION_RANK = 0, 1, 2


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
    accepted. A host that states `memory_budget_gib` has the pool of `POOL_SLOTS` files, whatever `build_slots` says."""
    if host_admission.memory_budget_gib(declaration) is not None:
        return POOL_SLOTS
    return declaration.get("build_slots")


def session_holds(repo_slug: str | None) -> bool:
    """True when an agent session of the project whose tracker is `repo_slug` holds a build slot for its whole session
    (ADR-delivery-042): the host declares `build_slots`, and the repository is not in `build_slot_wrapped_repositories` (the
    projects whose recipes take their own slot through `build-slot run`), or the run names none."""
    declaration = host_admission.load_optional_declaration()
    if declaration is None or count(declaration) is None:
        return False
    return repo_slug is None or repo_slug.lower() not in declaration.get("build_slot_wrapped_repositories", ())


def session_kind(repo_slug: str | None) -> str:
    """The job kind of an agent session of the project whose tracker is `repo_slug`: its repository and `session`."""
    return verify_history.job_kind(repo_slug.lower() if repo_slug else None, ["session"])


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
    if not number.isdecimal() or str(path.parent) != str(Path(directory)) or not slot_ancestry.SLOT_NAME.fullmatch(path.name):
        return False
    try:
        named, held = os.lstat(path), os.fstat(int(number))
        if not stat.S_ISREG(named.st_mode) or (named.st_dev, named.st_ino) != (held.st_dev, held.st_ino):
            return False
        if not slot_ancestry.locked(path):
            return False  # the probe got the lock, so no holder has it, and a descriptor of this file alone is none
        fcntl.flock(int(number), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, OverflowError):
        return False
    return True


def fds() -> tuple[int, ...]:
    """The descriptor of the slot this process holds or inherited, empty when it has none: a spawn's `pass_fds`."""
    return (int(os.environ[ENV].rsplit(":", 1)[1]),) if inherited(os.environ) else ()


@dataclass(frozen=True)
class Claim:
    """What a slot file says of its holder, a label for reports: its `kind` (admission never reads it), the epoch second it was
    admitted, the arrival stamp of its ticket (`arrival_stamp`, None when it had none) and the `key` of its ticket (the caller's
    identity, by default its pid; None for a claim written before the key existed)."""

    kind: str | None
    admitted_at: float | None
    arrived: int | None = None
    key: str | None = None


def _claim_bytes(claim: Claim) -> bytes:
    return json.dumps({"admitted_at": claim.admitted_at, "arrived": claim.arrived, "key": claim.key,
                       "kind": claim.kind}, sort_keys=True).encode("utf-8")


def _write(descriptor: int, data: bytes) -> None:
    os.pwrite(descriptor, data, 0)
    os.ftruncate(descriptor, len(data))


def _read_claim(descriptor: int) -> Claim:
    """The claim a slot file holds: its `kind`, `admitted_at`, `arrived` and `key`, and nothing for a field it does not hold or cannot use
    (a claim written before `key` existed reads with no key). A record an older process wrote with more fields is read for these four; the others are ignored."""
    try:
        record = json.loads(os.pread(descriptor, 4096, 0))
        stamp, kind, arrived, key = record.get("admitted_at"), record.get("kind"), record.get("arrived"), record.get("key")
    except (OSError, ValueError, AttributeError):
        return Claim(None, None)
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        stamp = None
    if isinstance(arrived, bool) or not isinstance(arrived, int):
        arrived = None
    return Claim(kind if isinstance(kind, str) else None, stamp, arrived, key if isinstance(key, str) else None)


def _held_files(directory: Path, count: int, first: int = 0) -> Iterator[int | None]:
    """The open descriptor of each of the slot files `first` to `first + count - 1` that is locked now, None for one that cannot be
    opened (it counts as held); a file that does not exist is free. The descriptor is closed when the caller asks for the next."""
    for index in range(first, first + count):
        path = directory / slot_ancestry.SLOT_FILE.format(index=index)
        try:
            descriptor = verify_history.regular_descriptor(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), path)
        except FileNotFoundError:
            continue
        except OSError:
            yield None
            continue
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                yield descriptor
        finally:
            os.close(descriptor)


def held_count(directory: Path, count: int) -> int:
    """How many of the first `count` slot files are locked now; no claim is read, so no file's content can stop an admission."""
    return sum(1 for _ in _held_files(directory, count))


def held_claims(directory: Path, count: int) -> list[Claim]:
    """The claim of each of the first `count` slot files that is locked now (a report's reading); a file nobody locks holds no claim,
    whatever it says. A file that cannot be opened counts as held."""
    return [Claim(None, None) if descriptor is None else _read_claim(descriptor) for descriptor in _held_files(directory, count)]


def _take(directory: Path, count: int, claim: Claim | None = None) -> tuple[Path, int] | None:
    """`(file, descriptor)` of the first slot of `count` that is free, else None; the slot file then holds `claim`, or nothing."""
    for index in range(count):
        path = directory / slot_ancestry.SLOT_FILE.format(index=index)
        descriptor = verify_queue.open_shared(path)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
        except BaseException:
            os.close(descriptor)
            raise
        else:
            try:
                _write(descriptor, b"" if claim is None else _claim_bytes(claim))
            except BaseException:
                os.close(descriptor)
                raise
            return path, descriptor
    return None


@dataclass(frozen=True)
class Pool:
    """A pool host's start rule inputs: the `floor_record` its declaration names, or None with `unread` saying why it cannot be
    consulted (the declaration could not be read, or names no `verify_memory`)."""

    record: Path | None
    unread: str | None = None


def pool() -> Pool | None:
    """The pool rule of this host now, or None on a host that states no `memory_budget_gib` or has no declaration; a declaration
    that cannot be read now gives the fallback of `FALLBACK_COUNT` holders (the caller holds a count it read)."""
    try:
        declaration = host_admission.load_optional_declaration()
    except host_admission.DeclarationError as error:
        return Pool(None, f"unknown, the host declaration is unreadable ({error})")
    if declaration is None or host_admission.memory_budget_gib(declaration) is None:
        return None
    member = host_admission.verify_memory(declaration, None)
    return Pool(None, "not declared") if member is None else Pool(member[0])


def _say_fallback(why: str) -> None:
    """The one stderr line per process that says the pool admits `FALLBACK_COUNT` at a time, and why."""
    global _fallback_said
    if not _fallback_said:
        _fallback_said = True
        print(FALLBACK_LINE.format(why=why), file=sys.stderr)


def _since_last_start(directory: Path, now: float) -> float | None:
    """The seconds since the `last-start` stamp, None when there is none a reader can use (absent, unreadable, not a number)."""
    path = directory / LAST_START
    try:
        descriptor = verify_history.regular_descriptor(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), path)
    except OSError:
        return None
    try:
        stamp = float(os.pread(descriptor, 64, 0))
    except (OSError, ValueError):
        return None
    finally:
        os.close(descriptor)
    return now - stamp if math.isfinite(stamp) else None


def _stamp_start(directory: Path, now: float) -> None:
    """Rewrite the `last-start` stamp to `now`; the caller holds `queue.lock`. Raises `OSError` when it cannot be written."""
    descriptor = verify_queue.open_shared(directory / LAST_START)
    try:
        _write(descriptor, repr(now).encode("utf-8"))
    finally:
        os.close(descriptor)


def pooled() -> bool:
    """True when this host's declaration states `memory_budget_gib`, the member that makes it a pool host; its figure is read by nothing.
    False on a host that states none, and on one with no usable declaration."""
    try:
        declaration = host_admission.load_optional_declaration()
    except host_admission.DeclarationError:
        return False
    return declaration is not None and host_admission.memory_budget_gib(declaration) is not None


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


def _hold_activation(directory: Path) -> int | None:
    """The `ACTIVATION_MARKER` descriptor holding its exclusive lock, None while another process holds the marker."""
    marker = verify_queue.open_shared(directory / ACTIVATION_MARKER)
    try:
        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(marker)
        return None
    except BaseException:
        os.close(marker)
        raise
    return marker


def activation_held(directory: Path) -> bool:
    """Whether a process holds `ACTIVATION_MARKER`: a shared probe that its exclusive lock refuses."""
    try:
        marker = os.open(directory / ACTIVATION_MARKER, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:  # no activation ever took it: a delivery's probe creates nothing
        return False
    try:
        fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(marker)
    return False


@dataclass
class Waiting:
    """One waiter's place in the line: its ticket (None once it has left), its shared `LIVE_MARKER` descriptor and,
    once an activation took a slot, its exclusive `ACTIVATION_MARKER` descriptor (`holding`, which stays with the slot)."""

    ticket: verify_queue.Ticket | None
    marker: int | None = None
    kind: str | None = None
    holding: int | None = None
    blocked: str = ""  # what kept a pool waiter from starting at its last try, in words


@contextlib.contextmanager
def _queue(directory: Path) -> Iterator[bool]:
    """Try `queue.lock` for the block: True while it is held, False when another process holds it (never waited for:
    the caller's own poll comes back, so a stop or a limit is still seen while a holder is suspended)."""
    lock = verify_queue.lock_queue(directory)
    try:
        yield lock is not None
    finally:
        if lock is not None:
            os.close(lock)


def arrival_stamp() -> int:
    """The stamp of an arrival: nanoseconds of the host's monotonic clock, which every process of the host shares."""
    return time.monotonic_ns()


def _rank(live: bool, activation: bool) -> int:
    """The class of a waiter in service order: an activation, then a live waiter, then an ordinary one."""
    return ACTIVATION_RANK if activation else LIVE_RANK if live else ORDINARY_RANK


def announce(directory: Path, arrived: int, live: bool, activation: bool = False) -> tuple[Path, int]:
    """Publish an arrival before any attempt to join: `(file, descriptor)` of an exclusively locked
    `arriving-<rank>-<stamp>-<pid>.lock` (rank 2 an activation, 1 a live waiter, 0 an ordinary one), taken without
    `queue.lock`, so a waiter that has not yet got a ticket is still ahead of every later arrival (`_announced_ahead`)."""
    path = directory / ARRIVING.format(rank=_rank(live, activation), stamp=arrived, pid=os.getpid())
    while True:
        descriptor = verify_queue.open_shared(path)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            named, held = os.stat(path), os.fstat(descriptor)
            if (named.st_dev, named.st_ino) == (held.st_dev, held.st_ino):
                return path, descriptor
        except (BlockingIOError, FileNotFoundError):  # a probe of the new file, or its removal as a dead one: again
            pass
        except BaseException:
            os.close(descriptor)
            raise
        os.close(descriptor)
        time.sleep(QUEUE_RETRY_SECONDS)


def withdraw(announced: tuple[Path, int]) -> None:
    """Remove an announcement and release its lock."""
    path, descriptor = announced
    try:
        path.unlink()
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _announced_ahead(directory: Path, ticket: verify_queue.Ticket, activations: bool = True) -> bool:
    """True when an announcement is ahead of `ticket` in service order (one of a higher class: an activation ahead of a
    live or ordinary waiter, a live one ahead of an ordinary waiter; else an earlier one of its class); an
    announcement nobody holds is removed; an activation announcement is left out when `activations` is false (another
    process holds `ACTIVATION_MARKER`). The caller holds `queue.lock`."""
    ahead = False
    for path in directory.glob("arriving-*.lock"):
        match = _ARRIVING.fullmatch(path.name)
        if match is None:
            continue
        probed = verify_queue._probe(path, shared=True)
        if probed is None:
            verify_queue._unlink(path)
            continue
        os.close(probed[0])
        if not probed[1]:
            verify_queue._unlink(path)
            continue
        rank, stamp = int(match.group(1)), int(match.group(2))
        if rank == ACTIVATION_RANK and not activations:
            continue
        own = _rank(ticket.live, ticket.activation)
        ahead = ahead or rank > own or (rank == own and stamp < (ticket.arrived or 0))
    return ahead


def _live_waiting(directory: Path) -> bool:
    """Whether a live waiter holds `LIVE_MARKER`. Another probe's exclusive lock counts as one, so the later probe waits."""
    try:
        marker = os.open(directory / LIVE_MARKER, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(marker)
    return False


def join(directory: Path, key: str, live: bool, arrived: int | None = None, charge: int | None = None,
         kind: str | None = None, activation: bool = False, repository: str | None = None) -> Waiting | None:
    """Join the line: number a ticket stamped with the arrival (`arrived`, by default now) and the waiter's `charge` under
    `queue.lock`, and register a live waiter in line. The waiter's `kind` is what its slot file records when it takes one,
    and its `repository` (the project it works for, None when unknown) is what its ticket records for a report (`read_slots`);
    admission never reads it.
    An `activation` ticket is served ahead of every other waiter.

    None while another process holds `queue.lock`: the caller polls again."""
    stamp = arrival_stamp() if arrived is None else arrived
    with _queue(directory) as locked:
        if not locked:
            return None
        while True:
            try:
                ticket = verify_queue.join(directory, key, live, repository, time.time(), arrived=stamp, charge=charge,
                                           activation=activation)
                break
            except BlockingIOError:  # `place` probed the new ticket before it was locked: its probe is over in a moment
                time.sleep(QUEUE_RETRY_SECONDS)
    waiting = Waiting(ticket, kind=kind)
    if live:
        try:
            waiting.marker = _register(directory)
        except BaseException:
            leave(waiting)
            raise
    return waiting


def try_admit(directory: Path, count: int, waiting: Waiting, rule: Pool | None = None) -> tuple[Path, int] | None:
    """`(file, descriptor)` of the slot this waiter takes now, else None; a waiter that takes one has left the line.

    Under `queue.lock`: only the first waiter in service order takes a slot, and only when one is free, so a waiter
    never passes one that arrived before it, whatever the order of their polls or the number of slots freed at once,
    nor one that arrived before it and has no ticket yet (`announce`). An ordinary waiter also takes none while a live
    waiter holds `LIVE_MARKER` and is not in this line (a live waiter of an older module of this file has no ticket);
    an activation is served ahead of every waiter, live ones included, so it skips that check. It still takes only a
    free slot (`_take`): it never takes a held one and ends no holder. One activation at a time: it also takes an
    exclusive `flock` on `ACTIVATION_MARKER` (`Waiting.holding`, kept with the slot), under `queue.lock`; while another
    process holds the marker an activation takes nothing, and activation waiters and announcements are left out of the
    order, so the deliveries behind a waiting activation are not blocked. The marker's descriptor is the caller's to close
    when its slot is freed (`take` does; `leave` must not, as the waiter leaves as the slot is taken). None as well while
    another process holds `queue.lock`.

    With a `rule` (a pool host, `pool()`), the first waiter takes the first free file of the pool and writes its claim when the
    start rule lets it (`_admit_by_floor`, the module docstring); the others wait."""
    ticket = waiting.ticket
    if ticket is None:
        raise ValueError("this waiter has left the line")
    if ticket.live and waiting.marker is None:
        waiting.marker = _register(directory)
    with _queue(directory) as locked:
        if not locked:
            waiting.blocked = BLOCKED_WHY["queue"]
            return None
        holding = None
        if ticket.activation:
            holding = _hold_activation(directory)
            if holding is None:
                waiting.blocked = BLOCKED_WHY["activation"]
                return None
            activations = True
        else:
            activations = not activation_held(directory)
        try:
            now = time.time()
            queue = verify_queue.waiters(directory, ticket, now)
            if not activations:
                queue = [waiter for waiter in queue if not waiter.activation]
            if rule is not None:
                if _announced_ahead(directory, ticket, activations):
                    waiting.blocked = BLOCKED_WHY["announced"]
                    return None
                if not ticket.live and not ticket.activation and _live_waiting(directory):
                    waiting.blocked = BLOCKED_WHY["live"]
                    return None
                taken = _admit_by_floor(directory, count, waiting, queue, rule, now)
            else:
                if verify_queue.place(queue, ticket.seq) > 1 or _announced_ahead(directory, ticket, activations):
                    return None
                if not ticket.live and not ticket.activation and _live_waiting(directory):
                    return None
                taken = _take(directory, count)
            if taken is not None:
                leave(waiting)
                waiting.holding, holding = holding, None
            return taken
        finally:
            if holding is not None:
                os.close(holding)


def _admit_by_floor(directory: Path, count: int, waiting: Waiting, queue: Sequence[verify_queue.Waiter],
                    rule: Pool, now: float) -> tuple[Path, int] | None:
    """The slot file this waiter takes when the start rule lets it start now, else None; the caller holds `queue.lock`.

    `waiting.blocked` says what refused it, in words. A start writes the claim label and the `last-start` stamp,
    and a stamp that cannot be written frees the slot and raises its `OSError` rather than admit the start."""
    from agent_tools.delivery import verify_slot  # imported here: `verify_slot` imports this module

    ticket = waiting.ticket
    service = verify_queue.service_order(queue)
    why = rule.unread
    short = None
    since = _since_last_start(directory, now)
    after = now - since if since is not None and since >= 0 else None  # a stamp ahead of now (a clock stepped back) bars no reading
    old = False
    if rule.record is not None:
        answer = verify_slot.memory_wait(verify_slot.MemoryRule(rule.record, START_ROOM_GIB), now, after=after)
        if answer is not None and answer[0] == "unread":
            why = UNREAD_WHY.get(answer[1], answer[1])
        elif answer is not None and answer[0] == "old":
            old = True
        elif answer is not None:
            short = answer
    fallback = why is not None
    if fallback:
        _say_fallback(why)
    limit = FALLBACK_COUNT if fallback else POOL_SLOTS
    held = held_count(directory, count)  # every file of the pool: a start of either mode may have left holders in any of them
    if short is not None:
        blocked = f"only {max(short[1] - short[2], 0):.1f} GiB is free above the floor, and a start needs {START_ROOM_GIB} GiB"
    elif since is not None and 0 <= since < START_SPACING_SECONDS:
        blocked = f"the last start was {since:.1f}s ago, and a start comes {START_SPACING_SECONDS} s after the last"
    elif old:
        blocked = "the floor reading is not later than the last start, and a start waits for the next one"
    elif held >= limit:
        blocked = f"{limit} jobs already run"
    elif ticket.seq != service[0].seq:
        ahead = [waiter.seq for waiter in service].index(ticket.seq)
        blocked = f"{ahead} {'job waits' if ahead == 1 else 'jobs wait'} ahead in line"
    else:
        blocked = ""
    waiting.blocked = blocked
    if blocked:
        return None
    taken = _take(directory, min(count, FALLBACK_COUNT) if fallback else count, Claim(waiting.kind, now, ticket.arrived, ticket.key))
    if taken is not None:
        try:
            _stamp_start(directory, now)
        except BaseException:  # no start is admitted without its stamp, or the next waiter would start with no spacing
            with contextlib.suppress(OSError):
                os.ftruncate(taken[1], 0)
            os.close(taken[1])  # closing the only descriptor of the description frees the lock
            raise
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


def line() -> list[verify_queue.Waiter]:
    """The waiters in line in service order (an activation first, then live ones, then arrival), each with its
    `activation` flag; while a process holds `ACTIVATION_MARKER` the waiting activations come last, as `try_admit`
    leaves them out of the order.

    A read-only reader for `engine status`: it takes no `queue.lock`, creates no directory or file and removes
    nothing. It lists the tickets whose lock another process holds (a ticket nobody holds is no waiter; the next
    queue read of a waiter removes it). The only side effect is a shared `flock` probe held for
    an instant, which `join` outlasts by retrying (the reader holds no `queue.lock`, so it can probe a ticket in the
    moment between its creation and its lock). Empty when the slot directory cannot be read."""
    directory = Path(os.environ.get(DIR_ENV) or DEFAULT_SLOT_DIR)
    waiters = []
    try:
        listed = verify_queue._tickets(directory)
    except OSError:
        return []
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
                    waiters.append(verify_queue.Waiter(seq, record["live"], record["repository"], record["key"],
                                                       arrived=record.get("arrived"),
                                                       activation=record.get("activation", False)))
            except OSError:
                pass
        finally:
            os.close(descriptor)
    ordered = verify_queue.service_order(waiters)
    if any(waiter.activation for waiter in ordered) and activation_held(directory):
        # `try_admit` leaves a waiting activation out of the order while another holds the marker: it is shown last.
        ordered = [*(w for w in ordered if not w.activation), *(w for w in ordered if w.activation)]
    return ordered


def standing(key: str) -> tuple[int | None, bool]:
    """`(place, activation_ahead)` of the waiter named `key`, from one read of `line`: its 1-based place in line, and
    whether an activation waits ahead of it (never for the activation itself). `(None, False)` when no waiter of that
    name is in line."""
    ahead = False
    for index, waiter in enumerate(line()):
        if waiter.key == key:
            return index + 1, ahead
        ahead = ahead or waiter.activation
    return None, False


def place(key: str) -> int | None:
    """The 1-based place in line of the waiter named `key` (`line`), or None when no waiter of that name is in line."""
    return standing(key)[0]


@dataclass(frozen=True)
class SlotState:
    """One declared build slot as `read_slots` found it: `held` when another description holds its lock now, and then the
    claim its file records (`kind`, `admitted_at` and the holder's `key`; each None when it records none)."""

    index: int
    held: bool
    kind: str | None = None
    admitted_at: float | None = None
    key: str | None = None


@dataclass(frozen=True)
class LineState:
    """One waiter of the line as `read_slots` found it: its `key`, the `project` its ticket records (None when it records
    none) and its `age` in seconds since it arrived (None when its ticket records no arrival)."""

    key: str
    project: str | None
    age: float | None


@dataclass(frozen=True)
class SlotReading:
    """What `read_slots` read: every declared slot, in index order, and the waiting line in arrival order."""

    slots: tuple[SlotState, ...]
    waiting: tuple[LineState, ...]


def _slot_state(directory: Path, index: int) -> SlotState:
    """The state of slot file `index` without creating or changing anything, classified as `held_claims` does (`_held_files`):
    a file that is missing or that nobody locks is free (whatever it says); one that cannot be opened counts as held with no claim."""
    for descriptor in _held_files(directory, 1, index):
        if descriptor is None:
            return SlotState(index, True)
        claim = _read_claim(descriptor)
        return SlotState(index, True, claim.kind, claim.admitted_at, claim.key)
    return SlotState(index, False)


def read_slots(now: int | None = None) -> SlotReading:
    """Every declared build slot as taken (with the holder its claim records) or free, and the waiting line in
    arrival order (not service order: `line` ranks an activation and a live waiter first) with each waiter's project and age: the one reading of the slots for a report (`sprint limits`).

    It only reads: it takes no lock but the instant shared `flock` probe of each slot and ticket file (as `line` does), and creates, writes and
    removes nothing (not even the slot directory). `now` is the host's monotonic clock in nanoseconds (`arrival_stamp`), by default read
    now: a waiter's age is `now` minus its arrival stamp, never below 0. No slot and no waiter when the host declares no
    build bound, or its declaration cannot be read."""
    try:
        slots = declared()
    except host_admission.DeclarationError:
        slots = None
    if slots is None:
        return SlotReading((), ())
    directory = Path(os.environ.get(DIR_ENV) or DEFAULT_SLOT_DIR)
    at = arrival_stamp() if now is None else now
    arrival = sorted(line(), key=lambda waiter: (waiter.arrived is None, waiter.arrived or 0, waiter.seq))
    return SlotReading(
        tuple(_slot_state(directory, index) for index in range(slots)),
        tuple(LineState(waiter.key, waiter.repository,
                        None if waiter.arrived is None else max(0, at - waiter.arrived) / 1e9) for waiter in arrival))


def _exit_on_sigterm() -> object:
    """Make SIGTERM an exit (as the engine's sessions do); the handler it replaced, None where none can be installed."""
    try:
        return signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(128 + signum))
    except ValueError:  # not the main thread
        return None


def _restore_sigterm(previous: object) -> None:
    if previous is not None:
        signal.signal(signal.SIGTERM, previous)


def wait_view(state: RunState, now: datetime | None = None) -> RunState:
    """`state` (a run's `engine_ledger.RunState`) as `engine status` shows it: an open `host-build` wait gains `place`
    (its 1-based place in the line, None when it is in none), `activation_ahead` (true when an activation waits ahead of
    it, issue 2634) and `seconds` (`now`, by default the clock, minus `since`, never below 0); any other state is returned as it is, and `state` is not changed."""
    wait = state.wait
    if wait is None or wait["wait"] != procedure_terms.BUILD_WAIT:
        return state
    seconds = ((now or datetime.now(timezone.utc)) - parse_rfc3339_utc(wait["since"])).total_seconds()
    where, ahead = standing(state.run)
    return dataclasses.replace(state, wait={**wait, "place": where, "activation_ahead": ahead, "seconds": max(0, seconds)})


def waiting_after(events: Sequence[Mapping], last: Mapping | None) -> bool:
    """True when `events` end in an open `host-build` wait that began after `last`, one of them (the last decisive)."""
    newest = next((e for e in reversed(events) if e is last or e.get("wait") == procedure_terms.BUILD_WAIT), last)
    return newest is not last and newest["event"] == "wait_started"


@dataclass(frozen=True)
class Slot:
    """A build slot a caller has: its file, its open descriptor, and whether it was inherited (`AGENT_BUILD_SLOT`
    named it) rather than taken. A taken slot's descriptor closes when `take`'s block ends."""

    path: Path
    descriptor: int
    inherited: bool


@contextlib.contextmanager
def take(count: int | None, *, on_wait: Callable[[], None], on_waited: Callable[[], None],
         wait_limit: float | None = None, stop: Callable[[], bool] | None = None, live: bool = False,
         key: str | None = None, exit_on_sigterm: bool = False, kind: str | None = None,
         activation: bool = False, say: Callable[[str], None] | None = None,
         repository: str | None = None) -> Iterator[Slot | None]:
    """Take one of the host's `count` build slots for the block, waiting in line for a free one, and yield it.

    Yields None at once when `count` is None (no bound) or when an ancestor holds a slot it handed no descriptor down
    (`slot_ancestry`, applied only when the environment carries no `HANDED_ENV`: the 2493 engine sets it on everything
    it starts, so only the engine installed before it, which holds one slot for its whole run, is taken for a holder). Two
    routes: the process tables (ps and lsof, or /proc) first, then the name. A holder the tables show is a holder. When the
    tables cannot be read (no ancestor listed, a ps read of the ancestry that times out, exits non-zero or prints no pid
    with no holder among the pids listed before it, an lsof of a slot file that gives no answer, or lsof not showing the process its own open file) the name
    route decides: `AGENT_BUILD_SLOT` naming a regular slot file of the directory that is locked now (a session's shell,
    where the Bash tool closed the descriptor and kept the name). Where the tables answer, a name no ancestor holds open
    is no holder. A leftover that inherited the name is admitted while that slot is locked. Otherwise the caller waits in line; and
    the inherited `Slot` (`inherited` true) at once when the environment names a descriptor that holds a slot. It never writes to `os.environ`, so threads of one process each
    take a slot of their own. Waiters are granted slots in arrival order (`join`, `try_admit`, `leave`), an `activation`
    first, then a `live` one. `key` names the waiter in the line (default: its pid). Raises `NoBuildSlot` when `wait_limit` seconds pass without a slot (a `wait_limit` of 0 joins,
    tries once and leaves), and `WaitStopped` when `stop()` is true on a poll while no slot came. `on_waited` is called
    once on every way out of a wait that `on_wait` began (the slot taken, or any exception, a `SystemExit` from a signal
    handler included), before the ticket is removed. With `exit_on_sigterm`, a SIGTERM that comes while the wait lasts is a
    `SystemExit(143)` (the handler is put back as the wait ends), so the wait's end is reported and the ticket removed.

    `kind` is a label on a host that states `memory_budget_gib` (the module docstring): it is written into the claim and admission
    never reads it; `repository` is the waiter's project, written into its ticket for `read_slots` and never read by admission. An inherited slot is used as it is, without waiting.

    On a pool host with a `say`, a waiter says once, as `on_wait` is called, what blocks its start (`WAITING_LINE`), then
    `STILL_WAITING_LINE` with the time it has waited every `REPORT_SECONDS` while it waits. It is the caller's `on_wait` that says
    nothing about a count of slots on such a host."""
    if count is None:
        yield None
        return
    rule = pool()
    if inherited(os.environ):
        name, number = os.environ[ENV].rsplit(":", 1)
        slot = Slot(Path(name), int(number), True)
        yield slot
        return
    directory = slot_dir()
    if HANDED_ENV not in os.environ and slot_ancestry.held_by_ancestor(directory):
        yield None  # an ancestor holds a slot it handed nothing down: the block runs in it, taking none
        return
    began = time.monotonic()
    deadline = None if wait_limit is None else began + wait_limit
    waited = False
    reported = began
    previous_term = None
    waiting = None
    announced = None
    arrived = arrival_stamp()
    try:
        announced = announce(directory, arrived, live, activation)
        while True:
            if waiting is None:
                waiting = join(directory, str(os.getpid()) if key is None else key, live, arrived, None, kind, activation, repository)
                if waiting is not None:
                    withdraw(announced)
                    announced = None
            if rule is not None:
                rule = pool() or rule  # the declaration is read again at each poll, the floor record at each try
            taken = None if waiting is None else try_admit(directory, count, waiting, rule)
            if taken is not None:
                break
            if waiting is not None and not waited:  # reported waiting only once it has its place in the line
                waited = True
                if exit_on_sigterm:
                    previous_term = _exit_on_sigterm()
                on_wait()
                reported = time.monotonic()
                if rule is not None and say is not None:
                    say(WAITING_LINE.format(blocked=waiting.blocked))
            elif waited and rule is not None and say is not None and time.monotonic() - reported >= REPORT_SECONDS:
                reported = time.monotonic()
                say(STILL_WAITING_LINE.format(seconds=reported - began))
            if stop is not None and stop():
                raise WaitStopped("a stop was requested while every build slot was taken")
            pause = POLL_SECONDS if waiting is not None else QUEUE_RETRY_SECONDS
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise NoBuildSlot(count, wait_limit)
                pause = min(pause, remaining)
            time.sleep(pause)
    except BaseException:  # a stop, the limit, an error or a signal ended the wait: it is reported before the line is left
        if waited:
            _restore_sigterm(previous_term)
            on_waited()
        raise
    finally:
        if announced is not None:
            withdraw(announced)
        if waiting is not None:
            leave(waiting)
    path, descriptor = taken
    try:
        if waited:
            _restore_sigterm(previous_term)
            on_waited()
        yield Slot(path, descriptor, False)
    finally:
        try:
            try:
                with contextlib.suppress(OSError):
                    os.ftruncate(descriptor, 0)  # the claim ends with the holder: an unlocked file that still holds one was left by a kill
                fcntl.flock(descriptor, fcntl.LOCK_UN)  # the lock is the open description's: a child that kept it would hold it on
            finally:
                os.close(descriptor)
        finally:
            if waiting is not None and waiting.holding is not None:
                os.close(waiting.holding)  # the activation marker goes with the slot


@contextlib.contextmanager
def hold(count: int | None, *, on_wait: Callable[[], None], on_waited: Callable[[], None],
         wait_limit: float | None = None, stop: Callable[[], bool] | None = None, live: bool = False,
         key: str | None = None, exit_on_sigterm: bool = False, kind: str | None = None,
         activation: bool = False, say: Callable[[str], None] | None = None) -> Iterator[Slot | None]:
    """`take` a slot for the block and export `AGENT_BUILD_SLOT=<file>:<descriptor>` to the process's descendants while
    it is held (the value it found is put back as the block ends). Yields at once when `count` is None or the
    environment already names a slot. It yields `take`'s `Slot`: the one it took, the inherited one, or None when
    there is no bound or an ancestor holds a slot. The arguments, the waiting and the exceptions are `take`'s."""
    with take(count, on_wait=on_wait, on_waited=on_waited, wait_limit=wait_limit, stop=stop, live=live, key=key,
              exit_on_sigterm=exit_on_sigterm, kind=kind, activation=activation, say=say) as slot:
        if slot is None or slot.inherited:
            yield slot
            return
        previous = os.environ.get(ENV)
        os.environ[ENV] = f"{slot.path}:{slot.descriptor}"
        try:
            yield slot
        finally:
            if previous is None:
                os.environ.pop(ENV, None)
            else:
                os.environ[ENV] = previous


@contextlib.contextmanager
def heavy(is_heavy: bool, *, key: str, stop: Callable[[], bool], ending: Callable[[], bool], stopped: Callable[[], BaseException],
          record: Callable[..., None], kind: str | None = None, repository: str | None = None,
          say: Callable[[str], None] | None = lambda text: print(f"build-slot: {text}", file=sys.stderr)) -> Iterator[Slot | None]:
    """`take` the host's slot for the block of a heavy step or a session (ADR-delivery-042): None when `is_heavy` is false or
    the host declares no bound. A `stop` or the caller's `ending` ends the wait: an ending is the `SystemExit(143)` of a
    SIGTERM, a stop is `stopped()` raised. The wait is reported as `record("wait_started", ...)` and `record("wait_ended", ...)`
    of the `host-build` wait, and queued under `key`; `kind` is a report label and `repository` the project the waiter works for (`take`'s), and on a pool host the wait also says
    on stderr (`say`, `take`'s) what blocks the step."""
    try:
        with take(declared() if is_heavy else None, key=key, exit_on_sigterm=True, kind=kind, repository=repository,
                  on_wait=lambda: record("wait_started", wait=procedure_terms.BUILD_WAIT, until=None),
                  on_waited=lambda: record("wait_ended", wait=procedure_terms.BUILD_WAIT),
                  stop=lambda: stop() or ending(), say=say) as slot:
            yield slot
    except WaitStopped:
        if ending():
            raise SystemExit(128 + signal.SIGTERM) from None
        raise stopped() from None


def with_slot(environ: Mapping[str, str], slot: Slot | None) -> dict[str, str]:
    """A copy of `environ` that names `slot` as the held slot (`AGENT_BUILD_SLOT=<file>:<descriptor>`), or no slot when
    None: an inherited value is stripped, so a process holds only the slot its caller passed it (with `pass_fds`)."""
    env = {key: value for key, value in environ.items() if key != ENV}
    env[HANDED_ENV] = "1"  # the step's descendants are admitted in line, whatever process above them holds a slot
    if slot is not None:
        env[ENV] = f"{slot.path}:{slot.descriptor}"
        env.update(DOTNET_ENV)
    return env


def dotnet_off(environ: Mapping[str, str]) -> dict[str, str]:
    """A copy of `environ` for a command this process starts with the slot it holds (`pass_fds=fds()`): with the .NET
    compiler server and MSBuild node reuse off when it holds one, `environ` unchanged when it holds none."""
    return {**environ, **DOTNET_ENV} if fds() else dict(environ)
