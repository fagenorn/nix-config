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

- `rounds`: `[{"round": k, "findings": [...], "from": a, "until": b}]`, one per `review_round` of the run in order,
  counting only a round a later `run_continued` follows (the visible-rounds rule). `from` is the ordinal of that
  continue among the run's `run_continued` events and `until` the ordinal of the first later one that rewinds to a
  step entered before the round's re-entry (a rewind past the loop discards its rounds), else `None`. The core shows
  a decision `engine_graders.visible_rounds` of the continues walked so far (`from` at or below, `until` above),
  as `{"round", "findings"}`, so the decision that opened round k is re-graded, on a replay, on exactly the rounds
  it saw at its first visit, and a walk that restarts before the loop numbers its rounds from 1 again.
- `answers`: `[{"stop", "text", "named"}]`, one per `run_continued` that carries an `answer`, oldest first, taken
  from the run's root run (a child run follows its `run.json` `parent` up): the stop it answered (the last
  `stop_reached` before it), the owner's text and the findings that stop named.
- `root_dir`: the absolute path of the root run's directory (a child run follows its `run.json` `parent` up).

Answer. `engine deliver --answer` continues a run whose last event is a `stop_reached` of `ANSWERABLE_STOPS`, and
`refuse_answer` refuses every other case under the creation lock (`Refused`, nothing written): no open run, a run
this call replaces, a run not at such a stop and a run whose copy of the procedure the stop re-enters (the run's own, the one a
`call` step it re-enters runs; for a `decide` step it re-enters, every step that step can route to must receive it)
declares no `answers` input.

A procedure that declares no ledger input replays on its `run.json` inputs alone.

Named findings. A transition whose grader names restated findings (`Transition.named`) records them as
`transition_taken.named`, and the stop it reaches records them as `stop_reached.named` and ends its detail with
`named_sentence`. A stop reached through a `call` step names the findings of the last `stop_reached` of each
child run that call visit started (`stop_names`), so the line printed at the root names the finding. A stop reached
from a command step names the `named` list that step's stored result holds (`verify-rounds` stores the failures a
round repeats), so the `verify` stop names a repeated failure once, in its `stop_reached.named`.

Look (issue 2169). A stop reached from a command step whose stored result holds `look`, or through a `call` step
whose last child stop carries one, records it as `stop_reached.look` (`stop_look`); a stop with none records no
member, and a request-made stop never carries one."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from agent_tools.delivery import engine_core, engine_ledger, engine_runs

LEDGER_INPUTS = ("answers", "root_dir", "rounds")
ANSWERABLE_STOPS = ("direct-review", "direct-fix", "plan-refused", "split-slice")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _visible_rounds(ledger: Sequence[Mapping]) -> list[dict]:
    """Every round whose continue is recorded, as `{"round", "findings", "from", "until"}` (see the module docstring).

    `from` is the ordinal, among the run's `run_continued` events, of the first one after the round; `until` is the
    ordinal of the first later one that rewinds to a step entered before the round's own re-entry, else `None`.
    `round` numbers a round among those standing when it was recorded, so a restart before the loop renumbers."""
    entered: dict[tuple, int] = {}
    for at, event in enumerate(ledger):
        if event["event"] == "step_entered":
            entered.setdefault((event["step"], event["visit"]), at)
    found: list[dict] = []
    waiting: list[Mapping] = []  # the rounds recorded since the last continue
    ordinal = 0
    for event in ledger:
        if event["event"] == "review_round":
            waiting.append(event)
        elif event["event"] == "run_continued":
            ordinal += 1
            target = entered.get((event.get("step"), event.get("visit")))
            for one in found:
                if one["until"] is None and target is not None and one["arrival"] is not None \
                        and target < one["arrival"]:
                    one["until"] = ordinal
            for held in waiting:
                found.append({"round": 1 + sum(one["until"] is None for one in found), "findings": held["findings"],
                              "from": ordinal, "until": None, "arrival": target})
            waiting = []
    return [{key: value for key, value in one.items() if key != "arrival"} for one in found]


def _root_run(run_dir: Path) -> Path:
    """The root run of `run_dir`: the run itself, or the run its `parent` members lead up to."""
    seen = set()
    while (parent := engine_ledger.read_run(run_dir).get(engine_ledger.PARENT_MEMBER)) is not None:
        if parent in seen:
            raise engine_ledger.LedgerError(f"run {run_dir.name} has a parent that leads back to itself")
        seen.add(parent)
        run_dir = engine_ledger.runs_root() / parent
    return run_dir


def _root_ledger(run_dir: Path) -> list[dict]:
    """The events of the root run of `run_dir`."""
    return engine_ledger.replay(_root_run(run_dir) / "events.jsonl")


def _answers(ledger: Sequence[Mapping]) -> list[dict]:
    """One entry per answered `run_continued`, oldest first: the stop it answered, its text and what the stop named."""
    found: list[dict] = []
    stop: Mapping | None = None
    for event in ledger:
        if event["event"] == "stop_reached":
            stop = event
        elif event["event"] == "run_continued" and "answer" in event:
            if stop is None:
                raise engine_ledger.LedgerError("an answered continue follows no stop")
            found.append({"stop": stop["stop"], "text": event["answer"], "named": stop.get("named", [])})
    return found


def refuse_answer(open_runs: Sequence[Path], replaced: Path | None, directory: Path | None = None) -> None:
    """Raise `Refused` unless `--answer` may continue the issue's open run: it exists, this call does not replace
    it, its last event (a `procedure_migrated` or `procedure_reentered` aside) is a `stop_reached` of `ANSWERABLE_STOPS`, and the procedure
    that stop re-enters declares `answers` (in `directory` when given: a staged copy, else the run's own)."""
    if not open_runs:
        raise engine_runs.Refused("--answer has no open run of the issue to continue")
    run_dir = open_runs[0]
    if replaced is not None:
        raise engine_runs.Refused(f"--answer cannot continue {run_dir.name}: this call replaces it")
    ledger = [e for e in engine_ledger.replay(run_dir / "events.jsonl") if e["event"] not in ("procedure_migrated", "procedure_reentered")]
    if not ledger or ledger[-1]["event"] != "stop_reached" or ledger[-1]["stop"] not in ANSWERABLE_STOPS:
        raise engine_runs.Refused(f"--answer needs a run stopped at {' or '.join(ANSWERABLE_STOPS)}, and "
                                  f"{run_dir.name} is not")
    if not _consumes_answers(run_dir, ledger[-1]["stop"], directory):
        raise engine_runs.Refused(f"--answer would be dropped: the procedure of {run_dir.name} that the stop "
                                  f"{ledger[-1]['stop']} re-enters does not declare the input answers")


def _consumes_answers(run_dir: Path, stop: str, directory: Path | None = None) -> bool:
    """Whether the procedure the answered stop re-enters declares `answers`: the run's own procedure, or the one a
    `call` step it re-enters runs; a `decide` step it re-enters is followed to every step it can route to, each of
    which must receive it (`_branch_consumes`: a branch that does not would drop the answer when it is the one
    taken; a sibling copy that declares the input, and is not on that path, gives nothing)."""
    try:
        directory = directory or run_dir / "procedure"
        procedure = engine_runs.load(directory / f"{engine_ledger.read_run(run_dir)['procedure']}.json")
        steps = {s["id"]: s for s in procedure["steps"]}
        reentered = steps[procedure["stops"][stop]["reenter"]]
        if reentered["kind"] == "decide":
            return all(_branch_consumes(directory, procedure, steps.get(target))
                       for target in reentered["on"].values())
        if reentered["kind"] == "call":
            procedure = engine_runs.load(directory / f"{reentered['procedure']}.json")
        return "answers" in procedure.get("inputs", [])
    except (OSError, ValueError, KeyError, StopIteration, TypeError, AttributeError, engine_ledger.LedgerError):
        return False


def _branch_consumes(directory: Path, procedure: Mapping, step: Mapping | None) -> bool:
    """Whether the step a `decide` branch leads to receives `answers`: a `call` step whose procedure declares the
    input, or a step of the run's own procedure, which declares it, that lists `run.answers` among its `in`."""
    if step is None:
        return False
    if step["kind"] == "call":
        return "answers" in engine_runs.load(directory / f"{step['procedure']}.json").get("inputs", [])
    return "answers" in procedure.get("inputs", []) and "run.answers" in step.get("in", [])


def run_inputs(run_dir: Path, procedure: Mapping, recorded: Mapping) -> dict:
    """`recorded` (the `run.json` inputs) plus each ledger input the procedure declares."""
    inputs = dict(recorded)
    declared = [name for name in LEDGER_INPUTS if name in procedure["inputs"]]
    if declared:
        ledger = engine_ledger.replay(Path(run_dir) / "events.jsonl")
        values = {"rounds": lambda: _visible_rounds(ledger),
                  "answers": lambda: _answers(_root_ledger(Path(run_dir))),
                  "root_dir": lambda: str(_root_run(Path(run_dir)).resolve())}
        inputs.update({name: values[name]() for name in declared})
    return inputs


def stop_names(run_dir: Path, ledger: Sequence[Mapping], transition: engine_core.Transition) -> list[dict]:
    """The restated findings the stop reached by `transition` names: its own `named`, the `named` its command step
    stored, or, when it is a call step's, the `named` of the last `stop_reached` of each child run that visit's
    `call` events name."""
    if transition.named:
        return list(transition.named)
    stored = next((e["result"] for e in ledger if e["event"] == "result_stored"
                   and (e["step"], e["visit"]) == (transition.step, transition.visit)), None)
    if stored is not None:
        held = engine_runs.load(Path(run_dir) / stored).get("named")
        found = [n for n in held if isinstance(n, dict) and set(n) == {"finding", "restates"}] \
            if isinstance(held, list) else []
        if found:
            return found
    children = sorted((e["index"], e["child"]) for e in ledger if e["event"] == "call"
                      and (e["step"], e["visit"]) == (transition.step, transition.visit))
    found: list[dict] = []
    for _, child in children:
        stops = [e for e in engine_ledger.replay(engine_ledger.runs_root() / child / "events.jsonl")
                 if e["event"] == "stop_reached"]
        found += stops[-1].get("named", []) if stops else []
    return found


def stop_look(run_dir: Path, ledger: Sequence[Mapping], transition: engine_core.Transition) -> dict | None:
    """The `look` the stop reached by `transition` carries (issue 2169), or None: the `look` its command step stored,
    or, when it is a call step's, the `look` of the last `stop_reached` of the last child run that visit's `call`
    events name that holds one. The ledger refuses a malformed one when the stop is recorded."""
    stored = next((e["result"] for e in ledger if e["event"] == "result_stored"
                   and (e["step"], e["visit"]) == (transition.step, transition.visit)), None)
    if stored is not None:
        held = engine_runs.load(Path(run_dir) / stored).get("look")
        if held is not None:
            return held
    children = sorted((e["index"], e["child"]) for e in ledger if e["event"] == "call"
                      and (e["step"], e["visit"]) == (transition.step, transition.visit))
    found = None
    for _, child in children:
        stops = [e for e in engine_ledger.replay(engine_ledger.runs_root() / child / "events.jsonl")
                 if e["event"] == "stop_reached"]
        if stops and "look" in stops[-1]:
            found = stops[-1]["look"]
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
