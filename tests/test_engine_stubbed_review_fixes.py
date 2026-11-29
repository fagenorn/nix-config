"""Scenario tests for the fixes of the review route of the shipped `deliver` procedure: the one fix of the findings of
an escalated, a full or a lite review, each run as a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`). The module checks the coverage of the `direct` steps it judges (`JUDGED`)."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import (CLEAN_REREVIEW, FINDING, SHA, Scenario, committing, full_findings,
                                           lite_findings)
from tests.engine_stubbed_world import CLEAN_LITE, IMPLEMENTED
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


JUDGED = ("preflight", "implement", "implemented", "lite-group", "lite-review", "lite-independent", "full-group",
          "full-review", "full-independent", "lite-tally", "escalated", "escalated-tally", "full-tally", "lite-fix",
          "escalated-fix", "full-fix", "lite-fixed", "escalated-fixed", "full-fixed", "lite-rereview",
          "escalated-rereview", "full-rereview", "lite-settled", "escalated-settled", "full-settled")
STEPS = StepCoverage(PROCEDURES, ("direct",), only=JUDGED)


class ReviewRouteTest(Scenario):
    def test_findings_of_the_escalated_review_are_fixed_once_and_land_after_a_clean_rereview(self):
        fix = committing("fixture/second.py", "SECOND = 2\n")
        run = self.stubbed(replies={"lite-review": dict(CLEAN_LITE, escalate=True), "escalated": full_findings(),
                                     "escalated-fix": fix, "escalated-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        transitions = run.transitions(self.child(run, "direct"))
        for edge in (("escalated-tally", "findings"), ("escalated-fixed", "done"), ("escalated-settled", "clean")):
            self.assertIn(edge, transitions)
        keys = self.keys(run)
        self.assertEqual(keys.count("escalated-fix"), 1)
        self.assertLess(keys.index("escalated"), keys.index("escalated-fix"))
        self.assertLess(keys.index("escalated-fix"), keys.index("escalated-rereview"))
        landed = run.world.git(run.fixture.root, "--git-dir", run.bare, "show", "main:fixture/second.py")
        self.assertEqual(landed, "SECOND = 2\n")

    def test_findings_of_the_full_review_of_a_sensitive_change_are_fixed_once_and_land_after_a_clean_rereview(self):
        fix = committing("fixture/second.py", "SECOND = 2\n")
        sensitive = dict(IMPLEMENTED, reply=dict(IMPLEMENTED["reply"], sensitive=True))
        run = self.stubbed(replies={"implement": sensitive, "full-review": full_findings(), "full-fix": fix,
                                     "full-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        transitions = run.transitions(self.child(run, "direct"))
        for edge in (("implemented", "full"), ("full-tally", "findings"), ("full-fixed", "done"),
                     ("full-settled", "clean")):
            self.assertIn(edge, transitions)
        keys = self.keys(run)
        self.assertNotIn("lite-review", keys)
        self.assertEqual(keys.count("full-fix"), 1)
        self.assertLess(keys.index("full-fix"), keys.index("full-rereview"))
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])
        landed = run.world.git(run.fixture.root, "--git-dir", run.bare, "show", "main:fixture/second.py")
        self.assertEqual(landed, "SECOND = 2\n")

    def test_a_re_review_restating_the_fixed_finding_stops_direct_review(self):
        run = self.stubbed(replies={
            "lite-review": lite_findings(),
            "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
            "lite-rereview": {"verdict": "findings", "findings": [dict(FINDING, restates="lite-review:1")]}})

        self.finish(run, "direct-review", "owner-decision")

        self.assertEqual(self.keys(run).count("lite-fix"), 1)
        self.assertEqual(run.transitions(self.child(run, "direct"))[-1], ("lite-settled", "restated"))
        self.assertEqual(len(self.branch_commits(run)), 2)

    def test_an_ineligible_reply_stops_with_no_review_started(self):
        refused = {"status": "blocked", "start_head": SHA, "commit": SHA, "notes": "n", "acceptance": [],
                   "sensitive": False, "ineligible": True, "tests": []}
        run = self.stubbed(replies={"implement": refused})

        self.finish(run, "ineligible", "owner-decision")

        self.assertEqual(self.keys(run), ["applies", "implement"])
        steps = [step for step, _ in run.transitions(self.child(run, "direct"))]
        self.assertNotIn("lite-group", steps)
        self.assertNotIn("full-group", steps)
        self.assertEqual(self.branch_commits(run), [])


if __name__ == "__main__":
    unittest.main()
