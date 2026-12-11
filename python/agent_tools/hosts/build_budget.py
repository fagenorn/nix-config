"""What each job kind costs of the host's memory budget, worked out from the slot history (issue 2638).

On a host that states `memory_budget_gib`, one pool of memory replaces the build-slot and verify-slot counts for the sessions'
heavy starts. This module is the pure part: it reads no file and starts no process.

`charges(records, now)` is the charge of each job kind (`verify_history.job_kind`, the line's `kind`) over the 7 days before `now`,
an epoch second, from the lines that carry a `tree_peak_bytes`, that a run's tree reached:
- a kind with fewer than `MIN_RECORDS` such lines is `UNMEASURED_BYTES` (8 GiB), whatever they hold;
- else its nearest-rank p90 (`verify_history.nearest_rank_p90`), at least `MIN_CHARGE_BYTES` (0.5 GiB);
- else its 7-day maximum when that is over twice the p90, so a heavy-tailed kind is charged for the run that reached it.

A line counts when it ended after `now` less 7 days and no later than `now` (a line that ended later is a record of the future).
An overrun needs no rule of its own: its recorded peak is in the next computation. A kind with no line in the table is
unmeasured as well, so the caller charges `UNMEASURED_BYTES` for it.

`ci_held_peak(records, start, end)` is the most memory, by tree peak, that `ci: true` lines held at once within the window
`start`..`end` (epoch seconds). A line holds from the end of its wait (its start plus `waited_seconds`) for its `held_seconds`; a
line with no hold, no peak or no `ci: true` (an older line reads as not CI) adds nothing, and a hold that ends as another begins
does not overlap it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping

from agent_tools import canonical
from agent_tools.delivery import verify_history

GIB = 1 << 30
UNMEASURED_BYTES = 8 * GIB
MIN_CHARGE_BYTES = GIB // 2
MIN_RECORDS = 5
WINDOW_SECONDS = 7 * 24 * 3600


def _begun(record: Mapping) -> float:
    """The run's start in epoch seconds: to the microsecond when the line carries it, else `started`."""
    micros = record.get("started_micros")
    if micros is not None:
        return micros / 1_000_000
    return canonical.parse_rfc3339_utc(record["started"]).timestamp()


def _hold(record: Mapping) -> tuple[float, float] | None:
    """The epoch seconds the run held from and to, or None when it held nothing."""
    if record.get("held_seconds") is None:
        return None
    begun = _begun(record) + float(record["waited_seconds"])
    return begun, begun + float(record["held_seconds"])


def _ended(record: Mapping) -> float:
    """The run's end in epoch seconds: its `ended_micros`, else the end of its hold, else the end of its wait."""
    micros = record.get("ended_micros")
    if micros is not None:
        return micros / 1_000_000
    hold = _hold(record)
    return hold[1] if hold else _begun(record) + float(record["waited_seconds"])


def charges(records: Iterable[Mapping], now: float) -> dict[str, int]:
    """The charge in bytes of each job kind the records name, over the 7 days before `now`."""
    peaks: dict[str, list[int]] = defaultdict(list)
    for record in records:
        peak = record.get("tree_peak_bytes")
        if peak is not None and now - WINDOW_SECONDS < _ended(record) <= now:
            peaks[record["kind"]].append(peak)
    table = {}
    for kind, values in peaks.items():
        if len(values) < MIN_RECORDS:
            table[kind] = UNMEASURED_BYTES
            continue
        p90 = verify_history.nearest_rank_p90(values)
        table[kind] = max(MIN_CHARGE_BYTES, max(values) if max(values) > 2 * p90 else p90)
    return table


def ci_held_peak(records: Iterable[Mapping], start: float, end: float) -> int:
    """The most bytes of tree peak the `ci: true` lines held at once within `start`..`end`."""
    events: list[tuple[float, int]] = []
    for record in records:
        hold, peak = _hold(record), record.get("tree_peak_bytes")
        if not record.get("ci") or hold is None or peak is None:
            continue
        begun, ended = max(hold[0], start), min(hold[1], end)
        if begun < ended:
            events += [(begun, peak), (ended, -peak)]
    held = most = 0
    for _, change in sorted(events):  # at one instant the ends (negative) come before the starts
        held += change
        most = max(most, held)
    return most
