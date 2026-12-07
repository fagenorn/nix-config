"""The machine readings of the memory floor: libproc and memorystatus per pid, and available memory.

`libproc_readers(path)` returns four readers over libSystem. A reading the kernel refuses is None, never 0:
a footprint that could not be read is no memory-free process. `started(pid)` is `(ppid, start, uid)` from
the same `proc_bsdinfo` read, the start in microseconds, so a caller can tell the process it asked about from
a pid the kernel reused; None when the read failed or answered for another pid.
"""

import ctypes
import glob
import os
import struct
from collections.abc import Callable, Collection

from agent_tools.hosts.memory_floor_trees import UNREAD_UID, Owners, Proc
from agent_tools.hosts.omlx_memory_watch import (
    CommandFailed, ReadingError, _run, parse_launchctl, parse_vm_stat, used_bytes,
)

PROC_PIDPATHINFO_MAXSIZE = 4096
FOOTPRINT_OFFSET = 72
CWD_OFFSET = 152
PROC_PIDVNODEPATHINFO = 9
PROC_PIDTBSDINFO = 3
BSDINFO_SIZE = 136
BSDINFO_IDS = struct.Struct("<III")  # pbi_pid, pbi_ppid, pbi_uid, at offset 12 of proc_bsdinfo
BSDINFO_IDS_OFFSET = 12
BSDINFO_START = struct.Struct("<QQ")  # pbi_start_tvsec, pbi_start_tvusec, at offset 120 of proc_bsdinfo
BSDINFO_START_OFFSET = 120
LIBSYSTEM = "/usr/lib/libSystem.B.dylib"


def libproc_readers(
    path: str,
) -> tuple[
    Callable[[int], int | None], Callable[[int], str | None], Callable[[int], str | None],
    Callable[[int], tuple[int, int, int] | None],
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

    def started(pid: int) -> tuple[int, int, int] | None:
        buffer = ctypes.create_string_buffer(BSDINFO_SIZE)
        if lib.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, buffer, BSDINFO_SIZE) < BSDINFO_SIZE:
            return None
        found, ppid, uid = BSDINFO_IDS.unpack_from(buffer, BSDINFO_IDS_OFFSET)
        seconds, microseconds = BSDINFO_START.unpack_from(buffer, BSDINFO_START_OFFSET)
        return (ppid, seconds * 1_000_000 + microseconds, uid) if found == pid and seconds else None

    return footprint, cwd, executable, started


def memorystatus_control(path: str) -> Callable[[int, int, int, bytearray], int]:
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


def read_memory(vm_stat: str, sysctl: str) -> tuple[int, int]:
    """Available memory and the compressor's bytes, both from one vm_stat output."""
    try:
        vm = parse_vm_stat(vm_stat)
        return int(sysctl.strip()) - used_bytes(vm), vm["compressor"] * vm["page_size"]
    except ValueError as error:
        raise ReadingError(f"memory output not parseable ({error})") from None


def read_available(vm_stat: str, sysctl: str) -> int:
    return read_memory(vm_stat, sysctl)[0]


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


def read_git_worktrees(patterns: Collection[str]) -> set[str]:
    """The git directories the patterns match: only a directory is a worktree, never a file or a dangling link."""
    found: set[str] = set()
    for pattern in patterns:
        try:
            found.update(path for path in glob.glob(pattern) if os.path.isdir(path))
        except OSError:
            return set()
    return found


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


def read_table(
    listing: dict[int, tuple[int, int, str]], owners: Owners,
    footprint: Callable[[int], int | None], cwd: Callable[[int], str | None],
    executable: Callable[[int], str | None], started: Callable[[int], tuple[int, int, int] | None],
    listed_at: int | None = None,
) -> dict[int, Proc]:
    """The process table: only the owners' processes are measured. An unread footprint is None, never 0.

    The parent is the kernel's, so a reparented process keeps its start. A row whose pid was reused, whose user
    changed, that began after `listed_at` (microseconds) or that nothing could be read of stays as an `UNREAD_UID`
    row: it keeps `ps`'s parent for protection and joins no workload."""
    relevant = {owners.agent_uid, *(uid for uid, _ in owners.runners)}

    def row(pid: int, ppid: int, uid: int, command: str) -> Proc:
        if uid not in relevant:
            return Proc(pid, ppid, uid, command, None, 0)
        before = started(pid)
        read = (cwd(pid) if uid == owners.agent_uid else None, footprint(pid), executable(pid))
        after = started(pid)
        gone = Proc(pid, ppid, UNREAD_UID, command, None, 0)
        if any(seen is not None and seen[2] != uid for seen in (before, after)):
            return gone
        if listed_at is not None and any(seen is not None and seen[1] > listed_at for seen in (before, after)):
            return gone  # it began after `ps` listed the pid: the listed command is another process's
        if not (before or after or any(r is not None for r in read)):
            return Proc(pid, ppid, UNREAD_UID, command, None, None, None, None, uid)
        if (after and after[1]) != (before and before[1]):
            return gone
        live = after or before  # the kernel's parent as of the last read; a reparented process keeps its start
        return Proc(pid, live[0] if live else ppid, uid, command, *read, live[1] if live else None)

    return {pid: row(pid, ppid, uid, command) for pid, (ppid, uid, command) in listing.items()}
