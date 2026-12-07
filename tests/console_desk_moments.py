"""The moments the desk's rows are read against (#2303): one derived view for each, shared by the view and page tests."""
import dataclasses

from agent_tools.console import sprints
from agent_tools.console.movement import SessionMovement
from agent_tools.console.view import derive_view

from .test_console_engine_runs import LAST_AT, LIVE, bare_state
from .test_console_sprint_engine import engine_state
from .test_console_view import A, MIN, NAME, R, iso, moving, open_item, reported, session, started, state, with_manager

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


UNWAKEABLE_FIRST = R + 5 * MIN
UNWAKEABLE_NOW = R + 40 * MIN


def moment_5(**extra) -> dict:
    """A manager that could not be woken (#2398): its message lost with its turn, the three tries used up, one card open.

    A base run (the integration branch's package first on the path, `console_screenshot_desk_moments`) has no lost-turn members on
    `Message`, so they are given only where the package has them; the base's message is then the one the manager read and never
    answered, which is what the before picture shows. The tries are the literal 3 of ADR-console-115, not read off the package.
    """
    lost = {"lost_at": iso(R + 30 * MIN), "first_lost_at": iso(UNWAKEABLE_FIRST), "lost_turns": 4, "retries": 3,
            "retried_at": iso(R + 25 * MIN), "retry_ok": True}
    known = {field.name for field in dataclasses.fields(sprints.Message)}
    given = {name: value for name, value in lost.items() if name in known}
    read = {} if "lost_at" in known else {"read_at": iso(UNWAKEABLE_FIRST)}
    message = sprints.Message(2, sprints.MESSAGE_TEXT, iso(R), None, "keep the importer's schema", **given, **read)
    stuck = dataclasses.replace(reported(with_manager(started(A)), R, issues=()), messages=(message,))
    return derive_view([state("p00", 1)], sprints={A: stuck}, now_ms=UNWAKEABLE_NOW, issue_titles=TITLES, **extra)


def deaf_only(**extra) -> dict:
    """Nothing is open but a sprint whose manager cannot hear the console."""
    held = moving(sessions=(SessionMovement("s1", A, None, None, None, R + MIN, True),))
    return derive_view([state("p00", 1)], sprints={A: reported(with_manager(started(A)), R)}, now_ms=R + 2 * MIN,
                       managers=True, sessions=[session("s1", "idle", name=NAME)], movement=held, **extra)
