"""Replay one UTC day of slot history through the host memory budget and print what it would have done (issue 2638).

    budget-replay HISTORY --day YYYY-MM-DD [--headroom-gib 43] [--floor-gib 10] [--budget-gib 30] [--verify-slots 4]

`HISTORY` is a `history.jsonl` of the verify slot directory (`agent_tools.delivery.verify_history`). `--headroom-gib` is the
memory the host has for builds before anything runs (43 GiB on 10 Dec), `--floor-gib` the floor the memory watcher enforces,
`--budget-gib` the declared `memory_budget_gib` and `--verify-slots` the declared `verify_slots`, the count CI runs are
admitted by (the defaults are eleven-m5's).

Selection. A request is a long-lane line that ended on the day (its `ended_micros`, else its start plus wait plus hold) and was
not ended by SIGTERM (exit 143); the day's build-slot lines are replayed on the same rule. A line that exit 143 ended after it held
a slot is a killed holder and is replayed as an occupant, so the floor sees its memory; one that held none is a killed waiter and
is only counted.

Admission. Lines replay in arrival order (their recorded start), each holding for its recorded hold with its tree peak. A line
with no peak uses `build_budget.peakless_peaks` when it ended before the sampler's first reading, nothing when its memory is inside an
outer run's peak, and its kind's charge when it held longer (a failed sampler), never zero. A `ci: true` line is admitted by the
`verify_slots` count alone and takes no budget. Every other line is admitted by `build_budget.next_start`, with the charges of
the 7 days before its arrival and the budget less the day's CI held peak (`build_budget.ci_held_peak`), over a floor reading of
the headroom less the peaks of everything running, CI and occupants included. When nothing is running, nothing is due to
arrive and the first waiter still has no room, it starts anyway and is counted as started without room, so the replay ends.

Output. The selection rule and its counts; the waits over 600 s and the longest wait of the requests and of the build-slot lines;
the lowest free memory (the headroom less the peaks running at once) and when it was reached; the CI held peak and the effective
budget; the lines whose line carries no `ci` and so name no account; the peakless lines with the figure used per kind; and, for
information, the most memory ownerless lines held at once. The exit code is 0, or 1 with a refusal on stderr when the lowest free
memory is under the floor.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import sys

from agent_tools.delivery import verify_history, verify_tree
from agent_tools.hosts import build_budget

GIB = build_budget.GIB
DAY_SECONDS = 24 * 3600
LONG_WAIT_SECONDS = 600
KILLED_EXIT = 143
DEFAULT_BUDGET_GIB = 30.0
DEFAULT_HEADROOM_GIB = 43.0
DEFAULT_FLOOR_GIB = 10.0
DEFAULT_VERIFY_SLOTS = 4
USAGE_EXIT = 2
REFUSED_EXIT = 1
WINDOW_MARGIN_SECONDS = build_budget.WINDOW_SECONDS + DAY_SECONDS
SELECTION_LINE = ("selection: long-lane lines that ended on {day} UTC (ended_micros, else start + wait + hold) and did not end in "
                  "exit 143; build-slot lines replayed on the same rule; a line of exit 143 that held a slot is an occupant, "
                  "one that held none is only counted")


@dataclass(frozen=True)
class Item:
    """One replayed line: when it arrived, how long it holds, the memory it holds and (pool lines) the budget it is charged."""

    record: Mapping
    arrival: float
    hold: float
    peak: int
    charge: int
    role: str  # "ci" (the verify_slots count), "pool" (the budget) or "occupant" (a killed holder)


@dataclass
class Running:
    end: float
    peak: int
    charge: int
    role: str
    alone: bool = False


@dataclass
class Outcome:
    waits: dict[int, float] = field(default_factory=dict)  # by the position of the item in the list replayed
    lowest: int | None = None
    lowest_at: float | None = None
    forced: int = 0


def _ended(record: Mapping, start: float, end: float) -> bool:
    return start <= build_budget.record_end(record) < end


def _hold(record: Mapping) -> float:
    return float(record.get("held_seconds") or 0.0)


def _peak(record: Mapping, imputed: Mapping[str, int], charge: int) -> int:
    """The bytes a line held while it ran, see the module docstring for a line with no peak."""
    peak = record.get("tree_peak_bytes")
    if peak is not None:
        return peak
    if record.get("tree_peak_outer") or record.get("held_seconds") is None:
        return 0
    if build_budget.is_peakless(record):
        return imputed.get(record["kind"], build_budget.MIN_CHARGE_BYTES)
    return charge


def _held_peak(records: Sequence[Mapping], start: float, end: float) -> int:
    """The most bytes of tree peak `records` held at once within `start`..`end`."""
    return build_budget.ci_held_peak([{**record, "ci": True} for record in records], start, end)


def simulate(items: Sequence[Item], budget: int, headroom: int, floor: int, verify_slots: int) -> Outcome:
    """Replay `items` in arrival order against `budget`, the `headroom` of memory and the `floor`."""
    order = sorted(range(len(items)), key=lambda number: items[number].arrival)
    outcome = Outcome()
    running: list[Running] = []
    waiting_pool: list[int] = []
    waiting_ci: list[int] = []
    cursor, now = 0, items[order[0]].arrival if order else 0.0

    def start(number: int, alone: bool = False) -> None:
        item = items[number]
        outcome.waits[number] = now - item.arrival
        running.append(Running(now + item.hold, item.peak, item.charge, item.role, alone))

    def admit() -> None:
        while waiting_ci and sum(1 for run in running if run.role == "ci") < verify_slots:
            start(waiting_ci.pop(0))
        while waiting_pool:
            free = headroom - sum(run.peak for run in running)
            reading = build_budget.FloorReading(free, floor, now)
            pool = [run.charge for run in running if run.role == "pool"]
            chosen = build_budget.next_start(pool, [items[number].charge for number in waiting_pool], budget, reading, [],
                                             alone=any(run.alone for run in running),
                                             waited=now - items[waiting_pool[0]].arrival)
            if chosen is None:
                return
            alone = chosen == 0 and build_budget.runs_alone(min(items[waiting_pool[0]].charge, budget), pool, reading)
            start(waiting_pool.pop(chosen), alone)

    while True:
        coming = ([items[order[cursor]].arrival] if cursor < len(order) else []) + [run.end for run in running]
        if coming:
            now = max(now, min(coming))
        elif waiting_pool:
            outcome.forced += 1  # nothing can change: it starts without the room it needs
            start(waiting_pool.pop(0))
        else:
            return outcome
        running[:] = [run for run in running if run.end > now]
        while cursor < len(order) and items[order[cursor]].arrival <= now:
            number = order[cursor]
            cursor += 1
            role = items[number].role
            if role == "occupant":
                outcome.waits.setdefault(number, 0.0)
                running.append(Running(now + items[number].hold, items[number].peak, 0, role))
            else:
                (waiting_ci if role == "ci" else waiting_pool).append(number)
        admit()
        free = headroom - sum(run.peak for run in running)
        if outcome.lowest is None or free < outcome.lowest:
            outcome.lowest, outcome.lowest_at = free, now


def _gib(value: float) -> str:
    return f"{value / GIB:.1f} GiB"


def _stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _longest(numbers: Sequence[int], outcome: Outcome) -> str:
    return f"longest wait: {max((outcome.waits[number] for number in numbers), default=0.0):.1f} s"


def _waits(numbers: Sequence[int], outcome: Outcome) -> str:
    over = sum(outcome.waits[number] > LONG_WAIT_SECONDS for number in numbers)
    return f"waits over {LONG_WAIT_SECONDS} s: {over}, {_longest(numbers, outcome)}"


def replay(pairs: Sequence[tuple[dict, bool]], day: datetime, headroom_gib: float, floor_gib: float, budget_gib: float,
           verify_slots: int) -> tuple[list[str], bool]:
    """The table of the replay of `day` over `pairs` (`verify_history.read_unnamed`), and whether the floor held."""
    start = day.timestamp()
    end = start + DAY_SECONDS
    unnamed = {id(record) for record, no_account in pairs if no_account}
    records = [record for record, _ in pairs if start - WINDOW_MARGIN_SECONDS < build_budget.record_end(record) <= end]
    chosen = [record for record in records if record["lane"] in ("long", verify_history.BUILD_LANE) and _ended(record, start, end)]
    killed = [record for record in chosen if record["exit"] == KILLED_EXIT]
    occupants = [record for record in killed if record["held_seconds"] is not None]
    replayed = [record for record in chosen if record["exit"] != KILLED_EXIT]
    ci_peak = build_budget.ci_held_peak(records, start, end)
    budget = max(build_budget.MIN_CHARGE_BYTES, round(budget_gib * GIB) - ci_peak)
    imputed = build_budget.peakless_peaks(records, end)
    tables: dict[float, dict[str, int]] = {}
    items = []
    held_slot = {id(record) for record in occupants}
    for record in occupants + replayed:
        arrival = build_budget.record_start(record)
        if arrival not in tables:
            tables[arrival] = build_budget.charges(records, arrival)
        charge = tables[arrival].get(record["kind"], build_budget.unmeasured_charge(record["kind"]))
        role = "occupant" if id(record) in held_slot else "ci" if record["ci"] else "pool"
        items.append(Item(record, arrival, _hold(record), _peak(record, imputed, charge), charge, role))
    outcome = simulate(items, budget, round(headroom_gib * GIB), round(floor_gib * GIB), verify_slots)
    requests = [number for number, item in enumerate(items) if item.role != "occupant" and item.record["lane"] == "long"]
    builds = [number for number, item in enumerate(items) if item.role != "occupant" and item.record["lane"] != "long"]
    cis = [number for number, item in enumerate(items) if item.role == "ci"]
    peakless = Counter(record["kind"] for record in occupants + replayed
                       if build_budget.is_peakless(record) and not record.get("tree_peak_outer"))
    failed = sum(1 for record in occupants + replayed if record.get("tree_peak_bytes") is None and not record.get("tree_peak_outer")
                 and record["held_seconds"] is not None and not build_budget.is_peakless(record))
    lowest = headroom_gib * GIB if outcome.lowest is None else outcome.lowest
    table = [
        f"budget-replay: {day:%Y-%m-%d} UTC, headroom {_gib(headroom_gib * GIB)}",
        SELECTION_LINE.format(day=f"{day:%Y-%m-%d}"),
        f"requests: {len(requests)} ({_waits(requests, outcome)})",
        f"build-slot lines: {len(builds)} ({_waits(builds, outcome)})",
        f"started the day before: {sum(1 for record in chosen if build_budget.record_start(record) < start)}",
        f"killed holders: {len(occupants)} (replayed as occupants)",
        f"killed waiters: {len(killed) - len(occupants)} (counted only)",
        f"CI lines: {len(cis)} (admitted by the verify_slots count of {verify_slots}, "
        f"{_longest(cis, outcome)})",
        f"lowest free memory: {_gib(lowest)} (floor {_gib(floor_gib * GIB)})",
        *([f"lowest free memory reached at {_stamp(outcome.lowest_at)}"] if outcome.lowest_at is not None else []),
        f"CI held peak: {_gib(ci_peak)}; effective budget: {_gib(budget)} (declared {_gib(budget_gib * GIB)})",
        f"started without room: {outcome.forced}",
        f"lines with no account: {sum(1 for record in chosen if id(record) in unnamed)}",
        f"peakless lines under {verify_tree.TREE_FIRST_SECONDS:g} s: {sum(peakless.values())}",
        *[f"  {kind}: {count} at {_gib(imputed.get(kind, build_budget.MIN_CHARGE_BYTES))}" for kind, count in sorted(peakless.items())],
        f"peakless lines of {verify_tree.TREE_FIRST_SECONDS:g} s or more, modelled at the kind's charge: {failed}",
        f"ownerless held peak (for information): "
        f"{_gib(_held_peak([record for record in chosen if record.get('owner') is None], start, end))}",
    ]
    return table, lowest >= floor_gib * GIB


def _day(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD day: {text!r}") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="budget-replay", description="Replay one UTC day of slot history through the host memory budget.")
    parser.add_argument("history", type=Path, help="the verify slot directory's history.jsonl")
    parser.add_argument("--day", type=_day, required=True, metavar="YYYY-MM-DD", help="the UTC day to replay")
    parser.add_argument("--headroom-gib", type=float, default=DEFAULT_HEADROOM_GIB, help="memory available before anything runs (43 for 10 Dec)")
    parser.add_argument("--floor-gib", type=float, default=DEFAULT_FLOOR_GIB, help="the memory floor the watcher enforces")
    parser.add_argument("--budget-gib", type=float, default=DEFAULT_BUDGET_GIB, help="the declared memory_budget_gib")
    parser.add_argument("--verify-slots", type=int, default=DEFAULT_VERIFY_SLOTS, help="the declared verify_slots, the count CI is admitted by")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.verify_slots < 1 or min(args.headroom_gib, args.floor_gib, args.budget_gib) <= 0:
        parser.error("--verify-slots, --headroom-gib, --floor-gib and --budget-gib must be positive")
    if not args.history.is_file():
        parser.error(f"{args.history} is not a history file")
    try:
        pairs = verify_history.read_unnamed(args.history)
    except OSError as error:
        print(f"budget-replay: cannot read {args.history}: {error}", file=sys.stderr)
        return USAGE_EXIT
    table, held = replay(pairs, args.day, args.headroom_gib, args.floor_gib, args.budget_gib, args.verify_slots)
    print("\n".join(table))
    if not held:
        print("budget-replay: refused: the lowest free memory is under the floor", file=sys.stderr)
        return REFUSED_EXIT
    return 0


if __name__ == "__main__":
    sys.exit(main())
