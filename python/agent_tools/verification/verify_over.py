"""The runs a check over the next N runs of a workflow is judged on (#2277).

A check with an `over` member (`{runs, workflow, branch?}`) is not judged by the runs' own conclusions: the
runner counts the runs of the workflow created strictly after the anchor (the hold's time, or the time of the answer
of a Run it again) and hands the first N of them to the check's verification command or committed script, whose
exit judges them. The runs are ordered by their creation time and then by id, whatever the order of the forge's
listing, and a run created exactly at the anchor is not counted. The window is complete when N such runs exist and
every one of them has finished (`status` is `completed`); until then the check waits.

`count` returns the `Count` of one window: `needed` runs, their `summary` items when the window is complete (else
None) and one line that tells the owner what was counted. A complete window reads `Counted N runs of W on B after
S: K succeeded, M did not, longest L s.` (`on B` only when a branch is declared, `L` the longest run in whole seconds
or `unknown`), an incomplete one `Counted D of N runs of W on B after S; waiting for the rest.` with `D` the finished
runs among the first N created. A summary holds exactly `id`, `created_at`, `conclusion`, `head_sha` and `seconds`.

This module reads only the forge's run listing, through `verify_facts.workflow_runs`: no sprint, session or engine
state, and a truncated listing is refused there, never counted low.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from agent_tools.verification import verify_block, verify_facts


@dataclass(frozen=True)
class Count:
    needed: int
    runs: list[dict] | None
    line: str


def _time(value: object) -> datetime | None:
    try:
        return verify_block.parse_time(value)
    except ValueError:
        return None


def summary(item: Mapping) -> dict:
    """The five facts of one run the judge reads; `seconds` is None when either time is missing or unusable."""
    started, ended = _time(item.get("run_started_at")), _time(item.get("updated_at"))
    seconds = int((ended - started).total_seconds()) if started is not None and ended is not None else None
    return {"id": item.get("id"), "created_at": item.get("created_at"), "conclusion": item.get("conclusion"),
            "head_sha": item.get("head_sha"), "seconds": seconds}


def count(ctx: verify_facts.Context, over: Mapping, since: str) -> Count:
    """The first `over["runs"]` runs of the workflow created strictly after `since`, and whether they have finished."""
    needed, workflow, branch = over["runs"], over["workflow"], over.get("branch")
    floor = verify_block.parse_time(since)
    dated = []
    for item in verify_facts.workflow_runs(ctx, workflow, branch, since):
        created = _time(item.get("created_at"))
        if created is not None and created > floor:
            ident = item.get("id")
            dated.append((created, ident if isinstance(ident, int) and not isinstance(ident, bool) else 0, item))
    dated.sort(key=lambda entry: entry[:2])
    first = [item for _, _, item in dated[:needed]]
    where = f"{workflow}{' on ' + branch if branch else ''} after {since}"
    done = sum(1 for item in first if item.get("status") == "completed")
    if len(first) < needed or done < needed:
        return Count(needed, None, f"Counted {done} of {needed} runs of {where}; waiting for the rest.")
    runs = [summary(item) for item in first]
    ok = sum(1 for run in runs if run["conclusion"] == "success")
    lengths = [run["seconds"] for run in runs if run["seconds"] is not None]
    longest = max(lengths) if lengths else "unknown"
    return Count(needed, runs, f"Counted {needed} runs of {where}: {ok} succeeded, {needed - ok} did not, "
                               f"longest {longest} s.")
