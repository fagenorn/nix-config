"""Whether a manager's session still exists, read from the clients' full listing (#2445, ADR-console-123).

A registry file with a live process id says a session is there; it does not say the client still lists
it. A session the client removed keeps a registry file until its process ends, so the registry alone shows
a gone manager as idle. The full listing (`claude agents --json --all`, `nudge.read_full_listing`) lists
every session of a profile, stopped ones included, so a manager session it shows under no profile is gone.

Nothing here reads a clock, a file or a process: the service passes every time in milliseconds and every
listing it read. `is_gone` names the instant its comparison with the clock next flips to `clock_due` (#2590).

`GONE_READINGS` (2) consecutive readings that show a session under no profile are one `session.unlisted`
row; `PRESENCE_EVERY_MS` (60 s) is the least time between two readings of one session.

`due(open_sprints, folded, seen, now_ms)` returns `(sprint_id, session_id)` for each sprint to read, in
sprint-id order: its manager is `started` with a known `manager_session`, it is not stopping, stopped or
closing, the session's folded state is one of `sessions.STATES` and not `working` (an ended or unlisted
session needs no reading), and the session has no reading younger than `PRESENCE_EVERY_MS`.

`Absence(count, at_ms)` is the readings in a row that did not show a session, and the time of the last
reading. `reading(seen, session_id, listings, now_ms)` returns the new `Absence` and whether a
`session.unlisted` row is due. `listings` holds one set of session ids per scanned profile, `None` for a
profile whose listing could not be read. No readable listing, or an unreadable one among the indexes of
`must_read` (all of them when None; the service passes the manager's own profile and the one that last showed the session), is no reading: the
count stays and only the time moves, while an unreadable listing outside `must_read` is ignored, so a signed-out
profile cannot hide every manager. A readable listing that shows the session resets the count to 0, whatever
is unreadable. The count reaching `GONE_READINGS` says unlisted.

`is_gone(state, listed, unlisted, last_listed_ms, now_ms, after_ms)` is whether the sprint's manager reads
as gone: it is `started`, the sprint is not stopping, stopped, closing or ended, no session carrying its name is listed, and its session is held as unlisted or
no session carried its name for `after_ms` (the service passes `revive.GONE_AFTER_MS`), counted from the
later of `last_listed_ms` and the manager's start.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from agent_tools.console import clock_due, sessions, sprints
from agent_tools.console.sprints import SprintState

GONE_READINGS = 2
PRESENCE_EVERY_MS = 60_000


@dataclass(frozen=True)
class Absence:
    count: int
    at_ms: int


def _stopping(state: SprintState) -> bool:
    return (state.stop_at is not None or state.stopped_at is not None
            or state.closing is not None or sprints.ended_at(state) is not None)


def due(open_sprints: Mapping[str, SprintState], folded: Mapping[str, sessions.SessionState],
        seen: Mapping[str, Absence], now_ms: int) -> list[tuple[str, str]]:
    found = []
    for sprint_id in sorted(open_sprints):
        state = open_sprints[sprint_id]
        session_id = state.manager_session
        if (state.manager is None or state.manager.state != sprints.STARTED or session_id is None
                or _stopping(state)):
            continue
        session = folded.get(session_id)
        if session is None or session.state not in sessions.STATES or session.state == sessions.WORKING:
            continue
        last = seen.get(session_id)
        if last is not None and now_ms - last.at_ms < PRESENCE_EVERY_MS:
            continue
        found.append((sprint_id, session_id))
    return found


def reading(seen: Mapping[str, Absence], session_id: str,
            listings: Sequence[Collection[str] | None], now_ms: int,
            must_read: Collection[int] | None = None) -> tuple[Absence, bool]:
    last = seen.get(session_id)
    count = 0 if last is None else last.count
    read = [shown for shown in listings if shown is not None]
    if any(session_id in shown for shown in read):
        return Absence(0, now_ms), False
    required = range(len(listings)) if must_read is None else must_read
    if not read or any(listings[index] is None for index in required):
        return Absence(count, now_ms), False
    count += 1
    return Absence(count, now_ms), count >= GONE_READINGS


def is_gone(state: SprintState, listed: bool, unlisted: bool, last_listed_ms: int, now_ms: int,
            after_ms: int) -> bool:
    if (state.manager is None or state.manager.state != sprints.STARTED or listed
            or _stopping(state)):
        return False
    since = max(last_listed_ms, sprints._ms(state.manager.at))
    return unlisted or clock_due.reaches(now_ms, since, after_ms)
