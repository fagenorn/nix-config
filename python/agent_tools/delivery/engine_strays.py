"""The processes a stopped run left behind in its worktree (#2224).

A step that names a worktree records it as the `cwd` of its `process_started` (`engine_ledger`). A process that escaped
the step's tree (`engine_stop.end_tree`) can still be found by that directory: `cwds()` reads the working directory of
every process of the engine's uid, with `lsof -a -d cwd -Fpn -u <uid>` on darwin (on PATH, else `SYSTEM_LSOF`; bounded by `LSOF_SECONDS`;
a listing that failed or timed out is read as none) and `/proc/<pid>/cwd` elsewhere.

`in_worktree(path)` lists, as `{pid, cwd}` sorted by pid, the live processes with no controlling tty whose cwd is `path`'s
real path or below it. The engine's own pid, its ancestors and its live descendants are never listed, and when the process
table cannot be read nothing is, since what to keep out cannot be known. Processes with a controlling tty (a person's shell,
a terminal Claude session) are kept out.

`end_in_worktree(path)` ends each of them through `engine_stop.end_tree` (a process an earlier tree took is not signalled
again) and returns the sorted pids signalled.

`strays(run_dir)` is `in_worktree` over every worktree the run's ledger recorded, each process once, answered only when the
run's lock has no live holder (a held lock, even a shared probe that would block, answers none) and a ledger that cannot be
read answers none. A run recorded without any `cwd` has no worktree to scan.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_stop

LSOF_SECONDS = 20
SYSTEM_LSOF = "/usr/sbin/lsof"  # where macOS keeps it, for a PATH that omits it
PS_SECONDS = 10


def cwds() -> dict[int, str]:
    """The working directory of each process of the engine's uid, by pid; none when it cannot be read."""
    if sys.platform == "darwin":
        return _lsof()
    return _proc()


def _lsof() -> dict[int, str]:
    try:
        done = subprocess.run([shutil.which("lsof") or SYSTEM_LSOF, "-a", "-d", "cwd", "-Fpn", "-u", str(os.getuid())],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=LSOF_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    found: dict[int, str] = {}
    pid = None
    for line in done.stdout.splitlines():  # `p<pid>` opens a process, `n<name>` names its cwd
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            found[pid] = line[1:]
            pid = None
    return found


def _proc() -> dict[int, str]:
    found: dict[int, str] = {}
    uid = os.getuid()
    try:
        names = os.listdir("/proc")
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        try:
            if os.stat(f"/proc/{name}").st_uid == uid:
                found[int(name)] = os.readlink(f"/proc/{name}/cwd")
        except OSError:
            continue
    return found


def _table() -> dict[int, tuple[int, bool]] | None:
    """The live processes as {pid: (ppid, has a controlling tty)}, or None when `ps` timed out or failed."""
    try:
        done = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,tty=,stat="], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=PS_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    table: dict[int, tuple[int, bool]] = {}
    for line in done.stdout.splitlines():
        words = line.split()
        if len(words) == 4 and words[0].isdigit() and words[1].isdigit() and not words[3].startswith("Z"):
            table[int(words[0])] = (int(words[1]), words[2].strip("?-") != "")
    return table


def _engine_side(table: dict[int, tuple[int, bool]]) -> set[int]:
    """The engine's own pid, its ancestors and its live descendants."""
    own = os.getpid()
    kept = {own}
    pid = own
    while pid in table and table[pid][0] not in kept and table[pid][0] > 0:
        pid = table[pid][0]
        kept.add(pid)
    children: dict[int, list[int]] = {}
    for child, (parent, _) in table.items():
        children.setdefault(parent, []).append(child)
    pending = [own]
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in kept:
                kept.add(child)
                pending.append(child)
    return kept


def in_worktree(path: str | Path) -> list[dict]:
    """The live processes with no controlling tty whose cwd is at or under `path`, as `{pid, cwd}` by pid."""
    base = os.path.realpath(path)
    table = _table()
    if table is None:
        return []
    kept = _engine_side(table)
    found = []
    for pid, cwd in sorted(cwds().items()):
        if (pid in table and pid not in kept and not table[pid][1]
                and (cwd == base or cwd.startswith(base.rstrip(os.sep) + os.sep))):
            found.append({"pid": pid, "cwd": cwd})
    return found


def end_in_worktree(path: str | Path) -> tuple[int, ...]:
    """End the tree (`engine_stop.end_tree`) of every `in_worktree(path)` process; the sorted pids signalled."""
    ended: set[int] = set()
    for stray in in_worktree(path):
        if stray["pid"] not in ended:  # an earlier tree may have taken it
            ended.update(engine_stop.end_tree(stray["pid"]))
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


def strays(run_dir: Path) -> list[dict]:
    """The `{pid, cwd}` of every stray in the run's recorded worktrees; none while the run's lock has a live holder."""
    listed = worktrees(run_dir)
    if not listed or _held(run_dir):
        return []
    found: dict[int, dict] = {}
    for worktree in listed:
        for stray in in_worktree(worktree):
            found.setdefault(stray["pid"], stray)
    return [found[pid] for pid in sorted(found)]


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


def _sweep_run(run_dir: Path, now: Callable[[], str]) -> tuple[int, ...]:
    if not worktrees(run_dir):
        return ()
    descriptor = _lock(run_dir)
    if descriptor is None:
        return ()
    try:
        found: dict[int, dict] = {}
        for worktree in worktrees(run_dir):
            for stray in in_worktree(worktree):
                found.setdefault(stray["pid"], stray)
        if not found:
            return ()
        ended: set[int] = set()
        for pid in sorted(found):
            if pid not in ended:  # an earlier tree may have taken it
                ended.update(engine_stop.end_tree(pid))
        last = [e for e in engine_ledger.replay(Path(run_dir) / "events.jsonl")
                if e["event"] == "process_started" and "cwd" in e][-1]
        engine_ledger.append_event(Path(run_dir), {
            "event": "process_stopped", "at": now(), "step": last["step"], "visit": last["visit"],
            "cause": "stray", "ended": sorted(ended)})
        return tuple(sorted(ended))
    finally:
        os.close(descriptor)


def sweep(runs_root: Path, now: Callable[[], str] = _now) -> tuple[int, ...]:
    """End the strays of every run under `runs_root` whose lock is free and record each end; the sorted pids ended."""
    try:
        entries = sorted(Path(runs_root).iterdir())
    except OSError:
        return ()
    ended: set[int] = set()
    for entry in entries:
        if engine_ledger.RUN_ID_RE.match(entry.name) and entry.is_dir():
            try:
                ended.update(_sweep_run(entry, now))
            except (engine_ledger.LedgerError, OSError):  # a run that cannot be read or written is left as it is
                continue
    return tuple(sorted(ended))
