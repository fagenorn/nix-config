"""Migrate a run's procedure copy to its source when the active commands refuse the copy.

`migrate(run_dir, source, table)` returns `Kept` (the copy checks and `lags` is false; nothing is written), `Migrated` or `Moved` (nothing is changed: the source
lacks the run's procedure, the ledger reaches another pending action through it, or the ledger does not replay through it and no step of it survives); a source
that is not a runnable set, as a new run's is judged, is refused. A copy that checks but has a stop re-entering another step than the source's `lags` and is
migrated too (issue 2301), else `Kept` where that would be `Moved`: the run continues on its copy. A migration appends `procedure_migrated {from, to, changed}`
(the sha256 of each `SHA256SUMS`; the `<procedure>/<step>`s whose `on` differs), renames the copy to `procedure-<from>/` and the staged `.procedure-next/` to
`procedure/`; `finish` completes a swap cut after its event or between renames.

A ledger that does not replay through the source (a step it recorded is renamed or gone) does not stop the run while the source still has its procedure: the
migration commits and appends `procedure_reentered {from, to, step, stood}` after `procedure_migrated` (ADR-delivery-027). `stood` is the step the run entered
last; `step` is that step when the source has it and the ledger replays from it (every earlier step's result is still there for its inputs), else the nearest
earlier entered step of the ledger that does. `engine_core` replays from the latest such event, so a continue re-enters there, and a step that mutates is
checked first as on any continue. Only a ledger that replays through the source to another pending action stays `Moved`, except that a run at a stop is not held
to that action: a continue re-enters it where `engine_core.reentry` puts it, so a ledger that reaches the same re-entry (step, visit, stale steps) or the same
stop (name and need) is migrated; so is a ledger whose pending command is that of a step the source retired (`FOLDED`), when the source's
pending action is the command of the step that took its work over (the `merge` of an outline-build copy, now in `implement`). A visit a kill left with
its outcome and never graded, whose outcome the source's step no longer maps (the `checks` outcomes of the look, ADR-delivery-056), is not graded in the source:
the migration appends `procedure_reentered` so that no visit before it is graded again, and the run re-enters at the step it stood in. The outcome is that of a
stored result no grade followed, of a pending visit's staged result a kill left unrecorded, or of a pending call whose child runs all ended or whose result
file was published; a group member is graded by its group, so its outcome is never held to a map of its own."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, replace
from pathlib import Path

from agent_tools.delivery import engine_check, engine_core, engine_ledger, engine_resume, engine_rounds, procedure_terms
from agent_tools.delivery.engine_commands import CommandTable
from agent_tools.delivery.engine_runs import load

STAGED = ".procedure-next"
FOLDED = {("outline-build", "merge"): "implement"}  # a step a procedure retired -> the step that took its work over


@dataclass(frozen=True)
class Kept: ...


@dataclass(frozen=True)
class Migrated:
    source: str
    target: str
    changed: tuple[str, ...]


@dataclass(frozen=True)
class Moved:
    reason: str


def digest(directory: Path) -> str | None:
    sums = directory / "SHA256SUMS"
    return hashlib.sha256(sums.read_bytes()).hexdigest() if sums.is_file() else None


def _walked(run_dir: Path, directory: Path, run: dict, reentered: dict | None = None) -> tuple[dict, dict, list[dict]]:
    """`directory`'s procedure, the run's inputs for it and the core's events of the ledger, `reentered` an event added."""
    from agent_tools.delivery import engine_shell  # engine_shell imports this module
    procedure = load(directory / f"{run['procedure']}.json")
    ledger = engine_ledger.replay(run_dir / "events.jsonl") + ([reentered] if reentered else [])
    events = engine_shell.core_events(run_dir, ledger, engine_core.group_ids(procedure))
    return procedure, engine_rounds.run_inputs(run_dir, procedure, run["inputs"]), events


def _pending(run_dir: Path, directory: Path, run: dict, reentered: dict | None = None) -> engine_core.Action:
    """The pending action the ledger reaches through `directory`'s procedure, `reentered` an event added to its end."""
    return engine_core.replay(*_walked(run_dir, directory, run, reentered)).action


def _same_continue(run_dir: Path, copy: Path, staged: Path, run: dict) -> bool:
    """Whether a continue of the run enters the same step through both procedures, as it does of a run at a stop."""
    return engine_core.reentry(*_walked(run_dir, copy, run)) == engine_core.reentry(
        *_walked(run_dir, staged, run))


def _folded(name: str, before: engine_core.Action, reached: engine_core.Action) -> bool:
    """Whether `before`, the command of a step the source retired, is the command `reached` of the step that took its work over:
    the same inputs under that step's own command and visit (issue 2811)."""
    return isinstance(before, engine_core.RunCommand) and isinstance(reached, engine_core.RunCommand) and (
        FOLDED.get((name, before.step)) == reached.step
        and replace(before, step=reached.step, visit=reached.visit, subcommand=reached.subcommand) == reached)


def lags(copy: Path, source: Path, name: str) -> bool:
    """Whether a stop of the copy's `name` procedure re-enters another step than the source's, so a copy that checks is not kept."""
    try:
        old, new = ({n: s["reenter"] for n, s in load(d / f"{name}.json")["stops"].items()} for d in (copy, source))
    except (OSError, ValueError, KeyError, TypeError):  # a source that is no procedure set is the caller's refusal
        return False
    return any(stop in new and new[stop] != old[stop] for stop in old)


def _reentry(run_dir: Path, staged: Path, run: dict, source: str, target: str) -> dict:
    """The `procedure_reentered` event that re-enters the run in the staged copy, or `CoreError` when no step survives.

    The steps tried are the step the run's last transition led to (the step it was pending at, a `decide` that never got an
    entry included, so a procedure that gained a step before the run's first one still resumes there), then the one the run
    entered last, then each earlier entered step, nearest first; the first the staged procedure has and the ledger replays
    from (no input of it is missing) is taken."""
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    entered = [e["step"] for e in ledger if e["event"] == "step_entered"]
    if not entered:
        raise engine_core.CoreError("the ledger entered no step to re-enter at")
    present = {step["id"] for step in load(staged / f"{run['procedure']}.json")["steps"]}
    led_to = [e.get("to") for e in ledger if e["event"] == "transition_taken"][-1:]
    for step in (each for each in dict.fromkeys([*led_to, *reversed(entered)]) if each in present):
        event ={"event": "procedure_reentered", "at": "", "from": source, "to": target, "step": step,
                 "stood": entered[-1]}
        try:
            _pending(run_dir, staged, run, event)
        except (engine_core.CoreError, KeyError):
            continue
        return event
    raise engine_core.CoreError("the ledger does not replay through the source, and no step it entered survives there")


def _ungradable(run_dir: Path, staged: Path, run: dict, reached: engine_core.Action) -> bool:
    """Whether a visit the ledger holds with an outcome and never graded has an outcome the staged step no longer maps:
    a continue would grade it there and fault, so the run re-enters instead.

    The outcomes held are those of a `result_stored` no grade followed (a kill came between); of a pending visit of
    `reached` whose result file and staged event a kill left with no `result_stored` (`engine_resume.adopt_staged` records
    it); and of a pending call, which a continue grades from the ends of the child runs its `call` events name when they
    all ended, or from its published result file (`engine_shell._call`). A group member's outcome is its group's to judge,
    so a member has no `on` map to hold it to."""
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    since = next((i + 1 for i in range(len(ledger) - 1, -1, -1) if ledger[i]["event"] == "procedure_reentered"), 0)
    procedure = load(staged / f"{run['procedure']}.json")
    steps = {step["id"]: step for step in procedure["steps"]}
    members = {member["step"] for name in engine_core.group_ids(procedure) for member in steps[name]["members"]}
    graded = {(e["step"], e["visit"]) for e in ledger[since:] if e["event"] == "outcome_graded"}
    held = [(e["step"], e["outcome"]) for e in ledger[since:]
            if e["event"] == "result_stored" and "outcome" in e and (e["step"], e["visit"]) not in graded]
    stored = {(e["step"], e["visit"]) for e in ledger if e["event"] == "result_stored"}
    for name, visit in engine_resume.pending_visits(reached):
        staged_result = (None if (name, visit) in stored or not (run_dir / "results" / f"{name}.{visit}.json").is_file()
                         else engine_ledger.staged_event(run_dir, name, visit))
        if staged_result is not None and "outcome" in staged_result:
            held.append((name, staged_result["outcome"]))
    if isinstance(reached, engine_core.RunCall) and (called := _call_outcome(run_dir, ledger, reached)) is not None:
        held.append((reached.step, called))
    return any(name in steps and name not in members and outcome not in steps[name].get("on", {})
               and outcome != procedure_terms.OUT_OF_BOUNDS for name, outcome in held)


def _call_outcome(run_dir: Path, ledger: list[dict], call: engine_core.RunCall) -> str | None:
    """The outcome a continue grades the pending `call` with, None while a child run is still to be walked."""
    if (published := engine_resume.published_ends(run_dir, ledger, call.step, call.visit)) is not None:
        return engine_core.call_outcome([entry["end"] for entry in published])
    named = engine_resume.named_children(ledger, call.step, call.visit)
    try:
        ends = [engine_resume.ended(engine_ledger.runs_root() / named[index]) for index in sorted(named)]
    except (OSError, engine_ledger.LedgerError):  # a child run that cannot be read is walked again
        return None
    return engine_core.call_outcome(ends) if ends and None not in ends else None


def _on(directory: Path) -> dict[str, object]:
    return {f"{path.stem}/{step['id']}": step.get("on")
            for path in directory.glob("*.json") if path.is_file() and not path.name.endswith(".reply.json")
            for step in load(path).get("steps", ())}  # the procedure files the checker reads, never a reply schema


def _swap(run_dir: Path, source: str) -> None:
    copy, kept = run_dir / "procedure", run_dir / f"procedure-{source}"
    if copy.exists():
        while kept.exists() and {p.name: p.read_bytes() for p in kept.iterdir()} != {p.name: p.read_bytes() for p in copy.iterdir()}:
            kept = run_dir / f"{kept.name}-again"  # a name another copy holds (the checksums do not cover every byte) is not reused
        shutil.rmtree(copy) if kept.exists() else copy.rename(kept)  # kept: the same bytes
    (run_dir / STAGED).rename(copy)


def finish(run_dir: Path) -> None:
    last = [e for e in engine_ledger.replay(run_dir / "events.jsonl") if e["event"] == "procedure_migrated"][-1:]
    if last and digest(run_dir / "procedure") != last[0]["to"]:
        if digest(run_dir / STAGED) != last[0]["to"]:
            raise engine_ledger.LedgerError(f"the procedure copy is not {last[0]['to']} and no staged copy is left")
        _swap(run_dir, last[0]["from"])


def migrate(run_dir: Path, source: Path, table: CommandTable) -> Kept | Migrated | Moved:
    from agent_tools.delivery import engine_shell  # engine_shell imports this module
    finish(run_dir)
    run, copy, staged = engine_ledger.read_run(run_dir), run_dir / "procedure", run_dir / STAGED
    name, reentered = run["procedure"], None
    if (checks := not engine_check.verdict(copy, table.project_ids(), caps=False)[1].get("refusals")) and not lags(copy, source, name):
        return Kept()
    try:
        load(copy / f"{name}.json")
    except ValueError:  # a copy that does not parse is not migrated: nothing is written and the caller's refusal stands
        return Kept()
    if source.is_dir() and any(source.glob("*.json")) and not (source / f"{name}.json").is_file():
        return Moved(f"the active procedures have no {name} procedure")
    shutil.rmtree(staged, ignore_errors=True)  # a staging a cut left before its event was appended
    try:
        engine_ledger.copy_procedures(source, staged)
        procedure = engine_shell._validate(staged, table, caps=True, entry=name, supplied=tuple(run["inputs"]))  # as a new run's is
        for needed in procedure["inputs"]:  # a built-in the run never recorded has no value for its walk
            if needed not in (*run["inputs"], *engine_rounds.LEDGER_INPUTS):
                raise engine_core.CoreError(f"the run recorded no input {needed}")
        try:
            before = _pending(run_dir, copy, run)
        except (engine_core.CoreError, KeyError) if not checks else ():  # a copy that does not check may not map what a grader now gives
            before = None  # it holds the run to no action: the source's walk below decides
        try:
            reached = _pending(run_dir, staged, run)
        except (engine_core.CoreError, KeyError):  # the ledger does not replay through the source: re-enter in it
            reentered = _reentry(run_dir, staged, run, digest(copy), digest(staged))
        else:
            if _ungradable(run_dir, staged, run, reached):  # the outcome of a visit a kill left ungraded is one the source retired
                reentered = _reentry(run_dir, staged, run, digest(copy), digest(staged))
            elif before is not None and before != reached and not _folded(name, before, reached) and not (isinstance(before, engine_core.Stop) and (  # a stop that re-enters elsewhere is held
                    replace(before, reenter=getattr(reached, "reenter", None)) == reached or _same_continue(run_dir, copy, staged, run))):
                raise engine_core.CoreError("the ledger reaches another pending action through the source")
    except BaseException as error:
        shutil.rmtree(staged, ignore_errors=True)
        if isinstance(error, (engine_core.CoreError, KeyError)):  # KeyError: a grade the source's groups do not hold
            return Kept() if checks else Moved(f"the ledger does not replay through the source ({error})" if isinstance(error, KeyError) else str(error))
        raise
    old, new = _on(copy), _on(staged)
    changed = sorted(step for step in old.keys() | new.keys() if old.get(step) != new.get(step))
    result = Migrated(digest(copy), digest(staged), tuple(changed))
    engine_ledger.append_event(run_dir, {"event": "procedure_migrated", "at": engine_shell._now(),
                                         "from": result.source, "to": result.target, "changed": changed})
    if reentered is not None:
        engine_ledger.append_event(run_dir, {**reentered, "at": engine_shell._now()})
    _swap(run_dir, result.source)
    return result
