"""Scenario test of the shipped outline route: the one whole stubbed delivery, `engine deliver --plan outline` on the
fixture project, walked from the outline entry through the graders, the design review, the build, its review, the
verification and the landing to done. The walk also asserts what `tests/test_engine_default_entry_on_dotnet.py` once did: the root
run's procedure is `outline` and no plan step is entered. The route's branches are tested in process, not by whole
deliveries: the revision, the build's review half and the slices' builds in `tests/test_engine_outline_route_steps.py`,
the prompts in `tests/test_outline_prompts.py` and `tests/test_engine_outline_route_steps.py`. The case runs the engine as a child
process against a built fixture project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`). The
module's coverage judges exactly the steps the walk visits (`JUDGED`); the build, refusal and in-process modules judge
the rest."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import ROOT_ORDER, OutlineScenario, procedure_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario, model_of
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline.start", "outline.plan-preflight", "outline.outline", "outline.outline-mapped",
          "outline.outline-proven", "outline.outline-tested", "outline.outline-read", "outline.design-review", "outline.design-graded",
          "outline.outline-note", "outline.build", "outline.verification", "outline.landing", "outline.closing",
          "outline-build.preflight", "outline-build.build-slices", "outline-build.implement",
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


class OutlineWalkTest(OutlineScenario):
    def test_plan_outline_walks_outline_graders_design_review_build_review_verify_and_landing_to_done(self):
        run = self.outlined(reads=True)

        line = self.finish(run, "done")

        self.assertEqual(line["end"], "done")
        root = run.runs()[0]
        entered = self.entered(run, root)
        self.assertEqual(procedure_of(root), "outline")
        self.assertEqual([step for step in entered if step in ROOT_ORDER], ROOT_ORDER)
        self.assertNotIn("plan", entered)
        note = [(e["event"], e["step"]) for e in run.events(root)
                if e["event"] in ("keep_alive_ran", "step_entered") and e["step"] == "outline-note"]
        self.assertEqual(note, [("keep_alive_ran", "outline-note"), ("step_entered", "outline-note")])
        transitions = run.transitions(root)
        graded = [transitions.index(edge) for edge in (("outline-mapped", "mapped"), ("outline-proven", "proven"))]
        self.assertEqual(graded, sorted(graded))
        self.assertLess(graded[1], transitions.index(("design-review", "pass")))
        build = self.named(run, "outline-build")
        self.assertEqual(len(build), 1)
        entered = self.entered(run, build[0])
        self.assertEqual(entered[:4], ["preflight", "answer-located", "lanes", "build-slices"])
        self.assertNotIn("answer-apply", entered)
        built = run.transitions(build[0])
        self.assertEqual(built[:4], [("preflight", "clear"), ("answer-located", "placed"), ("answer-pending", "stop"),
                                     ("lanes", "one")])
        self.assertNotIn("answer-apply", [step for step, _ in built])
        self.assertIn(("implemented", "lite"), built)
        self.assertEqual(len(self.named(run, "outline-slice")), 1)
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])
        review = self.launched(run, "design-review")
        self.assertEqual(len(review), 1)
        self.assertEqual(model_of(review[0]), "sonnet")
        argv = review[0]["argv"]
        self.assertIn("**Design review**", Path(argv[argv.index("--append-system-prompt-file") + 1]).read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
