"""The card that is not ready for the owner: a tracker item whose open blockers keep it from being acted on (#1805).

An item is not ready when its `blocked_by` (the open issues that block it, `inbox.read_items`) is a non-empty list of
issue numbers. A `blocked_by` that is missing, not a list, or holds anything but integers reads as ready, so a
malformed read never hides a card. Every reader of the owner's waiting items asks `is_not_ready` (the view's
heading and cards, the manager's waiting count, the digest's moments), so none counts what the desk does not.

The view keeps a not-ready item out of `inbox_items`, the headline, every sentence branch, `inbox.open`, the project
entries' open records and so every sprint's `waiting` and `ball`, and lists it in `inbox.coming_up`, ordered like the
open tracker items, each entry the item's inbox entry plus `"not_ready": {"text", "issues"}`: `issues` are the
blockers ascending, and `text` is "Not ready yet; the <sprint title> sprint will tell you." naming the first live
drafted sprint of the item's project whose report names a blocker, else "Not ready yet; #<n> comes first." with the
smallest blocker. Nothing is stored: the list is derived on each read, so a blocker that closes drops the line on the
next tracker read.
"""
from collections.abc import Callable, Iterable, Mapping

from agent_tools.console.sprints import SprintState, ended_at, sprint_title

NOT_READY_SPRINT_TEXT = "Not ready yet; the {title} sprint will tell you."
NOT_READY_ISSUE_TEXT = "Not ready yet; #{issue} comes first."


def blockers(item: Mapping) -> list[int]:
    """The open issues that block `item`, ascending; `[]` when the member is missing or malformed."""
    found = item.get("blocked_by")
    if not isinstance(found, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in found):
        return []
    return sorted(set(found))


def is_not_ready(item: Mapping) -> bool:
    """Whether `item` has open blockers."""
    return bool(blockers(item))


def split(records: Iterable) -> tuple[list, list]:
    """`records` (inbox records) split in order into the ready ones and the not-ready ones."""
    records = list(records)
    return ([r for r in records if not is_not_ready(r.item)], [r for r in records if is_not_ready(r.item)])


def reason(item: Mapping, drafted: Iterable[SprintState], named: Callable[[SprintState], set]) -> dict:
    """The not-ready line of `item`: the first live sprint of `drafted` whose `named` issues hold a blocker is the
    one that will tell the owner, else the smallest blocker comes first."""
    found = blockers(item)
    sprint = next((s for s in drafted if ended_at(s) is None and not named(s).isdisjoint(found)), None)
    text = (NOT_READY_SPRINT_TEXT.format(title=sprint_title(sprint)) if sprint is not None
            else NOT_READY_ISSUE_TEXT.format(issue=found[0]))
    return {"text": text, "issues": found}
