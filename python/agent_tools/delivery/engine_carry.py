"""Carrying a stopped child run: a continue from a stop reached through a call goes on in that call's child run.

A root run stopped at a stop reached through a `call` step (the `build` or `direct-lane` call of `default`) rebuilds
that call's child run on a continue: the call visit that follows a stop has no named child (`engine_resume.named_children`).
When the child stopped at a stop that declares `again` (the fix steps of a direct fix), the rebuild repeats every step
before the fix for nothing. A continue instead carries the child (issue 2248):

- The child's stop records the repository `head` of the worktree its last `again` step ran in (`stop_head`, the stop's
  `head` member). The root's continue writes `carry {step, child}` on its `run_continued` (`carried_child`) only when the
  root's last decisive event is the stop reached through a call step with no `each` whose latest visit named exactly one
  child, that child ended at a stop of its own procedure declaring `again` and the head of that worktree is still the one
  recorded. A moved branch, a stop without `again` and a stop with no recorded head carry nothing: the rebuild is as before.
- The re-arrived call visit adopts that child (`carried`) instead of creating one: the shell continues the child run, so
  its walk re-enters the `again` arrival (`engine_core.again`; a stale `read` that answers as before is passed over, one
  that answers otherwise rewinds the child to the earliest stale step), and only then appends the `call` event naming it.
- `carried` reads the latest `run_continued` that has a `carry`, past a later one without it: after a kill between the
  carrying continue and the `call` event, the re-continue writes a `run_continued` without `carry` and adopts the same
  child. It ends at the first `stop_reached` or `call` of the step that follows the carry.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_resume


def _cwd(run_dir: Path, procedure: Mapping, stop_name: str) -> str | None:
    """The `cwd` of the last `process_started` of the run whose step the stop `stop_name` declares `again`."""
    again = procedure["stops"].get(stop_name, {}).get("again")
    if not again:
        return None
    for event in reversed(engine_ledger.replay(run_dir / "events.jsonl")):
        if event["event"] == "process_started" and event["step"] in again and event.get("cwd"):
            return event["cwd"]
    return None


def stop_head(run_dir: Path, procedure: Mapping, stop_name: str,
              head_of: Callable[[str], str | None]) -> str | None:
    """The head `head_of` reads in the worktree the last `again` step of the run ran in; None for a stop that declares
    no `again`, a run with no such step process or a head that cannot be read."""
    cwd = _cwd(run_dir, procedure, stop_name)
    return None if cwd is None else head_of(cwd)


def _single_child(ledger: Sequence[Mapping], step: str) -> str | None:
    """The one child the latest visit of the call step `step` named, else None."""
    entered = [e["visit"] for e in ledger if e["event"] == "step_entered" and e["step"] == step]
    if not entered:
        return None
    calls = [e["child"] for e in ledger if e["event"] == "call" and e["step"] == step and e["visit"] == entered[-1]]
    return calls[0] if len(calls) == 1 else None


def carried_child(run_dir: Path, ledger: Sequence[Mapping], procedure: Mapping,
                  head_of: Callable[[str], str | None]) -> dict | None:
    """`{"step", "child"}` when a continue of the root run `run_dir` may carry its stopped child, else None."""
    last = engine_ledger.last_decisive(ledger)
    if last is None or last["event"] != "stop_reached":
        return None
    step = next((s for s in procedure["steps"] if s["id"] == last["step"]), None)
    if step is None or step["kind"] != "call" or step.get("each") is not None:
        return None
    name = _single_child(ledger, step["id"])
    if name is None:
        return None
    child_dir = engine_ledger.runs_root() / name
    try:
        run = engine_ledger.read_run(child_dir)
        stop = engine_resume.ended(child_dir)
        if run["procedure"] != step["procedure"] or stop is None or stop == engine_resume.DONE:
            return None
        document = json.loads((child_dir / "procedure" / f"{run['procedure']}.json").read_text(encoding="utf-8"))
        if not document["stops"].get(stop, {}).get("again"):
            return None
        recorded = next((e.get("head") for e in reversed(engine_ledger.replay(child_dir / "events.jsonl"))
                         if e["event"] == "stop_reached"), None)
        if recorded is None or stop_head(child_dir, document, stop, head_of) != recorded:
            return None
    except (OSError, ValueError, KeyError, engine_ledger.LedgerError):
        return None
    return {"step": step["id"], "child": name}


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
