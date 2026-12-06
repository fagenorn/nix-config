"""Carrying a stopped child run: a continue from a stop reached through a call goes on in that call's child run.

A continue rebuilds the child run of the `call` step that stopped, repeating every step before the fix of a stop
declaring `again`. It carries the child instead (issue 2248): the child's stop records the `head` of the worktree its
last `again` step ran in (`stop_head`), and the root's continue writes `carry {step, child, seen}` (`seen`: the child
ledger's event count) on its `run_continued` (`carried_child`) only when the call step has no `each`, its latest visit
named one child, that child ended at a stop declaring `again` and the head is unchanged (`resting`). The re-arrived
call visit adopts the child (`carried`: the latest `carry`, past a later `run_continued` without one, up to the first
`stop_reached` or `call` of the step) unless the head moved; the child's walk re-enters the `again` arrival
(`engine_core.again`) before the `call` event naming it is appended.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_resume


def stop_head(run_dir: Path, procedure: Mapping, stop_name: str,
              head_of: Callable[[str], str | None]) -> str | None:
    """The head in the worktree (`cwd`) of the last `process_started` of a step `stop_name` declares `again`, or None."""
    again = procedure["stops"].get(stop_name, {}).get("again", ())
    cwd = next((e["cwd"] for e in reversed(engine_ledger.replay(run_dir / "events.jsonl"))
                if e["event"] == "process_started" and e["step"] in again and e.get("cwd")), None)
    return None if cwd is None else head_of(cwd)


def resting(name: str, head_of: Callable[[str], str | None]) -> int | None:
    """The event count of child run `name` when its last stop's recorded head is still that of its `again` worktree."""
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
    step = next((s for s in procedure["steps"] if last is not None and s["id"] == last["step"]), None)
    if last is None or last["event"] != "stop_reached" or step is None or step["kind"] != "call" or step.get("each") is not None:
        return None
    visit = max((e["visit"] for e in ledger if e["event"] == "step_entered" and e["step"] == step["id"]), default=None)
    named = [e["child"] for e in ledger if e["event"] == "call" and e["step"] == step["id"] and e["visit"] == visit]
    if len(named) != 1:
        return None  # the latest visit named no child, or an `each` call's several
    name = named[0]
    try:
        child_dir = engine_ledger.runs_root() / name
        stop = engine_resume.ended(child_dir)
        wrong = engine_ledger.read_run(child_dir)["procedure"] != step["procedure"] or stop in (None, engine_resume.DONE)
    except (OSError, ValueError, KeyError, engine_ledger.LedgerError):
        return None
    seen = None if wrong else resting(name, head_of)
    return None if seen is None else {"step": step["id"], "child": name, "seen": seen}


def carried(ledger: Sequence[Mapping], step: str) -> str | None:
    """The child the latest carrying `run_continued` names for call step `step`, until a `stop_reached` or `call` of it."""
    index = next((i for i in range(len(ledger) - 1, -1, -1)
                  if ledger[i]["event"] == "run_continued" and "carry" in ledger[i]), None)
    if index is None or ledger[index]["carry"]["step"] != step or any(
            e["event"] in ("stop_reached", "call") and e.get("step") == step for e in ledger[index + 1:]):
        return None
    return ledger[index]["carry"]["child"]
