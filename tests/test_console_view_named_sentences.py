"""The sentence under the headline names the sprint a card belongs to, or counts the sprints (#2402)."""
import dataclasses
import unittest

from agent_tools.console.movement import SessionMovement
from agent_tools.console.sprints import MESSAGE_TEXT, NONE, RETRY_LIMIT, Brief, Manager, Message, QuestionLook
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import (
    MIN, PARTS, R, T0, asked, iso, moving, out, permission_item, reported, session, sprint, started, state)

TIER = "fast"

NOW = R + 61 * MIN
SIDS = ("a" * 16, "b" * 16)
TITLES = ("Resume the import.", "Keep a checkpoint!")
CARDLESS = "c" * 16


def titled(sid, title, **fields):
    """A started sprint whose brief names `title`, with its manager and a report at `R`."""
    base = started(sid)
    base = dataclasses.replace(base, brief=dataclasses.replace(base.brief, parts={**PARTS, "title": title}))
    managed = dataclasses.replace(base, manager=Manager("started", T0, "work", "p00 sprint " + sid))
    return dataclasses.replace(reported(managed, R, issues=((sid.count("a") + 12, "landing"), (13, "landed"))), **fields)


def with_look(sprint_state):
    first, *rest = sprint_state.questions
    return dataclasses.replace(sprint_state, questions=(
        dataclasses.replace(first, look=QuestionLook(12, 34, "a" * 40, "files")), *rest))


def unwakeable(sprint_state):
    """`sprint_state` with the owner's message lost on every try: its manager cannot be woken (ADR-console-116)."""
    message = Message(2, MESSAGE_TEXT, iso(R), None, "keep the schema", lost_at=iso(R + 30 * MIN),
                      first_lost_at=iso(R + 5 * MIN), lost_turns=RETRY_LIMIT + 1, retries=RETRY_LIMIT,
                      retried_at=iso(R + 25 * MIN), retry_ok=True)
    return dataclasses.replace(sprint_state, messages=(message,))


def _sprints(make):
    return lambda sids: {"sprints": {sid: make(sid, title) for sid, title in zip(sids, TITLES)}}


def _deaf(sids):
    made = {sid: titled(sid, title) for sid, title in zip(sids, TITLES)}
    held = moving(sessions=tuple(SessionMovement(f"s{n}", sid, None, None, None, R + MIN, True)
                                 for n, sid in enumerate(sids)))
    return {"sprints": made, "movement": held, "managers": True, "now_ms": R + 2 * MIN,
            "sessions": [session(f"s{n}", "idle", name="p00 sprint " + sid) for n, sid in enumerate(sids)]}


def _account_out(sids):
    """Used-up account, colleague-owned (its card's step is signout, no move note), room for each of `sids`.

    A third sprint on the same account has no room, so it has no card: its title must not be named or counted."""
    capacity = out()
    capacity["profiles"] = [{**capacity["profiles"][0], "owner": "colleague"}]
    made = {sid: titled(sid, title) for sid, title in zip(SIDS + (CARDLESS,), TITLES + ("Leave this one out.",))}
    return {"sprints": made, "capacity": capacity, "room": list(sids)}


def _permission(sids):
    return {"sprints": {sid: titled(sid, title) for sid, title in zip(sids, TITLES)},
            "prompt_items": [permission_item(sid, 7 + n, title) for n, (sid, title) in enumerate(zip(sids, TITLES))]}


KINDS = {
    "brief": _sprints(lambda sid, title: dataclasses.replace(
        sprint(sid), brief=Brief(1, {**PARTS, "title": title}, T0, NONE, None))),
    "stall": _sprints(lambda sid, title: titled(sid, title, stalled="r", stalled_at=iso(R + 40 * MIN))),
    "failed start": _sprints(lambda sid, title: dataclasses.replace(
        sprint(sid, goal=title), manager=Manager("failed", T0, reason="x"))),
    "no progress": _sprints(lambda sid, title: titled(sid, title, no_progress_at=iso(R + 40 * MIN))),
    "question": _sprints(lambda sid, title: asked(titled(sid, title))),
    "look": _sprints(lambda sid, title: with_look(asked(titled(sid, title)))),
    "permission": _permission,
    "held sprint": _sprints(titled),
    "deaf": _deaf,
    "unwakeable": _sprints(lambda sid, title: unwakeable(titled(sid, title))),
    "account out": _account_out,
}


def sentence_of(kind, sids):
    extra = {"now_ms": NOW, **KINDS[kind](sids)}
    return derive_view([state("p00", 1)], **extra)["statement"]


class NamedSentenceTest(unittest.TestCase):
    def test_each_sprint_card_sentence_names_its_sprint_or_counts_its_sprints(self):
        for kind in KINDS:
            with self.subTest(kind=kind, sprints=1):
                statement = sentence_of(kind, SIDS[:1])
                self.assertIn(TITLES[0].rstrip(" .!?"), statement["sentence"])
                self.assertNotIn(TITLES[0], statement["sentence"], "the title is trimmed of its stop")
                self.assertEqual(sorted(statement), ["headline", "inbox_items", "sentence", "stale"])
            with self.subTest(kind=kind, sprints=2):
                statement = sentence_of(kind, SIDS)
                self.assertIn("2 sprints", statement["sentence"])
            for sids in (SIDS[:1], SIDS):
                with self.subTest(kind=kind, sprints=len(sids), bare=True):
                    said = sentence_of(kind, sids)["sentence"].lower()
                    self.assertNotIn("the manager", said)
                    self.assertNotIn("the sprint", said)

    def test_a_title_of_only_stops_is_kept_whole_not_emptied(self):
        extra = {"now_ms": NOW, **_account_out(SIDS[:1])}
        extra["sprints"][SIDS[0]] = titled(SIDS[0], "?!")
        sentence = derive_view([state("p00", 1)], **extra)["statement"]["sentence"]
        self.assertIn("Optional: ?!'s card", sentence)
