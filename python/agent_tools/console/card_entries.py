"""The wire entries `view` embeds that need no view state: a question card's look and action, a held sprint's
card, and a project's notices and claim overlaps.

`look_entry(question)` is `{"issue", "pr", "head", "state", "line", "approve_index"}` of a card that carries a look
and `action_entry(question)` is `{"command", "approve_index", "line"}` of one that carries an action; each
is None for a card without one. `view` documents both entries in its module docstring.

A look card that repeats an earlier ask (issue 2546) marks pictures `unchanged`, and the console trusts only the marks it
matches itself (issue 2674). `approved_pictures(sprints)` indexes the picture ids of every posted look card by project,
issue, pull request and head; `matched_unchanged(project_id, question, approved)` is the ids of the question's marked
pictures that are on the approved card of its `look.repeat.from` head. The card's entry `pictures` is
`shown_pictures(question, matched)`, every picture but the matched ones, and its `context` ends with
`unchanged_line(question, matched)`, one line counting the matched ones (`context_text`). A marked picture that is not
matched is shown and not counted; the card itself still holds every picture, which `record_look` digests.

`notice_entries` and `overlap_entries` are the page lines of a project's open notices and unsettled claim overlaps.

The held-sprint card: a running sprint is held when its ball is `nobody`, no stop is requested, its manager's profile is
not out of usage and not recorded waiting on quota (a sprint waiting on a reset waits on no
person), no check card names its issues, no engine run of its issues is stopped needing the owner
(that run shows on its project's run line, and its manager's `sprint ask` is the card, #2303), its report names an issue not landed, held, dropped or
closed out, and nothing has moved for `HELD_AFTER_MS`, the one movement reading the quiet state and the
ball already use, restarted when the sprint's last open question is answered or taken back, and read with every
session associated with the sprint (`view.sprint_sessions_of`), not only the manager's own by name. A sprint named
by the view's `prompted_sprints` raises none (a guest view carries no permission card, so it is told which sprints
have one). It clears the moment the sprint moves or any card or question opens; the sprint's
`state`, `ball`, `ball_text` and `now_text` stay as they are. The card is one entry of `inbox.open`,
after the progress entries and before the sign-ins, ordered by `(held_since, sprint_id)`, and counts
in `inbox_items` and the headline:

    {"type": "inbox_item", "reason": "held_sprint", "key": "held-sprint/<sprint id>", "project_id",
     "sprint_id", "title", "headline": "<title> is holding work and has asked nobody for it",
     "last_status": <the sprint entry's status> | null, "answered": false,
     "waiting_since": "<time the sprint last moved>"}

`HELD_SENTENCE` says what the page offers and is used only when held cards are all that is counted;
`HELD_MIXED_SENTENCE` replaces the tracker sentence beside a held card, which has no tracker link. Each is a template for
one held sprint, naming its title, with a `_MANY` form for several, counting them (`view.named_sentence`); `ACCOUNT_OUT_SENTENCE` is the same for account-out cards.

A held card also carries `to` and `to_owner_at`, the addressee of its sprint's starter (`view.derive_view`, ADR-console-118).
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime

from agent_tools.console import answer as owner_answer
from agent_tools.console import card_parts
from agent_tools.console.sprints import (
    MAX_OPTION_CHARS, NOTICE_OWNER, OVERLAP_UNSETTLED, Notice, Question, QuestionPicture, SprintState, claim_overlaps, cut,
    open_notices, project_notices)

HELD_AFTER_MS = 3_600_000
HELD_HEADLINE = "{title} is holding work and has asked nobody for it"
HELD_SENTENCE = "Tell {title}'s manager what to do from its sprint, or drop it."
HELD_SENTENCE_MANY = "Tell a manager what to do from its sprint, or drop it, in each of {n} sprints."
HELD_MIXED_SENTENCE = "Answer a GitHub card on GitHub through its link, and {title} in its own sprint below."
HELD_MIXED_SENTENCE_MANY = "Answer a GitHub card on GitHub through its link, and {n} sprints held, each in its own sprint below."
ACCOUNT_OUT_SENTENCE = "Optional: {title}'s card has a step that gets it going sooner; otherwise it resumes by itself."
ACCOUNT_OUT_SENTENCE_MANY = "Optional: each of {n} sprints has a card with a step that gets it going sooner; otherwise each resumes by itself."
NO_ROOM_ACTION = "wait"
NO_ROOM_HEADLINE = "{title}: the manager is stopped until its account resets"
NO_ROOM_HEADLINE_UNKNOWN = "{title}: the manager is stopped, and the reset time is unknown"
NO_ROOM_MESSAGE_TEXT = "waiting: no account has room until the manager's account resets"
NO_ROOM_PARTS = {
    "what": "The manager of {title} is stopped on its account's allowance, and no other account has room to run it",
    "why": "Optional: nothing here needs an answer from you, and the step below only gets the sprint going sooner",
    "steps": ("Sign in or add an account with room, and the console moves the manager to it; "
              "or wait for the reset, and the manager goes on by itself"),
    "after": {
        True: "If you do nothing, the manager is brought back when its account resets, at the time shown",
        False: "If you do nothing, the manager is brought back when its account resets, which is not known yet",
    },
}
NOTICE_KIND_TEXT = {"claim": "Files in use", "heads-up": "Heads-up", "hand-off": "Hand-off"}
NOTICE_UNTIL_TEXT = "until {until}"
NOTICE_OWNER_TEXT = "for you"
NOTICE_FOR_TEXT = "for {title}"
NOTICE_OTHER_TEXT = "for another sprint"
NOTICE_YOU_TEXT = "You"
OVERLAP_UNSETTLED_TEXT = ("{first} and {second} both fix a fault users meet now in production in {files}; "
                          "the rule could not decide which lands first")



def no_room_headline(title: str, until: str | None) -> str:
    """The headline of a no-room card (#2445): the manager is stopped until the reset, or the reset is unknown."""
    return (NO_ROOM_HEADLINE if until is not None else NO_ROOM_HEADLINE_UNKNOWN).format(title=title)


def no_room_parts(title: str, until: str | None) -> dict:
    """The card parts of a no-room card (#2445), in `card_parts.PARTS` order; `until` is None when the reset is unknown."""
    given = {"what": NO_ROOM_PARTS["what"].format(title=title), "why": NO_ROOM_PARTS["why"],
             "steps": NO_ROOM_PARTS["steps"], "after": NO_ROOM_PARTS["after"][until is not None]}
    return {"card_parts": [{"part": part, "text": card_parts.LABELS[part] + given[part]} for part in card_parts.PARTS],
            "steps_missing": False}


def look_entry(question: Question) -> dict | None:
    """The look member of a question's entry: its `state` and `line` (the recording line follows the answer chosen:
    approval, approval with one fix or request for changes, #2754; an open card's `line` also names what its fix and
    changes options record, by the option text, so a label cannot hide it) and the option indexes, `fix_index` and
    `changes_index` only when the look names those options."""
    look = question.look
    if look is None:
        return None
    state, line = "open", owner_answer.LOOK_APPROVES.format(
        option=cut(look.approve, MAX_OPTION_CHARS), head=look.head[:7], pr=look.pr, issue=look.issue)
    for option, applies in ((look.fix, owner_answer.LOOK_FIX_APPLIES), (look.changes, owner_answer.LOOK_CHANGES_APPLIES)):
        if option is not None:
            line += " " + applies.format(option=cut(option, MAX_OPTION_CHARS), head=look.head[:7])
    if question.look_state == "moved":
        state = "moved"
        line = (owner_answer.LOOK_MOVED.format(found=(question.look_found or "")[:7], head=look.head[:7])
                if question.look_found_state == "open" and question.look_found is not None
                else owner_answer.LOOK_CLOSED.format(state=question.look_found_state))
    elif question.look_state == "posting":
        recording = (owner_answer.LOOK_RECORDING_FIX if look.fix is not None and question.chosen == look.fix
                     else owner_answer.LOOK_RECORDING_CHANGES if look.changes is not None and question.chosen == look.changes
                     else owner_answer.LOOK_RECORDING)
        state, line = "posting", recording.format(head=look.head[:7], issue=look.issue)
    elif question.look_state == "failed":
        state, line = "failed", question.look_reason
    approve = question.options.index(look.approve) if look.approve in question.options else None
    named = {f"{member}_index": question.options.index(option)
             for member, option in (("fix", look.fix), ("changes", look.changes)) if option in question.options}
    return {"issue": look.issue, "pr": look.pr, "head": look.head, "state": state, "line": line,
            "approve_index": approve, **named}


Approved = Mapping[tuple[str, int, int, str], frozenset[str]]


def approved_pictures(sprints: Iterable[SprintState]) -> Approved:
    """The pictures the owner approved, by card: `(project_id, issue, pr, head)` to the ids of the pictures on every look
    question whose `look_state` is `posted` and whose chosen option is `look.approve` (the owner approved it and the
    console recorded the approval; a fix answer (#2754) approves no picture)."""
    approved: dict[tuple[str, int, int, str], frozenset[str]] = {}
    for sprint in sprints:
        for question in sprint.questions:
            look = question.look
            if look is None or question.look_state != "posted" or question.chosen != look.approve:
                continue
            key = (sprint.project_id, look.issue, look.pr, look.head)
            approved[key] = approved.get(key, frozenset()) | {picture.picture for picture in question.pictures}
    return approved


def matched_unchanged(project_id: str, question: Question, approved: Approved) -> frozenset[str]:
    """The ids of the question's pictures marked `unchanged` that were on the approved card of the same project, issue,
    pull request and the head its look repeats (`look.repeat.from`); empty without a repeat. The match is by picture id
    alone, the SHA-256 of the stored bytes, so the manager's mark alone hides nothing."""
    look = question.look
    if look is None or look.repeat is None:
        return frozenset()
    on_card = approved.get((project_id, look.issue, look.pr, look.repeat[0]), frozenset())
    return frozenset(picture.picture for picture in question.pictures if picture.unchanged and picture.picture in on_card)


def shown_pictures(question: Question, matched: frozenset[str]) -> tuple[QuestionPicture, ...]:
    """The pictures a card's page entry lists: all but those in `matched` (issue 2546; the card still holds every one)."""
    return tuple(picture for picture in question.pictures if not (picture.unchanged and picture.picture in matched))


def unchanged_line(question: Question, matched: frozenset[str]) -> str | None:
    """The one line counting a card's matched pictures, None when it has none."""
    count = sum(1 for picture in question.pictures if picture.unchanged and picture.picture in matched)
    if count == 0:
        return None
    return (f"{count} more pictures are the same as the ones you approved" if count > 1
            else "1 more picture is the same as the one you approved")


def context_text(question: Question, limit: int, matched: frozenset[str]) -> str | None:
    """A question entry's `context`: the logged one cut to `limit`, then the line counting the matched pictures."""
    count = unchanged_line(question, matched)
    if question.context is None:
        return count
    cut_context = cut(question.context, limit)
    return cut_context if count is None else f"{cut_context} {count}"


def action_entry(question: Question) -> dict | None:
    action = question.action
    if action is None:
        return None
    approve = question.options.index(action.approve) if action.approve in question.options else None
    return {"command": action.command, "approve_index": approve,
            "line": owner_answer.ACTION_APPROVES.format(option=cut(action.approve, MAX_OPTION_CHARS))}


def _to_text(to: str | None, titles: Mapping[str, str]) -> str:
    if to == NOTICE_OWNER:
        return NOTICE_OWNER_TEXT
    if to in titles:
        return NOTICE_FOR_TEXT.format(title=titles[to])
    return NOTICE_OTHER_TEXT


def overlap_entries(group: Iterable[SprintState], titles: Mapping[str, str],
                    project_id: str) -> list[dict]:
    """One page line for each pair of open claims the default rule cannot order."""
    return [{
        "sprints": list(reading["sprints"]),
        "files": list(reading["files"]),
        "text": OVERLAP_UNSETTLED_TEXT.format(
            first=titles[reading["sprints"][0]], second=titles[reading["sprints"][1]],
            files=", ".join(reading["files"])),
    } for reading in claim_overlaps(project_notices(group, project_id))
        if reading["rule"] == OVERLAP_UNSETTLED]


def notice_entries(group: Iterable[SprintState], titles: Mapping[str, str],
                   owner: Iterable[Notice] = ()) -> list[dict]:
    """The open notices of `group`'s sprints and the owner's as page entries, newest first."""
    found = [(n, s) for s in group for n in open_notices(s)]
    entries = [{
        "id": n.notice_id,
        "sprint_id": s.sprint_id,
        "poster": titles[s.sprint_id],
        "kind": n.kind,
        "kind_text": NOTICE_KIND_TEXT[n.kind],
        "text": n.text,
        "what": n.what if n.kind == "claim" else None,
        "until_text": (NOTICE_UNTIL_TEXT.format(until=n.until) if n.kind == "claim" else None),
        "to_text": (_to_text(n.to, titles) if n.kind == "hand-off" else None),
        "at": n.at,
        "owner": False,
    } for n, s in found]
    entries.extend({
        "id": n.notice_id,
        "sprint_id": None,
        "poster": NOTICE_YOU_TEXT,
        "kind": n.kind,
        "kind_text": NOTICE_KIND_TEXT[n.kind],
        "text": n.text,
        "what": None,
        "until_text": None,
        "to_text": None,
        "at": n.at,
        "owner": True,
    } for n in owner)
    return sorted(entries, key=lambda entry: -entry["id"])


def held_since(now_ms: int | None, quiet_for: int | None, blocked: bool) -> int | None:
    """The milliseconds-since-epoch of a held sprint's latest movement, else None: the sprint is
    unblocked and has been quiet for `HELD_AFTER_MS` at `now_ms`."""
    if now_ms is None or blocked or quiet_for is None or quiet_for < HELD_AFTER_MS:
        return None
    return now_ms - quiet_for


def held_cards(projects: Sequence[Mapping], stops: str) -> list[dict]:
    """The held cards of the project entries' sprints, oldest movement first; `stops` are the
    characters trimmed from a title's end before the headline."""
    held = sorted(((project["project_id"], sprint) for project in projects
                   for sprint in project["sprints"] if sprint["held_since"] is not None),
                  key=lambda pair: (datetime.fromisoformat(pair[1]["held_since"]), pair[1]["sprint_id"]))
    return [{"type": "inbox_item", "reason": "held_sprint", "key": f"held-sprint/{sprint['sprint_id']}",
             "project_id": project_id, "sprint_id": sprint["sprint_id"], "title": sprint["title"],
             "headline": HELD_HEADLINE.format(title=sprint["title"].rstrip(stops)),
             "last_status": sprint["status"], "answered": False,
             "waiting_since": sprint["held_since"]} for project_id, sprint in held]
