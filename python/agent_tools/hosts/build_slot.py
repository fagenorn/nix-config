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
host's monotonic clock; made under a staging name, locked, then renamed, so never seen unlocked; a file removed under
its creator is announced again under its first stamp, at the next poll)
and then `join`s the line: under `queue.lock` it takes a numbered `ticket-<12 digits>.lock`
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

The memory budget (issue 2638, ADR-delivery-051, `agent_tools.hosts.build_budget`). On a host whose declaration states `memory_budget_gib`,
`count` is `build_budget.MAX_HOLDERS`, the pool `slot-0..11.lock`, and `kind` (`verify_history.job_kind`; none charges as an
unmeasured kind) names what a holder is charged. Under `queue.lock` the taker writes the JSON `kind`, `charge`,
`admitted_at` and ticket `arrived` stamp of its claim into the slot file it took (a count-only taker leaves it empty), and a ticket carries the waiter's
`charge`. `try_admit` then lets the waiter start that `Admission.next_start` picks over the live line, reservation included,
from the charges held in the locked slot files only (a locked file with no charge, an older generation's, counts 8 GiB) and the
charges admitted since the floor reading, and the charges of the holders that arrived after the first waiter (it reserves room
against them: `build_budget.next_start`). A first waiter whose charge can never fit above the floor runs alone (ADR-delivery-051): the
waiter that reserves is then the first that can fit, jobs pass it for `build_budget.ALONE_PASS_SECONDS` of its wait, then the
line drains, and it starts once nothing is held, writing `alone` in its claim and saying so (`BUDGET_ALONE_LINE`); while a claim says
`alone` nothing else starts, until a reading taken after it started shows its charge free (`Admission.alone_fits`). A charge is classed
as never fitting only on a reading taken after the last holder ended (`last_ended`: each holder empties its claim and stamps its slot file as it ends; the first admission pass under `queue.lock` that finds a claim
in an unlocked file, which only a holder killed with SIGKILL leaves, empties it and stamps it at now, `_end_killed`; the same pass re-stamps at now an unlocked file stamped ahead of now, which a clock that stepped back leaves, `_restamp_future`, so a never-fit head waits at most one more floor reading), so a reading taken while a killed holder ran does not count as settled, and an
ordinary session is not started alone on a reading older than the memory its predecessors freed. A nested start (`inherited`) never waits: one of a kind charged more than its holder's
claim raises that claim in the slot file for its block, as an entry of its own in the claim's `raises` that it removes as the block ends
(`_raise_claim`: both under `queue.lock`, tried for up to `RAISE_LOCK_SECONDS`), so children that end out of order leave no over-charge. When the history or the floor record cannot be read
the admission is `build_budget.FALLBACK_COUNT` holders at a time (those of every file of the pool counted, a new one taking
one of the first four files) under today's first-waiter rule; so it is when the declaration cannot be read as a start begins. The
count `Admission` names the input that failed (`unread`), and `_blocker` says that input cannot be read, not always the history or the floor record.
A holder whose runner samples its process tree (`build-slot run`, `verify-slot run`, through `verify_tree.TreePeak`) rewrites the
claim it took with `used`/`used_at` at each reading (`publish_use`: one try under `queue.lock`, skipped when that lock is busy);
a use older than 60 s, or stamped ahead of now, is stale, and it is gone when the next taker writes its claim. The never-fits judgement
counts what each holder frees when it ends (`Claim.freeing`): its use while fresh, else its charge, so a holder that samples nothing
counts at its charge; the budget sum and the `admitted`/`passed` figures stay on charges.
Only the first waiter in service order is told that it runs alone (`_blocker`); a never-fit job behind it gets the ordinary words.
A claim records its holder's pid (`holder`, written by `_take`). While a file is locked and its claim says `alone`, a holder that is dead
(`os.kill(pid, 0)` raises ESRCH; EPERM counts as alive) leaves a leaked claim, which a child that kept the descriptor holds locked: `held_claims`
returns it without its `alone` flag, so it no longer holds the pool alone but keeps its charge (the child may still use memory), and `_take` still skips the file. The first `_admit_by_budget` pass under
`queue.lock` that finds one rewrites it with `orphaned` and stamps the file (`_orphan_claims`); the pid is read no more after that, and
`last_ended` counts the stamp of an orphaned claim's file though it is locked. A reused pid reads as alive and keeps the pool held, only
until the child closes the descriptor. A non-alone claim with a dead holder keeps its charge too.
A waiter that is refused says what blocks it (`_blocker`) in its waiting words, which show the effective budget and what cut it
below the declared one; an engine heavy step or session says them on stderr."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import fcntl
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import re
import secrets
import signal
import stat
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, Mapping, Sequence

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import host_admission, procedure_terms, verify_history, verify_queue
from agent_tools.hosts import build_budget, slot_ancestry

if TYPE_CHECKING:
    from agent_tools.delivery.engine_ledger import RunState

DEFAULT_SLOT_DIR = "/tmp/agent-build-slots"
POOL_SLOTS = build_budget.MAX_HOLDERS
DIR_ENV = "BUILD_SLOT_DIR"
ENV = slot_ancestry.ENV
HANDED_ENV = slot_ancestry.HANDED_ENV
LIVE_MARKER = "live-waiting.lock"
ACTIVATION_MARKER = "activation-holding.lock"
ACTIVATION_ENV = "AGENT_BUILD_ACTIVATION"
POLL_SECONDS = 0.2
RAISE_LOCK_SECONDS = 5.0  # how long a nested raise tries `queue.lock` before it goes on without it
RAISE_POLL_SECONDS = 0.05
BUDGET_REPORT_SECONDS = 60.0
BUDGET_WAITING_LINE = ("waiting for the memory budget of this host: {held:.1f} GiB of {budget:.1f} held by {jobs} "
                       "{noun}, and this job needs {needs:.1f} GiB{cut}{blocked}")
BUDGET_CUT_TEXT = " (declared {declared:g} GiB, less the {cut:.1f} GiB that CI jobs held at once in the last 7 days)"
BUDGET_ALONE_TEXT = ("THIS JOB RUNS ALONE: its charge is more than the {ever:.1f} GiB that can be free above the floor with the "
                     "holders it waits on, so it starts above the floor margin once nothing else is held; other jobs pass it for "
                     "{minutes:g} minutes of its wait at most, then the line drains for it")
BUDGET_ALONE_AHEAD_TEXT = ("the first waiter's {ahead:.1f} GiB runs alone above the floor margin, so the line drains for it and "
                           "nothing starts before it")
BUDGET_ALONE_HELD_TEXT = "a job that runs alone above the floor margin holds the budget, and nothing starts beside it"
BUDGET_ALONE_LINE = ("THE JOB {job} RUNS ALONE ABOVE THE FLOOR MARGIN: its charge {charge:.1f} GiB is more than the {free:.1f} GiB "
                     "free above the floor now; nothing else is admitted while it runs, and the floor watcher may still stop it")
BUDGET_STILL_WAITING_LINE = "still waiting for the memory budget of this host: waited {seconds:.1f}s"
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
    """What a holder of a slot file is charged: its `kind`, its `charge` in bytes, the epoch second it was admitted and the
    arrival stamp of its ticket (`arrival_stamp`, None when it had none), which says whether it passed a waiter, and whether it
    runs `alone`: nothing else is admitted while a claim says so. `used` is the holder's latest tree reading in bytes and `used_at` the
    epoch second `publish_use` wrote it (None for a holder that samples nothing): a reader treats a use older than
    `build_budget.FLOOR_STALE_SECONDS`, or stamped ahead of now, as stale. `raises` is the charge each nested child of the holder
    raised the claim to, by the raiser's token (`_raise_claim`); `charge` of a claim `_read_claim` returns is the effective
    one, the highest of `base` (the charge written, set only when a raise lifted `charge` above it) and the raises. `holder` is the
    pid of the process that took the slot (`_take`), read only while the file is locked and the claim says `alone`; `orphaned` is
    set by the first admission pass that finds the holder of an alone claim dead (`_orphan_claims`), and the pid is then read no more."""

    kind: str | None
    charge: int
    admitted_at: float | None
    arrived: int | None = None
    alone: bool = False
    used: int | None = None
    used_at: float | None = None
    raises: Mapping[str, int] = dataclasses.field(default_factory=dict)
    base: int | None = None
    holder: int | None = None
    orphaned: bool = False

    def leaked(self) -> bool:
        """True for an alone claim whose holder is dead, or that is marked `orphaned`: it no longer holds the pool alone, though a
        surviving child may keep its file locked and still use the charge, which it keeps (`held_claims` drops only the flag)."""
        return self.alone and (self.orphaned or (self.holder is not None and _process_gone(self.holder)))

    def freeing(self, now: float) -> int:
        """The bytes this holder frees when it ends, for the never-fits judgement: its `used` while that is fresh (`used_at` within
        `build_budget.FLOOR_STALE_SECONDS` of `now` and not ahead of it), else its `charge`, as for a holder that samples nothing."""
        if self.used is not None and self.used_at is not None and 0 <= now - self.used_at <= build_budget.FLOOR_STALE_SECONDS:
            return self.used
        return self.charge


def _process_gone(pid: int) -> bool:
    """True when `os.kill(pid, 0)` says there is no such process; EPERM (another account's) and any other answer count as alive,
    so a reused pid keeps the claim: that errs toward blocking, never toward over-admitting."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _claim_bytes(claim: Claim) -> bytes:
    return json.dumps({"admitted_at": claim.admitted_at, "alone": claim.alone, "arrived": claim.arrived,
                       "charge": claim.charge if claim.base is None else claim.base, "kind": claim.kind,
                       "holder": claim.holder, "orphaned": claim.orphaned, "raises": dict(claim.raises),
                       "used": claim.used, "used_at": claim.used_at},
                      sort_keys=True).encode("utf-8")


def _write(descriptor: int, data: bytes) -> None:
    os.pwrite(descriptor, data, 0)
    os.ftruncate(descriptor, len(data))


def _read_claim(descriptor: int) -> Claim:
    """The claim a slot file holds, `UNMEASURED_BYTES` and no admission time when it holds none a reader can use. Its `charge` is
    the effective one: the claim's own or its highest raise."""
    try:
        record = json.loads(os.pread(descriptor, 4096, 0))
        charge, stamp, kind = record["charge"], record.get("admitted_at"), record.get("kind")
        if isinstance(charge, bool) or not isinstance(charge, int) or charge < 0:
            raise ValueError(charge)
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            stamp = None
        arrived = record.get("arrived")
        if isinstance(arrived, bool) or not isinstance(arrived, int):
            arrived = None
        used, used_at = record.get("used"), record.get("used_at")
        if (isinstance(used, bool) or not isinstance(used, int) or used < 0
                or isinstance(used_at, bool) or not isinstance(used_at, (int, float))):
            used, used_at = None, None
        raised = record.get("raises")
        raises = {} if not isinstance(raised, dict) else {
            token: value for token, value in raised.items()
            if isinstance(token, str) and isinstance(value, int) and not isinstance(value, bool) and value >= 0}
        effective = max([charge, *raises.values()])
        holder = record.get("holder")
        if isinstance(holder, bool) or not isinstance(holder, int) or holder <= 0:
            holder = None
        return Claim(kind if isinstance(kind, str) else None, effective, stamp, arrived, record.get("alone") is True, used, used_at,
                     raises, charge if effective != charge else None, holder, record.get("orphaned") is True)
    except (OSError, ValueError, KeyError, TypeError):
        return Claim(None, build_budget.UNMEASURED_BYTES, None)


def held_claims(directory: Path, count: int) -> list[Claim]:
    """The claim of each of the first `count` slot files that is locked now; a file nobody locks holds no claim, whatever it says.

    A file that cannot be opened counts as held and unmeasured, a file that does not exist as free."""
    claims = []
    for index in range(count):
        path = directory / slot_ancestry.SLOT_FILE.format(index=index)
        try:
            descriptor = verify_history.regular_descriptor(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), path)
        except FileNotFoundError:
            continue
        except OSError:
            claims.append(Claim(None, build_budget.UNMEASURED_BYTES, None))
            continue
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                claim = _read_claim(descriptor)
                # a leaked alone claim drops its flag and keeps its charge: the child that kept the file may still use memory
                claims.append(dataclasses.replace(claim, alone=False) if claim.leaked() else claim)
        finally:
            os.close(descriptor)
    return claims


def _orphan_claims(directory: Path, count: int) -> None:
    """Mark `orphaned`, and so stamp the file, each locked slot file whose alone claim has a dead holder and is not marked yet. The
    caller holds `queue.lock`. flock is advisory, so the write goes through a lock a surviving child keeps."""
    for index in range(count):
        path = directory / slot_ancestry.SLOT_FILE.format(index=index)
        with contextlib.suppress(OSError):
            descriptor = verify_history.regular_descriptor(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), path)
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    claim = _read_claim(descriptor)
                    if claim.leaked() and not claim.orphaned:
                        _write(descriptor, _claim_bytes(dataclasses.replace(claim, orphaned=True)))
            finally:
                os.close(descriptor)


def _end_killed(directory: Path, count: int) -> None:
    """Empty, and stamp at now, each unlocked slot file that still holds a claim. The caller holds `queue.lock`. A holder that ends
    normally empties its claim before it unlocks (`take`), so only a holder killed with SIGKILL leaves one, stamped at its start
    (its admission): it is dated by the first admission pass that finds it, so `last_ended` never dates it by its admission."""
    for index in range(count):
        path = directory / slot_ancestry.SLOT_FILE.format(index=index)
        with contextlib.suppress(OSError):
            descriptor = verify_history.regular_descriptor(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), path)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if os.pread(descriptor, 1, 0):
                    os.ftruncate(descriptor, 0)
                    os.utime(descriptor)
            except BlockingIOError:
                pass  # held: a live holder's claim, or a leaked one `_orphan_claims` marks
            finally:
                os.close(descriptor)


def _restamp_future(directory: Path, count: int, now: float) -> None:
    """Re-stamp at `now` each unlocked slot file whose mtime is ahead of `now`. The caller holds `queue.lock`. A clock that stepped back
    leaves the file a holder ended in stamped in the future, and no reading would ever be taken after it: the stamp is moved to now once,
    so a reading taken after this pass settles."""
    for index in range(count):
        path = directory / slot_ancestry.SLOT_FILE.format(index=index)
        with contextlib.suppress(OSError):
            descriptor = verify_history.regular_descriptor(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), path)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if os.fstat(descriptor).st_mtime > now:
                    os.utime(descriptor)
            except BlockingIOError:
                pass  # held: its holder stamps it as it ends
            finally:
                os.close(descriptor)


def last_ended(directory: Path, count: int) -> float:
    """The epoch second the last holder of the pool ended: the latest change of a slot file nobody holds, or of one whose alone claim
    is marked `orphaned` (`_orphan_claims`: its holder is dead, though a child keeps the file locked). A holder stamps its
    file as it ends (`take`), emptying its claim first; a holder that was killed ends in no such way, so the first admission pass that
    finds its claim in an unlocked file empties it and stamps it at now (`_end_killed`), and it is dated by that pass, never by its admission."""
    ended = 0.0
    for index in range(count):
        with contextlib.suppress(OSError):
            path = directory / slot_ancestry.SLOT_FILE.format(index=index)
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    if not _read_claim(descriptor).orphaned:
                        continue
                ended = max(ended, os.fstat(descriptor).st_mtime)
            finally:
                os.close(descriptor)
    return ended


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
                _write(descriptor, b"" if claim is None else _claim_bytes(dataclasses.replace(claim, holder=os.getpid())))
            except BaseException:
                os.close(descriptor)
                raise
            return path, descriptor
    return None


def budget_admission() -> build_budget.Admission | None:
    """The host's admission by memory now, or None on a host that states no `memory_budget_gib` or has no declaration; a
    declaration that cannot be read now is the count admission of `build_budget.FALLBACK_COUNT`."""
    from agent_tools.delivery import verify_slot  # imported here: `verify_slot` imports this module

    try:
        declaration = host_admission.load_optional_declaration()
    except host_admission.DeclarationError as error:  # the caller holds a count it read: four at a time, never the pool's twelve
        return build_budget.fallback("host declaration", f"unreadable ({error})")
    return None if declaration is None else build_budget.inputs(declaration, verify_slot.slot_dir(), time.time())


def budget_gib() -> float | None:
    """The host's declared `memory_budget_gib`, or None on a host that states none (or has no usable declaration)."""
    try:
        declaration = host_admission.load_optional_declaration()
    except host_admission.DeclarationError:
        return None
    return None if declaration is None else host_admission.memory_budget_gib(declaration)


def _blocker(admission: build_budget.Admission, held: Sequence[int], mine: int, ahead: int | None, free: int,
             alone_held: bool = False, alone_ahead: int | None = None, freeing: Sequence[int] | None = None,
             first: bool = True) -> str:
    """In words, what keeps a job charged `mine` from starting: the count, the budget, the floor, or the reservation of the
    waiter that reserves, whose charge is `ahead` (None when this job reserves or none does); `free` is the memory above the
    floor now. `alone_held` is true while a holder runs alone, and `alone_ahead` is the charge of a first waiter that runs
    alone and that nothing may pass now (None otherwise). `freeing` is what each holder frees when it ends (`Claim.freeing`). `first` is true when this job is the first in service
    order: only the first waiter is told that it runs alone, a never-fit job behind it gets the ordinary words."""
    gib = build_budget.GIB
    if alone_held:
        return BUDGET_ALONE_HELD_TEXT
    if admission.budget is None or admission.floor is None:
        return f"{build_budget.FALLBACK_COUNT} jobs at a time while the {admission.unread or 'history or the floor record'} cannot be read"
    if alone_ahead is not None:
        return BUDGET_ALONE_AHEAD_TEXT.format(ahead=alone_ahead / gib)
    ever = build_budget.most_free(held, admission.floor, freeing)
    if first and build_budget.never_fits(mine, held, admission.floor, freeing):
        return BUDGET_ALONE_TEXT.format(ever=ever / gib, minutes=build_budget.ALONE_PASS_SECONDS / 60)
    if len(held) >= build_budget.MAX_HOLDERS:
        return f"{build_budget.MAX_HOLDERS} jobs already run"
    if sum(min(charge, admission.budget) for charge in held) + mine > admission.budget:
        return "the budget has no room beside the jobs that hold it"
    if mine > free:
        return f"only {max(free, 0) / gib:.1f} GiB is free above the floor"
    if ahead is not None:
        return f"the first waiter's {ahead / gib:.1f} GiB is reserved ahead of this job"
    return ""


def _budget_waiting(directory: Path, count: int, charge: int, admission: build_budget.Admission, blocked: str) -> str:
    """The line that tells a waiter what the memory budget holds now: the GiB held of the effective budget (and what cut it
    below the declared one), by how many jobs, its own charge and what blocks it."""
    held = held_claims(directory, count)
    jobs = len(held)
    declared = budget_gib() or 0
    budget = admission.budget if admission.budget is not None else round(declared * build_budget.GIB)
    cut = "" if budget >= round(declared * build_budget.GIB) else BUDGET_CUT_TEXT.format(
        declared=declared, cut=(round(declared * build_budget.GIB) - budget) / build_budget.GIB)
    return BUDGET_WAITING_LINE.format(
        held=sum(claim.charge for claim in held) / build_budget.GIB, budget=budget / build_budget.GIB, jobs=jobs,
        noun="job" if jobs == 1 else "jobs", needs=charge / build_budget.GIB, cut=cut,
        blocked=f"; {blocked}" if blocked else "")


@contextlib.contextmanager
def _raise_lock(directory: Path) -> Iterator[bool]:
    """`queue.lock` for a raise or the end of one, tried every `RAISE_POLL_SECONDS` for up to `RAISE_LOCK_SECONDS`: True while it is
    held, False when it never came free (a suspended holder), and the caller then goes on without it."""
    deadline = time.monotonic() + RAISE_LOCK_SECONDS
    while True:
        with _queue(directory) as locked:
            if locked or time.monotonic() >= deadline:
                yield locked
                return
        time.sleep(RAISE_POLL_SECONDS)


def _raise_claim(slot: Slot, charge: int, kind: str) -> Callable[[], None]:
    """Raise the claim in `slot`'s file to `charge` for the block when it is above the claim's own charge, and return the call
    that ends the block.

    The raise is this raiser's own entry in the claim's `raises`, keyed by a token of its pid and a nonce, so nested children of
    one holder, in one process or several, each keep theirs: an end removes only its own entry and the claim is the highest that
    remains (its own charge when none does), however the ends are ordered. Both the raise and the end read the claim
    (`_read_claim`) and write it while they hold `queue.lock`, tried for up to `RAISE_LOCK_SECONDS` and never past it: after that
    they go on without it, which can bring back a lost update only while a holder of `queue.lock` stays suspended."""
    token = f"{os.getpid()}:{secrets.token_hex(4)}"
    descriptor = slot.descriptor

    def change(update: Callable[[Claim], Claim | None]) -> bool:
        with _raise_lock(slot.path.parent):
            held = _read_claim(descriptor)
            changed = update(held)
            if changed is not None:
                _write(descriptor, _claim_bytes(changed))
            return changed is not None

    def add(held: Claim) -> Claim | None:
        base = held.charge if held.base is None else held.base
        if charge <= base:
            return None
        return dataclasses.replace(held, kind=held.kind or kind, raises={**held.raises, token: charge}, base=base)

    def remove(held: Claim) -> Claim | None:
        if token not in held.raises:
            return None
        return dataclasses.replace(held, raises={name: value for name, value in held.raises.items() if name != token})

    if not change(add):
        return lambda: None

    def end() -> None:
        change(remove)

    return end


def publish_use(slot: Slot, used: int) -> None:
    """Write `used` bytes, and now, as the use of the claim in `slot`'s file, keeping every other field of the claim.

    One try under `queue.lock` that never waits: it is skipped when another process holds the lock, and the use already in the
    claim then stays until the next reading (a reader counts a use older than `build_budget.FLOOR_STALE_SECONDS` at the charge).
    A file that holds no claim (a count host's) is left alone. A file that cannot be written is skipped too."""
    with contextlib.suppress(OSError), _queue(slot.path.parent) as locked:
        if locked and os.pread(slot.descriptor, 1, 0):
            _write(slot.descriptor, _claim_bytes(dataclasses.replace(_read_claim(slot.descriptor), used=used, used_at=time.time())))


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
    blocked: str = ""  # what kept a budget waiter from starting at its last try, in words
    alone: str = ""  # the loud line of a waiter that took a slot to run alone, for the caller to say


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


def announce(directory: Path, arrived: int, live: bool, activation: bool = False) -> tuple[Path, int] | None:
    """Publish an arrival before any attempt to join, once: `(file, descriptor)` of an exclusively locked
    `arriving-<rank>-<stamp>-<pid>.lock` (rank 2 an activation, 1 a live waiter, 0 an ordinary one), taken without
    `queue.lock`, so a waiter that has not yet got a ticket is still ahead of every later arrival (`_announced_ahead`).

    The file is made under a staging name (`.new`, which no admission pass reads), locked there and then renamed to its
    name, so it is never visible unlocked, where a pass would remove it as a dead one's. None when the staging file was
    taken from under its creator all the same (its open finds it nameless, `EINVAL`, the path then missing or a plain
    file again, or the rename finds it missing): the caller polls and announces again, which names the same path, so the
    waiter's first stamp, while it still sees its stop and its limit; any other refusal of the open is raised."""
    path = directory / ARRIVING.format(rank=_rank(live, activation), stamp=arrived, pid=os.getpid())
    staging = path.with_suffix(".new")
    try:
        descriptor = verify_queue.open_shared(staging)
    except FileNotFoundError:  # the file of a lost creation race was removed before the reopen; a missing directory raises
        if not directory.is_dir():
            raise
        return None
    except OSError as error:
        if error.errno != errno.EINVAL or not _removed_or_plain(staging):
            raise
        return None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.rename(staging, path)  # the lock is the inode's: the file takes its name already held
        return path, descriptor
    except (BlockingIOError, FileNotFoundError):  # the staging file was removed or is probed: again
        pass
    except BaseException:
        os.close(descriptor)
        with contextlib.suppress(OSError):
            staging.unlink()
        raise
    os.close(descriptor)
    return None


def _removed_or_plain(path: Path) -> bool:
    """Whether `path` is missing or a regular file with one link: what an open that found its file nameless then sees."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return True
    return stat.S_ISREG(status.st_mode) and status.st_nlink == 1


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
        try:
            if not probed[1]:
                verify_queue._unlink(path)  # while the probe's shared lock is held: a waiter locking it now is refused
                continue
        finally:
            os.close(probed[0])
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
         kind: str | None = None, activation: bool = False) -> Waiting | None:
    """Join the line: number a ticket stamped with the arrival (`arrived`, by default now) and the waiter's `charge` under
    `queue.lock`, and register a live waiter in line. The waiter's `kind` is what its slot file records when it takes one.
    An `activation` ticket is served ahead of every other waiter.

    None while another process holds `queue.lock`: the caller polls again."""
    stamp = arrival_stamp() if arrived is None else arrived
    with _queue(directory) as locked:
        if not locked:
            return None
        while True:
            try:
                ticket = verify_queue.join(directory, key, live, None, time.time(), arrived=stamp, charge=charge,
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


def try_admit(directory: Path, count: int, waiting: Waiting,
              admission: build_budget.Admission | None = None) -> tuple[Path, int] | None:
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

    With an `admission` (a budget host), the waiter `Admission.next_start` picks over the whole line takes the first free
    file of the pool and writes its claim; the others, the first waiter's reservation included, wait (see the module docstring)."""
    ticket = waiting.ticket
    if ticket is None:
        raise ValueError("this waiter has left the line")
    if ticket.live and waiting.marker is None:
        waiting.marker = _register(directory)
    with _queue(directory) as locked:
        if not locked:
            return None
        holding = None
        if ticket.activation:
            holding = _hold_activation(directory)
            if holding is None:
                return None
            activations = True
        else:
            activations = not activation_held(directory)
        try:
            now = time.time()
            queue = verify_queue.waiters(directory, ticket, now)
            if not activations:
                queue = [waiter for waiter in queue if not waiter.activation]
            if admission is not None:
                if _announced_ahead(directory, ticket, activations) or (
                        not ticket.live and not ticket.activation and _live_waiting(directory)):
                    return None
                taken = _admit_by_budget(directory, count, waiting, queue, admission, now)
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


def _admit_by_budget(directory: Path, count: int, waiting: Waiting, queue: Sequence[verify_queue.Waiter],
                     admission: build_budget.Admission, now: float) -> tuple[Path, int] | None:
    """The slot file this waiter takes when `admission` lets it start now, else None; the caller holds `queue.lock`."""
    ticket = waiting.ticket
    service = verify_queue.service_order(queue)
    line = [build_budget.UNMEASURED_BYTES if waiter.charge is None else waiter.charge for waiter in service]
    _end_killed(directory, count)  # a holder killed with SIGKILL ended now, as far as anyone can tell
    _restamp_future(directory, count, time.time())  # a file stamped ahead of the clock (it stepped back) is stamped at now
    _orphan_claims(directory, count)  # an alone claim whose holder died: marked now, so that it holds nothing and its stamp counts
    held = held_claims(directory, count)  # every file of the pool: budget mode may have left holders in any of them
    charges = [claim.charge for claim in held]
    freeing = [claim.freeing(now) for claim in held]  # measured use while fresh: only the never-fits judgement counts it
    if admission.floor is not None:  # a reading taken before the last holder ended shows memory that holder has freed since
        admission = dataclasses.replace(admission, floor=admission.floor._replace(
            settled=admission.floor.available_at > last_ended(directory, count)))
    since = None if admission.floor is None else admission.floor.available_at
    admitted = [claim.charge for claim in held if since is not None and claim.admitted_at is not None and claim.admitted_at >= since]
    reserving = admission.reserver(charges, line, freeing)
    first = None if reserving is None else service[reserving].arrived
    passed = [claim.charge for claim in held if first is not None and claim.arrived is not None and claim.arrived > first]
    alone_held = any(claim.alone and not admission.alone_fits(claim.charge, claim.admitted_at) for claim in held)
    waited = 0.0 if service[0].arrived is None else max(0.0, (arrival_stamp() - service[0].arrived) / 1e9)
    chosen = admission.next_start(charges, line, admitted, passed, alone_held, waited, freeing)
    if chosen is None or service[chosen].seq != ticket.seq:
        seqs = [waiter.seq for waiter in service]
        if ticket.seq in seqs:
            cap = admission.budget if admission.budget is not None else max(line, default=0)
            free = 0 if admission.floor is None else admission.floor.available_bytes - admission.floor.floor_bytes - sum(admitted)
            head = min(line[0], cap)
            # a first waiter that runs alone, and that nothing passes now: it starts when nothing is held, else the line drains
            draining = (seqs[0] != ticket.seq and admission.floor is not None and build_budget.never_fits(head, charges, admission.floor, freeing)
                        and (admission.runs_alone(charges, line[0], freeing) or waited >= build_budget.ALONE_PASS_SECONDS))
            waiting.blocked = _blocker(admission, charges, min(line[seqs.index(ticket.seq)], cap),
                                       None if reserving is None or seqs[reserving] == ticket.seq else min(line[reserving], cap), free,
                                       alone_held, head if draining else None, freeing, seqs[0] == ticket.seq)
        return None
    waiting.blocked = ""
    pool = count if admission.budget is not None else min(count, build_budget.FALLBACK_COUNT)  # a fallback start takes one of the first four
    alone = chosen == 0 and admission.runs_alone(charges, line[0], freeing)
    taken = _take(directory, pool, Claim(waiting.kind, line[chosen], now, ticket.arrived, alone))
    if taken is not None and alone:
        free = admission.floor.available_bytes - admission.floor.floor_bytes
        waiting.alone = BUDGET_ALONE_LINE.format(job=waiting.kind or ticket.key, charge=min(line[0], admission.budget) / build_budget.GIB,
                                                 free=max(free, 0) / build_budget.GIB)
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
         activation: bool = False, say: Callable[[str], None] | None = None) -> Iterator[Slot | None]:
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

    `kind` names what the holder is charged on a host that states `memory_budget_gib` (the module docstring): its slot waits
    for room in the memory budget rather than for a free file, and an inherited slot is raised to the charge of a `kind` charged
    more for the block, without waiting.

    On a budget host with a `say`, a waiter says once, as `on_wait` is called, what the budget holds and what its own start
    needs (`BUDGET_WAITING_LINE`), then `BUDGET_STILL_WAITING_LINE` with the time it has waited every `BUDGET_REPORT_SECONDS`
    while it waits. It is the caller's `on_wait` that says nothing about a count of slots on such a host."""
    if count is None:
        yield None
        return
    admission = budget_admission()
    if inherited(os.environ):
        name, number = os.environ[ENV].rsplit(":", 1)
        slot = Slot(Path(name), int(number), True)
        restore = (lambda: None) if admission is None or kind is None else _raise_claim(slot, admission.charge(kind), kind)
        try:
            yield slot
        finally:
            restore()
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
        while True:
            if announced is None and waiting is None:
                announced = announce(directory, arrived, live, activation)  # None: polled below, under the stop and the limit
            if announced is not None and waiting is None:
                charge = None if admission is None else admission.charge(kind or "")
                waiting = join(directory, str(os.getpid()) if key is None else key, live, arrived, charge, kind, activation)
                if waiting is not None:
                    withdraw(announced)
                    announced = None
            if admission is not None:
                admission = budget_admission() or admission  # the floor and the history are read again at each poll
            taken = None if waiting is None else try_admit(directory, count, waiting, admission)
            if taken is not None:
                break
            if waiting is not None and not waited:  # reported waiting only once it has its place in the line
                waited = True
                if exit_on_sigterm:
                    previous_term = _exit_on_sigterm()
                on_wait()
                reported = time.monotonic()
                if admission is not None and say is not None:
                    say(_budget_waiting(directory, count, admission.charge(kind or ""), admission, waiting.blocked))
            elif waited and admission is not None and say is not None and time.monotonic() - reported >= BUDGET_REPORT_SECONDS:
                reported = time.monotonic()
                say(BUDGET_STILL_WAITING_LINE.format(seconds=reported - began))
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
        if waiting is not None and waiting.alone and say is not None:
            say(waiting.alone)
        if waited:
            _restore_sigterm(previous_term)
            on_waited()
        yield Slot(path, descriptor, False)
    finally:
        try:
            try:
                with contextlib.suppress(OSError):
                    os.ftruncate(descriptor, 0)  # the claim ends with the holder: an unlocked file that still holds one was left by a kill
                    os.utime(descriptor)  # the end of this holder, which `last_ended` reads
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
          record: Callable[..., None], kind: str | None = None,
          say: Callable[[str], None] | None = lambda text: print(f"build-slot: {text}", file=sys.stderr)) -> Iterator[Slot | None]:
    """`take` the host's slot for the block of a heavy step or a session (ADR-delivery-042): None when `is_heavy` is false or
    the host declares no bound. A `stop` or the caller's `ending` ends the wait: an ending is the `SystemExit(143)` of a
    SIGTERM, a stop is `stopped()` raised. The wait is reported as `record("wait_started", ...)` and `record("wait_ended", ...)`
    of the `host-build` wait, and queued under `key`; `kind` is what it is charged on a budget host, where the wait also says
    on stderr (`say`, `take`'s) what the budget holds and what blocks the step."""
    try:
        with take(declared() if is_heavy else None, key=key, exit_on_sigterm=True, kind=kind,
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
