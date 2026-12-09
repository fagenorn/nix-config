"""The desk page draws the daily held-checks card: its members' evidence and answers, Accept all, and the guest headline (#2276)."""

import unittest

from agent_tools.console import answer as console_answer

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_guest_page import COLLEAGUE, GUEST, harness
from .test_console_page import (
    CHECK, REPORTED, START, check_item, checks, frame, full, has_class, item, nodes, posted, render,
    visible_text, with_check, with_sprints)

TIER = "integration"  # the renderer is a Node harness

KEY = "held-checks/owner/p00/2026-11-12"
CARD_ID = "owner/p00#" + KEY
SNAP = {"snapshot": True}


def member(key: str, **fields) -> dict:
    return check_item(key, "manual-check", **{"to": None, "to_owner_at": None, **fields})


def card(*members: dict, accept_all="default", **fields) -> dict:
    if accept_all == "default":
        accept_all = {"members": "d1", "count": len(members)}
    return item(KEY, reason="held_checks", kind="held-checks", headline=f"{len(members)} checks need you",
                day="2026-11-12", answers=[], accept_all=accept_all, checks=list(members), **fields)


def accepts(snap: dict) -> list:
    return [p for p in snap["posts"] if p["url"] == "/api/check-accept-all"]


def row_of(snap: dict, key: str) -> dict:
    (row,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "li" and n["key"] == "owner/p00#" + key]
    return row


def buttons_of(tree: dict) -> dict:
    return {name: n["text"] for n in nodes(tree) for name in n["cls"].split() if name.startswith("ans-")}


def named(tree: dict, cls: str) -> list:
    return [n for n in nodes(tree) if has_class(n, cls)]


TWO = card(member("A"), member("B"))


class PageHeldChecksTest(unittest.TestCase):
    def test_accept_all_posts_the_card_and_its_membership_once(self) -> None:
        (snap,) = render([START, {"frame": frame([TWO])}, {"click": "ans-accept-all"},
                          {"clock": 6000}, SNAP])
        (post,) = accepts(snap)
        self.assertEqual(posted(post), {"project_id": "owner/p00", "card": KEY, "members": "d1"})
        self.assertEqual(checks(snap), [])

    def test_a_member_answer_survives_a_redraw_and_posts_after_undo(self) -> None:
        (snap,) = render([START, {"frame": frame([TWO])}, {"click": "ans-passed"},
                          {"frame": frame([TWO])}, {"clock": 6000}, SNAP])
        (post,) = checks(snap)
        self.assertEqual(posted(post), {"project_id": "owner/p00", "key": "A", "answer": "passed",
                                        "version": "v1-A"})
        self.assertEqual(accepts(snap), [])

    def test_each_member_shows_its_own_evidence_and_answers(self) -> None:
        a_part, b_part = "Steps: open the first page", "Steps: open the second page"
        a = member("A", reading="41 rows", held_check=[{"part": "steps", "text": a_part}],
                   pictures=[{"id": "a" * 64, "line": "before-1440.png", "pair": None}],
                   missing_pictures=[], detail="A's detail text")
        b = member("B", reading="40 rows", held_check=[{"part": "steps", "text": b_part}],
                   pictures=[{"id": "b" * 64, "line": "after-480.png", "pair": None}],
                   missing_pictures=[], detail="B's detail text",
                   to=COLLEAGUE, to_owner_at="2026-11-15T10:00:00+00:00")
        closed, opened = render([START, {"frame": frame([card(a, b)])}, SNAP,
                                 {"open": "check:owner/p00#A"}, SNAP])
        row_a, row_b = row_of(closed, "A"), row_of(closed, "B")
        self.assertIn("Reading: 41 rows", visible_text(row_a))
        self.assertIn(a_part, visible_text(row_a))
        self.assertIn("Before, 1440 px", visible_text(row_a))
        for other in ("Reading: 40 rows", b_part, "After, 480 px"):
            self.assertNotIn(other, visible_text(row_a))
        self.assertIn("Reading: 40 rows", visible_text(row_b))
        self.assertIn(b_part, visible_text(row_b))
        self.assertIn("After, 480 px", visible_text(row_b))
        self.assertNotIn("Reading: 41 rows", visible_text(row_b))
        self.assertEqual([full(n) for n in named(row_b, "held-with")], ["With " + COLLEAGUE + " until Sun 15 Nov"])
        self.assertEqual(named(row_a, "held-with"), [])
        self.assertNotIn("A's detail text", visible_text(closed["inbox"]))
        self.assertIn("A's detail text", visible_text(row_of(opened, "A")))
        self.assertNotIn("B's detail text", visible_text(row_of(opened, "A")))
        self.assertEqual(buttons_of(row_a), {"ans-passed": "Passed", "ans-failed": "Failed", "ans-note": "Send note"})
        self.assertEqual(buttons_of(row_b), {"ans-passed": "Passed", "ans-failed": "Failed", "ans-note": "Send note"})

    def test_a_sprint_check_line_focuses_its_member(self) -> None:
        line = {**CHECK, "key": "A"}
        view = with_check([TWO])
        for entry in view["entries"]:
            for sprint in entry["sprints"]:
                sprint["checks"] = [line]
        (snap,) = render([START, {"frame": view}, {"click": "sprint-check"}, SNAP])
        self.assertEqual(snap["active"], row_of(snap, "A")["cls"])
        self.assertTrue(has_class(row_of(snap, "A"), "held-member"))

    def test_undo_before_five_seconds_posts_nothing(self) -> None:
        waiting, undone = render([START, {"frame": frame([TWO])}, {"click": "ans-accept-all"},
                                  {"clock": 3000}, SNAP, {"click": "undo"}, {"clock": 6000}, SNAP])
        (lead,) = [n for n in nodes(waiting["inbox"]) if n["tag"] == "article" and has_class(n, "lead")]
        self.assertIn("Sending in five seconds.", visible_text(lead))
        self.assertEqual(accepts(undone), [])
        self.assertEqual(checks(undone), [])
        (button,) = named(undone["inbox"], "ans-accept-all")
        self.assertIs(button["disabled"], False)

    def test_a_refusal_after_part_of_the_batch_shows_its_reason_on_the_card(self) -> None:
        text = console_answer.CARD_CHANGED
        rest = card(member("B"), accept_all={"members": "d2", "count": 1})
        refused, next_frame = render([
            START, {"frame": frame([TWO])}, {"click": "ans-accept-all"},
            {"respond": {"status": 409, "text": text + "\n"}}, {"clock": 6000}, SNAP,
            {"frame": frame([rest])}, SNAP])
        (lead,) = [n for n in nodes(refused["inbox"]) if n["tag"] == "article" and has_class(n, "lead")]
        self.assertIn("Could not send: " + text, visible_text(lead))
        self.assertEqual(buttons_of(row_of(next_frame, "B")), {"ans-passed": "Passed", "ans-failed": "Failed", "ans-note": "Send note"})
        (button,) = named(next_frame["inbox"], "ans-accept-all")
        self.assertEqual(full(button), "Accept all (1)")
        self.assertIs(button["disabled"], False)

    def test_accept_all_is_disabled_while_its_answer_is_pending(self) -> None:
        pending, done = render([START, {"frame": frame([TWO])}, {"click": "ans-accept-all"}, SNAP,
                                {"click": "ans-accept-all"}, {"clock": 6000}, SNAP])
        (button,) = named(pending["inbox"], "ans-accept-all")
        self.assertIs(button["disabled"], True)
        self.assertEqual(len(accepts(done)), 1)

    def test_a_colleague_card_coming_up_has_members_and_no_accept_all(self) -> None:
        words = "With the colleague who started it"
        coming = card(member("A", to=COLLEAGUE, to_owner_at="2026-11-15T10:00:00+00:00"),
                      member("B", to=COLLEAGUE, to_owner_at="2026-11-15T10:00:00+00:00"),
                      accept_all=None, not_ready={"text": words})
        view = frame([])
        view["inbox"]["coming_up"] = [coming]
        (snap,) = render([START, {"frame": view}, {"open": "coming:" + CARD_ID}, SNAP])
        self.assertIn(words, visible_text(snap["inbox"]))
        self.assertEqual(len(named(snap["inbox"], "ans-passed")), 2)
        self.assertEqual(named(snap["inbox"], "ans-accept-all"), [])


def guest_card(*members: dict, accept_all="default", **marks) -> dict:
    return {**card(*members, accept_all=accept_all), "steer": True, "waits_on_you": True,
            "waits_on_owner": False, **marks}


def guest_member(key: str, steer: bool, to) -> dict:
    return member(key, steer=steer, to=to)


class GuestHeldChecksTest(unittest.TestCase):
    def test_a_guest_answers_only_their_members(self) -> None:
        mine, theirs = guest_member("A", True, COLLEAGUE), guest_member("B", False, None)
        view = frame([guest_card(mine, theirs, accept_all={"members": "d1", "count": 1})])
        snap = harness([START, {"frame": view}, SNAP], GUEST)[-1]
        self.assertIn("ans-passed", buttons_of(row_of(snap, "A")))
        self.assertEqual(buttons_of(row_of(snap, "B")), {})
        self.assertEqual([n for n in nodes(row_of(snap, "B")) if n["tag"] in ("button", "input", "textarea")], [])
        self.assertIn("Waiting on the owner", visible_text(row_of(snap, "B")))

    def test_the_guest_headline_counts_a_card_by_its_members_addressees(self) -> None:
        others = guest_card(guest_member("A", False, "other@example.invalid"), steer=False,
                            waits_on_you=False, waits_on_owner=False, accept_all=None)
        shared = guest_card(guest_member("A", True, COLLEAGUE), guest_member("B", False, None),
                            waits_on_owner=True)
        bob, alice = (harness([START, {"frame": frame([c])}, SNAP], GUEST)[-1]["statement"]
                      for c in (others, shared))
        self.assertEqual([full(n) for n in nodes(bob) if n["tag"] == "h1"], ["Nothing waits on the owner"])
        self.assertEqual(named(bob, "sub"), [])
        self.assertEqual([full(n) for n in nodes(alice) if n["tag"] == "h1"], ["1 thing waits on the owner"])
        self.assertEqual([full(n) for n in named(alice, "sub")], ["1 thing waits on you"])

    def test_a_sprint_row_whose_check_is_a_card_member_waits_on_you_like_a_single_check(self) -> None:
        sprint = {**REPORTED, "steer": True, "turn": "owner", "turn_text": "waits on you",
                  "sign": "owner"}
        mine = member("owner/p00#12/1", issue=12, steer=True, to=COLLEAGUE)
        # The card as the view builds it: no `issue`, no `sprint_id`.
        held = {**guest_card(mine, accept_all={"members": "d1", "count": 1})}
        for field in ("issue", "sprint_id"):
            held.pop(field, None)
        balls = []
        for entry in (check_item("owner/p00#12/1", "manual-check", issue=12, steer=True, to=COLLEAGUE,
                                 to_owner_at=None), held):
            view = with_sprints([sprint])
            view["inbox"]["open"] = [entry]
            view["statement"]["inbox_items"] = 1
            snap = harness([START, {"frame": view}, SNAP], GUEST)[-1]
            balls.append([n["text"] for n in nodes(snap["projects"]) if has_class(n, "sprint-ball")])
        self.assertEqual(balls[0], ["waits on you"])
        self.assertEqual(balls[1], balls[0])

    def test_a_sprint_row_whose_only_check_came_to_the_owner_waits_on_the_owner_though_the_starter_may_steer_it(self) -> None:
        sprint = {**REPORTED, "steer": True, "turn": "owner", "turn_text": "waits on you",
                  "sign": "owner"}
        handed = member("owner/p00#12/1", issue=12, steer=True, to=None)  # three days gone: the owner's now
        held = guest_card(handed, accept_all=None, waits_on_you=False, waits_on_owner=True)
        view = with_sprints([sprint])
        view["inbox"]["open"] = [held]
        view["statement"]["inbox_items"] = 1
        snap = harness([START, {"frame": view}, SNAP], GUEST)[-1]
        balls = [n["text"] for n in nodes(snap["projects"]) if has_class(n, "sprint-ball")]
        self.assertEqual(len(balls), 1)
        self.assertNotIn("you", balls[0].split())

    def test_a_guest_can_undo_accept_all(self) -> None:
        mine = guest_member("A", True, COLLEAGUE)
        view = frame([guest_card(mine, accept_all={"members": "d1", "count": 1})])
        waiting, undone = harness([START, {"frame": view}, {"click": "ans-accept-all"}, {"clock": 3000}, SNAP,
                                   {"click": "undo"}, {"clock": 6000}, SNAP], GUEST)
        self.assertIn("Sending in five seconds.", visible_text(waiting["inbox"]))
        self.assertEqual(len(named(waiting["inbox"], "undo")), 1)
        self.assertEqual([p for p in undone["posts"] if p["method"] != "GET"], [])
        (button,) = named(undone["inbox"], "ans-accept-all")
        self.assertIs(button["disabled"], False)


if __name__ == "__main__":
    unittest.main()
