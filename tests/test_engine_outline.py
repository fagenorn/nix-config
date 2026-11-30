"""Scenario tests for the shipped outline route: `engine deliver --plan outline` on the fixture project, its walk and
the review half of the build (the revision's branches and the prompts are in `tests/test_outline_route_steps.py` and
`tests/test_outline_prompts.py`). Each case runs the engine as a child process against a built fixture
project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`). The module's coverage judges the steps
of the three outline procedures it judges (`JUDGED`); the build, slices and refusal modules judge the rest."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import ROOT_ORDER, OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, Scenario, committing, full_findings, lite_findings, model_of
from tests.engine_stubbed_world import CLEAN_LITE, IMPLEMENTED, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline.start", "outline.plan-preflight", "outline.outline", "outline.outline-mapped",
          "outline.outline-proven", "outline.outline-read", "outline.design-review", "outline.design-graded",
          "outline.outline-note", "outline.build", "outline.verification", "outline.landing",
          "outline.closing", "outline-build.preflight", "outline-build.build-slices", "outline-build.implement",
          "outline-build.implemented", "outline-build.lite-group", "outline-build.lite-review",
          "outline-build.lite-independent", "outline-build.full-group", "outline-build.full-review",
          "outline-build.full-independent", "outline-build.lite-tally", "outline-build.escalated",
          "outline-build.escalated-tally", "outline-build.full-tally", "outline-build.lite-fix",
          "outline-build.escalated-fix", "outline-build.full-fix", "outline-build.lite-fixed",
          "outline-build.escalated-fixed", "outline-build.full-fixed", "outline-build.lite-rereview",
          "outline-build.escalated-rereview", "outline-build.full-rereview", "outline-build.lite-settled",
          "outline-build.escalated-settled", "outline-build.full-settled", "outline-slice.slice",
          "outline-slice.build", "outline-slice.slice-built")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build", "outline-slice"), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class OutlineWalkTest(OutlineScenario):
    def test_plan_outline_walks_outline_graders_design_review_build_review_verify_and_landing_to_done(self):
        run = self.outlined(reads=True)

        line = self.finish(run, "done")

        self.assertEqual(line["end"], "done")
        root = run.runs()[0]
        entered = self.entered(run, root)
        self.assertEqual([step for step in entered if step in ROOT_ORDER], ROOT_ORDER)
        transitions = run.transitions(root)
        graded = [transitions.index(edge) for edge in (("outline-mapped", "mapped"), ("outline-proven", "proven"))]
        self.assertEqual(graded, sorted(graded))
        self.assertLess(graded[1], transitions.index(("design-review", "pass")))
        build = self.named(run, "outline-build")
        self.assertEqual(len(build), 1)
        self.assertEqual(self.entered(run, build[0])[:3], ["preflight", "build-slices", "implement"])
        self.assertIn(("implemented", "lite"), run.transitions(build[0]))
        self.assertEqual(len(self.named(run, "outline-slice")), 1)
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])
        review = self.launched(run, "design-review")
        self.assertEqual(len(review), 1)
        self.assertEqual(model_of(review[0]), "sonnet")
        argv = review[0]["argv"]
        self.assertIn("**Design review**", Path(argv[argv.index("--append-system-prompt-file") + 1]).read_text("utf-8"))


class OutlineReviewHalfTest(OutlineScenario):
    def edges(self, run: StubbedRun) -> list[tuple[str, str]]:
        return run.transitions(self.named(run, "outline-build")[0])

    def test_lite_findings_are_fixed_once_and_land_after_a_clean_rereview(self):
        run = self.outlined({"lite-review": lite_findings(), "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
                             "lite-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        for edge in (("lite-tally", "findings"), ("lite-fixed", "done"), ("lite-settled", "clean")):
            self.assertIn(edge, self.edges(run))

    def test_findings_of_the_full_review_of_a_sensitive_change_are_fixed_once_and_land_after_a_clean_rereview(self):
        sensitive = dict(IMPLEMENTED, reply=dict(IMPLEMENTED["reply"], sensitive=True))
        run = self.outlined({"build": sensitive, "full-review": full_findings(),
                             "full-fix": committing("fixture/second.py", "SECOND = 2\n"),
                             "full-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        for edge in (("implemented", "full"), ("full-tally", "findings"), ("full-fixed", "done"),
                     ("full-settled", "clean")):
            self.assertIn(edge, self.edges(run))

    def test_findings_of_the_escalated_review_are_fixed_once_and_land_after_a_clean_rereview(self):
        run = self.outlined({"lite-review": dict(CLEAN_LITE, escalate=True), "escalated": full_findings(),
                             "escalated-fix": committing("fixture/second.py", "SECOND = 2\n"),
                             "escalated-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        for edge in (("lite-tally", "escalate"), ("escalated-tally", "findings"), ("escalated-fixed", "done"),
                     ("escalated-settled", "clean")):
            self.assertIn(edge, self.edges(run))


if __name__ == "__main__":
    unittest.main()
