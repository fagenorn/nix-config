"""The warning a manager gets when its account is about to run out of its weekly allowance (issue 2488).

The decisions are here and the service only wires them in (`service.revive`): when the account the manager runs under
reads `WARN_LEFT` percent or less of its weekly allowance left and is not out, the console appends one `sprint.messaged`
row carrying `WARNING_TEXT` and a `low_allowance` key (`warning_key`), and nudges the manager as it does for any message.
A sprint that already holds a message with that key (`warned`) gets no second one, so the warning goes out once per
account and week reset period, across polls and restarts, because the event log is the record. A new week reset or
another account is a new key. It goes whether or not another account has room.

The early move (`move_due`, `room`) follows it: after the manager's next report, or `REPORT_WAIT_SECONDS` after the warning
with none, the console moves the manager to an account that still has more than `WARN_LEFT` percent left, before its
own account is out. The service wires it in `_low_move`, with the same reservation as the page's Move.
"""
from collections.abc import Mapping
from datetime import datetime

from agent_tools.console.sprints import SprintState

WARN_LEFT = 15
REPORT_WAIT_SECONDS = 600

WARNING_TEXT = (
    "Low-allowance warning: the account this session runs under is about to run out of its weekly allowance. "
    "Run `sprint report` now with every issue's stage and status. The console then moves this session to another "
    "account and resumes it there.")


def warning_key(entry: Mapping | None, account_id: str | None) -> str | None:
    """`<account identity>@<week reset>` when the manager profile's capacity-view `entry` reads `WARN_LEFT` or less of its
    week left and is not out, else None.

    The identity is the entry's sign-in account, else `account_id` (the counted reading's), else the profile.
    """
    if entry is None or entry.get("state") == "out":
        return None
    left, reset = entry.get("week_left"), entry.get("week_reset")
    if not isinstance(left, int) or isinstance(left, bool) or left > WARN_LEFT or reset is None:
        return None
    return f"{entry.get('account') or account_id or entry['profile']}@{reset}"


def warned(sprint: SprintState, key: str) -> bool:
    """Whether any message of the sprint carries the warning `key`."""
    return any(message.low_allowance == key for message in sprint.messages)


def move_due(sprint: SprintState, key: str, now: float) -> bool:
    """Whether the sprint holds the warning of `key` and its early move is due at `now` (epoch seconds).

    It is due when the sprint's report is newer than the warning, or `REPORT_WAIT_SECONDS` have passed since the warning.
    """
    warning = next((message for message in sprint.messages if message.low_allowance == key), None)
    if warning is None:
        return False
    since = datetime.fromisoformat(warning.at)
    return ((sprint.report is not None and datetime.fromisoformat(sprint.report.at) > since)
            or now >= since.timestamp() + REPORT_WAIT_SECONDS)


def room(entry: Mapping | None) -> bool:
    """Whether the capacity-view `entry` reads more than `WARN_LEFT` percent of its weekly allowance left: an account the
    early move may take a manager to, one that would not be warned again at once."""
    left = None if entry is None else entry.get("week_left")
    return isinstance(left, int) and not isinstance(left, bool) and left > WARN_LEFT
