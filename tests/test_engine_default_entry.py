"""Scenario tests for the default entry of `engine deliver`: with no `--plan` the lane step sends a small issue to the
small route (`direct`) and a planned issue to the outline route, and `--plan blueprint` and `--plan outline` each run
their own route. Each case runs the engine as a child process against a built fixture project, a fake tracker and a
stubbed launcher (`tests/engine_stubbed_world.py`) and reads the steps the run's ledger entered."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import OutlineScenario, procedure_of
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline.lane", "outline.route", "outline.direct-lane")
STEPS = StepCoverage(PROCEDURES, ("outline",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class DefaultEntryTest(OutlineScenario):
    def entered_root(self, run: StubbedRun) -> list[str]:
        return self.entered(run, run.runs()[0])

    def test_with_no_plan_a_small_issue_runs_the_small_route(self):
        run = self.stubbed()

        done = run.deliver(plan=None)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        entered = self.entered_root(run)
        self.assertEqual(procedure_of(run.runs()[0]), "outline")
        self.assertIn("direct-lane", entered)
        for step in ("plan-preflight", "plan", "outline", "build"):
            self.assertNotIn(step, entered)
        self.assertEqual(len(self.named(run, "direct")), 1)
        self.assertEqual(self.named(run, "outline-build"), [])

    def test_with_no_plan_a_planned_issue_runs_the_outline_route(self):
        run = self.outlined(reads=True)

        done = run.deliver(plan=None)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        entered = self.entered_root(run)
        self.assertEqual(procedure_of(run.runs()[0]), "outline")
        for step in ("outline", "design-review", "build"):
            self.assertIn(step, entered)
        for step in ("plan", "direct-lane"):
            self.assertNotIn(step, entered)
        self.assertEqual(len(self.named(run, "outline-build")), 1)
        self.assertEqual(self.named(run, "direct"), [])

    def test_plan_blueprint_runs_the_blueprint_route(self):
        run = self.outlined(REFUSED_REPLIES)

        self.stopped(run, run.deliver(plan="blueprint"), "plan-refused", "owner-decision")

        entered = self.entered_root(run)
        self.assertEqual(procedure_of(run.runs()[0]), "deliver")
        self.assertIn("plan", entered)
        self.assertNotIn("outline", entered)

    def test_plan_outline_runs_the_outline_route(self):
        run = self.outlined(reads=True)

        self.finish(run, "done")

        entered = self.entered_root(run)
        self.assertEqual(procedure_of(run.runs()[0]), "outline")
        self.assertIn("outline", entered)
        self.assertNotIn("plan", entered)


if __name__ == "__main__":
    unittest.main()
