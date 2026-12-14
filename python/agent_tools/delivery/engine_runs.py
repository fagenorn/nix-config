"""What the engine shell reads of a run's directory and an issue's runs, apart from walking them.

`Refused` is the shell's refusal (it re-exports it). `load` is the strict JSON object loader for every file the engine reads back (a duplicate key or a
non-finite literal is refused, as is a document that is not an object). `open_runs` keeps the runs
that are neither done nor superseded, and `unreadable_format` tells whether a run's procedure copy is
in a format the engine does not read. `moved` tells whether a run's issue has been closed or edited since the
run read it (`landed` is its part; `release_claim` ends the claim of every run it replaced, whatever replaced it, `park_claim` marks the claim of a
root run that stopped for the owner's decision, `release_merged` ends that of one that ended at `merged-already`, `family` lists the
runs whose processes the replacement ends): the run's first event is the `issue_read` its
creation recorded, `moved` compares it with the issue now, and a run that has entered the step a `pinned` stop
of its own copy re-enters is never moved. This module does not import the shell."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.delivery import engine_commands, engine_guard, engine_housekeeping, engine_ledger, procedure_terms


class Refused(Exception):
    """The procedure or the project cannot be run; nothing was created."""


def load(path: Path) -> dict:
    document = json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=reject_duplicate_keys,
                          parse_constant=reject_nonfinite_literal)
    if not isinstance(document, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return document


def open_runs(runs: list[Path]) -> list[Path]:
    open_runs = []
    for existing in runs:
        state = engine_ledger.fold(engine_ledger.read_run(existing),
                                   engine_ledger.replay(existing / "events.jsonl"),
                                   engine_ledger.process_alive)
        if not state.done and (state.stop or {}).get("name") != procedure_terms.SUPERSEDED:
            open_runs.append(existing)
    return open_runs


def unreadable_format(run_dir: Path) -> bool:
    """Whether the run's procedure copy is in a format the engine does not read; a copy that does
    not parse is not (it is refused later, by `_validate`)."""
    try:
        name = engine_ledger.read_run(run_dir)["procedure"]
        document = load(run_dir / "procedure" / f"{name}.json")
    except (ValueError, OSError, KeyError, engine_ledger.LedgerError):
        return False
    return not procedure_terms.readable_format(document.get("format"))


def landed(run_dir: Path) -> bool:
    """Whether the run has entered a step that a `pinned` stop of its own procedure copy re-enters, which is
    its landing or its closing; a copy or ledger that cannot be read counts as landed."""
    try:
        name = engine_ledger.read_run(run_dir)["procedure"]
        stops = load(run_dir / "procedure" / f"{name}.json").get("stops", {})
        pinned = {stop["reenter"] for stop in stops.values() if stop.get("pinned")}
        ledger = engine_ledger.replay(run_dir / "events.jsonl")
    except (ValueError, OSError, KeyError, AttributeError, engine_ledger.LedgerError):
        return True
    return any(e["event"] == "step_entered" and e["step"] in pinned for e in ledger)


def moved(run_dir: Path, reading: engine_housekeeping.IssueReading | None, tracker: str | None = None) -> bool:
    """Whether the run's issue has been closed or edited since the run read it: `reading` is the issue now,
    the run's first event after its `run_started` is the `issue_read` it recorded, and the two differ. A run that has
    entered its landing is never moved (its own merge closes the issue and its close step closes it), and a run
    with no such event, or an issue that could not be read, is not moved. Neither is a run that recorded
    another tracker than `tracker` (the one `reading` was read in): its issue is not the one read."""
    if reading is None:
        return False
    try:
        ledger = engine_ledger.replay(run_dir / "events.jsonl")
        if tracker is not None and engine_ledger.read_run(run_dir).get("tracker", tracker) != tracker:
            return False
    except (OSError, engine_ledger.LedgerError):
        return False
    ledger = [e for e in ledger if e["event"] != "run_started"]  # the trial record comes first (`engine_trials`)
    if not ledger or ledger[0]["event"] != "issue_read" or landed(run_dir):
        return False
    return (reading.state, reading.digest) != (ledger[0]["state"], ledger[0]["digest"])


def read_issue(make: Callable[[], Callable[[int], engine_housekeeping.IssueReading]],
               issue: int) -> engine_housekeeping.IssueReading | None:
    """The issue as `make()`'s reader reads it, `None` when the reader cannot be made or the read fails."""
    try:
        return make()(issue)
    except (engine_housekeeping.TrackerError, engine_housekeeping.IssueUnreadable, OSError, KeyError):
        return None


def replacement(open_runs: list[Path], reading: engine_housekeeping.IssueReading | None,
                tracker: str | None = None) -> Path | None:
    """The open run a call replaces: the run when its copy is in a format the engine does not read or when
    `moved` (in `tracker`), else `None`. The claim of every run it returns is ended."""
    if not open_runs:
        return None
    gone = moved(open_runs[0], reading, tracker)
    return open_runs[0] if gone or unreadable_format(open_runs[0]) else None


def release_claim(table: engine_commands.CommandTable, guard: engine_guard.Hook, replaced: Path,
                  repo: str | None, issue: int) -> None:
    """End the claim the replaced run may hold (it was replaced for a moved issue or an unreadable copy alike), so that the new run, whose holder names its
    own run (the ledger readers find a delivery's runs by it), acquires the claim afresh. The answer must be
    `released` or `not_held` (a claim already ended, or held by another holder, is left alone); any other answer
    is a `Refused`, which the caller raises before it writes anything, so the next deliver retries the release."""
    try:
        holder = engine_ledger.read_run(replaced)["inputs"].get("holder")
    except (OSError, KeyError, AttributeError, engine_ledger.LedgerError):
        return
    if repo and isinstance(holder, str) and holder:
        ran = engine_commands.run(table, "forge-claim", "release",
                                  [("run.repo", repo), ("run.issue", issue), ("run.holder", holder)],
                                  guard=guard, on_start=lambda pid: None, timeout=table.wall_seconds("forge-claim"))
        if ran.outcome not in ("released", "not_held"):
            raise Refused(f"the claim of {replaced.name} could not be ended ({ran.outcome}); nothing was written, "
                          f"so the next deliver tries again")


def release_merged(table: engine_commands.CommandTable, guard: engine_guard.Hook, run_dir: Path,
                   repo: str | None, issue: int) -> None:
    """End the claim of the root run `run_dir` that ended at `merged-already` (no close-out follows); a failed release is logged, never raised."""
    try:
        release_claim(table, guard, run_dir, repo, issue)
    except (Refused, OSError, engine_commands.UnknownCommand) as error:
        sys.stderr.write(f"engine: the claim of {run_dir.name} was not released at merged-already ({error})\n")


def park_claim(table: engine_commands.CommandTable, guard: engine_guard.Hook, run_dir: Path,
               repo: str | None, issue: int, stop: str) -> None:
    """Mark the claim of the root run `run_dir`, which stopped at `stop` for the owner's decision, as `stopped=<stop>`
    (`forge-claim park`). The run's own renew on a continue clears the mark. A park that fails is logged on stderr and
    never raises: the stop stands."""
    try:
        holder = engine_ledger.read_run(run_dir)["inputs"].get("holder")
        if not (repo and isinstance(holder, str) and holder):
            return
        ran = engine_commands.run(table, "forge-claim", "park",
                                  [("run.repo", repo), ("run.issue", issue), ("run.holder", holder),
                                   ("run.stop", stop)],
                                  guard=guard, on_start=lambda pid: None, timeout=table.wall_seconds("forge-claim"))
        if ran.outcome != "parked":
            sys.stderr.write(f"engine: the claim of {run_dir.name} was not parked at {stop} ({ran.outcome})\n")
    except (OSError, KeyError, AttributeError, engine_ledger.LedgerError, engine_commands.UnknownCommand) as error:
        sys.stderr.write(f"engine: the claim of {run_dir.name} was not parked at {stop} ({error})\n")


def family(run_dir: Path) -> list[Path]:
    """`run_dir` and every child run its `call` events name, at any depth, the run itself first."""
    found, queue = [], [Path(run_dir)]
    while queue:
        one = queue.pop(0)
        if one in found:
            continue
        found.append(one)
        queue += [engine_ledger.runs_root() / e["child"]
                  for e in engine_ledger.replay(one / "events.jsonl") if e["event"] == "call"]
    return found
