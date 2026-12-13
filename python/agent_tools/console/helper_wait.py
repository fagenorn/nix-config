"""Whether the helper a report waits on still runs (#2490, ADR-console-020): one pure reading, no clock, file or log.

A report may type its wait with `wait_helper` (`sprints.Report.wait_helper`, a `(kind, id)` tuple). `liveness(helper,
sessions, engine_states)` reads that helper from what the console already holds and answers True (alive), False (gone) or
None (not seen, or no helper):

- a `delivery` is the engine run whose `RunState.run` is the id: alive when `engine_runs.reading` is `moving` or `waiting`,
  gone when it is `done`, `stopped` or `not_running`;
- a `session` is the registry session with that id: alive while a turn is in progress (`working`, or waiting on a permission
  or an answer), gone when it is `idle`, at its `limit` or `ended`.

A newer run of the same issue moves the awaited one to the poll's `earlier` runs, which the lookup reads as well; a session
the registry poll confirmed gone (`sessions.session_and_gone_ends`) reads gone though the fold dropped it, and ended when it rested. Engine states are empty until the
first poll after a restart, so a run it has not seen reads None, and the wait then holds to its `wait_until`. The reading is made fresh on every
poll and never logged: both sources survive a restart, and a resumed session reads alive again.

`unnoticed` (#2753) gives the sprint's `(unnoticed_ms, picked_ms)` of a gone helper, which ended at a delivery run's last decisive
event, or at the poll that first read it with no engine and no recorded end when that is later or the run recorded no event
(`RunState.gone_ms`), or at a session's `state_ms`: the instant its wait starts to read as needing the manager (`UNNOTICED_AFTER_MS`, 5 minutes, after the end, or
the wait's `wait_until` when that is earlier), or, when the manager picked it up after the end (any report, including one that
renews the wait, a stored reply, the recorded start of another run of the sprint, a session's output or check), that pickup, which moves the sprint as any
signal does. Times are compared to the microsecond; a poll date after the view's own time is no date. `view.sprint_quiet_for` reads both from `WaitSignals`; `stated_hold` is unchanged,
so the nudge and the revival still release the wait at once.

`waited_text(elapsed_ms)` is the wait's age in plain words as the published `helper` carries it, `waited 12 min`; its text
changes where `sprints.ago_text`'s does (each minute, hour and day), which `clock_due.ago` names.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone

from agent_tools.console import engine_runs, sessions as sessions_module, sprints
from agent_tools.console.manager import is_manager_session

DELIVERY = "delivery"
SESSION = "session"
ALIVE_RUNS = ("moving", "waiting")
ALIVE_SESSIONS = (sessions_module.WORKING, sessions_module.WAITING_ANSWER, sessions_module.WAITING_PERMISSION)

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MINUTE_MS = 60_000
UNNOTICED_AFTER_MS = 5 * _MINUTE_MS  # how long a gone helper's wait stands unnoticed before it reads as needing the manager (#2753)
_HOUR_MS = 60 * _MINUTE_MS
_DAY_MS = 24 * _HOUR_MS


def liveness(helper: tuple[str, str] | None, sessions: Iterable[sessions_module.SessionState],
             engine_states: Iterable[engine_runs.RunState], gone_sessions: Collection[str] = ()) -> bool | None:
    """True while `helper` runs, False once it is gone, None when it names none or the console has not seen it.

    `engine_states` hold every root run the console reads, the issue's older ones too, and `gone_sessions` the sessions the
    registry poll confirmed gone, which the session fold no longer lists."""
    if helper is None:
        return None
    kind, ident = helper
    if kind == DELIVERY:
        for run in engine_states:
            if run.run == ident:
                return engine_runs.reading(run) in ALIVE_RUNS
        return None
    if kind == SESSION:
        for session in sessions:
            if session.session_id == ident:
                return session.state in ALIVE_SESSIONS
        return False if ident in gone_sessions else None
    return None


def _ended_us(helper: tuple[str, str] | None, sessions: Iterable[sessions_module.SessionState],
              engine_states: Iterable[engine_runs.RunState], now_ms: int | None = None,
              gone_sessions: Collection[str] = ()) -> int | None:
    """The instant a gone helper ended, epoch microseconds, None when it names none, is alive, is not seen, or is a session with no time.

    A session the registry poll removed ended at the end `gone_sessions` holds for it when that is a mapping (`sessions.session_and_gone_ends`).

    A delivery run ended at its last decisive event (`decided_at`, so a housekeeping `process_stopped` after the stop does not
    move it); one that died with no recorded end (the `no-record` stop) at the later of that and the poll that first read it so
    (`RunState.gone_ms`), or at that poll alone when it recorded no event. A poll date later than `now_ms` is no date, as no
    poll has read the run yet."""
    if helper is None:
        return None
    kind, ident = helper
    if kind == DELIVERY:
        for run in engine_states:
            if run.run == ident:
                if engine_runs.reading(run) in ALIVE_RUNS:
                    return None
                ended = _us(run.decided_at or run.last_event)
                polled = run.gone_ms if run.gone_ms is None or now_ms is None or run.gone_ms <= now_ms else None
                return max((us for us in (ended, None if polled is None else polled * 1000) if us is not None), default=None)
        return None
    if kind == SESSION:
        for session in sessions:
            if session.session_id == ident:
                return None if session.state in ALIVE_SESSIONS or session.state_ms is None else session.state_ms * 1000
        removed = gone_sessions.get(ident) if isinstance(gone_sessions, Mapping) else None
        return None if removed is None else removed * 1000
    return None


def _us(text: object) -> int | None:
    """Epoch microseconds of an ISO time (`Z` or an offset), None for one that does not read."""
    try:
        parsed = datetime.fromisoformat(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return (parsed - _EPOCH) // timedelta(microseconds=1) if parsed.tzinfo else int(parsed.timestamp() * 1_000_000)


def _pickup_us(state: sprints.SprintState, runs: Iterable[engine_runs.RunState], helper_run: str | None,
               named: Collection[int], activity: Iterable[int] = ()) -> int | None:
    """The manager's latest pickup of a gone helper's wait: the later of the report's time, a stored reply's time
    (`Message.replies`) and the recorded start (`RunState.started_at`, kept after the result is stored) of a run of the sprint
    other than the helper: one of its issues (`named`) or one its manager session started, or an `activity` time in microseconds. A time that does not read is left out."""
    times = [] if state.report is None else [state.report.at]
    times += [at for message in state.messages for _, at in message.replies]
    times += [run.started_at for run in runs
              if run.run != helper_run and run.started_at is not None and run.project == state.project_id
              and (run.issue in named or (run.starter is not None and is_manager_session(state, run.starter)))]
    return max([us for us in map(_us, times) if us is not None] + list(activity), default=None)


def unnoticed(state: sprints.SprintState, sessions: Iterable[sessions_module.SessionState],
              engine_states: Sequence[engine_runs.RunState], named: Collection[int],
              now_ms: int | None = None, activity: Iterable[int | None] = (),
              gone_sessions: Collection[str] = ()) -> tuple[int | None, int | None]:
    """`(unnoticed_ms, picked_ms)` of a sprint whose typed wait names a gone helper (#2753), epoch milliseconds.

    `unnoticed_ms` is the instant the wait starts to read as needing the manager: `UNNOTICED_AFTER_MS` after the end, or the
    wait's `wait_until` (the first whole millisecond not under it, as `sprints.stated_hold` releases it) when that is earlier.
    When the manager picked the wait up after the end, to the microsecond (a report, even one that renews the wait, a stored
    reply, the start of another run of the sprint, or a time of `activity`, the sprint's session output and check, which only a
    time after the end counts), `picked_ms` is that pickup, which moves the sprint like any signal, and
    `unnoticed_ms` is None. Both None when the end is unknown. `now_ms` is the view's time: a poll date after it is no date."""
    report = state.report
    if report is None or report.wait_helper is None:
        return None, None
    end = _ended_us(report.wait_helper, sessions, engine_states, now_ms, gone_sessions)
    if end is None:
        return None, None
    helper_run = report.wait_helper[1] if report.wait_helper[0] == DELIVERY else None
    picked = _pickup_us(state, engine_states, helper_run, named, [ms * 1000 for ms in activity if ms is not None])
    if picked is not None and picked > end:
        return None, picked // 1000
    until = None if report.wait_until is None else sprints._wait_us(report.wait_until)
    instant = -(-end // 1000) + UNNOTICED_AFTER_MS
    return (instant if until is None else min(instant, -(-until // 1000))), None


def waited_text(elapsed_ms: int) -> str:
    """The wait's age in plain words: `waited under a minute`, `waited 12 min`, `waited 3 h`, `waited 2 days`."""
    elapsed = max(elapsed_ms, 0)
    if elapsed < _MINUTE_MS:
        return "waited under a minute"
    if elapsed < _HOUR_MS:
        return f"waited {elapsed // _MINUTE_MS} min"
    if elapsed < _DAY_MS:
        return f"waited {elapsed // _HOUR_MS} h"
    days = elapsed // _DAY_MS
    return "waited 1 day" if days == 1 else f"waited {days} days"
