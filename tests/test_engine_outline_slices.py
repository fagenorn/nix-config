"""Scenario tests for the slices and the revision of the shipped outline route: a slice reply that is not kept as built,
the slices read from the approved record and the one revision of the outline. Each case runs the engine as a child
process against a built fixture project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`). The
module's coverage judges the steps of the outline procedures it judges (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import (DESIGN_FINDINGS, DESIGN_PASS, OUTLINE, SLICE_ONE, SLICE_TWO, TWO_SLICES,
                                           UNPROVEN, with_reads)
from tests.engine_outline_scenario import OutlineScenario, building
from tests.engine_plan_fixtures import NOHUP_PLAN_TEXT
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import APPLIES, IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline.start", "outline.plan-preflight", "outline.outline", "outline.outline-mapped",
          "outline.outline-proven", "outline.outline-fix", "outline.fix-mapped", "outline.fix-proven",
          "outline.outline-read", "outline.design-review", "outline.design-graded", "outline.outline-revise",
          "outline.revise-mapped", "outline.revise-proven", "outline.outline-reread", "outline.design-rereview",
          "outline.design-regraded", "outline.outline-note", "outline.outline-revised-note", "outline.build",
          "outline.verification", "outline.landing", "outline.closing", "outline-build.preflight",
          "outline-build.build-slices", "outline-build.implement", "outline-build.implemented",
          "outline-build.lite-group", "outline-build.lite-review", "outline-build.lite-independent",
          "outline-build.lite-tally", "outline-slice.slice", "outline-slice.build", "outline-slice.slice-built")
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

    def test_the_slices_come_from_the_approved_record_not_the_worktree(self):
        altered = dict(TWO_SLICES, slices=[SLICE_ONE, dict(SLICE_TWO, change="ALTERED")])
        run = self.two_slices()
        run.answer("outline", with_reads(TWO_SLICES, run.worktree_path) | {
            "leave": {"path": ".superpowers/plans/issue-41/plan.md", "text": "slice 2 says ALTERED\n"}})
        run.answer("build#1", dict(building("fixture/one.txt", "ONE\n"), leave={
            "path": ".superpowers/plans/issue-41/outline.json", "text": json.dumps(altered)}))

        run.deliver(plan="outline")

        builds = self.launched(run, "build")
        self.assertEqual(len(builds), 2)
        self.assertIn("SECOND SLICE CHANGE", builds[1]["prompt"])
        self.assertNotIn("ALTERED", builds[1]["prompt"])

    def test_an_outline_and_setup_facts_naming_nohup_reach_the_implementer(self):
        run = self.outlined({"outline": dict(OUTLINE, approach=NOHUP_PLAN_TEXT),
                             "applies": dict(APPLIES, details="the doc says never start a run with nohup")})

        self.finish(run, "done")

        self.assertIn(NOHUP_PLAN_TEXT, self.launched(run, "build")[0]["prompt"])
        root = run.runs()[0]
        outcomes = [outcome for directory in (root, *self.descendants(run, root))
                    for _, outcome in run.transitions(directory)]
        self.assertNotIn("refused", outcomes)


class OutlineRevisionTest(OutlineScenario):
    REVISED = {"outline": UNPROVEN, "outline-fix": OUTLINE, "design-review": DESIGN_FINDINGS,
               "outline-revise": OUTLINE, "design-rereview": DESIGN_FINDINGS}

    def test_one_revision_with_findings_again_ends_at_plan_refused(self):
        run = self.outlined(self.REVISED)

        self.finish(run, "plan-refused", "owner-decision")

        self.assertEqual(len(self.launched(run, "design-review")), 1)
        self.assertEqual(len(self.launched(run, "design-rereview")), 1)
        self.assertEqual(self.launched(run, "build"), [])

    def test_a_revision_the_rereview_passes_is_posted_and_built(self):
        run = self.outlined({**self.REVISED, "design-rereview": DESIGN_PASS})

        self.finish(run, "done")

        self.assertIn(("outline-revised-note", "posted"), run.transitions(run.runs()[0]))
        self.assertEqual(len(self.launched(run, "build")), 1)

    def test_both_design_reviews_are_given_the_issue_checkout_and_the_rereview_the_reviewed_outline_too(self):
        run = self.outlined({"outline": dict(OUTLINE, approach="FIRST APPROACH"), "design-review": DESIGN_FINDINGS,
                             "outline-revise": dict(OUTLINE, approach="REVISED APPROACH"),
                             "design-rereview": DESIGN_PASS})

        self.finish(run, "done")

        (review,), (rereview,) = (self.launched(run, key) for key in ("design-review", "design-rereview"))
        for prompt in (review["prompt"], rereview["prompt"]):
            self.assertIn(f"Worktree: {run.worktree_path}", prompt)
        self.assertIn("FIRST APPROACH", rereview["prompt"])
        self.assertIn("REVISED APPROACH", rereview["prompt"])
        self.assertIn("FIRST APPROACH", review["prompt"])
        self.assertNotIn("REVISED APPROACH", review["prompt"])

    def test_the_claim_is_renewed_before_the_outline_note_is_published(self):
        run = self.outlined()

        self.finish(run, "done")

        events = [(e["event"], e["step"]) for e in run.events(run.runs()[0])
                  if e["event"] in ("keep_alive_ran", "step_entered") and e["step"] == "outline-note"]
        self.assertEqual(events, [("keep_alive_ran", "outline-note"), ("step_entered", "outline-note")])


if __name__ == "__main__":
    unittest.main()
