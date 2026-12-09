"""Whether a process above the caller holds a build slot it did not hand down (#2511, ADR-delivery-042).

An engine installed before 2493 holds one slot for its whole run and passes its checks neither the descriptor nor
`AGENT_BUILD_SLOT`, so a wrapped recipe below it would wait for a second slot and exit 75. `held_by_ancestor(directory)` is
true when an ancestor of this process has a `slot-<i>.lock` of `directory` open (the same device and inode) and that file
is locked (a fresh `LOCK_SH|LOCK_NB` probe is refused). The ancestry is read from the kernel's tables on each call and
nothing is written or cached: on Linux `/proc/<pid>/stat` for the parent pid and `/proc/<pid>/fd`; on macOS the absolute
`/bin/ps` and `/usr/sbin/lsof`, limited to the ancestor pids and the slot files. When the tables cannot be read the answer
is false, so the caller waits in line as before. An ancestor that merely probes a slot file while another holds it counts
as holding; the whole-run engine waits before it starts anything, and the 2493 engine marks what it starts
(`build_slot.HANDED_ENV`, which `build_slot.take` checks first), so neither case arises.
"""

from __future__ import annotations

import fcntl
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

PS = "/bin/ps"
LSOF = "/usr/sbin/lsof"
TABLE_SECONDS = 10
MAX_DEPTH = 64
_SLOT_NAME = re.compile(r"slot-\d+\.lock")


def _slot_files(directory: Path) -> list[Path]:
    """The regular `slot-<i>.lock` files of `directory` (never a link); none when it cannot be read."""
    found: list[Path] = []
    try:
        names = os.listdir(directory)
    except OSError:
        return found
    for name in names:
        if not _SLOT_NAME.fullmatch(name):
            continue
        try:
            if stat.S_ISREG(os.lstat(directory / name).st_mode):
                found.append(directory / name)
        except OSError:
            continue
    return found


def _locked(path: Path) -> bool:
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


def _linux_holding(files: list[Path]) -> bool:
    wanted = set()
    for path in files:
        try:
            status = os.stat(path)
        except OSError:
            continue
        wanted.add((status.st_dev, status.st_ino))
    for pid in _linux_ancestors():
        try:
            descriptors = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for number in descriptors:
            try:
                status = os.stat(f"/proc/{pid}/fd/{number}")
            except OSError:
                continue
            if (status.st_dev, status.st_ino) in wanted:
                return True
    return False


def _run(argv: list[str]) -> str | None:
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TABLE_SECONDS,
                              check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout


def _macos_ancestors() -> list[int]:
    pids: list[int] = []
    pid = os.getppid()
    while pid > 1 and len(pids) < MAX_DEPTH:
        pids.append(pid)
        text = _run([PS, "-o", "ppid=", "-p", str(pid)])
        if text is None or not text.strip().isdigit():
            break
        pid = int(text.strip())
    return pids


def _macos_holding(files: list[Path]) -> bool:
    pids = _macos_ancestors()
    if not pids or not files:
        return False
    text = _run([LSOF, "-n", "-P", "-a", "-Fp", "-p", ",".join(str(pid) for pid in pids), "--",
                 *(str(path) for path in files)])
    return text is not None and any(line.startswith("p") and line[1:].isdigit() for line in text.splitlines())


def held_by_ancestor(directory: Path) -> bool:
    """True when a process above the caller has a slot file of `directory` open and that file is locked."""
    files = _slot_files(directory)
    if not files:
        return False
    if sys.platform == "darwin":
        holding = _macos_holding(files)
    elif sys.platform.startswith("linux"):
        holding = _linux_holding(files)
    else:
        holding = False
    return holding and any(_locked(path) for path in files)
