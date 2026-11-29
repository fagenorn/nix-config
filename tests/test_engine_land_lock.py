"""Scenario tests for the land procedures' merge refusals, each run as a whole stubbed `engine deliver` on the fixture
project (`tests/engine_stubbed_world.py`). The module checks the coverage of the `land-attempt` steps it judges
(`JUDGED`) from its own runs, and its runs take their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import SYNCED, Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "merge-state", "policy", "resync", "merge-of")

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

    def test_a_merge_refused_for_being_behind_is_resynced_and_merged(self):
        run = self.stubbed(merge_behind=1, replies={"resync": SYNCED})

        self.finish(run, "done")

        self.assert_in_order(self.walk(run), ("merge-pr", "failed"), ("merged", "open"),
                             ("merge-state", "behind"), ("resync", "done"), ("merge-pr", "ok"))

    def test_a_policy_refusal_is_polled_once_more_and_then_merges(self):
        run = self.stubbed(merge_policy=1)

        self.finish(run, "done")

        self.assert_in_order(self.walk(run), ("merge-state", "blocked"), ("policy", "green"),
                             ("merge-pr", "ok"))

    def test_a_second_policy_refusal_stops_merge(self):
        run = self.stubbed(merge_policy=2)

        self.finish(run, "merge", "owner-decision")

        walk = self.walk(run)
        self.assertEqual(walk.count(("policy", "green")), 1)
        self.assertEqual(walk.count(("merge-state", "blocked")), 2)
        self.assertEqual(run.lock_refs(), {})


if __name__ == "__main__":
    unittest.main()
