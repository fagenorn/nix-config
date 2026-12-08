"""Branch tests of the default entry of `engine deliver` that continue a stopped run with an owner answer and that send a
planned issue through the outline fix and the design revise and rereview, each replayed in this process.

`engine_core.replay` walks the shipped `default` procedure over prepared `entered` and `outcome` events
(`tests/engine_route_walk.py`), the core grading the lane, the route and the outline's mapping and proof with the real
`GRADERS` itself, and a continue is the `continued` event the stop's own `reenter` names. The answer a continued review
round is given, with the findings the stop named, is rendered into the fix and re-review prompts by
`tests/test_engine_direct_procedures.py`, and the answer's record on the continue is `tests/test_engine_rounds.py`'s.
The cases of the entry's own routes, and its one whole delivery, are `tests/test_engine_default_entry_on_dotnet.py`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import Done, RunCall, Stop
from tests.engine_outline_fixtures import (CARRIES_FINDINGS, DESIGN_PASS, OUTLINE, STATED, UNMAPPED, UNSTATED,
                                           UNTESTED)
from tests.engine_outline_scenario import STANDARD
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import DEFAULT_BODY
from tests.test_engine_default_entry_on_dotnet import read_issue, synced
from tests.test_engine_outline_route_steps import (FIRST_READ, INPUTS, PREFLIGHT, called, opened, planned, reviewed,
                                                   revised, rereviewed)

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("default.open-findings", "default.outline-fix", "default.fix-mapped", "default.fix-proven", "default.fix-tested",
          "default.outline-revise", "default.revise-mapped", "default.revise-proven", "default.revise-tested", "default.outline-reread",
          "default.design-rereview", "default.design-regraded", "default.outline-revised-note")
STEPS = StepCoverage(PROCEDURES, ("default",), only=JUDGED)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def preflighted(outline: dict, *after: list[dict]) -> list[dict]:
    """A planned issue's outline run from its preflight, then the events `after` the outline."""
    return synced("stack-sync-plan") + reported("plan-preflight", "clear", PREFLIGHT) + planned(outline) + [e for part in after for e in part]


class DefaultEntryContinue(Replayed):
    def default(self, *events: list[dict]) -> engine_core.Replay:
        return self.replay("default", INPUTS, *events)

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]

    def continued(self, replay: engine_core.Replay) -> list[dict]:
        """The `continued` event of a continue that re-enters the stop `replay` ended at, at its step's first visit."""
        return [{"type": "continued", "step": replay.action.reenter, "visit": 1}]


class OwnerAnswerTest(DefaultEntryContinue):
    def test_an_owner_answer_continues_a_small_issue_stopped_at_direct_review(self):
        issue = read_issue(DEFAULT_BODY) + synced("stack-sync-route")
        stopped = self.default(issue, called("direct-lane", "direct-review"))

        continued = self.default(issue, called("direct-lane", "direct-review"), self.continued(stopped))
        landed = self.default(issue, called("direct-lane", "direct-review"), self.continued(stopped),
                              called("direct-lane", "done"), synced("stack-sync-verify"), called("verification", "done"),
                              synced("land-gate"), called("land-held", "none"), called("landing", "done"),
                              called("closing", "done"))

        self.assertEqual(stopped.action, Stop("direct-review", "owner-decision", "route"))
        self.assertIsInstance(continued.action, RunCall)
        self.assertEqual((continued.action.step, continued.action.procedure), ("direct-lane", "direct"))
        self.assertEqual(self.edges(continued)[-3:], [("lane", "direct"), ("stack-sync-route", "free"), ("route", "direct")])
        self.assertEqual(landed.action, Done())

    def test_an_owner_answer_continues_a_planned_issue_stopped_at_direct_review_without_planning_again(self):
        issue = read_issue(STANDARD)
        built = preflighted(OUTLINE, reported("outline-read", "read", FIRST_READ),
                            reported("design-review", "pass", DESIGN_PASS), reported("outline-note", "posted"),
                            synced("stack-sync-route"))
        stopped = self.default(issue, built, called("build", "direct-review"))

        continued = self.default(issue, built, called("build", "direct-review"), self.continued(stopped))

        self.assertEqual(stopped.action, Stop("direct-review", "owner-decision", "route"))
        self.assertEqual((continued.action.step, continued.action.procedure), ("build", "outline-build"))
        self.assertEqual(self.edges(continued).count(("outline", "planned")), 1)
        self.assertEqual(self.edges(continued)[-1], ("route", "standard"))


class OutlineFixTest(DefaultEntryContinue):
    def test_an_outline_the_engine_refuses_is_fixed_once_and_the_planned_issue_goes_on(self):
        replay = self.default(read_issue(STANDARD), preflighted(
            UNMAPPED, reported("outline-fix", "planned", OUTLINE), reported("outline-read", "read", FIRST_READ),
            reported("design-review", "pass", DESIGN_PASS), reported("outline-note", "posted"), synced("stack-sync-route")))

        edges = self.edges(replay)
        self.assertIn(("outline-mapped", "unmapped"), edges)
        self.assertIn(("fix-proven", "proven"), edges)
        self.assertEqual((replay.action.step, replay.action.procedure), ("build", "outline-build"))

    def test_a_fixed_outline_the_engine_refuses_again_ends_at_plan_refused(self):
        replay = self.default(read_issue(STANDARD), preflighted(UNMAPPED, reported("outline-fix", "planned", UNMAPPED)))

        self.assertEqual(self.edges(replay)[-2:], [("outline-fix", "planned"), ("fix-mapped", "unmapped")])
        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "open-findings"))

    def test_a_design_review_with_findings_sends_the_outline_to_its_revise_and_rereview(self):
        replay = self.default(read_issue(STANDARD), preflighted(
            UNSTATED, reported("outline-read", "read", FIRST_READ), reviewed(CARRIES_FINDINGS),
            opened(CARRIES_FINDINGS, UNSTATED), revised(STATED), rereviewed(DESIGN_PASS),
            reported("outline-revised-note", "posted"), synced("stack-sync-route")))

        edges = self.edges(replay)
        self.assertIn(("design-review", "findings"), edges)
        self.assertIn(("outline-revised-note", "posted"), edges)
        self.assertEqual((replay.action.step, replay.action.procedure), ("build", "outline-build"))

    def test_a_revised_slice_missing_a_plan_field_ends_at_plan_refused_before_the_rereview(self):
        replay = self.default(read_issue(STANDARD), preflighted(
            UNSTATED, reported("outline-read", "read", FIRST_READ), reviewed(CARRIES_FINDINGS),
            opened(CARRIES_FINDINGS, UNSTATED), reported("outline-revise", "planned", UNTESTED)))

        self.assertEqual(self.edges(replay)[-1], ("revise-tested", "untested"))
        self.assertNotIn("design-rereview", [step for step, _ in self.edges(replay)])
        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "open-findings"))


if __name__ == "__main__":
    unittest.main()
