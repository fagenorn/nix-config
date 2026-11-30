"""Scenario tests for the slices of the shipped outline route: a slice reply that is not kept as built and an issue with
no acceptance criteria (the revision's branches, the prompts, the slices read from the approved record and the
implementer's facts are in `tests/test_outline_route_steps.py`). Each case runs the engine as a child process against a
built fixture project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`). The module's coverage
judges the steps of the outline procedures it judges (`JUDGED`)."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import OUTLINE
from tests.engine_outline_scenario import OutlineScenario, building
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline.start", "outline.plan-preflight", "outline.outline", "outline.outline-mapped",
          "outline.outline-proven", "outline.outline-read", "outline.design-review", "outline.design-graded",
          "outline.outline-note", "outline.build", "outline.verification", "outline.landing",
          "outline.closing", "outline-build.preflight", "outline-build.build-slices", "outline-build.implement",
          "outline-build.implemented", "outline-build.lite-group", "outline-build.lite-review",
          "outline-build.lite-independent", "outline-build.lite-tally", "outline-slice.slice", "outline-slice.build",
          "outline-slice.slice-built")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build", "outline-slice"), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class OutlineBuildTest(OutlineScenario):
    def test_a_slice_reply_without_its_criterion_is_built_again_when_continued_not_kept_as_built(self):
        bare = {"reply": dict(IMPLEMENTED["reply"], acceptance=[]), "commit": IMPLEMENTED["commit"]}
        run = self.outlined({"build#1": bare, "build#2": building("fixture/two.txt", "TWO\n")})
        self.finish(run, "task", "owner-decision")

        self.finish(run, "done")

        self.assertEqual(len(self.launched(run, "build")), 2)

    def test_an_issue_with_no_acceptance_criteria_builds_with_an_empty_acceptance_through_review_and_landing(self):
        body = "Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n"
        free = dict(OUTLINE, criteria=[])
        implemented = {"reply": dict(IMPLEMENTED["reply"], acceptance=[]), "commit": IMPLEMENTED["commit"]}
        run = self.outlined({"outline": free, "build": implemented}, body=body)

        self.finish(run, "hold", "owner-decision")  # the close-out then holds the issue: it has nothing to close on

        edges = run.transitions(self.named(run, "outline-build")[0])
        for edge in (("implemented", "lite"), ("lite-tally", "clean")):
            self.assertIn(edge, edges)
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])


if __name__ == "__main__":
    unittest.main()
