"""Tests of the plan refusals and stops of the planned route of the shipped `deliver` procedure, each replayed in this
process: `engine_core.replay` walks the shipped `deliver` and `direct` procedures over prepared `entered` and `outcome`
events (`tests/engine_planned_support.py`), the core grading the plan review with the real `GRADERS` itself, and the
prompts are the shipped `.md` prompts rendered with the arguments of the `StartSession` action the walk reaches. The plan
read from the files, the plan posted once per run, the comment of another run that is no plan of this one and the plan
the preflight names for the implementer are `tests/test_issue_setup.py`'s `plan-read`, `plan-note` and `preflight`. The
whole delivery of the blueprint route is `tests/test_engine_stubbed_planned_on_dotnet.py`'s. The module checks the coverage of the
`deliver` steps it judges (`JUDGED`)."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery.engine_core import Done, Stop
from tests.engine_plan_fixtures import BLOCKED, PLAN_FINDINGS, PLAN_PASS, PLAN_TEXT
from tests.engine_planned_support import PlannedWalk, asked, built_and_landed, planning_setup, read_plan, revised
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import Replayed, reported
from tests.engine_step_coverage import StepCoverage

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


JUDGED = ("start", "issue", "lane", "plan-preflight", "plan", "plan-read", "plan-review", "plan-graded",
          "open-findings", "plan-revise", "plan-reread", "plan-rereview", "plan-regraded", "plan-note", "plan-revised-note",
          "direct-lane", "verification", "land-gate", "land-held", "landing", "closing")
STEPS = StepCoverage(PROCEDURES, ("deliver",), only=JUDGED)


class PlannedStopsTest(PlannedWalk):
    def test_the_reviewer_and_the_implementer_read_the_files_not_the_text_the_planner_returned(self):
        returned = "A DIFFERENT RETURNED TEXT"

        review = self.prompt_of(self.deliver(read_plan(evidence=returned)), "plan-review")

        self.assertIn(PLAN_TEXT, review)
        self.assertNotIn(returned, review)
        self.assertIn(f"BEGIN APPROVED PLAN\n{PLAN_TEXT}\nEND APPROVED PLAN", self.implementer_brief(PLAN_TEXT))

    def test_a_review_naming_no_finding_is_revised_and_a_re_review_naming_none_is_refused(self):
        nothing = {"verdict": "findings", "findings": []}

        first = self.deliver(asked(nothing), revised(PLAN_PASS, findings=[]), reported("plan-revised-note", "posted"))
        second = self.deliver(asked(PLAN_FINDINGS), revised(nothing))

        self.assertIn(("plan-graded", "unusable"), self.edges(first))
        self.assertIn(("plan-revised-note", "posted"), self.edges(first))
        self.assertEqual(second.action, Stop("plan-refused", "owner-decision", "open-findings"))
        self.assertEqual(self.edges(second)[-2:], [("plan-rereview", "findings"), ("plan-regraded", "unusable")])

    def test_a_blocked_plan_with_the_question_in_notes_and_empty_members_ends_at_the_owner_decision_stop(self):
        replay = self.deliver(planning_setup(), reported("plan", "blocked", BLOCKED))

        self.assertEqual(replay.action, Stop("plan-blocked", "owner-decision", "plan-preflight"))
        self.assertEqual(self.edges(replay)[-1], ("plan", "blocked"))

    def test_a_plan_refused_after_its_one_revise_ends_at_the_named_plan_stop_and_builds_nothing(self):
        replay = self.deliver(asked(PLAN_FINDINGS), revised(PLAN_FINDINGS))

        edges = self.edges(replay)
        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "open-findings"))
        self.assertEqual([step for step, _ in edges].count("plan-revise"), 1)
        self.assertNotIn("direct-lane", [step for step, _ in edges])

    def test_a_clean_plan_and_a_revised_one_are_each_posted_and_built_landed_and_closed_to_done(self):
        landed = built_and_landed()

        clean = self.deliver(asked(PLAN_PASS), reported("plan-note", "posted"), landed)
        again = self.deliver(asked(PLAN_FINDINGS), revised(PLAN_PASS), reported("plan-revised-note", "posted"), landed)

        self.assertEqual(self.edges(clean)[-10:], [("plan-note", "posted"), ("stack-sync-build", "free"), ("direct-lane", "done"),
                                                   ("stack-sync-verify", "free"), ("verification", "done"), ("look-gate", "unmarked"),
                                                   ("land-gate", "free"), ("land-held", "none"), ("landing", "done"),
                                                   ("closing", "done")])
        self.assertEqual(self.edges(again)[-10:], [("plan-revised-note", "posted"), ("stack-sync-build", "free"),
                                                   ("direct-lane", "done"),
                                                   ("stack-sync-verify", "free"), ("verification", "done"), ("look-gate", "unmarked"),
                                                   ("land-gate", "free"), ("land-held", "none"), ("landing", "done"),
                                                   ("closing", "done")])
        self.assertEqual((clean.action, again.action), (Done(), Done()))


if __name__ == "__main__":
    unittest.main()
