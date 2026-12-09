"""The CPU half of the eleven-m5 memory watch: the host's user/system/idle split and its ten busiest processes.

`omlx_memory_watch` takes one reading per run and calls this module from `take_reading`, `decide`,
`_sample_line` and `_day_line`.

The split is the change in the host's cumulative CPU ticks (`host_statistics` with `HOST_CPU_LOAD_INFO`, read
through ctypes, so no process starts) since the previous sample, so it is the exact average over the minute
between two samples. `read_host_ticks` answers `{user, system, idle, nice}`, summed over every core, and
raises `OSError` when the host cannot be read. The state keeps the last counts in `cpu_ticks_seen`: it is
replaced on every sample that read the ticks, kept when the read failed, and carried across days. The shares
are percentages of the tick change, to one decimal, with `nice` counted as user time. They are null on a
sample with no earlier counts, when any count is lower than the earlier one (a reboot, or the 32-bit counter
wrapping), when no tick passed and when the read failed; the counts are replaced all the same, so the sample
after a reboot is judged again.

The ten busiest processes come from `ps -axwwo pid=,%cpu=,comm=` (the override is `--cpu-ps`): `%cpu` is the
kernel's decaying average over about a minute, a share of one core, so a process may show over 100. A line is
`{name, pid, pct}` with `name` the last path component of `comm` cut to 60 characters, ordered by `pct` (highest first) and then by
pid. A failed `ps` is not a failed reading: the list is null.

Each sample line gains `user_pct`, `system_pct`, `idle_pct` and `top_cpu`. The state holds the day's
`cpu_peaks` (`{user, system, idle}`, each `{pct, at}`: the highest share, the first sample that held it) and
`peak_cpu_processes` (each `(name, pid)` at its largest `pct`, earliest on a tie, the ten largest kept,
`{name, pid, pct, at}`), both reset at the day rollover. The day line gains `peak_user_pct` and `peak_user_at`
(likewise `system` and `idle`; null where no sample had a share) and `peak_cpu_processes`.

Python start-ups are counted by the `starts` subcommand of `omlx-memory-watch`, a root KeepAlive daemon
(`run_starts`) that polls the kernel process table (sysctl `KERN_PROC_ALL`, so no process starts) every
`--poll-ms` (default 250). `Poller` finds the python processes (`comm` beginning `python`, a leading dot such as a nix wrapper's
`.python3.13-wrapped` ignored) whose
`(pid, start time)` it has not seen, so a pid seen twice counts once and a reused pid counts again. It counts
only a process whose start time is at or after the poller's own start (`poller_started_at`), so a restart
after a switch or a crash never counts the live table as new starts; the seen set is in memory only, pruned to
the processes still alive. Each one is counted in the minute it started in (so one born just before a boundary and
first seen just after it counts before it; one born in a minute the poll skipped over counts in that minute, whose
entry is `partial`), under the name of its parent's executable (the last component of the executable path `KERN_PROCARGS2` starts
with, never `argv[0]` or any later argument, so an empty `argv[0]` publishes nothing; no argument is ever published, so `sh -c 'python job.py --token X'` is `sh`), or `(comm)` of a
parent whose arguments cannot be read and `(exited)` of one that is gone. A python that lives less than one poll is
not seen: the count is a floor.

Each time a minute finishes the poller atomically replaces its record (`/var/db/memory-watch/starts.json`):
`{at, poll_ms, poller_started_at, minutes}`, `minutes` the last ten finished minutes, each `{minute, partial,
by_parent}`, `partial` for the minute the poller started in, for a minute the poll skipped over and, when no poll succeeded for
more than a minute (elapsed time, the poller's own start counting as a poll), for the minute the last poll was in and the one the poll resumed in. The record is
mode 0600 owned by `--owner`, the sampler's account. A restarted poller keeps the well-formed minutes the record
already holds that precede its own first minute, so a restart loses no finished minute; a minute passed while the
poller was down has no entry.

`sample --starts-record FILE` reads that record once per run and folds every finished minute newer than
`starts_minute_seen` (the newest minute folded, carried across days), so a minute counts once however often the
record is read. A missing record, a record that is not JSON or does not hold `minutes`, and one whose `at` is more than
150 s from the sample is stale: the sample's `python_starts` and `python_starts_by_parent` are null, nothing is
folded and the day's `starts_stale_samples` rises. A minute whose time carries no timezone, or that had not finished by the
record's `at`, is skipped. At the day
rollover the minutes that finished before midnight are folded into the finished day before its line is written
(`fold_starts(before=...)`), so they never reach the new day's peak; one that reaches the sampler only after the
rollover, or from a day after the one being summarized (sampling resumed days later), is in the sample's figures but
in no peak and no coverage of the day it is not of. `--poll-ms` must be above zero.
Otherwise the sample's figures are the folded minutes' total and counts by parent
(0 and `{}` when no new minute). The state holds, reset each day, `starts_peak` (`{count, minute, by_parent}` of the
busiest minute, the earliest on a tie; a minute that is not `partial` sets it even at 0, so a fully observed quiet day
has a peak of 0 and a day with no covered minute none), `starts_minutes_covered` (the folded minutes that are not `partial`) and
`starts_stale_samples`; the day line gains `peak_python_starts`, `peak_python_starts_minute`, `top_start_parents` (the
peak minute's five largest `{parent, count}`), `starts_minutes_covered` and `starts_stale_samples`. Without
`--starts-record` nothing is read and the sample's figures are null.
"""

import ctypes
import json
import os
import re
import shutil
import struct
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

TOP_PROCESSES = 10
NAME_CHARS = 60
STATES = ("user", "system", "idle", "nice")
SHARES = ("user", "system", "idle")
DEFAULTS = {
    "cpu_ticks_seen": None, "cpu_peaks": {}, "peak_cpu_processes": [],
    "starts_minute_seen": None, "starts_peak": None, "starts_minutes_covered": 0, "starts_stale_samples": 0,
}
HOST_CPU_LOAD_INFO = 3
CPU_STATE_COUNT = 4
STARTS_RECORD = "/var/db/memory-watch/starts.json"
STARTS_POLL_MS = 250
STARTS_MINUTES = 10
STARTS_FRESH_SECONDS = 150
TOP_PARENTS = 5
CTL_KERN, KERN_PROC, KERN_PROC_ALL, KERN_PROCARGS2 = 1, 14, 0, 49
# `struct kinfo_proc` on macOS: its size, and the offsets of the start time (a timeval), pid, comm and parent pid.
KINFO_SIZE, START_AT, PID_AT, COMM_AT, COMM_SIZE, PPID_AT = 648, 0, 40, 243, 17, 560
PS_LINE = re.compile(r"\s*(\d+)\s+(\d+(?:\.\d+)?)\s+(\S.*?)\s*")


def read_host_ticks() -> dict:
    """The host's cumulative CPU ticks as `{user, system, idle, nice}`; `OSError` when `host_statistics` fails."""
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    library.mach_host_self.restype = ctypes.c_uint32
    library.host_statistics.argtypes = [
        ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    counts = (ctypes.c_uint32 * CPU_STATE_COUNT)()
    size = ctypes.c_uint32(CPU_STATE_COUNT)
    status = library.host_statistics(library.mach_host_self(), HOST_CPU_LOAD_INFO, counts, ctypes.byref(size))
    if status != 0:
        raise OSError(f"host_statistics returned {status}")
    return dict(zip(STATES, counts))


def _counts(found) -> dict | None:
    """`found` when it holds the four counts as non-negative integers, else None."""
    if isinstance(found, dict) and all(
            isinstance(found.get(name), int) and not isinstance(found.get(name), bool) and found[name] >= 0
            for name in STATES):
        return {name: found[name] for name in STATES}
    return None


def shares(previous, current) -> dict:
    """The user, system and idle percentages of the tick change from `previous` to `current`, null when unknown."""
    previous, current = _counts(previous), _counts(current)
    unknown = {name: None for name in SHARES}
    if previous is None or current is None:
        return unknown
    change = {name: current[name] - previous[name] for name in STATES}
    total = sum(change.values())
    if min(change.values()) < 0 or total == 0:
        return unknown
    change["user"] += change["nice"]
    return {name: round(100 * change[name] / total, 1) for name in SHARES}


def parse_top(listing: str) -> list[dict]:
    """The ten busiest processes of a `pid=,%cpu=,comm=` listing: `{name, pid, pct}`, busiest first."""
    found = []
    for text in listing.splitlines():
        match = PS_LINE.fullmatch(text)
        if match:
            name = (match.group(3).rsplit("/", 1)[-1] or match.group(3))[:NAME_CHARS]
            found.append({"name": name, "pid": int(match.group(1)), "pct": float(match.group(2))})
    found.sort(key=lambda process: (-process["pct"], process["pid"]))
    return found[:TOP_PROCESSES]


def _fold_share(state: dict, name: str, pct: float, at: str) -> None:
    held = state["cpu_peaks"].get(name)
    if held is None or pct > held["pct"]:
        state["cpu_peaks"][name] = {"pct": pct, "at": at}


def _fold_processes(state: dict, processes: list[dict], at: str) -> None:
    kept = {(process["name"], process["pid"]): process for process in state["peak_cpu_processes"]}
    for process in processes:
        held = kept.get((process["name"], process["pid"]))
        if held is None or process["pct"] > held["pct"]:
            kept[(process["name"], process["pid"])] = {**process, "at": at}
    state["peak_cpu_processes"] = sorted(
        kept.values(), key=lambda process: (-process["pct"], process["pid"]))[:TOP_PROCESSES]


def fold(state: dict, ticks: dict | None, top: list[dict] | None, now: datetime) -> dict:
    """Fold one sample's CPU reading into the state; answer the sample line's `user_pct`, `system_pct`,
    `idle_pct` and `top_cpu`."""
    at = now.isoformat()
    split = shares(state["cpu_ticks_seen"], ticks)
    if ticks is not None:
        state["cpu_ticks_seen"] = _counts(ticks)
    for name in SHARES:
        if split[name] is not None:
            _fold_share(state, name, split[name], at)
    if top is not None:
        _fold_processes(state, top, at)
    return {**{f"{name}_pct": split[name] for name in SHARES}, "top_cpu": top}


def day_figures(state: dict) -> dict:
    """The day line's CPU keys: each share's peak with its time, and the day's ten largest processes."""
    figures = {}
    for name in SHARES:
        held = state["cpu_peaks"].get(name)
        figures[f"peak_{name}_pct"] = None if held is None else held["pct"]
        figures[f"peak_{name}_at"] = None if held is None else held["at"]
    figures["peak_cpu_processes"] = [dict(process) for process in state["peak_cpu_processes"]]
    return {**figures, **starts_figures(state)}


@dataclass(frozen=True)
class Process:
    """One row of the kernel process table: `started` is the start time in epoch seconds."""
    pid: int
    started: float
    ppid: int
    comm: str


def _sysctl(name: list[int], retries: int = 4) -> bytes:
    """The bytes `sysctl` returns for `name`; `OSError` when it fails."""
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    mib = (ctypes.c_int * len(name))(*name)
    for _ in range(retries):
        size = ctypes.c_size_t(0)
        if library.sysctl(mib, len(name), None, ctypes.byref(size), None, 0) != 0:
            raise OSError(ctypes.get_errno(), f"sysctl {name} failed")
        buffer = ctypes.create_string_buffer(size.value + 32 * KINFO_SIZE)
        size = ctypes.c_size_t(len(buffer))
        if library.sysctl(mib, len(name), buffer, ctypes.byref(size), None, 0) == 0:
            return buffer.raw[:size.value]
        if ctypes.get_errno() != 12:  # ENOMEM: the table grew between the two calls
            break
    raise OSError(ctypes.get_errno(), f"sysctl {name} failed")


def read_process_table() -> list[Process]:
    """Every process of the host through `KERN_PROC_ALL`; `OSError` when the table cannot be read."""
    raw = _sysctl([CTL_KERN, KERN_PROC, KERN_PROC_ALL])
    found = []
    for offset in range(0, len(raw) - KINFO_SIZE + 1, KINFO_SIZE):
        seconds, microseconds = struct.unpack_from("<qi", raw, offset + START_AT)
        pid = struct.unpack_from("<i", raw, offset + PID_AT)[0]
        ppid = struct.unpack_from("<i", raw, offset + PPID_AT)[0]
        comm = raw[offset + COMM_AT:offset + COMM_AT + COMM_SIZE].split(b"\0")[0].decode(errors="replace")
        found.append(Process(pid, seconds + microseconds / 1e6, ppid, comm))
    return found


def parse_executable(raw: bytes) -> str | None:
    """The executable path of a `KERN_PROCARGS2` buffer (argc, then the path, padding and the arguments), or None.

    Only the path is read: the arguments, `argv[0]` included, may be empty or hold a credential, and nothing
    after the path's own terminator is decoded."""
    if len(raw) < 4:
        return None
    path = raw[4:].split(b"\0", 1)[0].decode(errors="replace")
    return path or None


def read_process_executable(pid: int) -> str | None:
    """The executable path of process `pid`, None when it is gone or cannot be read."""
    try:
        return parse_executable(_sysctl([CTL_KERN, KERN_PROCARGS2, pid]))
    except OSError:
        return None


def _minute_of(when: datetime) -> datetime:
    return when.replace(second=0, microsecond=0)


class Poller:
    """Counts the python processes that start while it polls, by minute and by parent command.

    `read_table` answers the `Process` rows, `read_executable` a pid's executable path (None when unreadable)."""

    def __init__(self, started_at: datetime, poll_ms: int, read_table, read_executable, finished: list | None = None):
        self.started_at, self.poll_ms = started_at, poll_ms
        self._read_table, self._read_executable = read_table, read_executable
        # The poller's own start counts as a poll: a first reading that comes late leaves a gap like any other.
        self._last_poll: datetime = started_at
        self._partial: set[datetime] = set()
        self._cutoff = started_at.timestamp()
        self._seen: set[tuple[int, float]] = set()
        self._minute: datetime = _minute_of(started_at)
        self._by_parent: dict[str, int] = {}
        self._finished: list[dict] = [dict(entry) for entry in (finished or [])][-STARTS_MINUTES:]

    def _parent(self, pid: int, table: dict[int, Process], named: dict[int, str]) -> str:
        """The label of parent `pid`: the name of its executable path and nothing else, so no argument (a script
        handed to `sh -c`, a credential option) is ever published; `(comm)` when its path cannot be read."""
        if pid not in named:
            executable = self._read_executable(pid)
            name = os.path.basename(executable)[:NAME_CHARS] if executable else ""
            if name:
                named[pid] = name
            else:
                named[pid] = f"({table[pid].comm})" if pid in table else "(exited)"
        return named[pid]

    def poll(self, now: datetime) -> bool:
        """Take one reading of the table at `now`; True when a minute finished and the record is due."""
        table = {process.pid: process for process in self._read_table()}
        minute, finished = _minute_of(now), False
        if now - self._last_poll > timedelta(minutes=1):
            # Nothing watched the table for more than a minute: both minutes the gap began and ended in are
            # only partly covered, as are the ones between (which hold only survivors).
            self._partial |= {_minute_of(self._last_poll), minute}
        self._last_poll = now
        seen, named, started = set(), {}, []
        for process in table.values():
            key = (process.pid, process.started)
            # A nix wrapper runs as `.python3.13-wrapped`: the leading dot is no part of the program's name.
            if not process.comm.lower().lstrip(".").startswith("python"):
                continue
            if key in self._seen:
                seen.add(key)
            elif process.started >= self._cutoff:
                seen.add(key)
                born = _minute_of(datetime.fromtimestamp(process.started, now.tzinfo))
                started.append((born, self._parent(process.ppid, table, named)))
        self._seen = seen
        if minute > self._minute:
            # A process counts in the minute it started in: one born just before the boundary and first seen
            # just after it counts in the minute that finishes here, and one born in a minute the poll skipped
            # over counts in that minute, whose entry is partial (only the survivors were seen).
            self._count([parent for born, parent in started if born <= self._minute])
            self._finished.append({
                "minute": self._minute.isoformat(), "partial": self._minute == _minute_of(self.started_at) or self._minute in self._partial,
                "by_parent": self._by_parent})
            skipped: dict[datetime, dict[str, int]] = {}
            for born, parent in started:
                if self._minute < born < minute:
                    skipped.setdefault(born, {}).setdefault(parent, 0)
                    skipped[born][parent] += 1
            for born in sorted(skipped):
                self._finished.append({"minute": born.isoformat(), "partial": True, "by_parent": skipped[born]})
            started = [(born, parent) for born, parent in started if born >= minute]
            self._finished = self._finished[-STARTS_MINUTES:]
            self._partial = {held for held in self._partial if held >= minute}
            self._minute, self._by_parent, finished = minute, {}, True
        self._count([parent for _, parent in started])
        return finished

    def _count(self, parents: list[str]) -> None:
        for parent in parents:
            self._by_parent[parent] = self._by_parent.get(parent, 0) + 1

    def record(self, now: datetime) -> dict:
        return {
            "at": now.isoformat(), "poll_ms": self.poll_ms, "poller_started_at": self.started_at.isoformat(),
            "minutes": [dict(entry) for entry in self._finished],
        }


def read_previous(path) -> dict | None:
    """The record at `path` as a dict, None when it is missing or not JSON."""
    try:
        found = json.loads(open(path).read())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def write_private(path, document: dict, owner: str) -> None:
    """Atomically replace `path` with `document`, mode 0600 and owned by `owner`: only the sampler reads it."""
    temporary = os.path.join(os.path.dirname(path), f".{os.path.basename(path)}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(json.dumps(document, indent=2) + "\n")
        shutil.chown(temporary, user=owner)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def run_starts(args, write_record, read_table=read_process_table, read_executable=read_process_executable,
               read_record=read_previous) -> int:
    """The `starts` daemon: poll every `args.poll_ms`, replace the record each time a minute finishes.

    The minutes the record already holds (those before the poller's own first minute) are kept, so a restart
    between a minute's publication and its sampling loses nothing. A write that fails is retried on every poll until
    it succeeds, so a finished minute is never left unpublished until the next boundary."""
    started = datetime.now().astimezone()
    kept = [entry for when, entry in (_fresh_starts(read_record(args.record), started, any_age=True) or [])
            if when < _minute_of(started)]
    poller = Poller(started, args.poll_ms, read_table, read_executable, kept)
    pending, complained = True, None  # a record is owed until a write of it has succeeded
    while True:
        began = time.monotonic()
        now = datetime.now().astimezone()
        try:
            pending = poller.poll(now) or pending
            if pending:
                write_record(args.record, poller.record(now))
                pending = False
            complained = None
        except OSError as error:
            if str(error) != complained:
                print(f"omlx-memory-watch: starts: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            complained = str(error)
        time.sleep(max(0.0, args.poll_ms / 1000 - (time.monotonic() - began)))


def _fresh_starts(found, now: datetime, any_age: bool = False) -> list[tuple[datetime, dict]] | None:
    """The record's well-formed minutes, oldest first, or None when it is stale (never with `any_age`).

    Without `any_age` a minute that had not finished by the record's own `at` is not well-formed: it is skipped, so
    it cannot move the sampler's cursor ahead of the minutes still to come."""
    published = None
    try:
        if not isinstance(found, dict):
            return None
        if not any_age:
            published = datetime.fromisoformat(found["at"])
            if abs((now - published).total_seconds()) > STARTS_FRESH_SECONDS:
                return None
        entries = found["minutes"]
        if not isinstance(entries, list):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    minutes = []
    for entry in entries:
        try:
            counts = entry["by_parent"]
            if (isinstance(entry["partial"], bool) and isinstance(counts, dict) and all(
                    isinstance(parent, str) and isinstance(count, int) and not isinstance(count, bool) and count >= 0
                    for parent, count in counts.items())):
                when = datetime.fromisoformat(entry["minute"])
                if when.utcoffset() is not None and (published is None or when + timedelta(minutes=1) <= published):
                    minutes.append((when, entry))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(minutes, key=lambda held: held[0])


def fold_starts(state: dict, found, asked: bool, now: datetime, before: datetime | None = None) -> dict:
    """Fold the starts record into the state; answer the sample line's `python_starts` and
    `python_starts_by_parent` (null without a fresh record, or when `asked` is False).

    With `before`, only the minutes earlier than it are folded and a stale record is not counted: the day
    rollover folds the finished day's last minutes into the finished day this way, before its line is written."""
    nothing = {"python_starts": None, "python_starts_by_parent": None}
    if not asked:
        return nothing
    minutes = _fresh_starts(found, now)
    if minutes is None:
        if before is None:
            state["starts_stale_samples"] += 1
        return nothing
    seen = state["starts_minute_seen"]
    total, by_parent = 0, {}
    for when, entry in minutes:
        if (seen is not None and when <= datetime.fromisoformat(seen)) or (before is not None and when >= before):
            continue
        seen = when.isoformat()
        count = sum(entry["by_parent"].values())
        total += count
        for parent, number in entry["by_parent"].items():
            by_parent[parent] = by_parent.get(parent, 0) + number
        if (when.astimezone(now.tzinfo) if now.tzinfo else when).date().isoformat() != state["day"]:
            continue  # a minute of another day (read late, or after an outage) is in the sample's figures only
        if not entry["partial"]:
            state["starts_minutes_covered"] += 1
        held = state["starts_peak"]
        if (count > 0 or not entry["partial"]) and (held is None or count > held["count"]):
            state["starts_peak"] = {"count": count, "minute": entry["minute"], "by_parent": dict(entry["by_parent"])}
    state["starts_minute_seen"] = seen
    return {"python_starts": total, "python_starts_by_parent": by_parent}


def merge_starts(first: dict, second: dict) -> dict:
    """The sample line's start figures of two folds of one sample: summed, null only when both are null."""
    if first["python_starts"] is None:
        return second
    if second["python_starts"] is None:
        return first
    by_parent = dict(first["python_starts_by_parent"])
    for parent, number in second["python_starts_by_parent"].items():
        by_parent[parent] = by_parent.get(parent, 0) + number
    return {"python_starts": first["python_starts"] + second["python_starts"], "python_starts_by_parent": by_parent}


def starts_figures(state: dict) -> dict:
    """The day line's start keys: the busiest minute with its parents, the minutes covered and the stale samples."""
    held = state["starts_peak"]
    parents = [] if held is None else [
        {"parent": parent, "count": count}
        for parent, count in sorted(held["by_parent"].items(), key=lambda item: (-item[1], item[0]))[:TOP_PARENTS]]
    return {
        "peak_python_starts": None if held is None else held["count"],
        "peak_python_starts_minute": None if held is None else held["minute"],
        "top_start_parents": parents,
        "starts_minutes_covered": state["starts_minutes_covered"],
        "starts_stale_samples": state["starts_stale_samples"],
    }
