"""The checks that need a person, their addressee and the daily card (#2276). Pure: no clock, no file, no log.

Decisions (the plan's D1-D4 and D9):

D1 Person checks. An open, ready (`inbox.is_not_ready` false), not waiting (no `wait` mapping) tracker item
whose `kind` is one of `PERSON_KINDS` (`manual-check`, `verdict`, `owner-review`) and whose `answers` include
`ACCEPT` (`eligible`). Not an approval or paid approval (money), an act (hands), a failed check (the failure card)
or a stale check (never shown).

D2 Accept. Each member keeps its own `answers`; Accept all answers `ACCEPT` to each member it covers.

D3 One card per project per day, whoever its members are addressed to. The key is
`held-checks/<project_id>/<YYYY-MM-DD>`: the UTC date of `now_ms`, or, with no clock, of the earliest member
`ready_since`. Routing is a property of a member (`to`, `to_owner_at`), never of the card, so two starters or a
staggered handoff never make a second card. `daily_cards` orders members by `(ready_since, item key)` and cards
by project.

D4 Addressee and its clock. A check is addressed to the colleague who started the sprint that names its issue
(`sprint_of(project_id, issue).started_by`) for `TO_OWNER_AFTER_MS` (three days) from `ready_since`, the time it
could first be answered (never `waiting_since`: a check blocked for days starts its three days when it becomes
ready); after that, with no naming sprint, with a sprint the owner started, or with no clock (`now_ms` None:
the three days never pass), `to` is None, the owner. A record whose `ready_since` is missing or does not parse counts
as just ready: it never moves to the owner and sets no day. `sprint_of` comes in as an argument because this module
imports neither `view` nor `guest`. Each comparison with the clock names the instant it next flips to `clock_due` (#2590: the handover
of `addressed` and the UTC day of a card's key).

D9 Accept all by membership. `viewer_members(card, viewer)` are the members whose `to` is the viewer (None for the
owner). `membership(pairs)` is the one canonical digest of the ordered `(key, version)` pairs, so the view, the
service and the guest door, which holds member dicts and not records, compute the same value from what each has.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from agent_tools.canonical import telemetry_digest
from agent_tools.console import clock_due, inbox
from agent_tools.console.sprints import SprintState

PERSON_KINDS = ("manual-check", "verdict", "owner-review")
ACCEPT = "passed"
TO_OWNER_AFTER_MS = 3 * 86_400_000
REASON = "held_checks"
KIND = "held-checks"
UNDATED = "undated"


def person_check(item: Mapping) -> bool:
    """Whether `item` is the kind of check that needs a person, open or answered: its kind and an `ACCEPT` answer."""
    answers = item.get("answers")
    return item.get("kind") in PERSON_KINDS and isinstance(answers, (list, tuple)) and ACCEPT in answers


def eligible(item: Mapping) -> bool:
    """Whether `item` is a check that needs a person: open, ready, not waiting and acceptable (D1)."""
    return (person_check(item) and item.get("answered") is not True
            and not inbox.is_not_ready(item) and not isinstance(item.get("wait"), Mapping))


def _millis(text: object) -> int | None:
    if not isinstance(text, str):
        return None
    try:
        return int(datetime.fromisoformat(text).timestamp() * 1000)
    except ValueError:
        return None


def _ready_ms(record) -> int | None:
    return _millis(getattr(record, "ready_since", None))


def addressed(login: str | None, since_ms: int | None, now_ms: int | None) -> str | None:
    """The login a card that began to wait at `since_ms` is addressed to at `now_ms`, or None for the owner: the
    colleague's `login` for `TO_OWNER_AFTER_MS` from `since_ms`; with no `login` the owner's; with no clock or no
    parsed `since_ms` (it counts as just begun) the three days never pass (D4, shared with the sprint cards, #2402)."""
    if login is None or now_ms is None or since_ms is None:
        return login
    return login if not clock_due.reaches(now_ms, since_ms, TO_OWNER_AFTER_MS) else None


def _owner_at(since_ms: int) -> str:
    return (datetime.fromtimestamp(since_ms / 1000, timezone.utc) + timedelta(milliseconds=TO_OWNER_AFTER_MS)).isoformat()


def card_address(login: str | None, since: object, now_ms: int | None) -> tuple[str | None, str | None]:
    """`(to, to_owner_at)` of a card that began to wait at the ISO time `since`: `addressed`, and the time it comes to
    the owner (None when `to` is None or `since` does not parse)."""
    since_ms = _millis(since)
    to = addressed(login, since_ms, now_ms)
    return to, (None if to is None or since_ms is None else _owner_at(since_ms))


def addressee(record, sprint_of: Callable[[str, object], SprintState | None],
              now_ms: int | None) -> str | None:
    """The login `record` is addressed to now, or None for the owner (D4)."""
    item = record.item
    sprint = sprint_of(item.get("project_id"), item.get("issue"))
    return addressed(None if sprint is None else sprint.started_by, _ready_ms(record), now_ms)


def handoff_ms(record, sprint_of: Callable[[str, object], SprintState | None]) -> int | None:
    """The time a check a colleague's sprint names came to the owner (`ready_since` plus `TO_OWNER_AFTER_MS`), or None
    when no sprint names it, its starter is unknown or its `ready_since` is missing or does not parse: such a check
    was never a colleague's to hand over, so none of its time is clipped."""
    item = record.item
    sprint = sprint_of(item.get("project_id"), item.get("issue"))
    ready = _ready_ms(record)
    if sprint is None or sprint.started_by is None or ready is None:
        return None
    return ready + TO_OWNER_AFTER_MS


@dataclass(frozen=True)
class Member:
    record: object
    to: str | None
    to_owner_at: str | None


@dataclass(frozen=True)
class HeldCard:
    project_id: str
    day: str
    members: tuple[Member, ...]

    @property
    def key(self) -> str:
        return f"{KIND}/{self.project_id}/{self.day}"


def _member(record, sprint_of, now_ms: int | None) -> Member:
    to = addressee(record, sprint_of, now_ms)
    ready = _ready_ms(record)
    if to is None or ready is None:
        return Member(record, to, None)
    return Member(record, to, _owner_at(ready))


def _order(record) -> tuple:
    ready = _ready_ms(record)
    return (ready is None, ready or 0, str(record.item.get("key")))


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).date().isoformat()


def daily_cards(records: Iterable, sprint_of: Callable[[str, object], SprintState | None],
                now_ms: int | None) -> list[HeldCard]:
    """One card per project holding every eligible record, whoever it is addressed to (D3)."""
    by_project: dict[str, list] = {}
    for record in records:
        if eligible(record.item):
            by_project.setdefault(record.item.get("project_id"), []).append(record)
    cards = []
    for project_id in sorted(by_project, key=str):
        ordered = sorted(by_project[project_id], key=_order)
        if now_ms is not None:
            day = _day(now_ms)
            clock_due.midnight(now_ms)  # the card's key names the UTC day
        else:
            dated = [ms for ms in map(_ready_ms, ordered) if ms is not None]
            day = _day(min(dated)) if dated else UNDATED
        cards.append(HeldCard(project_id, day, tuple(_member(r, sprint_of, now_ms) for r in ordered)))
    return cards


def viewer_members(card: HeldCard, viewer: str | None) -> list[Member]:
    """The members addressed to `viewer` (None for the owner), in card order."""
    return [member for member in card.members if member.to == viewer]


def pairs(members: Iterable[Member]) -> list[tuple[str, str | None]]:
    return [(m.record.item["key"], m.record.item.get("version")) for m in members]


def membership(pairs: Sequence[tuple[str, str | None]]) -> str:
    """The digest of the ordered `(key, version)` pairs a card's Accept all covers (D9)."""
    return telemetry_digest([[key, version] for key, version in pairs])
