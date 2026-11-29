"""Scenario tests for the stops of the landing of the shipped `deliver` procedure, each run as a whole stubbed `engine
deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage of the `land` steps it
judges (`JUDGED`)."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED, Landing, Scenario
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


JUDGED = ("attempt", "release")
STEPS = StepCoverage(PROCEDURES, ("land",), only=JUDGED)

UNNAMED = [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}]


class LandStopTest(Landing):
    def test_a_head_that_moves_after_the_check_poll_stops_head_moved_and_merges_nothing(self):
        run = self.stubbed( forge_events=("move-head",))

        self.finish(run, "head-moved", "owner-decision")

        transitions = self.land_transitions(run)
        for edge in (("gate", "green"), ("lock", "no-pull"), ("head", "head-moved")):
            self.assertIn(edge, transitions)
        self.assertIn(("release", "head-moved"), self.release_transitions(run))
        self.assertEqual(run.lock_refs(), {})
        self.assertEqual([p["state"] for p in run.pulls()], ["OPEN"])
        self.assertFalse({"recheck", "merge-pr"} & self.entered(run))

    def test_a_red_required_check_with_no_fix_answer_stops_checks_fix_with_the_lock_free(self):
        run = self.stubbed( rollup=RED)

        self.finish(run, "checks-fix", "owner-decision")

        self.assertIn(("gate", "red"), self.land_transitions(run))
        self.assertIn(("red", "fix"), self.land_transitions(run))
        self.assertIn(("release", "checks-fix"), self.release_transitions(run))
        self.assertEqual(run.lock_refs(), {})
        self.assertEqual([p["state"] for p in run.pulls()], ["OPEN"])

    def test_a_lock_taken_by_another_pull_request_stops_land_contended(self):
        run = self.stubbed(forge_events=("steal-lock",))

        self.finish(run, "land-contended", "retry")

        transitions = self.land_transitions(run)
        self.assertIn(("lock", "contended"), transitions)
        self.assertIn(("lock-wait", "again"), transitions)
        self.assertEqual([o for s, o in transitions if s == "lock-wait"][-1], "spent")
        self.assertIn(("release", "land-contended"), self.release_transitions(run))
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        self.assertNotIn("merge-pr", self.entered(run))
        self.assertEqual(run.lock_refs(), {"refs/agent-locks/land/main": run.stolen_sha})

    def test_a_failed_release_stops_unreleased_lock(self):
        run = self.stubbed(lock_release_fails=True)

        self.finish(run, "unreleased-lock", "owner-decision")

        self.assertIn(("release", "unreleased"), self.release_transitions(run))
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertEqual(run.lock_refs(), {"refs/agent-locks/land/main": self.prepared_head(run)})

    def test_an_unreadable_rollup_stops_land_with_the_lock_released(self):
        run = self.stubbed(rollup=UNNAMED)

        self.finish(run, "land", "owner-decision")

        self.assertIn(("gate", "error"), self.land_transitions(run))
        self.assertIn(("release", "land"), self.release_transitions(run))
        self.assertEqual(run.lock_refs(), {})


if __name__ == "__main__":
    unittest.main()
