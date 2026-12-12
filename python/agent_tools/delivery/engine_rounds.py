"""Review rounds: a round stop the engine continues itself, and the ledger inputs that carry the rounds.

Round stop. A stop that declares `round`, a `<step>.<member>` path naming a step of its procedure, never
ends a run. When the walk reaches it the shell records no `stop_reached`, writes no history line and does
not exit; `next_round` does this and the shell walks on:

1. It appends `review_round {stop, findings}`, `findings` being the member the path names of the latest stored
   result of its step (`results/<step>.<visit>.json`) keeping only its objects, or `[]` when that member is not a
   list (the ledger holds a list of objects only, so a string or number is dropped). It appends none when the
   ledger's last event already is a `review_round` of this stop, which a kill between the two appends left.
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
  from the run's root run (a child run follows its `run.json` `parent` up): the stop it answered (the last `stop_reached`
  before it), the owner's text and the findings that stop named.
- `root_dir`: the absolute path of the root run's directory (a child run follows its `run.json` `parent` up).
- `documents` (ADR-delivery-041): one `{"test", "behaviour"}` per test from the `documents` of every stored
  `prove-answer` result in the root run's family (the root run, then the child runs its `call` events name; within a run
  in ledger order), a later document of a test replacing an earlier one, an entry with a blank `test` or `behaviour`
  dropped, or `[]`. Each carries `text`, the test's row `text` in the latest `prove` result stored before its answer,
  so `fail-proof` applies it only while that text is unchanged; one with no `text` lives only in its own run.
- `accepted` (ADR-delivery-050): one `{"test", "head"}` per `failing` name of the latest `prove` result stored before a
  `prove-accepted` `transition_taken` with outcome `accepted`, when the latest `prove-fix` result before it has status
  `accepted`; `head` is that result's `commit`. The same family scan as `documents`, a later acceptance of a test replacing
  an earlier one, or `[]`. `fail-proof` stops applying an entry whose test file the fix changed.
- `trials`: the trial switches the run recorded on its first event `run_started` (`engine_trials.recorded`), every switch
  off for a run made before the record.
- `stopped`: the `stop` of the root run's last `stop_reached` not walked on (`engine-updated`, `engine-fault`), or `None` when it has none.
  A run is continued only from a stop, so inside a continued run it names the stop the owner continued from. A child run
  reads the last such stop before the first `call` event of the root that names it (or its ancestor), so a carried child
  (`engine_carry`) replays its recorded transitions on the value they were graded with. `answered` (2318): the stop the standing answer answered then.

Answer. `engine deliver --answer` continues a run whose last event is a `stop_reached` whose recorded `need` is
`owner-decision`, and `refuse_answer` refuses every other case under the creation lock (`Refused`, nothing written):
no open run, a run this call replaces, and a run not at such a stop (a `retry` or `nothing` stop included, and a stop
recorded `answerable: false`, which a continue without an answer takes). The answer rides on the `run_continued` the
continue appends; a procedure that declares no `answers` input, or a step that never reads it, does not refuse it.
`refuse_grant` (issue 2573) is the gate of `--grant` and of a plain continue of a spent landing round, read from the run copy's `grant` member (its docstring).

Standing answer. The answer of the root run's last answered `run_continued` stands until the root run's next
`stop_reached` (an `engine-updated` stop, which a run continues by reload, excepted) or its `run_done`:
`standing_answer` derives it from the root ledger on each launch, and `answer_section` is the paragraph `engine_shell`
appends to the brief of every agent step the run, or a child run of it, launches while it stands. When the root run
reaches its next `stop_reached` or `run_done` and no step of it, or of a child run its `call` events named, entered with
`answered` (a command listing `run.answers` in its `in` records it too; a carried child counts only the events after the
first `seen` of its `carry`), `record_unread` appends `answer_unread {stop, at}` just before it (so the stop stays the
last event) and `engine_shell` ends the result line's detail with `unread_sentence`. A run whose answer no step has read
(`unread_standing`) checks, before its first step and before an `each` call over no item, that the route from its pending
step has a reader (`route_reads`); with none it stops at the engine's stop `unread-answer` (need `owner-decision`) after
`record_unread`, and a plain continue walks on.

A procedure that declares no ledger input replays on its `run.json` inputs alone.

Named findings. A transition whose grader names restated findings (`Transition.named`) records them as
`transition_taken.named`, and the stop it reaches records them as `stop_reached.named` and ends its detail with
`named_sentence`. A stop reached through a `call` step names the findings of the last `stop_reached` of each child run
that call visit started (`stop_names`). A stop reached from a command step names the `named` list that step's stored
result holds (`verify-rounds` stores the failures a round repeats), so the `verify` stop names a repeated failure once.

Look (issue 2169). A stop reached from a command step whose stored result holds `look`, or through a `call` step whose last
child stop carries one, records it as `stop_reached.look` (`stop_look`); a stop with none records no member, and a request-made stop never carries one.

Repeated stop (ADR-delivery-041). The root run's `stop_reached` for a build entry (a `call` step that runs one of the
`BUILD_PROCEDURES`) is marked `repeated` (`repeated_stop`) when its need is `owner-decision`, the two `stop_reached`
events before it (not `engine-updated` ones) are at the same stop of the same step, and none of the findings it or the
second names is new. It keeps its stop name and need, carries `repeated` (`engine_ledger.REPEAT_ENTRIES`) in its event
and result line and ends its detail with `repeated_sentence`; `refuse_repeated` refuses a continue without `--answer`.
A stop declared not answerable is never marked repeated."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping, Sequence

from agent_tools.delivery import engine_core, engine_ledger, engine_runs, engine_stop, engine_trials
from agent_tools.delivery.engine_ledger import now as _now
from agent_tools.delivery.procedure_terms import PLACEHOLDER_RE, WALKED_ON

LEDGER_INPUTS = ("accepted", "answered", "answers", "documents", "root_dir", "rounds", "stopped", "trials")
ANSWER_STEP = "prove-answer"
PROVE_STEP = "prove"
BUILD_PROCEDURES = ("direct", "outline-build")


def _visible_rounds(ledger: Sequence[Mapping]) -> list[dict]:
    """Every round whose continue is recorded, as `{"round", "findings", "from", "until"}` (the module docstring's `rounds`)."""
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


def _family(run_dir: Path) -> list[Path]:
    """The root run of `run_dir`, then the child runs its `call` events name."""
    root = _lineage(run_dir)[-1]
    return [root] + [engine_ledger.runs_root() / e["child"] for e in engine_ledger.replay(root / "events.jsonl")
                     if e["event"] == "call"]


def _accepted(run_dir: Path) -> list[dict]:
    """The `{test, head}` of the family of `run_dir`'s root (module docstring), a later acceptance of a test replacing an earlier."""
    accepted: dict[str, dict] = {}
    for directory in _family(run_dir):
        stored: dict[str, dict] = {}
        for event in engine_ledger.replay(directory / "events.jsonl"):
            if event["event"] == "result_stored" and event["step"] in (PROVE_STEP, "prove-fix"):
                stored[event["step"]] = engine_runs.load(directory / event["result"])
            elif event["event"] == "transition_taken" and event["step"] == "prove-accepted" and event["outcome"] == "accepted":
                fix, failing = stored.get("prove-fix", {}), stored.get(PROVE_STEP, {}).get("failing")
                for name in failing if fix.get("status") == "accepted" and isinstance(failing, list) else []:
                    if isinstance(name, str) and isinstance(fix.get("commit"), str):
                        accepted[name] = {"test": name, "head": fix["commit"]}
    return list(accepted.values())


def _documents(run_dir: Path) -> list[dict]:
    """The documents of the family of `run_dir`'s root (module docstring); one without a `text` outlives only `run_dir`."""
    documents: dict[str, dict] = {}
    for directory in _family(run_dir):
        proof: Path | None = None
        for event in engine_ledger.replay(directory / "events.jsonl"):
            step = event["step"] if event["event"] == "result_stored" else None
            if step == PROVE_STEP:
                proof = directory / event["result"]
            elif step == ANSWER_STEP:
                held = engine_runs.load(directory / event["result"]).get("documents")
                rows = _proof_texts(proof)
                for one in held if isinstance(held, list) else []:
                    if not (isinstance(one, dict) and all(isinstance(one.get(key), str) and one[key].strip()
                                                          for key in ("test", "behaviour"))):
                        continue
                    if one["test"] in rows or directory.name == run_dir.name:
                        documents[one["test"]] = {**one, **({"text": rows[one["test"]]} if one["test"] in rows else {})}
                    else:
                        documents.pop(one["test"], None)
    return list(documents.values())


def _proof_texts(proof: Path | None) -> dict[str, str]:
    """The `text` of each row of the stored `prove` result at `proof` that carries a non-empty one."""
    rows = engine_runs.load(proof).get("tests") if proof is not None else None
    return {row["name"]: row["text"] for row in rows if isinstance(row, dict) and isinstance(row.get("name"), str)
            and isinstance(row.get("text"), str) and row["text"]} if isinstance(rows, list) else {}


def _stopped(ledger: Sequence[Mapping]) -> str | None:
    """The stop of the last `stop_reached` of `ledger` not walked on (`WALKED_ON`), `None` when there is none."""
    stops = [event["stop"] for event in ledger if event["event"] == "stop_reached" and event["stop"] not in WALKED_ON]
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


def _root_ledger(run_dir: Path) -> list[dict]:
    """The events of the root run of `run_dir`."""
    return engine_ledger.replay(_lineage(run_dir)[-1] / "events.jsonl")


def _called_from(run_dir: Path) -> list[dict]:
    """The root's events `stopped` and `answered` read: all of them for the root, those before the `call` that started a child."""
    lineage = _lineage(run_dir)
    ledger = engine_ledger.replay(lineage[-1] / "events.jsonl")
    names = [one.name for one in lineage[-2:-1]]  # the root's own child on the way down; none for the root itself
    started = next((i for i, e in enumerate(ledger) if e["event"] == "call" and e["child"] in names), len(ledger))
    return ledger[:started]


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


def standing_answer(run_dir: Path, ledger: Sequence[Mapping] | None = None) -> dict | None:
    """`{"stop", "text"}` of the root run's last answered `run_continued` when no `stop_reached` (not walked on, see
    `WALKED_ON`) and no `run_done` follows it, else None; a child run's `run_dir` reads its root run's ledger."""
    standing: dict | None = None
    stop: str | None = None
    for event in _root_ledger(run_dir) if ledger is None else ledger:
        if event["event"] == "stop_reached":
            if event["stop"] not in WALKED_ON:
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
    """Whether `ledger`, or a run its `call` events name (past the `before` events of a carried child), has `answered`."""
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
    """`standing_answer` of root run `run_dir` plus `since`, its `run_continued`'s index, while no step has read it."""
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


def route_reads(procedures_dir: Path, procedure: Mapping, start: str, no_items: bool = False) -> bool:
    """Whether a step reachable from step `start` of `procedure` reads an answer: an `agent` step, or one that lists
    `run.answers` in its `in`. The route follows `on` targets that are steps (a stop ends it, but a `round` stop goes on
    at its `reenter` step) and enters a `call` step's procedure, read from `procedures_dir`, at its first step and at
    each step its stops name in `again`. With `no_items`, the call `start` launches no child and takes only `done`."""
    seen: set[tuple[str | None, str]] = set()
    pending: list[tuple[str | None, Mapping, str]] = [(None, procedure, start)]
    while pending:
        name, document, step_id = pending.pop()
        if (name, step_id) in seen:
            continue
        seen.add((name, step_id))
        steps = {item["id"]: item for item in document["steps"]}
        step = steps[step_id]
        group = [step, *(steps[member["step"]] for member in step.get("members", ()))]
        if any(one["kind"] == "agent" or "run.answers" in one.get("in", ()) for one in group):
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
    `need` is `owner-decision`. A stop recorded `answerable: false` is refused too (continue it without `--answer`);
    otherwise what the procedure declares does not matter: an answer no step reads is allowed."""
    if not open_runs:
        raise engine_runs.Refused("--answer has no open run of the issue to continue")
    run_dir = open_runs[0]
    if replaced is not None:
        raise engine_runs.Refused(f"--answer cannot continue {run_dir.name}: this call replaces it")
    last = engine_ledger.last_decisive(engine_ledger.replay(run_dir / "events.jsonl"))
    if last is None or last["event"] != "stop_reached" or last.get("need") != "owner-decision":
        raise engine_runs.Refused(f"--answer needs a run stopped at a stop that needs your decision, and "
                                  f"{run_dir.name} is not")
    if last.get("answerable") is False:
        raise engine_runs.Refused(f"--answer cannot continue {run_dir.name}: its stop {last['stop']} takes no answer, "
                                  "continue it without one")


def _spent(ledger: Sequence[Mapping]) -> str:
    """The grants the run's granted continues spent, as `owner at checks, lead at land`, or `none`."""
    stop, found = None, []
    for event in ledger:
        if event["event"] == "stop_reached":
            stop = event["stop"]
        elif event["event"] == "run_continued" and "grant" in event:
            found.append(f"{event['grant']['by']} at {stop}")
    return ", ".join(found) or "none"


def refuse_grant(open_runs: Sequence[Path], replaced: Path | None, answer: str | None, grant: str | None) -> None:
    """Raise `Refused`, before anything is written, when the continue `answer` and `grant` (issue 2573) may not continue the open run.

    The run copy's `grant` member (`procedure_check`) decides, and a copy that declares none continues as today. A `grant`
    (`lead` or `owner`, with an `answer`) is accepted when the open run, not replaced, last stopped at a stop in `grant.stops`
    or at a `stopped-by-request` stop whose step is in `grant.stage`; any other stop is refused, naming it. Without a
    `grant`, an `answer` is refused where no answer is taken today and a grant buys one (a stop in `grant.stops` recorded
    `answerable: false`, a request stop of the stage), naming the grants already spent and `--grant lead|owner`; a continue
    of the stop that re-enters `grant.step` (a spent round's stop) is refused with or without an `answer`, since only a
    new grant may follow a failed round. Every other continue is left to `refuse_answer`."""
    if not open_runs or replaced is not None:
        if grant is not None:
            raise engine_runs.Refused("--grant has no open run of the issue to continue, or this call replaces it")
        return
    run_dir = open_runs[0]
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    last = engine_ledger.last_decisive(ledger)
    stopped = last is not None and last["event"] == "stop_reached"
    try:
        copy = json.loads((run_dir / "procedure" / f"{engine_ledger.read_run(run_dir)['procedure']}.json").read_text("utf-8"))
    except (ValueError, OSError, KeyError, engine_ledger.LedgerError):
        return  # a copy that cannot be read declares no grant: the caller's own checks end the run (superseded or refused)
    if not isinstance(copy, dict):
        return
    declared = copy.get("grant")
    if grant is not None and not stopped:
        raise engine_runs.Refused(f"--grant needs a run stopped at a stop, and {run_dir.name} is not")
    if not stopped:
        return
    name = last["stop"]
    requested = name == engine_stop.STOPPED_BY_REQUEST and bool(declared) and any(
        step["id"] == last["step"] and step["stage"] == declared["stage"] for step in copy["steps"])
    covered = bool(declared) and (name in declared["stops"] or requested)
    if grant is not None:
        if not covered:
            raise engine_runs.Refused(
                f"--grant cannot continue {run_dir.name}: its stop {name} takes no grant"
                + ("" if declared else ", its procedure copy declares none, so it continues as before"))
        return
    if not declared:
        return
    if answer is not None and covered and (requested or last.get("answerable") is False):
        raise engine_runs.Refused(
            f"--answer cannot continue {run_dir.name}: its stop {name} takes no answer; the grants already spent are "
            f"{_spent(ledger)}, and --grant lead|owner buys one more round")
    if copy["stops"].get(name, {}).get("reenter") == declared["step"] and name in declared["stops"]:
        raise engine_runs.Refused(
            f"{run_dir.name} stopped at {name}: its grant is spent ({_spent(ledger)}), so a plain continue would leave the round's "
            "commit unreviewed; continue it only with --answer <file> --grant lead|owner")

def repeated_stop(ledger: Sequence[Mapping], stop: str, need: str, named: Sequence[Mapping], step: str,
                  answerable: bool = True) -> bool:
    """Whether the stop `stop` of the build call step `step` (the caller checks) about to be recorded on the root run with
    ledger `ledger` is a repeated one: the module docstring's rule, with `named` the findings it names."""
    stops = [e for e in ledger if e["event"] == "stop_reached" and e["stop"] not in WALKED_ON][-2:]
    if not answerable or need != "owner-decision" or len(stops) < 2 or any(e["stop"] != stop or e["step"] != step for e in stops):
        return False
    known = {one["finding"] for one in stops[0].get("named", [])}
    return all(one["finding"] in known for one in [*stops[1].get("named", []), *named])


def repeated_sentence(stop: str) -> str:
    """The sentence a repeated stop's detail ends with."""
    return (f" This is the third build entry in a row to reach the stop {stop} naming nothing new: raise one card "
            "for the owner; the run continues only with the owner's answer (--answer).")


def refuse_repeated(open_runs: Sequence[Path], replaced: Path | None, answer: str | None) -> None:
    """Raise `Refused` when a continue without `answer` would continue the open run, not replaced, that stopped repeated."""
    last = engine_ledger.last_decisive(engine_ledger.replay(open_runs[0] / "events.jsonl")) if open_runs else None
    if answer is None and replaced is None and last is not None and "repeated" in last:  # only a stop_reached carries it
        raise engine_runs.Refused(f"{open_runs[0].name} stopped at {last['stop']} three build entries in a row naming "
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
                  "accepted": lambda: _accepted(Path(run_dir)),
                  "stopped": lambda: _stopped(_called_from(Path(run_dir))),
                  "answered": lambda: (standing_answer(Path(run_dir), _called_from(Path(run_dir))) or {}).get("stop"),
                  "trials": lambda: engine_trials.recorded(ledger),
                  "root_dir": lambda: str(_lineage(Path(run_dir))[-1].resolve())}
        inputs.update({name: values[name]() for name in declared})
    return inputs


def call_children(ledger: Sequence[Mapping], transition: engine_core.Transition) -> list[tuple[int, str]]:
    return sorted((e["index"], e["child"]) for e in ledger if e["event"] == "call" and (e["step"], e["visit"]) == (transition.step, transition.visit))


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
    found: list[dict] = []
    for _, child in call_children(ledger, transition):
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
    found = None
    for _, child in call_children(ledger, transition):
        stops = [e for e in engine_ledger.replay(engine_ledger.runs_root() / child / "events.jsonl")
                 if e["event"] == "stop_reached"]
        if stops and "look" in stops[-1]:
            found = stops[-1]["look"]
    return found


def named_sentence(named: Sequence[Mapping]) -> str:
    """The sentence that closes a stop's detail: each restated finding and what it restates, or empty."""
    return " " + "; ".join(f"{n['finding']} restates {n['restates']}" for n in named) + "." if named else ""


NOTES_EXCERPT = 400  # the characters of a blocked implementer reply's `notes` a stop's detail carries


def _blocked_notes(run_dir: Path, ledger: Sequence[Mapping], procedure: Mapping) -> str:
    """` The <step> step reported it is blocked: <notes>` when the last implementer step (a builder or a fixer, whatever
    its reply schema) that stored a reply since the last `stop_reached` of `ledger` answered `blocked` with notes (an
    excerpt of `NOTES_EXCERPT` characters, whitespace collapsed), else empty: a reply of an earlier stop is never
    quoted, and the command steps between the fixer and the stop (`merge-fixed`, `ci-fixed`) are passed over."""
    last = next((i for i in range(len(ledger) - 1, -1, -1) if ledger[i]["event"] == "stop_reached"), -1)
    roles = {s["id"]: s.get("role") for s in procedure["steps"]}
    stored = next((e for e in reversed(ledger[last + 1:])
                   if e["event"] == "result_stored" and roles.get(e["step"]) == "implementer"), None)
    held = engine_runs.load(Path(run_dir) / stored["result"]) if stored is not None else {}
    held = held if isinstance(held, Mapping) else {}
    notes = " ".join(str(held.get("notes", "")).split())
    if held.get("status") != "blocked" or not notes:
        return ""
    return f" The {stored['step']} step reported it is blocked: {notes[:NOTES_EXCERPT]}" + (
        "..." if len(notes) > NOTES_EXCERPT else "")


def blocked_sentence(run_dir: Path, ledger: Sequence[Mapping], procedure: Mapping,
                     transition: engine_core.Transition) -> str:
    """The sentence that closes the detail of a stop a fix step's blocked reply caused: the rule that reply's `notes`
    name it could not pass without changing, so the owner reads it without opening the stored reply. A call step's
    stop reads it from the last child run that visit's `call` events name; a child run that cannot be read adds
    nothing."""
    own = _blocked_notes(run_dir, ledger, procedure)
    children = call_children(ledger, transition)
    if own or not children:
        return own
    child_dir = engine_ledger.runs_root() / children[-1][1]
    try:
        events = engine_ledger.replay(child_dir / "events.jsonl")
        stops = [i for i, e in enumerate(events) if e["event"] == "stop_reached"]
        document = engine_runs.load(child_dir / "procedure" / f"{engine_ledger.read_run(child_dir)['procedure']}.json")
        return _blocked_notes(child_dir, events[:stops[-1]], document) if stops else ""
    except (OSError, ValueError, KeyError, engine_ledger.LedgerError):
        return ""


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
