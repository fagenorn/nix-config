"""Scenario tests for the plan refusals and stops of the planned route of the shipped `deliver` procedure, each run as a
whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage
of the `deliver` steps it judges (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import issue_setup
from tests.engine_fixture import AdoptedFixtures
from tests.engine_plan_fixtures import (BLOCKED, PLAN_TEXT, PLANNED, PLANNED_REPLIES, REFUSED_REPLIES, REVISED_REPLIES,
                                        plan_file)
from tests.engine_planned_support import Planned
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("start", "issue", "lane", "plan-preflight", "plan", "plan-read", "plan-review", "plan-graded",
          "open-findings", "plan-revise", "plan-reread", "plan-rereview", "plan-regraded", "plan-note", "plan-revised-note",
          "direct-lane", "verification", "landing", "closing")
STEPS = StepCoverage(PROCEDURES, ("deliver",), only=JUDGED)


class PlannedRouteTest(Planned):
    def holder(self, run: StubbedRun) -> str:
        return json.loads((run.runs()[0] / "run.json").read_text("utf-8"))["inputs"]["holder"]

    def test_the_reviewer_and_the_implementer_read_the_files_not_the_text_the_planner_returned(self):
        entry = {"reply": dict(PLANNED, evidence="A DIFFERENT RETURNED TEXT"), "leave": plan_file(PLAN_TEXT)}
        run = self.stubbed(body=self.STANDARD, replies={**PLANNED_REPLIES, "plan": entry})

        self.finish(run, "done")

        self.assertIn(PLAN_TEXT, self.launch(run, "plan-review")["prompt"])
        self.assertNotIn("A DIFFERENT RETURNED TEXT", self.launch(run, "plan-review")["prompt"])
        self.assertIn(PLAN_TEXT, self.launch(run, "implement")["prompt"])

    def test_a_plan_comment_another_run_left_is_no_plan_of_this_run(self):
        other = {"id": 7, "body": f"{issue_setup.PLAN_MARKER}0123456789abcdef{issue_setup.PLAN_RUN}host/41-older -->"
                                  "\n\nAN OLDER RUN'S PLAN", "user": {"login": "someone"},
                 "created_at": "2026-11-01T00:00:00Z"}
        run = self.stubbed(body=self.STANDARD, replies=PLANNED_REPLIES, comments=[other])

        self.finish(run, "done")

        self.assertIn(f"BEGIN APPROVED PLAN\n{PLAN_TEXT}\nEND APPROVED PLAN", self.launch(run, "implement")["prompt"])
        stored = [c["body"] for c in run.forge.stored() if issue_setup.PLAN_MARKER in c["body"]]
        self.assertEqual(len(stored), 2)
        self.assertTrue(stored[-1].split("\n", 1)[0].endswith(f"{issue_setup.PLAN_RUN}{self.holder(run)} -->"))

    def test_a_review_naming_no_finding_is_revised_and_a_re_review_naming_none_is_refused(self):
        nothing = {"verdict": "findings", "findings": []}
        first = self.stubbed(body=self.STANDARD, replies={**REVISED_REPLIES, "plan-review": nothing})

        self.finish(first, "done")

        self.assertIn(("plan-graded", "unusable"), first.transitions(first.runs()[0]))
        self.assertEqual(self.keys(first)[:5], ["applies", "plan", "plan-review", "plan-revise", "plan-rereview"])
        second = self.stubbed(body=self.STANDARD, replies={**REVISED_REPLIES, "plan-rereview": nothing})

        self.finish(second, "plan-refused", "owner-decision")

        self.assertEqual(second.pulls(), [])
        self.assertEqual(self.branch_commits(second), [])

    def test_a_blocked_plan_with_the_question_in_notes_and_empty_members_ends_at_the_owner_decision_stop(self):
        run = self.stubbed(body=self.STANDARD, replies={"plan": BLOCKED})

        self.finish(run, "plan-blocked", "owner-decision")

        self.assertEqual(self.keys(run), ["applies", "plan"])
        self.assertEqual(run.pulls(), [])

    def test_a_plan_refused_after_its_one_revise_ends_at_the_named_plan_stop_and_builds_nothing(self):
        run = self.stubbed(body=self.STANDARD, replies=REFUSED_REPLIES)

        self.finish(run, "plan-refused", "owner-decision")

        self.assertEqual(self.keys(run), ["applies", "plan", "plan-review", "plan-revise", "plan-rereview"])
        self.assertEqual(run.pulls(), [])
        self.assertEqual(self.branch_commits(run), [])


if __name__ == "__main__":
    unittest.main()
