"""Whether a process above the caller holds a build slot it did not hand down (#2511, #2561, ADR-delivery-042).

An engine installed before 2493 holds one slot for its whole run and passes its checks neither the descriptor nor
`AGENT_BUILD_SLOT`, so a wrapped recipe below it would wait for a second slot and exit 75. `held_by_ancestor(directory)` has two routes.
The table route is first (below). The name route (#2561) answers only when the tables cannot be read (no ancestor can be listed, a ps
read of the ancestry times out or fails partway, or an lsof of a slot file gives no answer, and no locked slot file is shown held by the ancestors found so far, or lsof does not show this process its own open file): it is true when the environment carries no `AGENT_BUILD_SLOT_HANDED` and
`AGENT_BUILD_SLOT=<file>:<descriptor>` names a regular `slot-<i>.lock` (no link) of `directory` that a fresh shared probe finds
locked. A whole-run engine hands the name down, and Claude Code's Bash tool closes the descriptor but keeps the variable, so
a session's shell has the name and no descriptor, and in a sandboxed shell ps and lsof answer nothing. Where the tables do
answer, a bare or stale name with no ancestor holding the file open is no holder, so an unrelated process that carries a
holder's value is refused. A leftover process that inherited the name is admitted by the name route while that slot is locked, by anyone.
The table route is true when an ancestor of this process has a `slot-<i>.lock` of `directory` open (the same device and
inode) and that file is locked (a fresh `LOCK_SH|LOCK_NB` probe is refused), for a holder that hands nothing down. The
ancestry is read from the kernel's tables on each call and
nothing is written or cached: on Linux `/proc/<pid>/stat` for the parent pid and `/proc/<pid>/fd`; on macOS the absolute
`/bin/ps` and `/usr/sbin/lsof`, limited to the ancestor pids and the slot files. When the tables cannot be read and the name route does not apply the answer
is false, so the caller waits in line as before. An ancestor that merely probes a slot file while another holds it counts
as holding; the whole-run engine waits before it starts anything, and the 2493 engine marks what it starts
(`build_slot.HANDED_ENV`, which `build_slot.take` checks first), so neither case arises. The check is by path, not by the
ancestor's own descriptor (not possible across processes, unlike `build_slot.inherited`), so a long-lived leftover of a
wrapped command that kept a slot file open after `build-slot run` unlocked it (a daemon, a tmux server) counts as holding
while anyone else holds that slot; a descendant of such a leftover that carries no `HANDED_ENV` runs without a slot then.
"""

from __future__ import annotations

import fcntl
import os
import re
import stat
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

PS = "/bin/ps"
LSOF = "/usr/sbin/lsof"
TABLE_SECONDS = 10
MAX_DEPTH = 64
ENV = "AGENT_BUILD_SLOT"  # `<file>:<descriptor>`; `build_slot.ENV` is this
HANDED_ENV = "AGENT_BUILD_SLOT_HANDED"  # set by the engine on everything it starts; `build_slot.HANDED_ENV` is this
SLOT_FILE = "slot-{index}.lock"  # the one definition of a slot file's name; `build_slot` takes it from here
SLOT_NAME = re.compile(r"slot-\d+\.lock")


def _slot_files(directory: Path) -> list[Path]:
    """The regular `slot-<i>.lock` files of `directory` (never a link); none when it cannot be read."""
    found: list[Path] = []
    try:
        names = os.listdir(directory)
    except OSError:
        return found
    for name in names:
        if not SLOT_NAME.fullmatch(name):
            continue
        try:
            if stat.S_ISREG(os.lstat(directory / name).st_mode):
                found.append(directory / name)
        except OSError:
            continue
    return found


def locked(path: Path) -> bool:
    """True when some open file description holds a lock on `path`: a fresh shared probe is refused."""
    try:
        probe = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(probe)


def _linux_ancestors() -> list[int]:
    """The ancestor pids from /proc. A read that fails partway (an ancestor exiting between two reads) ends the walk with
    the pids listed so far: unlike ps, /proc does not time out, and `_linux_holding` still reads the listed pids' descriptors."""
    pids: list[int] = []
    pid = os.getppid()
    while pid > 1 and len(pids) < MAX_DEPTH:
        pids.append(pid)
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
            pid = int(text[text.rindex(")") + 1:].split()[1])  # after the command name: state, then the parent pid
        except (OSError, ValueError, IndexError):
            break
    return pids


def _linux_holding(files: list[Path]) -> list[Path] | None:
    """The files of `files` that an ancestor has open; None when the tables cannot be read (no ancestor, or no
    ancestor's descriptors, can be listed), which is no answer that nobody holds."""
    wanted: dict[tuple[int, int], Path] = {}
    for path in files:
        try:
            status = os.stat(path)
        except OSError:
            continue
        wanted[(status.st_dev, status.st_ino)] = path
    held: list[Path] = []
    listed = False
    for pid in _linux_ancestors():
        try:
            descriptors = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        listed = True
        for number in descriptors:
            try:
                status = os.stat(f"/proc/{pid}/fd/{number}")
            except OSError:
                continue
            path = wanted.get((status.st_dev, status.st_ino))
            if path is not None and path not in held:
                held.append(path)
    return held if listed else None


def _run(argv: list[str]) -> str | None:
    done = _completed(argv)
    return None if done is None else done.stdout


def _completed(argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TABLE_SECONDS,
                              check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _ps_parent(pid: int) -> int | None:
    """The parent pid of `pid` from one ps read; None when ps timed out, raised, exited non-zero (whatever it printed) or
    printed no pid. Only ps checks the exit status: lsof exits 1 when nothing is open, which is a readable answer."""
    done = _completed([PS, "-o", "ppid=", "-p", str(pid)])
    if done is None or done.returncode != 0 or not done.stdout.strip().isdigit():
        return None
    return int(done.stdout.strip())


def _macos_ancestors() -> tuple[list[int], bool]:
    """The ancestor pids read so far, and whether the walk reached the top; a ps read that times out, fails, exits non-zero or
    prints no pid cuts the walk, as does the depth cap, and a list cut there can only miss a holder above the cut."""
    pids: list[int] = []
    pid = os.getppid()
    while pid > 1 and len(pids) < MAX_DEPTH:
        pids.append(pid)
        parent = _ps_parent(pid)
        if parent is None:
            return pids, False
        pid = parent
    return pids, pid <= 1  # a walk stopped by MAX_DEPTH did not reach the top either


def _lsof(pids: list[int], path: Path) -> bool | None:
    """Whether one of `pids` has `path` open, None when lsof gave no answer."""
    text = _run([LSOF, "-n", "-P", "-a", "-Fp", "-p", ",".join(str(pid) for pid in pids), "--", str(path)])
    if text is None:
        return None
    return any(line.startswith("p") and line[1:].isdigit() for line in text.splitlines())


def _macos_holding(files: list[Path]) -> list[Path] | None:
    """The files of `files` that an ancestor has open (one `lsof` per file, limited to the ancestor pids); None when
    the tables cannot be read: no ancestor listed, or lsof does not show this process its own open file (a sandboxed
    shell's lsof answers nothing, which is no answer that nobody holds). When a ps read cut the walk, or an lsof of an
    ancestor and a file gave no answer, what was already shown is still an answer: a locked held file is a holder, and only
    a read that found none locked is unreadable, because the holder may sit above the cut or in the file not answered: a
    listed ancestor's unlocked leftover open file is no holder, and the name route then decides."""
    pids, complete = _macos_ancestors()
    if not pids:
        return None
    try:
        control = os.open(files[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not _lsof([os.getpid()], files[0]):
            return None
    finally:
        os.close(control)
    held: list[Path] = []
    answered = True
    for path in files:  # every file is asked, so a holder is found whatever the listing order
        answer = _lsof(pids, path)
        if answer is None:  # no answer (timed out or raised) is no answer that nobody holds
            answered = False
        elif answer:
            held.append(path)
    # a locked holder shown is a holder; otherwise only a complete walk with every file answered is readable
    return held if (complete and answered) or any(locked(path) for path in held) else None


def _named_and_locked(directory: Path, environ: Mapping[str, str]) -> bool:
    """The name route: no `HANDED_ENV`, and `ENV` names a regular slot file of `directory` that is locked now."""
    value = environ.get(ENV)
    if HANDED_ENV in environ or not value or ":" not in value:
        return False
    name, number = value.rsplit(":", 1)
    path = Path(name)
    if not number.isdecimal() or str(path.parent) != str(directory) or not SLOT_NAME.fullmatch(path.name):
        return False
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
    except OSError:
        return False
    return locked(path)


def holding(files: list[Path]) -> list[Path] | None:
    """The files of `files` that an ancestor has open on this platform; None when its process tables cannot be read."""
    if sys.platform == "darwin":
        return _macos_holding(files)
    if sys.platform.startswith("linux"):
        return _linux_holding(files)
    return None


def held_by_ancestor(directory: Path) -> bool:
    """True when a process above the caller has a slot file of `directory` open and that very file is locked. Only when
    the tables cannot be read (a sandboxed shell) does the environment's name decide: it then must name a locked slot
    file of `directory` and `HANDED_ENV` must be absent. Where the tables answer, a name no ancestor holds open is no
    holder, so a process that merely carries a holder's value is refused as any other."""
    files = _slot_files(directory)
    if not files:
        return False
    held = holding(files)
    if held is None:
        return _named_and_locked(directory, os.environ)
    return any(locked(path) for path in held)
