"""`owner_stops`: the owner decisions the engine's run records hold, counted once each; nothing here writes.

    python -m agent_tools.delivery.owner_stops --since 2026-12-01 --until 2026-12-08 [--runs <runs root>]

When a call step's child run stops for the owner, the parent run records a `stop_reached` of its own for the same
stop, so counting the stop events counts that decision twice (issue 2529). A stop is an owner decision when its
`need` is `owner-decision`, and it is counted once unless it is an echo, which is not counted:

- a stop carrying `echoes` (the child run id the engine names since issue 2529) is an echo when that child run holds
  an owner-decision stop of its own;
- a stop with no `echoes`, written before that member, is an echo when the `transition_taken` just before it left
  the stop's step with an outcome other than `exhausted` and a child run of a `call` of that very visit holds an
  owner-decision stop of its own: the parent stop is paired with the child stop of the visit it left. An `exhausted`
  entry runs no call, so its stop is the run's own, whatever an earlier visit called. A child run deleted since cannot
  be paired, so its parent's stop counts.

Each run of the runs root is read, root and child alike, so a stop a run reaches alone counts once and a stop through
two levels of calls counts once. `--since` and `--until` are dates, both days included, compared with the date of
the stop's `at`. The output is one JSON line: `events` (every owner-decision stop in the window, by stop name),
`decisions` (the same without the echoes) and `unreadable` (the runs the ledger refused, which count nothing).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from agent_tools.delivery import engine_ledger

COMMAND = "owner-stops"
OWNER = "owner-decision"
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


@dataclass
class Count:
    events: dict[str, int] = field(default_factory=dict)
    decisions: dict[str, int] = field(default_factory=dict)
    unreadable: list[str] = field(default_factory=list)


def _owner_stops(events: Sequence[Mapping]) -> list[Mapping]:
    return [e for e in events if e["event"] == "stop_reached" and e["need"] == OWNER]


def _echo(events: Sequence[Mapping], index: int, runs: Mapping[str, Sequence[Mapping]]) -> bool:
    """Whether the stop at `events[index]` repeats the owner-decision stop of a child run: the child run it names, or
    (an old record, or a stop of the run's own) the child runs of the call visit the stop left, which the
    `transition_taken` just before it names; an `exhausted` transition runs no call, so its stop is the run's own."""
    stop = events[index]
    if "echoes" in stop:
        children = [stop["echoes"]]
    else:
        taken = next((e for e in reversed(events[:index]) if e["event"] == "transition_taken"), None)
        if taken is None or taken["step"] != stop["step"] or taken["outcome"] == "exhausted":
            return False
        children = [e["child"] for e in events[:index]
                    if e["event"] == "call" and (e["step"], e["visit"]) == (taken["step"], taken["visit"])]
    return any(_owner_stops(runs.get(child, ())) for child in children)


def count(runs_root: Path, since: str, until: str) -> Count:
    """The owner-decision stops of the runs under `runs_root` dated `since` to `until`, with and without echoes."""
    counted, runs = Count(), {}
    names = sorted(entry.name for entry in Path(runs_root).iterdir()
                   if entry.is_dir() and engine_ledger.RUN_ID_RE.fullmatch(entry.name)) if Path(runs_root).is_dir() else []
    for name in names:
        try:
            runs[name] = engine_ledger.replay(Path(runs_root) / name / "events.jsonl")
        except engine_ledger.LedgerError:
            counted.unreadable.append(name)
    for events in runs.values():
        for index, event in enumerate(events):
            if event["event"] != "stop_reached" or event["need"] != OWNER or not since <= event["at"][:10] <= until:
                continue
            counted.events[event["stop"]] = counted.events.get(event["stop"], 0) + 1
            if not _echo(events, index, runs):
                counted.decisions[event["stop"]] = counted.decisions.get(event["stop"], 0) + 1
    return counted


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog=COMMAND, description="Count owner decisions once from the engine's run records.")
    top.add_argument("--runs", type=Path, help="the engine's runs root (default: the host's)")
    top.add_argument("--since", required=True, help="first day counted, YYYY-MM-DD")
    top.add_argument("--until", required=True, help="last day counted, YYYY-MM-DD")
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if not (DATE_RE.fullmatch(args.since) and DATE_RE.fullmatch(args.until)):
        print(f"{COMMAND}: --since and --until are dates, YYYY-MM-DD", file=sys.stderr)
        return 2
    if args.since > args.until:
        print(f"{COMMAND}: --since is after --until", file=sys.stderr)
        return 2
    counted = count(args.runs or engine_ledger.runs_root(), args.since, args.until)
    print(json.dumps({"events": counted.events, "decisions": counted.decisions, "unreadable": counted.unreadable},
                     sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
