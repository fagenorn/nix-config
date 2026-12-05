"""The `engine-applies-in-bound` check: the first engine delivery after activation stored an answer of its
setup `applies` step inside the role's wall-clock bound.

`engine-applies-in-bound --since SHA --within SECONDS [--runs-root DIR] [--log PATH] [--repo-root DIR]`
(`engine_applies_check.check`) is met when the first engine delivery after activation stored an `applies` or
`no-longer-applies` result of its `applies` step whose `wall_seconds` is at most `--within` (a positive number,
the bound of the step's role, given as data because a verification module imports nothing from delivery). The
anchor is found as `console-manager-merge` finds it (the earliest ok `activation.finished` whose commit has
`--since` as an ancestor); with none the check is `not_yet` (75). The candidates are the runs under `--runs-root`
(default the engine's runs root) whose `run.json` has procedure `deliver` or `default`, no `parent` and a
`started` at or after the anchor's whole second, by `(started, id)`: a root started before the anchor ran the
procedure copy it was started with, so it never counts, even when it stores its result after the anchor. A root
started in the anchor's own second cannot be ordered against the activation (a run's start is kept to the second),
so when it is the first candidate the check is `unresolved` (75), never a verdict. The
first candidate is judged and no later candidate stands in for it, whatever order they finish in. Its setup child
is the first run whose `parent` is the root and whose procedure is `setup`; the child's events (the root's, with
no child) are read as the ledger reads them, and the first `result_stored` event of step `applies` decides:
`applies` or `no-longer-applies` within the bound is met (0), the same outcomes past it are `over_bound` (1),
any other outcome (`out-of-bounds`, `no-reply`) is `not_answered` (1). With no such result, a delivery that ended
before `applies` is skipped, the next candidate being judged. The engine ends a root run, never its child, and
its open-run rule reads the root's ledger, so the end is read there (the root's own events, with no child): it
ended when the root holds a `run_done`, or its last `stop_reached` is `superseded` and no `run_continued` or
`run_reloaded` follows it; a `run_done` or stop in the child alone ends nothing. A delivery stopped by any other stop (`quota-wait`, `tool-denied`,
`stopped-by-request`, a `setup` stop awaiting an answer) stays open, as does any other without such an end: it
is `pending` (75), whatever a later delivery holds. No candidate is `not_yet` (75). The report is
`{"met", "verdict", "anchor", "run", "child", "outcome", "wall_seconds"}`. A runs root that cannot be listed, a
run named at or after the anchor's second that does not read as a run, or an event line the ledger refuses in
a judged delivery is exit 2 (`runs_unreadable`, `run_unreadable`), never a verdict, even when a later candidate
has answered.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from agent_tools.project_contract import agent_platform
from agent_tools.verification import engine_run_evidence, verify_checks

ANSWERS = ("applies", "no-longer-applies")
RESUMES = ("run_continued", "run_reloaded")
SUPERSEDED = "superseded"  # the stop the engine records when a newer delivery replaces the run


def _report(anchor: datetime | None, **members) -> dict:
    return {"met": False, "verdict": "not_yet", "anchor": None if anchor is None else verify_checks._stamp(anchor),
            "run": None, "child": None, "outcome": None, "wall_seconds": None, **members}


def _events(run_dir: Path) -> list[dict]:
    """Every event of a run as the ledger validates it; a line it refuses is an `EvidenceError`."""
    try:
        return [engine_run_evidence.event(line) for line in engine_run_evidence.lines(run_dir)]
    except ValueError as error:
        raise engine_run_evidence.EvidenceError("run_unreadable", f"{run_dir.name}: {error}") from error


def _ended(events: list[dict]) -> bool:
    """Whether a run's events end it, as the engine's open-run rule does (`engine_runs.open_runs`): a `run_done`,
    or a last `stop_reached` named `superseded` that no `run_continued` or `run_reloaded` follows. Any other stop
    (a retry-need `quota-wait` or `stopped-by-request`, an owner-decision `tool-denied` or `setup`) leaves the run
    open for an answer or a continue to rewind into a new visit."""
    done = stopped = False
    for event in events:
        if event["event"] == "run_done":
            done = True
        elif event["event"] == "stop_reached":
            stopped = event["stop"] == SUPERSEDED
        elif event["event"] in RESUMES:
            stopped = False
    return done or stopped


def verdict(runs_root: Path, anchor: datetime, within: float) -> tuple[int, dict]:
    """The first delivery from `anchor` on that reached its `applies` step, judged against `within` seconds."""
    whole_second = anchor.replace(microsecond=0)  # the ledger keeps a run's start to the second
    runs = engine_run_evidence.runs(runs_root, whole_second)
    report = _report(anchor)
    for started, run_id, run_dir, document in runs:
        if (document.get("procedure") not in verify_checks.DIRECT_ENTRIES or "parent" in document
                or started < whole_second):
            continue
        if started == whole_second:  # no evidence orders it against the activation inside that second
            return 75, {**_report(anchor, run=run_id), "verdict": "unresolved"}
        child = next((run for run in runs if run[3].get("parent") == run_id and run[3].get("procedure") == "setup"),
                     None)
        events = _events(child[2] if child else run_dir)
        report = _report(anchor, run=run_id, child=child[1] if child else None)
        result = next((event for event in events
                       if event["event"] == "result_stored" and event["step"] == "applies"), None)
        if result is not None:
            outcome, wall = result.get("outcome"), result["wall_seconds"]
            report.update(outcome=outcome, wall_seconds=wall)
            if outcome not in ANSWERS:
                return 1, {**report, "verdict": "not_answered"}
            if wall > within:
                return 1, {**report, "verdict": "over_bound"}
            return 0, {**report, "met": True, "verdict": "met"}
        # the engine ends a root, never its child: `run_done` and the supersede stop live in the root's ledger
        if _ended(_events(run_dir) if child else events):
            continue  # ended before `applies`: the next delivery is judged
        return 75, {**report, "verdict": "pending"}
    return 75, _report(anchor)


def check(since: str, *, within: float, runs_root: Path | None = None, log: Path | None = None,
          repo_root: Path = Path(".")) -> tuple[int, dict]:
    """The first engine delivery after activation of `since` stored an `applies` answer within `within` seconds."""
    store = log if log is not None else agent_platform.state_root() / "console" / "events.sqlite3"
    anchor = verify_checks._manager_merge_anchor(verify_checks._log_rows(store, ("activation.finished",)),
                                                 since, repo_root)
    if anchor is None:
        return 75, _report(None)
    return verdict(runs_root if runs_root is not None else agent_platform.engine_runs_root(), anchor, within)


def _seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive number of seconds") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return seconds


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="engine-applies-in-bound")
    parser.add_argument("--since", type=verify_checks._merge_sha, required=True)
    parser.add_argument("--within", type=_seconds, required=True)
    parser.add_argument("--runs-root", type=Path)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    try:
        code, report = check(args.since, within=args.within, runs_root=args.runs_root, log=args.log,
                             repo_root=args.repo_root)
    except (verify_checks.ToolError, verify_checks.GitError, engine_run_evidence.EvidenceError) as error:
        print(f"verify-checks: {getattr(error, 'kind', 'git_error')}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
