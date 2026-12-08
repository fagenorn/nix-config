"""Generated edge walks over the engine core (#1510, decision P4 of its plan).

`walk_edges` searches, breadth first, the event sequences a procedure can
produce, driving the real `engine_core.replay` for every prefix. A prefix whose
action runs a step is extended by the step's `entered` event and one `outcome`
event per outcome the checker says the step can produce, each carrying a reply
that conforms to the step's reply schema (`reply_errors` refuses one that does
not, so no edge is credited to a reply the schema rejects); a prefix that ends in
a stop or `done` is a terminal walk. Each edge, a `(step id, outcome)` key of a
core step's `on` map, gets the first terminal walk that takes it (a step mapping `out-of-bounds` is also walked through
it, with the result the shell stores for a fired bound; a walk through a fired bound is credited to an ordinary edge
only when no walk that fires none takes that edge, so it never stands in for an ordinary route but still credits an
edge reachable only after a bound, such as a recovery step); an edge no
terminal walk takes is reported in `Coverage.unwalked`, never dropped.

A call that ends `done` also carries, for each path of its step's `returns`, the bare member valued with the path
string (as `result_for` values a string member); a stopped call stores only its `items`.

`no-reply` is the shell's outcome when no valid reply came back, so its event
carries the empty result `{}` the shell stores, not a sampled reply.

Later slices (#1517) reuse `edges`, `step_outcomes`, `reply_schemas`,
`walk_edges` and `describe` to walk further step kinds.
"""

from __future__ import annotations

import itertools
import json
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from agent_tools.delivery import engine_core, procedure_check, procedure_terms
from agent_tools.delivery.engine_core import (
    CORE_KINDS,
    Done,
    RunCall,
    RunCommand,
    RunGroup,
    StartSession,
    Stop,
    Transition,
)


@dataclass(frozen=True)
class Walk:
    edge: Transition
    events: tuple[dict, ...]
    transitions: tuple[Transition, ...]
    end: str


@dataclass(frozen=True)
class Coverage:
    walks: tuple[Walk, ...]
    unwalked: tuple[tuple[str, str], ...]


def edges(procedure: Mapping) -> tuple[tuple[str, str], ...]:
    return tuple(
        (item["id"], outcome)
        for item in procedure["steps"]
        if item["kind"] in CORE_KINDS and "on" in item
        for outcome in item["on"]
    )


def step_outcomes(directory: Path, name: str) -> dict[str, tuple[str, ...]]:
    result = procedure_check.check_directory(directory, procedure_terms.load_commands())
    if result.refusals:
        raise AssertionError("procedure refused:\n" + "\n".join(str(refusal) for refusal in result.refusals))
    resolved = result.resolved[name]
    doc = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    return {
        item["id"]: procedure_check.outcomes_of(item, resolved)
        + ((procedure_check.OUT_OF_BOUNDS,) if procedure_check.OUT_OF_BOUNDS in item.get("on", {}) else ())
        for item in doc["steps"]
        if item["kind"] in ("command", "agent", "call")
    }


def reply_schemas(directory: Path, name: str) -> dict[str, dict]:
    doc = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    return {
        item["id"]: json.loads((directory / item["reply"]).read_text(encoding="utf-8"))
        for item in doc["steps"]
        if item["kind"] == "agent"
    }


def sample(schema: Mapping) -> object:
    """A smallest value of a reply schema's subset: enum, string, integer, number, boolean, array, object."""
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema["type"]
    if kind == "object":
        return {member: sample(schema["properties"][member]) for member in schema.get("required", [])}
    if kind == "array" and "items" in schema:
        return [sample(schema["items"])]
    return {"string": "x", "integer": 0, "number": 0, "boolean": False, "array": []}[kind]


def reply_errors(schema: Mapping, value: object, where: str = "reply") -> list[str]:
    """What keeps `value` from conforming to the schema subset `sample` draws from; empty when it conforms."""
    if "enum" in schema:
        return [] if value in schema["enum"] else [f"{where}: {value!r} is not in the enum"]
    kinds = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
    kind = schema["type"]
    if not isinstance(value, kinds[kind]) or (kind in ("integer", "number") and isinstance(value, bool)):
        return [f"{where}: {value!r} is not a {kind}"]
    errors: list[str] = []
    if kind == "object":
        errors += [f"{where}.{member}: missing" for member in schema.get("required", []) if member not in value]
        for member, member_schema in schema.get("properties", {}).items():
            if member in value:
                errors += reply_errors(member_schema, value[member], f"{where}.{member}")
    if kind == "array" and "items" in schema:
        for index, item in enumerate(value):
            errors += reply_errors(schema["items"], item, f"{where}[{index}]")
    return errors


def result_for(procedure: Mapping, step_id: str, outcome: str, schemas: Mapping[str, Mapping]) -> dict:
    owner = next(item for item in procedure["steps"] if item["id"] == step_id)
    if outcome == procedure_check.OUT_OF_BOUNDS:
        return {"bound": "wall-time"}
    if owner["kind"] != "agent":
        return {"verdict": outcome}
    if outcome == procedure_check.NO_REPLY:
        return {}
    schema = schemas[step_id]
    prefix = f"{step_id}."
    result = sample(schema)
    for item in procedure["steps"]:
        for path in item.get("in", []):
            member = path[len(prefix) :]
            if path.startswith(prefix) and schema["properties"].get(member, {}).get("type") == "string":
                result[member] = path
    result[owner["outcome_from"]] = outcome
    errors = reply_errors(schema, result)
    if errors:
        raise AssertionError(f"the generated reply of {step_id!r} breaks its schema: {errors}")
    return result


def result_with(procedure: Mapping, step_id: str, outcome: str, schemas: Mapping[str, Mapping],
                extra: Mapping[str, object]) -> dict:
    """`result_for` with one alternative's members merged in; an agent's reply keeps its outcome and its schema."""
    result = result_for(procedure, step_id, outcome, schemas)
    owner = next(item for item in procedure["steps"] if item["id"] == step_id)
    if owner["kind"] != "agent":
        return {**result, **extra}
    if outcome in (procedure_check.NO_REPLY, procedure_check.OUT_OF_BOUNDS):
        return result
    if owner["outcome_from"] in extra:
        raise AssertionError(f"the alternative of {step_id!r} names its outcome member {owner['outcome_from']!r}")
    result = {**result, **extra}
    errors = reply_errors(schemas[step_id], result)
    if errors:
        raise AssertionError(f"the alternative of {step_id!r} breaks its schema: {errors}")
    return result


def alternatives(procedure: Mapping, step_id: str, outcome: str,
                 members: Mapping[str, tuple[Mapping[str, object], ...]]) -> tuple[Mapping[str, object], ...]:
    owner = next(item for item in procedure["steps"] if item["id"] == step_id)
    if owner["kind"] == "agent" and outcome in (procedure_check.NO_REPLY, procedure_check.OUT_OF_BOUNDS):
        return ({},)
    return members.get(step_id, ({},))


RUN = "1-20261121T000000Z-aaaa"


def _entered(step: str) -> dict:
    return {"type": "entered", "step": step}


def _reported(step: str, outcome: str, result: dict) -> tuple[dict, dict]:
    return _entered(step), {"type": "outcome", "step": step, "outcome": outcome, "result": result}


def walk_edges(
    procedure: Mapping,
    inputs: Mapping[str, object],
    outcomes: Mapping[str, tuple[str, ...]],
    schemas: Mapping[str, Mapping],
    members: Mapping[str, tuple[Mapping[str, object], ...]] | None = None,
) -> Coverage:
    """`members` gives a command or agent step, or a waiting group member, the result members its readers name,
    one alternative per route to walk; an agent's alternative never reaches its `no-reply` or `out-of-bounds`."""
    members = members or {}
    wanted = edges(procedure)
    found: dict[tuple[str, str], Walk] = {}
    after_bound: dict[tuple[str, str], Walk] = {}

    def successors(events: tuple[dict, ...], action: object) -> list[tuple[dict, ...]] | None:
        """The prefixes that extend `events` by what the running `action` can report; None when the action ends the run."""
        if isinstance(action, (RunCommand, StartSession)):
            return [events + _reported(action.step, outcome, result_with(procedure, action.step, outcome, schemas, extra))
                    for outcome in outcomes[action.step]
                    for extra in alternatives(procedure, action.step, outcome, members)]
        if isinstance(action, RunGroup):
            choices = [
                [(name, outcome, extra) for outcome in outcomes[name]
                 for extra in alternatives(procedure, name, outcome, members)]
                for name in (member.step for member in action.members)
            ]
            return [
                events + (_entered(action.step),) + tuple(
                    event
                    for name, outcome, extra in combination
                    for event in _reported(name, outcome, result_with(procedure, name, outcome, schemas, extra))
                )
                for combination in itertools.product(*choices)
            ]
        if isinstance(action, RunCall):
            entries = action.items if action.items is not None else (None,)
            extended = []
            for outcome in ("done",) if not entries else outcomes[action.step]:
                ends = ["done"] * len(entries) if outcome == "done" else [outcome] + ["done"] * (len(entries) - 1)
                result = {"items": [{"end": end, "item": item, "run": RUN} for end, item in zip(ends, entries)]}
                if outcome == "done":
                    owner = next(item for item in procedure["steps"] if item["id"] == action.step)
                    result.update({path.split(".", 1)[1]: path for path in owner.get("returns", [])})
                extended.append(events + _reported(action.step, outcome, result))
            return extended
        return None

    def credit(events: tuple[dict, ...], replayed: engine_core.Replay) -> None:
        """Credit each edge the run that ended at `replayed` took and no earlier walk took."""
        end = "done" if isinstance(replayed.action, Done) else replayed.action.name
        fired = any(event.get("outcome") == procedure_check.OUT_OF_BOUNDS for event in events)
        for taken in replayed.transitions:
            key = (taken.step, taken.outcome)
            if key not in wanted or key in found:
                continue
            walk = Walk(taken, events, replayed.transitions, end)
            if fired and taken.outcome != procedure_check.OUT_OF_BOUNDS:
                after_bound.setdefault(key, walk)
            else:
                found[key] = walk

    def finish(events: tuple[dict, ...]) -> None:
        """Take the first outcome of each step from `events` to a stop or `done`, one walk through the edges it took."""
        while True:
            replayed = engine_core.replay(procedure, inputs, list(events))
            extended = successors(events, replayed.action)
            if extended is None:
                return credit(events, replayed)
            events = extended[0]

    # What the rest of a walk depends on: how often each step was entered and what each step an `in` list reads last
    # reported. A prefix that reaches a state an earlier prefix reached has the same walks after it, so it is not
    # extended again; the edges it took that no walk took yet are credited by finishing it once (a graded outcome
    # reads only what an `in` list names, so the key holds nothing else).
    read = {path.split(".", 1)[0] for item in procedure["steps"] for path in item.get("in", []) if "." in path}
    states: set[tuple] = set()

    def state(events: tuple[dict, ...], action: object) -> tuple:
        visits: dict[str, int] = {}
        last: dict[str, str] = {}
        for event in events:
            if event["type"] == "entered":
                visits[event["step"]] = visits.get(event["step"], 0) + 1
            elif event["step"] in read:
                last[event["step"]] = json.dumps([event["outcome"], event["result"]], sort_keys=True)
        fired = any(event.get("outcome") == procedure_check.OUT_OF_BOUNDS for event in events)
        return repr(action), tuple(sorted(visits.items())), tuple(sorted(last.items())), fired

    queue: deque[tuple[dict, ...]] = deque([()])
    while queue and len(found) < len(wanted):
        events = queue.popleft()
        replayed = engine_core.replay(procedure, inputs, list(events))
        extended = successors(events, replayed.action)
        if extended is None:
            credit(events, replayed)
            continue
        key = state(events, replayed.action)
        if key in states:
            if any((taken.step, taken.outcome) in wanted and (taken.step, taken.outcome) not in found
                   and (not key[3] or (taken.step, taken.outcome) not in after_bound) for taken in replayed.transitions):
                finish(events)
            continue
        states.add(key)
        queue.extend(extended)
    credited = {**after_bound, **found}
    return Coverage(
        tuple(credited[key] for key in wanted if key in credited),
        tuple(key for key in wanted if key not in credited),
    )


def describe(walk: Walk) -> str:
    edge = walk.edge
    reported = " ".join(f"{event['step']}={event['outcome']}" for event in walk.events if event["type"] == "outcome")
    return f"{edge.step}:{edge.outcome} -> {edge.target} | {reported} => {walk.end}"
