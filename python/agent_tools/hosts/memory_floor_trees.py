"""The process table of the memory floor and the trees and runaways found in it.

`Proc` is one row of the table and `Owners` the declared users and roots. `trees()` groups pids under their
topmost ancestor, `launchd_started()` tells a service launchd runs for a user, and `runaways()` finds the
agent-user trees and command lines of more than `RUNAWAY_PROCESSES` signallable processes. All of it is pure
over a stubbed table; `agent_tools.hosts.memory_floor` re-exports the names and does the enforcing.
"""

from collections.abc import Collection
from dataclasses import dataclass

UNREAD_UID = -1  # the uid of a row that is no one's: kept for `ps`'s parentage, never in a workload
RUNAWAY_PROCESSES = 1000  # a tree of more signallable agent-user processes than this is ended at once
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
    listed_uid: int | None = None  # the uid `ps` listed for an `UNREAD_UID` row nothing could be read of


@dataclass(frozen=True)
class Owners:
    agent_uid: int
    agent_user: str
    agent_roots: tuple[str, ...]
    runners: tuple[tuple[int, str], ...]
    agent_sessions: tuple[str, ...] = ()
    agent_git_roots: tuple[str, ...] = ()


@dataclass(frozen=True)
class Runaway:
    """More signallable agent-user processes than `RUNAWAY_PROCESSES` in one tree or on one command line.

    `pids` run deepest first.
    """

    owner: str
    root_pid: int
    root_command: str
    pids: tuple[int, ...]
    size: int
    unread: int = 0
    by: str = "tree"  # the rule that found it: `tree` or `command`

    @property
    def count(self) -> int:
        return len(self.pids)


def size_of(table: dict[int, Proc], pids: Collection[int]) -> tuple[int, int]:
    """The footprint bytes read among the pids, and how many of them could not be read."""
    read = [table[pid].footprint for pid in pids]
    return sum(f for f in read if f is not None), sum(1 for f in read if f is None)


def depth_of(table: dict[int, Proc], pid: int) -> int:
    seen = {pid}
    depth = 0
    parent = table[pid].ppid
    while parent in table and parent not in seen:
        seen.add(parent)
        depth += 1
        parent = table[parent].ppid
    return depth


def depths(table: dict[int, Proc], pids: Collection[int], known: dict[int, int]) -> dict[int, int]:
    """Fill `known` with `depth_of` of each pid, walking each table row once however many calls share `known`."""
    for start in pids:
        path: list[int] = []
        on_path = set()
        pid = start
        while pid in table and pid not in known and pid not in on_path:
            on_path.add(pid)
            path.append(pid)
            pid = table[pid].ppid
        ends_known = pid in known
        loop_at = path.index(pid) if pid in on_path else len(path)  # where a loop starts, else the walk's end
        for step, node in enumerate(path):
            if ends_known:  # the walk ends on a pid of known depth
                known[node] = known[pid] + len(path) - step
            elif step >= loop_at:  # a loop member sees each other member
                known[node] = len(path) - loop_at - 1
            else:
                known[node] = len(path) - 1 - step
    return known


def launchd_started(proc: Proc) -> bool:
    """Whether launchd started the process: its parent is pid 1 and its program is a system one."""
    if proc.ppid != 1:
        return False
    words = proc.command.split(None, 1)
    program = proc.executable if proc.executable is not None else (words[0] if words else "")
    return program.startswith(LAUNCHD_SERVICE_PREFIXES) or program in LAUNCHD_SERVICE_PROGRAMS


def trees(table: dict[int, Proc], left: Collection[int]) -> dict[int, list[int]]:
    """The pids of `left` grouped under their topmost ancestor in `left`, by a loop (a cycle's root is its lowest pid)."""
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
    return members


def runaways(table: dict[int, Proc], owners: Owners, protected: Collection[int]) -> list[Runaway]:
    """The agent-user runaways the floor may end: trees, largest first, then one per over-bound command line.

    Only a process the floor may signal counts: the agent user's, not pid 0 or 1, not protected, not
    launchd-started. A tree is grouped under its topmost such ancestor, so another user's or a protected
    parent splits the count. More than `RUNAWAY_PROCESSES` of them sharing one exact command line, wherever
    they sit, are a runaway rooted at the lowest pid; it may overlap a tree runaway. No member is one the
    floor may not end.
    """
    left = {
        pid for pid, p in table.items()
        if pid > 1 and p.uid == owners.agent_uid and pid not in protected and not launchd_started(p)
    }
    found = []
    deep: dict[int, int] = {}  # each row's depth, walked once for both rules
    for root, pids in trees(table, left).items():
        if len(pids) <= RUNAWAY_PROCESSES:
            continue
        depths(table, pids, deep)
        deepest_first = tuple(sorted(pids, key=lambda pid: (-deep[pid], pid)))
        size, unread = size_of(table, pids)
        found.append(Runaway(owners.agent_user, root, table[root].command, deepest_first, size, unread))
    found.sort(key=lambda r: (-r.count, r.root_pid))
    shared: dict[str, list[int]] = {}
    for pid in sorted(left):
        if table[pid].command:  # a row `ps` listed no command for is no command line to share
            shared.setdefault(table[pid].command, []).append(pid)
    for command, pids in sorted(shared.items(), key=lambda item: item[1][0]):
        if len(pids) > RUNAWAY_PROCESSES:
            depths(table, pids, deep)
            deepest_first = tuple(sorted(pids, key=lambda pid: (-deep[pid], pid)))
            size, unread = size_of(table, pids)
            found.append(Runaway(owners.agent_user, pids[0], command, deepest_first, size, unread, "command"))
    return found
