"""Stubbed engine run of a landing whose `main` moved under the pull request with branch protection's up-to-date rule
on: the landing syncs, waits and records the forced wait with its minutes.

Split from tests/test_engine_land_moved_main_on_dotnet.py so that each module records at most 180 s (issue 2124). The module runs
no coverage scope of its own and takes its fixtures from its own `FIXTURES`.
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_moved_support import MovedMain
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine and the fake forge as child processes

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class ForcedWaitTest(MovedMain):
    def test_with_strict_on_an_unrelated_move_syncs_waits_and_records_the_forced_wait_with_its_minutes(self):
        run = self.forced()

        self.finish(run, "done")

        attempt = self.attempt(run)
        walk = run.transitions(attempt)
        self.assertIn(("fresh", "forced"), walk)
        self.assertLess(walk.index(("fresh", "forced")), walk.index(("lock-sync", "done")))
        self.assertIn(("gate", "green"), walk[walk.index(("lock-sync", "done")):])
        self.assertEqual(len(self.rollup_heads(run)), 2)
        since = self.stamped(run, attempt, "fresh", "forced")[0]
        until = [at for at in self.stamped(run, attempt, "gate", "green") if at > since][0]
        minutes = round((datetime.fromisoformat(until) - datetime.fromisoformat(since)).total_seconds() / 60, 1)
        waited = self.stored(self.child(run, "land"), "waited")
        self.assertEqual(waited["verdict"], "forced")
        self.assertEqual(waited["waits"], [{"rule": "required_status_checks.strict", "minutes": minutes,
                                            "since": since, "until": until}])
        self.assertIn("required_status_checks.strict", waited["report"])


if __name__ == "__main__":
    unittest.main()
