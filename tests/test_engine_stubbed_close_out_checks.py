"""Branch tests of the drafted checks of the close-out of the shipped `deliver` procedure: a check the hold refuses posts
nothing. Each is replayed in this process.

`engine_core.replay` walks the shipped `close-out` procedure over prepared `entered` and `outcome` events
(`tests/engine_route_walk.py`): the core grades each decide step itself, and the action it takes next, with the
transitions it took, is what each test reads. The module's coverage judges the `close-out` steps it names (`JUDGED`)
from those transitions and the outcomes the events carry. The result each hold step is given is what the step itself
answers, run here at step level: `holding.gate` over the drafted checks, `closing.hold_graded` over the regrade and
`holding.lint_all` over the block, with the forge answered by `ForgeWorld.answer_in_process`; the commands' own arguments
are tested in `tests/test_closing.py` and `tests/test_holding.py`. No repository is built and no child runs, so the
module is `fast`."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest

from agent_tools.delivery import closing, holding
from agent_tools.delivery.engine_core import Stop
from agent_tools.system import forge_api
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import BRANCH, HEAD, MERGE, CloseOutWalk, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import EVIDENCE_BODY, EVIDENCE_CHECK, NOT_BEFORE, REGRADED, drafted
from tests.forge_world import ForgeWorld
from tests.test_landing_on_dotnet import ISSUE, SLUG

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("read", "hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint")
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=JUDGED)

CRITERIA = holding.criteria(EVIDENCE_BODY)
DECLARED = ["lint", "test", "smoke"]
POSTED_NOTHING = {"split", "hold-post", "hold-label", "once-run", "remove", "close"}


class CloseOutChecksTest(CloseOutWalk):
    def gated(self, draft: dict) -> dict:
        """What `closing hold-gate` answers for the drafted checks `draft` on the evidence criterion."""
        return holding.gate(criteria=CRITERIA, posted=[], blocks=[], answered=[], written=draft["written"],
                            merge=MERGE, issue=ISSUE, declared=DECLARED)

    def refused(self, draft: dict, verdict: str) -> None:
        gate = self.gated(draft)
        self.assertEqual((gate["verdict"], gate["acs"]), (verdict, ["AC2"]))

        replay = self.close_out(self.to_the_draft(CRITERIA, draft), reported("hold-gate", verdict, gate))

        self.assertEqual(replay.action, Stop("hold", "owner-decision", "read"))
        steps = {step for step, _ in edges_of(replay)}
        self.assertEqual(edges_of(replay)[-1], ("hold-gate", verdict))
        self.assertFalse(steps & (POSTED_NOTHING | {"regrade"}))

    def test_a_drafted_owner_check_for_an_evidence_criterion_stops_hold_posting_nothing(self):
        ask = {"ac": "AC2", "kind": "human", "host": "any", "when": NOT_BEFORE,
               "run": {"ask": "Have you seen the greeting?"}, "reason": "senses"}

        self.refused(drafted(ask), "human-checks")

    def test_a_drafted_command_the_contract_does_not_declare_stops_hold_posting_nothing(self):
        self.refused(drafted(dict(EVIDENCE_CHECK, run={"command": "deploy"})), "unattended")

    def test_a_criterion_left_without_a_drafted_check_stops_hold_posting_nothing(self):
        self.refused(drafted(), "missing-checks")

    def test_a_verify_block_failing_the_lint_stops_hold_posting_nothing(self):
        bad = dict(EVIDENCE_CHECK, when={"not_before": "not-a-time"})
        draft = drafted(bad)
        gate = self.gated(draft)
        self.assertEqual(gate["verdict"], "ready")
        graded = closing.hold_graded(argparse.Namespace(
            verdict=REGRADED["verdict"], code_unmet=REGRADED["code_unmet"], acceptance=REGRADED["acceptance"],
            criteria=CRITERIA))
        self.assertEqual(graded["verdict"], "met")
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.comment_store(SLUG, ISSUE, [], labels=[])
        lint = holding.lint_all(repo_root=self.enterContext(tempfile.TemporaryDirectory()), repo=SLUG, issue=ISSUE,
                                pr_head=HEAD, pr_branch=BRANCH, workflows=["Fixture"], blocks=[], answered=[],
                                block=gate["block"], split=gate["split"])
        self.assertEqual(lint["verdict"], "invalid")

        replay = self.close_out(
            self.to_the_draft(CRITERIA, draft), reported("hold-gate", "ready", gate),
            reported("regrade", "met", REGRADED), reported("graded", "met", graded),
            reported("hold-lint", "invalid", lint))

        self.assertEqual(replay.action, Stop("hold", "owner-decision", "read"))
        edges = edges_of(replay)
        order = [edges.index(edge) for edge in (("hold-gate", "ready"), ("regrade", "met"), ("graded", "met"),
                                                 ("hold-lint", "invalid"))]
        self.assertEqual(order, sorted(order))
        self.assertTrue([e for entry in lint["lints"] for e in entry["errors"]
                         if "checks[0].when.not_before" in json.dumps(e)], lint)
        self.assertFalse({step for step, _ in edges} & POSTED_NOTHING)


if __name__ == "__main__":
    unittest.main()
