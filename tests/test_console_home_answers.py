"""Every answer today's cards send, Home's focal card sends too (issue 2801): the same scenarios of the desk's answer tests, run
through the page harness with the layout meta set to home, and the request each records is the one those tests assert.

Run: just test-files tests/test_console_home_answers.py
"""
import base64
import json
import unittest

from . import test_console_pictures as pics
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page_held_checks import card as held_card, member as held_member, row_of
from .test_console_page import (
    ANSWER, ANSWERABLE, GOAL_HEADERS, GOAL_FRAME, PERMISSION_ITEM, PICTURED, QC, Q0, SID, START, TOKEN, WAIT_TEXT, check_item,
    asks, frame, full, has_class, look_of, nodes, of_class, picture_posts, posted, question, render, sign_in_card, with_class)

TIER = "fast"  # the page harness under node and the standard library

HOME_START = {"start": {**START["start"], "layout": "home"}}
JSON_HEADERS = {"X-Console-Token": TOKEN, "Content-Type": "application/json"}
ROUND = {"project_id": "owner/p00", "sprint_id": SID, "round": 41, "question": 0}
LOOK_OPTIONS = ["approve", "approve with one fix", "ask for changes"]
ACTION_COMMAND = "curl -sS -X POST http://127.0.0.1:27999/api/plan-approve --data '<b>x</b>'"
ACTION_LINE = ("Choosing \"Run it once\" lets the manager run exactly this command once, "
               "within 60 minutes of your answer:")


def home_frame(cards: list) -> dict:
    """The console's frame for `cards`, with the Home members the owner's view publishes: the cards in this order."""
    return {**frame(cards), "home": {"projects": {"active": [], "quiet": 0},
                                     "decisions": {"order": [c["key"] for c in cards], "count": len(cards)}}}


def look_card(**fields) -> dict:
    return question(0, "May this merge?", LOOK_OPTIONS, "approve", look=look_of("open", "Choosing approve records it."), **fields)


def action_card() -> dict:
    return {**question(0, "May the manager run this one Apply?", ["Run it once", "Do not run it"], "Run it once"),
            "owner_only": True, "consequential": True,
            "action": {"command": ACTION_COMMAND, "approve_index": 0, "line": ACTION_LINE}}


def sent(card: dict, *steps: dict, url: str) -> tuple[dict, list]:
    """The snapshot after `steps` on Home's focal `card`, with the requests to `url` it recorded."""
    (snap,) = render([HOME_START, {"frame": home_frame([card])}, *steps, {"snapshot": True}])
    return snap, [p for p in snap["posts"] if p["url"] == url]


class HomeAnswerParityTest(unittest.TestCase):
    def check(self, posts: list, body: dict, headers: dict = JSON_HEADERS) -> None:
        (post,) = posts
        self.assertEqual((post["method"], post["headers"], posted(post)), ("POST", headers, body))
        self.assertNotIn("keepalive", post)

    def test_every_kind_sends_from_home_the_request_todays_card_sends(self) -> None:
        # Options, by the keys: a number chooses, Enter sends after the five seconds of undo (test_a_number_key_chooses_and_enter_sends_after_five_seconds).
        with self.subTest("options by keyboard"):
            early, late = render([HOME_START, {"frame": home_frame([ANSWERABLE])}, {"key": "1"}, {"key": "Enter"},
                                  {"clock": 4999}, {"snapshot": True}, {"clock": 5000}, {"snapshot": True}])
            self.assertEqual([p for p in early["posts"] if p["url"] == "/api/answer"], [])
            self.assertIn(WAIT_TEXT, full(early["inbox"]))
            self.assertIn("Undo", full(early["inbox"]))
            self.check([p for p in late["posts"] if p["url"] == "/api/answer"],
                       {"project_id": "owner/p00", "key": "A", "choices": [0]})
        with self.subTest("undo by escape sends nothing"):
            (snap,) = render([HOME_START, {"frame": home_frame([ANSWERABLE])}, {"key": "Enter"}, {"clock": 3000},
                              {"key": "Escape"}, {"clock": 20000}, {"snapshot": True}])
            self.assertEqual([p for p in snap["posts"] if p["url"] == "/api/answer"], [])
            self.assertNotIn(WAIT_TEXT, full(snap["inbox"]))
        # Options, by the Send button (test_an_option_alone_sends_only_the_option).
        with self.subTest("an option"):
            _, posts = sent(Q0, {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "choice": 1})
        # Words alone, written after Something else (test_own_words_are_sent_verbatim_instead_of_a_choice).
        with self.subTest("words"):
            snap, posts = sent(Q0, {"click": "opt", "nth": 1}, {"click": "home-else"},
                               {"type": {"class": "words-text", "text": "use the reader\nnot the writer"}},
                               {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "text": "use the reader\nnot the writer"})
        # An option that needs words, and the words in one send (test_an_option_and_words_go_in_one_send).
        with self.subTest("an option and words"):
            _, posts = sent(QC, {"key": "3"}, {"type": {"class": "words-text", "text": "make the line shorter"}},
                            {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "choice": 2, "text": "make the line shorter"})
        with self.subTest("an option that needs words is refused without them"):
            snap, posts = sent(QC, {"key": "3"}, {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.assertEqual(posts, [])
            self.assertIn("Say what to change.", full(snap["inbox"]))
        # A look: approve records the choice alone, the fix and the changes carry words (test_a_look_card_never_starts_...).
        with self.subTest("look approve"):
            _, posts = sent(look_card(), {"click": "opt", "nth": 0}, {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "choice": 0})
        for nth, label in ((1, "fix"), (2, "changes")):
            with self.subTest("look " + label):
                _, posts = sent(look_card(), {"click": "opt", "nth": nth}, {"click": "home-else"},
                                {"type": {"class": "words-text", "text": "make the heading bold"}},
                                {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
                self.check(posts, {**ROUND, "choice": nth, "text": "make the heading bold"})
        with self.subTest("a look never starts picked"):
            _, posts = sent(look_card(), {"key": "Enter"}, {"clock": 20000}, url="/api/round-answer")
            self.assertEqual(posts, [])
        # A held action: the exact command stays on the card, and the answer is the round's (test_a_pick_or_words_make_a_consequential_card_sendable).
        with self.subTest("action"):
            (shown, after) = render([HOME_START, {"frame": home_frame([action_card()])}, {"snapshot": True},
                                     {"click": "opt", "nth": 0}, {"click": "send"}, {"clock": 5000}, {"snapshot": True}])
            (command,) = [n for n in nodes(shown["inbox"]) if has_class(n, "action-command")]
            self.assertEqual(full(command), ACTION_COMMAND)
            self.check([p for p in after["posts"] if p["url"] == "/api/round-answer"], {**ROUND, "choice": 0})
        # A permission prompt (test_each_answer_posts_the_owners_choice_and_a_refusal_says_why).
        for button, answer in (("permission-allow", "allow"), ("permission-refuse", "refuse")):
            with self.subTest(button):
                _, posts = sent(PERMISSION_ITEM, {"hold": True}, {"click": button}, url="/api/permission-answer")
                (post,) = posts
                self.assertEqual((post["method"], posted(post)), ("POST", {"prompt": 7, "answer": answer}))
                self.assertIn("X-Console-Token", post["headers"])
        # A held check (test_a_manual_check_is_marked_passed_after_the_undo).
        with self.subTest("held check"):
            early, late = render([HOME_START, {"frame": home_frame([check_item("A", "manual-check")])},
                                  {"click": "ans-passed"}, {"clock": 4999}, {"snapshot": True},
                                  {"clock": 5000}, {"snapshot": True}])
            self.assertEqual([p for p in early["posts"] if p["url"] == "/api/check-answer"], [])
            self.assertIn(WAIT_TEXT, full(early["inbox"]))
            self.check([p for p in late["posts"] if p["url"] == "/api/check-answer"],
                       {"project_id": "owner/p00", "key": "A", "answer": "passed", "version": "v1-A"})
        with self.subTest("attachments"):
            self.attachments()

    def attachments(self) -> None:
        # A card's pictures are fetched with the page token once each, and a click opens the viewer (PagePictureTest).
        (_, snap) = render([HOME_START, {"frame": home_frame([PICTURED])}, {"snapshot": True},
                            {"frame": home_frame([PICTURED])}, {"click": "pic-thumb"}, {"snapshot": True}])
        fetched = picture_posts(snap)
        self.assertEqual(len(fetched), 3)
        for post in fetched:
            self.assertEqual((post["method"], post["headers"]), ("GET", {"X-Console-Token": TOKEN}))
        self.assertEqual(len(with_class(snap["inbox"], "pic-thumb")), 3)
        self.assertFalse(snap["viewer"]["hidden"])
        self.assertEqual(snap["active"], "viewer")
        # A goal stated from the header carries its pasted picture (GoalPictureBoxTest).
        png = {"type": "image/png", "data": base64.b64encode(pics.PIXEL).decode()}
        (sent_goal,) = render([HOME_START, {"frame": {**GOAL_FRAME, "home": home_frame([])["home"]}}, {"key": "g"},
                               {"input": {"cls": "goal-text", "value": "make it resumable"}},
                               {"paste": {"cls": "goal-text", "files": [png]}}, {"click": "goal-send"}, {"snapshot": True}])
        (post,) = [p for p in sent_goal["posts"] if p["url"] == "/api/goal"]
        self.assertEqual((post["method"], post["headers"]), ("POST", GOAL_HEADERS))
        body = json.loads(post["body"])
        self.assertEqual((body["goal"], body["pictures"]), ("make it resumable", [png["data"]]))


class HomeReopenedTest(unittest.TestCase):
    def test_a_frame_that_shows_a_sent_question_open_again_puts_it_back_in_the_focal_card(self) -> None:
        """The desk's rule (test_an_item_the_tracker_shows_open_again_after_a_send_is_answerable_again): the console's frame supersedes the page's own sent."""
        reopened = {**ANSWERABLE, "questions": [{**ANSWERABLE["questions"][0], "recommended": None}]}
        sent, again, resent = render([
            HOME_START, {"frame": home_frame([ANSWERABLE])}, {"key": "Enter"}, {"clock": 5000}, {"snapshot": True},
            {"frame": home_frame([reopened])}, {"snapshot": True},
            {"key": "1"}, {"key": "Enter"}, {"clock": 10000}, {"snapshot": True}])
        self.assertEqual(with_class(sent["inbox"], "send"), [])
        self.assertEqual(len(with_class(again["inbox"], "send")), 1)
        self.assertEqual([posted(p)["choices"] for p in resent["posts"] if p["url"] == "/api/answer"], [[1], [0]])


class HomeHeldMembersTest(unittest.TestCase):
    """A daily card holds one expanded answer form: the first member still to answer; the others open from their own Answer line."""

    def folded(self, snap: dict, key: str) -> list:
        return [n for n in nodes(row_of(snap, key)) if n["tag"] == "details" and has_class(n, "home-member-answer")]

    def test_a_daily_card_with_two_actionable_members_expands_one_form_and_the_answer_advances_to_the_next(self) -> None:
        daily = held_card(held_member("A"), held_member("B"))
        (shown, answered) = render([HOME_START, {"frame": home_frame([daily])}, {"snapshot": True},
                                    {"click": "ans-passed"}, {"snapshot": True}])
        self.assertEqual((self.folded(shown, "A"), len(self.folded(shown, "B"))), ([], 1))
        self.assertEqual((len(self.folded(answered, "A")), self.folded(answered, "B")), (1, []))


class HomePlainTextTest(unittest.TestCase):
    def test_a_permission_prompts_command_is_drawn_verbatim_as_the_answer_authorizes_it(self) -> None:
        command = 'echo "build at deadbee"'
        (snap,) = render([HOME_START, {"frame": home_frame([{**PERMISSION_ITEM, "command": command}])}, {"snapshot": True}])
        (shown,) = of_class(snap["inbox"], "pre", "cmd")
        self.assertEqual(full(shown), command)

    def test_a_number_a_title_names_is_left_out_where_it_is_featured_and_where_it_is_queued(self) -> None:
        asked = question(1, "Ship PR #42?", ["Yes", "No"], "Yes")
        queued, featured = render([HOME_START, {"frame": home_frame([ANSWERABLE, asked])}, {"snapshot": "page"},
                                   {"click": "home-next-title"}, {"snapshot": "page"}])
        self.assertEqual([full(n) for n in nodes(queued["page"]) if has_class(n, "home-next-title")], ["Ship?"])
        self.assertNotIn("42", full(queued["page"]))
        self.assertEqual(len([n for n in nodes(featured["inbox"]) if has_class(n, "q")]), 1)
        self.assertNotIn("42", full(featured["inbox"]))


class HomeSigninTest(unittest.TestCase):
    """A sign-in the page rebuilds from `signin_runs` (no open item names it) is a card Home seats and answers, as today's page does."""
    RUN = {"work": {"state": "running", "at": None, "attempt": 7}}

    def test_a_recovered_sign_in_is_the_focal_card_and_sends_its_code(self) -> None:
        (snap, after) = render([HOME_START, {"respond": {"status": 200, "text": ANSWER}},
                                {"frame": {**home_frame([]), "signin_runs": self.RUN}}, {"snapshot": True},
                                {"type": {"class": "signin-code", "text": "ab#C"}}, {"click": "signin-send"}, {"snapshot": True}])
        card = sign_in_card(snap)
        self.assertEqual(len(of_class(card, "input", "signin-code")), 1)
        self.assertEqual(json.loads(after["posts"][-1]["body"]), {"profile": "work", "code": "ab#C"})

    def test_a_recovered_sign_in_chosen_from_up_next_is_drawn_whole(self) -> None:
        (snap,) = render([HOME_START, {"respond": {"status": 200, "text": ANSWER}},
                          {"frame": {**home_frame([check_item("A", "manual-check")]), "signin_runs": self.RUN}},
                          {"click": "home-next-title"}, {"snapshot": True}])
        self.assertEqual(len(of_class(sign_in_card(snap), "input", "signin-code")), 1)
        self.assertEqual(asks(snap)[0]["url"], "/api/signin-link")


if __name__ == "__main__":
    unittest.main()
