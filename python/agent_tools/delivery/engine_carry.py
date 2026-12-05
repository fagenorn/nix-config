"""Carrying a stopped child run: a continue from a stop reached through a call goes on in that call's child run.

A root run stopped through a `call` step (the `build` or `direct-lane` call of `default`) rebuilds that call's child run
on a continue (the call visit that follows a stop has no named child, `engine_resume.named_children`); when the child
stopped at a stop that declares `again` (the fix steps of a direct fix), that repeats every step before the fix. A
continue instead carries the child (issue 2248):

- The child's stop records the repository `head` of the worktree its last `again` step ran in (`stop_head`, the stop's
  `head` member). The root's continue writes `carry {step, child, seen}` (`seen`: the child ledger's event count) on its
  `run_continued` (`carried_child`) only when the root's last decisive event is the stop reached through a call step with
  no `each` whose latest visit named one child, that child ended at a stop declaring `again` and the head is unchanged.
- The re-arrived call visit adopts that child (`carried`) instead of creating one, unless the head moved since
  (`resting`): the shell continues the child run, whose walk re-enters the `again` arrival (`engine_core.again`; a stale
  `read` that answers as before is passed over, one that answers otherwise rewinds to the earliest stale step), and only
  then appends the `call` event naming it. `carried` reads the latest `run_continued` with a `carry`, past a later one
  without it (a killed engine's retry), and ends at the first `stop_reached` or `call` of the step that follows it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_resume


def stop_head(run_dir: Path, procedure: Mapping, stop_name: str,
              head_of: Callable[[str], str | None]) -> str | None:
    """The head `head_of` reads in the worktree the last `again` step of the run ran in (the `cwd` of its last
    `process_started` of a step the stop `stop_name` declares `again`); None for a stop that declares no `again`, a run
    with no such step process or a head that cannot be read."""
    again = procedure["stops"].get(stop_name, {}).get("again", ())
    cwd = next((e["cwd"] for e in reversed(engine_ledger.replay(run_dir / "events.jsonl"))
                if e["event"] == "process_started" and e["step"] in again and e.get("cwd")), None)
    return None if cwd is None else head_of(cwd)


def _single_child(ledger: Sequence[Mapping], step: str) -> str | None:
    """The one child the latest visit of the call step `step` named, else None."""
    visit = max((e["visit"] for e in ledger if e["event"] == "step_entered" and e["step"] == step), default=None)
    calls = [e["child"] for e in ledger if e["event"] == "call" and e["step"] == step and e["visit"] == visit]
    return calls[0] if len(calls) == 1 else None


def resting(name: str, head_of: Callable[[str], str | None]) -> int | None:
    """The event count of the child run `name` when its last `stop_reached` declares `again` and the head it recorded is
    still that of the `again` worktree, else None."""
    child_dir = engine_ledger.runs_root() / name
    try:
        document = json.loads((child_dir / "procedure" / f"{engine_ledger.read_run(child_dir)['procedure']}.json")
                              .read_text(encoding="utf-8"))
        events = engine_ledger.replay(child_dir / "events.jsonl")
        last = next(e for e in reversed(events) if e["event"] == "stop_reached")
        moved = last.get("head") is None or stop_head(child_dir, document, last["stop"], head_of) != last["head"]
    except (OSError, ValueError, KeyError, StopIteration, engine_ledger.LedgerError):
        return None
    return None if moved else len(events)


def carried_child(run_dir: Path, ledger: Sequence[Mapping], procedure: Mapping,
                  head_of: Callable[[str], str | None]) -> dict | None:
    """`{"step", "child", "seen"}` when a continue of the root run `run_dir` may carry its stopped child, else None."""
    last = engine_ledger.last_decisive(ledger)
    if last is None or last["event"] != "stop_reached":
        return None
    step = next((s for s in procedure["steps"] if s["id"] == last["step"]), None)
    if step is None or step["kind"] != "call" or step.get("each") is not None:
        return None
    if (name := _single_child(ledger, step["id"])) is None:
        return None
    try:
        child_dir = engine_ledger.runs_root() / name
        stop = engine_resume.ended(child_dir)
        wrong = engine_ledger.read_run(child_dir)["procedure"] != step["procedure"] or stop in (None, engine_resume.DONE)
    except (OSError, ValueError, KeyError, engine_ledger.LedgerError):
        return None
    seen = None if wrong else resting(name, head_of)
    return None if seen is None else {"step": step["id"], "child": name, "seen": seen}


def carried(ledger: Sequence[Mapping], step: str) -> str | None:
    """The child run the latest carrying `run_continued` of `ledger` names for the call step `step`, while neither a
    `stop_reached` nor a `call` event of that step follows it; a later continue without `carry` does not cancel it."""
    index = next((i for i in range(len(ledger) - 1, -1, -1)
                  if ledger[i]["event"] == "run_continued" and "carry" in ledger[i]), None)
    if index is None or ledger[index]["carry"]["step"] != step:
        return None
    if any(e["event"] in ("stop_reached", "call") and e.get("step") == step for e in ledger[index + 1:]):
        return None
    return ledger[index]["carry"]["child"]
