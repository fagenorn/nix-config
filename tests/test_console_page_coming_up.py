"""The desk page draws a card that is not ready as one quiet line that opens to its reason and answers."""
import unittest

from agent_tools.console import service

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_guest_page import harness
from .test_console_page import (
    ANSWERABLE, SENT_TEXT, START, answers, check_item, checks, frame, full, has_class, item, nodes, render, role, visible)

TIER = "integration"
NOT_READY = "Not ready yet; the .NET sprint will tell you."
REASON = "Read the hourly rows after the migration."
LATER = check_item("owner/p00#31/9002", "manual-check", project_id="owner/p00", issue=31, url="https://github.com/owner/p00/issues/31#issuecomment-9002",
                   headline="Do the hourly rows look right?", question="Do the hourly rows look right?",
                   detail=REASON, check_id="c1", reading="the hourly rows", missing_pictures=["after.png"],
                   not_ready={"text": NOT_READY, "issues": [40]})
VIEW = {**frame([ANSWERABLE]), "inbox": {"open": [ANSWERABLE], "answered": [], "coming_up": [LATER]}}
KEY = "coming:owner/p00#owner/p00#31/9002"
WAIT = {"key": "owner/p00#31/9002", "issue": 31, "url": "https://github.com/owner/p00/issues/31#issuecomment-9002",
        "until": "2026-11-12T10:00:00+00:00", "text": "Read the hourly rows at 10:00."}
WAITS = {**LATER, "not_ready": {"text": NOT_READY, "issues": [40], "elsewhere": [], "wait": WAIT}}
WAITS_VIEW = {**VIEW, "inbox": {**VIEW["inbox"], "coming_up": [WAITS]}}


def lines(snap: dict) -> list:
    return [n for n in nodes(snap["inbox"]) if n["tag"] == "details" and has_class(n, "coming")]


class PageComingUpTest(unittest.TestCase):
    def test_a_not_ready_card_is_one_quiet_line_that_opens_to_its_reason_and_answers(self) -> None:
        closed, opened = render([START, {"frame": VIEW}, {"snapshot": True}, {"open": KEY}, {"snapshot": True}])
        self.assertEqual(len([n for n in nodes(closed["inbox"]) if has_class(n, "card")]), 1)
        (line,) = lines(closed)
        self.assertEqual(line["key"], KEY)
        self.assertFalse(line["open"])
        (summary,) = [c for c in line["children"] if c["tag"] == "summary"]
        self.assertTrue(full(summary).startswith("Coming up:"))
        self.assertTrue(full(summary).endswith(NOT_READY))
        self.assertIn("Do the hourly rows look right?", full(summary))
        (shown,) = lines(opened)
        self.assertTrue(shown["open"])
        body = [c for n in shown["children"] if n["tag"] != "summary" for c in visible(n)]
        self.assertIn(REASON, [n["text"] for n in body], "the reason shows after the one tap")
        self.assertIn("Reading: the hourly rows", [n["text"] for n in body])
        self.assertIn("after.png was not found on this host.", [n["text"] for n in body])
        self.assertTrue([n for n in body if n["tag"] == "button"], "the answer controls show after the one tap")
        self.assertEqual([n["tag"] for n in body if n["tag"] == "a"], ["a"], "the tracker link is in the line")

    def test_a_frame_that_still_shows_the_item_not_ready_takes_back_its_sent_answer(self) -> None:
        sent, again = render([START, {"frame": VIEW}, {"open": KEY}, {"click": "ans-passed"}, {"clock": 5000},
                              {"snapshot": True}, {"frame": VIEW}, {"snapshot": True}])
        self.assertIn(SENT_TEXT, full(sent["inbox"]))
        self.assertNotIn(SENT_TEXT, full(again["inbox"]))
        self.assertIn("ans-passed", [n["cls"].split()[0] for n in visible(lines(again)[0]) if n["tag"] == "button"])

    def test_a_wait_that_arrives_before_the_undo_time_cancels_the_pending_answer(self) -> None:
        (late,) = render([START, {"frame": VIEW}, {"open": KEY}, {"click": "ans-passed"}, {"frame": WAITS_VIEW},
                          {"clock": 5000}, {"snapshot": True}])
        self.assertEqual(checks(late), [], "a check that waits is answered by nobody until it is due")
        self.assertNotIn(SENT_TEXT, full(late["inbox"]))

    def test_a_guest_sees_the_same_single_line_and_no_waiting_row_for_it(self) -> None:
        snap = harness([START, {"frame": VIEW}, {"snapshot": "page"}], service.GUEST_PAGE)[-1]
        (line,) = lines(snap)
        (summary,) = [c for c in line["children"] if c["tag"] == "summary"]
        self.assertTrue(full(summary).startswith("Coming up:"))
        self.assertTrue(full(summary).endswith(NOT_READY))
        self.assertEqual([n for n in nodes(snap["inbox"]) if has_class(n, "guest-item")], [])
        self.assertEqual(len([n for n in nodes(snap["inbox"]) if has_class(n, "guest-wait")]), 1)
        self.assertEqual([n for n in nodes(line) if has_class(n, "guest-wait")], [])
        self.assertEqual([n for n in nodes(line) if n["tag"] in ("button", "input", "textarea", "select")], [])
        self.assertEqual([n for n in nodes(line) if n["tag"] == "a"], [], "no owner action link for a guest")

    def test_choosing_an_option_in_a_row_keeps_focus_there_so_enter_never_sends_the_ready_card(self) -> None:
        blocked = item("owner/p00#C", questions=[{"question": "Which port?", "options": ["80", "8080"],
                                                  "chosen": None, "recommended": None}],
                       headline="Which port?", not_ready={"text": NOT_READY, "issues": [40]})
        view = {**frame([ANSWERABLE]), "inbox": {"open": [ANSWERABLE], "answered": [], "coming_up": [blocked]}}
        key = "coming:owner/p00#owner/p00#C"
        steps = [START, {"frame": view}, {"open": key}, {"focus_on": "opt", "in": key, "nth": 1},
                 {"click": "opt", "in": key, "nth": 1}]
        (chosen, pressed, later) = render([*steps, {"snapshot": True}, {"key": "Enter", "follow": True},
                                           {"snapshot": True}, {"clock": 5000}, {"snapshot": True}])
        self.assertEqual(role(chosen["active"]), "opt", "the chosen option keeps the focus through the redraw")
        self.assertEqual(answers(later), [], "Enter sent no answer: the ready card is not the one the owner chose in")

    def test_an_opened_coming_up_decision_shows_no_number_key_badges(self) -> None:
        blocked = item("owner/p00#C", questions=[{"question": "Which port?", "options": ["80", "8080"],
                                                  "chosen": None, "recommended": None}],
                       headline="Which port?", not_ready={"text": NOT_READY, "issues": [40]})
        view = {**frame([ANSWERABLE]), "inbox": {"open": [ANSWERABLE], "answered": [], "coming_up": [blocked]}}
        key = "coming:owner/p00#owner/p00#C"
        (opened, pressed) = render([START, {"frame": view}, {"open": key}, {"snapshot": True},
                                    {"key": "1"}, {"snapshot": True}])

        def options(snap: dict, within: list) -> list:
            return [n for root in within for n in nodes(root) if n["tag"] == "button" and has_class(n, "opt")]

        def badges(buttons: list) -> list:
            return [[c["text"] for c in b["children"] if c["tag"] == "kbd"] for b in buttons]

        (fold,) = lines(opened)
        buttons = options(opened, [fold])
        self.assertEqual(len(buttons), 2)
        self.assertEqual(badges(buttons), [[], []])
        self.assertTrue(all(has_class(b, "keyless") for b in buttons))
        ready = options(opened, [n for n in nodes(opened["inbox"]) if n["tag"] == "article" and has_class(n, "lead")])
        self.assertEqual(badges(ready), [["1"], ["2"]])
        (fold,) = lines(pressed)
        self.assertEqual([b["pressed"] for b in options(pressed, [fold])], ["false", "false"])

    def test_a_row_that_also_waits_shows_its_dated_wait_line_and_offers_no_answer(self) -> None:
        (opened,) = render([START, {"frame": WAITS_VIEW}, {"open": KEY}, {"snapshot": True}])
        (shown,) = lines(opened)
        (line,) = [n for n in nodes(shown) if has_class(n, "wait")]
        self.assertEqual(line["tag"], "p")
        text = full(line)
        self.assertIn("Waiting until", text)
        self.assertIn("Thu 12 Nov", text)
        self.assertIn("Read the hourly rows at 10:00.", text)
        self.assertEqual([n for n in nodes(shown) if n["tag"] in ("button", "input", "textarea", "select")], [],
                         "a waiting check is answered by nobody until it is due, blocked or not")
        self.assertEqual([full(n) for n in nodes(shown) if n["tag"] == "a"], ["#31"],
                         "the owner's only link is the wait line's issue, never an answer on the tracker")

    def test_a_guest_gets_the_wait_line_of_a_waiting_row_without_any_tracker_link(self) -> None:
        snap = harness([START, {"frame": WAITS_VIEW}, {"snapshot": "page"}], service.GUEST_PAGE)[-1]
        (line,) = lines(snap)
        self.assertEqual([n for n in nodes(line) if has_class(n, "wait")][0]["tag"], "p")
        self.assertEqual([n for n in nodes(line) if n["tag"] == "a"], [], "no tracker link for a guest")

    def test_a_check_that_also_waits_offers_no_answer_in_its_row(self) -> None:
        (opened,) = render([START, {"frame": WAITS_VIEW}, {"open": KEY}, {"snapshot": True}])
        (shown,) = lines(opened)
        self.assertEqual([n for n in nodes(shown) if n["tag"] in ("button", "input", "textarea", "select")], [],
                         "a waiting check is answered by nobody until it is due, blocked or not")


if __name__ == "__main__":
    unittest.main()
