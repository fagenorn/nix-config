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

A prefix is expanded once per engine state (issue 2549). Two prefixes that leave `engine_core._walk` in one state, in
`_state`'s terms, have the same continuations, so the later one is replayed no further. The search stays complete: a
prefix is skipped only when every edge it took that no walk has credited yet was also taken by an expanded prefix
of its state, which comes first in the breadth-first order, so every edge is credited to the same first walk as
without the merge.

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


def _reads(procedure: Mapping) -> tuple[tuple[str, str], ...]:
    """The `(step, member)` results the steps of `procedure` read: their `in` paths and `each` path."""
    paths = {
        tuple(path.split(".", 1))
        for item in procedure["steps"]
        for path in (*item.get("in", ()), *((item["each"],) if "each" in item else ()))
    }
    return tuple(sorted(paths))


def _state(procedure: Mapping, reads: tuple[tuple[str, str], ...], events: tuple[dict, ...],
           walk: engine_core._Walk) -> tuple:
    """What decides how the walk of a prefix goes on: what `engine_core._walk` holds after its events and reads
    from them. That is each step's total visit count, the step the walk waits on with its arguments and, for a group,
    what its members have reported, the owed checks, the latest result of each step member a step reads (a decide
    step's is its latest outcome), and whether a bound fired. A `continued` or `reentered` event, which only a
    caller's prefix holds, keys the whole prefix, because it rewinds or restarts the walk."""
    deciders = {item["id"] for item in procedure["steps"] if item["kind"] == "decide"}
    latest: dict[str, dict] = {}
    for event in events:
        if event["type"] == "outcome":
            latest[event["step"]] = event["result"]
    for taken in walk.transitions:
        if taken.step in deciders and taken.outcome != engine_core.EXHAUSTED:
            latest[taken.step] = {"verdict": taken.outcome}
    pending = walk.pending
    return (
        walk.position,
        None if pending is None else (
            pending.step["id"], repr(pending.args), repr(pending.items), tuple(sorted(pending.waiting)),
            tuple(sorted(pending.outcomes.items())), tuple(sorted(pending.entered))),
        tuple(sorted(walk.total.items())),
        tuple(sorted(walk.owed.items())),
        tuple(
            (step, member, json.dumps(latest[step].get(member, "<absent>"), sort_keys=True))
            for step, member in reads
            if step in latest
        ),
        any(event.get("outcome") == procedure_check.OUT_OF_BOUNDS for event in events),
        tuple(json.dumps(event, sort_keys=True) for event in events if event["type"] not in ("entered", "outcome")),
    )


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
    reads = _reads(procedure)
    expanded: dict[tuple, set[tuple[str, str]]] = {}
    queue: deque[tuple[dict, ...]] = deque([()])
    while queue and len(found) < len(wanted):
        events = queue.popleft()
        walk = engine_core._walk(procedure, inputs, list(events), [])
        taken_edges = {(taken.step, taken.outcome) for taken in walk.transitions}
        owed_edges = {edge for edge in taken_edges if edge in wanted and edge not in found}
        state = _state(procedure, reads, events, walk)
        if state in expanded and owed_edges <= expanded[state]:
            continue
        expanded.setdefault(state, set()).update(taken_edges)
        replayed = engine_core.replay(procedure, inputs, list(events))
        action = replayed.action
        if isinstance(action, (RunCommand, StartSession)):
            for outcome in outcomes[action.step]:
                for extra in alternatives(procedure, action.step, outcome, members):
                    result = result_with(procedure, action.step, outcome, schemas, extra)
                    queue.append(events + _reported(action.step, outcome, result))
            continue
        if isinstance(action, RunGroup):
            listed = [member.step for member in action.members]
            choices = [
                [(name, outcome, extra) for outcome in outcomes[name]
                 for extra in alternatives(procedure, name, outcome, members)]
                for name in listed
            ]
            for combination in itertools.product(*choices):
                reported = tuple(
                    event
                    for name, outcome, extra in combination
                    for event in _reported(name, outcome, result_with(procedure, name, outcome, schemas, extra))
                )
                queue.append(events + (_entered(action.step),) + reported)
            continue
        if isinstance(action, RunCall):
            entries = action.items if action.items is not None else (None,)
            for outcome in ("done",) if not entries else outcomes[action.step]:
                ends = ["done"] * len(entries) if outcome == "done" else [outcome] + ["done"] * (len(entries) - 1)
                result = {"items": [{"end": end, "item": item, "run": RUN} for end, item in zip(ends, entries)]}
                if outcome == "done":
                    owner = next(item for item in procedure["steps"] if item["id"] == action.step)
                    result.update({path.split(".", 1)[1]: path for path in owner.get("returns", [])})
                queue.append(events + _reported(action.step, outcome, result))
            continue
        end = "done" if isinstance(action, Done) else action.name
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
    credited = {**after_bound, **found}
    return Coverage(
        tuple(credited[key] for key in wanted if key in credited),
        tuple(key for key in wanted if key not in credited),
    )


def exhaustive_edges(
    procedure: Mapping,
    inputs: Mapping[str, object],
    outcomes: Mapping[str, tuple[str, ...]],
    schemas: Mapping[str, Mapping],
    members: Mapping[str, tuple[Mapping[str, object], ...]] | None = None,
    limit: int | None = None,
) -> Coverage:
    """The breadth-first search of `walk_edges` before it merged prefixes (issue 2549): every prefix is replayed and
    extended, so it is the reference the merge must credit the same walks as. It expands a command or agent step through
    `alternatives` and `result_with`, and raises naming the step on a group or call action, which it does not expand.
    With a `limit`, it raises naming the replay count once its replays pass it, instead of running on."""
    members = members or {}
    wanted = edges(procedure)
    found: dict[tuple[str, str], Walk] = {}
    after_bound: dict[tuple[str, str], Walk] = {}
    queue: deque[tuple[dict, ...]] = deque([()])
    replays = 0
    while queue and len(found) < len(wanted):
        events = queue.popleft()
        replays += 1
        if limit is not None and replays > limit:
            raise AssertionError(f"the exhaustive walk passed its limit of {limit} replays ({replays} made)")
        replayed = engine_core.replay(procedure, inputs, list(events))
        action = replayed.action
        if isinstance(action, (RunCommand, StartSession)):
            for outcome in outcomes[action.step]:
                for extra in alternatives(procedure, action.step, outcome, members):
                    result = result_with(procedure, action.step, outcome, schemas, extra)
                    queue.append(events + _reported(action.step, outcome, result))
            continue
        if isinstance(action, (RunGroup, RunCall)):
            raise AssertionError(f"the exhaustive walk does not expand the {type(action).__name__} step {action.step!r}")
        end = "done" if isinstance(action, Done) else action.name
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
    credited = {**after_bound, **found}
    return Coverage(
        tuple(credited[key] for key in wanted if key in credited),
        tuple(key for key in wanted if key not in credited),
    )


def describe(walk: Walk) -> str:
    edge = walk.edge
    reported = " ".join(f"{event['step']}={event['outcome']}" for event in walk.events if event["type"] == "outcome")
    return f"{edge.step}:{edge.outcome} -> {edge.target} | {reported} => {walk.end}"
