"""The warning a manager gets when its account is about to run out of its weekly allowance (issue 2488).

The decisions are here and the service only wires them in (`service.revive`): when the account the manager runs under
reads `WARN_LEFT` percent or less of its weekly allowance left and is not out, the console appends one `sprint.messaged`
row carrying `WARNING_TEXT` and a `low_allowance` key (`warning_keys`), and nudges the manager as it does for any message.
A sprint that already holds a message with that key (`find`) gets no second one, so the warning goes out once per
account and week reset period, across polls and restarts, because the event log is the record. A new week reset or
another account is a new key. A reading with no week reset time names no period, so the feature does nothing for it: no
warning, no early move, no period and no mark kept (the lead's answer of 12 Dec 2026); the ordinary move off an account that
is out is not part of it. A warning goes whether or not another account has room.

The early move (`move_due`, `room`) follows it: after the manager's next report, or `REPORT_WAIT_SECONDS` after the warning
with none, the console moves the manager to an account that still has more than `WARN_LEFT` percent left, before its
own account is out. The service wires it in `_low_move`, with the same reservation as the page's Move.
When the early move is called off, or falls due with no account to go to, the console ends it for that key and appends one
`CALLED_OFF_TEXT` message (`service._call_off_early_move`), in the same append as the row that keeps the key in
`SprintState.low_cancelled`, so the manager that was told to start nothing is told to carry on, once per warning and across a restart.
"""
from collections.abc import Mapping
from datetime import datetime

from agent_tools.console.sprints import Message, SprintState

WARN_LEFT = 15
REPORT_WAIT_SECONDS = 600

WARNING_TEXT = (
    "Low-allowance warning: the account this session runs under is about to run out of its weekly allowance. "
    "Run `sprint report` now with every issue's stage and status, then end your turn and start no new delivery until "
    "this session is moved. The console moves it to another account that has room and resumes it there; it makes no "
    "promise of a move when no other account has room.")

CALLED_OFF_TEXT = (
    "Low-allowance notice: this session will not be moved to another account after all. Carry on with your work on "
    "this account as before; the warning no longer asks you to start no new delivery.")


def warning_keys(entry: Mapping | None, account_id: str | None) -> tuple[str, ...]:
    """The keys `<account identity>@<week reset>` of the manager profile's capacity-view `entry` when it reads `WARN_LEFT` or
    less of its week left, has a week reset time and is not out, else `()`; the first is the key a new warning carries.

    The identities are the entry's sign-in account, else `account_id` (the counted reading's), else the profile, each one
    that is known: a warning sent under one of them still counts once the account is known by another (`find`). An entry
    with no week reset time names no period and gives `()`.
    """
    if entry is None or entry.get("state") == "out" or not entry.get("week_reset"):
        return ()
    left = entry.get("week_left")
    if not isinstance(left, int) or isinstance(left, bool) or left > WARN_LEFT:
        return ()
    names = dict.fromkeys(name for name in (entry.get("account"), account_id, entry["profile"]) if name)
    return tuple(f"{name}@{entry['week_reset']}" for name in names)


def find(sprint: SprintState, keys: tuple[str, ...]) -> Message | None:
    """The sprint's warning message carrying one of `keys`, else None."""
    return next((message for message in sprint.messages if message.low_allowance in keys), None)


def move_due(sprint: SprintState, keys: tuple[str, ...], now: float) -> str | None:
    """The key of the sprint's warning among `keys` when its early move is due at `now` (epoch seconds), else None.

    It is due when the sprint's report is newer than the warning, or `REPORT_WAIT_SECONDS` have passed since the warning.
    """
    warning = find(sprint, keys)
    if warning is None:
        return None
    since = datetime.fromisoformat(warning.at)
    due = ((sprint.report is not None and datetime.fromisoformat(sprint.report.at) > since)
           or now >= since.timestamp() + REPORT_WAIT_SECONDS)
    return warning.low_allowance if due else None


def unanswered(sprint: SprintState) -> bool:
    """Whether the sprint holds a warning that its latest report does not follow: a repeat of that report is stored
    again (`service.report_sent`), so that it answers the warning."""
    if sprint.report is None:
        return False
    reported = datetime.fromisoformat(sprint.report.at)
    return any(message.low_allowance is not None and datetime.fromisoformat(message.at) >= reported
               for message in sprint.messages)


def room(entry: Mapping | None) -> bool:
    """Whether the capacity-view `entry` reads more than `WARN_LEFT` percent of its weekly allowance left: an account the
    early move may take a manager to, one that would not be warned again at once."""
    left = None if entry is None else entry.get("week_left")
    return isinstance(left, int) and not isinstance(left, bool) and left > WARN_LEFT
