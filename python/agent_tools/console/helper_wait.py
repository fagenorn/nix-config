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

`waited_text(elapsed_ms)` is the wait's age in plain words as the published `helper` carries it, `waited 12 min`; its text
changes where `sprints.ago_text`'s does (each minute, hour and day), which `clock_due.ago` names.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from agent_tools.console import engine_runs, sessions as sessions_module

DELIVERY = "delivery"
SESSION = "session"
ALIVE_RUNS = ("moving", "waiting")
ALIVE_SESSIONS = (sessions_module.WORKING, sessions_module.WAITING_ANSWER, sessions_module.WAITING_PERMISSION)

_MINUTE_MS = 60_000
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
