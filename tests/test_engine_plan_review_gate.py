"""The `plan-review` trial switch (#2487): the gate between the outline read and the design review, replayed in process.

`engine_core.replay` walks the shipped `outline` and `default` procedures (the two that read an outline) with the real
`GRADERS`, so the gate's grader and its edges are executed in both. `outline-read` runs through `issue_setup.main` over a
`LedgerMaker` outline run under a temporary `HOME`, as `tests/test_engine_outline_route_steps.py` does, and its printed
result is what the replay reads. The lane paths are what `issue_setup.lane_paths` reads off a temporary repository's
`.github/lane-paths.json`: the fixture project's declared set, a malformed file or none. The planner is a prepared
outcome and the launcher is the replay's next action: a `StartSession` of `design-review`, or, for a skipped review, the
posting of the outline and then the `build` call."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core, issue_setup
from agent_tools.delivery.engine_core import RunCall, RunCommand, StartSession
from tests import test_engine_outline_route_steps as route
from tests.engine_outline_fixtures import OUTLINE, SLICE_ONE
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import reported
from tests.engine_step_coverage import StepCoverage
from tests.test_engine_check import load

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

ROUTES = ("outline", "default")  # the procedures that read an outline, each holding the gate
STEPS = StepCoverage(PROCEDURES, ROUTES, only=tuple(f"{name}.plan-review-gate" for name in ROUTES))
DECLARED = json.dumps({"version": 1, "sets": {"secrets": ["secrets/"]}})  # the file `tests/engine_fixture.py` writes
ON = {"one-builder": False, "review-calibration": False, "plan-review": True}
OFF = dict(ON, **{"plan-review": False})
# what happens after a posted outline: the stack sync of the route, free, and then the build call
POSTED = {"outline": "stack-sync-build", "default": "stack-sync-route"}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], PlanReviewGateTest)


class PlanReviewGateTest(route.OutlineRunTest):
    def setUp(self):
        super().setUp()
        self.outlined: set[Path] = set()

    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def gate(self, outline: dict, trials: dict[str, bool], declared: str | None = DECLARED,
             posted: bool = False) -> dict[str, engine_core.Replay]:
        """Per route, the replay up to the next action after `outline-read` of `outline` (after its posting and the
        stack sync that follows when `posted`); `declared` is the text of the repository's lane paths file, or None for
        no file."""
        if self.run_dir not in self.outlined:  # one outline per test: its store holds a result once
            self.outlined.add(self.run_dir)
            self.visit(self.run_dir, "outline-fix", 1, "planned", outline)
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (repo / ".github").mkdir()
        if declared is not None:
            (repo / ".github/lane-paths.json").write_text(declared, "utf-8")
        status, self.read = self.run_step("outline-read")
        self.assertEqual(status, 0, self.read)
        issue = {"body": "t", "marked": False, "lane_paths": issue_setup.lane_paths(str(repo))}
        replays = {}
        for name in ROUTES:
            sync = reported("stack-sync-plan", "free", {"verdict": "free"}) if name == "default" else []
            after = reported("outline-note", "posted") + reported(POSTED[name], "free", {"verdict": "free"}) if posted else []
            events = [event for part in (
                route.reported("criteria", "clear", route.CRITERIA), route.reported("start", "done", route.START),
                route.reported("issue", "read", issue), sync, route.reported("plan-preflight", "clear", route.PREFLIGHT),
                route.planned(outline), route.reported("outline-read", "read", self.read), after) for event in part]
            replays[name] = self.walk(name, trials, events)
        return replays

    def walk(self, name: str, trials: dict[str, bool], events: list[dict]) -> engine_core.Replay:
        replay = engine_core.replay(load(PROCEDURES, name), dict(route.INPUTS, trials=trials), events)
        self.addCleanup(lambda: STEPS.record({(name, taken.step) for taken in replay.transitions}))
        return replay

    def reviewed(self, replays: dict[str, engine_core.Replay]) -> None:
        for name, replay in replays.items():
            with self.subTest(name):
                self.assertIn(("plan-review-gate", "review"), [(t.step, t.outcome) for t in replay.transitions])
                self.assertIsInstance(replay.action, StartSession)
                self.assertEqual(replay.action.step, "design-review")

    def test_an_outline_with_no_question_risk_or_lane_path_is_posted_and_built_with_no_design_review_with_the_switch_on(self):
        gated = self.gate(OUTLINE, ON)
        built = self.gate(OUTLINE, ON, posted=True)

        for name, skipped in gated.items():
            with self.subTest(name):
                self.assertIn(("plan-review-gate", "skip"), [(t.step, t.outcome) for t in skipped.transitions])
                self.assertIsInstance(skipped.action, RunCommand)
                self.assertEqual((skipped.action.step, skipped.action.command, skipped.action.subcommand),
                                 ("outline-note", "issue-setup", "outline-note"))
                self.assertIn(("outline-read.digest", self.read["digest"]), skipped.action.args)
                # once the note is posted and the stack synced, the build follows, with no design review between
                taken = [t.step for t in built[name].transitions]
                self.assertIn("outline-note", taken)
                self.assertNotIn("design-review", taken)
                self.assertIsInstance(built[name].action, RunCall)
                self.assertEqual((built[name].action.step, built[name].action.procedure), ("build", "outline-build"))

    def test_the_same_outline_is_reviewed_with_the_switch_off(self):
        self.reviewed(self.gate(OUTLINE, OFF))

    def test_an_outline_listing_a_question_is_reviewed_with_the_switch_on(self):
        self.reviewed(self.gate(dict(OUTLINE, questions=["Which greeting does the owner want?"]), ON))

    def test_an_outline_listing_a_risk_is_reviewed_with_the_switch_on(self):
        self.reviewed(self.gate(dict(OUTLINE, risks=["The greeting may be localised later."]), ON))

    def test_an_outline_whose_slice_names_a_lane_path_file_is_reviewed_with_the_switch_on(self):
        touching = dict(OUTLINE, slices=[dict(SLICE_ONE, files=["secrets/token.txt"])])

        self.reviewed(self.gate(touching, ON))

    def test_an_outline_whose_slice_file_has_no_extension_under_a_lane_path_is_reviewed_with_the_switch_on(self):
        # the rendered text names no path of a file with no extension: only the slice's own file list does
        touching = dict(OUTLINE, slices=[dict(SLICE_ONE, files=["secrets/token"])])

        self.reviewed(self.gate(touching, ON))

    def test_an_outline_naming_a_lane_path_only_in_its_prose_with_a_line_reference_is_reviewed_with_the_switch_on(self):
        # the slice files are clear of the lane path: only the approach names it, as `secrets/token.txt:12`
        prose = dict(OUTLINE, approach="Read the limits at secrets/token.txt:12 before adding greet().")

        self.reviewed(self.gate(prose, ON))

    def test_an_outline_is_reviewed_with_the_switch_on_when_the_lane_paths_file_is_malformed(self):
        self.reviewed(self.gate(OUTLINE, ON, "not json"))

    def test_an_outline_is_skipped_with_the_switch_on_when_the_project_declares_no_lane_paths(self):
        for name, replay in self.gate(OUTLINE, ON, None).items():
            with self.subTest(name):
                self.assertIn(("plan-review-gate", "skip"), [(t.step, t.outcome) for t in replay.transitions])


if __name__ == "__main__":
    unittest.main()
