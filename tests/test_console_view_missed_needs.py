"""A closed sprint's close-out names the needs its start missed (#2175).

Run: just agent-workflow-tests
"""
import dataclasses
import unittest

from agent_tools.console.sprints import Question

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import DONE_SPRINT, START, full, of_class, render, with_sprints
from .test_console_view import A, MIN, R, T0, closed, entry, line, reported, started

TIER = "integration"  # the page assertion runs the page under node

START_ASK = Question(41, 0, T0, True, "Is the registrar key for #12 in place?", "the deploy of #12",
                     ("It is in place",), "It is in place", answer="It is in place",
                     chosen="It is in place", differs=False, answered_at=T0,
                     need={"issue": 12, "credential": True, "start": True})
LATER_ASK = Question(42, 0, T0, False, "Is the staging account for #13 ready?", "the smoke test of #13",
                     ("It is done", "Not yet"), "It is done", need={"issue": 13})
CLOSE = R + 5 * MIN


def closing_of(*questions, **change):
    ended = closed(reported(started(A), R, issues=((12, "landed"), (13, "landed"))), CLOSE,
                   ((12, "landed"), (13, "landed")))
    ended = dataclasses.replace(ended, questions=tuple(questions))
    return entry(line(ended, CLOSE + MIN))["closing"]


class MissedNeedsViewTest(unittest.TestCase):
    def test_a_closed_sprint_names_each_need_asked_after_its_start_as_missed(self):
        closing = closing_of(START_ASK, LATER_ASK)
        self.assertEqual(closing["missed_needs"],
                         [{"issue": 13, "question": LATER_ASK.question, "at": T0}])
        self.assertEqual(closing_of(START_ASK)["missed_needs"], [])

        (snap,) = render([
            START, {"frame": with_sprints([{**DONE_SPRINT, "closing": closing}])},
            {"open": "finished"}, {"open": "ended:" + "a" * 16}, {"snapshot": True}])
        (report,) = of_class(snap["projects"], "div", "closing-report")
        classes = [c["cls"] for c in report["children"]]
        self.assertLess(classes.index("closing-summary"), classes.index("closing-missed"))
        self.assertEqual([full(n) for n in of_class(report, "p", "closing-missed")],
                         ["Needs the start missed: #13 " + LATER_ASK.question])

    def test_a_start_need_asked_again_and_a_question_without_a_mark_are_not_missed(self):
        again = dataclasses.replace(LATER_ASK, round_id=43, index=1,
                                    need={"issue": 12, "start": True})
        plain = dataclasses.replace(START_ASK, round_id=44, need=None)
        self.assertEqual(closing_of(START_ASK, again, plain)["missed_needs"], [])

    def test_a_late_need_withdrawn_unreplaced_is_still_missed_and_a_replaced_one_is_listed_once(self):
        withdrawn = dataclasses.replace(LATER_ASK, withdrawn_at=T0)
        self.assertEqual(closing_of(withdrawn)["missed_needs"],
                         [{"issue": 13, "question": LATER_ASK.question, "at": T0}])
        replaced = dataclasses.replace(LATER_ASK, withdrawn_at=T0, replaced_by=9)
        replacement = dataclasses.replace(LATER_ASK, round_id=43, question="Is the staging account ready?")
        self.assertEqual(closing_of(replaced, replacement)["missed_needs"],
                         [{"issue": 13, "question": replacement.question, "at": T0}])
        self.assertEqual([m["issue"] for m in closing_of(replaced)["missed_needs"]], [13])
