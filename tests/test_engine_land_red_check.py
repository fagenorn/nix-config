"""Scenario tests for the land procedures' one fix of a red check, each run as a whole stubbed `engine deliver` on the
fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage of the `land-attempt` steps it judges
(`JUDGED`) from its own runs, and its runs take their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED, Scenario, committing
from tests.engine_stubbed_world import GREEN
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "red", "stale", "fix-unlock", "ci-fix",
          "ci-fixed", "ci-review")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


RERAN = {"reply": {"status": "done", "notes": "runner lost", "tests": [], "declines": []}, "same_head": {}}


class RedCheckTest(Landing):
    def test_one_red_check_gets_one_fix_and_its_review_and_then_merges(self):
        run = self.stubbed(rollups=[RED, GREEN], replies=self.fixing())

        self.finish(run, "done")

        self.assert_in_order(
            self.walk(run), ("gate", "red"), ("red", "fix"), ("fix-unlock", "released"), ("ci-fix", "done"),
            ("ci-fixed", "committed"), ("ci-review", "pass"), ("gate", "green"), ("lock", "held"),
            ("merge-pr", "ok"))
        self.assertEqual((self.count(run, "ci-fix"), self.count(run, "ci-review")), (1, 1))
        fix = self.stored(self.attempt(run), "ci-fix")["commit"]
        self.assertEqual(run.pulls()[0]["headRefOid"], fix)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertEqual(run.lock_refs(), {})

    def test_a_second_red_poll_stops_checks_after_the_one_fix(self):
        run = self.stubbed(rollups=[RED, RED], replies=self.fixing())

        self.finish(run, "checks", "owner-decision")

        self.assertEqual(self.count(run, "ci-fix"), 1)
        self.assertEqual(self.walk(run)[-1], ("red", "checks"))
        self.assertEqual(run.lock_refs(), {})

    def test_a_rerun_answer_spends_the_one_fix_and_a_second_red_stops_checks(self):
        run = self.stubbed(rollups=[RED], replies={
            "ci-fix": RERAN, "stale": {"verdict": "real", "reran": [], "notes": "n"}})

        self.finish(run, "checks", "owner-decision")

        self.assert_in_order(self.walk(run), ("ci-fixed", "unchanged"), ("red", "stale"), ("stale", "real"),
                             ("red", "checks"))
        self.assertEqual(self.count(run, "ci-fix"), 1)

    def test_a_stale_answer_polls_once_more_without_counting_a_red_read(self):
        run = self.stubbed(rollups=[RED], replies={
            "ci-fix": RERAN, "stale": {"verdict": "stale", "reran": [7], "notes": "n"}})

        self.finish(run, "checks", "owner-decision")

        walk = self.walk(run)
        self.assert_in_order(walk, ("stale", "stale"), ("gate", "red"), ("red", "checks"))
        self.assertEqual(walk[walk.index(("stale", "stale")) + 1][0], "gate")
        self.assertEqual(self.count(run, "stale"), 1)

    def test_a_fix_with_no_test_recorded_stops_checks_fix_and_is_not_pushed(self):
        run = self.stubbed(rollups=[RED, GREEN], replies=self.fixing(
            **{"ci-fix": committing("fixture/fix.py", "FIXED = 1\n", tests=[])}))

        self.finish(run, "checks-fix", "owner-decision")

        self.assertIn(("ci-fixed", "untested"), self.walk(run))
        head = run.world.git(run.worktree_path, "rev-parse", "HEAD").strip()
        self.assertNotEqual(run.origin_tip(run.branch), head)
        self.assertEqual(self.count(run, "ci-review"), 0)


if __name__ == "__main__":
    unittest.main()
