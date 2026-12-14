"""The `plan-review` trial switch (#2487): the gate between the outline read and the design review, replayed in process.

`engine_core.replay` walks the shipped `outline` procedure with the real `GRADERS`, so the gate's grader and its edges are
executed. `outline-read` runs through `issue_setup.main` over a `LedgerMaker` outline run under a temporary `HOME`, as
`tests/test_engine_outline_route_steps.py` does, and its printed result is what the replay reads. The lane paths are the
fixture project's declared set, read by `issue_setup.lane_paths`. The planner is a prepared outcome and the launcher is
the replay's next action: a `StartSession` of `design-review`, or the `outline-note` command."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core, issue_setup
from agent_tools.delivery.engine_core import RunCommand, StartSession
from tests import test_engine_outline_route_steps as route
from tests.engine_outline_fixtures import OUTLINE, SLICE_ONE
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

STEPS = StepCoverage(PROCEDURES, ("outline",), only=("outline.plan-review-gate",))
LANE_PATHS = {"version": 1, "sets": {"secrets": ["secrets/"]}}  # the file `tests/engine_fixture.py` writes
ON = {"one-builder": False, "review-calibration": False, "plan-review": True}
OFF = dict(ON, **{"plan-review": False})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], PlanReviewGateTest)


class PlanReviewGateTest(route.OutlineRunTest):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def gate(self, outline: dict, trials: dict[str, bool]) -> engine_core.Replay:
        """The replay of the outline procedure up to the next action after `outline-read` of `outline`."""
        self.visit(self.run_dir, "outline-fix", 1, "planned", outline)
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (repo / ".github").mkdir()
        (repo / ".github/lane-paths.json").write_text(json.dumps(LANE_PATHS), "utf-8")
        status, read = self.run_step("outline-read")
        self.assertEqual(status, 0, read)
        issue = {"marked": False, "lane_paths": issue_setup.lane_paths(str(repo))}
        events = [event for part in (
            route.reported("criteria", "clear", route.CRITERIA), route.reported("start", "done", route.START),
            route.reported("issue", "read", issue), route.reported("plan-preflight", "clear", route.PREFLIGHT),
            route.planned(outline), route.reported("outline-read", "read", read)) for event in part]
        replay = engine_core.replay(route.OUTLINE_PROCEDURE, dict(route.INPUTS, trials=trials), events)
        self.addCleanup(lambda: STEPS.record({("outline", taken.step) for taken in replay.transitions}))
        self.read = read
        return replay

    def reviewed(self, replay: engine_core.Replay) -> None:
        self.assertIn(("plan-review-gate", "review"), [(t.step, t.outcome) for t in replay.transitions])
        self.assertIsInstance(replay.action, StartSession)
        self.assertEqual(replay.action.step, "design-review")

    def test_an_outline_with_no_question_risk_or_lane_path_skips_the_design_review_and_is_posted_with_the_switch_on(self):
        replay = self.gate(OUTLINE, ON)

        self.assertIn(("plan-review-gate", "skip"), [(t.step, t.outcome) for t in replay.transitions])
        self.assertIsInstance(replay.action, RunCommand)
        self.assertEqual((replay.action.step, replay.action.command, replay.action.subcommand),
                         ("outline-note", "issue-setup", "outline-note"))
        self.assertIn(("outline-read.digest", self.read["digest"]), replay.action.args)
        self.assertNotIn("design-review", [t.step for t in replay.transitions])

    def test_the_same_outline_is_reviewed_with_the_switch_off(self):
        self.reviewed(self.gate(OUTLINE, OFF))

    def test_an_outline_listing_a_question_is_reviewed_with_the_switch_on(self):
        self.reviewed(self.gate(dict(OUTLINE, questions=["Which greeting does the owner want?"]), ON))

    def test_an_outline_listing_a_risk_is_reviewed_with_the_switch_on(self):
        self.reviewed(self.gate(dict(OUTLINE, risks=["The greeting may be localised later."]), ON))

    def test_an_outline_naming_a_lane_path_is_reviewed_with_the_switch_on(self):
        touching = dict(OUTLINE, slices=[dict(SLICE_ONE, files=["secrets/token.txt"])])

        self.reviewed(self.gate(touching, ON))


if __name__ == "__main__":
    unittest.main()
