"""Whether the helper a report waits on still runs (#2490, ADR-console-020): one pure reading, no clock, file or log.

A report may type its wait with `wait_helper` (`sprints.Report.wait_helper`, a `(kind, id)` tuple). `liveness(helper,
sessions, engine_states)` reads that helper from what the console already holds and answers True (alive), False (gone) or
None (not seen, or no helper):

- a `delivery` is the engine run whose `RunState.run` is the id: alive when `engine_runs.reading` is `moving` or `waiting`,
  gone when it is `done`, `stopped` or `not_running`;
- a `session` is the registry session with that id: alive while a turn is in progress (`working`, or waiting on a permission
  or an answer), gone when it is `idle`, at its `limit` or `ended`.

A newer run of the same issue moves the awaited one to the poll's `earlier` runs, which the lookup reads as well; a session
the registry poll confirmed gone (`sessions.gone_ids`) reads gone though the fold dropped it. Engine states are empty until the
first poll after a restart, so a run it has not seen reads None, and the wait then holds to its `wait_until`. The reading is made fresh on every
poll and never logged: both sources survive a restart, and a resumed session reads alive again.

`ended_ms` gives the instant a gone helper ended (a delivery run's `last_event`, a session's `state_ms`) and `unnoticed_at`
(#2753) the instant its wait starts to read as needing the manager: `UNNOTICED_AFTER_MS` (5 minutes) after `max(end, the wait's
helper_since)`, or the wait's `wait_until` when that is earlier, and None when the manager picked it up after the end (a later
report, a stored reply, a start of another run of the sprint). `view.sprint_quiet_for` reads from that instant as an idle manager;
`stated_hold` is unchanged, so the nudge and the revival still release the wait at once.

`waited_text(elapsed_ms)` is the wait's age in plain words as the published `helper` carries it, `waited 12 min`; its text
changes where `sprints.ago_text`'s does (each minute, hour and day), which `clock_due.ago` names.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.console import engine_runs, sessions as sessions_module

DELIVERY = "delivery"
SESSION = "session"
ALIVE_RUNS = ("moving", "waiting")
ALIVE_SESSIONS = (sessions_module.WORKING, sessions_module.WAITING_ANSWER, sessions_module.WAITING_PERMISSION)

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


def ended_ms(helper: tuple[str, str] | None, sessions: Iterable[sessions_module.SessionState],
             engine_states: Iterable[engine_runs.RunState]) -> int | None:
    """The instant a gone `helper` ended (#2753), epoch milliseconds: a delivery run's `last_event`, a session's `state_ms`.

    None when the helper names none, is alive, is not seen, or is a session with no time (one the registry poll confirmed
    gone that the fold no longer lists)."""
    if helper is None:
        return None
    kind, ident = helper
    if kind == DELIVERY:
        for run in engine_states:
            if run.run == ident:
                if engine_runs.reading(run) in ALIVE_RUNS or run.last_event is None:
                    return None
                return int(parse_rfc3339_utc(run.last_event).timestamp() * 1000)
        return None
    if kind == SESSION:
        for session in sessions:
            if session.session_id == ident:
                return None if session.state in ALIVE_SESSIONS else session.state_ms
    return None


def unnoticed_at(ended_ms: int | None, since_ms: int | None, until_ms: int | None, acted_ms: int | None) -> int | None:
    """The instant a gone helper's wait starts to read as needing the manager (#2753), epoch milliseconds, else None.

    The end counts from `max(ended_ms, since_ms)`: the report that stated the wait is never a pickup, and a run that ended
    before the wait counts from the wait. The instant is `UNNOTICED_AFTER_MS` after it, or the wait's `until_ms` when that
    is earlier. None when the end is not known, or when `acted_ms` (the manager's latest pickup) is after the end."""
    if ended_ms is None:
        return None
    end = ended_ms if since_ms is None else max(ended_ms, since_ms)
    if acted_ms is not None and acted_ms > end:
        return None
    instant = end + UNNOTICED_AFTER_MS
    return instant if until_ms is None else min(instant, until_ms)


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
