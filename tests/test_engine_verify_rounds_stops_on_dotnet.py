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

# A check that fails its first two runs (the direct lane's early checks run it twice) and passes after, as a transient failure does.
FLAKY = ("import pathlib\nimport subprocess\nimport unittest\n\n\nclass FlakyTest(unittest.TestCase):\n    def test_flaky(self):\n"
         "        git = subprocess.check_output(['git', 'rev-parse', '--absolute-git-dir'], text=True).strip()\n"
         "        seen = pathlib.Path(git, 'flaky-seen')\n        runs = int(seen.read_text()) if seen.exists() else 0\n"
         "        seen.write_text(str(runs + 1))\n        self.assertGreater(runs, 1, 'fails its first two runs')\n")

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

        self.assertEqual(self.count(run, "fix"), 2)  # the first stop is retried once (issue 2829), the second stands
        self.assertEqual([claim.fields["stopped"] for claim in run.claims()], ["verify-unrelated"])
        test = next(r for r in self.stored(self.verify(run), "early")["results"] if r["id"] == "test")
        self.assertIs(test["reran"], True)
        self.nothing_shipped(run)

    def test_a_failure_that_passes_when_the_unrelated_stop_is_retried_goes_on_to_merge_on_fresh_checks(self):
        """Issue 2829: the retry runs the checks again though HEAD is unchanged, so a failure that was transient is gone."""
        run = self.stubbed(extra_files={"checks/check_flaky.py": FLAKY}, replies={"fix": UNRELATED})

        self.finish(run, "done")

        self.assertEqual(self.count(run, "fix"), 1)
        self.merged(run)


if __name__ == "__main__":
    unittest.main()
