"""Scenario test of the land procedures' merge stop, run as a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`). The branches of the merge refusals (a resync, a policy poll, a second policy refusal)
are in-process step tests in `tests/test_land_attempt_lock_steps.py`. The module checks the coverage of the
`land-attempt` steps it judges (`JUDGED`) from its own run, and its run takes its fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import SYNCED, Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the run builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "merge-state", "resync", "merge-of")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class MergeRefusalTest(Landing):
    def test_three_merge_refusals_for_being_behind_stop_merge(self):
        run = self.stubbed(merge_behind=3, replies={"resync": SYNCED})

        self.finish(run, "merge", "owner-decision")

        walk = self.walk(run)
        self.assertEqual(walk.count(("merge-state", "behind")), 3)
        self.assertEqual(self.count(run, "resync"), 2)
        self.assertEqual(run.transitions(self.land_run(run))[-1], ("release", "merge"))
        self.assertEqual(run.lock_refs(), {})
        self.assertEqual([p["state"] for p in run.pulls()], ["OPEN"])


if __name__ == "__main__":
    unittest.main()
