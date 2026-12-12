"""The warning a manager gets when its account is about to run out of its weekly allowance (issue 2488).

The decisions are here and the service only wires them in (`service.revive`): when the account the manager runs under
reads `WARN_LEFT` percent or less of its weekly allowance left and is not out, the console appends one `sprint.messaged`
row carrying `WARNING_TEXT` and a `low_allowance` key (`warning_keys`), and nudges the manager as it does for any message.
A sprint that already holds a message with that key (`find`) gets no second one, so the warning goes out once per
account and week reset period, across polls and restarts, because the event log is the record. A new week reset or
another account is a new key. A week with no reset time reads `unknown`, a key no one tells apart from the next week's, so a
warning under it lasts `UNKNOWN_PERIOD_SECONDS` (one week) and no longer silences, triggers or holds a move after that. It goes whether or not another account has room.

The early move (`move_due`, `room`) follows it: after the manager's next report, or `REPORT_WAIT_SECONDS` after the warning
with none, the console moves the manager to an account that still has more than `WARN_LEFT` percent left, before its
own account is out. The service wires it in `_low_move`, with the same reservation as the page's Move.
"""
from collections.abc import Mapping
from datetime import datetime

from agent_tools.console.sprints import Message, SprintState

WARN_LEFT = 15
REPORT_WAIT_SECONDS = 600
UNKNOWN_PERIOD_SECONDS = 7 * 86400

WARNING_TEXT = (
    "Low-allowance warning: the account this session runs under is about to run out of its weekly allowance. "
    "Run `sprint report` now with every issue's stage and status, then end your turn and start no new delivery until "
    "this session is moved. The console moves it to another account that has room and resumes it there; it makes no "
    "promise of a move when no other account has room.")


def warning_keys(entry: Mapping | None, account_id: str | None) -> tuple[str, ...]:
    """The keys `<account identity>@<week reset>` of the manager profile's capacity-view `entry` when it reads `WARN_LEFT` or
    less of its week left and is not out, else `()`; the first is the key a new warning carries.

    The identities are the entry's sign-in account, else `account_id` (the counted reading's), else the profile, each one
    that is known: a warning sent under one of them still counts once the account is known by another (`find`). A week with
    no reset time reads `unknown`.
    """
    if entry is None or entry.get("state") == "out":
        return ()
    left = entry.get("week_left")
    if not isinstance(left, int) or isinstance(left, bool) or left > WARN_LEFT:
        return ()
    reset = entry.get("week_reset") or "unknown"
    names = dict.fromkeys(name for name in (entry.get("account"), account_id, entry["profile"]) if name)
    return tuple(f"{name}@{reset}" for name in names)


def find(sprint: SprintState, keys: tuple[str, ...], now: float) -> Message | None:
    """The sprint's newest warning message carrying one of `keys` that is still of its period at `now` (epoch seconds), else None.

    A key with an `unknown` week reset names no period, so its warning is of the period only for `UNKNOWN_PERIOD_SECONDS`
    after it was sent: a later week's warning is a new one, and `SprintState.low_cancelled` forgets the old one's called-off mark."""
    live = [message for message in sprint.messages if message.low_allowance in keys and (
        not message.low_allowance.endswith("@unknown")
        or now < datetime.fromisoformat(message.at).timestamp() + UNKNOWN_PERIOD_SECONDS)]
    return live[-1] if live else None


def move_due(sprint: SprintState, keys: tuple[str, ...], now: float) -> str | None:
    """The key of the sprint's warning among `keys` when its early move is due at `now` (epoch seconds), else None.

    It is due when the sprint's report is newer than the warning, or `REPORT_WAIT_SECONDS` have passed since the warning.
    """
    warning = find(sprint, keys, now)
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
