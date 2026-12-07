"""The moments the desk's rows are read against (#2303): one derived view for each, shared by the view and page tests."""
import dataclasses

from agent_tools.console.movement import SessionMovement
from agent_tools.console.view import derive_view

from .test_console_engine_runs import LAST_AT, LIVE, bare_state
from .test_console_sprint_engine import engine_state
from .test_console_view import A, MIN, NAME, R, iso, moving, open_item, reported, session, started, state, with_manager

NOW = R + 20 * MIN
TITLES = {"p00": {4: "Resume the import", 5: "Retry on a crash", 6: "Keep a checkpoint"}}
STATED_UNTIL = iso(R + 120 * MIN)
MOVING_ISSUES = (4, 5, 6)
WAIT_REASON = "the project's online checks have not started"


def _running(issues=MOVING_ISSUES):
    return [engine_state("sprint-moving.jsonl", LIVE, issue=issue) for issue in issues]


def _view(sprint_state, **extra):
    return derive_view([state("p00", 1)], sprints={A: sprint_state}, now_ms=NOW,
                       issue_titles=TITLES, engine_runs=_running(), **extra)


def moment_1(**extra) -> dict:
    """A manager that stated a wait-until while three runs move, with no card open."""
    base = reported(with_manager(started(A)), R)
    stated = dataclasses.replace(base, report=dataclasses.replace(base.report, wait_until=STATED_UNTIL))
    return _view(stated, **extra)


def moment_2(**extra) -> dict:
    """Two open owner cards while three runs move."""
    records = {("p00", "k1"): open_item("p00", "k1", 4), ("p00", "k2"): open_item("p00", "k2", 5)}
    return _view(reported(with_manager(started(A)), R), records=records, **extra)


def moment_3(answered=False, **extra) -> dict:
    """One owner card open, the first-priority run stopped at code unmet, nothing moving, the manager quiet two hours."""
    stopped = bare_state(project="p00", issue=4, stage="landing", last_event=LAST_AT,
                         stop={"name": "code-unmet", "need": "retry"})
    records = {("p00", "k1"): open_item("p00", "k1", 4, answered=answered)}
    return derive_view([state("p00", 1)], sprints={A: reported(with_manager(started(A)), R)}, now_ms=R + 120 * MIN,
                       issue_titles=TITLES, engine_runs=[stopped], records=records, **extra)


def moment_4(**extra) -> dict:
    """Five open owner cards and six runs stopped with a need of the owner, no sprint."""
    records = {("p00", f"k{n}"): open_item("p00", f"k{n}", n) for n in range(1, 6)}
    stopped = [bare_state(run=f"{n}-20261121T160000Z-ab12", project="p00", issue=n, stage="landing",
                          last_event=LAST_AT, stop={"name": "claim-lost", "need": "retry"}) for n in range(11, 17)]
    return derive_view([state("p00", 1)], records=records, now_ms=NOW, issue_titles=TITLES, engine_runs=stopped, **extra)


def moment_5(until=STATED_UNTIL, reason=WAIT_REASON, now=R + 5 * MIN, **extra) -> dict:
    """One owner card opened before the report, no run moving, and a report that states a wait ahead with its reason;
    `now` is inside the quiet window, so the card's own sentence reads unless a later `now` makes the sprint idle."""
    base = reported(with_manager(started(A)), R)
    stated = dataclasses.replace(base, report=dataclasses.replace(base.report, wait_until=until, wait_reason=reason))
    records = {("p00", "k1"): open_item("p00", "k1", 4)}
    return derive_view([state("p00", 1)], sprints={A: stated}, now_ms=now, issue_titles=TITLES, records=records, **extra)


def moment_6(opened=R + MIN, finished=R + 2 * MIN, at=R + 2 * MIN, **extra) -> dict:
    """One owner card opened at `opened`, then a report at `at` listing issue 4 as finished at `finished` (None: no finished
    issue), nothing moving and no stated wait; `now` is inside the quiet window."""
    base = reported(with_manager(started(A)), at)
    landed = dataclasses.replace(base, report=dataclasses.replace(
        base.report, finished=() if finished is None else (4,), finished_at=None if finished is None else iso(finished)))
    card = open_item("p00", "k1", 4)
    records = {("p00", "k1"): dataclasses.replace(card, waiting_since=iso(opened))}
    return derive_view([state("p00", 1)], sprints={A: landed}, now_ms=R + 5 * MIN, issue_titles=TITLES, records=records, **extra)


def deaf_only(**extra) -> dict:
    """Nothing is open but a sprint whose manager cannot hear the console."""
    held = moving(sessions=(SessionMovement("s1", A, None, None, None, R + MIN, True),))
    return derive_view([state("p00", 1)], sprints={A: reported(with_manager(started(A)), R)}, now_ms=R + 2 * MIN,
                       managers=True, sessions=[session("s1", "idle", name=NAME)], movement=held, **extra)
