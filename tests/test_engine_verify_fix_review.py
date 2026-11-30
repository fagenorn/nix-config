"""Scenario tests for the reviews of the fix rounds of the shipped `verify` procedure: the fix review, its findings, its second
fix and each stop, run as a whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The
module checks the coverage of the `verify` steps it judges (`JUDGED`) from its own runs, and its runs take their
fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_verify_fixtures import FORMAT, FOUR, PASS_ATTESTED, PASS_PLAIN, TWO, fixing
from tests.engine_verify_rounds_support import FOUND, IMPORTANT, MINOR, UNUSABLE, RoundsCase
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
JUDGED = ("preflight", "checks", "round", "fix", "fixed", "ws-check", "fix-review", "narrowing", "fix-review-again",
          "narrowing-again", "rerun")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


SECOND_FIX = fixing("fixture/second.py", "SECOND = 1\n", tests=["checks/check_format.py"])


class RoundsTest(RoundsCase):
    def test_findings_on_both_fix_reviews_stop_verify_fix_review_after_exactly_two_fix_sessions(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix.1": TWO, "fix.2": SECOND_FIX, "fix-review": FOUND})

        self.finish(run, "verify-fix-review", "owner-decision")

        self.assertEqual(self.walk(run)[-2:], [("narrowing", "findings"), ("round", "review-spent")])
        self.assertEqual(self.count(run, "fix"), 2)
        self.assertEqual(self.count(run, "fix-review"), 2)
        self.assertEqual(self.entered(run, "checks"), 1)
        self.assertEqual(self.entered(run, "rerun"), 0)
        self.nothing_pushed(run)

    def test_a_first_fix_review_finding_gets_a_second_fix_that_is_briefed_with_it_and_lands_when_the_next_review_passes(self):
        found = dict(FOUND, findings=[dict(IMPORTANT, summary="the moved test dropped an assertion")])
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix.1": TWO, "fix.2": SECOND_FIX, "fix-review.1": found, "fix-review.2": PASS_PLAIN})

        self.finish(run, "done")

        walk = self.walk(run)
        self.assertEqual(walk[walk.index(("narrowing", "findings")):][:2], [("narrowing", "findings"), ("round", "fix")])
        self.assertEqual(self.count(run, "fix"), 2)
        first, second = [launch for launch in run.launches() if launch["key"] == "fix"]
        self.assertNotIn("the moved test dropped an assertion", first["prompt"])
        self.assertIn("the moved test dropped an assertion", second["prompt"])
        self.assertIn(("narrowing", "rerun-failed-only"), walk)
        self.assertEqual(walk[-1], ("round", "passed"))
        self.merged(run)

    def test_a_passing_verdict_with_an_important_finding_gets_a_second_fix_and_then_stops_verify_fix_review(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix.1": TWO, "fix.2": SECOND_FIX, "fix-review": dict(FOUND, verdict="pass")})

        self.finish(run, "verify-fix-review", "owner-decision")

        self.assertEqual(self.count(run, "fix"), 2)
        self.assertEqual(self.entered(run, "rerun"), 0)
        self.nothing_pushed(run)

    def test_a_finding_naming_no_file_and_no_input_is_discarded_and_the_review_runs_once_more(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix": TWO, "fix-review": UNUSABLE, "fix-review-again": PASS_ATTESTED})

        self.finish(run, "done")

        self.assertIn(("narrowing", "unusable"), self.walk(run))
        self.assertEqual(self.count(run, "fix-review"), 1)
        self.assertEqual(self.count(run, "fix-review-again"), 1)
        self.assertIn(("narrowing-again", "rerun-failed-only"), self.walk(run))
        self.merged(run)

    def test_a_second_unusable_review_stops_verify_fix_review(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix": TWO, "fix-review": UNUSABLE, "fix-review-again": UNUSABLE})

        self.finish(run, "verify-fix-review", "owner-decision")

        self.assertIn(("narrowing-again", "unusable"), self.walk(run))
        self.assertEqual(self.count(run, "fix-review"), 1)
        self.assertEqual(self.count(run, "fix-review-again"), 1)
        self.assertEqual(self.entered(run, "rerun"), 0)
        self.nothing_pushed(run)

    def test_a_lost_second_review_stops_verify_fix_review_without_asking_again(self):
        run = self.stubbed(extra_files=FORMAT, replies={"implement": FOUR, "fix": TWO, "fix-review": UNUSABLE})

        self.finish(run, "verify-fix-review", "owner-decision")

        self.assertIn(("fix-review-again", "no-reply"), self.walk(run))
        self.assertEqual(self.entered(run, "fix-review-again"), 1)
        self.assertEqual(self.entered(run, "rerun"), 0)
        self.nothing_pushed(run)

    def test_a_fix_review_with_only_minor_findings_goes_on(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix": TWO, "fix-review": dict(FOUND, findings=[MINOR])})

        self.finish(run, "done")

        self.assertIn(("narrowing", "rerun-failed-only"), self.walk(run))
        self.merged(run)


if __name__ == "__main__":
    unittest.main()
