"""When Home reads caught up (issue 2837): the page served at Home's address, fed the console's fixture views through the page
harness, says "You're caught up." only when nothing is waiting on the owner and nothing may be stuck.

Run: just test-files tests/test_console_home_caught_up.py
"""
import json
import unittest

from agent_tools.console.view import encode_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_home_fixtures import home_stuck, purchase_question, reviewed_workload, with_cards
from .test_console_home_answers import HOME_START, render_home
from .test_console_page import START, has_class, nodes, full, render

TIER = "fast"  # the page harness under node and the standard library

CAUGHT_UP = "You're caught up."
WAIT = "nix-config is waiting for you. No question has been asked yet."
STUCK = "nix-config may be stuck. Work has stopped progressing."


def drawn_home(view: dict) -> list:
    """Every node of the page served at Home's address, over `view` framed as the console frames it."""
    framed = json.loads(encode_view(view))
    (snap,) = render_home([HOME_START, {"frame": framed}, {"snapshot": "page"}])
    return [n for page in snap["page"]["children"] for n in nodes(page)]


def home_lines(view: dict) -> list:
    """The words of each line Home draws above its cards."""
    return [full(n).strip() for n in drawn_home(view) if has_class(n, "home-line")]


class HomeCaughtUpRuleTest(unittest.TestCase):
    def test_a_stuck_project_with_no_decision_keeps_home_from_reading_caught_up(self):
        self.assertEqual(home_lines(home_stuck()), [STUCK])

    def test_a_wait_with_no_card_is_a_queue_line_counted_in_neither_number_and_keeps_home_from_caught_up(self):
        # nix-config's sprint reads the owner's turn and no card is for it; nodo's purchase question is the one card.
        drawn = drawn_home(with_cards(reviewed_workload(), [purchase_question()]))
        (total,) = [n for n in drawn if has_class(n, "home-for-you")]
        self.assertEqual((total["hidden"], full(total).strip()), (False, "For you \u00b7 1"))
        (row,) = [full(n).strip() for n in drawn if has_class(n, "home-row") and "nix-config" in full(n)]
        self.assertIn("1 waiting for you", row)  # the row counts sprints: the sprint is on the owner's turn, card or no card
        self.assertEqual([full(n).strip() for n in drawn if has_class(n, "home-next-wait")], [WAIT])
        # No card at all: nothing is counted and nothing is caught up, but the wait is still in the queue.
        bare = drawn_home(with_cards(reviewed_workload(), []))
        (total,) = [n for n in bare if has_class(n, "home-for-you")]
        self.assertTrue(total["hidden"])
        self.assertNotIn(CAUGHT_UP, [full(n).strip() for n in bare if has_class(n, "home-line")])
        self.assertIn(WAIT, [full(n).strip() for n in bare if has_class(n, "home-next-wait")])


class HomePhoneQueueLineTest(unittest.TestCase):
    def test_the_phone_queue_line_counts_decisions_and_never_calls_a_wait_with_no_card_one(self):
        bare = drawn_home(with_cards(reviewed_workload(), []))  # two waits, no card
        self.assertEqual([full(n).strip() for n in bare if has_class(n, "home-queue-line")], ["2 waiting for you"])
        mixed = drawn_home(with_cards(reviewed_workload(), [purchase_question()]))  # one card, one wait: the card is the featured one
        self.assertEqual([full(n).strip() for n in mixed if has_class(n, "home-queue-line")], ["1 waiting for you"])


class HomeSettledBannerTest(unittest.TestCase):
    """After a restart the console has read nothing yet: the page holds back 'Not up to date' while its last frame says so (issue 2837)."""

    @staticmethod
    def banner_after(settled: bool) -> tuple:
        """The `#offline` line's hidden flag and words after a frame whose `home.settled` is `settled` and a stream break."""
        framed = json.loads(encode_view(with_cards(reviewed_workload(), [])))
        framed["home"]["settled"] = settled
        (snap,) = render_home([HOME_START, {"frame": framed}, {"stream_break": True}, {"snapshot": True}])
        return snap["offline"]["hidden"], snap["offline"]["text"], snap["conn"]["text"]

    def test_a_stream_break_after_an_unsettled_frame_shows_no_banner_and_after_a_settled_frame_does(self):
        hidden, _, conn = self.banner_after(False)
        self.assertTrue(hidden)
        self.assertEqual(conn, "Reconnecting…")  # the header's signal is unchanged
        hidden, text, conn = self.banner_after(True)
        self.assertFalse(hidden)
        self.assertTrue(text.startswith("Not up to date since "), text)
        self.assertEqual(conn, "Reconnecting…")

    def test_the_desk_page_keeps_its_banner_after_an_unsettled_frame(self):
        framed = json.loads(encode_view(with_cards(reviewed_workload(), [])))
        framed["home"]["settled"] = False
        (home,) = render_home([HOME_START, {"frame": framed}, {"stream_break": True}, {"snapshot": True}])
        self.assertTrue(home["offline"]["hidden"])  # the same frame: Home holds its banner back, so the desk page's answer below is the contrast
        (snap,) = render([START, {"frame": framed}, {"stream_break": True}, {"snapshot": True}])
        self.assertFalse(snap["offline"]["hidden"])
        self.assertTrue(snap["offline"]["text"].startswith("Not up to date since "), snap["offline"]["text"])
