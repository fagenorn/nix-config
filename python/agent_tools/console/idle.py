"""Whether an idle manager is told to go on (#929): one pure decision over a folded sprint.

A sprint's manager is a background session. When it ends a turn with the sprint still having work
(it is idle, or at its usage limit), the console sends it one fixed sentence to go on, and after
too many such nudges without a report opens an item for the owner. This module only decides which;
the service sends the nudge and writes the rows `sprints` folds. It reads no clock, file or
environment (the caller passes every time in milliseconds), and `sprints` does not import it or
`view`. Its thresholds (`IDLE_AFTER_MS`, `RUN_STILL_MS`, `NUDGE_EVERY_MS`) name the instant each next flips to `clock_due`.

`has_work(state, waiting)` says whether the sprint needs its manager: `view.sprint_state(state,
None, waiting)[0]` is `STARTING` or `ON_TRACK`. It is quota-blind (three arguments) on purpose.

`next_step(state, waiting, session, active_ms, out, now_ms, forced=False, run_ms=None,
run_wait=False, answered_ms=None, moved_ms=None)` returns
`NUDGE`, `GIVE_UP` or `None` (do nothing). `session` is the manager's session (`sessions.SessionState`) or
None, `active_ms` the latest time, other than the session's own `last_at`, that shows the manager
active (the last movement of a run of its session, kept after the run ends, or the console's last
launch, nudge or wake of the sprint) or None, `out` whether the manager's profile is out of quota,
`run_ms` the latest movement of a delivery run of the manager's session that is still in progress
(ended or unseen runs do not count) or None (#974). `run_wait` is whether an in-progress run of the
manager's session reads a wait the console reads (CI on its pull request, a committing delivery, a
release step or the land lock, ADR-console-050, seen within the quiet window)
(#1381). `answered_ms` is the manager's latest working moment (a working reading of its session, from
`activity`) or None (#2399). `moved_ms` is the latest movement of any delivery or engine run of the sprint, whichever session
runs it (`view.sprint_progress`, ended runs included), or None (#2399); it counts only in rule 9.
The first rule that matches wins:

1. The sprint has no manager, the manager's state is not `STARTED`, or the sprint is stalled: `None`.
   The no-progress mark (`no_progress_at`, the owner's card) does not hold the step (#2418): a marked sprint is nudged as
   an unmarked one is, and rule 9 bounds it.
2. `has_work(state, waiting)` is false: `None`.
3. `session` is None or its state is not in `IDLE_STATES` (`idle`, `limit`): `None`.
4. `out`: `None`, forced or not.
5. `sprints.stated_hold(state, now_ms, helper_gone)` is not None (the report states a `paused` reason, or a
   `wait_until` that `now_ms` has not reached; #1380, and not a typed wait on a helper that is gone, `helper_gone`,
   the caller's `helper_wait.liveness` reading False, #2490: a gone helper ends the wait): `None`, forced or not, so
   neither the nudge nor the no-progress card comes while the manager has said it is waiting or paused. Rules 6 to 10
   still apply once the wait ends, so the nudge comes at the first check they allow.
6. Unless `forced`: `now_ms - max(session.last_at, active_ms or 0)` is under `IDLE_AFTER_MS`:
   `None`.
7. Unless `forced`: `run_ms` is set and either under `RUN_STILL_MS` old or `run_wait` is true:
   `None`. A manager waiting on its own delivery is waiting on purpose; one step of a delivery can
   run long with no journal row, and a delivery waiting on CI, a commit, a release step or the land
   lock waits however long that takes, so neither a nudge nor the give-up of rule 9 follows.
8. Unless `forced`: `idle_nudged_at` is set and `NUDGE_EVERY_MS` have not passed since it: `None`.
9. `idle_nudges >= LIMIT`: `GIVE_UP` (`None` when the sprint is already marked: no second `manager.no_progress` row, #2418), unless `idle_nudged_at` is set and `answered_ms` or `run_ms` comes after it
   (the manager answered the last nudge, a delivery of its session moved since, or `moved_ms`, work of the sprint's issues
   by another session or an engine run, did): then `NUDGE`, so a manager that answers every nudge, or a sprint whose work
   moves, never raises the no-progress card (#2399); a marked sprint keeps that `NUDGE` too.
10. `NUDGE`.

`last_moved(events, moved=None)` folds `delivery.seen` rows into a dict of session id to the largest
`moved_ms` any row of that session carried. A row whose payload is not a dict, whose `session_id`
is not a string or whose `moved_ms` is not an int (a bool is not) changes nothing, and so does every
other kind, `delivery.gone` included: a run's movement outlives the run. Folding `a + b` equals
folding `b` onto the fold of `a`.
"""

from collections.abc import Iterable, Mapping

from agent_tools.console import clock_due, deliveries, sessions, sprints, view
from agent_tools.console.event_log import Event
from agent_tools.console.sessions import SessionState
from agent_tools.console.sprints import SprintState

IDLE_AFTER_MS = 300_000
NUDGE_EVERY_MS = 600_000
RUN_STILL_MS = 1_800_000
LIMIT = 3
NUDGE = "nudge"
GIVE_UP = "give_up"
IDLE_STATES = (sessions.IDLE, sessions.LIMIT)


def has_work(state: SprintState, waiting: int) -> bool:
    return view.sprint_state(state, None, waiting)[0] in (sprints.STARTING, sprints.ON_TRACK)


def next_step(state: SprintState, waiting: int, session: SessionState | None,
              active_ms: int | None, out: bool, now_ms: int, forced: bool = False,
              run_ms: int | None = None, run_wait: bool = False,
              answered_ms: int | None = None, moved_ms: int | None = None,
              helper_gone: bool = False) -> str | None:
    manager = state.manager
    if manager is None or manager.state != sprints.STARTED or state.stalled is not None:
        return None
    if not has_work(state, waiting):
        return None
    if session is None or session.state not in IDLE_STATES:
        return None
    if out:
        return None
    if sprints.stated_hold(state, now_ms, helper_gone) is not None:
        return None
    if not forced:
        if not clock_due.reaches(now_ms, max(sprints._ms(session.last_at), active_ms or 0), IDLE_AFTER_MS):
            return None
        if run_ms is not None and (run_wait or not clock_due.reaches(now_ms, run_ms, RUN_STILL_MS)):
            return None
        if state.idle_nudged_at is not None \
                and not clock_due.reaches(now_ms, sprints._ms(state.idle_nudged_at), NUDGE_EVERY_MS):
            return None
    if state.idle_nudges >= LIMIT:
        nudged = sprints._ms(state.idle_nudged_at) if state.idle_nudged_at is not None else None
        # a manager that answered the last nudge, or work that moved since it, is going on: nudge it again
        if nudged is not None and any(ms is not None and ms > nudged for ms in (answered_ms, run_ms, moved_ms)):
            return NUDGE
        return None if state.no_progress_at is not None else GIVE_UP
    return NUDGE


def last_moved(events: Iterable[Event], moved: Mapping[str, int] | None = None) -> dict[str, int]:
    folded = dict(moved or {})
    for event in events:
        if event.kind != deliveries.DELIVERY_SEEN or not isinstance(event.payload, dict):
            continue
        session_id, moved_ms = event.payload.get("session_id"), event.payload.get("moved_ms")
        if isinstance(session_id, str) and isinstance(moved_ms, int) \
                and not isinstance(moved_ms, bool):
            folded[session_id] = max(folded.get(session_id, moved_ms), moved_ms)
    return folded
