"""The warning a manager gets when its account is about to run out of its weekly allowance (issue 2488).

The decisions are here and the service only wires them in (`service.revive`): when the account the manager runs under
reads `WARN_LEFT` percent or less of its weekly allowance left and is not out, the console appends one `sprint.messaged`
row carrying `WARNING_TEXT` and a `low_allowance` key (`warning_key`), and nudges the manager as it does for any message.
A sprint that already holds a message with that key (`warned`) gets no second one, so the warning goes out once per
account and week reset period, across polls and restarts, because the event log is the record. A new week reset or
another account is a new key. It goes whether or not another account has room.
"""
from collections.abc import Mapping

from agent_tools.console.sprints import SprintState

WARN_LEFT = 15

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
