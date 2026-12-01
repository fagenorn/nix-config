"""A slice cut at its bound gets one more session; a slice cut twice ends the run at the named stop `split-slice`.

The case runs `engine deliver --plan outline` over the stubbed world (`tests/engine_stubbed_world.py`) with a stand-in
implementer that ends at its bound (`max-budget`) every time, and reads the run directories and the launcher's log.
"""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
JUDGED = ("outline.build", "outline-build.preflight", "outline-build.lanes", "outline-build.build-slices",
          "outline-slice.slice", "outline-slice.build")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build", "outline-slice"), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class SliceSplitTest(OutlineScenario):
    def test_a_slice_cut_twice_stops_at_split_slice_with_no_third_session(self):
        run = self.outlined({"build": {"reply": IMPLEMENTED["reply"], "result": "max-budget"}}, reads=True)

        self.finish(run, "split-slice", "owner-decision")

        slice_run = self.named(run, "outline-slice")[0]
        self.assertEqual(len(self.launched(run, "build")), 2)
        self.assertEqual(self.sessions(run, slice_run, "build"), 2)
        self.assertEqual([step for step, outcome in run.transitions(slice_run) if outcome == "out-of-bounds"],
                         ["build", "build"])


if __name__ == "__main__":
    unittest.main()
