"""Scenario tests for the retest of an untested fix in the fix rounds of the shipped `verify` procedure and each stop it
reaches, each run as a whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The
module checks the coverage of the `verify` steps it judges (`JUDGED`) from its own runs, and its runs take their
fixtures from its own `FIXTURES`."""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_verify_fixtures import FORMAT, FOUR, PASS_PLAIN, RETESTED
from tests.engine_verify_rounds_support import FOUND, NEW_FILE_FIX, RoundsCase
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process


FIXTURES = AdoptedFixtures()

JUDGED = ("preflight", "checks", "round", "fix", "fixed", "ws-check", "fix-review", "narrowing", "rerun", "retest",
          "retested")

STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)



class RoundsTest(RoundsCase):
    def test_an_untested_fix_is_retested_before_the_run_goes_on(self):
        run = self.untested(RETESTED)

        self.finish(run, "done")

        walk = self.walk(run)
        self.assertIn(("round", "retest"), walk)
        self.assertIn(("retested", "done"), walk[walk.index(("round", "retest")):])
        verify = self.verify(run)
        prompt = self.launch(run, "retest")["prompt"]
        self.assertIn(self.stored(verify, "checks")["head"], prompt)
        self.assertIn(self.stored(verify, "rerun")["head"], prompt)
        self.merged(run)

    def test_a_retest_with_no_recorded_test_stops_verify_fix(self):
        run = self.untested(self.retest_reply(tests=[]))

        self.finish(run, "verify-fix", "owner-decision")

        self.assertIn(("retested", "untested"), self.walk(run))
        self.nothing_pushed(run)

    def test_a_retest_that_leaves_the_tree_dirty_stops_verify_fix(self):
        run = self.untested(self.retest_reply(clean=False))

        self.finish(run, "verify-fix", "owner-decision")

        self.assertIn(("retested", "dirty"), self.walk(run))
        self.nothing_pushed(run)

    def test_a_retest_that_leaves_an_untracked_file_stops_verify_fix_whatever_it_reports(self):
        run = self.untested({**RETESTED, "leave": {"path": "fixture/scratch.txt", "text": "x\n"}})

        self.finish(run, "verify-fix", "owner-decision")

        self.assertIn(("retested", "dirty"), self.walk(run))
        self.nothing_pushed(run)

    def test_the_repeated_failure_stop_holds_across_a_stop_and_a_continue(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, **NEW_FILE_FIX, "fix-review": FOUND})
        self.finish(run, "verify-fix-review", "owner-decision")
        run.answer("fix-review", PASS_PLAIN)

        self.finish(run, "verify", "owner-decision")

        self.assertEqual(len(run.runs()), 1)
        verifies = [child for child in run.children(run.runs()[0])
                    if json.loads((child / "run.json").read_text("utf-8"))["procedure"] == "verify"]
        self.assertEqual(len(verifies), 2)
        self.assertEqual(self.count(run, "fix"), 2)
        self.assertEqual(run.transitions(verifies[-1])[-1], ("round", "spent"))


if __name__ == "__main__":
    unittest.main()
