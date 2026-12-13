"""Tests of the close-out of the shipped `deliver` procedure: the hold comment and the code criteria.

The issue with one evidence criterion that ends done, open, labelled and holding one hold comment is reference row 12 of
the test pass (issue 2061): the one whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`)
this module keeps. The unmet code criteria and the criterion measured by a posted result are tested in this process:
`engine_core.replay` walks the shipped `close-out` procedure over prepared `entered` and `outcome` events
(`tests/engine_route_walk.py`), the core grades each decide step itself, and the action it takes next, with the
transitions it took, is what each test reads. The result each step is given is what the step itself answers, run here at
step level: `holding.gate`, `closing.hold_graded`, `closing.measures` and `closing.measured`, the forge answered by
`ForgeWorld.answer_in_process`, and the stop's detail from `engine_rounds.stop_names` over a `LedgerMaker` run. The module
checks the coverage of the `close-out` steps it judges (`JUDGED`) from the kept delivery's runs and those replays
together; the continues are `tests/test_engine_stubbed_close_out_continue_on_dotnet.py`."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import closing, engine_ledger, engine_rounds, holding
from agent_tools.delivery.engine_core import Stop
from agent_tools.system import forge_api
from agent_tools.verification import verify_block
from tests.engine_close_out_support import CloseOut
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import GREEN_PUSH_RUN, MERGE, READ, CloseOutWalk, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import held_label, hold_comments
from tests.engine_stubbed_world import EVIDENCE_BODY, EVIDENCE_CHECK, drafted
from tests.forge_world import ForgeWorld
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.land_ledger_support import LedgerMaker
from tests.test_landing import ISSUE, SLUG

TIER = "integration"  # the kept delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("read", "measures", "measure-read", "measured", "hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint", "split",
          "hold-post", "hold-label", "once-run", "remove", "forward", "delete", "gone", "release", "close")
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=JUDGED)

MEASURED_BODY = ("Add a greet() function.\n\n## Acceptance criteria\n\n"
                 "- [ ] [code] greet() returns the greeting\n"
                 "- [ ] [code] the greeting is faster, measured: post the before and after numbers\n")
NO_RESULT = {"verdict": "cited", "citations": [{"id": "AC2", "url": ""}]}
CRITERIA = holding.criteria(EVIDENCE_BODY)

HOLD_STEPS = {"hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint",
              "split", "hold-post", "hold-label", "once-run", "close"}


class CloseOutTest(CloseOut):
    def test_an_issue_with_one_evidence_criterion_ends_done_open_labelled_with_one_hold_comment(self):
        run = self.stubbed(body=EVIDENCE_BODY)

        self.finish(run, "done")

        pulls = run.pulls()
        self.assertEqual(pulls[0]["state"], "MERGED")
        self.assertTrue(pulls[0]["body"].startswith("Refs #41."), pulls[0]["body"])
        merge = pulls[0]["mergeCommit"]["oid"]
        self.assertEqual(run.forge.issue()["state"], "open")
        self.assertTrue(held_label(run))
        comments = hold_comments(run)
        self.assertEqual(len(comments), 1)
        block = {"v": 1, "merge": merge, "checks": [EVIDENCE_CHECK]}
        self.assertEqual(verify_block.parse_block(comments[0]["body"]), (block, []))
        self.assertEqual(run.forge.issue()["created"], [])
        child = self.child(run, "close-out")
        self.assertEqual([t for t in run.transitions(child) if t[0] in HOLD_STEPS],
                         [("hold-facts", "open"), ("hold-look", "clear"), ("hold-draft", "drafted"),
                          ("hold-gate", "ready"), ("regrade", "met"), ("graded", "met"), ("hold-lint", "valid"),
                          ("split", "none"), ("hold-post", "posted"), ("hold-label", "labelled"),
                          ("once-run", "ran"), ("close", "open-criteria")])
        self.assertEqual(self.stored(child, "hold-post")["block"], block)
        self.assertEqual(self.stored(child, "once-run")["runs"], [{"issue": 41, "exit": 0}])
        self.assertEqual(run.transitions(run.runs()[0])[-1], ("closing", "done"))
        self.assertEqual(run.claims(), [])
        self.assertFalse(run.worktree_path.exists())


class CloseOutStepsTest(LedgerMaker, CloseOutWalk):
    def graded(self, regrade: dict) -> dict:
        """What `closing hold-graded` answers for the criteria of the evidence body and the regrade `regrade`."""
        return closing.hold_graded(argparse.Namespace(
            verdict=regrade["verdict"], code_unmet=regrade["code_unmet"], acceptance=regrade["acceptance"],
            criteria=CRITERIA))

    def to_the_regrade(self) -> list[dict]:
        draft = drafted(EVIDENCE_CHECK)
        gate = holding.gate(criteria=CRITERIA, posted=[], blocks=[], answered=[], written=draft["written"],
                            merge=MERGE, issue=41, declared=["lint", "test"])
        self.assertEqual(gate["verdict"], "ready")
        return self.to_the_draft(CRITERIA, draft) + reported("hold-gate", "ready", gate)

    def test_an_unmet_code_criterion_stops_code_unmet_and_posts_nothing(self):
        unmet = {"verdict": "unmet", "code_unmet": ["AC1"],
                 "acceptance": [{"id": "AC1", "met": False, "evidence": "no test shows it"}]}

        replay = self.close_out(self.to_the_regrade(), reported("regrade", "unmet", unmet))

        self.assertEqual(replay.action, Stop("code-unmet", "owner-decision", "read"))
        walk = edges_of(replay)
        self.assertLess(walk.index(("hold-gate", "ready")), walk.index(("regrade", "unmet")))
        self.assertFalse({step for step, _ in walk} & {"graded", "hold-lint", "split", "hold-post"})

    def test_a_met_verdict_naming_an_unmet_code_criterion_stops_code_unmet_and_posts_nothing(self):
        contradictory = {"verdict": "met", "code_unmet": ["AC1"],
                         "acceptance": [{"id": "AC1", "met": False, "evidence": "no test shows it"}]}
        graded = self.graded(contradictory)
        self.assertEqual((graded["verdict"], graded["code_unmet"]), ("unmet", ["AC1"]))

        replay = self.close_out(self.to_the_regrade(), reported("regrade", "met", contradictory),
                                reported("graded", "unmet", graded))

        self.assertEqual(replay.action, Stop("code-unmet", "owner-decision", "read"))
        walk = edges_of(replay)
        self.assertIn(("regrade", "met"), walk)
        self.assertIn(("graded", "unmet"), walk)
        self.assertFalse({step for step, _ in walk} & {"hold-lint", "split", "hold-post"})

    def test_a_criterion_measured_by_a_posted_result_with_none_posted_stops_before_closing_and_names_it(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        (self.procedures / "close-out.json").write_text("{}", encoding="utf-8")
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], {"number": ISSUE, "body": MEASURED_BODY})

        asked = closing.measures(argparse.Namespace(repo=SLUG, issue=ISSUE))
        self.assertEqual(asked, {"verdict": "some", "asked": [
            {"id": "AC2", "measure": "post the before and after numbers",
             "text": "the greeting is faster, measured: post the before and after numbers"}]})
        missing = closing.measured(argparse.Namespace(repo=SLUG, issue=ISSUE, pr=7, asked=asked["asked"],
                                                      citations=NO_RESULT["citations"]))
        self.assertEqual(missing["named"], [
            {"finding": "AC2", "restates": "no posted result: post the before and after numbers"}])

        verdict = missing["verdict"]
        replay = self.close_out(reported("read", "merged", READ), reported("main-run", "green", GREEN_PUSH_RUN),
                                reported("measures", "some", asked),
                                reported("measure-read", "cited", NO_RESULT), reported("measured", verdict, missing))

        self.assertEqual(replay.action, Stop("close-out", "owner-decision", "read"))
        walk = edges_of(replay)
        self.assertEqual(walk[-3:], [("measures", "some"), ("measure-read", "cited"), ("measured", verdict)])
        self.assertFalse({step for step, _ in walk} & {"remove", "close", "hold-facts"})
        run = self.run_of("close-out")
        self.visit(run, "measured", 1, verdict, missing)
        named = engine_rounds.stop_names(run, engine_ledger.replay(run / "events.jsonl"), replay.transitions[-1])
        sentence = engine_rounds.named_sentence(named)
        self.assertIn("AC2", sentence)
        self.assertIn("post the before and after numbers", sentence)


if __name__ == "__main__":
    unittest.main()
