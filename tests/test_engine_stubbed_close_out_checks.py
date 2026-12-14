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
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

from agent_tools.delivery import closing, engine_core, holding
from agent_tools.delivery.engine_core import Done, RunCommand, Stop
from agent_tools.system import forge_api
from tests.engine_look_support import command_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import BRANCH, CLOSE_OUT_INPUTS, GREEN_PUSH_RUN, HEAD, MERGE, READ, CloseOutWalk, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import EVIDENCE_BODY, EVIDENCE_CHECK, NOT_BEFORE, REGRADED, drafted
from tests.forge_world import ForgeWorld
from tests.test_landing import ISSUE, SLUG

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("read", "measures", "measure-read", "measured", "hold-facts", "hold-look", "hold-draft", "hold-gate",
          "regrade", "graded", "hold-lint", "remove", "forward", "delete", "gone", "release", "close")
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=JUDGED)

CRITERIA = holding.criteria(EVIDENCE_BODY)
DECLARED = ["lint", "test", "smoke"]
POSTED_NOTHING = {"split", "hold-post", "hold-label", "once-run", "remove", "close"}
PR = 7  # the pull request `READ` reports
COUNTED_TEXT = "the greeting is used, measured: post the count of calls on the pull request"
COUNTED_BODY = ("Add a greet() function.\n\n## Acceptance criteria\n\n"
                "- [ ] [code] greet() returns the greeting\n"
                f"- [ ] [evidence] {COUNTED_TEXT}\n")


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

    def ran(self, replay: engine_core.Replay, step: str) -> dict:
        """The one JSON line `closing` prints when run with the arguments the engine resolved for the pending `step`."""
        action = replay.action
        self.assertEqual((type(action), action.step), (RunCommand, step))
        out = StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.home}), redirect_stdout(out):
            status = closing.main(command_argv(action))
        self.assertEqual(status, 0, out.getvalue())
        return json.loads(out.getvalue())

    def test_an_evidence_criterion_measured_as_posted_closes_the_issue_without_a_hold(self):
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.comment_store(SLUG, ISSUE, [{"id": 700, "body": "calls: 12"}], labels=[], body=COUNTED_BODY)
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        inputs = {**CLOSE_OUT_INPUTS, "repo": SLUG, "issue": ISSUE, "repo_root": self.home}
        url = f"https://github.com/{SLUG}/issues/{ISSUE}#issuecomment-700"
        events = reported("read", "merged", READ) + reported("main-run", "green", GREEN_PUSH_RUN)

        asked = self.ran(self.replay("close-out", inputs, events), "measures")
        self.assertEqual(asked, {"verdict": "some", "asked": [
            {"id": "AC2", "measure": "post the count of calls on the pull request",
             "text": COUNTED_TEXT}]})
        events += reported("measures", "some", asked)
        cited = {"verdict": "cited", "citations": [{"id": "AC2", "url": url}]}
        events += reported("measure-read", "cited", cited)
        posted = self.ran(self.replay("close-out", inputs, events), "measured")
        self.assertEqual(posted, {"verdict": "posted"})
        events += reported("measured", "posted", posted)
        facts = self.ran(self.replay("close-out", inputs, events), "hold-facts")
        self.assertEqual(facts, {"verdict": "closes", "closes": True})
        events += reported("hold-facts", "closes", facts)
        for step, outcome in (("remove", "removed"), ("forward", "forwarded"), ("delete", "ok"), ("gone", "gone"),
                              ("release", "released")):
            events += reported(step, outcome)
        replay = self.replay("close-out", inputs, events)

        closed = replay.action
        self.assertEqual((closed.step, dict(closed.args)["hold-facts.closes"]), ("close", True))
        self.assertEqual(command_argv(closed)[-2:], ["--closes", "true"])
        self.assertEqual(forge.issue()["state"], "open")
        closing_now = self.ran(replay, "close")
        self.assertEqual(closing_now, {"verdict": "closed"})
        self.assertEqual((forge.issue()["state"], forge.issue()["state_reason"]), ("closed", "completed"))
        events += reported("close", "closed", closing_now)
        replay = self.replay("close-out", inputs, events)
        self.assertEqual(replay.action, Done())
        steps = [step for step, _ in edges_of(replay)]
        self.assertEqual(steps[-1], "close")
        self.assertFalse(set(steps) & {"hold-look", "hold-draft", "hold-gate", "hold"})

    def test_the_hold_look_of_a_mixed_hold_is_handed_the_evidence_criteria_hold_facts_met(self):
        remaining = [{"id": "AC3", "kind": "human", "text": "the page looks right"}]
        facts = {**self.facts(remaining), "met": ["AC2"]}
        asked = {"verdict": "some", "asked": [{"id": "AC2", "measure": "post the count of calls",
                                               "text": "it is used, measured: post the count of calls"}]}

        replay = self.close_out(reported("read", "merged", READ), reported("main-run", "green", GREEN_PUSH_RUN),
                                reported("measures", "some", asked),
                                reported("measure-read", "cited", {"verdict": "cited", "citations": [
                                    {"id": "AC2", "url": "https://github.com/o/r/issues/41#issuecomment-1"}]}),
                                reported("measured", "posted", {"verdict": "posted"}),
                                reported("hold-facts", "open", facts))

        self.assertEqual(replay.action.step, "hold-look")
        self.assertIn('--met=["AC2"]', command_argv(replay.action))


if __name__ == "__main__":
    unittest.main()
