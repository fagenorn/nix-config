"""The moments the desk's rows are read against (#2303): one derived view for each, shared by the view and page tests."""
import dataclasses

from agent_tools.console.movement import SessionMovement
from agent_tools.console.view import derive_view

from .test_console_engine_runs import LAST_AT, LIVE, bare_state
from .test_console_sprint_engine import engine_state
from .test_console_view import (
    A, MIN, NAME, R, asked, briefed, iso, moving, open_item, reported, session, sprint, started, state, with_manager)

NOW = R + 20 * MIN
TITLES = {"p00": {4: "Resume the import", 5: "Retry on a crash", 6: "Keep a checkpoint"}}
STATED_UNTIL = iso(R + 120 * MIN)
MOVING_ISSUES = (4, 5, 6)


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


def deaf_only(**extra) -> dict:
    """Nothing is open but a sprint whose manager cannot hear the console."""
    held = moving(sessions=(SessionMovement("s1", A, None, None, None, R + MIN, True),))
    return derive_view([state("p00", 1)], sprints={A: reported(with_manager(started(A)), R)}, now_ms=R + 2 * MIN,
                       managers=True, sessions=[session("s1", "idle", name=NAME)], movement=held, **extra)


COLLEAGUE = "c1@example.com"
DAY = 86_400_000
MOMENT_5_NOW = R + 120 * MIN
ASKING, BRIEFING = "b" * 16, "c" * 16


def moment_5(**extra) -> dict:
    """A held sprint, an owner's question, and a brief of a sprint a colleague started a day ago, nothing moving."""
    held = with_manager(reported(started(A), R, issues=((12, "landing"), (13, "landed")),
                                 status="the last slice waits on the lead's go"))
    first, _ = asked(started(ASKING)).questions
    asking = dataclasses.replace(started(ASKING), questions=(first,))
    briefing = dataclasses.replace(briefed(sprint(BRIEFING), at=iso(MOMENT_5_NOW - DAY)), started_by=COLLEAGUE)
    return derive_view([state("p00", 1)], sprints={A: held, ASKING: asking, BRIEFING: briefing},
                       now_ms=MOMENT_5_NOW, issue_titles=TITLES, **extra)
