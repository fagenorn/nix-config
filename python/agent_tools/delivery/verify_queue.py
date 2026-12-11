"""The verify slot queue: tickets, holder descriptions and the rule that decides who is admitted next.

Everything lives in the host's verify slot directory, which every account may write to, so every file
is opened through `open_shared`: a symlink, a hard link, a FIFO or a directory at a name is refused
and nothing is read or written through it. No function here sleeps or blocks on a lock.

Files. `queue.lock` is the queue lock: one process at a time takes it (`lock_queue`) to join the
queue, list the waiters or admit one. `ticket-<12 digits>.lock` is one waiting run; its content is the
JSON object `key`, `live`, `repository`, `reserved_until` and `repository_limit` (absent in an older
ticket, which counts 1), `arrived` (an integer arrival stamp, written only when the joiner gives one: the host
build slots do, and `service_order` then serves by it before the number), `charge` (the bytes of a memory budget the
waiter is charged, written only when the joiner gives one: a host build slot waiter on a budget host, issue 2638) and
`activation` (a boolean, written only
when true: the host build slots' activation of main, which `service_order` serves ahead of every other waiter; a
verify ticket never carries it). `slot-<i>.lock` is a verify slot; its
holder writes a JSON object `command`, `pid` and `repository` into it (`record_holder`), and, when the
host gates runs on memory, `at` (epoch seconds it took the slot) and `run_gib` (the memory bound it was
admitted under). `repo-<digest>.lock`
and `repo-<digest>-<k>.lock` are the per-repository locks of the older admission, kept so a run of
an older `verify-slot` and a newer one exclude each other. The short lane keeps its own files,
`short-ticket-<12 digits>.lock` and `short-slot-<i>.lock`: a glob of `ticket-*.lock` or `slot-*.lock`
matches from the start of the name, so an older `verify-slot` never lists a short ticket or holder.
Each lane numbers its tickets on its own; the lane is the file name, never part of the content.

Liveness. A ticket is a waiter only while some process holds its `flock`; nothing else marks it. A
SIGKILLed waiter loses its lock with its process, so its ticket is no waiter and is removed.

Reservation. A waiter that is about to run its command's retry gives its place back with `reserve`:
the ticket keeps its number and carries `reserved_until`, unlocked. A reserved ticket is never a
waiter. The same request (`request_key`: working directory and argv) takes it back with `join`
while `reserved_until` has not passed, or later while some other waiter with a higher number still
waits; any other request numbers a new ticket one past every ticket name present. `join` removes
every expired reservation that no locked ticket with a higher number guards before it numbers the new
ticket, so a request that joins after a reservation expired never keeps it alive, while a waiter that
joined before it expired does.

Admission. Waiters are served activation first, then live, then by ticket number (`service_order`). `admitted` walks
that order: a waiter whose repository already has its ticket's `repository_limit` holders is skipped and
takes no slot, so it never blocks a later one; the others are admitted while slots are free. Holder
counts come from one `read_holders` observation; only an unknown holder makes `holder_counts` count
every held lock of the repository, whatever its index.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re

from agent_tools import canonical
from agent_tools.delivery import verify_history

QUEUE_LOCK = "queue.lock"
TICKET = "ticket-{seq:012d}.lock"
RESUME_SECONDS = 300
NO_HOLDER = "a verify run"
OUTSIDE = "a run outside a repository"
NOTHING = "nothing"
GROUP_LOCK = "repo-{digest}.lock"
EXTRA_GROUP_LOCK = "repo-{digest}-{index}.lock"

LONG_LANE = "long"
SHORT_LANE = "short"
LANES = (LONG_LANE, SHORT_LANE)

_TICKET_NAME = re.compile(r"^ticket-(\d{12})\.lock$")
_SLOT_NAME = re.compile(r"^slot-(\d+)\.lock$")
_SHORT_PREFIX = "short-"
_OPEN_FLAGS = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
_READ_BYTES = 4096
_LOCK_NOW = fcntl.LOCK_EX | fcntl.LOCK_NB
_NO_DESCRIPTOR = (errno.EMFILE, errno.ENFILE)
MAX_COMMAND_CHARS = 200
LEGACY_REPOSITORY_LIMIT = 1


@dataclass(frozen=True)
class Waiter:
    seq: int
    live: bool
    repository: str | None
    key: str
    limit: int = LEGACY_REPOSITORY_LIMIT
    arrived: int | None = None
    charge: int | None = None
    activation: bool = False


@dataclass(frozen=True)
class Holder:
    repository: str | None
    command: str
    known: bool = True
    at: float | None = None
    run_gib: int | None = None


@dataclass
class Ticket:
    path: Path
    descriptor: int
    seq: int
    key: str
    live: bool
    repository: str | None
    limit: int = LEGACY_REPOSITORY_LIMIT
    lane: str = LONG_LANE
    arrived: int | None = None
    charge: int | None = None
    activation: bool = False


def _prefix(lane: str) -> str:
    return _SHORT_PREFIX if lane == SHORT_LANE else ""


def ticket_name(lane: str, seq: int) -> str:
    """The file name of ticket `seq` in `lane`; the short lane's never matches `ticket-*.lock`."""
    return f"{_prefix(lane)}{TICKET.format(seq=seq)}"


def slot_name(lane: str, index: int) -> str:
    """The file name of slot `index` in `lane`; the short lane's never matches `slot-*.lock`."""
    return f"{_prefix(lane)}slot-{index}.lock"


def slot_files(directory: Path, lane: str = LONG_LANE) -> list[Path]:
    """The lane's existing slot files, sorted by slot index."""
    prefix = _prefix(lane)
    pattern = re.compile(rf"^{re.escape(prefix)}slot-(\d+)\.lock$")
    found = []
    for path in directory.glob(f"{prefix}slot-*.lock"):
        match = pattern.match(path.name)
        if match:
            found.append((int(match.group(1)), path))
    return [path for _index, path in sorted(found)]


def open_shared(path: Path) -> int:
    """Open a shared file read-write, creating it with mode 0666 when it does not exist.

    An existing file is opened without `O_CREAT`: a sticky directory refuses an `O_CREAT` open of
    another account's file. Anything but a regular file with one link is closed and raises `OSError`.
    """
    try:
        return verify_history.regular_descriptor(os.open(path, _OPEN_FLAGS), path)
    except FileNotFoundError:
        pass
    old = os.umask(0)
    try:
        return verify_history.regular_descriptor(
            os.open(path, _OPEN_FLAGS | os.O_CREAT | os.O_EXCL, 0o666), path)
    except FileExistsError:
        return verify_history.regular_descriptor(os.open(path, _OPEN_FLAGS), path)
    finally:
        os.umask(old)


def held(path: Path) -> bool:
    """Whether a live process holds the lock file (a file that cannot be probed counts as held)."""
    try:
        descriptor = verify_history.regular_descriptor(os.open(path, _OPEN_FLAGS), path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        fcntl.flock(descriptor, _LOCK_NOW)
    except OSError:
        return True
    finally:
        os.close(descriptor)
    return False


def _group_digest(group: str) -> str:
    return hashlib.sha256(group.encode("utf-8")).hexdigest()[:16]


def group_lock_name(group: str) -> str:
    """The name of the lock file in the slot directory that one repository's holders share."""
    return GROUP_LOCK.format(digest=_group_digest(group))


def repository_lock_paths(directory: Path, group: str, limit: int, count: int) -> list[Path]:
    """The first `limit` lock files of one repository, never more than the host's slot `count`.

    The first is the name older runs already use. However large a caller's `limit`, the list holds
    at most `count` paths (and always the first), so it never grows past the slot count.
    """
    digest = _group_digest(group)
    paths = [directory / group_lock_name(group)]
    paths.extend(directory / EXTRA_GROUP_LOCK.format(digest=digest, index=index)
                 for index in range(1, min(limit, count)))
    return paths


def held_repository_locks(directory: Path, group: str) -> int:
    """The held lock files of one repository in the directory, whatever their index."""
    digest = _group_digest(group)
    name = re.compile(rf"^repo-{digest}(-\d+)?\.lock$")
    return sum(1 for path in directory.glob(f"repo-{digest}*.lock") if name.match(path.name) and held(path))


def request_key(cwd: Path, argv: Sequence[str]) -> str:
    """The identity of one request: its resolved working directory and its command."""
    return canonical.telemetry_digest([str(cwd.resolve()), list(argv)])


def service_order(waiters: Iterable[Waiter]) -> list[Waiter]:
    """Activation waiters first, then live ones, then by arrival stamp when the ticket has one (`arrived`), else by
    ticket number."""
    return sorted(waiters, key=lambda waiter: (not waiter.activation, not waiter.live,
                                               waiter.seq if waiter.arrived is None else waiter.arrived, waiter.seq))


def holder_counts(directory: Path, holders: Sequence[Holder], repositories: Iterable[str]) -> dict[str, int]:
    """Holders per repository; an unknown holder makes each repository's held locks count as well."""
    counts = Counter(holder.repository for holder in holders
                     if holder.known and holder.repository is not None)
    result = dict(counts)
    if any(not holder.known for holder in holders):
        for repository in repositories:
            probed = held_repository_locks(directory, repository)
            result[repository] = max(result.get(repository, 0), probed)
    return result


def admitted(waiters: Iterable[Waiter], counts: Mapping[str, int], free: int) -> list[Waiter]:
    """The waiters that may take the free slots now, in service order."""
    counts = dict(counts)
    chosen: list[Waiter] = []
    for waiter in service_order(waiters):
        if free <= 0:
            break
        repository = waiter.repository
        if repository is not None and counts.get(repository, 0) >= waiter.limit:
            continue
        chosen.append(waiter)
        free -= 1
        if repository is not None:
            counts[repository] = counts.get(repository, 0) + 1
    return chosen


def short_admitted(waiters: Iterable[Waiter], free: int) -> list[Waiter]:
    """The short lane's admission: the first `free` waiters in service order, whatever their repository."""
    return service_order(waiters)[:max(0, free)]


def place(waiters: Iterable[Waiter], seq: int) -> int:
    """The 1-based place of the waiter with ticket number `seq` in service order."""
    return 1 + [waiter.seq for waiter in service_order(waiters)].index(seq)


def holders_text(holders: Sequence[Holder]) -> str:
    """The holders in plain words."""
    if not holders:
        return NOTHING
    return ", ".join(
        NO_HOLDER if not holder.known else f"{holder.repository or OUTSIDE} ({holder.command})"
        for holder in holders)


def lock_queue(directory: Path) -> int | None:
    """Take the queue lock without blocking: its descriptor, or None while another holds it."""
    descriptor = open_shared(directory / QUEUE_LOCK)
    try:
        fcntl.flock(descriptor, _LOCK_NOW)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _content(key: str, live: bool, repository: str | None, reserved_until: float | None,
             limit: int, arrived: int | None = None, charge: int | None = None, activation: bool = False) -> bytes:
    record = {"key": key, "live": live, "repository": repository, "reserved_until": reserved_until,
              "repository_limit": limit}
    if arrived is not None:
        record["arrived"] = arrived
    if charge is not None:
        record["charge"] = charge
    if activation:
        record["activation"] = True
    return json.dumps(record, sort_keys=True).encode("utf-8")


def _write(descriptor: int, data: bytes) -> None:
    os.pwrite(descriptor, data, 0)
    os.ftruncate(descriptor, len(data))


def _parse(descriptor: int) -> dict | None:
    """The ticket's content when it is a well-formed record, else None."""
    try:
        record = json.loads(os.pread(descriptor, _READ_BYTES, 0))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    key, live, repository = record.get("key"), record.get("live"), record.get("repository")
    if "reserved_until" not in record:
        return None
    until = record["reserved_until"]
    if not isinstance(key, str) or not isinstance(live, bool):
        return None
    if repository is not None and not isinstance(repository, str):
        return None
    if until is not None and (isinstance(until, bool) or not isinstance(until, (int, float))):
        return None
    limit = record.get("repository_limit", LEGACY_REPOSITORY_LIMIT)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return None
    arrived = record.get("arrived")
    if arrived is not None and (isinstance(arrived, bool) or not isinstance(arrived, int) or arrived < 0):
        return None
    charge = record.get("charge")
    if charge is not None and (isinstance(charge, bool) or not isinstance(charge, int) or charge < 0):
        return None
    if not isinstance(record.get("activation", False), bool):
        return None
    return record


def _tickets(directory: Path, lane: str = LONG_LANE) -> list[tuple[int, Path]]:
    prefix = _prefix(lane)
    pattern = re.compile(rf"^{re.escape(prefix)}ticket-(\d{{12}})\.lock$")
    found = []
    for path in directory.glob(f"{prefix}ticket-*.lock"):
        match = pattern.match(path.name)
        if match:
            found.append((int(match.group(1)), path))
    return sorted(found)


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _probe(path: Path, shared: bool = False) -> tuple[int, bool] | None:
    """Open a ticket and try its lock: `(descriptor, locked_by_another)`, or None when it is refused.

    A process that has run out of descriptors learns nothing about the ticket, so that error is
    raised rather than read as a refusal: a refused ticket is removed. A `shared` probe takes a shared
    lock, which only a waiter's exclusive lock refuses, so a reader's own shared probe never makes a
    ticket nobody waits on look like a waiter's (issue 2492).
    """
    try:
        descriptor = open_shared(path)
    except OSError as error:
        if error.errno in _NO_DESCRIPTOR:
            raise
        return None
    try:
        fcntl.flock(descriptor, (fcntl.LOCK_SH | fcntl.LOCK_NB) if shared else _LOCK_NOW)
    except BlockingIOError:
        return descriptor, True
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, False


def _close_probed(probed: Sequence[tuple[int, Path, int, bool]]) -> None:
    for _seq, _path, descriptor, _other in probed:
        os.close(descriptor)


def join(directory: Path, key: str, live: bool, repository: str | None, now: float,
         limit: int = LEGACY_REPOSITORY_LIMIT, lane: str = LONG_LANE, arrived: int | None = None,
         charge: int | None = None, activation: bool = False) -> Ticket:
    """Take back this request's reserved ticket or number a new one in `lane`; the caller holds the queue lock.

    `arrived`, an integer stamp, is written into the ticket and orders it ahead of the number (`service_order`); `charge`
    is the waiter's charge against a memory budget, written into it when given; `activation` is written when true and
    puts the ticket ahead of every other."""
    probed: list[tuple[int, Path, int, bool]] = []
    highest = 0
    try:
        for seq, path in _tickets(directory, lane):
            highest = max(highest, seq)
            result = _probe(path)
            if result is not None:
                probed.append((seq, path, result[0], result[1]))
    except BaseException:
        _close_probed(probed)
        raise
    locked = [seq for seq, _path, _descriptor, other in probed if other]
    taken: tuple[int, Path, int] | None = None
    try:
        for seq, path, descriptor, other in probed:
            if other:
                continue
            record = _parse(descriptor)
            until = None if record is None else record["reserved_until"]
            if record is None or until is None:
                continue
            if until <= now and not any(number > seq for number in locked):
                _unlink(path)  # expired, and no waiter stands behind it: this newcomer joined after it
                continue
            if taken is None and record["key"] == key:
                taken = (seq, path, descriptor)
        if taken is None:
            seq = highest + 1
            path = directory / ticket_name(lane, seq)
            descriptor = open_shared(path)
            try:
                fcntl.flock(descriptor, _LOCK_NOW)
            except BaseException:
                os.close(descriptor)
                raise
            taken = (seq, path, descriptor)
        _write(taken[2], _content(key, live, repository, None, limit, arrived, charge, activation))
    except BaseException:
        if taken is not None:
            os.close(taken[2])
        raise
    finally:
        for _seq, _path, descriptor, _other in probed:
            if taken is None or descriptor != taken[2]:
                os.close(descriptor)
    return Ticket(taken[1], taken[2], taken[0], key, live, repository, limit, lane, arrived, charge, activation)


def waiters(directory: Path, own: Ticket, now: float) -> list[Waiter]:
    """The waiters now in `own`'s lane, `own` included; the caller holds the queue lock. Dead tickets are removed."""
    probed: list[tuple[int, Path, int, bool]] = []
    try:
        for seq, path in _tickets(directory, own.lane):
            if path == own.path:
                continue
            result = _probe(path, shared=True)
            if result is None:
                _unlink(path)
                continue
            probed.append((seq, path, result[0], result[1]))
    except BaseException:
        _close_probed(probed)
        raise
    listed = [Waiter(own.seq, own.live, own.repository, own.key, own.limit, own.arrived, own.charge, own.activation)]
    locked = [own.seq] + [seq for seq, _path, _descriptor, other in probed if other]
    try:
        for seq, path, descriptor, other in probed:
            record = _parse(descriptor)
            if other:
                if record is not None and record["reserved_until"] is None:
                    listed.append(Waiter(seq, record["live"], record["repository"], record["key"],
                                         record.get("repository_limit", LEGACY_REPOSITORY_LIMIT),
                                         record.get("arrived"), record.get("charge"), record.get("activation", False)))
                continue
            until = None if record is None else record["reserved_until"]
            if until is None or (until <= now and not any(number > seq for number in locked)):
                _unlink(path)
    finally:
        for _seq, _path, descriptor, _other in probed:
            os.close(descriptor)
    return sorted(listed, key=lambda waiter: waiter.seq)


def reserve(ticket: Ticket, now: float) -> None:
    """Give the ticket's place back for `RESUME_SECONDS`: record the reservation, then release the lock."""
    try:
        _write(ticket.descriptor, _content(ticket.key, ticket.live, ticket.repository,
                                           now + RESUME_SECONDS, ticket.limit, ticket.arrived, ticket.charge,
                                           ticket.activation))
    finally:
        os.close(ticket.descriptor)


def leave(ticket: Ticket) -> None:
    """Remove the ticket and release its lock."""
    try:
        ticket.path.unlink()
    except (FileNotFoundError, PermissionError):
        pass
    finally:
        os.close(ticket.descriptor)


def record_holder(descriptor: int, repository: str | None, command: str,
                  admitted: tuple[float, int] | None = None) -> None:
    """Describe this process as the holder of the slot file `descriptor` locks.

    The command is cut to `MAX_COMMAND_CHARS` so the record fits the reader's `_READ_BYTES`; `admitted`,
    `(epoch seconds, run_gib)` of a run a memory gate let in, counts against any earlier reading.
    """
    record = {"command": command[:MAX_COMMAND_CHARS], "pid": os.getpid(), "repository": repository}
    if admitted is not None:
        record["at"], record["run_gib"] = admitted
    data = json.dumps(record, sort_keys=True).encode("utf-8")
    _write(descriptor, data)


def clear_holder(descriptor: int) -> None:
    """Erase the holder's description from the slot file."""
    os.ftruncate(descriptor, 0)


def _described(descriptor: int) -> Holder | None:
    try:
        record = json.loads(os.pread(descriptor, _READ_BYTES, 0))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    command, pid, repository = record.get("command"), record.get("pid"), record.get("repository")
    if not isinstance(command, str) or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if repository is not None and not isinstance(repository, str):
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        pass
    at, run_gib = record.get("at"), record.get("run_gib")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or isinstance(run_gib, bool) \
            or not isinstance(run_gib, int) or run_gib < 1:
        at = run_gib = None  # a record without both counts as no memory claim
    return Holder(repository, command, at=at, run_gib=run_gib)


def read_holders(directory: Path, lane: str = LONG_LANE) -> list[Holder]:
    """One entry per held slot file of `lane`, in slot order; a held file nobody described is unknown."""
    holders = []
    for path in slot_files(directory, lane):
        try:
            descriptor = open_shared(path)
        except OSError:
            holders.append(Holder(None, "", known=False))
            continue
        try:
            fcntl.flock(descriptor, _LOCK_NOW)
        except BlockingIOError:
            holders.append(_described(descriptor) or Holder(None, "", known=False))
        finally:
            os.close(descriptor)
    return holders
