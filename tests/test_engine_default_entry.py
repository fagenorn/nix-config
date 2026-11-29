"""Scenario tests for the default entry of `engine deliver`: with no `--plan` the lane step sends a small issue to the
small route (`direct`) and a planned issue to the outline route, and `--plan blueprint` and `--plan outline` each run
their own route. Each case runs the engine as a child process against a built fixture project, a fake tracker and a
stubbed launcher (`tests/engine_stubbed_world.py`) and reads the steps the run's ledger entered."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import OutlineScenario, procedure_document, procedure_of
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, SHA, Scenario
from tests.engine_stubbed_world import DEFAULT_BODY, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("default.start", "default.issue", "default.lane", "default.plan-preflight", "default.outline",
          "default.outline-mapped", "default.outline-proven", "default.outline-read", "default.design-review",
          "default.design-graded", "default.outline-note", "default.route", "default.direct-lane", "default.build",
          "default.verification", "default.look-gate", "default.looking", "default.landing", "default.closing")
STEPS = StepCoverage(PROCEDURES, ("default",), only=JUDGED)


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
        self.assertEqual(procedure_of(run.runs()[0]), "default")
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
        self.assertEqual(procedure_of(run.runs()[0]), "default")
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

    def test_plan_outline_plans_a_small_issue_too(self):
        run = self.outlined(body=DEFAULT_BODY, reads=True)

        self.finish(run, "done")

        entered = self.entered_root(run)
        self.assertEqual(procedure_of(run.runs()[0]), "outline")
        for step in ("outline", "design-review", "build"):
            self.assertIn(step, entered)
        self.assertNotIn("direct-lane", entered)
        self.assertEqual(self.named(run, "direct"), [])

    def test_a_rerun_after_an_ineligible_stop_grades_the_lane_again_on_what_the_repository_says_now(self):
        refused = {"status": "blocked", "start_head": SHA, "commit": SHA, "notes": "n", "acceptance": [],
                   "sensitive": False, "ineligible": True, "tests": []}
        run = self.outlined(body=DEFAULT_BODY, replies={"implement": refused}, reads=True)
        self.stopped(run, run.deliver(plan=None), "ineligible", "owner-decision")
        (run.fixture.root / ".github/lane-paths.json").unlink()  # no declared lane paths: every issue goes standard

        run.deliver(plan=None)  # its end is the close-out of a checkout the unlink left dirty: only the route is judged

        entered = self.entered_root(run)
        again = entered[entered.index("issue", entered.index("direct-lane")):]
        self.assertEqual(again[:3], ["issue", "plan-preflight", "outline"])  # a decide step is not an entered step
        self.assertNotIn("direct-lane", again)

    def test_with_no_plan_a_marked_issue_stops_at_awaiting_look_with_the_pull_request_open(self):
        run = self.outlined(body=LOOK_BODY)

        self.stopped(run, run.deliver(plan=None), "awaiting-look", "owner-look")

        root = run.runs()[0]
        self.assertIn(("look-gate", "marked"), run.transitions(root))
        self.assertEqual(self.entered(run, root)[-1], "looking")
        self.assertEqual([pull["state"] for pull in run.pulls()], ["OPEN"])


class DefaultShapeTest(unittest.TestCase):
    def test_the_default_entry_judges_the_lane_and_retries_an_unreadable_issue_and_outline_plans_every_issue(self):
        default = procedure_document("default")
        step = {item["id"]: item for item in default["steps"]}
        self.assertEqual(step["issue"]["on"], {"read": "lane", "error": "no-lane", "refused": "no-lane"})
        self.assertEqual(default["stops"]["no-lane"], {"need": "retry", "reenter": "issue"})
        self.assertEqual(step["lane"]["on"], {"direct": "route", "standard": "plan-preflight"})
        self.assertEqual(step["route"]["on"], {"direct": "direct-lane", "standard": "build"})
        # an ineligible stop reads the issue again, so a rerun grades the lane on what the issue and the repository say now
        self.assertEqual(default["stops"]["ineligible"], {"need": "owner-decision", "reenter": "issue"})
        outline = procedure_document("outline")
        self.assertEqual({item["id"]: item for item in outline["steps"]}["issue"]["on"]["read"], "plan-preflight")
        self.assertNotIn("lane", [item["id"] for item in outline["steps"]])


if __name__ == "__main__":
    unittest.main()
