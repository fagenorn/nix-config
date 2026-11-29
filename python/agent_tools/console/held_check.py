"""A held check whose criterion gives no steps is withheld, and its sprint's manager is asked for them (issue 1791).

Two separate rules decide one read of a project's inbox items (`withhold`):

Withhold. An item raises no card exactly when its `steps_missing` member is true and an open sprint of the
project names its issue (in its report's issues or `inbox`). Open means not stopped and not ended. This
never depends on whether a request was sent: the card stays withheld on every later read while both hold,
and shows once the criterion gets steps or no open sprint names the issue.

Ask. A withheld item gets one `sprint.messaged` row, `{"sprint_id", "goal", "text", "check": <item key>}`,
only when no sprint of the project already holds a `steps` message for that key. The row goes to the
naming open sprint with the largest `stated_seq`, and the sprint folds it as a `MESSAGE_STEPS` message
the owner's sprint block never shows. Once one exists, no row is written again.

This module imports `inbox` and `sprints` only, never `view`: `view` imports `inbox`.
"""
from collections.abc import Iterable

from agent_tools.console import inbox, sprints


def check_name(item: dict) -> str:
    """`AC<criterion>` for a held review, else the item's check id, else its key."""
    if item.get("reason") == inbox.REVIEW_REASON:
        return f'AC{item["criterion"]}'
    return item.get("check_id") or item["key"]


def ask_text(item: dict) -> str:
    question = sprints.cut(item["question"], sprints.MAX_ASK_CHARS)
    return (f'The owner has not been asked the held check {check_name(item)} of issue #{item["issue"]} '
            f'("{question}"): its criterion gives no steps and no pass condition. Under that criterion in the '
            f'issue body, add a "Steps:" (or "Where:") line and a "Pass:" line, and a "Why:" line saying why '
            f'only the owner can check it. The card reaches the owner at the console\'s next read.')


def _named(state: sprints.SprintState) -> set:
    report = state.report
    return set() if report is None else {issue for issue, _ in report.issues} | set(report.inbox)


def withhold(project_id: str, items: list[dict],
             states: Iterable[sprints.SprintState]) -> tuple[list[dict], list[dict]]:
    """`(shown_items, rows)`: the items still raising a card, and the `sprint.messaged` payloads to write."""
    own = [state for state in states if state.project_id == project_id]
    open_sprints = [state for state in own if state.stopped_at is None and sprints.ended_at(state) is None]
    asked = {message.check for state in own for message in state.messages
             if message.kind == sprints.MESSAGE_STEPS and message.check is not None}
    shown, rows = [], []
    for item in items:
        naming = [state for state in open_sprints if item.get("issue") in _named(state)]
        if item.get("steps_missing") is not True or not naming:
            shown.append(item)
            continue
        if item["key"] not in asked:
            asked.add(item["key"])
            sprint = max(naming, key=lambda state: state.stated_seq)
            rows.append({"sprint_id": sprint.sprint_id, "goal": sprint.goal, "text": ask_text(item),
                         "check": item["key"]})
    return shown, rows
