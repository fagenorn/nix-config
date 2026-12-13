"""The moments the desk's rows are read against (#2303): one derived view for each, shared by the view and page tests."""
import dataclasses

from agent_tools.console import sprints
from agent_tools.console.event_log import BRIEF_APPROVED, BRIEF_SENT, GOAL_STATED, SPRINT_REPORTED, Event
from agent_tools.console.movement import SessionMovement
from agent_tools.console.sprints import SprintState, sprint_states
from agent_tools.console.view import derive_view

from .test_console_engine_runs import DEAD, LAST_AT, LIVE, bare_state
from .test_console_sprint_engine import engine_state
from .test_console_view import (
    A, MIN, NAME, PARTS, R, SEVEN, T0_MS, asked, briefed, iso, moving, open_item, reported, session, sprint, started, state,
    with_manager)

NOW = R + 20 * MIN
TITLES = {"p00": {4: "Resume the import", 5: "Retry on a crash", 6: "Keep a checkpoint"}}
STATED_UNTIL = iso(R + 120 * MIN)
MOVING_ISSUES = (4, 5, 6)
WAIT_REASON = "the project's online checks have not started"
CARD_QUESTION = "Open the Amazon account?"
HELPER_REASON = "waiting on the check of the importer change"
HELPER_RUN = "4-20261112T100100Z-ab12"  # the run `engine_state` builds for issue 4
HELPER_NOW = R + 12 * MIN


def _open_card(key, issue, answered=False):
    """One open owner card with the question, the sprint title and the blocked work the page draws, so no line of it reads undefined."""
    record = open_item("p00", key, issue, answered=answered)
    return dataclasses.replace(record, item={**record.item, "question": CARD_QUESTION, "blocks": "the purchase slice",
                                             "blocker": False, "title": "Ship the importer"})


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
    records = {("p00", "k1"): _open_card("k1", 4), ("p00", "k2"): _open_card("k2", 5)}
    return _view(reported(with_manager(started(A)), R), records=records, **extra)


def moment_3(answered=False, **extra) -> dict:
    """One owner card open, the first-priority run stopped at code unmet, nothing moving, the manager quiet two hours."""
    stopped = bare_state(project="p00", issue=4, stage="landing", last_event=LAST_AT,
                         stop={"name": "code-unmet", "need": "retry"})
    records = {("p00", "k1"): _open_card("k1", 4, answered=answered)}
    return derive_view([state("p00", 1)], sprints={A: reported(with_manager(started(A)), R)}, now_ms=R + 120 * MIN,
                       issue_titles=TITLES, engine_runs=[stopped], records=records, **extra)


def moment_4(**extra) -> dict:
    """Five open owner cards and six runs stopped with a need of the owner, no sprint."""
    records = {("p00", f"k{n}"): _open_card(f"k{n}", n) for n in range(1, 6)}
    stopped = [bare_state(run=f"{n}-20261121T160000Z-ab12", project="p00", issue=n, stage="landing",
                          last_event=LAST_AT, stop={"name": "claim-lost", "need": "retry"}) for n in range(11, 17)]
    return derive_view([state("p00", 1)], records=records, now_ms=NOW, issue_titles=TITLES, engine_runs=stopped, **extra)


def folded_sprint(*reports) -> SprintState:
    """The sprint after real events: a goal and an approved brief at the start, then one report per `(at_ms, rows, extra)`;
    its manager is started, so no revision of `Report` needs to know how a finish is kept."""
    events = [Event(1, iso(T0_MS), GOAL_STATED, "p00", {"sprint_id": A, "goal": "make the importer resumable"}),
              Event(2, iso(T0_MS), BRIEF_SENT, "p00", {"sprint_id": A, "version": 1, "goal": "one", "brief": PARTS}),
              Event(3, iso(T0_MS), BRIEF_APPROVED, "p00", {"sprint_id": A, "version": 1, "goal": "one"})]
    for seq, (at_ms, rows, extra) in enumerate(reports, 4):
        report = {"status": "two slices are building", "phase": "running", "milestone": "Importer resumes",
                  "tracker_url": "https://github.com/owner/p00/milestone/3", "next": "start the resume slice",
                  "issues": [{"issue": n, "stage": stage} for n, stage in rows], "inbox": [], **extra}
        events.append(Event(seq, iso(at_ms), SPRINT_REPORTED, "p00", {"sprint_id": A, "goal": "g", "report": report}))
    return with_manager(sprint_states(events)[A])


def _card(opened_ms) -> dict:
    """One owner card a reader can open: opened at `opened_ms`, with the question, the sprint title and the blocked work the page draws."""
    return {("p00", "k1"): dataclasses.replace(_open_card("k1", 4), waiting_since=iso(opened_ms))}


def moment_5(until=STATED_UNTIL, reason=WAIT_REASON, now=R + 5 * MIN, opened=R - 10 * MIN, **extra) -> dict:
    """One owner card opened at `opened`, long before a report that states a wait ahead with its reason, no run moving;
    `now` is inside the quiet window, so the card's own sentence reads unless a later `now` makes the sprint idle."""
    stated = {k: v for k, v in (("wait_until", until), ("wait_reason", reason)) if v is not None}
    sprint = folded_sprint((R + 2 * MIN, SEVEN, stated))
    return derive_view([state("p00", 1)], sprints={A: sprint}, now_ms=now, issue_titles=TITLES,
                       records=_card(opened), **extra)


def moment_6(opened=R + MIN, finished=R + 2 * MIN, later=None, **extra) -> dict:
    """One owner card opened at `opened`; a report at R lists issue 4 building, then one at `finished` (None: no such
    report) lists it landed, and one at `later` (None: no such report) lists it landed again; nothing moves and no wait is
    stated, `now` is inside the quiet window."""
    landed = tuple((n, "landed" if n == 4 else stage) for n, stage in SEVEN)
    reports = [(R, SEVEN, {})]
    if finished is not None:
        reports.append((finished, landed, {}))
    if later is not None:
        reports.append((later, landed, {}))
    return derive_view([state("p00", 1)], sprints={A: folded_sprint(*reports)}, now_ms=R + 5 * MIN, issue_titles=TITLES,
                       records=_card(opened), **extra)


UNWAKEABLE_FIRST = R + 5 * MIN
UNWAKEABLE_NOW = R + 40 * MIN


def moment_7(**extra) -> dict:
    """A manager that could not be woken (#2398): its message lost with its turn, the three tries used up, one card open.

    A base run (the integration branch's package first on the path, `console_screenshot_desk_moments`) has no lost-turn members on
    `Message`, so they are given only where the package has them; the base's message is then the one the manager read and never
    answered, which is what the before picture shows. The tries are the literal 3 of ADR-console-116, not read off the package.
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


COLLEAGUE = "c1@example.com"
DAY = 86_400_000
MOMENT_8_NOW = R + 120 * MIN
ASKING, BRIEFING = "b" * 16, "c" * 16


def moment_8(**extra) -> dict:
    """A held sprint, an owner's question, and a brief of a sprint a colleague started a day ago, nothing moving."""
    held = with_manager(reported(started(A), R, issues=((12, "landing"), (13, "landed")),
                                 status="the last slice waits on the lead's go"))
    first, _ = asked(started(ASKING)).questions
    asking = dataclasses.replace(started(ASKING), questions=(first,))
    briefing = dataclasses.replace(briefed(sprint(BRIEFING), at=iso(MOMENT_8_NOW - DAY)), started_by=COLLEAGUE)
    return derive_view([state("p00", 1)], sprints={A: held, ASKING: asking, BRIEFING: briefing},
                       now_ms=MOMENT_8_NOW, issue_titles=TITLES, **extra)


def _helper_wait(probe, **extra) -> dict:
    """A manager whose report, sent at R, states a wait 25 minutes ahead on the delivery run of issue 4 (#2490), read 12
    minutes in; the run is read by `probe`, so it is alive or it has ended."""
    stated = {"wait_until": iso(R + 25 * MIN), "wait_reason": HELPER_REASON,
              "wait_helper": {"kind": "delivery", "id": HELPER_RUN}}
    return derive_view([state("p00", 1)], sprints={A: folded_sprint((R, ((4, "building"),), stated))}, now_ms=HELPER_NOW,
                       issue_titles=TITLES, engine_runs=[engine_state("sprint-moving.jsonl", probe, issue=4)], **extra)


def moment_9(**extra) -> dict:
    """A typed wait on a delivery run that is alive: the row draws the helper still running and the wait's age."""
    return _helper_wait(LIVE, **extra)


def moment_10(**extra) -> dict:
    """The same wait after the run ended at R + 2 s that nobody acted on: the helper reads gone, the wait no longer holds, and 12 minutes on the row reads as needing its manager (#2753)."""
    return _helper_wait(DEAD, **extra)
