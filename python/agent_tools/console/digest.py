"""The console's digest (#861): what changed since the owner last looked, in plain sentences.

Pure: nothing here reads a clock, a file or the environment. `now` and the
previous state are arguments. `digest` names the instant its first-visit window next drops a moment to `clock_due` (#2590).

Event kinds read:

- `page.looked` (`LOOKED`, project null, payload `{}`): one look at the page. The
  last one, by its `at`, is the last look (`last_looked`).
- `session.hook`, `session.seen`, `session.gone` (`sessions.py`): a session's
  state changes.
- `inbox.seen`, `inbox.changed` (`view.py`, `inbox.py`): an item appears or is
  answered.
- `goal.withdrawn` (`event_log.GOAL_WITHDRAWN`, `sprints.py`): the owner withdrew a sprint's goal.
- `brief.sent`, `brief.approved` (`event_log.BRIEF_SENT`, `BRIEF_APPROVED`, `sprints.py`): a
  manager's brief arrived, or the owner approved it. `brief.replied` says nothing.
- `manager.woken`, `manager.started` (`event_log.MANAGER_WOKEN`, `MANAGER_STARTED`, `sprints.py`): a
  gone manager was brought back. A wake that ran (`ok` exactly true) and a takeover start (`takeover`
  exactly true) speak; a failed wake, a failed takeover, a first start and `manager.stalled` say
  nothing, and none of them is an inbox item (only a stall is, `view.py`). A wake that ran with
  `resumed` exactly true (work resumed after a quota wait, #929) says `quota_resumed` in place of
  `manager_restarted`. A takeover start with `moved` exactly true (a listed manager moved off an
  account that is out, #1378) says `manager_moved` in place of `manager_takeover`. A takeover start with
  `continued` exactly true (the takeover of a marked sprint, #2418: the console wrote a `sprint.continued`
  row right before it) says one `manager_continued` in place of `manager_moved` or `manager_takeover`:
  `<title> continued on another account` when it is also `moved`, else `<title> continued with a new
  manager`. That `sprint.continued` row stays silent, so the list has one line per such launch.
- `manager.nudged` (`event_log.MANAGER_NUDGED`, #929): the console told an idle manager to go on. It
  speaks only when the event's project is a str, the payload `goal` is a str, `ok` is exactly true
  and `resumed` is exactly true (the nudge that ended a quota wait): `quota_resumed`. Any other
  idle nudge says nothing.
- `sprint.nudged` (`event_log.SPRINT_NUDGED`): a held owner's message sent after the quota reset
  speaks when `ok` and `resumed` are exactly true, the event's project is a str and its `sprint_id`
  names a sprint of the fold before the row; the sentence's title is that sprint's (the row carries
  none). Any other `sprint.nudged` row says nothing.
- `adoption.registration` (`event_log.ADOPTION_REGISTRATION`, `approve.py`, #1055): a merged
  adoption's registration. It speaks only when the payload is a dict whose `result` is exactly
  `registered` and whose `project_id` is a non-empty string; a `waiting` or `refused` row says
  nothing.
- `manager.no_progress`, `sprint.continued` (`event_log.MANAGER_NO_PROGRESS`, `SPRINT_CONTINUED`):
  say nothing; the inbox item speaks.
- `sprint.reported` (`event_log.SPRINT_REPORTED`, `sprints.py`): a manager's report of its sprint.
  It speaks only when the sprint fold accepted it and the sprint's shown words (the ball words of
  its block, `sprints.ball_words` from `view.sprint_ball` (read with no session and no wait, so a report never says
  "manager working", #1799), or the ended state's words from
  `view.sprint_state`; the open inbox items counted as the page counts them, no clock read) differ
  from the ones before the report (the ball is read with no clock, which always reads moving, so a
  report never names a sprint quiet or nothing running); a refused, ignored or words-repeating
  report says nothing. The same row also makes a `merge_refused` moment when its `sprint_id` is a
  str present in the fold before and after it, `sprints.merge_refused` of the sprint after it is
  not None and differs from the one before it (#1115): an identical repeat says nothing, whatever
  run observation was folded between the two reports (the refusal reads none), the same reason after
  a clearing report speaks again, and a different reason speaks. When one row makes both, the
  `sprint_state` moment comes first; both carry the row's `seq` and `at`.
- `question.answered` (`event_log.QUESTION_ANSWERED`, `sprints.py`): the owner answered a manager's
  question. It speaks only when its `differs` is `True`, so an answer that took the recommendation
  says nothing, and nothing else about a round (asking it, answering the others) speaks, a round
  that replaces a question (`questions.asked`) apart.
- `question.withdrawn` (`event_log.QUESTION_WITHDRAWN`, #1099): a manager took back one of its open
  questions. It speaks only when the event's project is a str, the payload `question` and `goal` are
  str and that question of that sprint (by `sprint_id`, `round` and `index`) has no `withdrawn_at`
  in the fold before the row and one in the fold after it, so a row the fold ignores (a question
  answered, gone or already taken back, a sprint closed, stopped or ended) says nothing. A row whose
  `activated` is an object with a 40-hex str `merge` (#2403, ADR-console-115: the console closed a card
  asking to switch that merge on, because this host runs it) speaks the `activation_closed` moment instead.
- `inbox.activated` (`event_log.INBOX_ACTIVATED`, #2403, ADR-console-115): the console closed a tracker act card
  because this host runs its merge. It speaks the `activation_closed` moment only when the payload `key` and
  `comment_id` name a record of the event's project that was open and unmarked before the row and is marked after it,
  and the payload `merge` is a 40-hex str; the line quotes the card's question (`view.item_headline`), never
  the merge's id. A repeat or a row the fold ignored says nothing.
- `questions.asked` (`event_log.QUESTIONS_ASKED`, #1099): a round that replaces questions. It speaks
  only when the event's project is a str and the fold after the row has a question whose
  `replaced_by` is the row's `seq`; a round that replaces nothing says nothing.
- `sprint.closed` (`event_log.SPRINT_CLOSED`, `sprints.py`): a manager's closing report. It speaks
  only when the sprint was open with no closing before the row and has one after it, the sprint has
  no stop request, and the row's project is a string; a refused or repeated closing, and the closing
  of a sprint the owner stopped, say nothing.

- `delivery.seen`, `delivery.gone` (`deliveries.DELIVERY_SEEN`, `DELIVERY_GONE`): a run's issues
  with their stage, and a run whose journal has no reading any more. A `delivery.seen` says nothing
  itself; it is folded with `deliveries.delivery_states`, so a seen of an invalid shape is ignored and
  the last valid one of a run is the run's state. A `delivery.gone` speaks, one moment per issue of
  the run's state before the row in the run's order, only when its payload names a `session_id` and
  `run_id` (str) of a run the fold knows and the project of that run's last valid `delivery.seen` is a
  str; the sentence names that project, never the one the `gone` row carries (the registry may have
  moved the repository between the two rows). A `gone` of a run the fold does not know speaks from the
  snapshot of its own payload (`deliveries.gone_payload`: `project` and `issues`) when that is valid, so
  a retention pass that removed the run's `seen` rows does not erase a recent ending. A run the log never
  saw and gave no snapshot, a run already gone, a run last seen under no project and a malformed payload
  say nothing. Each row is applied to one mapping in place (`deliveries.apply_delivery`), so a replay costs
  time and memory linear in its rows.
- `engine_run.ended` (`engine_runs.ENGINE_RUN_ENDED`): an engine delivery run that ended, one row per run
  (`engine_runs.py` P10), with payload `issue` (int, not bool), `stage` (str) and `done` (bool) and the
  row's project (str); it speaks one moment, the same `delivery_ended` sentence, `merged` when `done`.
  A row lacking one of them says nothing.

Every other kind says nothing, `goal.stated` included. An event whose payload lacks a required member
says nothing.

A moment is made once, when its event is folded, against the session and inbox
state before that event (`moments`), so the same events always give the same
moments. Transitions:

- `limit_stop`: the state after is `limit` and the state before was not;
- `resumed`: the state before was `limit` and the state after is `working`;
- `session_ended`: the state after is `ended` and the session was known and not
  ended, or a `session.gone` of a known session that was not ended (an ended
  session that then goes says it once);
- `inbox_appeared`: `inbox.seen` with `answered` false and no mapping `wait`, or `inbox.changed` to an
  unanswered item with no mapping `wait` from a known record whose item had a mapping `wait` (a check
  that was waiting turned due; #1129). A check that needs a person (`held_checks.eligible`) addressed, at
  the event's time and on the sprints folded through that event, to a colleague reads `waits on <login>`
  where the others read `needs you` (#2276). An `inbox.seen` of an item with a mapping `wait` says nothing, and so does
  a stale-check prompt (`inbox.addresses_nobody`), posted before #2276 or not; a sprint report moment never counts one;
- `inbox_answered`: `inbox.seen` with `answered` true, or `inbox.changed` from a
  known unanswered record to `answered` true. Anything else about the inbox says
  nothing.

A session whose known name fully matches `sprints.MANAGER_SESSION_NAME` (`<project> sprint <16
lowercase hex>`, made by `manager.session_name`) makes no session moment, because what a sprint did
is said by its brief, report and withdrawal lines (#922).

Sentences (exact). `<headline>` is the first question of an item that has
questions, else the stored question (`view.item_headline`, so a decision never
reads its fixed boilerplate); `<where>` is the event's project, else the last
path segment of the session's repository (`view.repo_name`); a session with no
repository makes no moment. No sentence names a session or a path, and none names an issue except
`delivery_ended`, which names its own; none carries a
goal: `<title>` is `sprints.sprint_title` of the sprint in the fold after the row when the sprint is
there (so a brief sentence names the title of the brief it reports), else `sprints.goal_title` of
the row's payload goal; a withdrawal and a held-message resume read the fold before the row (a
withdrawal removes the sprint).

    inbox_appeared   <project_id> needs you: <headline>
    inbox_answered   <project_id> was answered: <headline>
    limit_stop       A session in <where> stopped on a usage limit.
    resumed          A session in <where> resumed work.
    session_ended    A session in <where> ended.
    sprint_withdrawn The sprint for <project_id> was dropped: <title>
    brief_sent       A brief for <project_id> arrived, version <n>: <title>
    brief_approved   The brief for <project_id> was approved, version <n>: <title>
    sprint_state     The sprint for <project_id> changed to <its ball words, or its state once ended>: <title>
    merge_refused    A merge in <title> was refused: <reason>
    question_withdrawn The manager of <title> took back a question: <question>
    activation_closed  <the card's question> closed: this computer runs it.
    question_replaced  The manager of <title> replaced a question: <the replaced question's ask>
                       (`The manager of <title> replaced <n> questions` when n > 1 were replaced)
    answer_differs   An answer for <project_id>: You chose '<answer>' over the recommended '<recommended>': <question>
                     (`<login> chose` instead of `You chose` when a guest answered, #1263)
    sprint_done      The sprint for <project_id> is done: <the closing report's first line>
    manager_restarted The manager of <title> was restarted
    manager_takeover A new manager took over <title>
    manager_moved    <title> moved to another account
    manager_continued <title> continued on another account
                     (`<title> continued with a new manager` when the takeover was not a move, #2418)
    quota_resumed    <title> resumed after the quota reset
    project_registered <project_id> was registered.
    delivery_ended   The delivery of <project_id> #<issue> ended: <how>
                     (<project_id> is the project of the run's last valid `delivery.seen`, or of an
                     `engine_run.ended` row's own project)
                     (`merged` when the issue's last stage was `done`, or the engine run is done,
                     else `stopped at <stage>` with `deliveries.stage_words` of that stage)

An inbox payload needs `project_id` (str), `issue` (int, not bool) and
`question` (str). A withdrawal needs the event's project (str) and a payload `goal` (str); it
reads no state, the row carries the goal. A brief event makes a moment only when its project is a
`str`, its payload `version` an `int` (not a bool) and `goal` a `str`; it reads no state either.
An answer event makes a moment only when its project is a `str`, its payload `question`, `answer` and
`recommended` are `str` and `differs` is `True`; it reads no state either. `<answer>` is the option the
owner chose or, for an answer in the owner's own words, those words.
A restart needs the event's project (str), a payload `goal` (str) and `ok` exactly true; a takeover
needs the event's project (str), a payload `goal` (str) and `takeover` exactly true, and a move needs
what a takeover needs plus `moved` exactly true; none of them reads state, and neither does a
`manager.nudged` or `manager.woken` quota resume.
A sprint report is judged against the folded sprints before it
(`moments` folds its own copy of the optional `sprints` argument with
`sprints.sprint_states`), and the sentence's title is the sprint's.

The window (`window_start`, `keep`): moments strictly after the last look, so a
moment exactly at the look is not shown; with no look stored (a first visit),
strictly after `now` minus `FIRST_VISIT`. Times are compared as parsed
datetimes.

The wire object (`digest`):

    {"since": <last look> | null, "first_visit": <bool>,
     "recent": [<moment>], "earlier": [<moment>], "omitted": <int>}

with `<moment> = {"at", "kind", "sentence"}`, newest first by `(at, seq)`.
`recent` holds at most `SHOWN`, `earlier` the next at most `EARLIER_MAX`, and
`omitted` counts the rest; `since` is null on a first visit, so the clock alone
never changes the object except when a moment leaves a first-visit window.
"""
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from agent_tools.console import clock_due
from agent_tools.console.deliveries import (
    DELIVERY_GONE, DELIVERY_SEEN, DONE, DeliveryState, apply_delivery, stage_words)
from agent_tools.console.engine_runs import ENGINE_RUN_ENDED
from agent_tools.console.event_log import (
    ADOPTION_REGISTRATION, BRIEF_APPROVED, BRIEF_SENT, GOAL_WITHDRAWN, INBOX_ACTIVATED, INBOX_GONE, MANAGER_NUDGED,
    MANAGER_STARTED, MANAGER_WOKEN, PROJECT_UNREGISTERED, QUESTION_ANSWERED, QUESTION_WITHDRAWN,
    QUESTIONS_ASKED, SPRINT_CLOSED, SPRINT_NUDGED, SPRINT_REPORTED, Event)
from agent_tools.console.sessions import (
    ENDED, GONE, HOOK, LIMIT, SEEN, WORKING, SessionState, session_states)
from agent_tools.console.sprints import (
    MANAGER_SESSION_NAME, SprintState, actor_of, ball_words, goal_title, merge_refused,
    sprint_states, sprint_title)
from agent_tools.console import held_checks
from agent_tools.console.inbox import addresses_nobody, is_not_ready
from agent_tools.console.view import (
    INBOX_CHANGED, INBOX_SEEN, InboxRecord, inbox_records, is_waiting, item_headline, repo_name,
    sprint_ball, sprint_state, sprint_waiting, tracker_sprint)

LOOKED = "page.looked"
FIRST_VISIT = timedelta(hours=8)
SHOWN = 5
EARLIER_MAX = 50

INBOX_APPEARED = "inbox_appeared"
INBOX_ANSWERED = "inbox_answered"
LIMIT_STOP = "limit_stop"
RESUMED = "resumed"
SESSION_ENDED = "session_ended"
SPRINT_WITHDRAWN = "sprint_withdrawn"
BRIEF_SENT_MOMENT = "brief_sent"
BRIEF_APPROVED_MOMENT = "brief_approved"
SPRINT_STATE_MOMENT = "sprint_state"
MERGE_REFUSED_MOMENT = "merge_refused"
ANSWER_DIFFERS = "answer_differs"
SPRINT_DONE_MOMENT = "sprint_done"
MANAGER_RESTARTED = "manager_restarted"
MANAGER_TAKEOVER = "manager_takeover"
MANAGER_MOVED = "manager_moved"
MANAGER_CONTINUED = "manager_continued"
QUOTA_RESUMED = "quota_resumed"
PROJECT_REGISTERED = "project_registered"
QUESTION_WITHDRAWN_MOMENT = "question_withdrawn"
ACTIVATION_CLOSED = "activation_closed"
_HEX40 = re.compile("[0-9a-f]{40}")
QUESTION_REPLACED_MOMENT = "question_replaced"
DELIVERY_ENDED = "delivery_ended"


@dataclass(frozen=True)
class Moment:
    seq: int
    at: str
    kind: str
    sentence: str


def last_looked(events: Iterable[Event], previous: str | None = None) -> str | None:
    result = previous
    for event in events:
        if event.kind == LOOKED:
            result = event.at
    return result


def _time(at: str) -> datetime:
    return datetime.fromisoformat(at)


def _session_moment(event: Event, before: SessionState | None,
                    after: SessionState | None) -> tuple[str, str] | None:
    if event.kind == GONE:
        if before is None or before.state == ENDED:
            return None
        kind, session = SESSION_ENDED, before
    elif after is None:
        return None
    else:
        known = before is not None
        if after.state == LIMIT and not (known and before.state == LIMIT):
            kind = LIMIT_STOP
        elif known and before.state == LIMIT and after.state == WORKING:
            kind = RESUMED
        elif after.state == ENDED and known and before.state != ENDED:
            kind = SESSION_ENDED
        else:
            return None
        session = after
    if isinstance(session.name, str) and MANAGER_SESSION_NAME.fullmatch(session.name):
        return None
    if session.repo is None:
        return None
    where = event.project or repo_name(session.repo)
    words = {LIMIT_STOP: "stopped on a usage limit", RESUMED: "resumed work",
             SESSION_ENDED: "ended"}[kind]
    return kind, f"A session in {where} {words}."


def _inbox_fields(payload: object) -> tuple[str, int, str] | None:
    if not isinstance(payload, dict):
        return None
    project_id, issue, question = (
        payload.get("project_id"), payload.get("issue"), payload.get("question"))
    if (not isinstance(project_id, str) or not isinstance(issue, int)
            or isinstance(issue, bool) or not isinstance(question, str)):
        return None
    return project_id, issue, question


def _colleague_of(record: InboxRecord | None, sprints: Mapping[str, SprintState], at: str) -> str | None:
    """The login a check that needs a person is addressed to at `at`, judged on `sprints` as folded at that event
    (`held_checks.addressee`); None for the owner, for a colleague's three days gone and for any other item."""
    if record is None or not held_checks.eligible(record.item):
        return None
    try:
        now_ms = int(_time(at).timestamp() * 1000)
    except ValueError:
        return None
    return held_checks.addressee(
        record, lambda project, issue: tracker_sprint(sprints.values(), project, issue), now_ms)


def _inbox_moment(event: Event, before: InboxRecord | None, sprints: Mapping[str, SprintState],
                  after: InboxRecord | None) -> tuple[str, str] | None:
    fields = _inbox_fields(event.payload)
    if fields is None or addresses_nobody(event.payload):
        return None
    project_id = fields[0]
    headline = item_headline(event.payload)[0]
    answered = event.payload.get("answered")
    if event.kind == INBOX_SEEN and isinstance(event.payload.get("wait"), Mapping):
        return None
    if answered is False and is_not_ready(event.payload):
        return None
    appeared = f"{project_id} needs you: {headline}"
    colleague = _colleague_of(after, sprints, event.at)
    if colleague is not None:
        appeared = f"{project_id} waits on {colleague}: {headline}"
    if (event.kind == INBOX_CHANGED and answered is False and before is not None
            and (isinstance(before.item.get("wait"), Mapping) or is_not_ready(before.item))
            and not isinstance(event.payload.get("wait"), Mapping)):
        return INBOX_APPEARED, appeared
    if event.kind == INBOX_SEEN and answered is False:
        return INBOX_APPEARED, appeared
    if event.kind == INBOX_SEEN and answered is True:
        return INBOX_ANSWERED, f"{project_id} was answered: {headline}"
    if (event.kind == INBOX_CHANGED and answered is True and before is not None
            and before.item.get("answered") is False):
        return INBOX_ANSWERED, f"{project_id} was answered: {headline}"
    return None


def _activated_moment(payload: object, before: InboxRecord | None,
                      after: InboxRecord | None) -> tuple[str, str] | None:
    merge = payload.get("merge") if isinstance(payload, dict) else None
    if (before is None or before.activated_at is not None or after is None or after.activated_at is None
            or not isinstance(merge, str) or not _HEX40.fullmatch(merge)):
        return None
    return ACTIVATION_CLOSED, f"{item_headline(after.item)[0]} closed: this computer runs it."


def _title(sprint_id: object, goal: str, folded: Mapping[str, SprintState]) -> str:
    """The sprint's title in `folded` when it is there, else the title of the row's `goal`."""
    if isinstance(sprint_id, str) and sprint_id in folded:
        return sprint_title(folded[sprint_id])
    return goal_title(goal)


def _brief_moment(event: Event, folded: Mapping[str, SprintState]) -> tuple[str, str] | None:
    version, goal = event.payload.get("version"), event.payload.get("goal")
    if (not isinstance(event.project, str) or not isinstance(version, int)
            or isinstance(version, bool) or not isinstance(goal, str)):
        return None
    title = _title(event.payload.get("sprint_id"), goal, folded)
    if event.kind == BRIEF_SENT:
        return (BRIEF_SENT_MOMENT,
                f"A brief for {event.project} arrived, version {version}: {title}")
    return (BRIEF_APPROVED_MOMENT,
            f"The brief for {event.project} was approved, version {version}: {title}")


def _answer_moment(event: Event) -> tuple[str, str] | None:
    question, recommended = event.payload.get("question"), event.payload.get("recommended")
    answer = event.payload.get("answer")
    if (not isinstance(event.project, str) or not isinstance(question, str)
            or not isinstance(answer, str) or not isinstance(recommended, str)
            or event.payload.get("differs") is not True):
        return None
    who = actor_of(event.payload) or "You"
    return (ANSWER_DIFFERS, f"An answer for {event.project}: {who} chose '{answer}' over the "
                            f"recommended '{recommended}': {question}")


def _withdrawn_moment(event: Event, previous: Mapping[str, SprintState],
                      folded: Mapping[str, SprintState]) -> tuple[str, str] | None:
    payload = event.payload
    sprint_id, goal, ask = payload.get("sprint_id"), payload.get("goal"), payload.get("question")
    if not isinstance(event.project, str) or not isinstance(goal, str) or not isinstance(ask, str):
        return None
    before = previous.get(sprint_id) if isinstance(sprint_id, str) else None
    after = folded.get(sprint_id) if isinstance(sprint_id, str) else None
    if before is None or after is None:
        return None
    key = (payload.get("round"), payload.get("index"))
    was_open = {(q.round_id, q.index) for q in before.questions if q.withdrawn_at is None}
    if not any((q.round_id, q.index) == key and q.withdrawn_at is not None
               and key in was_open for q in after.questions):
        return None
    activated = payload.get("activated")
    merge = activated.get("merge") if isinstance(activated, dict) else None
    if isinstance(merge, str) and _HEX40.fullmatch(merge):
        return ACTIVATION_CLOSED, f"{ask} closed: this computer runs it."
    return (QUESTION_WITHDRAWN_MOMENT,
            f"The manager of {_title(sprint_id, goal, folded)} took back a question: {ask}")


def _replaced_moment(event: Event, previous: Mapping[str, SprintState],
                     folded: Mapping[str, SprintState]) -> tuple[str, str] | None:
    sprint_id, goal = event.payload.get("sprint_id"), event.payload.get("goal")
    after = folded.get(sprint_id) if isinstance(sprint_id, str) else None
    if not isinstance(event.project, str) or after is None:
        return None
    replaced = sorted((q.round_id, q.index) for q in after.questions if q.replaced_by == event.seq)
    if not replaced:
        return None
    title = _title(sprint_id, goal if isinstance(goal, str) else "", folded)
    if len(replaced) > 1:
        return (QUESTION_REPLACED_MOMENT, f"The manager of {title} replaced {len(replaced)} questions")
    asked = {(q.round_id, q.index): q.question for q in previous[sprint_id].questions}
    return (QUESTION_REPLACED_MOMENT,
            f"The manager of {title} replaced a question: {asked[replaced[0]]}")


def _resumed_sentence(title: str) -> str:
    return f"{title} resumed after the quota reset"


def _resumed_moment(event: Event, folded: Mapping[str, SprintState]) -> tuple[str, str] | None:
    sprint_id = event.payload.get("sprint_id")
    if (not isinstance(event.project, str) or not isinstance(sprint_id, str)
            or sprint_id not in folded or event.payload.get("ok") is not True
            or event.payload.get("resumed") is not True):
        return None
    return QUOTA_RESUMED, _resumed_sentence(sprint_title(folded[sprint_id]))


def _manager_moment(event: Event, folded: Mapping[str, SprintState]) -> tuple[str, str] | None:
    goal = event.payload.get("goal")
    if not isinstance(event.project, str) or not isinstance(goal, str):
        return None
    title = _title(event.payload.get("sprint_id"), goal, folded)
    if (event.kind in (MANAGER_NUDGED, MANAGER_WOKEN) and event.payload.get("ok") is True
            and event.payload.get("resumed") is True):
        return QUOTA_RESUMED, _resumed_sentence(title)
    if event.kind == MANAGER_WOKEN and event.payload.get("ok") is True:
        return MANAGER_RESTARTED, f"The manager of {title} was restarted"
    if event.kind == MANAGER_STARTED and event.payload.get("takeover") is True:
        if event.payload.get("continued") is True:
            if event.payload.get("moved") is True:
                return MANAGER_CONTINUED, f"{title} continued on another account"
            return MANAGER_CONTINUED, f"{title} continued with a new manager"
        if event.payload.get("moved") is True:
            return MANAGER_MOVED, f"{title} moved to another account"
        return MANAGER_TAKEOVER, f"A new manager took over {title}"
    return None


def _report_moment(event: Event, before: Mapping[str, SprintState],
                   after: Mapping[str, SprintState],
                   records: Mapping[tuple[str, str], InboxRecord]) -> tuple[str, str] | None:
    sprint_id = event.payload.get("sprint_id")
    if not isinstance(sprint_id, str) or sprint_id not in after or sprint_id not in before:
        return None
    old, new = before[sprint_id], after[sprint_id]
    if new.report is None:
        return None
    # A check a colleague holds is not the owner's (`held_checks.addressee`, #2276): judged on the sprints as they were
    # for the old state and as they are for the new one, so a report that stops naming the check's issue moves only
    # the new side.
    def owned(sprints: Mapping[str, SprintState]) -> list[InboxRecord]:
        return [r for r in records.values()
                if r.item.get("project_id") == new.project_id and not r.item.get("answered")
                and not is_waiting(r.item) and not is_not_ready(r.item) and not addresses_nobody(r.item)
                and _colleague_of(r, sprints, event.at) is None]

    waiting = sprint_waiting(new, owned(after))
    was = _shown_words(old, sprint_waiting(old, owned(before)))
    now = _shown_words(new, waiting)
    if was == now:
        return None
    return (SPRINT_STATE_MOMENT,
            f"The sprint for {event.project} changed to {now}: {sprint_title(new)}")


def _refusal_moment(event: Event, before: Mapping[str, SprintState],
                    after: Mapping[str, SprintState]) -> tuple[str, str] | None:
    sprint_id = event.payload.get("sprint_id")
    if not isinstance(sprint_id, str) or sprint_id not in after or sprint_id not in before:
        return None
    reason = merge_refused(after[sprint_id])
    if reason is None or reason == merge_refused(before[sprint_id]):
        return None
    return (MERGE_REFUSED_MOMENT,
            f"A merge in {sprint_title(after[sprint_id])} was refused: {reason}")


def _shown_words(state: SprintState, waiting: int) -> str:
    """The words a sprint's block shows: its ball words, or its state's once it has ended. The clock
    is not read, so a sprint going quiet is never a change."""
    ball = sprint_ball(state, None, waiting, ())
    return ball_words(ball, False, None) if ball is not None else sprint_state(state, None, waiting)[1]


def _closing_moment(event: Event, before: Mapping[str, SprintState],
                    after: Mapping[str, SprintState]) -> tuple[str, str] | None:
    sprint_id = event.payload.get("sprint_id")
    if not isinstance(event.project, str) or not isinstance(sprint_id, str):
        return None
    old, new = before.get(sprint_id), after.get(sprint_id)
    if (old is None or new is None or old.closing is not None or new.closing is None
            or new.stop_at is not None):
        return None
    return (SPRINT_DONE_MOMENT,
            f"The sprint for {event.project} is done: {new.closing.first_line}")


def _ended_moments(state: DeliveryState | None) -> list[tuple[str, str]]:
    """One sentence per issue of the run a `delivery.gone` ended; `state` is what that row removed."""
    if state is None or not isinstance(state.project, str):
        return []
    return [(DELIVERY_ENDED,
             f"The delivery of {state.project} #{issue.issue} ended: "
             + ("merged." if issue.stage == DONE else f"stopped at {stage_words(issue.stage)}."))
            for issue in state.issues]


def _engine_ended_moment(event: Event) -> tuple[str, str] | None:
    payload = event.payload
    if not isinstance(payload, dict) or not isinstance(event.project, str):
        return None
    issue, stage, done = payload.get("issue"), payload.get("stage"), payload.get("done")
    if (not isinstance(issue, int) or isinstance(issue, bool) or not isinstance(stage, str)
            or not isinstance(done, bool)):
        return None
    return (DELIVERY_ENDED, f"The delivery of {event.project} #{issue} ended: "
            + ("merged." if done else f"stopped at {stage_words(stage)}."))


def moments(
    events: Iterable[Event],
    sessions: Mapping[str, SessionState],
    records: Mapping[tuple[str, str], InboxRecord],
    sprints: Mapping[str, SprintState] | None = None,
    deliveries: Mapping[tuple[str, str], DeliveryState] | None = None,
) -> list[Moment]:
    states, held, folded = dict(sessions), dict(records), dict(sprints or {})
    runs = dict(deliveries or {})
    found = []
    for event in events:
        said = None
        payload = event.payload
        previous, folded = folded, sprint_states([event], folded)
        if event.kind in (HOOK, SEEN, GONE):
            session_id = payload.get("session_id") if isinstance(payload, dict) else None
            before = states.get(session_id) if isinstance(session_id, str) else None
            states = session_states([event], states)
            after = states.get(session_id) if isinstance(session_id, str) else None
            said = _session_moment(event, before, after)
        elif event.kind in (INBOX_SEEN, INBOX_CHANGED):
            key = payload.get("key") if isinstance(payload, dict) else None
            before = held.get((event.project, key))
            held = inbox_records([event], held)
            said = _inbox_moment(event, before, folded, held.get((event.project, key)))
        elif event.kind == INBOX_ACTIVATED:
            key = payload.get("key") if isinstance(payload, dict) else None
            before = held.get((event.project, key))
            held = inbox_records([event], held)
            said = _activated_moment(payload, before, held.get((event.project, key)))
        elif event.kind in (INBOX_GONE, PROJECT_UNREGISTERED):
            # A removal is folded before any later event is routed: an item that returns is a new one, with its own
            # `ready_since` (the view's fold does the same, #2276).
            held = inbox_records([event], held)
        elif event.kind in (BRIEF_SENT, BRIEF_APPROVED):
            said = _brief_moment(event, folded)
        elif event.kind == QUESTION_ANSWERED:
            said = _answer_moment(event)
        elif event.kind == QUESTION_WITHDRAWN:
            said = _withdrawn_moment(event, previous, folded)
        elif event.kind == QUESTIONS_ASKED:
            said = _replaced_moment(event, previous, folded)
        elif event.kind in (MANAGER_NUDGED, MANAGER_WOKEN, MANAGER_STARTED):
            said = _manager_moment(event, folded)
        elif event.kind == SPRINT_NUDGED:
            said = _resumed_moment(event, previous)
        elif event.kind == ADOPTION_REGISTRATION:
            project_id = payload.get("project_id") if isinstance(payload, dict) else None
            if (isinstance(payload, dict) and payload.get("result") == "registered"
                    and isinstance(project_id, str) and project_id != ""):
                said = (PROJECT_REGISTERED, f"{project_id} was registered.")
        elif event.kind == GOAL_WITHDRAWN:
            goal = payload.get("goal") if isinstance(payload, dict) else None
            if isinstance(event.project, str) and isinstance(goal, str):
                title = _title(payload.get("sprint_id"), goal, previous)
                said = (SPRINT_WITHDRAWN,
                        f"The sprint for {event.project} was dropped: {title}")
        if event.kind == SPRINT_REPORTED:
            said = _report_moment(event, previous, folded, held)
            refusal = _refusal_moment(event, previous, folded)
            if said is not None:
                found.append(Moment(event.seq, event.at, said[0], said[1]))
            said = refusal
        elif event.kind == SPRINT_CLOSED:
            said = _closing_moment(event, previous, folded)
        elif event.kind in (DELIVERY_SEEN, DELIVERY_GONE):
            found.extend(Moment(event.seq, event.at, kind, sentence)
                         for kind, sentence in _ended_moments(apply_delivery(event, runs)))
        elif event.kind == ENGINE_RUN_ENDED:
            said = _engine_ended_moment(event)
        if said is not None:
            found.append(Moment(event.seq, event.at, said[0], said[1]))
    return found


def window_start(last: str | None, now: datetime) -> str:
    if last is not None:
        return last
    return (now - FIRST_VISIT).astimezone(timezone.utc).isoformat(timespec="microseconds")


def keep(moments: Iterable[Moment], start: str) -> list[Moment]:
    begin = _time(start)
    return [m for m in moments if _time(m.at) > begin]


def _wire(moment: Moment) -> dict:
    return {"at": moment.at, "kind": moment.kind, "sentence": moment.sentence}


def digest(moments: Iterable[Moment], last: str | None, now: datetime) -> dict:
    shown = sorted(keep(moments, window_start(last, now)),
                   key=lambda m: (_time(m.at), m.seq), reverse=True)
    if last is None and shown:  # the first-visit window slides with the clock: its oldest moment leaves `FIRST_VISIT` after it
        clock_due.flips_at(now.timestamp() * 1000, (_time(shown[-1].at) + FIRST_VISIT).timestamp() * 1000)
    return {
        "since": last,
        "first_visit": last is None,
        "recent": [_wire(m) for m in shown[:SHOWN]],
        "earlier": [_wire(m) for m in shown[SHOWN:SHOWN + EARLIER_MAX]],
        "omitted": max(0, len(shown) - SHOWN - EARLIER_MAX),
    }
