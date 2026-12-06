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
- `documents` (ADR-delivery-041): the `documents` members of every stored result of a `prove-answer` step in the root
  run's family (the root run, then the child runs its `call` events name, in that order; within a run in ledger order),
  as one `{"test", "behaviour"}` per test, keeping only entries whose `test` and `behaviour` are non-blank strings, or
  `[]` when none. A document of a test replaces an earlier one of the same test and an answer that documents nothing
  clears nothing, so the union of the answers stands. Each carries `text`, the test's row `text` in the latest `prove`
  result stored before its answer in the same run, so `fail-proof` applies it only while the test's text is unchanged
  and names the test again once it is edited. When that row has no `text` (an adapter that cannot tell), the document
  is carried only in the run that stored its answer, never to a later entry, where an edit could not be seen. A continued run starts its child
  runs again, so the family is where an answer outlives the child that stored it.
- `stopped`: the `stop` of the root run's last `stop_reached` other than `engine-updated`, or `None` when it has none.
  A run is continued only from a stop, so inside a continued run it names the stop the owner continued from.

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
entered with `answered`, `record_unread` appends `answer_unread {stop, at}` just before it (so the stop stays the last
event) and `engine_shell` ends the result line's detail with `unread_sentence`.

A procedure that declares no ledger input replays on its `run.json` inputs alone.

Named findings. A transition whose grader names restated findings (`Transition.named`) records them as
`transition_taken.named`, and the stop it reaches records them as `stop_reached.named` and ends its detail with
`named_sentence`. A stop reached through a `call` step names the findings of the last `stop_reached` of each
child run that call visit started (`stop_names`), so the line printed at the root names the finding. A stop reached
from a command step names the `named` list that step's stored result holds (`verify-rounds` stores the failures a
round repeats), so the `verify` stop names a repeated failure once, in its `stop_reached.named`.

Look (issue 2169). A stop reached from a command step whose stored result holds `look`, or through a `call` step
whose last child stop carries one, records it as `stop_reached.look` (`stop_look`); a stop with none records no
member, and a request-made stop never carries one.

Repeated stop (ADR-delivery-041). The root run's `stop_reached` for a build entry (a stop of a `call` step that runs one
of the `BUILD_PROCEDURES`) is marked `repeated` (`repeated_stop`, over the root ledger before the stop is appended)
when its need is `owner-decision`, the two `stop_reached` events before it, leaving out `engine-updated` ones, are at
the same stop of the same step, and every finding it names and every finding the second of them names is among the
findings the first names (neither later entry names anything new; no finding at all names nothing new). A repeated
stop keeps its procedure stop name and need, carries `repeated` (`engine_ledger.REPEAT_ENTRIES`) in its event and
result line and ends its detail with `repeated_sentence`. `refuse_repeated` then refuses a continue of the run
without `--answer`, before anything is written: the owner's answer is the way out of the card."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from agent_tools.delivery import engine_core, engine_ledger, engine_runs
from agent_tools.delivery.procedure_terms import PLACEHOLDER_RE

LEDGER_INPUTS = ("answers", "documents", "root_dir", "rounds", "stopped")
ANSWER_STEP = "prove-answer"
PROVE_STEP = "prove"
BUILD_PROCEDURES = ("direct", "outline-build")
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
    """The documents of every `prove-answer` result in the family of `run_dir`'s root, stamped with their test's text.

    One per test, the latest answer's winning and keeping the position of the test's first document; an entry whose
    `test` or `behaviour` is not a non-blank string is dropped. Its `text` is the one the test's row carried in the
    latest `prove` result stored before that answer in the same run, left out when there is none. A document with no
    `text` cannot be told from an edited test later, so it is kept only when `run_dir` itself stored its answer (the
    proof right after it) and an answer of another run that documents a test without one drops that test's document."""
    root = _root_run(run_dir)
    ledger = engine_ledger.replay(root / "events.jsonl")
    family = [root] + [engine_ledger.runs_root() / event["child"] for event in ledger if event["event"] == "call"]
    documents: dict[str, dict] = {}
    for directory in family:
        proof: Path | None = None
        for event in engine_ledger.replay(directory / "events.jsonl"):
            if event["event"] != "result_stored":
                continue
            if event["step"] == PROVE_STEP:
                proof = directory / event["result"]
            elif event["step"] == ANSWER_STEP:
                held = engine_runs.load(directory / event["result"]).get("documents")
                rows = _proof_texts(proof)
                for one in held if isinstance(held, list) else []:
                    if not (isinstance(one, dict) and all(isinstance(one.get(key), str) and one[key].strip()
                                                          for key in ("test", "behaviour"))):
                        continue
                    if one["test"] in rows:
                        documents[one["test"]] = {**one, "text": rows[one["test"]]}
                    elif directory.name == run_dir.name:
                        documents[one["test"]] = dict(one)
                    else:
                        documents.pop(one["test"], None)
    return list(documents.values())


def _proof_texts(proof: Path | None) -> dict[str, str]:
    """The `text` of each row of the stored `prove` result at `proof` that carries a non-empty one."""
    rows = engine_runs.load(proof).get("tests") if proof is not None else None
    return {row["name"]: row["text"] for row in rows if isinstance(row, dict) and isinstance(row.get("name"), str)
            and isinstance(row.get("text"), str) and row["text"]} if isinstance(rows, list) else {}


def _stopped(ledger: Sequence[Mapping]) -> str | None:
    """The stop of the last `stop_reached` of `ledger` other than `engine-updated`, `None` when there is none."""
    stops = [event["stop"] for event in ledger if event["event"] == "stop_reached" and event["stop"] != ENGINE_UPDATED]
    return stops[-1] if stops else None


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


def _answered_since(ledger: Sequence[Mapping], seen: set[str]) -> bool:
    """Whether a `process_started` of `ledger` carries `answered`, or one of the runs its `call` events name does."""
    for event in ledger:
        if event["event"] == "process_started" and event.get("answered"):
            return True
        if event["event"] == "call" and event["child"] not in seen:
            seen.add(event["child"])
            child = engine_ledger.runs_root() / event["child"]
            if _answered_since(engine_ledger.replay(child / "events.jsonl"), seen):
                return True
    return False


def record_unread(run_dir: Path) -> str | None:
    """Append `answer_unread {stop, at}` to the root run `run_dir` when an answer stands that no agent step read, and
    return the stop it answered; None when none stands, a step read it or `run_dir` is a child run. The caller is the
    run's own next `stop_reached` or `run_done`, which it appends right after."""
    if engine_ledger.read_run(run_dir).get(engine_ledger.PARENT_MEMBER) is not None:
        return None
    standing = standing_answer(run_dir)
    if standing is None:
        return None
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    since = max(i for i, event in enumerate(ledger) if event["event"] == "run_continued" and "answer" in event)
    if _answered_since(ledger[since + 1:], {run_dir.name}):
        return None
    if recorded := [e for e in ledger[since + 1:] if e["event"] == "answer_unread"]:
        return recorded[-1]["stop"]  # a killed walk recorded it already: the same answer is named once
    engine_ledger.append_event(run_dir, {"event": "answer_unread", "at": _now(), "stop": standing["stop"]})
    return standing["stop"]


def unread_sentence(stop: str | None) -> str:
    """The sentence the result line's detail ends with when the answer to `stop` was read by no step; "" for None."""
    return f" Your instruction at the stop {stop} was not read by any step." if stop else ""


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


def repeated_stop(ledger: Sequence[Mapping], stop: str, need: str, named: Sequence[Mapping], step: str) -> bool:
    """Whether the stop `stop` of the call step `step` about to be recorded on the root run whose ledger is `ledger` is
    a repeated one (see the module docstring): `step` runs a build procedure (`BUILD_PROCEDURES`; the caller checks),
    `need` is `owner-decision`, the last two `stop_reached` events that are not `engine-updated` are at `stop` of
    `step`, and every finding of `named` and of the second of them occurs in the `named` of the first, so neither
    later entry named anything new."""
    if need != "owner-decision":
        return False
    stops = [e for e in ledger if e["event"] == "stop_reached" and e["stop"] != ENGINE_UPDATED][-2:]
    if len(stops) < 2 or any(e["stop"] != stop or e["step"] != step for e in stops):
        return False
    known = {one["finding"] for one in stops[0].get("named", [])}
    return all(one["finding"] in known for one in [*stops[1].get("named", []), *named])


def repeated_sentence(stop: str) -> str:
    """The sentence a repeated stop's detail ends with."""
    return (f" This is the third build entry in a row to reach the stop {stop} naming nothing new: raise one card "
            "for the owner; the run continues only with the owner's answer (--answer).")


def refuse_repeated(open_runs: Sequence[Path], replaced: Path | None, answer: str | None) -> None:
    """Raise `Refused` when a continue without `answer` would continue the open run that this call does not replace
    and whose last decisive event is a repeated `stop_reached`. With an answer it never raises."""
    if answer is not None or replaced is not None or not open_runs:
        return
    run_dir = open_runs[0]
    last = engine_ledger.last_decisive(engine_ledger.replay(run_dir / "events.jsonl"))
    if last is not None and last["event"] == "stop_reached" and "repeated" in last:
        raise engine_runs.Refused(f"{run_dir.name} stopped at {last['stop']} three build entries in a row naming "
                                  "nothing new: continue it only with the owner's answer (--answer)")


def run_inputs(run_dir: Path, procedure: Mapping, recorded: Mapping) -> dict:
    """`recorded` (the `run.json` inputs) plus each ledger input the procedure declares."""
    inputs = dict(recorded)
    declared = [name for name in LEDGER_INPUTS if name in procedure["inputs"]]
    if declared:
        ledger = engine_ledger.replay(Path(run_dir) / "events.jsonl")
        values = {"rounds": lambda: _visible_rounds(ledger),
                  "answers": lambda: _answers(_root_ledger(Path(run_dir))),
                  "documents": lambda: _documents(Path(run_dir)),
                  "stopped": lambda: _stopped(_root_ledger(Path(run_dir))),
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
