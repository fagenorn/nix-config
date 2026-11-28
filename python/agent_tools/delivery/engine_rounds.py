"""Review rounds: a round stop the engine continues itself, and the ledger inputs that carry the rounds.

Round stop. A stop that declares `round`, a `<step>.<member>` path naming a step of its procedure, never
ends a run. When the walk reaches it the shell records no `stop_reached`, writes no history line and does
not exit; `next_round` does this and the shell walks on:

1. It appends `review_round {stop, findings}`, `findings` being the member the path names of the latest
   stored result of its step (`results/<step>.<visit>.json`) keeping only its objects, or `[]` when that
   member is not a list (the ledger holds a list of objects only, so a string or number is dropped). It
   appends none when the ledger's last event already is a `review_round` of this stop, which a kill
   between the two appends left.
2. It appends `run_continued {step: <reenter>, visit: <the visit of the reenter step's result the walk
   holds>}`, which rewinds the walk to that step and restores every visit count, so no `max_visits`
   counts rounds. A reenter step that holds no result is a fault.

Ledger inputs. `LEDGER_INPUTS` are the inputs the engine supplies to any procedure, root or child, that
declares them. They are derived from the run's ledger on every replay (`run_inputs`) and are never written
to `run.json` or given to a child run:

- `rounds`: `[{"round": k, "findings": [...]}]`, one per `review_round` of the run in order, counting
  only a round a later `run_continued` follows (the visible-rounds rule). The decision that opened round
  k is then re-graded, on a replay, on exactly the rounds it saw at its first visit, both after a kill
  between the two appends and in the steady state.
- `answers`: `[]` for now.

A procedure that declares no ledger input replays on its `run.json` inputs alone.

Named findings. A transition whose grader names restated findings (`Transition.named`) records them as
`transition_taken.named`, and the stop it reaches records them as `stop_reached.named` and ends its detail with
`named_sentence`. A stop reached through a `call` step names the findings of the last `stop_reached` of each
child run that call visit started (`stop_names`), so the line printed at the root names the finding.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from agent_tools.delivery import engine_core, engine_ledger, engine_runs

LEDGER_INPUTS = ("answers", "rounds")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _visible_rounds(ledger: Sequence[Mapping]) -> list[dict]:
    last = max((i for i, e in enumerate(ledger) if e["event"] == "run_continued"), default=-1)
    held = [e for e in ledger[:last] if e["event"] == "review_round"]
    return [{"round": k, "findings": e["findings"]} for k, e in enumerate(held, 1)]


def run_inputs(run_dir: Path, procedure: Mapping, recorded: Mapping) -> dict:
    """`recorded` (the `run.json` inputs) plus each ledger input the procedure declares."""
    inputs = dict(recorded)
    declared = [name for name in LEDGER_INPUTS if name in procedure["inputs"]]
    if declared:
        ledger = engine_ledger.replay(Path(run_dir) / "events.jsonl")
        values = {"rounds": lambda: _visible_rounds(ledger), "answers": list}
        inputs.update({name: values[name]() for name in declared})
    return inputs


def stop_names(run_dir: Path, ledger: Sequence[Mapping], transition: engine_core.Transition) -> list[dict]:
    """The restated findings the stop reached by `transition` names: its own `named`, or, when it is a call
    step's, the `named` of the last `stop_reached` of each child run that visit's `call` events name."""
    if transition.named:
        return list(transition.named)
    children = sorted((e["index"], e["child"]) for e in ledger if e["event"] == "call"
                      and (e["step"], e["visit"]) == (transition.step, transition.visit))
    found: list[dict] = []
    for _, child in children:
        stops = [e for e in engine_ledger.replay(engine_ledger.runs_root() / child / "events.jsonl")
                 if e["event"] == "stop_reached"]
        found += stops[-1].get("named", []) if stops else []
    return found


def named_sentence(named: Sequence[Mapping]) -> str:
    """The sentence that closes a stop's detail: each restated finding and what it restates, or empty."""
    return " " + "; ".join(f"{n['finding']} restates {n['restates']}" for n in named) + "." if named else ""


def next_round(run_dir: Path, procedure: Mapping, inputs: Mapping, events: Sequence[Mapping],
               stop_name: str) -> None:
    """Record the round the walk stopped at and rewind to the stop's reenter step."""
    stop = procedure["stops"][stop_name]
    visits = engine_core.result_visits(procedure, inputs, events)
    if stop["reenter"] not in visits:
        raise engine_core.CoreError(
            f"round stop {stop_name} re-enters {stop['reenter']}, which holds no result")
    ledger = engine_ledger.replay(Path(run_dir) / "events.jsonl")
    if not (ledger and ledger[-1]["event"] == "review_round" and ledger[-1]["stop"] == stop_name):
        step, member = stop["round"].split(".", 1)
        found = engine_runs.load(Path(run_dir) / "results" / f"{step}.{visits[step]}.json").get(member) \
            if step in visits else None
        engine_ledger.append_event(Path(run_dir), {
            "event": "review_round", "at": _now(), "stop": stop_name,
            "findings": [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []})
    engine_ledger.append_event(Path(run_dir), {
        "event": "run_continued", "at": _now(), "step": stop["reenter"], "visit": visits[stop["reenter"]]})
