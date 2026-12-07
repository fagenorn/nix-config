"""A stop's `again` steps in the shipped `direct` procedure: a continue from `direct-fix` names the fix step that stopped.

The shipped `direct` procedure is replayed in this process over prepared events (`tests/engine_route_walk.py`), as in
`tests/test_engine_stubbed_review_stops.py`; no repository is built and no child runs, so the module is `fast`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import Stop
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import FULL_CLEAN, LITE_CLEAN, SHA, DirectWalk, fixed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING
from tests.test_engine_check import SHIPPED_INPUTS, load

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

STEPS = StepCoverage(PROCEDURES, ("direct",), only=("lite-fix", "lite-fixed"))

ANSWER = {"stop": "direct-fix", "text": "T", "named": []}
BLOCKED = fixed(commit="", start_head=SHA, status="blocked")


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


class DirectFixReentryTest(DirectWalk):
    def test_a_continue_from_direct_fix_resolves_again_to_the_lite_fix_that_stopped(self):
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])
        parts = (self.built(), self.lite_group(findings), self.marked("lite"), reported("lite-fix", "blocked", BLOCKED))
        replay = self.direct(*parts)
        self.assertEqual(replay.action, Stop("direct-fix", "owner-decision", "answer-located"))
        events = [event for part in parts for event in part]
        procedure = load(PROCEDURES, "direct")
        inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": []}

        self.assertEqual(engine_core.again(procedure, inputs, events), engine_core.Reentry("lite-fix", 1, ()))
        self.assertEqual(engine_core.reentry(procedure, inputs, events, None),
                         engine_core.Reentry("preflight", 1, ("preflight",)))
        action = engine_core.next_action(
            procedure, {**inputs, "answers": [ANSWER]},
            events + [{"type": "continued", "step": "lite-fix", "visit": 1}])
        self.assertIsInstance(action, engine_core.StartSession)
        self.assertEqual((action.step, action.visit), ("lite-fix", 2))
        self.assertIn(("run.answers", [ANSWER]), action.args)

    def test_a_continue_from_direct_fix_after_the_escalated_review_resolves_again_to_the_escalated_fix(self):
        escalating = dict(LITE_CLEAN, escalate=True)
        findings = dict(FULL_CLEAN, verdict="findings", findings=[FINDING])
        parts = (self.built(), self.lite_group(escalating), reported("escalated", "findings", findings),
                 self.marked("escalated"), reported("escalated-fix", "blocked", BLOCKED))
        replay = self.direct(*parts)
        self.assertEqual(replay.action, Stop("direct-fix", "owner-decision", "answer-located"))
        events = [event for part in parts for event in part]
        procedure = load(PROCEDURES, "direct")
        inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": []}

        self.assertEqual(engine_core.again(procedure, inputs, events), engine_core.Reentry("escalated-fix", 1, ()))

    def test_outline_build_and_direct_direct_fix_declare_the_three_fix_steps_again(self):
        expected = {"need": "owner-decision", "reenter": "answer-located",
                    "again": ["lite-fix", "escalated-fix", "full-fix"]}

        self.assertEqual(load(PROCEDURES, "outline-build")["stops"]["direct-fix"], expected)
        self.assertEqual(load(PROCEDURES, "direct")["stops"]["direct-fix"], expected)


if __name__ == "__main__":
    unittest.main()
