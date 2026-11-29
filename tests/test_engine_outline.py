"""Scenario tests for the shipped outline route: `engine deliver --plan outline` on the fixture project, its walk, the
carries rule and the review half of the build. Each case runs the engine as a child process against a built fixture
project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`). The module's coverage judges the steps
of the three outline procedures it judges (`JUDGED`); the build, slices and refusal modules judge the rest."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import CARRIES, CARRIES_FINDINGS, DESIGN_PASS, STATED, UNSTATED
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
          "outline.outline-revise", "outline.revise-mapped", "outline.revise-proven", "outline.outline-reread",
          "outline.design-rereview", "outline.design-regraded", "outline.outline-note",
          "outline.outline-revised-note", "outline.build", "outline.verification", "outline.landing",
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


class OutlineCarriesTest(OutlineScenario):
    def test_the_outline_and_design_review_prompts_name_carries_and_the_rubric_question(self):
        outline = " ".join((PROCEDURES / "outline.md").read_text("utf-8").split())
        review = " ".join((PROCEDURES / "design-review.md").read_text("utf-8").split())

        self.assertIn("carries (what the slice stores or carries between runs, fix rounds or continues", outline)
        self.assertIn("empty string when it carries nothing", outline)
        rereview = " ".join((PROCEDURES / "design-rereview.md").read_text("utf-8").split())
        rule = ("a slice whose change persists state between runs or rounds but whose `carries` is empty, "
                "or whose `carries` names no invalidation")

        self.assertIn("carries (what the slice stores or carries between runs, fix rounds or continues", outline)
        self.assertIn("and how it is invalidated", outline)
        self.assertIn("empty string when it carries nothing", outline)
        self.assertIn(rule, review)
        self.assertIn(rule, rereview)

    def test_a_design_review_flagging_a_slice_that_persists_state_with_empty_carries_sends_the_outline_to_its_revise(self):
        run = self.outlined({"outline": UNSTATED, "design-review": CARRIES_FINDINGS, "outline-revise": STATED,
                             "design-rereview": DESIGN_PASS})

        self.finish(run, "done")

        (review,), (revise,), (rereview,) = (self.launched(run, key)
                                             for key in ("design-review", "outline-revise", "design-rereview"))
        self.assertIn("- Carries: (empty)", review["prompt"])
        self.assertIn("slice 1 carries state but states none", revise["prompt"])
        self.assertIn(f"- Carries: {CARRIES}", rereview["prompt"])
        edges = run.transitions(run.runs()[0])
        self.assertIn(("design-review", "findings"), edges)
        self.assertIn(("outline-revised-note", "posted"), edges)
        self.assertEqual(len(self.launched(run, "build")), 1)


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
