"""Scenario tests for the land procedures' stops after a red check and the sync before the lock, each run as a whole
stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage of the
`land-attempt` steps it judges (`JUDGED`) from its own runs, and its runs take their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import FINDINGS, Landing
from tests.engine_procedure_copies import PROCEDURES, keeping_the_run
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED, Scenario
from tests.engine_stubbed_world import GREEN
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "merge-of", "red", "presync", "fix-unlock",
          "ci-fix", "ci-fixed", "ci-review")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


PRESYNCED = {"reply": {"status": "done", "notes": "n", "tests": ["checks/check_greet.py"]}, "merge": {}}


class RedCheckTest(Landing):
    def test_review_findings_on_the_fix_stop_checks_fix_review(self):
        run = self.stubbed(rollups=[RED, GREEN], replies=self.fixing(**{"ci-review": FINDINGS}))

        self.finish(run, "checks-fix-review", "owner-decision")

        self.assertIn(("ci-review", "findings"), self.walk(run))
        self.assertEqual(run.lock_refs(), {})

    def test_the_one_fix_per_delivery_holds_across_a_continue(self):
        run = self.stubbed(rollups=[RED, RED], replies=self.fixing())
        procedures = keeping_the_run(run.tmp)
        self.stopped(run, run.deliver(procedures), "checks", "owner-decision")
        first = self.attempt(run)

        self.stopped(run, run.deliver(procedures), "checks", "owner-decision")

        self.assertEqual(self.count(run, "ci-fix"), 1)
        second = [child for child in run.children(self.child(run, "land", last=True))
                  if child.name != first.name][-1]
        self.assertNotEqual(second, first)
        self.assertIn(("red", "checks"), run.transitions(second))

    def test_a_red_check_at_a_head_behind_its_base_is_synced_before_the_lock(self):
        run = self.stubbed(advance_main=1, rollups=[RED, GREEN], replies={"presync": PRESYNCED})

        self.finish(run, "done")

        walk = self.walk(run)
        self.assertIn(("red", "presync"), walk)
        self.assertLess(walk.index(("red", "presync")), min(
            i for i, (step, _) in enumerate(walk) if step == "lock"))
        self.assertEqual(self.count(run, "ci-fix"), 0)

    def test_a_third_presync_stops_sync_contention(self):
        run = self.stubbed(advance_main=3, rollups=[RED], replies={"presync": PRESYNCED})

        self.finish(run, "sync-contention", "retry")

        self.assertEqual(self.count(run, "presync"), 2)


if __name__ == "__main__":
    unittest.main()
