"""The engine core: a pure function from a procedure and its events to the next action (#1510).

`replay(procedure, inputs, events)` walks a procedure that passed `engine check` and returns a `Replay`: the next
`Action` and every `Transition` taken. State is never stored; it is derived again from `events` on every call. The
core reads and writes nothing: the shell performs every side effect.

Inputs
    procedure  the parsed procedure document (never mutated).
    inputs     the run inputs, one value per name the procedure declares; a `run.<n>` path reads `inputs[n]`
               (never mutated).
    events     the ledger so far, oldest first, each a dict of one of three types (`EVENT_TYPES`):
                 {"type": "entered", "step": <id>}
                     the shell began the pending step.
                 {"type": "outcome", "step": <id>, "outcome": <name>,
                  "result": {...}, "head": <str>}
                     the pending step finished; `result` (default `{}`) is the step's reply members or command
                     result. An `<X>.<m>` path reads member `m` of the latest `outcome` result of step X. The
                     optional `head` is the repository head the result was produced at; `reentry` compares it
                     with the current one.
                 {"type": "continued", "step": <id>, "visit": <int> | None}
                     the run was continued at step X (see Continuing).
                 {"type": "reentered", "step": <id>, "visits": {<step>: <int>}}
                     the run's procedure was replaced by one the earlier events no longer replay through; the
                     walk starts again at step X (see Re-entry).
               A `decide` step publishes `{"verdict": <outcome>}` as its result each time it grades, so
               `<decide step>.verdict` is readable. Shell outcomes such as `no-reply`, `out-of-bounds` and
               `refused` are ordinary outcomes: they are followed through the step's `on`.

Actions (`Action`)
    RunCommand    run a `command` step (`visit` is the 1-based entry count); `model` names its `in` paths read from an
                  `agent` step, the model text a command line must not carry (issue 2165).
    StartSession  start an `agent` step's session.
    RunGroup      run a `group` step's members beside each other: `members` are the `RunCommand`/`StartSession` of
                  every member with no outcome yet this visit, in the group's `members` order.
    RunCall       run a `call` step's child procedure: `procedure`, `items` (the resolved `each` list as a tuple,
                  `None` for a call without `each`), `parallel` (default 1) and `args`.
    Stop          the run stopped at a named stop with its `need` and `reenter`.
    Done          the run finished.
    Every action that runs a step carries `args`: one `(path, value)` pair per entry of the step's
    `in`, in `in` order, resolved when the walk reaches the step.
    An `entered` event for the pending step does not change the action.

Visits
    An arrival is the walk reaching a `command`, `agent`, `decide`, `group` or `call` step within its visit bound (a
    group's members have none of their own); `decide` arrivals are recorded too. An action's `visit` is the count of
    every arrival of the step in the run, rewound ones included, so a number is never reused. Every entry of a step
    counts a visit. Entry `max_visits + 1` (`max_visits` defaults to 1) takes `on["exhausted"]` with no action and
    records `Transition(step, "exhausted", target, visit)` (every transition names the visit it left). A `decide` step
    grades `{path: value for path in in}` with `engine_graders.GRADERS[step["grader"]]` and follows the returned
    outcome; the transition carries the findings the grader's `drops` lists (`Transition.dropped`) and its `names` lists
    (`Transition.named`); no event is involved. A decide step reads `run.rounds` as `engine_graders.visible_rounds`
    shows it after the `continued` events walked so far.

Groups
    Entering a group counts a visit of the group and of every member (each member visit number is the member's total
    arrivals, never reused). A member past its own `max_visits` takes the outcome `exhausted` with no action; a `decide`
    member is graded at once and publishes `{"verdict": ...}` under its own id; a member that is a `call` raises
    `CoreError`. The members left run beside each other. The shell reports the group's `entered` first, then for each
    member in any order its `entered` and `outcome`; a member's `result` is stored under the member's own id. When no
    member waits, the group follows `pass` if every member outcome is in that member's `pass`, else `blocked`, and
    records `Transition(group, outcome, target)`. A group with no member to run is graded at once. `Replay.graded` lists
    every group grade, one `Graded(group, visit, outcome, target)` per graded visit, in order; it never holds
    `exhausted`, since a group past its bound is not graded. A `decide` step reads `None` for a member of a group
    member's result that is absent: no reply, a fired bound, a refusal or `exhausted` store none.

Continuing
    `continued(X, v)` rewinds the walk to the arrival of X's visit v: the visit counts, stored results, recorded heads
    and transitions return to their values at that arrival, which is then arrived at again under a new visit number
    without counting a visit (a `command`, `agent`, `group` or `call` step is pending and not entered; a `decide` step
    is graded again and the walk settles from its target). Rewinding to the pending arrival that has no `entered` event
    changes nothing. `continued(X, None)` enters X fresh and is valid only at a stop, except that `continued(X, None,
    granted=True)` is also valid while a step is pending: it discards the pending arrival as a rewind to it does (the
    visit counts, results, heads and transitions return to their values at that arrival, and its entered steps are owed
    a recheck) and settles at X, so the discarded step has `recheck` set when the walk reaches it again. The
    shell's `core_events` gives `granted` only with no visit; the core reads nothing else as a grant. A granted continue, pending step or not, clears every visit count (the numbers of later visits go on), so each grant's round has its own `max_visits` bounds, as after a re-entry. A rewind owes a check for every entered arrival it discards: `owed[step, args]` grows by those arrivals (keyed by the step and the arguments
    resolved at the arrival), shrinks by one at each later `entered` event of the same step and arguments and is never
    restored by a snapshot; `RunCommand.recheck` is true exactly for a pending `command` step, or a waiting `command`
    member of a pending group, with `mutates` true whose `owed` for its step is above zero; a group member entered in a
    discarded group arrival is owed too. `RunCall.recheck` is true exactly for a pending `call` step whose `owed` is
    above zero: the shell then checks the first visit of every mutating command in the call's child runs.
    `reentry(procedure, inputs, events, head)` answers where a continue should re-enter: the earliest stale result by
    arrival order (`live` and `read` are always stale, `head` is stale when the recorded head is absent, `head` is None
    or they differ, `run` never; only a step's latest outcome is judged), else the pending step, else the latest
    arrival of a step the stop declares `again` (its visit), else the stop's `reenter` step with its latest arrival's
    visit (None when never reached); a run at a stop declared `pinned` skips the stale rule and re-enters at the stop's
    `again` arrival or `reenter` step with an empty `stale` (the stop comes after an effect no earlier step may redo,
    such as a merge). `stale` lists every stale step in arrival order; a stale group member names its group and the
    group's visit, once. `again(procedure, inputs, events)` is that `again` arrival alone (None when there is none).

Re-entry
    The events before the latest `reentered` are not walked: they were made under another copy of the procedure. They
    count only for the steps the procedure still has: the latest `outcome` result of each stays readable and
    stale-checkable as an arrival of its own (its `visit` the event's, when it carries one), the `continued` events
    still count for `run.rounds`, and `visits[step]` (the highest visit the ledger recorded for the step, decides and
    group members included) sets the step's visit number, so a number is never reused; the `max_visits` bounds count
    again from the re-entry, as after a continue that rewinds to the first arrival. The walk then starts at the event's
    step, which must be a step of the procedure. A mutating `command` step or a `call` step the walk starts at (or
    reaches through `decide` steps) owes its check, as after a rewind (`recheck`), and so does each mutating `command`
    member of a group it opens. Past that start, a non-mutating `command` step reads `""` for the `began_from` of a
    mark (a `branch-head` step) with no result, and a `rereview-brief` step for a `head` its result lacks; no other.

Calls
    A call's items are the list `each` reads: every item is a string or a non-boolean integer (a child run input),
    checked before the action is returned. The shell reports `entered` then an `outcome` whose `result` is `{"items":
    [{"end": <end>, ...}, ...]}`, one entry per item (one entry for a call without `each`; a `sequential` call that
    halted reports the children that ran, the last one the only end that is not `done`). The outcome must be
    `call_outcome` of those ends: `done` when every end is `done` (and for no ends), else the first end that is not
    `done`, in list order. The result may carry other members beside `items` (those the call's `returns` names),
    readable as `<call>.<member>`.

`CoreError` is raised for: an event that is not a dict or whose type is not in `EVENT_TYPES`, at any position; a
`reentered` naming no step of the procedure; an `entered` naming a step but the pending one (for a pending group: the
group itself, then a waiting member), or a second `entered` for the same visit; an `outcome` naming a step but the
pending one, or before its `entered`; an `outcome` naming a pending group; any event once the run ended in a stop or
`done`; an `outcome` reporting `exhausted`; any outcome (reported, graded or `exhausted`) the step's `on` does not map;
a member outcome that is not a string; a `result` that is not a dict; an `in` path with no value when the walk reaches
the step (a decide's read of a group member's result and the two command reads named above excepted); entry
`max_visits + 2` of a step (a loop through `exhausted`); an `each` that is not a list or holds an item that is not a
string or an integer; a call outcome that disagrees with its ends or a call result without one entry per item; a group
member that is a `call` step; a `continued` after `done`, naming no step of the procedure or no step at all, naming an
arrival the current walk lacks, or with no visit while a step is pending; `reentry` on a run that reached `done`.

Later slices: waits."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from agent_tools.delivery import engine_graders
from agent_tools.delivery.engine_actions import Action, Done, Graded, Replay, RunCall, RunCommand, RunGroup, StartSession, Stop, Transition

EXHAUSTED = "exhausted"
EVENT_TYPES = ("entered", "outcome", "continued", "reentered")
CORE_KINDS = ("command", "agent", "decide", "group", "call")


class CoreError(ValueError):
    """The procedure, inputs and events do not describe a walk of the core.

    `graded` holds the group grades the walk reached before it raised, so the shell can still record them."""

    graded: tuple["Graded", ...] = ()


@dataclass
class _Pending:
    """The step the walk waits on: what has been entered, and for a group what each member did."""

    step: dict
    args: tuple[tuple[str, object], ...] = ()
    items: tuple[object, ...] | None = None
    waiting: dict[str, tuple[tuple[str, object], ...]] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)
    entered: set[str] = field(default_factory=set)


def call_outcome(ends: Sequence[str]) -> str:
    """`done` when every end is `done`, else the first end that is not, in list order."""
    return next((end for end in ends if end != "done"), "done")


def model_paths(step: Mapping, steps: Mapping[str, Mapping]) -> frozenset[str]:
    """The `in` paths of `step` read from an `agent` step of the procedure: model text, whatever it holds (issue 2165)."""
    return frozenset(path for path in step.get("in", [])
                     if steps.get(path.partition(".")[0], {}).get("kind") == "agent")


def _run_step(step: Mapping, visit: int, args: tuple[tuple[str, object], ...],
              recheck: bool, steps: Mapping[str, Mapping]) -> RunCommand | StartSession:
    if step["kind"] == "command":
        return RunCommand(step["id"], visit, step["command"], step.get("subcommand"), args, recheck,
                          model_paths(step, steps))
    return StartSession(step["id"], visit, step["role"], step["prompt"], step["reply"], args)


@dataclass(frozen=True)
class Reentry:
    step: str
    visit: int | None
    stale: tuple[str, ...]


@dataclass
class _Arrival:
    step: str
    visit: int
    snapshot: tuple[dict, dict, dict, int]
    args: tuple[tuple[str, object], ...] = ()
    entered: bool = False
    members: list[tuple[str, tuple[tuple[str, object], ...]]] = field(default_factory=list)


@dataclass
class _Walk:
    position: str
    pending: _Pending | None
    transitions: list[Transition]
    arrivals: list[_Arrival]
    produced: dict[str, tuple[int, int, object]]
    total: dict[str, int]
    owed: dict[tuple[str, str], int] = field(default_factory=dict)


def _owed_key(step: str, args: tuple[tuple[str, object], ...]) -> tuple[str, str]:
    return step, repr(args)


def _owes(step: Mapping, owed: Mapping[tuple[str, str], int]) -> bool:
    """Whether `step` is a mutating command that a rewind owes a check for."""
    return step["kind"] == "command" and step.get("mutates") is True and any(
        count > 0 and name == step["id"] for (name, _), count in owed.items())


def _walk(procedure: Mapping, inputs: Mapping[str, object], events: Sequence[Mapping],
          graded: list[Graded]) -> _Walk:
    steps = {item["id"]: item for item in procedure["steps"]}
    visits: dict[str, int] = {}
    total: dict[str, int] = {}
    results: dict[str, dict] = {}
    produced: dict[str, tuple[int, int, object]] = {}
    owed: dict[tuple[str, str], int] = {}
    transitions: list[Transition] = []
    arrivals: list[_Arrival] = []
    continues: list[Mapping] = []  # the `continued` events walked so far
    reentered = False  # set once a `reentered` event has started the walk (its own settle stays strict)
    members = {member["step"] for item in procedure["steps"] if item["kind"] == "group" for member in item["members"]}
    marks = {name for name, item in steps.items() if item.get("subcommand") == "branch-head"}

    def value(path: str) -> object:
        source, _, member = path.partition(".")
        table = inputs if source == "run" else results.get(source, {})
        if member not in table:
            raise CoreError(f"no value for {path!r}")
        return engine_graders.visible_rounds(table[member], len(continues)) if path == "run.rounds" else table[member]

    def absent_ok(path: str) -> object:
        source, _, member = path.partition(".")
        if source in members and member not in results.get(source, {}):
            return None
        return value(path)

    def follow(step: Mapping, outcome: str, visit: int, dropped: tuple[dict, ...] = (),
               named: tuple[dict, ...] = ()) -> str:
        target = step["on"].get(outcome) if isinstance(outcome, str) else None
        if target is None:
            raise CoreError(f"step {step['id']!r} does not map outcome {outcome!r}")
        transitions.append(Transition(step["id"], outcome, target, visit, dropped, named))
        return target

    def args_of(step: Mapping) -> tuple[tuple[str, object], ...]:
        quiet = step["kind"] == "command" and step.get("mutates") is not True

        def read(path: str) -> object:
            source, _, member = path.partition(".")
            skipped = reentered and member == "began_from" and source in marks - results.keys()
            gap = member == "head" and step.get("subcommand") == "rereview-brief" and member not in results.get(source, {})
            return "" if quiet and (skipped or gap) else value(path)
        return tuple((path, read(path)) for path in step.get("in", []))

    def grade_decide(step: Mapping) -> tuple[str, tuple[dict, ...], tuple[dict, ...]]:
        grader = engine_graders.GRADERS[step["grader"]]
        given = {path: absent_ok(path) for path in step.get("in", [])}
        outcome = grader.grade(given)
        results[step["id"]] = {"verdict": outcome}
        return outcome, grader.drops(given), grader.names(given)

    def grade_group(pending: _Pending) -> str:
        step = pending.step
        every = all(pending.outcomes[member["step"]] in member["pass"] for member in step["members"])
        outcome = "pass" if every else "blocked"
        visit = total[step["id"]]
        target = follow(step, outcome, visit)
        graded.append(Graded(step["id"], visit, outcome, target))
        return target

    def open_group(step: dict, args: tuple[tuple[str, object], ...]) -> _Pending:
        pending = _Pending(step, args)
        for member in step["members"]:
            owner = steps[member["step"]]
            name = owner["id"]
            visits[name] = visits.get(name, 0) + 1
            total[name] = total.get(name, 0) + 1
            if owner["kind"] not in ("command", "agent", "decide"):
                raise CoreError(f"group {step['id']!r} member {name!r} is a {owner['kind']!r} step")
            if visits[name] > owner.get("max_visits", 1):
                pending.outcomes[name] = EXHAUSTED
            elif owner["kind"] == "decide":
                pending.outcomes[name] = grade_decide(owner)[0]
            else:
                pending.waiting[name] = args_of(owner)
        return pending

    def resolve_items(step: Mapping) -> tuple[object, ...] | None:
        if "each" not in step:
            return None
        listed = value(step["each"])
        if not isinstance(listed, list):
            raise CoreError(f"{step['each']!r} of call {step['id']!r} is not a list")
        for item in listed:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise CoreError(f"item {item!r} of call {step['id']!r} is not a string or an integer")
        return tuple(listed)

    def settle(where: str) -> tuple[str, _Pending | None]:
        while where in steps:
            step = steps[where]
            visits[where] = visits.get(where, 0) + 1
            bound = step.get("max_visits", 1)
            if visits[where] > bound + 1:
                raise CoreError(f"step {where!r} entered {visits[where]} times, past its exhausted entry")
            total[where] = total.get(where, 0) + 1
            if visits[where] > bound:
                where = follow(step, EXHAUSTED, total[where])
                continue
            if step["kind"] not in CORE_KINDS:
                raise CoreError(f"step {where!r} is a {step['kind']!r} step, which the core does not run yet")
            snapshot = (dict(visits), dict(results), dict(produced), len(transitions))
            if step["kind"] == "decide":
                arrivals.append(_Arrival(where, total[where], snapshot))
                outcome, drops, named = grade_decide(step)
                where = follow(step, outcome, total[where], drops, named)
                continue
            args = args_of(step)
            arrivals.append(_Arrival(where, total[where], snapshot, args))
            if step["kind"] == "group":
                pending = open_group(step, args)
                if pending.waiting:
                    return where, pending
                where = grade_group(pending)
            elif step["kind"] == "call":
                return where, _Pending(step, args, resolve_items(step))
            else:
                return where, _Pending(step, args)
        return where, None

    def report(pending: _Pending, event: Mapping, current: _Arrival) -> str:
        """The step the walk moves to after the pending step's `outcome` event."""
        step = pending.step
        name = event["step"]
        outcome = event.get("outcome")
        if outcome == EXHAUSTED:
            raise CoreError(f"step {name!r} reported the reserved outcome {EXHAUSTED!r}")
        result = event.get("result", {})
        if not isinstance(result, dict):
            raise CoreError(f"result of {name!r} is not an object")
        if step["kind"] == "group":
            if not isinstance(outcome, str):
                raise CoreError(f"outcome of {name!r} is not a string")
            results[name] = result
            produced[name] = (len(arrivals) - 1, total[name], event.get("head"))
            pending.outcomes[name] = outcome
            del pending.waiting[name]
            return "" if pending.waiting else grade_group(pending)
        if step["kind"] == "call":
            wanted = 1 if pending.items is None else len(pending.items)
            entries = result.get("items")
            if step.get("sequential") and isinstance(entries, list) and not all(
                    isinstance(e, dict) and e.get("end") == "done" for e in entries[:-1]):
                raise CoreError(f"call {step['id']!r} is sequential and reported an item after one that did not end 'done'")
            halted = (step.get("sequential") and isinstance(entries, list) and 0 < len(entries) < wanted
                      and isinstance(entries[-1], dict) and entries[-1].get("end") != "done")
            if not isinstance(entries, list) or (len(entries) != wanted and not halted):
                raise CoreError(f"call {step['id']!r} must report {wanted} entries in 'items'")
            if not all(isinstance(entry, dict) and isinstance(entry.get("end"), str) for entry in entries):
                raise CoreError(f"call {step['id']!r} reported an entry without an 'end'")
            if call_outcome([entry["end"] for entry in entries]) != outcome:
                raise CoreError(f"call {step['id']!r} outcome {outcome!r} disagrees with its ends")
        results[step["id"]] = result
        produced[step["id"]] = (len(arrivals) - 1, current.visit, event.get("head"))
        return follow(step, outcome, current.visit)

    def rewind(arrival: _Arrival, then: str | None = None) -> tuple[str, _Pending | None]:
        index = arrivals.index(arrival)
        for later in arrivals[index:]:
            if later.entered:
                key = _owed_key(later.step, later.args)
                owed[key] = owed.get(key, 0) + 1
            for member, args in later.members:
                key = _owed_key(member, args)
                owed[key] = owed.get(key, 0) + 1
        seen, kept, made, length = arrival.snapshot
        visits.clear()
        visits.update(seen if then is None else {arrival.step: 1})  # a granted continue renews every visit bound
        visits[arrival.step] -= 1
        results.clear()
        results.update(kept)
        produced.clear()
        produced.update(made)
        del transitions[length:]
        del arrivals[index:]
        return settle(then or arrival.step)

    def continue_at(event: Mapping, position: str, pending: _Pending | None) -> tuple[str, _Pending | None]:
        if pending is None and position == "done":
            raise CoreError("event 'continued' after the run finished")
        step_id, visit = event.get("step"), event.get("visit")
        if not isinstance(step_id, str) or step_id not in steps:
            raise CoreError(f"continued names {step_id!r}, which is no step of the procedure")
        if event.get("granted") is True:
            visits.clear()  # each grant is a round of its own: the visit bounds count again, as after a re-entry
            if pending is not None:
                return rewind(arrivals[-1], step_id)
        if visit is None:
            if pending is not None:
                raise CoreError(f"continued without a visit while {pending.step['id']!r} is pending")
            return settle(step_id)
        arrival = next((a for a in arrivals if (a.step, a.visit) == (step_id, visit)), None)
        if isinstance(visit, bool):
            arrival = None
        if arrival is None:
            raise CoreError(f"continued to {step_id!r} visit {visit!r}, which the walk never reached")
        if pending is not None and arrival is arrivals[-1] and not arrival.entered:
            return position, pending
        return rewind(arrival)

    def owe(waiting: _Pending) -> None:
        """A step a re-entry starts at owes its check, as one a rewind discards does."""
        step = waiting.step
        if step["kind"] == "group":
            for member in step["members"]:
                owner = steps[member["step"]]
                if member["step"] in waiting.waiting and owner["kind"] == "command" and owner.get("mutates") is True:
                    key = _owed_key(member["step"], waiting.waiting[member["step"]])
                    owed[key] = owed.get(key, 0) + 1
        elif step["kind"] == "call" or (step["kind"] == "command" and step.get("mutates") is True):
            key = _owed_key(step["id"], waiting.args)
            owed[key] = owed.get(key, 0) + 1

    def start_over(earlier: Sequence[Mapping], event: Mapping) -> tuple[str, _Pending | None]:
        """Where a `reentered` event starts the walk; `earlier` are the events before it, which only leave their
        results and visit numbers."""
        target = event.get("step")
        if not isinstance(target, str) or target not in steps:
            raise CoreError(f"reentered names {target!r}, which is no step of the procedure")
        latest: dict[str, tuple[int, Mapping]] = {}
        for index, before in enumerate(earlier):
            if not isinstance(before, Mapping) or before.get("type") not in EVENT_TYPES:
                kind = before.get("type") if isinstance(before, Mapping) else before
                raise CoreError(f"unknown event type {kind!r}")
            if before["type"] == "continued":
                continues.append(before)
            elif before["type"] == "outcome" and before.get("step") in steps:
                if not isinstance(before.get("result", {}), dict):
                    raise CoreError(f"result of {before['step']!r} is not an object")
                latest[before["step"]] = (index, before)
        counted = event.get("visits", {})
        for name, count in (counted.items() if isinstance(counted, Mapping) else ()):
            if name in steps and isinstance(count, int) and not isinstance(count, bool) and count > 0:
                total[name] = count
        for _, before in sorted(latest.values(), key=lambda item: item[0]):
            name = before["step"]
            visit = before.get("visit") if isinstance(before.get("visit"), int) else total.get(name, 1)
            total[name] = max(total.get(name, 0), visit)
            arrivals.append(_Arrival(name, visit, ({name: 1}, dict(results), dict(produced), 0), (), True))
            results[name] = before.get("result", {})
            produced[name] = (len(arrivals) - 1, visit, before.get("head"))
        where, waiting = settle(target)
        if waiting is not None:
            owe(waiting)
        return where, waiting

    cut = max((index for index, event in enumerate(events)
               if isinstance(event, Mapping) and event.get("type") == "reentered"), default=None)
    if cut is None:
        position, pending = settle(procedure["steps"][0]["id"])
    else:
        position, pending = start_over(events[:cut], events[cut])
        events, reentered = events[cut + 1:], True
    for event in events:
        if not isinstance(event, Mapping) or event.get("type") not in EVENT_TYPES:
            kind = event.get("type") if isinstance(event, Mapping) else event
            raise CoreError(f"unknown event type {kind!r}")
        if event["type"] == "continued":
            continues.append(event)
            position, pending = continue_at(event, position, pending)
            continue
        if pending is None:
            raise CoreError(f"event {event['type']!r} after the run ended at {position!r}")
        name = event.get("step")
        group = pending.step["kind"] == "group"
        pending_id = pending.step["id"]
        if group and name != pending_id:
            if pending_id not in pending.entered:
                raise CoreError(f"event {event['type']!r} for {name!r} before the entered event of group {pending_id!r}")
            if not isinstance(name, str) or name not in pending.waiting:
                raise CoreError(f"event {event['type']!r} names {name!r}, which is not a waiting member of {pending_id!r}")
        elif name != pending_id:
            raise CoreError(f"event {event['type']!r} names {name!r}, pending step is {pending_id!r}")
        current = arrivals[-1]
        if event["type"] == "entered":
            if name in pending.entered:
                raise CoreError(f"step {name!r} entered twice in one visit")
            pending.entered.add(name)
            if name == pending_id:
                current.entered = True
                key = _owed_key(current.step, current.args)
            else:
                current.members.append((name, pending.waiting[name]))
                key = _owed_key(name, pending.waiting[name])
            if owed.get(key, 0) > 0:
                owed[key] -= 1
            continue
        if name not in pending.entered:
            raise CoreError(f"outcome for {name!r} before its entered event")
        if group and name == pending_id:
            raise CoreError(f"outcome for group {pending_id!r}: the group follows its members")
        where = report(pending, event, current)
        if group and where == "":
            continue
        position, pending = settle(where)

    return _Walk(position, pending, transitions, arrivals, produced, total, owed)


def replay(procedure: Mapping, inputs: Mapping[str, object], events: Sequence[Mapping]) -> Replay:
    graded: list[Graded] = []
    try:
        walk = _walk(procedure, inputs, events, graded)
    except CoreError as error:
        error.graded = tuple(graded)
        raise
    steps = {item["id"]: item for item in procedure["steps"]}
    transitions, pending = tuple(walk.transitions), walk.pending
    if pending is not None:
        step, visit = pending.step, walk.arrivals[-1].visit
        if step["kind"] == "group":
            members = tuple(
                _run_step(steps[member["step"]], walk.total[member["step"]], pending.waiting[member["step"]],
                          _owes(steps[member["step"]], walk.owed), steps)
                for member in step["members"]
                if member["step"] in pending.waiting
            )
            action: Action = RunGroup(step["id"], visit, members)
        elif step["kind"] == "call":
            owes = any(count > 0 and name == step["id"] for (name, _), count in walk.owed.items())
            action = RunCall(step["id"], visit, step["procedure"], pending.items, step.get("parallel", 1),
                             pending.args, owes)
        else:
            action = _run_step(step, visit, pending.args, _owes(step, walk.owed), steps)
    elif walk.position == "done":
        action = Done()
    else:
        stop = procedure["stops"][walk.position]
        action = Stop(walk.position, stop["need"], stop["reenter"])
    return Replay(action, transitions, tuple(graded))


def group_ids(procedure: Mapping) -> frozenset[str]:
    """The steps the core grades itself: the groups."""
    return frozenset(item["id"] for item in procedure["steps"] if item["kind"] == "group")


def result_visits(procedure: Mapping, inputs: Mapping[str, object], events: Sequence[Mapping]) -> dict[str, int]:
    """Step -> the visit whose result the walk holds for it after every rewind; a step with none is absent.

    A rewind returns the stored results to their values at the arrival it rewinds to, so a later visit of a step
    that the rewind discarded is not the one held."""
    return {name: visit for name, (_, visit, _) in _walk(procedure, inputs, events, []).produced.items()}


def again(procedure: Mapping, inputs: Mapping[str, object], events: Sequence[Mapping]) -> Reentry | None:
    """The latest arrival of a step the stop the walk is at declares `again`, with no stale step."""
    walk = _walk(procedure, inputs, events, [])
    if walk.pending is not None or walk.position not in procedure["stops"]:
        return None
    declared = procedure["stops"][walk.position].get("again", ())
    return next((Reentry(a.step, a.visit, ()) for a in reversed(walk.arrivals) if a.step in declared), None)


def reentry(procedure: Mapping, inputs: Mapping[str, object], events: Sequence[Mapping], head: str | None) -> Reentry:
    walk = _walk(procedure, inputs, events, [])
    if walk.pending is None and walk.position == "done":
        raise CoreError("a run that reached done has no re-entry point")
    steps = {item["id"]: item for item in procedure["steps"]}
    stale: list[tuple[str, int]] = []
    for step_id, (index, _visit, recorded) in sorted(
        walk.produced.items(), key=lambda item: (item[1][0], item[1][1], item[0])
    ):
        holds = steps[step_id]["holds"]
        if holds in ("live", "read") or (holds == "head" and (head is None or recorded != head)):
            arrival = walk.arrivals[index]
            if (arrival.step, arrival.visit) not in stale:
                stale.append((arrival.step, arrival.visit))
    names = tuple(name for name, _ in stale)
    pinned = walk.pending is None and bool(procedure["stops"][walk.position].get("pinned"))
    if stale and not pinned:
        return Reentry(stale[0][0], stale[0][1], names)
    if walk.pending is not None:
        return Reentry(walk.pending.step["id"], walk.arrivals[-1].visit, names)
    found = again(procedure, inputs, events)
    if found is not None:
        return Reentry(found.step, found.visit, () if pinned else names)
    target = procedure["stops"][walk.position]["reenter"]
    latest = next((a.visit for a in reversed(walk.arrivals) if a.step == target), None)
    return Reentry(target, latest, () if pinned else names)


def next_action(procedure: Mapping, inputs: Mapping[str, object], events: Sequence[Mapping]) -> Action:
    return replay(procedure, inputs, events).action
