"""The desk page's End the sprint fold inside the sprint's own fold.

Run: just agent-workflow-tests
"""

import re
import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import (
    CLOSING, DETAIL_KEY, MORE_KEY, SPRINT, START, detail, full, has_class, in_line, more_fold,
    nodes, of_class, render, sprint_lines, visible, with_sprints)

TIER = "fast"  # the page harness under node and the standard library

PAGE = Path(__file__).resolve().parents[1] / "python/agent_tools/console/page.html"


class SprintEndFoldTest(unittest.TestCase):
    def test_end_the_sprint_sits_in_the_sprints_fold_apart_from_tell_the_manager(self) -> None:
        closed, opened, asked = render([
            START, {"frame": with_sprints([{**SPRINT, "stoppable": True}])}, {"snapshot": True},
            {"open": DETAIL_KEY}, {"open": MORE_KEY}, {"snapshot": True},
            {"click": "stop"}, {"snapshot": True},
        ])
        (closing,) = render([
            START, {"frame": with_sprints([{**SPRINT, "closing": CLOSING}])}, {"snapshot": True},
        ])
        (line,) = sprint_lines(closed)
        (acts,) = of_class(line, "div", "sprint-acts")
        self.assertEqual(of_class(acts, "details", "sprint-more"), [])
        self.assertEqual(len(of_class(acts, "button", "tell-open")), 1)
        fold = detail(line)
        last = fold["children"][-1]
        self.assertEqual((last["tag"], last["key"], has_class(last, "sprint-more")),
                         ("details", MORE_KEY, True))
        (summary,) = [c for c in last["children"] if c["tag"] == "summary"]
        self.assertEqual(full(summary), "End the sprint")
        self.assertEqual([n for n in visible(line) if has_class(n, "more-open")], [])
        (line,) = sprint_lines(opened)
        self.assertEqual(len(in_line(line, "button", "stop")), 1)
        self.assertEqual(len(in_line(line, "button", "withdraw")), 1)
        (line,) = sprint_lines(asked)
        self.assertEqual([c for c in line["children"] if has_class(c, "stop-ask") or has_class(c, "stop-confirm")], [])
        self.assertEqual(len([c for c in more_fold(line)["children"] if has_class(c, "stop-ask")]), 1)
        self.assertEqual(len([c for c in more_fold(line)["children"] if has_class(c, "stop-confirm")]), 1)
        self.assertEqual([c for c in detail(line)["children"] if has_class(c, "stop-ask") or has_class(c, "stop-confirm")], [])
        self.assertTrue(detail(line)["open"])
        self.assertTrue(more_fold(line)["open"])
        (line,) = sprint_lines(closing)
        fold = detail(line)
        self.assertNotEqual(of_class(fold, "div", "closing-report"), [])
        self.assertEqual(fold["children"][-1]["key"], MORE_KEY)

    def test_tell_the_manager_keeps_one_place_in_the_fold_and_the_stops_close_the_open_report(self) -> None:
        sprint = {**SPRINT, "stoppable": True, "tracker_url": "https://example.invalid/t/1"}
        closed, opened, ended = render([
            START, {"frame": with_sprints([sprint])}, {"snapshot": True},
            {"open": DETAIL_KEY}, {"snapshot": True},
            {"open": MORE_KEY}, {"snapshot": True},
        ])
        places = []
        for snap in (closed, opened, ended):
            (line,) = sprint_lines(snap)
            self.assertEqual([c for c in line["children"] if has_class(c, "sprint-acts")], [])
            (fold,) = [c for c in line["children"] if has_class(c, "sprint-detail")]
            kids = fold["children"]
            (acts,) = [c for c in kids if has_class(c, "sprint-acts")]
            (goal,) = [c for c in kids if has_class(c, "sprint-goal-full")]
            (status,) = [c for c in kids if has_class(c, "sp-status")]
            self.assertEqual(len(of_class(acts, "button", "tell-open")), 1)
            self.assertEqual(of_class(line, "details", "sprint-more")[0], fold["children"][-1])
            self.assertEqual(
                [c["tag"] for c in fold["children"][-2:]], ["a", "details"])
            self.assertTrue(has_class(fold["children"][-2], "tracker"))
            self.assertLess(kids.index(status), kids.index(acts))
            self.assertLess(kids.index(acts), kids.index(goal))
            places.append(kids.index(acts))
        self.assertEqual(len(set(places)), 1)

    def test_the_stop_controls_stay_in_the_end_fold_in_every_phase_and_never_follow_tell(self) -> None:
        sprint = {**SPRINT, "stoppable": True, "tracker_url": "https://example.invalid/t/1",
                  "stop_text": "could not stop the manager: boom; trying again"}
        opened = [START, {"frame": with_sprints([sprint])}, {"open": DETAIL_KEY}]
        phases = {
            "idle": opened + [{"snapshot": True}],
            "confirming": opened + [{"click": "stop"}, {"snapshot": True}],
            "sending": opened + [{"click": "stop"}, {"hold": True}, {"click": "stop-confirm"}, {"snapshot": True}],
            "failed": opened + [{"click": "stop"}, {"respond": {"status": 409, "text": "already stopping\n"}},
                                {"click": "stop-confirm"}, {"snapshot": True}],
        }
        stopping = ("stop-ask", "stop", "stop-confirm", "stop-cancel", "stop-fail", "withdraw")
        for phase, steps in phases.items():
            with self.subTest(phase):
                (snap,) = render(steps)
                (line,) = sprint_lines(snap)
                kids = detail(line)["children"]
                (acts,) = [c for c in kids if has_class(c, "sprint-acts")]
                (status,) = [c for c in kids if has_class(c, "sp-status")]
                at = kids.index(acts)
                between = kids[kids.index(status) + 1:at]
                self.assertTrue(all(has_class(c, "manager") or has_class(c, "spend") or c["tag"] == "time"
                                    for c in between), "Tell follows the status lines at once")
                self.assertFalse(any(has_class(kids[at + 1], cls) for cls in stopping))
                self.assertEqual(kids[-2]["tag"] + "." + kids[-2]["cls"], "a.tracker")
                more = kids[-1]
                self.assertTrue(has_class(more, "sprint-more"))
                seen = [n for n in nodes(line) if any(has_class(n, cls) for cls in stopping)
                        or (has_class(n, "fail") and "Could not stop" in full(n))]
                self.assertNotEqual(seen, [])
                inside = nodes(more)
                for node in seen:
                    self.assertTrue(any(node is member for member in inside), full(node) or node["cls"])
                if phase in ("confirming", "sending"):
                    self.assertEqual(len([n for n in seen if has_class(n, "stop-ask")]), 1)
                    self.assertTrue(more["open"])
                if phase == "failed":
                    self.assertEqual([full(n) for n in seen if has_class(n, "fail")],
                                     ["Could not stop: already stopping"])
                self.assertEqual(len([n for n in seen if has_class(n, "stop-fail")]), 1)

    def test_the_end_fold_is_set_apart_by_a_rule_and_clear_space(self) -> None:
        css = PAGE.read_text(encoding="utf-8")
        (rule,) = re.findall(r"^\.sprint-more \{([^}]*)\}", css, re.M)
        self.assertRegex(rule, r"border-top:\s*1px solid")
        self.assertRegex(rule, r"margin-top:\s*(1[2-9]|[2-9]\d)px")
        self.assertRegex(rule, r"padding-top:\s*(8|9|[1-9]\d)px")
        (thread,) = re.findall(r"^\.sprint-thread \{([^}]*)\}", css, re.M)  # the opened row's messages fold
        self.assertNotRegex(thread, r"\border\s*:|row-reverse|position:\s*absolute")
        for found in re.findall(r"[^{}]*\{[^{}]*(?:\border\s*:|row-reverse|position:\s*absolute|grid-row\s*:|grid-area\s*:)[^{}]*\}", css):
            self.assertNotRegex(found, r"sprint-(acts|more|detail|checks|report|thread)|\.sp-|tell|stop|withdraw",
                                "no rule reorders or lifts the row's parts")
