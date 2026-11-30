"""Branch tests of the shipped `outline` procedure's revision steps, each replayed in this process.

`engine_core.replay` walks the shipped `outline` procedure over prepared `entered` and `outcome` events, in the shape of
`replayed` in `tests/engine_look_support.py`: the core grades each decide step with the real `GRADERS` itself, so the
mapped, proven and settled steps are executed, and the transitions it took name the steps reached. The module's
coverage judges the revision steps (`JUDGED`) from those transitions; the whole stubbed delivery of
`tests/test_engine_outline.py` keeps the one walk of the route.

The module's later slices add the command steps, the prompts and the `outline-build` review half."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import RunCall, Stop
from tests.engine_outline_fixtures import (CARRIES_FINDINGS, DESIGN_FINDINGS, DESIGN_PASS, OUTLINE, STATED, UNPROVEN,
                                           UNSTATED)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_engine_check import load

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("outline.outline-revise", "outline.revise-mapped", "outline.revise-proven", "outline.outline-reread",
          "outline.design-rereview", "outline.design-regraded", "outline.outline-revised-note")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build"), only=JUDGED)

OUTLINE_PROCEDURE = load(PROCEDURES, "outline")
INPUTS = {"holder": "h", "issue": "41", "repo": "o/r", "repo_root": "/r"}
BODY = "title\n\nAdd greet().\n\n## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n"
START = {"items": [{"end": "done"}], "details": "", "merged_refs": [], "branch": "b", "worktree_path": "/w"}
PREFLIGHT = {"issue_text": BODY, "worktree_path": "/w", "branch": "b", "integration_branch": "main",
             "routed": None, "route_detail": None}
FIRST_READ = {"text": "FIRST", "digest": "d1"}
REREAD = {"text": "REVISED", "digest": "d2"}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def reported(step: str, outcome: str, result: dict | None = None) -> list[dict]:
    return [{"type": "entered", "step": step},
            {"type": "outcome", "step": step, "outcome": outcome, **({"result": result} if result is not None else {})}]


def planned(outline: dict) -> list[dict]:
    return reported("outline", "planned", outline)


def to_the_design_review(outline: dict, fixed: dict | None = None) -> list[dict]:
    """The events up to the first outline read: the outline, and `fixed` when the core refused it once."""
    events = (reported("start", "done", START) + reported("issue", "read", {"marked": False})
              + reported("plan-preflight", "clear", PREFLIGHT) + planned(outline))
    if fixed is not None:
        events += reported("outline-fix", "planned", fixed)
    return events + reported("outline-read", "read", FIRST_READ)


def reviewed(review: dict) -> list[dict]:
    return reported("design-review", review["verdict"], review)


def revised(outline: dict) -> list[dict]:
    return reported("outline-revise", "planned", outline) + reported("outline-reread", "read", REREAD)


def rereviewed(review: dict) -> list[dict]:
    return reported("design-rereview", review["verdict"], review)


class Replayed(unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def replay(self, *events: list[dict]) -> engine_core.Replay:
        replay = engine_core.replay(OUTLINE_PROCEDURE, INPUTS, [event for part in events for event in part])
        self.addCleanup(lambda: STEPS.record({("outline", taken.step) for taken in replay.transitions}))
        return replay

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]


class OutlineRouteTest(Replayed):
    def test_one_revision_with_findings_again_ends_at_plan_refused(self):
        replay = self.replay(to_the_design_review(UNPROVEN, fixed=OUTLINE), reviewed(DESIGN_FINDINGS),
                             revised(OUTLINE), rereviewed(DESIGN_FINDINGS))

        edges = self.edges(replay)
        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "plan-preflight"))
        self.assertEqual(self.entries(edges, "design-review"), 1)
        self.assertEqual(self.entries(edges, "design-rereview"), 1)
        self.assertEqual(edges[-2:], [("design-rereview", "findings"), ("design-regraded", "findings")])
        self.assertNotIsInstance(replay.action, RunCall)

    def test_a_revision_the_rereview_passes_is_posted_and_built(self):
        replay = self.replay(to_the_design_review(OUTLINE), reviewed(DESIGN_FINDINGS), revised(OUTLINE),
                             rereviewed(DESIGN_PASS), reported("outline-revised-note", "posted"))

        self.assertEqual(self.edges(replay)[-3:], [("design-rereview", "pass"), ("design-regraded", "clean"),
                                                   ("outline-revised-note", "posted")])
        self.assertEqual(replay.action.step, "build")
        self.assertIsInstance(replay.action, RunCall)
        self.assertEqual(replay.action.procedure, "outline-build")

    def test_a_design_review_flagging_a_slice_that_persists_state_with_empty_carries_goes_to_the_revise_and_rereview(
            self):
        replay = self.replay(to_the_design_review(UNSTATED), reviewed(CARRIES_FINDINGS), revised(STATED),
                             rereviewed(DESIGN_PASS), reported("outline-revised-note", "posted"))

        edges = self.edges(replay)
        self.assertIn(("design-review", "findings"), edges)
        self.assertEqual(edges[edges.index(("design-graded", "findings")):][:3],
                         [("design-graded", "findings"), ("outline-revise", "planned"), ("revise-mapped", "mapped")])
        self.assertIn(("design-rereview", "pass"), edges)
        self.assertEqual(replay.action.step, "build")

    def entries(self, edges: list[tuple[str, str]], step: str) -> int:
        return sum(1 for name, _ in edges if name == step)


if __name__ == "__main__":
    unittest.main()
