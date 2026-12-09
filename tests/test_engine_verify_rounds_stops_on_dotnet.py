"""Scenario tests for the stops of the fix rounds of the shipped `verify` procedure: the round that repeats a failure
and the reply that calls a failure unrelated, each run as a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`). The module checks the coverage of the `verify` steps it judges (`JUDGED`) from its
own runs, and its runs take their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_verify_fixtures import FORMAT, FOUR, PASS_PLAIN
from tests.engine_verify_rounds_support import NEW_FILE_FIX, RoundsCase
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("preflight", "early", "round", "fix", "fixed", "ws-check", "fix-review", "narrowing")

STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


BROKEN = ("import unittest\n\n\nclass BrokenTest(unittest.TestCase):\n    def test_broken(self):\n"
          "        self.fail('always')\n")

UNRELATED = {"reply": {"status": "blocked", "notes": "n", "tests": [], "outside_diff": [],
                       "unrelated": {"test": "checks/check_broken.py", "evidence": "fails at origin/main too"}},
             "same_head": {}}


class RoundsTest(RoundsCase):
    def test_a_second_failing_round_that_repeats_the_failure_stops_verify_after_one_fix(self):
        run = self.stubbed(extra_files=FORMAT, replies={"implement": FOUR, **NEW_FILE_FIX, "fix-review": PASS_PLAIN})

        self.finish(run, "verify", "owner-decision")

        self.assertEqual(self.count(run, "fix"), 1)
        self.assertIn(("round", "spent"), self.walk(run))
        self.nothing_shipped(run)

    def test_an_unrelated_reply_stops_verify_unrelated_and_nothing_ships(self):
        run = self.stubbed(extra_files={"checks/check_broken.py": BROKEN}, replies={"fix": UNRELATED})

        self.finish(run, "verify-unrelated", "owner-decision")

        test = next(r for r in self.stored(self.verify(run), "early")["results"] if r["id"] == "test")
        self.assertIs(test["reran"], True)
        self.nothing_shipped(run)


if __name__ == "__main__":
    unittest.main()
