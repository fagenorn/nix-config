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
- `documents` (issue 2139): the `documents` member of the latest stored result of a `prove-answer` step in the root run's
  family (the root run, then the child runs its `call` events name, in that order; within a run the highest visit),
  keeping only its objects, or `[]` when no run of the family stored one or that member is not a list. A continued
  run starts its child runs again, so the family is where an answer outlives the child that stored it. Only the latest
  answer counts: a later one that documents nothing clears an earlier one.
- `stopped`: the `stop` of the root run's last `stop_reached` other than `engine-updated`, or `None` when it has none.
  A run is continued only from a stop, so inside a continued run it names the stop the owner continued from. A child run
  reads the last such stop before the first `call` event of the root run that names it (or its ancestor child), the stop
  the root was continued from when the child was started: a continue that carries the child (`engine_carry`) leaves the
  value its decisions were graded with unchanged, so the replay of the child accepts its recorded transitions.

Answer. `engine deliver --answer` continues a run whose last event is a `stop_reached` whose recorded `need` is
`owner-decision`, and `refuse_answer` refuses every other case under the creation lock (`Refused`, nothing written):
no open run, a run this call replaces, and a run not at such a stop (a `retry` or `nothing` stop included). The answer
rides on the `run_continued` the continue appends; a procedure that declares no `answers` input, or a step that never
reads it, does not refuse it.

Standing answer. The answer of the root run's last answered `run_continued` stands until the root run's next
`stop_reached` (an `engine-updated` stop, which a run continues by reload, excepted) or its `run_done`:
`standing_answer` derives it from the root ledger on each launch and never caches it, and `answer_section` is the
paragraph `engine_shell` appends to the brief of every agent step the run, or a child run of it, launches while it stands.
When the root run reaches its next `stop_reached` or `run_done` and no step of it, or of a child run its `call` events named,
entered with `answered` (a command that lists `run.answers` in its `in` records it too; a carried child counts only its
events after the first `seen` of its `carry`), `record_unread` appends `answer_unread {stop, at}` just before it (so the
stop stays the last event) and `engine_shell` ends the result line's detail with `unread_sentence`.

Unread route. A root run whose standing answer no step has read (`unread_standing`: a killed engine's retry counts) checks,
before its first step, and again before an `each` call whose items are empty, whether the route from its pending step has
a reader (`route_reads`): an `agent` step or one that lists `run.answers` in its `in`, over `on` targets (an automatic
round stop re-enters its `reenter` step) and into called procedures (a pending `each` call over no item launches none).
With none the run enters no step and stops at the engine's own stop `unread-answer` (need
`owner-decision`), after `record_unread` named the answered stop; a plain continue from it walks the route.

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
from agent_tools.delivery.procedure_terms import PLACEHOLDER_RE

LEDGER_INPUTS = ("answers", "documents", "root_dir", "rounds", "stopped")
ANSWER_STEP = "prove-answer"
ENGINE_UPDATED = "engine-updated"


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


def _documents(run_dir: Path) -> list[dict]:
    """The objects of the `documents` member of the latest result of a `prove-answer` step in the family of `run_dir`'s root."""
    root = _root_run(run_dir)
    ledger = engine_ledger.replay(root / "events.jsonl")
    family = [root] + [engine_ledger.runs_root() / event["child"] for event in ledger if event["event"] == "call"]
    latest: tuple[Path, str] | None = None
    for directory in family:
        stored = [event for event in engine_ledger.replay(directory / "events.jsonl")
                  if event["event"] == "result_stored" and event["step"] == ANSWER_STEP]
        if stored:
            latest = (directory, max(stored, key=lambda event: event["visit"])["result"])
    if latest is None:
        return []
    held = engine_runs.load(latest[0] / latest[1]).get("documents")
    return [one for one in held if isinstance(one, dict)] if isinstance(held, list) else []


def _stopped(ledger: Sequence[Mapping]) -> str | None:
    """The stop of the last `stop_reached` of `ledger` other than `engine-updated`, `None` when there is none."""
    stops = [event["stop"] for event in ledger if event["event"] == "stop_reached" and event["stop"] != ENGINE_UPDATED]
    return stops[-1] if stops else None


def _lineage(run_dir: Path) -> list[Path]:
    """`run_dir` and the runs its `parent` members lead up to, the root run last."""
    seen = set()
    found = [run_dir]
    while (parent := engine_ledger.read_run(run_dir).get(engine_ledger.PARENT_MEMBER)) is not None:
        if parent in seen:
            raise engine_ledger.LedgerError(f"run {run_dir.name} has a parent that leads back to itself")
        seen.add(parent)
        run_dir = engine_ledger.runs_root() / parent
        found.append(run_dir)
    return found


def _root_run(run_dir: Path) -> Path:
    """The root run of `run_dir`: the run itself, or the run its `parent` members lead up to."""
    return _lineage(run_dir)[-1]


def _root_ledger(run_dir: Path) -> list[dict]:
    """The events of the root run of `run_dir`."""
    return engine_ledger.replay(_root_run(run_dir) / "events.jsonl")


def _stopped_for(run_dir: Path) -> str | None:
    """`stopped` for `run_dir`: the root run's own last stop; for a child run, the one the root run was continued from when
    the call that started the child (the first `call` event of the root naming it, or of the root's child it descends
    from) was recorded, so a carried child (`engine_carry`) replays its decisions on the value they were graded with."""
    lineage = _lineage(run_dir)
    ledger = engine_ledger.replay(lineage[-1] / "events.jsonl")
    if len(lineage) > 1:
        started = next((i for i, event in enumerate(ledger)
                        if event["event"] == "call" and event["child"] == lineage[-2].name), len(ledger))
        ledger = ledger[:started]
    return _stopped(ledger)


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


def standing_answer(run_dir: Path) -> dict | None:
    """`{"stop", "text"}` of the root run's last answered `run_continued` when no `stop_reached` (other than
    `engine-updated`) and no `run_done` follows it, else None; a child run's `run_dir` reads its root run's ledger."""
    standing: dict | None = None
    stop: str | None = None
    for event in _root_ledger(run_dir):
        if event["event"] == "stop_reached":
            if event["stop"] != ENGINE_UPDATED:
                standing, stop = None, event["stop"]
        elif event["event"] == "run_done":
            standing = None
        elif event["event"] == "run_continued" and "answer" in event and stop is not None:
            standing = {"stop": stop, "text": event["answer"]}
    return standing


def answer_section(standing: Mapping) -> str:
    """The paragraph appended to an agent step's brief while `standing` stands: the stop it answered and the owner's text."""
    return (f"\n\nThe owner answered this run's stop `{standing['stop']}`. The answer is binding: it settles what it "
            f"covers, so follow it and do not re-open it. It is the text between the lines BEGIN OWNER ANSWER and "
            f"END OWNER ANSWER below.\n\nBEGIN OWNER ANSWER\n{standing['text'].rstrip()}\nEND OWNER ANSWER\n")


def with_standing(run_dir: Path, template: str, prompt: str) -> tuple[str, bool]:
    """`prompt` (the filled `template`) and whether a standing answer rides in it: appended, unless the template itself
    holds the placeholder `{{run.answers}}`, which already carries it."""
    standing = standing_answer(run_dir)
    if standing is None:
        return prompt, False
    if "run.answers" in PLACEHOLDER_RE.findall(template):
        return prompt, True
    return prompt + answer_section(standing), True  # after the fill: the owner's text is never a placeholder


def _answered_since(ledger: Sequence[Mapping], seen: set[str], before: Mapping[str, int]) -> bool:
    """Whether a `process_started` of `ledger` carries `answered`, or one of the runs its `call` events name has one,
    past the `before` events of a carried child."""
    for event in ledger:
        if event["event"] == "process_started" and event.get("answered"):
            return True
        if event["event"] == "call" and event["child"] not in seen:
            seen.add(event["child"])
            child = engine_ledger.runs_root() / event["child"]
            if _answered_since(engine_ledger.replay(child / "events.jsonl")[before.get(event["child"], 0):], seen, before):
                return True
    return False


def unread_standing(run_dir: Path) -> dict | None:
    """`standing_answer` of the root run `run_dir` plus `since`, its answered `run_continued`'s index, while no step has
    read it, whatever continues (a killed engine's retry) came since; else None."""
    standing = None if engine_ledger.read_run(run_dir).get(engine_ledger.PARENT_MEMBER) else standing_answer(run_dir)
    if standing is None:
        return None
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    since = max(i for i, event in enumerate(ledger) if event["event"] == "run_continued" and "answer" in event)
    before = {e["carry"]["child"]: e["carry"]["seen"]
              for e in ledger[since:] if e["event"] == "run_continued" and "carry" in e}
    return None if _answered_since(ledger[since + 1:], {run_dir.name}, before) else {**standing, "since": since}


def record_unread(run_dir: Path) -> str | None:
    """Append `answer_unread {stop, at}` to the root run `run_dir` when an answer stands that no agent step read, and
    return the stop it answered; None when none stands, a step read it or `run_dir` is a child run. The caller is the
    run's own next `stop_reached` or `run_done`, which it appends right after."""
    standing = unread_standing(run_dir)
    if standing is None:
        return None
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    if recorded := [e for e in ledger[standing["since"] + 1:] if e["event"] == "answer_unread"]:
        return recorded[-1]["stop"]  # a killed walk recorded it already: the same answer is named once
    engine_ledger.append_event(run_dir, {"event": "answer_unread", "at": _now(), "stop": standing["stop"]})
    return standing["stop"]


def unread_sentence(stop: str | None) -> str:
    """The sentence the result line's detail ends with when the answer to `stop` was read by no step; "" for None."""
    return f" Your instruction at the stop {stop} was not read by any step." if stop else ""


def _reads(step: Mapping) -> bool:
    return step["kind"] == "agent" or "run.answers" in step.get("in", ())


def route_reads(procedures_dir: Path, procedure: Mapping, start: str, no_items: bool = False) -> bool:
    """Whether a step reachable from step `start` of `procedure` reads an answer: an `agent` step, or one that lists
    `run.answers` in its `in`. The route follows `on` targets that are steps (a stop and `done` end it, but a stop that
    declares a `round` goes on at its `reenter` step; a group's members are reached with the group) and enters a `call`
    step's procedure, read from `procedures_dir`, at its first step and at each step its stops name in `again`. A
    `(procedure, step)` pair is walked once. With `no_items`, the call `start` launches no child and takes only its
    `done` target."""
    seen: set[tuple[str | None, str]] = set()
    pending: list[tuple[str | None, Mapping, str]] = [(None, procedure, start)]
    while pending:
        name, document, step_id = pending.pop()
        if (name, step_id) in seen:
            continue
        seen.add((name, step_id))
        steps = {item["id"]: item for item in document["steps"]}
        step = steps[step_id]
        if _reads(step) or any(_reads(steps[member["step"]]) for member in step.get("members", ())):
            return True
        empty = no_items and name is None and step_id == start  # a call over no item ends `done`, with no child run
        targets = [step["on"].get("done")] if empty else step.get("on", {}).values()
        stops = document.get("stops", {})
        pending.extend((name, document, target if target in steps else stops[target]["reenter"]) for target in targets
                       if target in steps or "round" in stops.get(target, {}))  # a round stop re-enters its fix step
        if step["kind"] == "call" and not empty:
            child = engine_runs.load(procedures_dir / f"{step['procedure']}.json")
            again = [item for stop in child["stops"].values() for item in stop.get("again", ())]
            pending.extend((step["procedure"], child, entry) for entry in (child["steps"][0]["id"], *again))
    return False


def unrecorded(answer: str | None) -> str:
    """The sentence a result line ends with when the continue given `answer` stopped before it recorded it."""
    return "" if answer is None else " Your instruction was not recorded: the run did not continue. Give it again when you continue."


def refuse_answer(open_runs: Sequence[Path], replaced: Path | None) -> None:
    """Raise `Refused` unless `--answer` may continue the issue's open run: it exists, this call does not replace
    it, and its last decisive event (`engine_ledger.last_decisive`) is a `stop_reached` whose recorded
    `need` is `owner-decision`. What the procedure declares does not matter: an answer no step reads is allowed."""
    if not open_runs:
        raise engine_runs.Refused("--answer has no open run of the issue to continue")
    run_dir = open_runs[0]
    if replaced is not None:
        raise engine_runs.Refused(f"--answer cannot continue {run_dir.name}: this call replaces it")
    last = engine_ledger.last_decisive(engine_ledger.replay(run_dir / "events.jsonl"))
    if last is None or last["event"] != "stop_reached" or last.get("need") != "owner-decision":
        raise engine_runs.Refused(f"--answer needs a run stopped at a stop that needs your decision, and "
                                  f"{run_dir.name} is not")


def run_inputs(run_dir: Path, procedure: Mapping, recorded: Mapping) -> dict:
    """`recorded` (the `run.json` inputs) plus each ledger input the procedure declares."""
    inputs = dict(recorded)
    declared = [name for name in LEDGER_INPUTS if name in procedure["inputs"]]
    if declared:
        ledger = engine_ledger.replay(Path(run_dir) / "events.jsonl")
        values = {"rounds": lambda: _visible_rounds(ledger),
                  "answers": lambda: _answers(_root_ledger(Path(run_dir))),
                  "documents": lambda: _documents(Path(run_dir)),
                  "stopped": lambda: _stopped_for(Path(run_dir)),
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
    last = engine_ledger.last_decisive(ledger)
    if not (last and last["event"] == "review_round" and last["stop"] == stop_name):
        step, member = stop["round"].split(".", 1)
        found = engine_runs.load(Path(run_dir) / "results" / f"{step}.{visits[step]}.json").get(member) \
            if step in visits else None
        engine_ledger.append_event(Path(run_dir), {
            "event": "review_round", "at": _now(), "stop": stop_name,
            "findings": [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []})
    engine_ledger.append_event(Path(run_dir), {
        "event": "run_continued", "at": _now(), "step": stop["reenter"], "visit": visits[stop["reenter"]]})
