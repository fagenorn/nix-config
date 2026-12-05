"""The processes a stopped run left behind in its worktree (#2224).

A step that names a worktree records it as the `cwd` of its `process_started` (`engine_ledger`). A process that escaped
the step's tree (`engine_stop.end_tree`) can still be found by that directory.

One reading serves every worktree. `reading()` reads the process table once (`ps -A -o pid=,ppid=,uid=,pgid=,tty=,stat=`,
as `Process` rows, zombies left out; none when it cannot be read, and then nothing is listed, since what to keep out
cannot be known) and takes from it the candidates: the live processes of the engine's uid that are not on a person's
side (a controlling tty, or an ancestor with one: a person's shell has a tty, and so does a terminal Claude session,
whose Bash tool commands leave the tty with `setsid` but keep the ancestor) and are not the engine's own pid, its
ancestors or its live descendants. A stray is what an ended tree left to init, so it has no such ancestor. It then reads the working directory of those candidates only, once, with `cwds(pids)`: on darwin `lsof -a -d cwd -Fpn -p
<pids>` (on PATH, else `SYSTEM_LSOF`), the pids chunked to `LSOF_CHUNK` a call to keep argv short and the whole listing
bounded by `LSOF_SECONDS`, not the uid-wide `-u <uid>` listing, and elsewhere `/proc/<pid>/cwd`. A listing that failed or
timed out is read as none.

`in_worktrees(paths)` matches every worktree of `paths` against that one reading and returns `{path: [{pid, cwd}, ...]}`,
each list sorted by pid, of the processes whose cwd is the path as recorded or below it, and only while the path is
still its own real path and a directory (a link at it or a parent, or a path gone, matches none); `in_worktree(path)` is
that for one path. `end_in_worktree(path, run_dir)` ends each of them through `engine_stop.end_tree` (a process an
earlier tree took is not signalled again, and one whose cwd is no longer the one read, as when its pid was reused while
an earlier tree ended, is not signalled at all) and returns the sorted pids signalled. Given the `run_dir` of the run
that asks, it ends none that, or whose tree, has its cwd in a worktree another live run recorded (`_spared`), so a
session of an engine that shares the worktree is never ended by this one; the runs of the asking run's own call family
(`_own_family`: its ancestors and everything they called, held by the one engine) are not another run, so the steps of
a parent and its children that share a worktree each still end what their leader left there.

`strays(run_dir)` is `in_worktrees` over every worktree the run's ledger recorded, each process once, answered only when
the run's issue has no live run (`_live`: a run whose lock is held, with the children its `call` events name; the issue
is the run id's number and the `project` of its `run.json`, a run whose `run.json` cannot be read matching any project)
and a ledger that cannot be read answers none. A run recorded without any `cwd` has no worktree to scan, and a run with none
costs no reading. `sweep(runs_root)` reads once for all the runs that have a worktree, and each run's `_sweep_run` takes that
reading, so a pid one run's tree ended is not ended again for another. Neither lists or ends a process that, or whose
descendant or process-group member (what `engine_stop.end_tree` reaches), has its cwd in a worktree a live run recorded
(`_spared`); `_sweep_run` holds the lock of each neighbour
(every other run of its issue, every run covering a process it ends) from before its first signal until its ends are
recorded; it lists the runs again after the reading and its own lock, so a run published locked during the reading is
one of them. `_sweep_run` records each process it ends on the step and visit of the last launch of the run whose
recorded worktree holds the process's cwd (a tree's descendants go with the process it was ended from), each one only
while its cwd is still the one read: one
`process_stopped` of cause `stray` per step and visit that had any, appended in the ledger order of each one's first
`process_started`, so no pid is in two of them.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery import engine_ledger, engine_stop

LSOF_SECONDS = 20
LSOF_CHUNK = 200
SYSTEM_LSOF = "/usr/sbin/lsof"  # where macOS keeps it, for a PATH that omits it
PS_SECONDS = 10


class Process(NamedTuple):
    """A row of the process table: the parent, whether it has a controlling tty, whether it is of the engine's uid and
    its process group."""

    ppid: int
    tty: bool
    own: bool
    pgid: int = 0


def cwds(pids: Iterable[int]) -> dict[int, str]:
    """The working directory of each of `pids`, by pid; none for one that cannot be read."""
    if sys.platform == "darwin":
        return _lsof(sorted(set(pids)))
    return _proc(pids)


def _lsof(pids: list[int]) -> dict[int, str]:
    found: dict[int, str] = {}
    command = shutil.which("lsof") or SYSTEM_LSOF
    deadline = time.monotonic() + LSOF_SECONDS
    for start in range(0, len(pids), LSOF_CHUNK):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        chunk = ",".join(str(pid) for pid in pids[start:start + LSOF_CHUNK])
        try:
            done = subprocess.run([command, "-a", "-d", "cwd", "-Fpn", "-p", chunk],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=remaining, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        pid = None
        for line in done.stdout.splitlines():  # `p<pid>` opens a process, `n<name>` names its cwd
            if line.startswith("p") and line[1:].isdigit():
                pid = int(line[1:])
            elif line.startswith("n") and pid is not None:
                found[pid] = line[1:]
                pid = None
    return found


def _proc(pids: Iterable[int]) -> dict[int, str]:
    found: dict[int, str] = {}
    for pid in pids:
        try:
            found[pid] = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            continue
    return found


def _table() -> dict[int, Process] | None:
    """The live processes as {pid: Process}, or None when `ps` timed out or failed."""
    try:
        done = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,uid=,pgid=,tty=,stat="], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=PS_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    table: dict[int, Process] = {}
    uid = os.getuid()
    for line in done.stdout.splitlines():
        words = line.split()
        if len(words) == 6 and all(word.isdigit() for word in words[:4]) and not words[5].startswith("Z"):
            table[int(words[0])] = Process(int(words[1]), words[4].strip("?-") != "", int(words[2]) == uid,
                                           int(words[3]))
    return table


def _person_side(table: dict[int, Process]) -> set[int]:
    """The processes with a controlling tty and every descendant of one: a person's shell and what it runs."""
    children: dict[int, list[int]] = {}
    for child, row in table.items():
        children.setdefault(row.ppid, []).append(child)
    side = {pid for pid, row in table.items() if row.tty}
    pending = list(side)
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in side:
                side.add(child)
                pending.append(child)
    return side


def _engine_side(table: dict[int, Process]) -> set[int]:
    """The engine's own pid, its ancestors and its live descendants."""
    own = os.getpid()
    kept = {own}
    pid = own
    while pid in table and table[pid].ppid not in kept and table[pid].ppid > 0:
        pid = table[pid].ppid
        kept.add(pid)
    children: dict[int, list[int]] = {}
    for child, row in table.items():
        children.setdefault(row.ppid, []).append(child)
    pending = [own]
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in kept:
                kept.add(child)
                pending.append(child)
    return kept


def _reading() -> tuple[dict[int, str], dict[int, tuple[int, int]]]:
    """One table and one cwd listing: {pid: cwd} of the candidates, {pid: (ppid, pgid)} of every row; empty when unreadable."""
    table = _table()
    if table is None:
        return {}, {}
    kept = _engine_side(table) | _person_side(table)
    candidates = [pid for pid, row in table.items() if row.own and pid not in kept]
    return (cwds(candidates) if candidates else {}), {pid: (row.ppid, row.pgid) for pid, row in table.items()}


def reading() -> dict[int, str]:
    """The one reading: {pid: cwd} of the candidates (own uid, not person or engine side); none when `ps` cannot be read."""
    return _reading()[0]


def _intact(path: str) -> bool:
    """Whether `path` is still its own real path (no link at it or a parent) and a directory."""
    return os.path.isabs(path) and os.path.realpath(path) == path and os.path.isdir(path)


def _within(read: dict[int, str], path: str | Path) -> list[dict]:
    """The `{pid, cwd}` of `read` with a cwd at or under `path` as recorded; none unless `path` is `_intact`."""
    base = str(path)
    if not _intact(base):
        return []
    return [{"pid": pid, "cwd": cwd} for pid, cwd in sorted(read.items())
            if cwd == base or cwd.startswith(base.rstrip(os.sep) + os.sep)]


def in_worktrees(paths: Iterable[str | Path], read: dict[int, str] | None = None) -> dict[str | Path, list[dict]]:
    """For each path, the candidate processes whose cwd is at or under it, as `{pid, cwd}` by pid.

    Every path is matched against one `reading()` (`read`, when the caller already holds it)."""
    paths = list(paths)
    if not paths:
        return {}
    read = reading() if read is None else read
    return {path: _within(read, path) for path in paths}


def in_worktree(path: str | Path) -> list[dict]:
    """The live processes with no controlling tty whose cwd is at or under `path`, as `{pid, cwd}` by pid."""
    return in_worktrees([path])[path]


def _unchanged(pid: int, cwd: str) -> bool:
    """Whether `pid` still has the cwd it was read with: one that exited and whose pid was reused does not."""
    return cwds([pid]).get(pid) == cwd


def end_in_worktree(path: str | Path, run_dir: Path | None = None) -> tuple[int, ...]:
    """End the tree (`engine_stop.end_tree`) of every `in_worktree(path)` process; the sorted pids signalled.

    With the `run_dir` of the run that asks, a process that (or whose tree) works in a worktree another live run
    recorded is left alone, bar the runs of its own call family (`_own_family`: the run, its ancestors and every run
    they called, which one engine holds and which share a worktree step after step); a process whose cwd changed
    since it was read is left alone too."""
    read, links = _reading()
    protected: list[str] = []
    if run_dir is not None:
        live = _live(Path(run_dir).parent)
        protected = _protected(live - _own_family(live, Path(run_dir)))
    ended: set[int] = set()
    for stray in _within(read, path):
        pid = stray["pid"]
        if pid in ended or _spared(pid, read, links, protected):  # an earlier tree may have taken it
            continue
        if _unchanged(pid, stray["cwd"]):
            ended.update(engine_stop.end_tree(pid))
    return tuple(sorted(ended))


def _held(run_dir: Path) -> bool:
    """Whether another process holds the run's lock (probed with a shared, non-blocking flock)."""
    try:
        descriptor = os.open(Path(run_dir) / engine_ledger.HOLDER_FILE, os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


def worktrees(run_dir: Path) -> list[str]:
    """Each worktree the run's ledger recorded as the `cwd` of a `process_started`, in first-seen order."""
    try:
        events = engine_ledger.replay(Path(run_dir) / "events.jsonl")
    except (engine_ledger.LedgerError, OSError):
        return []
    return list(dict.fromkeys(e["cwd"] for e in events if e["event"] == "process_started" and "cwd" in e))


def _issue(run_dir: Path) -> str | None:
    match = engine_ledger.RUN_ID_RE.match(Path(run_dir).name)
    return match.group(1) if match else None


def _project(run_dir: Path) -> str | None:
    """The project of the run's `run.json`; none when it cannot be read."""
    try:
        return engine_ledger.read_run(Path(run_dir))["project"]
    except (engine_ledger.LedgerError, OSError):
        return None


def _same_issue(run_dir: Path, other: Path) -> bool:
    """Whether two runs are of one issue of one project (a run whose project cannot be read may be of any)."""
    issue = _issue(run_dir)
    if issue is None or issue != _issue(other):
        return False
    first, second = _project(run_dir), _project(other)
    return first is None or second is None or first == second


def _issue_live(run_dir: Path, live: set[Path]) -> bool:
    """Whether a run of the issue (and project) of `run_dir` is live."""
    return any(_same_issue(run_dir, other) for other in live)


def _called(runs_root: Path, run: Path) -> list[Path]:
    """The run dirs the `call` events of `run` name as children; none when its ledger cannot be read."""
    try:
        events = engine_ledger.replay(run / "events.jsonl")
    except (engine_ledger.LedgerError, OSError):
        return []
    return [runs_root / e["child"] for e in events
            if e["event"] == "call" and engine_ledger.RUN_ID_RE.fullmatch(str(e["child"]))]


def _own_family(live: set[Path], run_dir: Path) -> set[Path]:
    """The members of `live` in the call family of `run_dir`: the run, its ancestors (each live run whose `call` events
    name it or an ancestor) and every run those ancestors called, one engine's parents and children that share a worktree."""
    runs_root = Path(run_dir).parent
    called = {run: _called(runs_root, run) for run in live}
    family = {Path(run_dir)}
    grown = True
    while grown:  # up: a live run that called a member is one too
        grown = False
        for run, children in called.items():
            if run not in family and any(child in family for child in children):
                family.add(run)
                grown = True
    pending = list(family)
    while pending:  # down: what each of them called
        for child in called.get(pending.pop(), []):
            if child in live and child not in family:
                family.add(child)
                pending.append(child)
    return family


def _live(runs_root: Path) -> set[Path]:
    """The live run dirs: each whose lock is held, with the children its `call` events name."""
    runs_root = Path(runs_root)
    try:
        entries = sorted(runs_root.iterdir())
    except OSError:
        return set()
    live: set[Path] = set()
    pending = [entry for entry in entries if engine_ledger.RUN_ID_RE.match(entry.name) and entry.is_dir()
               and _held(entry)]
    while pending:
        run = pending.pop()
        if run in live:
            continue
        live.add(run)
        pending.extend(_called(runs_root, run))  # a held run that cannot be read counts as live alone
    return live


def _protected(live: set[Path]) -> list[str]:
    """Every worktree any live run recorded."""
    return list(dict.fromkeys(tree for run in sorted(live) for tree in worktrees(run)))


def _family(pid: int, links: dict[int, tuple[int, int]]) -> set[int]:
    """What `engine_stop.end_tree(pid)` reaches in the table `links` ({pid: (ppid, pgid)}): `pid`, the members of the
    group `pid` leads and the descendants of either."""
    return engine_stop.tree_of(links, pid)


def _spared(pid: int, read: dict[int, str], links: dict[int, tuple[int, int]], protected: list[str]) -> bool:
    """Whether `pid` or a descendant has a cwd at or under a `protected` worktree (ending `pid` would reach it)."""
    if not protected:
        return False
    return any(_within({member: read[member]}, tree)
               for member in _family(pid, links) if member in read for tree in protected)


def strays(run_dir: Path) -> list[dict]:
    """The `{pid, cwd}` of every stray in the run's recorded worktrees; none while the run or its issue is live."""
    listed = worktrees(run_dir)
    if not listed or _held(run_dir):
        return []
    live = _live(Path(run_dir).parent)
    if _issue_live(run_dir, live):
        return []
    read, links = _reading()
    protected = _protected(live)
    found = _found(listed, read)
    return [found[pid] for pid in sorted(found) if not _spared(pid, read, links, protected)]


def _found(listed: list[str], read: dict[int, str]) -> dict[int, dict]:
    """The strays of `listed` worktrees in one reading, each pid once."""
    found: dict[int, dict] = {}
    for strays_of in in_worktrees(listed, read).values():
        for stray in strays_of:
            found.setdefault(stray["pid"], stray)
    return found


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock(run_dir: Path) -> int | None:
    """The run's lock taken exclusively without blocking and without rewriting its holder document; None when held."""
    try:
        descriptor = os.open(Path(run_dir) / engine_ledger.HOLDER_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:  # held (BlockingIOError) or not lockable
        os.close(descriptor)
        return None
    return descriptor


def _listing(runs_root: Path) -> dict[Path, list[str]]:
    """Every run dir under `runs_root` with the worktrees its ledger recorded; none when it cannot be listed."""
    try:
        entries = sorted(Path(runs_root).iterdir())
    except OSError:
        return {}
    return {entry: worktrees(entry) for entry in entries
            if engine_ledger.RUN_ID_RE.match(entry.name) and entry.is_dir()}


def _launch_of(cwd: str, launches: list[tuple[int, str, int, str]]) -> tuple[str, int]:
    """The (step, visit) of the last launch whose recorded cwd is `cwd` or a parent of it."""
    holding = [(step, visit) for _, step, visit, tree in launches
               if cwd == tree or cwd.startswith(tree.rstrip(os.sep) + os.sep)]
    return holding[-1] if holding else launches[-1][1:3]


def _sweep_run(run_dir: Path, listed: list[str], now: Callable[[], str], read: dict[int, str],
               links: dict[int, tuple[int, int]], protected: list[str], taken: set[int]) -> tuple[int, ...]:
    """End and record the strays of `listed` worktrees of one run in the shared reading `read`, bar those `taken`.

    `protected` is the worktrees of the live runs. Before any signal the run's lock and the lock of each neighbour
    (every other run of its issue, every run whose worktrees cover a process about to be ended or one of its
    descendants) are held, until the ends are recorded; a neighbour whose lock cannot be taken is live: a same-issue one
    ends the sweep of this run, a covering one protects its worktrees. The neighbours are listed here, after the
    reading and once the run's own lock is held, so a run published locked while the table was read is among them."""
    descriptor = _lock(run_dir)
    if descriptor is None:
        return ()
    held = [descriptor]
    try:
        protected = list(protected)

        def remaining() -> dict[int, dict]:
            return {pid: stray for pid, stray in _found(listed, read).items()
                    if pid not in taken and not _spared(pid, read, links, protected)}

        found = remaining()
        if not found:
            return ()
        runs = _listing(Path(run_dir).parent)
        for neighbour in sorted(runs):
            if neighbour != run_dir and _same_issue(neighbour, run_dir):
                neighbour_lock = _lock(neighbour)
                if neighbour_lock is None:
                    return ()
                held.append(neighbour_lock)
        reached = {member for pid in found for member in _family(pid, links) if member in read}
        for neighbour in sorted(runs):
            trees = runs[neighbour]
            if neighbour == run_dir or _same_issue(neighbour, run_dir) or not any(
                    _within({member: read[member]}, tree) for member in reached for tree in trees):
                continue
            neighbour_lock = _lock(neighbour)
            if neighbour_lock is None:
                protected.extend(trees)
            else:
                held.append(neighbour_lock)
        found = remaining()
        if not found:
            return ()
        launches = [(index, e["step"], e["visit"], e["cwd"])
                    for index, e in enumerate(engine_ledger.replay(Path(run_dir) / "events.jsonl"))
                    if e["event"] == "process_started" and "cwd" in e]
        first: dict[tuple, int] = {}
        for index, step, visit, _ in launches:
            first.setdefault((step, visit), index)
        ended: set[int] = set()
        by_visit: dict[tuple, set[int]] = {}
        for pid in sorted(found):
            if pid in ended or not _unchanged(pid, found[pid]["cwd"]):  # an earlier tree may have taken it, or its pid
                continue                                                # gone to another process while that one ended
            key =_launch_of(found[pid]["cwd"], launches)
            new = set(engine_stop.end_tree(pid)) - ended
            ended.update(new)
            by_visit.setdefault(key, set()).update(new)
        taken.update(ended)
        for (step, visit), pids in sorted(by_visit.items(), key=lambda item: first[item[0]]):
            if pids:
                engine_ledger.append_event(Path(run_dir), {
                    "event": "process_stopped", "at": now(), "step": step, "visit": visit,
                    "cause": "stray", "ended": sorted(pids)})
        return tuple(sorted(ended))
    finally:
        for each in held:
            os.close(each)


def sweep(runs_root: Path, now: Callable[[], str] = _now) -> tuple[int, ...]:
    """End the strays of every run under `runs_root` of no live issue and record each end; the sorted pids ended."""
    live = _live(runs_root)
    runs = {entry: listed for entry, listed in _listing(runs_root).items() if listed and not _issue_live(entry, live)}
    if not runs:  # no run has a worktree to sweep: nothing to read
        return ()
    read, links = _reading()
    protected = _protected(live)
    taken: set[int] = set()
    ended: set[int] = set()
    for entry, listed in runs.items():
        try:
            ended.update(_sweep_run(entry, listed, now, read, links, protected, taken))
        except (engine_ledger.LedgerError, OSError):  # a run that cannot be read or written is left as it is
            continue
    return tuple(sorted(ended))
