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
"""

import ctypes
import re
from datetime import datetime

TOP_PROCESSES = 10
NAME_CHARS = 60
STATES = ("user", "system", "idle", "nice")
SHARES = ("user", "system", "idle")
DEFAULTS = {"cpu_ticks_seen": None, "cpu_peaks": {}, "peak_cpu_processes": []}
HOST_CPU_LOAD_INFO = 3
CPU_STATE_COUNT = 4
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
    return figures
