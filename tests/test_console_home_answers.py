"""Every answer today's cards send, Home's focal card sends too (issue 2801): the same scenarios of the desk's answer tests, run
through the page harness over the page the service serves at Home's address (`/`), whose one featured card each test reads in
Home's own element before it answers, and the request each records is the one those tests assert.

Run: just test-files tests/test_console_home_answers.py
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.console import service

from . import test_console_pictures as pics
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page_held_checks import accepts, card as held_card, member as held_member, row_of
from .test_console_page import (
    ANSWER, ANSWERABLE, ASK_ANSWERED, BRIEF, GOAL_HEADERS, GOAL_FRAME, PERMISSION_ITEM, PICTURED, RELEASE_ITEM, QC, Q0, SID, START, TOKEN, WAIT_TEXT, check_item,
    HARNESS, asking, asks, frame, full, has_class, look_of, nodes, of_class, picture_posts, posted, project, question, sign_in_card,
    thread, view, visible, with_class)

TIER = "fast"  # the page harness under node and the standard library

HOME_START = START  # the page itself is Home's: `render_home` serves what the service serves at `/`, with no layout set by the harness
JSON_HEADERS = {"X-Console-Token": TOKEN, "Content-Type": "application/json"}
ROUND = {"project_id": "owner/p00", "sprint_id": SID, "round": 41, "question": 0}
LOOK_OPTIONS = ["approve", "approve with one fix", "ask for changes"]
ACTION_COMMAND = "curl -sS -X POST http://127.0.0.1:27999/api/plan-approve --data '<b>x</b>'"
ACTION_LINE = ("Choosing \"Run it once\" lets the manager run exactly this command once, "
               "within 60 minutes of your answer:")


def render_home(steps: list) -> list:
    """The page harness's snapshots over the page the service serves at Home's address, read when the test runs so a tree with no Home fails that test."""
    node = shutil.which("node")
    if node is None:
        raise AssertionError("node is not on PATH; the page scenarios need it")
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "home.html"
        page.write_bytes(service.HOME_PAGE)
        done = subprocess.run([node, str(HARNESS), str(page)], input=json.dumps(steps), capture_output=True, text=True, timeout=30,
                              env={**os.environ, "TZ": "UTC"}, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def home_frame(cards: list) -> dict:
    """The console's frame for `cards`, with the Home members the owner's view publishes: the cards in this order."""
    return {**frame(cards), "home": {"projects": {"active": [], "quiet": 0},
                                     "decisions": {"order": [c["key"] for c in cards], "waiting": [],
                                                   "count": len(cards), "projects": {}}}}


def look_card(**fields) -> dict:
    return question(0, "May this merge?", LOOK_OPTIONS, "approve", look=look_of("open", "Choosing approve records it."), **fields)


def action_card() -> dict:
    return {**question(0, "May the manager run this one Apply?", ["Run it once", "Do not run it"], "Run it once"),
            "owner_only": True, "consequential": True,
            "action": {"command": ACTION_COMMAND, "approve_index": 0, "line": ACTION_LINE}}


class HomeCase(unittest.TestCase):
    def featured(self, snap: dict, key: str) -> dict:
        """Home's one featured card: the only `home-focal` card of the shown `home` page's `home-left` column, drawn for `key` with
        exactly one answer form expanded (a question's `abox`, or the `act` line of a permission prompt or a sign-in). `snap` is a
        `{"snapshot": "page"}` one; a page with no Home fails here."""
        (home,) = [n for n in snap["page"]["children"] if has_class(n, "home")]  # the snapshot lists the page's elements flat
        (left,) = [n for n in snap["page"]["children"] if has_class(n, "home-left")]
        self.assertFalse(home["hidden"])
        (card,) = [n for n in nodes(left) if has_class(n, "home-focal")]
        self.assertEqual(card["key"], key)
        forms = [n for n in visible(card) if has_class(n, "abox")] + [n for n in card["children"] if has_class(n, "act")]
        self.assertEqual(len(forms), 1)
        return card

    def sent(self, card: dict, *steps: dict, url: str) -> tuple[dict, list]:
        """The snapshot after `steps` on Home's focal `card` (read in Home first), with the requests to `url` it recorded."""
        shown, snap = render_home([HOME_START, {"frame": home_frame([card])}, {"snapshot": "page"}, *steps, {"snapshot": True}])
        self.featured(shown, card["key"])
        return snap, [p for p in snap["posts"] if p["url"] == url]


class HomeAnswerParityTest(HomeCase):
    def check(self, posts: list, body: dict, headers: dict = JSON_HEADERS) -> None:
        (post,) = posts
        self.assertEqual((post["method"], post["headers"], posted(post)), ("POST", headers, body))
        self.assertNotIn("keepalive", post)

    def test_every_kind_sends_from_home_the_request_todays_card_sends(self) -> None:
        # Options, by the keys: a number chooses, Enter sends after the five seconds of undo (test_a_number_key_chooses_and_enter_sends_after_five_seconds).
        with self.subTest("options by keyboard"):
            shown, early, late = render_home([HOME_START, {"frame": home_frame([ANSWERABLE])}, {"snapshot": "page"}, {"key": "1"},
                                              {"key": "Enter"}, {"clock": 4999}, {"snapshot": True}, {"clock": 5000}, {"snapshot": True}])
            self.featured(shown, ANSWERABLE["key"])
            self.assertEqual([p for p in early["posts"] if p["url"] == "/api/answer"], [])
            self.assertIn(WAIT_TEXT, full(early["inbox"]))
            self.assertIn("Undo", full(early["inbox"]))
            self.check([p for p in late["posts"] if p["url"] == "/api/answer"],
                       {"project_id": "owner/p00", "key": "A", "choices": [0]})
        with self.subTest("undo by escape sends nothing"):
            shown, snap = render_home([HOME_START, {"frame": home_frame([ANSWERABLE])}, {"snapshot": "page"}, {"key": "Enter"},
                                       {"clock": 3000}, {"key": "Escape"}, {"clock": 20000}, {"snapshot": True}])
            self.featured(shown, ANSWERABLE["key"])
            self.assertEqual([p for p in snap["posts"] if p["url"] == "/api/answer"], [])
            self.assertNotIn(WAIT_TEXT, full(snap["inbox"]))
        # Options, by the Send button (test_an_option_alone_sends_only_the_option).
        with self.subTest("an option"):
            _, posts = self.sent(Q0, {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "choice": 1})
        # Words alone, written after Something else (test_own_words_are_sent_verbatim_instead_of_a_choice).
        with self.subTest("words"):
            snap, posts = self.sent(Q0, {"click": "opt", "nth": 1}, {"click": "home-else"},
                               {"type": {"class": "words-text", "text": "use the reader\nnot the writer"}},
                               {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "text": "use the reader\nnot the writer"})
        # An option that needs words, and the words in one send (test_an_option_and_words_go_in_one_send).
        with self.subTest("an option and words"):
            _, posts = self.sent(QC, {"key": "3"}, {"type": {"class": "words-text", "text": "make the line shorter"}},
                            {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "choice": 2, "text": "make the line shorter"})
        with self.subTest("an option that needs words is refused without them"):
            snap, posts = self.sent(QC, {"key": "3"}, {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.assertEqual(posts, [])
            self.assertIn("Say what to change.", full(snap["inbox"]))
        # A look: approve records the choice alone, the fix and the changes carry words (test_a_look_card_never_starts_...).
        with self.subTest("look approve"):
            _, posts = self.sent(look_card(), {"click": "opt", "nth": 0}, {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
            self.check(posts, {**ROUND, "choice": 0})
        for nth, label in ((1, "fix"), (2, "changes")):
            with self.subTest("look " + label):
                _, posts = self.sent(look_card(), {"click": "opt", "nth": nth}, {"click": "home-else"},
                                {"type": {"class": "words-text", "text": "make the heading bold"}},
                                {"click": "send"}, {"clock": 5000}, url="/api/round-answer")
                self.check(posts, {**ROUND, "choice": nth, "text": "make the heading bold"})
        with self.subTest("a look never starts picked"):
            _, posts = self.sent(look_card(), {"key": "Enter"}, {"clock": 20000}, url="/api/round-answer")
            self.assertEqual(posts, [])
        # A held action: the exact command stays on the card, and the answer is the round's (test_a_pick_or_words_make_a_consequential_card_sendable).
        with self.subTest("action"):
            (shown, after) = render_home([HOME_START, {"frame": home_frame([action_card()])}, {"snapshot": "page"},
                                          {"click": "opt", "nth": 0}, {"click": "send"}, {"clock": 5000}, {"snapshot": True}])
            self.featured(shown, action_card()["key"])
            (command,) = [n for n in nodes(shown["inbox"]) if has_class(n, "action-command")]
            self.assertEqual(full(command), ACTION_COMMAND)
            self.check([p for p in after["posts"] if p["url"] == "/api/round-answer"], {**ROUND, "choice": 0})
        # A permission prompt (test_each_answer_posts_the_owners_choice_and_a_refusal_says_why).
        for button, answer in (("permission-allow", "allow"), ("permission-refuse", "refuse")):
            with self.subTest(button):
                _, posts = self.sent(PERMISSION_ITEM, {"hold": True}, {"click": button}, url="/api/permission-answer")
                (post,) = posts
                self.assertEqual((post["method"], posted(post)), ("POST", {"prompt": 7, "answer": answer}))
                self.assertIn("X-Console-Token", post["headers"])
        # A held check (test_a_manual_check_is_marked_passed_after_the_undo).
        with self.subTest("held check"):
            shown, early, late = render_home([HOME_START, {"frame": home_frame([check_item("A", "manual-check")])}, {"snapshot": "page"},
                                              {"click": "ans-passed"}, {"clock": 4999}, {"snapshot": True},
                                              {"clock": 5000}, {"snapshot": True}])
            self.featured(shown, "A")
            self.assertEqual([p for p in early["posts"] if p["url"] == "/api/check-answer"], [])
            self.assertIn(WAIT_TEXT, full(early["inbox"]))
            self.check([p for p in late["posts"] if p["url"] == "/api/check-answer"],
                       {"project_id": "owner/p00", "key": "A", "answer": "passed", "version": "v1-A"})
        with self.subTest("attachments"):
            self.attachments()

    def attachments(self) -> None:
        # A card's pictures are fetched with the page token once each, and a click opens the viewer (PagePictureTest).
        (shown, snap) = render_home([HOME_START, {"frame": home_frame([PICTURED])}, {"snapshot": "page"},
                                     {"frame": home_frame([PICTURED])}, {"click": "pic-thumb"}, {"snapshot": True}])
        self.featured(shown, PICTURED["key"])
        fetched = picture_posts(snap)
        self.assertEqual(len(fetched), 3)
        for post in fetched:
            self.assertEqual((post["method"], post["headers"]), ("GET", {"X-Console-Token": TOKEN}))
        self.assertEqual(len(with_class(snap["inbox"], "pic-thumb")), 3)
        self.assertFalse(snap["viewer"]["hidden"])
        self.assertEqual(snap["active"], "viewer")
        # A goal stated from the header carries its pasted picture (GoalPictureBoxTest).
        png = {"type": "image/png", "data": base64.b64encode(pics.PIXEL).decode()}
        (sent_goal,) = render_home([HOME_START, {"frame": {**GOAL_FRAME, "home": home_frame([])["home"]}}, {"click": "give-goal"},
                                    {"input": {"cls": "goal-text", "value": "make it resumable"}},
                                    {"paste": {"cls": "goal-text", "files": [png]}}, {"click": "goal-send"}, {"snapshot": True}])
        (post,) = [p for p in sent_goal["posts"] if p["url"] == "/api/goal"]
        self.assertEqual((post["method"], post["headers"]), ("POST", GOAL_HEADERS))
        body = json.loads(post["body"])
        self.assertEqual((body["goal"], body["pictures"]), ("make it resumable", [png["data"]]))


class HomeReopenedTest(HomeCase):
    def test_a_frame_that_shows_a_sent_question_open_again_puts_it_back_in_the_focal_card(self) -> None:
        """The desk's rule (test_an_item_the_tracker_shows_open_again_after_a_send_is_answerable_again): the console's frame supersedes the page's own sent."""
        reopened = {**ANSWERABLE, "questions": [{**ANSWERABLE["questions"][0], "recommended": None}]}
        shown, sent, again, resent = render_home([
            HOME_START, {"frame": home_frame([ANSWERABLE])}, {"snapshot": "page"}, {"key": "Enter"}, {"clock": 5000}, {"snapshot": True},
            {"frame": home_frame([reopened])}, {"snapshot": "page"},
            {"key": "1"}, {"key": "Enter"}, {"clock": 10000}, {"snapshot": True}])
        self.featured(shown, ANSWERABLE["key"])
        self.assertEqual(with_class(sent["inbox"], "send"), [])
        # The reopened question is Home's one featured card again, with its one form.
        self.assertEqual(len(with_class(self.featured(again, ANSWERABLE["key"]), "send")), 1)
        self.assertEqual([posted(p)["choices"] for p in resent["posts"] if p["url"] == "/api/answer"], [[1], [0]])


class HomeKeptWordsTest(HomeCase):
    def test_words_whose_question_left_during_the_undo_window_stay_on_home_and_it_is_not_caught_up(self) -> None:
        """The desk's rule (test_a_question_that_left_during_the_undo_window_keeps_the_words_reachable): nothing the owner wrote is lost to a frame."""
        shown, kept, dismissed = render_home([
            HOME_START, {"frame": home_frame([QC])}, {"snapshot": "page"}, {"key": "3"},
            {"type": {"class": "words-text", "text": "make the line shorter"}}, {"click": "send"},
            {"frame": home_frame([])}, {"clock": 5000}, {"snapshot": "page"},
            {"click": "kept-words-dismiss"}, {"snapshot": "page"}])
        self.featured(shown, QC["key"])
        (home,) = [n for n in kept["page"]["children"] if has_class(n, "home")]
        (area,) = [n for n in nodes(kept["page"]) if has_class(n, "kept-words-text")]
        self.assertEqual(area["value"], "make the line shorter")
        self.assertFalse([n for n in nodes(kept["page"]) if has_class(n, "kept-words")][0]["hidden"])
        self.assertNotIn("You're caught up.", full(kept["page"]))
        self.assertEqual([p for p in kept["posts"] if p["url"] == "/api/round-answer"], [])
        self.assertEqual([n for n in nodes(dismissed["page"]) if has_class(n, "kept-words")], [])
        self.assertIn("You're caught up.", full(dismissed["page"]))
        self.assertFalse(home["hidden"])


class HomeHeldMembersTest(HomeCase):
    """A daily card holds one expanded answer form: the first member still to answer; the others open from their own Answer line."""

    def folded(self, snap: dict, key: str) -> list:
        return [n for n in nodes(row_of(snap, key)) if n["tag"] == "details" and has_class(n, "home-member-answer")]

    def test_a_daily_card_with_two_actionable_members_expands_one_form_and_the_answer_advances_to_the_next(self) -> None:
        daily = held_card(held_member("A"), held_member("B"))
        (shown, answered) = render_home([HOME_START, {"frame": home_frame([daily])}, {"snapshot": "page"},
                                         {"click": "ans-passed"}, {"snapshot": "page"}])
        for snap in (shown, answered):
            self.featured(snap, daily["key"])  # one expanded form at a time, in Home's one featured card
        self.assertEqual((self.folded(shown, "A"), len(self.folded(shown, "B"))), ([], 1))
        self.assertEqual((len(self.folded(answered, "A")), self.folded(answered, "B")), (1, []))


    def test_opening_a_members_answer_line_expands_that_form_and_folds_the_one_that_was_open(self) -> None:
        daily = held_card(held_member("A"), held_member("B"))
        (shown, opened, answered) = render_home([HOME_START, {"frame": home_frame([daily])}, {"snapshot": "page"},
                                                 {"open": "home-member:owner/p00#B"}, {"snapshot": "page"},
                                                 {"click": "ans-passed", "nth": 1}, {"snapshot": "page"}])
        self.featured(opened, daily["key"])  # one expanded form, not two
        self.assertEqual((len(self.folded(opened, "A")), self.folded(opened, "B")), (1, []))
        self.assertEqual((self.folded(shown, "A"), len(self.folded(shown, "B"))), ([], 1))
        self.featured(answered, daily["key"])
        self.assertEqual((len(self.folded(answered, "B")), self.folded(answered, "A")), (1, []))

    def test_the_accept_all_button_of_a_narrowed_card_posts_homes_digest_and_a_card_the_console_did_not_narrow_posts_its_own(self) -> None:
        daily = held_card(held_member("A"), held_member("B"), held_member("C"))  # the card's own Accept all covers all three: digest "d1"
        whole = home_frame([daily])
        narrowed = {**whole, "home": {**whole["home"], "decisions": {**whole["home"]["decisions"], "shown": {
            daily["key"]: {"checks": ["A", "B"], "accept_all": {"members": "d-home", "count": 2}}}}}}
        for label, framed, members, drawn in (("narrowed", narrowed, "d-home", ["A", "B"]), ("whole", whole, "d1", ["A", "B", "C"])):
            with self.subTest(label):
                (shown, snap) = render_home([HOME_START, {"frame": framed}, {"snapshot": "page"}, {"click": "ans-accept-all"},
                                             {"clock": 6000}, {"snapshot": True}])
                rows = [n["key"] for n in nodes(shown["inbox"]) if n["tag"] == "li" and str(n.get("key")).startswith("owner/p00#")]
                self.assertEqual(sorted(rows), sorted("owner/p00#" + key for key in drawn))  # the members the card draws
                (post,) = accepts(snap)
                self.assertEqual(posted(post), {"project_id": "owner/p00", "card": daily["key"], "members": members})


class HomePlainTextTest(HomeCase):
    def test_a_permission_prompts_command_is_drawn_verbatim_as_the_answer_authorizes_it(self) -> None:
        command = 'echo "build at deadbee"'
        (snap,) = render_home([HOME_START, {"frame": home_frame([{**PERMISSION_ITEM, "command": command}])}, {"snapshot": "page"}])
        card = self.featured(snap, PERMISSION_ITEM["key"])
        (shown,) = [n for n in visible(card) if n["tag"] == "pre" and has_class(n, "cmd")]  # drawn beside Allow once, not behind Details
        self.assertEqual(full(shown), command)

    def test_a_permission_prompts_reason_and_command_summary_stay_beside_allow_once(self) -> None:
        summary = {"read": True, "runs": ["git"], "writes": ["notes.txt"], "outside": [], "scripts": []}
        (snap,) = render_home([HOME_START, {"frame": home_frame([{**PERMISSION_ITEM, "summary": summary}])}, {"snapshot": "page"}])
        card = self.featured(snap, PERMISSION_ITEM["key"])
        drawn = visible(card)
        self.assertEqual([full(n) for n in drawn if has_class(n, "words")], [PERMISSION_ITEM["words"]])
        (summed,) = [n for n in drawn if has_class(n, "cmd-summary")]
        self.assertIn("Runs git", full(summed))
        self.assertEqual(len([n for n in drawn if has_class(n, "permission-allow")]), 1)

    def test_the_text_a_card_asks_to_type_is_drawn_whole_so_typing_it_approves(self) -> None:
        """The approval's confirmation is a reference the owner types: Home leaves a number out of a sentence, never out of that text."""
        paid = check_item("P", "paid-approval", confirm="octo/widgets#10")
        shown, exact = render_home([HOME_START, {"frame": home_frame([paid])}, {"snapshot": "page"},
                                    {"type": {"class": "confirm-text", "text": "octo/widgets#10"}}, {"snapshot": True}])
        card = self.featured(shown, "P")
        self.assertIn("Type octo/widgets#10 to approve.", full(card))
        (approve,) = [n for n in nodes(exact["inbox"]) if has_class(n, "ans-approve")]
        self.assertFalse(approve["disabled"])

    def test_a_number_a_title_names_is_left_out_where_it_is_featured_and_where_it_is_queued(self) -> None:
        asked = question(1, "Ship PR #42?", ["Yes", "No"], "Yes")
        queued, featured = render_home([HOME_START, {"frame": home_frame([ANSWERABLE, asked])}, {"snapshot": "page"},
                                        {"click": "home-next-title"}, {"snapshot": "page"}])
        self.featured(queued, ANSWERABLE["key"])
        self.featured(featured, asked["key"])
        self.assertEqual([full(n) for n in nodes(queued["page"]) if has_class(n, "home-next-title")], ["Ship?"])
        self.assertNotIn("42", full(queued["page"]))
        self.assertEqual(len([n for n in nodes(featured["inbox"]) if has_class(n, "q")]), 1)
        self.assertNotIn("42", full(featured["inbox"]))


class HomeSigninTest(HomeCase):
    """A sign-in the page rebuilds from `signin_runs` (no open item names it) is a card Home seats and answers, as today's page does."""
    RUN = {"work": {"state": "running", "at": None, "attempt": 7}}

    def test_a_recovered_sign_in_is_the_focal_card_and_sends_its_code(self) -> None:
        (snap, after) = render_home([HOME_START, {"respond": {"status": 200, "text": ANSWER}},
                                     {"frame": {**home_frame([]), "signin_runs": self.RUN}}, {"snapshot": "page"},
                                     {"type": {"class": "signin-code", "text": "ab#C"}}, {"click": "signin-send"}, {"snapshot": True}])
        card = self.featured(snap, "signin/work")
        self.assertEqual(card, sign_in_card(snap))
        self.assertEqual(len(of_class(card, "input", "signin-code")), 1)
        self.assertEqual(json.loads(after["posts"][-1]["body"]), {"profile": "work", "code": "ab#C"})

    def test_a_recovered_sign_in_chosen_from_up_next_is_drawn_whole(self) -> None:
        (snap,) = render_home([HOME_START, {"respond": {"status": 200, "text": ANSWER}},
                               {"frame": {**home_frame([check_item("A", "manual-check")]), "signin_runs": self.RUN}},
                               {"click": "home-next-title"}, {"snapshot": "page"}])
        self.assertEqual(self.featured(snap, "signin/work"), sign_in_card(snap))
        self.assertEqual(len(of_class(sign_in_card(snap), "input", "signin-code")), 1)
        self.assertEqual(asks(snap)[0]["url"], "/api/signin-link")


class HomeAnsweredCardTest(HomeCase):
    def test_a_permission_or_release_answer_the_console_took_gives_the_focal_place_to_the_next_card(self) -> None:
        for card, button in ((PERMISSION_ITEM, "permission-allow"), (RELEASE_ITEM, "release-approve")):
            with self.subTest(button):
                shown, after = render_home([HOME_START, {"respond": {"status": 204, "text": ""}},
                                            {"frame": home_frame([card, ANSWERABLE])}, {"snapshot": "page"},
                                            {"click": button}, {"snapshot": "page"}])
                self.featured(shown, card["key"])
                self.featured(after, ANSWERABLE["key"])  # before the console's next frame, with no answered card drawn
                self.assertEqual([n for n in nodes(after["inbox"]) if has_class(n, button)], [])

    def test_a_frame_that_still_holds_an_answered_permission_prompt_brings_it_back_to_up_next(self) -> None:
        held = home_frame([PERMISSION_ITEM, ANSWERABLE])
        taken, after = render_home([HOME_START, {"respond": {"status": 204, "text": ""}}, {"frame": held},
                                    {"click": "permission-allow"}, {"snapshot": "page"}, {"frame": held}, {"snapshot": "page"}])
        self.featured(taken, ANSWERABLE["key"])
        self.assertEqual([n for n in nodes(taken["page"]) if has_class(n, "home-next-title")], [])
        self.featured(after, ANSWERABLE["key"])  # the card being read keeps its place, the prompt the console still holds is queued
        self.assertEqual([full(n) for n in nodes(after["page"]) if has_class(n, "home-next-title")], [PERMISSION_ITEM["headline"]])


class HomeReleaseTextTest(HomeCase):
    def test_a_release_card_draws_no_commit_hash_even_behind_details(self) -> None:
        (snap,) = render_home([HOME_START, {"frame": home_frame([RELEASE_ITEM])}, {"snapshot": "page"}])
        card = self.featured(snap, RELEASE_ITEM["key"])
        self.assertNotIn(RELEASE_ITEM["commit"][:7], full(card))
        self.assertIn("v1.2.0", full(card))
        self.assertNotIn("\u00b7 \u00b7", full(card))


class HomeQueuedBriefTest(HomeCase):
    def test_a_reply_typed_on_a_brief_survives_choosing_another_card_and_coming_back(self) -> None:
        shown, away, back = render_home([HOME_START, {"frame": home_frame([BRIEF, ANSWERABLE])}, {"snapshot": "page"},
                                         {"input": {"cls": "reply-text", "value": "drop the second slice"}},
                                         {"click": "home-next-title"}, {"snapshot": "page"},
                                         {"click": "home-next-title"}, {"snapshot": True}])
        self.featured(shown, BRIEF["key"])
        self.featured(away, ANSWERABLE["key"])
        self.assertEqual([n["value"] for n in nodes(back["inbox"]) if has_class(n, "reply-text")], ["drop the second slice"])


class HomeAskTest(HomeCase):
    def test_a_past_thread_chosen_in_homes_ask_menu_opens_with_its_replies(self) -> None:
        asked = {**view([asking(project(0, []), thread(ASK_ANSWERED))]),
                 "home": {"projects": {"active": [], "quiet": 0}, "decisions": {"order": [], "waiting": [], "count": 0, "projects": {}}}}
        shown, opened = render_home([HOME_START, {"frame": asked}, {"click": "ask-open"}, {"snapshot": "page"},
                                     {"click": "chat-thread"}, {"snapshot": "page"}])
        (home,) = [n for n in shown["page"]["children"] if has_class(n, "home")]  # Home's own element is the page shown
        self.assertFalse(home["hidden"])
        (chat,) = [n for n in opened["page"]["children"] if n["label"] == "Chat"]
        (conversation,) = [n for n in nodes(chat) if has_class(n, "chat-conversation")]
        self.assertIs(conversation["hidden"], False)
        self.assertIn(ASK_ANSWERED["answer"], full(conversation))
        self.assertEqual(full([n for n in nodes(chat) if has_class(n, "chat-for")][0]), "Following up in owner/p00")


if __name__ == "__main__":
    unittest.main()
