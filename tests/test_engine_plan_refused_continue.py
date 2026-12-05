"""A run stopped `plan-refused` and continued enters its route's revise step with the open findings (issue 2059).

Each case runs `engine deliver` as a child process against a built fixture project, a fake tracker and a stubbed launcher
(`tests/engine_stubbed_world.py`): the first call stops `plan-refused`, the second continues it with `--answer`.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from agent_tools.delivery import issue_setup
from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import DESIGN_FINDINGS, FINDING, OUTLINE, UNMAPPED
from tests.engine_outline_scenario import STANDARD, OutlineScenario
from tests.engine_plan_fixtures import PLAN_FINDING, REFUSED_REPLIES, REVISED_ENTRY, UNTESTED_PLAN_ENTRY
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())
ANSWER = "Keep the greeting text as it is: only fix the test the finding names."
FIRST = "FIRST REVISION OF THE OUTLINE"
SECOND = "SECOND REVISION OF THE OUTLINE"
REFUSED = "REVISION REFUSED AT ITS MAPPING"
REVISE = {"blueprint": "plan-revise", "outline": "outline-revise", "default": "outline-revise"}
SKIPPED = ("plan-preflight", "plan", "outline", "outline-fix")


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class PlanRefusedContinueTest(OutlineScenario):
    def answered(self, run: StubbedRun, plan: str | None) -> list[str]:
        """Continue the stopped run with `ANSWER`: the steps entered after its `run_continued`, in order."""
        file = Path(run.tmp) / "answer.txt"
        file.write_text(ANSWER, encoding="utf-8")
        done = run.deliver(plan=plan, answer=file)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        events = run.events(run.runs()[0])
        continued = next(i for i, e in enumerate(events) if e["event"] == "run_continued")
        self.assertEqual(events[continued]["answer"], ANSWER)
        after = [e["event"] for e in events[continued + 1:] if e["event"] in ("keep_alive_ran", "step_entered")]
        self.assertEqual(after[:1], ["keep_alive_ran"], after)  # the claim's `stopped` mark is cleared before any step
        return [e["step"] for e in events[continued + 1:] if e["event"] == "step_entered"]

    def revisions(self, run: StubbedRun, step: str) -> list[str]:
        return [launch["prompt"] for launch in run.launches() if launch["key"] == step]

    def check_entered(self, entered: list[str], route: str) -> None:
        self.assertEqual(entered[:2], ["open-findings", REVISE[route]], entered)
        for step in SKIPPED:
            self.assertNotIn(step, entered)

    def test_a_plan_refused_run_continued_with_an_answer_enters_its_routes_revise_step_with_the_open_findings(self):
        blueprint = self.stubbed(body=STANDARD, replies={**REFUSED_REPLIES, "plan-revise#2": REVISED_ENTRY})
        self.stopped(blueprint, blueprint.deliver(plan="blueprint"), "plan-refused", "owner-decision")

        self.check_entered(self.answered(blueprint, "blueprint"), "blueprint")

        prompt = self.revisions(blueprint, "plan-revise")[1]
        self.assertIn(PLAN_FINDING["failing_input"], prompt)
        self.assertIn(ANSWER, prompt)
        self.assertEqual(len(self.launched(blueprint, "plan")), 1)

        replies = {"outline": OUTLINE, "design-review": DESIGN_FINDINGS, "design-rereview": DESIGN_FINDINGS,
                   "outline-revise#1": dict(OUTLINE, approach=FIRST), "outline-revise#2": dict(OUTLINE, approach=SECOND)}
        for route, plan in (("outline", "outline"), ("default", None)):
            run = self.outlined(replies)
            self.stopped(run, run.deliver(plan=plan), "plan-refused", "owner-decision")

            self.check_entered(self.answered(run, plan), route)

            prompt = self.revisions(run, "outline-revise")[1]
            self.assertIn(FINDING["failing_input"], prompt)
            self.assertIn(ANSWER, prompt)
            self.assertIn(FIRST, prompt)  # the latest outline, the one the last review read
            self.assertNotIn(SECOND, prompt)
            self.assertEqual(len(self.launched(run, "outline")), 1)

    def test_a_blueprint_refused_before_any_review_is_revised_from_one_finding_naming_the_task_and_the_field(self):
        blueprint = self.stubbed(body=STANDARD, replies={**REFUSED_REPLIES, "plan": UNTESTED_PLAN_ENTRY,
                                                         "plan-revise": REVISED_ENTRY})
        self.stopped(blueprint, blueprint.deliver(plan="blueprint"), "plan-refused", "owner-decision")
        self.assertEqual(self.launched(blueprint, "plan-review"), [])

        self.check_entered(self.answered(blueprint, "blueprint"), "blueprint")

        (prompt,) = self.revisions(blueprint, "plan-revise")
        self.assertIn("task 1 lacks decided_in", prompt)
        self.assertIn(issue_setup.NO_PLAN_REVIEW, prompt)
        (rereview,) = self.revisions(blueprint, "plan-rereview")
        self.assertIn(issue_setup.NO_PLAN_REVIEW, rereview)

    def test_an_outline_refused_at_its_mapping_with_no_review_is_revised_from_one_finding_naming_the_refusal(self):
        run = self.outlined({"outline": UNMAPPED, "outline-fix": UNMAPPED, "outline-revise": dict(OUTLINE, approach=FIRST),
                             "design-rereview": DESIGN_FINDINGS})
        self.stopped(run, run.deliver(plan="outline"), "plan-refused", "owner-decision")
        self.assertEqual(self.launched(run, "design-review"), [])

        self.check_entered(self.answered(run, "outline"), "outline")

        (prompt,) = self.revisions(run, "outline-revise")
        self.assertIn("refused", prompt)
        self.assertIn(ANSWER, prompt)
        self.assertIn(UNMAPPED["approach"], prompt)
        self.assertIn(issue_setup.NO_DESIGN_REVIEW, prompt)
        (rereview,) = self.revisions(run, "design-rereview")  # the re-review is told no design review read the outline
        self.assertIn(issue_setup.NO_DESIGN_REVIEW, rereview)
        self.assertIn("unless an earlier finding says no design review has read an outline of this issue yet",
                      (PROCEDURES / "design-rereview.md").read_text("utf-8"))

    def test_an_outline_revision_refused_at_its_mapping_after_a_review_is_revised_from_the_review_and_a_finding_naming_the_refusal(self):
        run = self.outlined({"outline": OUTLINE, "design-review": DESIGN_FINDINGS,
                             "outline-revise#1": dict(UNMAPPED, approach=REFUSED), "outline-revise#2": dict(OUTLINE, approach=FIRST),
                             "design-rereview": DESIGN_FINDINGS})
        self.stopped(run, run.deliver(plan="outline"), "plan-refused", "owner-decision")
        self.assertEqual(len(self.launched(run, "design-rereview")), 0)

        self.check_entered(self.answered(run, "outline"), "outline")

        prompt = self.revisions(run, "outline-revise")[1]
        self.assertIn(FINDING["failing_input"], prompt)  # the review's finding the first revision answered
        self.assertIn("refused", prompt)  # and the refusal of that revision
        self.assertIn(REFUSED, prompt)
        self.assertNotIn(issue_setup.NO_DESIGN_REVIEW, prompt)  # a review did read an outline before


if __name__ == "__main__":
    unittest.main()
