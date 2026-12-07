"""What each session worked and each delivery moved, folded from the event log's own rows (#2399).

A pure fold: it reads no clock or file and imports neither `view` nor `service`. Every interval comes from
a recorded row, so nothing samples a session's turn (ADR-console-110). Times are epoch milliseconds.

`fold(events, prior=None)` answers a `Fold` of two maps, session id to its intervals (ascending), each interval
a `(start_ms, end_ms)` where `end_ms` is None while the interval is open, and two maps that say whose they are:

- `Fold.working`: the session's working intervals. One opens at a `session.seen` row whose state is `working`
  (the row's own time) and closes at that session's next row that leaves it: a `session.seen` of another
  state, a `session.hook` whose transition (`sessions.hook_transition`) is not working (Stop, StopFailure,
  PermissionRequest, SessionEnd, an idle prompt; a Notification that keeps the state keeps it) or a
  `session.gone`. A hook is dated by its `received_ms` when it has one, else by its row's time. A repeated
  working reading adds nothing, a session that is working now has one open interval, and an end never
  precedes its start.
- `Fold.delivery`: the session's delivery-moving intervals. Each `delivery.seen` row's `moved_ms` counts from
  `moved_ms` to `moved_ms + deliveries.QUIET_AFTER_MS` (the span a run still reads as moving), and intervals
  that overlap or touch merge into one. A `delivery.gone` changes nothing: a run's movement outlives it.

- `Fold.issues`: the delivery-moving intervals again, by `(project, issue)` instead of by session: a `delivery.seen` row adds
  the same interval for each of its `issues` (the row's `project`, a str or None), whichever session runs the delivery, so
  a worker delivering a sprint's issue is the sprint's activity without being its manager.
- `Fold.managed`: session id to `(project, sprint id)` for a session a `session.seen` row names `<project> sprint <16 hex>`
  (`sprints.MANAGER_SESSION_NAME`, the row's `project` equal to that name's), the latest row winning. A takeover's earlier
  manager keeps its name, so its working time still belongs to the sprint after the sprint's current manager changes.

A row of another shape, and every other kind, changes nothing. The fold is incremental: folding `a + b`
equals folding `b` onto the fold of `a`, and `prior` is never altered.

`prune(fold, before_ms)` drops the intervals that ended before `before_ms`; an open interval stays, and a
session left with none leaves the map; `issues` is pruned the same way and `managed` keeps only the sessions that still have
an interval.
"""

from collections.abc import Iterable, Mapping
from typing import NamedTuple

from agent_tools.console import deliveries, sessions
from agent_tools.console.event_log import Event
from agent_tools.console.sprints import MANAGER_SESSION_NAME

Interval = tuple[int, int | None]


class Fold(NamedTuple):
    working: Mapping[str, tuple[Interval, ...]] = {}
    delivery: Mapping[str, tuple[Interval, ...]] = {}
    issues: Mapping[tuple[str | None, int], tuple[Interval, ...]] = {}
    managed: Mapping[str, tuple[str, str]] = {}


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _merged(intervals: list[Interval], start: int, end: int) -> list[Interval]:
    """`intervals` (closed, ascending, apart) with `(start, end)` added, overlapping or touching ones joined."""
    kept: list[Interval] = []
    for known_start, known_end in intervals:
        if known_end < start or end < known_start:
            kept.append((known_start, known_end))
        else:
            start, end = min(start, known_start), max(end, known_end)
    kept.append((start, end))
    return sorted(kept)


def fold(events: Iterable[Event], prior: Fold | None = None) -> Fold:
    prior = prior or Fold()
    working = {session_id: list(found) for session_id, found in prior.working.items()}
    moving = {session_id: list(found) for session_id, found in prior.delivery.items()}
    by_issue = {key: list(found) for key, found in prior.issues.items()}
    managed = dict(prior.managed)

    def close(session_id: str, end: int | None) -> None:
        found = working.get(session_id)
        if found and found[-1][1] is None and end is not None:
            found[-1] = (found[-1][0], max(end, found[-1][0]))

    def is_open(session_id: str) -> bool:
        found = working.get(session_id)
        return bool(found) and found[-1][1] is None

    for event in events:
        payload = event.payload
        if not isinstance(payload, dict) or not isinstance(payload.get("session_id"), str):
            continue
        session_id = payload["session_id"]
        if event.kind == deliveries.DELIVERY_SEEN:
            moved = payload.get("moved_ms")
            if _integer(moved):
                end = moved + deliveries.QUIET_AFTER_MS
                moving[session_id] = _merged(moving.get(session_id, []), moved, end)
                listed = payload.get("issues")
                project = event.project if isinstance(event.project, str) else None
                for named in listed if isinstance(listed, list) else ():
                    number = named.get("issue") if isinstance(named, dict) else None
                    if _integer(number):
                        by_issue[(project, number)] = _merged(by_issue.get((project, number), []), moved, end)
            continue
        at = sessions.at_ms(event.at)
        if at is None:
            continue
        if event.kind == sessions.GONE:
            close(session_id, at)
        elif event.kind == sessions.SEEN:
            name = payload.get("name")
            match = MANAGER_SESSION_NAME.fullmatch(name) if isinstance(name, str) else None
            if match and match["project"] == event.project:
                managed[session_id] = (match["project"], match["sprint"])
            state = payload.get("state")
            if state not in sessions.STATES:
                continue
            if state != sessions.WORKING:
                close(session_id, at)
            elif not is_open(session_id):
                working.setdefault(session_id, []).append((at, None))
        elif event.kind == sessions.HOOK:
            kind = payload.get("event")
            if kind not in sessions.HOOK_EVENTS:
                continue
            previous = sessions.WORKING if is_open(session_id) else sessions.IDLE
            if sessions.hook_transition(kind, payload, previous) != sessions.WORKING:
                received = payload.get("received_ms")
                close(session_id, received if _integer(received) else at)
    return Fold({session_id: tuple(found) for session_id, found in working.items() if found},
                {session_id: tuple(found) for session_id, found in moving.items() if found},
                {key: tuple(found) for key, found in by_issue.items() if found}, managed)


def prune(folded: Fold, before_ms: int) -> Fold:
    def kept(found: Mapping[str, tuple[Interval, ...]]) -> dict[str, tuple[Interval, ...]]:
        pruned = {session_id: tuple(span for span in spans if span[1] is None or span[1] >= before_ms)
                  for session_id, spans in found.items()}
        return {session_id: spans for session_id, spans in pruned.items() if spans}

    working, delivery = kept(folded.working), kept(folded.delivery)
    return Fold(working, delivery, kept(folded.issues),
                {session_id: sprint for session_id, sprint in folded.managed.items()
                 if session_id in working or session_id in delivery})
