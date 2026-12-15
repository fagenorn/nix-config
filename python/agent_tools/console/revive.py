"""Which step brings a gone manager back (#893): one pure decision over a folded sprint.

A sprint's manager is a background session. When it stops while the sprint still has work, the
console brings it back, first by waking the same session (`sprints.WAKE`), then by starting a new
manager in its place (`sprints.TAKEOVER`), and gives up after too many tries (`STALL`). This module
only decides which; the service carries the step out and writes the rows `sprints` folds. It reads
no clock, file or environment (the caller passes every time in milliseconds), and `sprints` does
not import it or `view`.

`has_work(state, waiting)` says whether the sprint needs a manager. It is the shown state without
the clock: `name = view.sprint_state(state, None, waiting)[0]`. `DRAFTING` is work only when the
sprint has no brief or its brief's decision is `changes` (a brief waiting on the owner is not);
`STARTING` and `ON_TRACK` are work; `WAITING` (on the owner), `CLOSING`, `DONE` and `QUIET` are not.

`counted(state, now_ms)` is how many revivals count against the limit: those whose time is within
`WINDOW_MS` before `now_ms` (strictly after `now_ms - WINDOW_MS`) that are takeovers, or wakes
that are `ok` and `back`. A wake has failed when `not (ok and back)`.

`cause(state, waiting, limit_stopped, ended_run_ms, last_listed_ms, card_ms=None, cards=True)` is why the sprint needs its manager
back (#2445, ADR-console-124), the first that holds: `WORK` (`has_work`), `MESSAGE` (`sprints.unread` is not
empty, the sprint neither stopped, stopping, closing nor done; an approved brief the manager has not read counts), `CARD` (the shown state is waiting on the owner:
`waiting` is above 0 on an open sprint, and no `ok` revival is at or after `card_ms`, the time of the newest open card, `view.sprint_card_ms`, #2520, ADR-console-153:
a card brings its manager back once, a spent one falls through to the causes below, and a new card, an answer or message and an ended run each make the next bring-back due), `LIMIT_STOP` (`limit_stopped`: the manager stopped on its usage
limit) or `RUN_ENDED` (`ended_run_ms` is after `last_listed_ms`: a run of the sprint ended after the manager
was last listed), else `None`. `has_work` alone stays what the idle nudge reads: a sprint that waits on
the owner is never nudged to go on. `limit_stopped` is the service's reading of a usage-limit stop and `ended_run_ms` the latest ending of a run of
the sprint's issues (`run_endings`, #2445).

With `cards=False` `CARD` never holds and the decision falls through to `LIMIT_STOP` and `RUN_ENDED` (#2520, ADR-console-153): the service's
`_listed_move_due` reads the cause so, so a listed idle manager whose account runs out is moved only for work, an unread message or answer, a limit
stop or an ended run, and a sprint that only waits on an owner card keeps its manager where it is until one of those arrives.

`wake_in_flight(state, seen_ms, now_ms)` (#2520, ADR-console-153) is whether the manager's last wake is still under way: the
last revival is a wake that is `ok` and not `back`, or a message's wake (`woken_at`); the later is after `seen_ms` and less than `GONE_AFTER_MS` old at
`now_ms`. `seen_ms` is the service's reading of the last sign of the manager: the later of when it was last listed and
the time of the manager session's latest folded reading, so only a reading after the wake can be later than it. The
owner's Retry or Continue, which skip the two minutes of rule 5, are refused (`sprints.WAKING`) while it holds, so
one wake is never resumed twice before its session is listed. Nothing is stored for it.

`run_endings(events, known)` adds to `known` (project id, issue number) -> milliseconds the latest `delivery.gone`
(each issue of its payload, the row's project or the payload's) and `engine_run.ended` (its `issue`, the row's project)
row of `events`, at the row's time. The service keeps it and reads, for a sprint, the latest over the issues of its
report (`view.sprint_issue_numbers`) as `ended_run_ms`.

`next_step(state, waiting, last_listed_ms, now_ms, can_wake, out=False, room_elsewhere=False, limit_stopped=False,
ended_run_ms=None, asked=False, helper_gone=False, card_ms=None)` returns `sprints.WAKE`,
`sprints.TAKEOVER`, `STALL` or `None` (no step). The first rule that matches wins:

1. The sprint has no manager or it is stalled: `None`. The no-progress mark (`no_progress_at`, the owner's
   card, #929) does not hold the step (#2418): a marked sprint whose manager is gone is woken or taken over,
   and after its account's reset brought back, as an unmarked one is, bounded by `LIMIT` and the stall.
2. The manager is neither `STARTED` nor (`FAILED` or `WAITING` with `takeover` true): `None`. A
   first launch that failed or waits is the owner's retry, not a bring-back.
3. `cause(...)` is `None` (#2445, ADR-console-124): no cause, no step.
4. The report states a wait whose time `now_ms` has not reached (`sprints.stated_hold` is a
   `WAIT_UNTIL` hold; a typed wait whose helper is gone, `helper_gone`, #2490, is none), the cause is not `MESSAGE`, no run of the sprint ended after the manager was last listed
   (`ended_run_ms` after `last_listed_ms`, whatever the cause: a sprint with work included) and not (`out` and
   `room_elsewhere`): `None`, so nothing wakes, replaces or stalls a manager that said it waits;
   out with room elsewhere the quota move of rule 8 goes on, and a stated pause holds nothing here.
   An unread message or an ended run passes the wait.
5. `since` is the latest of `last_listed_ms` (when the manager was last listed), the manager row's
   time and the last revival's time; while `now_ms - since < GONE_AFTER_MS` the manager is not
   gone: `None`. A takeover `WAITING` manager with a string `until` also gets `None` while
   `now_ms < until`.

   `asked` (#2445, ADR-console-124) is the owner's Continue or Retry on a manager the console reads as
   gone: rules 3, 4 and 5 are skipped (no cause, no stated wait and no two minutes are asked for) and the
   rest stands, so the stall, the limit and the room checks still decide. A stopped, stopping, closing or
   done sprint is never asked for.
6. `counted(state, now_ms) >= LIMIT`: `STALL`, or `None` while the wait of rule 4 stands (the
   limit stops the quota move, and the wait stays in force).
7. The manager is `FAILED` or `WAITING` (a takeover), or `not can_wake`, or the sprint has no
   `manager_session`, or the last `FAILED_WAKES` revivals are all wakes that failed: `TAKEOVER`.
8. Otherwise `WAKE`. While `out` (the manager's profile is out of quota, #929) nothing is sent to
   it: the step is `TAKEOVER` when `room_elsewhere` (a new session would get a profile with room,
   #1278), else `None`; `STALL` and the `TAKEOVER` of step 7 are unchanged.

`quota_move(state, waiting, last_listed_ms, now_ms, can_wake, limit_stopped=False, ended_run_ms=None, card_ms=None)`: the step were the account not out
and no wait stated is `sprints.WAKE`, or it is `sprints.TAKEOVER` while a stated wait stands (only
the quota authorizes that takeover); the service reads it to tell a takeover that is a quota move
and so binds its target.

`stall_reason(state)` is the last revival's `reason` when that revival is not ok and has one, else
`GONE_AGAIN_TEXT`.

`unheld(state, runs, live, engine=())` is what the service calls when it prepares a takeover launch.
It returns, ascending, an `(issue, stage)` for each issue of `state.report.issues` whose effective
stage (`view.effective_stages` with the sprint's engine runs: the stage the console shows, so a run
seen after the report or a moving engine run counts) is not `queued`, `landed`, `held`, `dropped` or
`closed out` and that no holder holds; `stage` is that effective stage. With no report it returns
`()`. A holder is a session run in `runs` that lists the issue while its `project` is the sprint's
`project_id` and its `session_id` is in `live`, or an engine run in `engine` for the issue with the
sprint's project whose `engine_runs.reading` is `moving` or `waiting` (a live engine process that is
neither done nor stopped).

`unheld_block(found)` is the text a takeover prompt carries about those `(issue, stage)` pairs: `""`
for none; else `UNHELD_HEAD`, one `UNHELD_LINE` per pair in the given order, then `UNHELD_TAIL`,
joined by newlines. No line holds `The goal: `, which the prompt's goal parsing looks for.
"""

from collections.abc import Collection, Iterable, Sequence

from agent_tools.console import deliveries, engine_runs, sprints, view
from agent_tools.console.sessions import at_ms as sessions_at_ms
from agent_tools.console.sprints import SprintState
from agent_tools.delivery.engine_ledger import RunState

UNHELD_HEAD = "No running session holds these deliveries any more, though your sprint lists them as in work:"
UNHELD_LINE = "- issue {issue} at stage {stage}"
UNHELD_TAIL = ("Before anything else, name each of them in your next report: say in its status line, "
               "in plain words and without their numbers, that they stopped, and in its next step "
               "how you resume each one.")
GONE_AFTER_MS = 120_000
LIMIT = 3
WINDOW_MS = 3_600_000
FAILED_WAKES = 2
STALL = "stall"
GONE_AGAIN_TEXT = "the manager stopped again after it was brought back"
WORK = "work"
MESSAGE = "message"
CARD = "card"
LIMIT_STOP = "limit"
RUN_ENDED = "run_ended"


def run_endings(events: Iterable, known: dict[tuple[str, int], int] | None = None) -> dict[tuple[str, int], int]:
    found = dict(known or {})
    for event in events:
        payload = event.payload
        if not isinstance(payload, dict) or event.kind not in (deliveries.DELIVERY_GONE, engine_runs.ENGINE_RUN_ENDED):
            continue
        project = event.project if isinstance(event.project, str) else payload.get("project")
        moment = sessions_at_ms(event.at)
        rows = payload.get("issues") if event.kind == deliveries.DELIVERY_GONE else [payload]
        if not isinstance(project, str) or moment is None or not isinstance(rows, list):
            continue
        for row in rows:
            issue = row.get("issue") if isinstance(row, dict) else None
            if isinstance(issue, int) and not isinstance(issue, bool):
                found[(project, issue)] = max(moment, found.get((project, issue), moment))
    return found


def has_work(state: SprintState, waiting: int) -> bool:
    name = view.sprint_state(state, None, waiting)[0]
    if name == sprints.DRAFTING:
        return state.brief is None or state.brief.decision == sprints.CHANGES
    return name in (sprints.STARTING, sprints.ON_TRACK)


def cause(state: SprintState, waiting: int, limit_stopped: bool, ended_run_ms: int | None,
          last_listed_ms: int, card_ms: int | None = None, cards: bool = True) -> str | None:
    if has_work(state, waiting):
        return WORK
    name = view.sprint_state(state, None, waiting)[0]
    if sprints.unread(state) and name not in (sprints.STOPPED, sprints.STOPPING, sprints.CLOSING, sprints.DONE):
        return MESSAGE
    if cards and name == sprints.WAITING and not _card_spent(state, card_ms):
        return CARD
    if limit_stopped:
        return LIMIT_STOP
    if ended_run_ms is not None and ended_run_ms > last_listed_ms:
        return RUN_ENDED
    return None


def _card_spent(state: SprintState, card_ms: int | None) -> bool:
    """Whether an ok revival is at or after the newest open card's time: that card has brought the manager back once (#2520)."""
    return card_ms is not None and any(r.ok and sprints._ms(r.at) >= card_ms for r in state.revivals)


def wake_in_flight(state: SprintState, seen_ms: int, now_ms: int) -> bool:
    last = state.revivals[-1] if state.revivals else None
    woken = [sprints._ms(last.at)] if last is not None and last.how == sprints.WAKE and last.ok and not last.back else []
    woken += [sprints._ms(m.woken_at) for m in state.messages if m.woken_at is not None]
    return bool(woken) and max(woken) > seen_ms and now_ms - max(woken) < GONE_AFTER_MS


def askable(state: SprintState, waiting: int) -> bool:
    """Whether the owner may ask for the sprint's manager (#2445): not a stopped, stopping, closing or done sprint."""
    return view.sprint_state(state, None, waiting)[0] not in (
        sprints.STOPPED, sprints.STOPPING, sprints.CLOSING, sprints.DONE)


def counted(state: SprintState, now_ms: int) -> int:
    return sum(sprints._ms(r.at) > now_ms - WINDOW_MS and not r.early
               and (r.how == sprints.TAKEOVER or (r.how == sprints.WAKE and r.ok and r.back))
               for r in state.revivals)


def _failed_wake(revival: sprints.Revival) -> bool:
    return revival.how == sprints.WAKE and not (revival.ok and revival.back)


def next_step(state: SprintState, waiting: int, last_listed_ms: int, now_ms: int,
              can_wake: bool, out: bool = False, room_elsewhere: bool = False,
              limit_stopped: bool = False, ended_run_ms: int | None = None, asked: bool = False,
              helper_gone: bool = False, card_ms: int | None = None) -> str | None:
    hold = sprints.stated_hold(state, now_ms, helper_gone)
    why = cause(state, waiting, limit_stopped, ended_run_ms, last_listed_ms, card_ms)
    asked = asked and askable(state, waiting)
    ended = ended_run_ms is not None and ended_run_ms > last_listed_ms
    return _step(state, last_listed_ms, now_ms, can_wake, out, room_elsewhere,
                 hold is not None and hold[0] == sprints.WAIT_UNTIL and why != MESSAGE and not ended, why, asked)


def quota_move(state: SprintState, waiting: int, last_listed_ms: int, now_ms: int,
               can_wake: bool, limit_stopped: bool = False, ended_run_ms: int | None = None,
               card_ms: int | None = None) -> bool:
    why = cause(state, waiting, limit_stopped, ended_run_ms, last_listed_ms, card_ms)
    step = _step(state, last_listed_ms, now_ms, can_wake, False, False, False, why)
    hold = sprints.stated_hold(state, now_ms)
    return step == sprints.WAKE or (
        step == sprints.TAKEOVER and hold is not None and hold[0] == sprints.WAIT_UNTIL)


def _step(state: SprintState, last_listed_ms: int, now_ms: int, can_wake: bool,
          out: bool, room_elsewhere: bool, held: bool, why: str | None, asked: bool = False) -> str | None:
    manager = state.manager
    if manager is None or state.stalled is not None:
        return None
    retried = manager.state in (sprints.FAILED, sprints.WAITING) and manager.takeover
    if manager.state != sprints.STARTED and not retried:
        return None
    if why is None and not asked:
        return None
    if held and not asked and not (out and room_elsewhere):
        return None
    since = max(last_listed_ms, sprints._ms(manager.at))
    if state.revivals:
        since = max(since, sprints._ms(state.revivals[-1].at))
    if now_ms - since < GONE_AFTER_MS and not asked:
        return None
    if retried and manager.state == sprints.WAITING and manager.until is not None \
            and now_ms < sprints._ms(manager.until):
        return None
    if counted(state, now_ms) >= LIMIT:
        return None if held else STALL
    last = state.revivals[-FAILED_WAKES:]
    if (retried or not can_wake or state.manager_session is None
            or (len(last) == FAILED_WAKES and all(_failed_wake(r) for r in last))):
        return sprints.TAKEOVER
    if out:
        # The manager's account is out (#929). Another account with room takes the sprint over
        # (#1278); with none, the sprint waits for the reset.
        return sprints.TAKEOVER if room_elsewhere else None
    return sprints.WAKE


def unheld(state: SprintState, runs: Iterable[deliveries.DeliveryState], live: Collection[str],
           engine: Iterable[RunState] = ()) -> tuple[tuple[int, str], ...]:
    if state.report is None:
        return ()
    engine = tuple(engine)
    held = {stage.issue for run in runs
            if run.project == state.project_id and run.session_id in live
            for stage in run.issues}
    held |= {run.issue for run in engine if run.project == state.project_id
             and engine_runs.reading(run) in ("moving", "waiting")}
    shown = engine_runs.sprint_engine(engine, state.project_id,
                                      {issue for issue, _ in state.report.issues}, None)
    idle = (deliveries.QUEUED, sprints.LANDED, sprints.HELD, sprints.DROPPED, sprints.CLOSED_OUT)
    return tuple((issue, stage) for issue, stage, _ in view.effective_stages(state, shown)
                 if stage not in idle and issue not in held)


def unheld_block(found: Sequence[tuple[int, str]]) -> str:
    if not found:
        return ""
    lines = [UNHELD_LINE.format(issue=issue, stage=stage) for issue, stage in found]
    return "\n".join([UNHELD_HEAD, *lines, UNHELD_TAIL])


def stall_reason(state: SprintState) -> str:
    last = state.revivals[-1] if state.revivals else None
    if last is not None and not last.ok and last.reason:
        return last.reason
    return GONE_AGAIN_TEXT
