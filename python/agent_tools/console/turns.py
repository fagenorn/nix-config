"""Whose turn a running sprint is waiting on (#1806): one of four turns, decided by the rule that wrote its now-sentence.

`view.py` decides a sprint's now-sentence by the first rule that holds (`sprint_now`), and returns the rule beside the
sentence. `sprint_turn` maps that rule to a turn, so the label and the sentence always come from the same rule:

- `owner`: an owner rule wrote the sentence (a stop is not one): a manager that cannot hear the console, an open
  permission card, a manager that failed to start, a brief waiting on the owner, an open question, a waiting item, a
  stall or no progress. When a run moves (#2303) the moving sentence ("Building 3 issues: ...") stands in the sentence
  and the label stays. Work finished since the sprint's oldest open card opened (#2401) stands in the sentence of an
  open question or a waiting item the same way, after the moving sentence, and the label stays.
- `card_wait` (#2401): a stated wait still ahead with its reason stands in the sentence of an open question or a waiting
  item, after the moving sentence. The wait is the manager's, not the reader's, so the turn is `paused` with no time and
  its label counts the open cards ("1 card open", "2 cards open") in the quiet paused look, never "waits on you"; a wait
  stated without a reason leaves the card's sentence and the owner's turn.
- `paused`: the manager's quota (its sentence, its move note or the moving sentence in their place; until the quota's
  end), and, with no run moving and no refusal shown, a stated pause (no time), a stated wait still ahead (until its
  time) or the delivery's usage-limit sentence (until its end, when it shows one).
- `lead`: a shown merge refusal (`sprints.merge_refused`), ranked below the manager's quota and above a stated pause, a
  stated wait and the delivery's usage limit (#2303): a refusal under the quota is paused until its end, any other is the
  lead's, with the moving sentence and the refusal beside it when a run moves.
- `moving`: every other rule, labelled "may be stuck" when nobody holds the ball. A run that moves (whatever a stated
  wait, a stated pause or a usage limit says), a free host slot, CI, the land lock and a sprint that is idle with no
  stated reason are all moving. A typed wait on an ended helper that nobody picked up is moving only until 5 minutes after
  the end (or its stated time when earlier), then "may be stuck" like an idle manager (#2753).

A sprint whose owner-turn cards are all addressed to the colleague who started it (#2402, ADR-console-118) keeps the
`owner` turn, so `RANK` and `order` are unchanged, but reads `COLLEAGUE_TEXT` ("waits on <login>") and its
entry carries `turn_to`, the login (null otherwise); `guest.mark_steer` reads "waits on you" to that login.

The readings table (`READINGS`, #2452) is the one place a row's words and its sign are written. Each reading holds the turn,
its words and its `sign`, the icon the page draws (`sprint_turn` fills `Turn.text` and `Turn.sign` from the same row, so the
two cannot disagree; work that moves beside a reading changes neither):

| reading                    | turn     | words                        | sign      |
|----------------------------|----------|------------------------------|-----------|
| moving on its own          | `moving` | "moving on its own"          | `moving`  |
| moving to another account  | `moving` | "moving to another account"  | `moving`  |
| may be stuck               | `moving` | "may be stuck"               | `nobody`  |
| waits on you               | `owner`  | "waits on you"               | `owner`   |
| waits on a colleague       | `owner`  | "waits on <login>"           | `owner`   |
| waits on the lead          | `lead`   | "waits on the lead"          | `lead`    |
| cards open, not on you     | `paused` | "<n> card(s) open"           | `paused`  |
| paused                     | `paused` | "paused"                     | `paused`  |
| paused until               | `paused` | "paused until"               | `paused`  |

The sign is `moving` only for the two readings that move, `nobody` for may be stuck, the ball's holder for a reading that waits
on the owner or the lead, and `paused` for every other reading; an ended sprint has no sign.

The turns rank owner, lead, moving, paused (`RANK`), the order the desk lists them in; that order is separate from the order
the turn is decided in. An ended sprint has no turn.

`count_line` and `order` read the running sprints' entries (each with its `turn`, `turn_text`, `turn_until` and
`sprint_id`): the count line says how many sprints wait on each turn, in rank order and leaving out an empty turn, and
`order` lists their ids by rank, keeping the given order within a rank. A moving sprint whose `turn_text` is `MOVED_TEXT`
is counted apart too (#2418), as "<n> moving to another account" right after the moving part: the console is moving its manager
to an account with room, which is not a pause (`RULE_MOVED`, given by `view` for a quota wait the console moves itself). A moving sprint whose `turn_text` is `STUCK_TEXT`
is counted apart (#2270), as "<n> may be stuck" right after the moving part: the moving part counts only the sprints that
move and is left out when none does. The sprint keeps its rank, so `order` and the row labels are unchanged. A paused sprint whose label counts its open
cards (`card_wait`, #2401) is counted apart too, as "<n> waiting, not on you" just before the paused part: it waits on
something its row names, and `paused` is only for a sprint someone paused. The line counts under "wait on you" only what
waits on its reader (#2402, ADR-console-118), and a row that waits on another person is never dropped: it is counted in the
same "<n> waiting, not on you" part. `count_line` called with `elsewhere` (the owner's view) counts an owner-turn sprint
with a `turn_to` there, because it waits on that colleague; a colleague's view is counted without it, and the page moves the
owner-turn rows that are not the reader's into that part, as each row reads who it waits on.
"""
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import NamedTuple

from agent_tools.console.sprints import BALL_NOBODY

OWNER, LEAD, MOVING, PAUSED = "owner", "lead", "moving", "paused"
RANK = {OWNER: 0, LEAD: 1, MOVING: 2, PAUSED: 3}

OWNER_TEXT = "waits on you"
COLLEAGUE_TEXT = "waits on {login}"
LEAD_TEXT = "waits on the lead"
MOVING_TEXT = "moving on its own"
STUCK_TEXT = "may be stuck"
MOVED_TEXT = "moving to another account"  # the console is moving the manager to an account with room (#2418)
PAUSED_TEXT = "paused"
PAUSED_UNTIL_TEXT = "paused until"
CARD_OPEN_SUFFIX = " open"  # the label of a card wait ("1 card open"); `count_line` counts it as waiting, not paused
WAITING_TEXT = "waiting, not on you"

# The signs the page draws an icon from (`view.sprint_entry`'s `sign`, `SIGN_BALLS` in page.html): the ball a row's turn
# holds, `nobody` for a moving turn nobody holds the ball of, `paused` for a wait or a pause.
SIGN_NOBODY = "nobody"


class Reading(NamedTuple):
    """One row of `READINGS`: the turn, the words and the sign a reading gives."""

    turn: str
    text: str
    sign: str


# Every reading a row can show, the one table its words and its sign come from (#2452). `colleague` and `cards` hold
# the format fields `sprint_turn` fills.
READINGS = {
    "moving": Reading(MOVING, MOVING_TEXT, MOVING),
    "moved": Reading(MOVING, MOVED_TEXT, MOVING),
    "stuck": Reading(MOVING, STUCK_TEXT, SIGN_NOBODY),
    "owner": Reading(OWNER, OWNER_TEXT, OWNER),
    "colleague": Reading(OWNER, COLLEAGUE_TEXT, OWNER),
    "lead": Reading(LEAD, LEAD_TEXT, LEAD),
    "cards": Reading(PAUSED, "{cards} card{plural}" + CARD_OPEN_SUFFIX, PAUSED),
    "paused": Reading(PAUSED, PAUSED_TEXT, PAUSED),
    "paused_until": Reading(PAUSED, PAUSED_UNTIL_TEXT, PAUSED),
}

# The rules of the now-sentence (`view.sprint_now`'s order), by the turn each gives.
RULE_STOPPING = "stopping"
RULE_OWNER = "owner"
RULE_CARD_WAIT = "card_wait"
RULE_QUOTA = "quota"
RULE_MOVED = "moved"
RULE_PAUSED = "paused"
RULE_WAIT_UNTIL = "wait_until"
RULE_LATER = "later"
RULE_REFUSED = "refused"
RULE_OTHER = "other"


class Turn(NamedTuple):
    """A sprint's turn (`OWNER`..`PAUSED`), its label and the time its pause ends, each None for an ended sprint, `to`,
    the colleague an owner turn is addressed to (None for every other), and `sign`, the icon the row draws (None for an
    ended sprint): the label and the sign are the two members of one `READINGS` row."""

    turn: str | None
    text: str | None
    until: str | None
    to: str | None = None
    sign: str | None = None


NO_TURN = Turn(None, None, None)


def _clock_time(until: str | None) -> str | None:
    """`until` when it reads as a time with a zone (what `count_line` compares), else None: a stored pause end that
    reads as no time, as `manager.waiting`'s `until` can, pauses with no time instead of failing the desk."""
    try:
        return until if until is not None and datetime.fromisoformat(until).tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def sprint_turn(rule: str | None, ball: str | None, until: str | None = None, to: str | None = None,
                cards: int = 0) -> Turn:
    """The turn of the sprint whose now-sentence `rule` wrote (None: the sprint ended), `ball` its ball and `until` the
    end of the pause the rule states (the quota's, the stated wait's or the usage limit's), None when it shows none.
    `to` is the login every card of an owner-rule sprint is addressed to: the turn stays `OWNER` and reads
    `COLLEAGUE_TEXT`, with `to` on the turn (#2402); `cards` the sprint's open cards, which `RULE_CARD_WAIT` counts in
    place of the label (#2401)."""
    if rule is None:
        return NO_TURN

    def turn(reading: str, until: str | None = None, to: str | None = None, **fields) -> Turn:
        row = READINGS[reading]
        return Turn(row.turn, row.text.format(**fields), until, to, row.sign)
    if rule == RULE_MOVED:
        return turn("moved")
    if rule == RULE_CARD_WAIT:
        return turn("cards", cards=cards, plural="" if cards == 1 else "s")
    until = _clock_time(until)
    if rule == RULE_OWNER:
        return turn("owner") if to is None else turn("colleague", to=to, login=to)
    if rule in (RULE_QUOTA, RULE_WAIT_UNTIL, RULE_LATER):
        return turn("paused") if until is None else turn("paused_until", until)
    if rule == RULE_PAUSED:
        return turn("paused")
    if rule == RULE_REFUSED:
        return turn("lead")
    return turn("stuck" if ball == BALL_NOBODY else "moving")


def faults_text(count: int) -> str | None:
    """The red line of a sprint's open live faults, None with none."""
    if count == 0:
        return None
    return f"{count} problem{'' if count == 1 else 's'} users are hitting"


def _count(turn: str, n: int, earliest: str | None) -> str:
    """One turn's part of the count line: its number and the words for that many sprints (`STUCK_TEXT` for the moving
    sprints that may be stuck, counted apart from the rest of the moving ones)."""
    one = n == 1
    if turn == STUCK_TEXT:
        return f"{n} {STUCK_TEXT}"
    if turn == MOVED_TEXT:
        return f"{n} {MOVED_TEXT}"
    if turn == WAITING_TEXT:
        return f"{n} {WAITING_TEXT}"
    if turn == OWNER:
        return f"{n} {'waits' if one else 'wait'} on you"
    if turn == LEAD:
        return f"{n} on the lead"
    if turn == MOVING:
        return f"{n} moving on {'its' if one else 'their'} own"
    return f"{n} paused" + ("" if earliest is None else " until" if one else ", the first until")


def count_line(sprints: Iterable[Mapping], elsewhere: bool = False) -> tuple[str, str | None] | None:
    """The desk's count line over the running `sprints` (the entries with a turn) and the earliest time a pause ends, which
    the line says without writing; None with no running sprint. The pause time is named only when one exists. With
    `elsewhere`, an owner-turn sprint whose `turn_to` names a colleague is counted as waiting, not on you (#2402)."""
    running = [s for s in sprints if s.get("turn") is not None]
    if not running:
        return None
    times = [s["turn_until"] for s in running if s["turn"] == PAUSED and s.get("turn_until") is not None]
    earliest = min(times, key=datetime.fromisoformat, default=None)

    def kind(s: Mapping) -> str:
        if s["turn"] == MOVING and s.get("turn_text") == STUCK_TEXT:
            return STUCK_TEXT
        if s["turn"] == MOVING and s.get("turn_text") == MOVED_TEXT:
            return MOVED_TEXT
        if s["turn"] == PAUSED and str(s.get("turn_text")).endswith(CARD_OPEN_SUFFIX):
            return WAITING_TEXT
        if elsewhere and s["turn"] == OWNER and s.get("turn_to") is not None:
            return WAITING_TEXT
        return s["turn"]
    kinds = [*sorted(RANK, key=RANK.__getitem__)]
    kinds.insert(kinds.index(MOVING) + 1, MOVED_TEXT)
    kinds.insert(kinds.index(MOVED_TEXT) + 1, STUCK_TEXT)
    kinds.insert(kinds.index(PAUSED), WAITING_TEXT)
    parts = [_count(turn, n, earliest) for turn in kinds if (n := sum(1 for s in running if kind(s) == turn))]
    return ", ".join(parts), earliest


def order(sprints: Iterable[Mapping]) -> list[str]:
    """The ids of the running `sprints` by rank (owner, lead, moving, paused), in the given order within a rank."""
    running = [s for s in sprints if s.get("turn") is not None]
    return [s["sprint_id"] for s in sorted(running, key=lambda s: RANK[s["turn"]])]
