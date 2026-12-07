"""The eleven-m5 memory floor: which processes are workloads and which are protected.

A workload is a group of processes the floor may end together to give memory back. Every workload
belongs to a declared owner: the agent user, or a CI runner user.

- An agent-user process is a direct member of the workload `agent:<dir>` when its cwd is inside a
  declared root glob (`<dir>` is the part of the cwd the glob matched), or inside a declared git-root
  glob (`--agent-git-root`, the git directory of an agent worktree, `<project>/.git/worktrees/<name>`),
  which makes it a direct member of `agent:<that git directory>` just as a cwd in a root does; so does
  a cwd equal to or under the project's common git directory `<project>/.git` (outside
  `<project>/.git/worktrees/*`) while the git-worktrees reading holds a `<project>/.git/worktrees/<name>`,
  a member of `agent:<project>/.git`, and with no such worktree it falls through as any other cwd;
  otherwise it joins the
  workload of its nearest ancestor, and has none when the walk meets a protected or undeclared
  ancestor, or pid 1. An agent-user process that no root reaches joins `agent:session:<pid>`, rooted
  at the child of its nearest declared session program (`--agent-session`) among its ancestors; a
  session process is never a member of that grouping (inside a declared root it joins that rooted
  workload), and a process with no session ancestor is in no workload, unless a verify-slot holder
  is at or above it: the holder and the agent-user processes below it then join `agent:holder:<pid>`
  (a verify run started from a checkout outside every root, by a shell that is no session).
- A process keeps its workload after its parent dies: an agent-user process that no root matches, whose
  parent is pid 1 or missing from the table, takes the workload the daemon remembered for its pid in the
  last sample when the start time (`Proc.started`, microseconds from libproc `PROC_PIDTBSDINFO`) is the same
  and that sample saw it below a parent in the table, and its descendants reach it through the climb. A
  process that was already a child of pid 1 lost no parent, a reused pid has another start, and an unread
  start never matches. The memory (`Loop.remembered`, pid to start, workload key and parent) is the daemon's
  alone, rebuilt each sample from the agent-user members of its workloads that have a known start, so a pid
  that left the table drops out, and a restart clears it.
- A runner-user `Runner.Worker` starts the workload `ci:<user>:<pid>` and its descendants join it;
  a runner-user process whose parent is pid 1 and that is not protected joins `ci:<user>:orphans`.
- A process of any other user is never in a workload, wherever its cwd or ancestors are.

Protected processes are never in a workload: pids 0 and 1, the oMLX server and every descendant of
it, and each service process the host runs for the system (the process only, not its children).
So is a process launchd started (its parent is pid 1 and its program is under `/System/`,
`/usr/libexec/`, `/usr/sbin/` or `/sbin/`, or is `/usr/bin/ssh-agent`, the agent a per-user launchd
runs) of the agent user or a runner user: a climb stops at it,
so an agent-user process below it with its own cwd in a root is the root of its own tree. The tree
below such a process (it and the owner's descendants no workload holds) is refused: never a
candidate, never held back for, and logged once per root pid while it stays as
`refused_root reason=launchd_service owner= root_pid= root= processes= tree_gib=`, whatever its size.

Each workload group has a class, and the floor ends trees in the class order `CLASSES`: `agent_run`
(agent work no verify slot holds, run below a session's shell: a program a session starts itself,
such as `caffeinate` or a tool server, and the tree below it, is the session's own and joins the
`agent_session` class), `verify_run` (a verify-slot holder and the agent-user processes
below it, one tree per holder), `agent_session` (a declared session program) and `ci_job` (every
`ci:` workload); a larger tree first within a class. A holder is a pid named by a record in a slot
file of either lane in the host's slot directory whose process is a Python program run as
`-m agent_tools.delivery.verify_slot run` (a program named `python3` or `.python3.13-wrapped` alike);
a queued waiter has no record, and a shell whose arguments hold those words fails the program
check, so neither is a holder. The records are read without a lock (`O_RDONLY | O_NOFOLLOW`): a
missing directory is no holder, and any other failure is an unreadable reading, and so is a record
that is not a JSON object with an integer `pid` while its slot is locked; such a record in a slot
nobody holds is a leftover and names no holder (the slot is probed with a momentary shared lock).

Every kill line ends `class=<class> local_processes=<n>`: the ended workload's class and the number of
agent-user processes with a cwd in a declared root that the kill leaves running, counted on the table
the kill was decided on (a kill after another in the same sample reads the table again first, so a tree
ended before it is not counted once gone). The count excludes the ended tree, protected pids, other users
and cwds outside every root; it uses no class or minimum, so a launchd-started process in a root,
which the floor refuses, is counted, and so is each verify-slot holder process wherever its cwd is. A daemon started by `enforce` logs one
`floor_start classes=<CLASSES in order>` line before anything else: the first such line in the log marks
the first start of a daemon running this order, which the `ci-order` check anchors on.

A footprint the kernel could not be asked for (`proc_pid_rusage` failed, a process that left, say) is
unread, never 0 bytes: the process's `Proc.footprint` is None, a workload's or refused tree's `size` is the
bytes read and its `unread` the count of members unread. A tree with unread members is no small tree: it
passes the minimum, and while any candidate has one the cannot-help check is skipped, because its size
understates what it frees. Each unread pid logs one `footprint_unread pid=<pid> owner=<user> command=<json>`
line while it stays (`Loop.unread_logged`, in memory only, reset each sample to the pids still unread), and a
kill entry records `unread_processes` when that count is nonzero.

The floor never silently leaves an agent-user process out: `unattributed()` finds every agent-user process that
is not protected, not started by launchd, in no workload and in no refused tree, grouped under its topmost such
ancestor, and the loop logs one `unattributed_root owner=<user> root_pid=<pid> root=<json> processes=<n>
tree_gib=<size> unread=<n>` line per root pid while it stays (`Loop.unattributed_logged`, in memory only, reset each
sample to the roots still unattributed, so a root logs again after it leaves and returns). It only logs: such a
tree is never ended.

The selection is pure over a process table, so it runs against stubbed tables. The enforcement loop
reaches the machine only through `Io`: it samples available memory, ends workloads in class order
while memory stays under the floor for the declared samples (and any workload over the run bound),
and records each kill. A reading slower than `fastSampleSeconds` logs one
`slow_reading reading=<available|services|omlx_pid|table|holders|git_worktrees> seconds=<n>` line and is kept in the record
(`slow_readings`, the count, and `slow_reading_recent`, the last entries), and changes no decision. A floor kill must be able to help:
the trees of at least the declared minimum that were not yet ended in this sample, added together
and to available memory, must reach the floor, and then the first of them in class order is ended,
unless a tree of an earlier class, of any size, is still in the process table (one already
signalled that has not left yet, or one under the minimum): then nothing more is ended that sample.
A tree under the minimum is never signalled, and it keeps every later class out of the candidates
(a tree of its own class or an earlier one is not held by it). A tree that encloses another (one of
its processes is an ancestor of the other's, like the shell and `just` a session starts above a verify
run) never holds that tree back, whatever the classes, so a wrapper cannot keep its own run alive.
A tree over the
run bound is ended at once while memory is at or over the floor; under the floor it waits while any
tree of an earlier class exists, whatever its size, and the next one over the bound is chosen from the
table read after each kill. When no candidate can help, nothing is
ended, and the episode logs one `floor_unmet` line (available
memory and the largest candidate's size) and keeps it in the record (`floor_unmets`, the count, and `floor_unmet_recent`, the last entries, each with
its `seq`) for the owner's sampler to alert on; the next episode starts after memory is over the floor
again, and `floor_unmet_open` keeps an uninterrupted episode one episode across a restart. The daemon runs as root and polices the agent uid, so it writes no path that uid
can write: its only writes are its record (through `omlx_memory_watch.write_record`, which replaces a
symlink rather than following it) and its lines on stdout, which launchd sends to the daemon's log.
The record's `at` moves on every sample, but `available_bytes` and `available_at` (the time that
read of memory started, taken just before it, never when the sample ended) move only on a successful
read of available memory, so `available_at` is the reading's age, which `verify-slot` checks before it
admits a run and from which it counts the runs admitted since.

The pressure trigger is a second reason to end a tree, beside the floor: the kernel ends oMLX when the
compressor swells while available memory still reads 20 to 41 GiB, which no floor over available memory
can see. Each sample reads the compressor's bytes from the same `vm_stat` output as available memory, and
the `unowned_bytes` of the census record (`--census-record`) when it is fresh by the watch's rule
(`omlx_memory_watch.fresh_census`, within 150 s); without a fresh census the compressor counts alone. When
that pressure is over `--pressure-gib` and the last pressure kill is at least `--pressure-gap-minutes`
(default 30) old, the floor ends the first candidate in class order, largest first within a class, the
candidates being the trees of at least the minimum that no smaller tree of an earlier class holds back: the
reach-the-floor sum does not apply, and the protected pids (oMLX and its descendants) are never candidates.
It ends at most one tree in a sample, and none in a sample that already ended one for the floor or the run
bound. The kill entry has reason `pressure` and `pressure_bytes`, the figure that triggered it. The time of
the last pressure kill (the time just before its first signal, to the microsecond, written to the record before the signal is sent) is kept in the record as `pressure_last_kill_at` and read back by `restore_loop`, so
the gap holds across a daemon restart, even one during the grace period, and the line is kept as `pressure_line_bytes` for the watch's alert; a time older than the gap holds nothing back. A pressure attempt whose every signal finds the tree already gone gives the gap back and counts no kill. Without `--pressure-gib`
there is no pressure trigger.

launchd ignores this daemon's `JetsamProperties` for oMLX, so the kernel jetsam priority is set
here, on the running pid, through `memorystatus_control`: a relaunched oMLX gets the declared
priority on the next sample. The helper raises a lower value to the declared one and never lowers
a higher one; each set logs the value read back right after it. The record keeps the value read
back right after a set (the value read at the start of the sample when nothing was set) and counts the
samples that found it under the declared value again after a set succeeded, so a value that does not
hold shows.

The `gate` command is the oMLX relaunch gate: it runs before `exec omlx serve` and waits while
available memory is under the floor, so it holds only a starting oMLX, never a serving one, and
launchd's KeepAlive still owns the relaunch. It only reads memory (it signals nothing and runs no
launchctl) and starts at once when memory cannot be read.
"""

import argparse
import ctypes
import errno
import fcntl
import fnmatch
import glob
import json
import os
import pwd
import signal
import struct
import sys
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery import verify_queue, verify_slot
from agent_tools.hosts.omlx_memory_watch import (
    GIB,
    CommandFailed,
    ReadingError,
    _run,
    fresh_census,
    kill_line,
    parse_launchctl,
    parse_vm_stat,
    used_bytes,
    write_record,
)

PROG = "memory-floor"
WORKER = "Runner.Worker"
PROC_PIDPATHINFO_MAXSIZE = 4096
RECENT = 50
FOOTPRINT_OFFSET = 72
CWD_OFFSET = 152
PROC_PIDVNODEPATHINFO = 9
PROC_PIDTBSDINFO = 3
BSDINFO_SIZE = 136
BSDINFO_START = struct.Struct("<QQ")  # pbi_start_tvsec, pbi_start_tvusec, at offset 120 of proc_bsdinfo
BSDINFO_START_OFFSET = 120
LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
GET_PRIORITY_LIST = 1
SET_PRIORITY_PROPERTIES = 2
ENTRY = struct.Struct("<iiQiI")  # memorystatus_priority_entry_t: pid, priority, user_data, limit, state
PROPERTIES = struct.Struct("<i4xQ")  # memorystatus_priority_properties_t: priority, user_data
# xnu bsd/sys/kern_memorystatus.h: the default band and the highest band; jetsam ends the lowest band first.
JETSAM_PRIORITY_DEFAULT = 180
JETSAM_PRIORITY_MAX = 210
CLASSES = ("agent_run", "verify_run", "agent_session", "ci_job")
VERIFY_SLOT_MODULE = "agent_tools.delivery.verify_slot"
# The shells a session runs its Bash tool through: what runs below one is the session's agent work.
SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish")
# The programs a shell pipes a command's output through: beside the command, never work of their own.
PIPE_FILTERS = (
    "tail", "head", "tee", "cat", "grep", "egrep", "fgrep", "sed", "awk", "cut", "sort", "uniq", "wc", "tr",
    "rg", "ugrep", "ag", "jq", "yq", "less", "more", "bat", "column", "fold", "nl", "tac", "rev", "xxd",
)
HOLDER_READ_BYTES = 65536
# A process whose parent is launchd and whose program lives here is a service launchd runs for a user.
LAUNCHD_SERVICE_PREFIXES = ("/System/", "/usr/libexec/", "/usr/sbin/", "/sbin/")
# The one program outside those directories that a per-user launchd starts for a runner or the agent.
LAUNCHD_SERVICE_PROGRAMS = ("/usr/bin/ssh-agent",)


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    uid: int
    command: str
    cwd: str | None
    footprint: int | None  # None when the read failed: unread, never 0 bytes
    executable: str | None = None
    started: int | None = None  # the start time in microseconds; None when it could not be read


@dataclass(frozen=True)
class Owners:
    agent_uid: int
    agent_user: str
    agent_roots: tuple[str, ...]
    runners: tuple[tuple[int, str], ...]
    agent_sessions: tuple[str, ...] = ()
    agent_git_roots: tuple[str, ...] = ()


@dataclass(frozen=True)
class Workload:
    key: str
    owner: str
    root_pid: int
    root_command: str
    pids: tuple[int, ...]
    size: int
    cls: str
    unread: int = 0


@dataclass(frozen=True)
class Refused:
    """A tree rooted at a process launchd started: never a workload, so never signalled."""

    owner: str
    root_pid: int
    root_command: str
    pids: tuple[int, ...]
    size: int
    unread: int = 0


@dataclass(frozen=True)
class Unattributed:
    """An agent-user tree in no workload: its topmost such ancestor, members, read size and unread count."""

    owner: str
    root_pid: int
    root_command: str
    pids: tuple[int, ...]
    size: int
    unread: int = 0


class Candidates(NamedTuple):
    workloads: list[Workload]
    omlx_pid: int | None
    refused: list[Refused]
    table: dict[int, Proc]
    protected: set[int]
    holders: Collection[int] = frozenset()


def size_of(table: dict[int, Proc], pids: Collection[int]) -> tuple[int, int]:
    """The footprint bytes read among the pids, and how many of them could not be read."""
    read = [table[pid].footprint for pid in pids]
    return sum(f for f in read if f is not None), sum(1 for f in read if f is None)


def parse_ps(text: str) -> dict[int, tuple[int, int, str]]:
    table = {}
    for line in text.splitlines():
        fields = line.split(None, 3)
        if len(fields) < 3:
            continue
        try:
            pid, ppid, uid = int(fields[0]), int(fields[1]), int(fields[2])
        except ValueError:
            continue
        table[pid] = (ppid, uid, fields[3] if len(fields) > 3 else "")
    if not table:
        raise ValueError("no process line parsed from ps output")
    return table


def parse_launchctl_list(text: str) -> set[int]:
    pids = set()
    for line in text.splitlines()[1:]:
        first = line.split("\t", 1)[0].strip()
        if first.isdigit():
            pids.add(int(first))
    return pids


def root_of(cwd: str | None, roots: tuple[str, ...]) -> str | None:
    if not cwd:
        return None
    parts = cwd.split("/")
    for root in roots:
        globs = root.split("/")
        count = len(globs)
        if len(parts) >= count and all(
            fnmatch.fnmatchcase(part, pattern) for part, pattern in zip(parts, globs)
        ):
            return "/".join(parts[:count])
    return None


def agent_dir_of(cwd: str | None, owners: Owners) -> str | None:
    """The directory a cwd makes its process a direct member of: a root's match, else a git root's."""
    return root_of(cwd, owners.agent_roots) or root_of(cwd, owners.agent_git_roots)


def common_git_dir_of(cwd: str | None, git_worktrees: Collection[str]) -> str | None:
    """`<project>/.git` when the cwd is in it, outside its `worktrees/*`, and a read git directory is below it."""
    if not cwd:
        return None
    for worktree in git_worktrees:
        common, found, _ = worktree.rpartition("/worktrees/")
        if not found or not common.endswith("/.git"):
            continue
        if (cwd == common or cwd.startswith(common + "/")) and not cwd.startswith(common + "/worktrees/"):
            return common
    return None


def protected_pids(table: dict[int, Proc], omlx_pid: int | None, service_pids: set[int]) -> set[int]:
    protected = {0, 1} | set(service_pids)
    if omlx_pid is not None:
        protected.add(omlx_pid)
        children: dict[int, list[int]] = {}
        for proc in table.values():
            children.setdefault(proc.ppid, []).append(proc.pid)
        visited = {omlx_pid}
        pending = [omlx_pid]
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in visited:
                    visited.add(child)
                    protected.add(child)
                    pending.append(child)
    return protected


def _is_program(proc: Proc, names: Collection[str]) -> bool:
    """Whether the process runs a program in `names`, by its executable path or its command's first word."""
    if proc.executable is not None and proc.executable.rsplit("/", 1)[-1] in names:
        return True
    first = proc.command.split(None, 1)
    return bool(first) and first[0].rsplit("/", 1)[-1] in names


def _is_verify_slot(proc: Proc) -> bool:
    """Whether the process is a Python program run as `-m agent_tools.delivery.verify_slot run`."""
    words = proc.command.split()
    program = proc.executable or (words[0] if words else "")
    # A nix wrapper runs as `.python3.13-wrapped`: the leading dot is no part of the program's name.
    if not program.rsplit("/", 1)[-1].lstrip(".").startswith("python"):
        return False
    rest = words[1:]
    skipped = 0
    while skipped < len(rest) and rest[skipped].startswith("-") and rest[skipped] not in ("-m", "-c"):
        skipped += 1
    return rest[skipped:skipped + 3] == ["-m", VERIFY_SLOT_MODULE, "run"]


def holder_pids(directory: Path) -> set[int]:
    """The pids the verify-slot records of both lanes name, read without a lock; unreadable fails closed."""
    pids: set[int] = set()
    for lane in verify_queue.LANES:
        for path in verify_queue.slot_files(directory, lane):
            try:
                descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                continue
            except OSError as error:
                raise ReadingError(f"holder record {path.name} not readable ({error.strerror})") from None
            try:
                data = os.read(descriptor, HOLDER_READ_BYTES)
                locked = bool(data) and _locked(descriptor)
            except OSError as error:
                raise ReadingError(f"holder record {path.name} not readable ({error.strerror})") from None
            finally:
                os.close(descriptor)
            if not data:
                continue
            try:
                record = json.loads(data)
            except ValueError:
                record = None
            pid = record.get("pid") if isinstance(record, dict) else None
            if isinstance(pid, bool) or not isinstance(pid, int):
                if not locked:
                    continue  # a leftover in a slot nobody holds says nothing about any run
                raise ReadingError(f"holder record {path.name} is not a holder description")
            pids.add(pid)
    return pids


def _locked(descriptor: int) -> bool:
    """Whether another process holds the lock on the open file; a probe it cannot make counts as held."""
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    fcntl.flock(descriptor, fcntl.LOCK_UN)
    return False


def _depth(table: dict[int, Proc], pid: int) -> int:
    seen = {pid}
    depth = 0
    parent = table[pid].ppid
    while parent in table and parent not in seen:
        seen.add(parent)
        depth += 1
        parent = table[parent].ppid
    return depth


def launchd_started(proc: Proc) -> bool:
    """Whether launchd started the process: its parent is pid 1 and its program is a system one."""
    if proc.ppid != 1:
        return False
    words = proc.command.split(None, 1)
    program = proc.executable if proc.executable is not None else (words[0] if words else "")
    return program.startswith(LAUNCHD_SERVICE_PREFIXES) or program in LAUNCHD_SERVICE_PROGRAMS


def local_processes(
    table: dict[int, Proc], owners: Owners, protected: Collection[int], excluded: Collection[int],
    holders: Collection[int] = frozenset(),
) -> int:
    """The agent-user processes a kill leaves with a cwd in a declared root, or that hold a verify slot.

    It counts by user, cwd and holder program alone, never by workload, class or minimum, so a refused
    launchd-started process in a root is counted, and so is a holder outside every root. Protected pids are not.
    """
    skip = set(protected) | set(excluded)
    return sum(
        1 for pid, p in table.items()
        if pid not in skip and p.uid == owners.agent_uid
        and (agent_dir_of(p.cwd, owners) is not None or (pid in holders and _is_verify_slot(p)))
    )


def workloads(
    table: dict[int, Proc], owners: Owners, protected: set[int], holders: Collection[int] = frozenset()
) -> list[Workload]:
    return selection(table, owners, protected, holders)[0]


def selection(
    table: dict[int, Proc], owners: Owners, protected: set[int], holders: Collection[int] = frozenset(),
    git_worktrees: Collection[str] = frozenset(), remembered: dict[int, tuple[int, str, int]] | None = None,
) -> tuple[list[Workload], list[Refused]]:
    """The workloads in class order, and the trees refused because launchd started their root."""
    runner_names = dict(owners.runners)
    owner_names = {owners.agent_uid: owners.agent_user, **runner_names}
    started = {
        pid for pid, p in table.items()
        if pid > 1 and pid not in protected and p.uid in owner_names and launchd_started(p)
    }
    guarded = protected | started
    slot_holders = {pid for pid in holders if pid in table and _is_verify_slot(table[pid])}
    held: dict[int, int | None] = {}
    assigned: dict[int, tuple[str, str] | None] = {}

    def assign(start: int) -> tuple[str, str] | None:
        """The workload of `start`, climbing the parent chain with a loop so its depth never raises."""
        path: list[int] = []
        on_path: set[int] = set()
        pid = start
        while True:
            if pid in assigned:
                found = assigned[pid]
                break
            proc = table.get(pid)
            if proc is None or pid <= 1 or pid in guarded or pid in on_path:
                found = None  # a cycle's revisit is not memoised: the pids below it are
                break
            if proc.uid == owners.agent_uid:
                matched = agent_dir_of(proc.cwd, owners) or common_git_dir_of(proc.cwd, git_worktrees)
                if matched is not None:
                    found = (f"agent:{matched}", owners.agent_user)
                    assigned[pid] = found
                    break
                kept = remembered.get(pid) if remembered else None
                if (
                    kept is not None and proc.started is not None and kept[0] == proc.started and kept[2]
                    and (proc.ppid == 1 or proc.ppid not in table)
                ):
                    found = (kept[1], owners.agent_user)
                    assigned[pid] = found
                    break
            elif proc.uid in runner_names:
                name = runner_names[proc.uid]
                if _is_program(proc, (WORKER,)):
                    found = (f"ci:{name}:{pid}", name)
                    assigned[pid] = found
                    break
                if proc.ppid == 1:
                    found = (f"ci:{name}:orphans", name)
                    assigned[pid] = found
                    break
            else:
                assigned[pid] = None
                found = None
                break
            path.append(pid)
            on_path.add(pid)
            pid = proc.ppid
        for below in reversed(path):
            uid = table[below].uid
            owner = owners.agent_user if uid == owners.agent_uid else runner_names[uid]
            if found is not None and found[1] != owner:
                found = None
            assigned[below] = found
        return assigned.get(start)

    def below_session(pid: int) -> int | None:
        """The child of the nearest session program above `pid`, for an unrooted agent-user process."""
        proc = table[pid]
        if (
            proc.uid != owners.agent_uid or pid <= 1 or pid in guarded
            or _is_program(proc, owners.agent_sessions)
        ):
            return None
        current, seen = pid, {pid}
        while True:
            parent = table[current].ppid
            above = table.get(parent)
            if above is None or parent <= 1 or parent in seen or above.uid != owners.agent_uid:
                return None
            if _is_program(above, owners.agent_sessions):
                return current
            if parent in guarded:
                return None
            seen.add(parent)
            current = parent

    def holder_of(start: int) -> int | None:
        """The nearest verify-slot holder at or above `start`, climbing as the workload climb does."""
        path: list[int] = []
        on_path: set[int] = set()
        pid = start
        while True:
            if pid in held:
                found = held[pid]
                break
            proc = table.get(pid)
            if (
                proc is None or pid <= 1 or pid in guarded or pid in on_path
                or proc.uid != owners.agent_uid
            ):
                found = None
                break
            if pid in slot_holders:
                found = pid
                held[pid] = found
                break
            if _is_program(proc, owners.agent_sessions):
                found = None
                held[pid] = found
                break
            path.append(pid)
            on_path.add(pid)
            pid = proc.ppid
        for below in path:
            held[below] = found
        return held.get(start)

    members: dict[str, tuple[str, list[int]]] = {}
    for pid in table:
        found = assign(pid)
        if found is None:
            session_root = below_session(pid)
            if session_root is not None:
                found = (f"agent:session:{session_root}", owners.agent_user)
        if found is None and table[pid].uid == owners.agent_uid:
            holder = holder_of(pid)
            if holder is not None:
                found = (f"agent:holder:{holder}", owners.agent_user)
        if found is not None:
            members.setdefault(found[0], (found[1], []))[1].append(pid)

    def classified(key: str, pid: int) -> tuple[str, int]:
        if key.startswith("ci:"):
            return "ci_job", 0
        if _is_program(table[pid], owners.agent_sessions):
            return "agent_session", 0
        holder = holder_of(pid)
        if holder is not None:
            return "verify_run", holder
        # A session runs work through its shell; a program it starts itself (a keep-awake helper, a tool
        # server) and the tree below it is the session's own, so it never counts as an unslotted run.
        child = below_session(pid)
        if child is not None and not _is_program(table[child], SHELLS):
            return "agent_session", 0
        return "agent_run", 0

    groups: dict[tuple[str, str, int], tuple[str, list[int]]] = {}
    for key, (owner, pids) in members.items():
        for pid in pids:
            cls, holder = classified(key, pid)
            groups.setdefault((key, cls, holder), (owner, []))[1].append(pid)

    result = []
    for (key, cls, _holder), (owner, pids) in groups.items():
        depths = {pid: _depth(table, pid) for pid in pids}
        root = min(pids, key=lambda pid: (depths[pid], pid))
        ordered = tuple(sorted(pids, key=lambda pid: (-depths[pid], -pid)))
        size, unread = size_of(table, pids)
        result.append(
            Workload(
                key=key,
                owner=owner,
                root_pid=root,
                root_command=table[root].command,
                pids=ordered,
                size=size,
                cls=cls,
                unread=unread,
            )
        )
    return (
        sorted(result, key=lambda w: (CLASSES.index(w.cls), -w.size, w.key, w.root_pid)),
        _refusals_of(table, started, guarded, {pid for _, pids in members.values() for pid in pids}, owner_names),
    )


def _refusals_of(
    table: dict[int, Proc], started: set[int], guarded: set[int], member_pids: set[int], owner_names: dict[int, str]
) -> list[Refused]:
    """Each launchd-started process with the owner's descendants that no workload and no guard holds."""
    children: dict[int, list[int]] = {}
    for proc in table.values():
        children.setdefault(proc.ppid, []).append(proc.pid)
    refused = []
    for root in started:
        uid = table[root].uid
        pids, pending = [root], [root]
        while pending:
            for child in sorted(children.get(pending.pop(), ())):
                if table[child].uid == uid and child not in member_pids and child not in guarded and child not in pids:
                    pids.append(child)
                    pending.append(child)
        size, unread = size_of(table, pids)
        refused.append(
            Refused(
                owner=owner_names[uid], root_pid=root, root_command=table[root].command,
                pids=tuple(pids), size=size, unread=unread,
            )
        )
    return sorted(refused, key=lambda r: (-r.size, r.root_pid))


def remember(
    table: dict[int, Proc], found: Collection[Workload], owners: Owners, git_worktrees: Collection[str],
    previous: dict[int, tuple[int, str, int]],
) -> dict[int, tuple[int, str, int]]:
    """pid to (start, workload key, parent) for the agent-user members whose start is known.

    The parent is the pid's parent when it was in the table, else 0: only a process that had one can lose it,
    so only it keeps its workload after the parent dies. A kept process carries its parent from the last
    sample while it stays lost, and a process the cwd matches again starts over."""
    memory = {}
    for w in found:
        if w.owner != owners.agent_user:
            continue
        for pid in w.pids:
            p = table[pid]
            if p.started is None:
                continue
            parent = p.ppid if p.ppid > 1 and p.ppid in table else 0
            kept = previous.get(pid)
            if (
                not parent and kept is not None and kept[:2] == (p.started, w.key)
                and not (agent_dir_of(p.cwd, owners) or common_git_dir_of(p.cwd, git_worktrees))
            ):
                parent = kept[2]
            memory[pid] = (p.started, w.key, parent)
    return memory


def unattributed(
    table: dict[int, Proc], owners: Owners, protected: Collection[int],
    workloads: Collection[Workload], refused: Collection[Refused],
) -> list[Unattributed]:
    """The agent-user trees left out of every workload, so the floor never silently leaves a process out.

    A process counts when it is the agent user's, not protected, not started by launchd, in no workload and
    in no refused tree. Each is grouped under its topmost such ancestor, the climb a loop so a cycle or a
    1400-deep chain never raises (a cycle's root is its lowest pid); largest first.
    """
    taken = {pid for w in workloads for pid in w.pids} | {pid for r in refused for pid in r.pids}
    left = {
        pid for pid, p in table.items()
        if pid > 1 and p.uid == owners.agent_uid and pid not in protected and pid not in taken
        and not launchd_started(p)
    }
    roots: dict[int, int] = {}
    for start in sorted(left):
        path, on_path, pid = [], set(), start
        while True:
            if pid in roots:
                root = roots[pid]
                break
            path.append(pid)
            on_path.add(pid)
            parent = table[pid].ppid
            if parent not in left:
                root = pid
                break
            if parent in on_path:
                root = min(path[path.index(parent):])
                break
            pid = parent
        for below in path:
            roots[below] = root
    members: dict[int, list[int]] = {}
    for pid, root in roots.items():
        members.setdefault(root, []).append(pid)
    result = []
    for root, pids in members.items():
        size, unread = size_of(table, pids)
        result.append(
            Unattributed(
                owners.agent_user, root, table[root].command, tuple(sorted(pids)), size, unread
            )
        )
    return sorted(result, key=lambda u: (-u.size, u.root_pid))


@dataclass(frozen=True)
class Limits:
    floor_bytes: int
    floor_samples: int
    grace_seconds: float
    margin_bytes: int
    fall_bytes: int
    fast_seconds: float
    slow_seconds: float
    run_bound_bytes: int
    jetsam_priority: int
    min_tree_bytes: int
    pressure_bytes: int | None = None
    pressure_gap: timedelta = timedelta(minutes=30)


@dataclass
class Io:
    available: Callable[[], int]
    table: Callable[[], dict[int, Proc]]
    services: Callable[[], set[int]]
    omlx_pid: Callable[[], int | None]
    signal: Callable[[int, int], None]
    alive: Callable[[int], bool]
    sleep: Callable[[float], None]
    clock: Callable[[], float]
    now: Callable[[], datetime]
    priority_get: Callable[[int], int | None]
    priority_set: Callable[[int, int], None]
    holders: Callable[[], set[int]] = frozenset
    git_worktrees: Callable[[], set[str]] = set
    compressor: Callable[[], int | None] = lambda: None
    census: Callable[[], int | None] = lambda: None


@dataclass
class Loop:
    streak: int = 0
    previous: int | None = None
    unmet_open: bool = False
    priority_failed_pid: int | None = None
    priority_pid: int | None = None
    priority_reads: int = 0
    priority_resets: int = 0
    priority_set: bool = False
    priority_kept_pid: int | None = None
    refused_logged: set[int] = field(default_factory=set)
    unread_logged: set[int] = field(default_factory=set)
    unattributed_logged: set[int] = field(default_factory=set)
    remembered: dict[int, tuple[int, str, int]] = field(default_factory=dict)
    announced: bool = True
    pressure_last_kill_at: datetime | None = None


def restore_loop(record: dict) -> Loop:
    """A loop for a started daemon: it carries an episode still open and announces itself once."""
    return Loop(
        unmet_open=record.get("floor_unmet_open") is True, announced=False,
        pressure_last_kill_at=_moment(record.get("pressure_last_kill_at")),
    )


def _moment(text) -> datetime | None:
    """A timezone-aware time the record kept, or None when it is missing or not one."""
    try:
        found = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo is not None else None


def kernel_priority(pid: int, control: Callable[[int, int, int, bytearray], int]) -> int | None:
    buffer = bytearray(ENTRY.size)
    if control(GET_PRIORITY_LIST, pid, 0, buffer) < ENTRY.size:
        return None
    entry_pid, priority, *_ = ENTRY.unpack(buffer)
    return priority if entry_pid == pid else None


def set_kernel_priority(pid: int, priority: int, control: Callable[[int, int, int, bytearray], int]) -> None:
    control(SET_PRIORITY_PROPERTIES, pid, 0, bytearray(PROPERTIES.pack(priority, 0)))


def read_memory(vm_stat: str, sysctl: str) -> tuple[int, int]:
    """Available memory and the compressor's bytes, both from one vm_stat output."""
    try:
        vm = parse_vm_stat(vm_stat)
        return int(sysctl.strip()) - used_bytes(vm), vm["compressor"] * vm["page_size"]
    except ValueError as error:
        raise ReadingError(f"memory output not parseable ({error})") from None


def read_available(vm_stat: str, sysctl: str) -> int:
    return read_memory(vm_stat, sysctl)[0]


def wait_for_floor(
    read_available: Callable[[], int], floor_bytes: int, interval: float,
    sleep: Callable[[float], None], log: Callable[[str], None],
) -> int:
    """Wait while available memory is under the floor; return the number of waits."""
    waits = 0
    while True:
        try:
            available = read_available()
        except ReadingError as error:
            log(f"oMLX start: memory unreadable ({error}); starting")
            return waits
        if available >= floor_bytes:
            if waits:
                log(f"oMLX start: available {available / GIB:.1f} GiB, starting after {waits} waits")
            return waits
        if not waits:
            log(f"oMLX start waits: available {available / GIB:.1f} GiB is under the {floor_bytes // GIB} GiB floor")
        waits += 1
        sleep(interval)


def next_interval(limits: Limits, available: int, previous: int | None, streak: int) -> float:
    near = available < limits.floor_bytes + limits.margin_bytes
    falling = previous is not None and previous - available >= limits.fall_bytes
    return limits.fast_seconds if near or falling or streak > 0 else limits.slow_seconds


def _send(io: Io, pid: int, sig: int) -> None:
    try:
        io.signal(pid, sig)
    except ProcessLookupError:
        pass


def end_workload(workload: Workload, io: Io, grace_seconds: float, poll_seconds: float = 0.25) -> str:
    for pid in workload.pids:
        _send(io, pid, signal.SIGTERM)
    deadline = io.clock() + grace_seconds
    while io.clock() < deadline and any(io.alive(pid) for pid in workload.pids):
        io.sleep(poll_seconds)
    stubborn = [pid for pid in workload.pids if io.alive(pid)]
    for pid in stubborn:
        _send(io, pid, signal.SIGKILL)
    return "term+kill" if stubborn else "term"


def _complain(error: ReadingError) -> None:
    print(f"{PROG}: {error}", file=sys.stderr)


def _timed(limits: Limits, io: Io, record: dict, out: Callable[[str], None], name: str, call: Callable):
    """Run one reading; when it takes longer than the fast interval, even by failing, log and record it."""
    start = io.clock()
    try:
        return call()
    finally:
        elapsed = io.clock() - start
        if elapsed > limits.fast_seconds:
            at = io.now().isoformat(timespec="seconds")
            seq = record.get("slow_readings", 0) + 1
            record["slow_readings"] = seq
            entry = {"seq": seq, "at": at, "reading": name, "seconds": round(elapsed, 1)}
            record["slow_reading_recent"] = [*record.get("slow_reading_recent", []), entry][-RECENT:]
            out(f"{at} slow_reading reading={name} seconds={elapsed:.1f}\n")


def _refusals(io: Io, loop: Loop, refused: list[Refused], out: Callable[[str], None]) -> None:
    """Log one line per refused root not logged by the last read; a root that left logs again on return."""
    at = io.now().isoformat(timespec="seconds")
    for r in refused:
        if r.root_pid not in loop.refused_logged:
            out(
                f"{at} refused_root reason=launchd_service owner={r.owner} root_pid={r.root_pid}"
                f" root={json.dumps(r.root_command[:200])} processes={len(r.pids)} tree_gib={r.size / GIB:.1f}\n"
            )
    loop.refused_logged = {r.root_pid for r in refused}


def _unread(io: Io, loop: Loop, table: dict[int, Proc], owners: Owners, out: Callable[[str], None]) -> None:
    """Log one line per owner's process whose footprint was unread and not logged by the last read."""
    names = {owners.agent_uid: owners.agent_user, **dict(owners.runners)}
    at = io.now().isoformat(timespec="seconds")
    unread = {pid for pid, p in table.items() if p.footprint is None and p.uid in names}
    for pid in sorted(unread - loop.unread_logged):
        p = table[pid]
        out(f"{at} footprint_unread pid={pid} owner={names[p.uid]} command={json.dumps(p.command[:200])}\n")
    loop.unread_logged = unread


def _unattributed(
    io: Io, loop: Loop, left: list[Unattributed], out: Callable[[str], None]
) -> None:
    """Log one line per unattributed root not logged by the last read; a root that left logs again on return."""
    at = io.now().isoformat(timespec="seconds")
    for u in left:
        if u.root_pid not in loop.unattributed_logged:
            out(
                f"{at} unattributed_root owner={u.owner} root_pid={u.root_pid}"
                f" root={json.dumps(u.root_command[:200])} processes={len(u.pids)}"
                f" tree_gib={u.size / GIB:.1f} unread={u.unread}\n"
            )
    loop.unattributed_logged = {u.root_pid for u in left}


def _candidates(
    limits: Limits, io: Io, owners: Owners, loop: Loop, record: dict, out: Callable[[str], None]
) -> Candidates | None:
    """The workloads in class order, the oMLX pid and the refused trees; None, naming the cause, when unreadable."""
    try:
        services = _timed(limits, io, record, out, "services", io.services)
        omlx_pid = _timed(limits, io, record, out, "omlx_pid", io.omlx_pid)
        table = _timed(limits, io, record, out, "table", io.table)
        holders = _timed(limits, io, record, out, "holders", io.holders)
        git_worktrees = _timed(limits, io, record, out, "git_worktrees", io.git_worktrees)
    except ReadingError as error:
        _complain(error)
        return None
    protected = protected_pids(table, omlx_pid, services)
    found, refused = selection(table, owners, protected, holders, git_worktrees, loop.remembered)
    loop.remembered = remember(table, found, owners, git_worktrees, loop.remembered)
    _refusals(io, loop, refused, out)
    _unread(io, loop, table, owners, out)
    _unattributed(io, loop, unattributed(table, owners, protected, found, refused), out)
    return Candidates(found, omlx_pid, refused, table, protected, holders)


def _encloses(table: dict[int, Proc], outer: Workload, inner: Workload) -> bool:
    """Whether a process of `outer` is an ancestor of one of `inner`."""
    members = set(outer.pids)
    for pid in inner.pids:
        seen = {pid}
        parent = table[pid].ppid
        while parent in table and parent not in seen:
            if parent in members:
                return True
            seen.add(parent)
            parent = table[parent].ppid
    return False


def _plumbing(table: dict[int, Proc], earlier: Workload, among: list[Workload]) -> bool:
    """Whether every process of `earlier` sits above a tree of a later class: a shell above a run.

    A stream filter that ends the shell's pipeline (`just verify | tail`) is beside the run, not above it,
    and is plumbing too: it is a childless filter program whose parent is a shell above a run.
    """
    rank = CLASSES.index(earlier.cls)
    above: set[int] = set()
    for w in among:
        if CLASSES.index(w.cls) <= rank:
            continue
        for pid in w.pids:
            seen = {pid}
            parent = table[pid].ppid
            while parent in table and parent not in seen:
                above.add(parent)
                seen.add(parent)
                parent = table[parent].ppid
    beside = [
        pid for pid in earlier.pids
        if pid not in above and _is_program(table[pid], PIPE_FILTERS)
        and table[pid].ppid in above and _is_program(table[table[pid].ppid], SHELLS)
    ]
    if beside:
        parents = {proc.ppid for proc in table.values()}
        above |= {pid for pid in beside if pid not in parents}
    return set(earlier.pids) <= above


def _small(workload: Workload, limits: Limits) -> bool:
    """A tree under the minimum; one with a member whose size was unread is no small tree: its size is a floor."""
    return workload.size < limits.min_tree_bytes and not workload.unread


def _holds(table: dict[int, Proc], earlier: Workload, later: Workload, among: list[Workload]) -> bool:
    """Whether `earlier` keeps `later` from being ended: an earlier class, not enclosing it, not plumbing."""
    return (
        CLASSES.index(earlier.cls) < CLASSES.index(later.cls)
        and not _encloses(table, earlier, later)
        and not _plumbing(table, earlier, among)
    )


def enforce_once(
    limits: Limits, owners: Owners, io: Io, loop: Loop, record: dict, out: Callable[[str], None],
    persist: Callable[[dict], None] | None = None,
) -> float:
    if not loop.announced:
        loop.announced = True
        out(f"{io.now().isoformat(timespec='seconds')} floor_start classes={','.join(CLASSES)}\n")
    # The time the read of memory started: a run admitted from then on is not in the reading.
    available_at = io.now().isoformat(timespec="seconds")
    try:
        available = _timed(limits, io, record, out, "available", io.available)
    except ReadingError as error:
        _complain(error)
        _stamp(limits, io, loop, record, None, None, limits.fast_seconds)
        return limits.fast_seconds
    loop.streak = loop.streak + 1 if available < limits.floor_bytes else 0
    if loop.streak == 0:
        loop.unmet_open = False
    attempted: set[int] = set()

    def end(workload: Workload, reason: str, among: Candidates, extra: dict | None = None) -> bool:
        """End one workload and read memory again; False when that reading failed."""
        nonlocal available, available_at, fresh
        fresh = None
        before = available
        attempted.add(workload.root_pid)
        delivered: list[int] = []
        held = (loop.pressure_last_kill_at, record.get("pressure_last_kill_at"))
        if reason == "pressure":
            # The gap is claimed and kept before any signal: a daemon that stops during the grace period
            # leaves a replacement that waits out the gap instead of ending another tree at once.
            loop.pressure_last_kill_at = io.now()
            record["pressure_last_kill_at"] = loop.pressure_last_kill_at.isoformat()
            if persist is not None:
                _stamp(limits, io, loop, record, available, available_at, limits.fast_seconds)
                persist(record)

        def deliver(pid: int, sig: int) -> None:
            io.signal(pid, sig)
            delivered.append(pid)  # not reached when the process was already gone

        signals = end_workload(workload, replace(io, signal=deliver), limits.grace_seconds)
        if reason == "pressure" and not delivered:
            # A tree that had already exited was not ended: no kill is counted and the gap is given back.
            loop.pressure_last_kill_at = held[0]
            if held[1] is None:
                record.pop("pressure_last_kill_at", None)
            else:
                record["pressure_last_kill_at"] = held[1]
            return True
        started = io.now().isoformat(timespec="seconds")
        try:
            available = _timed(limits, io, record, out, "available", io.available)
            available_at = started
            readable = True
        except ReadingError as error:
            _complain(error)
            readable = False
        if available >= limits.floor_bytes:
            loop.streak = 0
            loop.unmet_open = False
        entry = {
            "seq": record.get("kills", 0) + 1, "at": io.now().isoformat(timespec="seconds"),
            "reason": reason, "owner": workload.owner, "workload": workload.key, "root_pid": workload.root_pid,
            "root_command": workload.root_command, "processes": len(workload.pids),
            "tree_bytes": workload.size, "available_before_bytes": before,
            "available_after_bytes": available, "signals": signals, "class": workload.cls,
            "local_processes": local_processes(among.table, owners, among.protected, workload.pids, among.holders),
            **({"unread_processes": workload.unread} if workload.unread else {}),
            **(extra or {}),
        }
        record["kills"] = entry["seq"]
        record["recent"] = [*record.get("recent", []), entry][-RECENT:]
        out(kill_line(entry))
        return readable

    first = _candidates(limits, io, owners, loop, record, out)
    fresh = first
    unreadable = first is None
    current = first
    while first is not None:
        if current is None:
            # A kill of this sample happened: decide on a fresh table, so the count, the hold and the
            # next tree over the bound (its size now, not as it was) all see it.
            if not any(w.size > limits.run_bound_bytes and w.root_pid not in attempted for w in first[0]):
                break
            current = fresh = _candidates(limits, io, owners, loop, record, out)
            if current is None:
                unreadable = True
                break
        # Under the floor a tree over the bound waits for any earlier-class tree, whatever its size.
        workload = next(
            (
                w for w in current[0]
                if w.size > limits.run_bound_bytes and w.root_pid not in attempted
                and not (
                    available < limits.floor_bytes
                    and any(_holds(current.table, x, w, current[0]) for x in current[0])
                )
            ),
            None,
        )
        if workload is None:
            break
        if not end(workload, "run_bound", current):
            unreadable = True
            break
        current = None
    while not unreadable and loop.streak >= limits.floor_samples:
        again, fresh = fresh or _candidates(limits, io, owners, loop, record, out), None
        if again is None:
            break
        # A tree under the minimum is never signalled, but it keeps every later class out of the candidates.
        small = [w for w in again[0] if _small(w, limits)]
        candidates = [
            w for w in again[0]
            if not _small(w, limits) and w.root_pid not in attempted
            and not any(_holds(again.table, x, w, again[0]) for x in small)
        ]
        sizes = sum(w.size for w in candidates)
        if not candidates or (available + sizes < limits.floor_bytes and not any(w.unread for w in candidates)):
            # The candidates together are the most the floor can free, so when they cannot help nothing can,
            # unless a candidate has unread members: its read size then understates what it frees.
            if not loop.unmet_open:
                loop.unmet_open = True
                largest = max((w.size for w in again[0] if w.root_pid not in attempted), default=0)
                _unmet(io, record, available, largest, out)
            break
        chosen = candidates[0]
        # A tree of an earlier class still in the table, one already signalled or a small one, holds this one back.
        if any(_holds(again.table, w, chosen, again[0]) for w in again[0]):
            break
        unreadable = not end(chosen, "floor", again)
    if not unreadable and not attempted:
        unreadable = not _relieve_pressure(limits, owners, io, loop, record, out, fresh, end)
    if first is not None:
        _prioritize(limits, io, loop, record, first[1], out)
    interval = next_interval(limits, available, loop.previous, loop.streak)
    loop.previous = available
    _stamp(limits, io, loop, record, available, available_at, interval)
    return interval


def _pressure(io: Io) -> int | None:
    """Compressor plus the fresh census's signed unowned bytes (the compressor alone without one); None unread."""
    compressor = io.compressor()
    if compressor is None:
        return None
    unowned = io.census()
    return compressor + (unowned or 0)


def _relieve_pressure(
    limits: Limits, owners: Owners, io: Io, loop: Loop, record: dict, out: Callable[[str], None],
    fresh: Candidates | None, end: Callable[..., bool],
) -> bool:
    """End the first candidate in class order when pressure is over the line and the gap has passed.

    The candidates are the trees of at least the minimum no smaller tree of an earlier class holds; the
    floor's reach-the-floor sum does not apply. Returns False when the memory reading after the kill failed."""
    if limits.pressure_bytes is None:
        return True
    pressure = _pressure(io)
    now = io.now()
    last = loop.pressure_last_kill_at
    if pressure is None or pressure <= limits.pressure_bytes or (last is not None and now - last < limits.pressure_gap):
        return True
    again = fresh or _candidates(limits, io, owners, loop, record, out)
    if again is None:
        return True
    small = [w for w in again[0] if _small(w, limits)]
    chosen = next(
        (
            w for w in again[0]
            if not _small(w, limits) and not any(_holds(again.table, x, w, again[0]) for x in small)
        ),
        None,
    )
    if chosen is None:
        return True
    return end(chosen, "pressure", again, {"pressure_bytes": pressure})


def _unmet(io: Io, record: dict, available: int, largest: int, out: Callable[[str], None]) -> None:
    """Log and record one floor_unmet episode: the sampler reads the record and sends the alert."""
    at = io.now().isoformat(timespec="seconds")
    seq = record.get("floor_unmets", 0) + 1
    record["floor_unmets"] = seq
    entry = {"seq": seq, "at": at, "available_bytes": available, "largest_bytes": largest}
    record["floor_unmet_recent"] = [*record.get("floor_unmet_recent", []), entry][-RECENT:]
    out(f"{at} floor_unmet available_gib={available / GIB:.1f} largest_gib={largest / GIB:.1f}\n")


def _read_back(io: Io, pid: int) -> int | str:
    try:
        value = io.priority_get(pid)
    except OSError:
        return "unread"
    return "unread" if value is None else value


def _prioritize(
    limits: Limits, io: Io, loop: Loop, record: dict, pid: int | None, out: Callable[[str], None]
) -> None:
    """Read oMLX's kernel jetsam priority and raise it to the declared one; a higher value is kept.

    The record's `omlx_kernel_priority` is the value read back after a raise, so a relaunch's brief 40 is
    not reported once the floor has raised it, and a raise the kernel did not take shows."""
    declared = limits.jetsam_priority
    if pid != loop.priority_pid:
        loop.priority_pid = pid
        loop.priority_reads = loop.priority_resets = 0
        loop.priority_set = False
    current, error = None, None
    if pid is not None:
        loop.priority_reads += 1
        try:
            current = io.priority_get(pid)
            if current is not None and current < declared:
                io.priority_set(pid, declared)
                if loop.priority_set:
                    loop.priority_resets += 1
                loop.priority_set = True
                after = _read_back(io, pid)
                out(
                    f"{io.now().isoformat(timespec='seconds')} jetsam_priority pid={pid}"
                    f" from={current} to={declared} after={after} resets={loop.priority_resets}\n"
                )
                # The record keeps what the kernel holds after the raise, not the value it had before.
                current = None if after == "unread" else after
            elif current is not None and current > declared and loop.priority_kept_pid != pid:
                loop.priority_kept_pid = pid
                out(
                    f"{io.now().isoformat(timespec='seconds')} jetsam_priority_kept pid={pid}"
                    f" kernel={current} declared={declared} reason=kernel_above_declared\n"
                )
        except OSError as failure:
            error = errno.errorcode.get(failure.errno or 0, type(failure).__name__)
            if loop.priority_failed_pid != pid:
                loop.priority_failed_pid = pid
                out(f"{io.now().isoformat(timespec='seconds')} jetsam_priority_failed pid={pid} error={error}\n")
    record.update(
        omlx_pid=pid, omlx_kernel_priority=current, omlx_priority_reads=loop.priority_reads,
        omlx_priority_resets=loop.priority_resets, declared_priority=declared, omlx_priority_error=error,
    )


def _stamp(
    limits: Limits, io: Io, loop: Loop, record: dict, available: int | None, available_at: str | None,
    interval: float,
) -> None:
    at = io.now().isoformat(timespec="seconds")
    record.setdefault("since", at)
    record.setdefault("kills", 0)
    record.setdefault("recent", [])
    record.setdefault("floor_unmets", 0)
    record.setdefault("floor_unmet_recent", [])
    record.setdefault("slow_readings", 0)
    record.setdefault("slow_reading_recent", [])
    record.update(
        at=at, floor_bytes=limits.floor_bytes, run_bound_bytes=limits.run_bound_bytes,
        min_tree_bytes=limits.min_tree_bytes, pressure_line_bytes=limits.pressure_bytes,
        streak=loop.streak, interval_seconds=interval, floor_unmet_open=loop.unmet_open,
    )
    if available is not None and available_at is not None:
        record["available_bytes"] = available
        record["available_at"] = available_at


def step(
    limits: Limits, owners: Owners, io: Io, loop: Loop, record: dict, record_path: Path,
    out: Callable[[str], None],
) -> float:
    def save(document: dict) -> None:
        try:
            write_record(record_path, document)
        except OSError as error:
            print(f"{PROG}: record not written ({type(error).__name__})", file=sys.stderr)

    interval = enforce_once(limits, owners, io, loop, record, out, save)
    save(record)
    return interval


def read_record(path: Path) -> dict | None:
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def _libproc_readers(
    path: str,
) -> tuple[
    Callable[[int], int | None], Callable[[int], str | None], Callable[[int], str | None],
    Callable[[int], int | None],
]:
    lib = ctypes.CDLL(path)
    lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    lib.proc_pidinfo.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int
    ]

    def footprint(pid: int) -> int | None:
        buffer = ctypes.create_string_buffer(96)
        if lib.proc_pid_rusage(pid, 0, buffer) != 0:
            return None
        return struct.unpack_from("<Q", buffer, FOOTPRINT_OFFSET)[0]

    def cwd(pid: int) -> str | None:
        buffer = ctypes.create_string_buffer(2352)
        if lib.proc_pidinfo(pid, PROC_PIDVNODEPATHINFO, 0, buffer, 2352) <= CWD_OFFSET:
            return None
        return buffer.raw[CWD_OFFSET:].split(b"\0", 1)[0].decode(errors="replace") or None

    def executable(pid: int) -> str | None:
        buffer = ctypes.create_string_buffer(PROC_PIDPATHINFO_MAXSIZE)
        length = lib.proc_pidpath(pid, buffer, PROC_PIDPATHINFO_MAXSIZE)
        return buffer.raw[:length].decode(errors="replace") if length > 0 else None

    def started(pid: int) -> int | None:
        buffer = ctypes.create_string_buffer(BSDINFO_SIZE)
        if lib.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, buffer, BSDINFO_SIZE) < BSDINFO_SIZE:
            return None
        seconds, microseconds = BSDINFO_START.unpack_from(buffer, BSDINFO_START_OFFSET)
        return seconds * 1_000_000 + microseconds if seconds else None

    return footprint, cwd, executable, started


def _memorystatus_control(path: str) -> Callable[[int, int, int, bytearray], int]:
    lib = ctypes.CDLL(path, use_errno=True)
    call = lib.memorystatus_control
    call.argtypes = [ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t]
    call.restype = ctypes.c_int

    def control(command: int, pid: int, flags: int, buffer: bytearray) -> int:
        raw = (ctypes.c_char * len(buffer)).from_buffer(buffer)
        result = call(command, pid, flags, ctypes.addressof(raw), len(buffer))
        if result == -1:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return result

    return control


LAUNCHCTL_NOT_LOADED = 113


def read_omlx_pid(launchctl: str, label: str) -> int | None:
    """The oMLX job's pid; None when it has no process or is not loaded (launchctl exits 113), so kills stay on."""
    try:
        return parse_launchctl(_run("launchctl", [launchctl, "print", f"system/{label}"]))["pid"]
    except CommandFailed as error:
        if error.code == LAUNCHCTL_NOT_LOADED:
            return None
        raise
    except ValueError as error:
        raise ReadingError(f"launchctl output not parseable ({error})") from None


def memory_reader(vm_stat: str, sysctl: str) -> Callable[[], int]:
    """A reader of available memory: `vm_stat` runs every call, the host memory size is kept once it parses."""
    return memory_readings(vm_stat, sysctl)[0]


def memory_readings(vm_stat: str, sysctl: str) -> tuple[Callable[[], int], Callable[[], int | None]]:
    """A reader of available memory and a reader of the compressor bytes that same call saw (None unread)."""
    total: str | None = None
    compressor: int | None = None

    def available() -> int:
        nonlocal total, compressor
        compressor = None
        used = _run("vm_stat", [vm_stat])
        fresh = total is None
        read = total if total is not None else _run("sysctl", [sysctl, "-n", "hw.memsize"])
        if fresh:
            try:
                int(read.strip())
            except ValueError as error:
                raise ReadingError(f"memory output not parseable ({error})") from None
            total = read
        found, compressor = read_memory(used, read)
        return found

    return available, lambda: compressor


def read_table(
    listing: dict[int, tuple[int, int, str]], owners: Owners,
    footprint: Callable[[int], int | None], cwd: Callable[[int], str | None],
    executable: Callable[[int], str | None], started: Callable[[int], int | None],
) -> dict[int, Proc]:
    """The process table: only the owners' processes can join a workload, so only theirs are measured.

    A footprint that could not be read is None, never 0, so no size counts it as no memory."""
    relevant = {owners.agent_uid, *(uid for uid, _ in owners.runners)}
    return {
        pid: Proc(
            pid, ppid, uid, command,
            cwd(pid) if uid == owners.agent_uid else None,
            footprint(pid) if uid in relevant else 0,
            executable(pid) if uid in relevant else None,
            started(pid) if uid in relevant else None,
        )
        for pid, (ppid, uid, command) in listing.items()
    }


def build_io(args, owners: Owners) -> Io:
    footprint, cwd, executable, started = _libproc_readers(args.libproc)
    available, compressor = memory_readings(args.vm_stat, args.sysctl)

    def census() -> int | None:
        if args.census_record is None:
            return None
        found = fresh_census(read_record(args.census_record), datetime.now().astimezone())
        return found["unowned_bytes"] if found else None

    def table() -> dict[int, Proc]:
        try:
            listing = parse_ps(_run("ps", [args.ps, "-axo", "pid=,ppid=,uid=,command="]))
        except ValueError as error:
            raise ReadingError(f"ps output not parseable ({error})") from None
        return read_table(listing, owners, footprint, cwd, executable, started)

    def services() -> set[int]:
        return parse_launchctl_list(_run("launchctl", [args.launchctl, "list"]))

    def omlx_pid() -> int | None:
        return read_omlx_pid(args.launchctl, args.label)

    def holders() -> set[int]:
        return holder_pids(verify_slot.slot_dir())

    def git_worktrees() -> set[str]:
        found: set[str] = set()
        for pattern in owners.agent_git_roots:
            try:
                found.update(glob.glob(pattern))
            except OSError:
                return set()
        return found

    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    control = _memorystatus_control(LIBSYSTEM)
    return Io(
        available, table, services, omlx_pid, os.kill, alive, time.sleep, time.monotonic,
        lambda: datetime.now().astimezone(),
        lambda pid: kernel_priority(pid, control),
        lambda pid, priority: set_kernel_priority(pid, priority, control),
        holders, git_worktrees, compressor, census,
    )


def _declared_priority(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if not JETSAM_PRIORITY_DEFAULT < value <= JETSAM_PRIORITY_MAX:
        raise argparse.ArgumentTypeError(
            f"must be above the kernel default band {JETSAM_PRIORITY_DEFAULT} and at most {JETSAM_PRIORITY_MAX}"
        )
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="End the largest agent workload under the eleven-m5 memory floor.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("enforce", help="sample memory and end workloads under the floor or over the run bound")
    run.add_argument("--floor-gib", type=int, required=True)
    run.add_argument("--floor-samples", type=int, default=3)
    run.add_argument("--grace-seconds", type=float, default=5)
    run.add_argument("--margin-gib", type=int, default=16)
    run.add_argument("--fall-gib", type=int, default=2)
    run.add_argument("--fast-seconds", type=float, default=2)
    run.add_argument("--slow-seconds", type=float, default=10)
    run.add_argument("--run-bound-gib", type=int, required=True)
    run.add_argument("--min-tree-gib", type=int, required=True)
    run.add_argument("--omlx-jetsam-priority", type=_declared_priority, required=True)
    run.add_argument("--agent-user", required=True)
    run.add_argument("--agent-root", action="append", required=True)
    run.add_argument("--agent-git-root", action="append", default=[])
    run.add_argument("--agent-session", action="append", default=[])
    run.add_argument("--runner-user", action="append", default=[])
    run.add_argument("--pressure-gib", type=int, help="end one tree when compressor plus unowned memory is over this")
    run.add_argument("--pressure-gap-minutes", type=int, default=30)
    run.add_argument("--census-record", type=Path)
    run.add_argument("--record", type=Path, required=True)
    run.add_argument("--label", default="org.nixos.omlx")
    run.add_argument("--vm-stat", default="/usr/bin/vm_stat")
    run.add_argument("--sysctl", default="/usr/sbin/sysctl")
    run.add_argument("--launchctl", default="/bin/launchctl")
    run.add_argument("--ps", default="/bin/ps")
    run.add_argument("--libproc", default="/usr/lib/libproc.dylib")
    run.add_argument("--once", action="store_true")
    gate = commands.add_parser("gate", help="hold oMLX's start until available memory is back over the floor")
    gate.add_argument("--floor-gib", type=int, required=True)
    gate.add_argument("--interval-seconds", type=float, required=True)
    gate.add_argument("--vm-stat", default="/usr/bin/vm_stat")
    gate.add_argument("--sysctl", default="/usr/sbin/sysctl")
    return parser


def _owners(args) -> Owners:
    try:
        agent_uid = pwd.getpwnam(args.agent_user).pw_uid
    except KeyError:
        raise SystemExit(f"{PROG}: unknown agent user {args.agent_user}") from None
    runners = []
    for name in args.runner_user:
        try:
            runners.append((pwd.getpwnam(name).pw_uid, name))
        except KeyError:
            print(f"{PROG}: unknown runner user {name}, skipped", file=sys.stderr)
    return Owners(
        agent_uid, args.agent_user, tuple(args.agent_root), tuple(runners), tuple(args.agent_session),
        tuple(args.agent_git_root),
    )


def _print_line(line: str) -> None:
    sys.stdout.write(line)
    sys.stdout.flush()


def enforce(args) -> int:
    owners = _owners(args)
    limits = Limits(
        args.floor_gib * GIB, args.floor_samples, args.grace_seconds, args.margin_gib * GIB,
        args.fall_gib * GIB, args.fast_seconds, args.slow_seconds, args.run_bound_gib * GIB,
        args.omlx_jetsam_priority, args.min_tree_gib * GIB,
        None if args.pressure_gib is None else args.pressure_gib * GIB, timedelta(minutes=args.pressure_gap_minutes),
    )
    io = build_io(args, owners)
    record = read_record(args.record) or {}
    loop = restore_loop(record)
    while True:
        interval = step(limits, owners, io, loop, record, args.record, _print_line)
        if args.once:
            return 0
        io.sleep(interval)


def _log_line(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def gate(args) -> int:
    available = memory_reader(args.vm_stat, args.sysctl)
    wait_for_floor(available, args.floor_gib * GIB, args.interval_seconds, time.sleep, _log_line)
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return gate(args) if args.command == "gate" else enforce(args)


if __name__ == "__main__":
    sys.exit(main())
