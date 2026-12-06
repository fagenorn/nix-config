"""Stubbed engine runs of a landing whose `main` moved under the pull request: the run report names the forced wait and the
merge queue, and a landing with no forced wait names neither.

Split from tests/test_engine_land_moved_main_on_dotnet.py so that each module records at most 180 s (issue 2124). The module runs
no coverage scope of its own and takes its fixtures from its own `FIXTURES`.
"""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_moved_support import UNRELATED, MovedMain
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


class ForcedWaitReportTest(MovedMain):
    def test_the_run_report_names_the_forced_wait_and_the_merge_queue(self):
        forced = self.forced()
        free = self.moved(UNRELATED)

        line = self.finish(forced, "done")
        report = self.stored(self.child(forced, "land"), "waited")["report"]
        plain = self.finish(free, "done")

        self.assertIn(report, line["detail"])
        for part in ("required_status_checks.strict", "minutes", "merge queue"):
            self.assertIn(part, line["detail"])
        self.assertNotIn("merge queue", plain["detail"])
        # the stack sync before the verification and the landing gate are two command visits of a run that is not stacked
        self.assertEqual(plain["detail"], "The deliver procedure reached done after 3 step visits. "
                                          "This landing waited 0.0 minutes for checks and 0.0 minutes for the land lock.")


if __name__ == "__main__":
    unittest.main()
