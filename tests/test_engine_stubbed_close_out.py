"""Scenario tests for the close-out of the shipped `deliver` procedure: the hold comment and the code criteria, the run
cut after the hold comment and the continue after a failed release, each run as a whole stubbed `engine deliver` on the
fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage of the `close-out` steps it judges
(`JUDGED`)."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import holding
from agent_tools.verification import verify_block
from tests.engine_close_out_support import CloseOut
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario, held_label, hold_comments
from tests.engine_stubbed_world import EVIDENCE_BODY, EVIDENCE_CHECK, NOT_BEFORE, drafted
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("read", "hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint", "split",
          "hold-post", "hold-label", "once-run", "remove", "forward", "delete", "gone", "release", "close")
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=JUDGED)

HOLD_STEPS = {"hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint",
              "split", "hold-post", "hold-label", "once-run", "close"}

HUMAN_CHECK = {"ac": "AC3", "kind": "human", "host": "any", "when": NOT_BEFORE,
               "run": {"ask": "Does the greeting read well?"}, "reason": "taste"}

SPLIT_BODY = EVIDENCE_BODY + "- [ ] [human] the greeting reads well\n"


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

    def test_an_unmet_code_criterion_stops_code_unmet_and_posts_nothing(self):
        unmet = {"verdict": "unmet", "code_unmet": ["AC1"],
                 "acceptance": [{"id": "AC1", "met": False, "evidence": "no test shows it"}]}
        run = self.stubbed(body=EVIDENCE_BODY, replies={"regrade": unmet})

        self.finish(run, "code-unmet", "owner-decision")

        self.posted_nothing(run)
        child = self.child(run, "close-out")
        walk = run.transitions(child)
        self.assertLess(walk.index(("hold-gate", "ready")), walk.index(("regrade", "unmet")))
        self.assertFalse([t for t in walk if t[0] in ("hold-lint", "split", "hold-post")])
        self.assertEqual(run.transitions(run.runs()[0])[-1], ("closing", "code-unmet"))

    def test_a_met_verdict_naming_an_unmet_code_criterion_stops_code_unmet_and_posts_nothing(self):
        contradictory = {"verdict": "met", "code_unmet": ["AC1"],
                         "acceptance": [{"id": "AC1", "met": False, "evidence": "no test shows it"}]}
        run = self.stubbed(body=EVIDENCE_BODY, replies={"regrade": contradictory})

        self.finish(run, "code-unmet", "owner-decision")

        self.posted_nothing(run)
        walk = run.transitions(self.child(run, "close-out"))
        self.assertIn(("regrade", "met"), walk)
        self.assertIn(("graded", "unmet"), walk)
        self.assertFalse([t for t in walk if t[0] in ("hold-lint", "split", "hold-post")])
        self.assertEqual(run.transitions(run.runs()[0])[-1], ("closing", "code-unmet"))

    def test_a_run_cut_after_the_hold_comment_and_continued_leaves_one_hold_comment_and_one_split_issue(self):
        run = self.stubbed(body=SPLIT_BODY, blocks=(50,), fail_once=("add_label:needs-verification",),
                           replies={"hold-draft": drafted(EVIDENCE_CHECK, HUMAN_CHECK)})

        self.finish(run, "hold", "owner-decision")

        merge = run.pulls()[0]["mergeCommit"]["oid"]
        evidence = {"v": 1, "merge": merge, "checks": [EVIDENCE_CHECK]}
        self.assertEqual(len(hold_comments(run)), 1)
        self.assertEqual(verify_block.parse_block(hold_comments(run)[0]["body"]), (evidence, []))
        self.assertFalse(held_label(run))
        created = run.forge.issue()["created"]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["body"].split("\n", 1)[0], holding.split_line(41, "AC3", merge))
        self.assertEqual(created[0]["labels"], ["needs-verification"])
        self.assertEqual(len(created[0]["comments"]), 1)
        self.assertEqual(verify_block.parse_block(created[0]["comments"][0]["body"]),
                         ({"v": 1, "merge": merge, "checks": [HUMAN_CHECK]}, []))
        first = self.child(run, "close-out")
        walk = run.transitions(first)
        for transition in (("split", "split"), ("hold-post", "posted"), ("hold-label", "error")):
            self.assertIn(transition, walk)
        self.assertEqual(len(run.claims()), 1)

        self.finish(run, "done")

        self.assertEqual(len(run.runs()), 1)
        root = run.runs()[0]
        continued = [e for e in run.events(root) if e["event"] == "run_continued"]
        self.assertEqual([e["step"] for e in continued], ["closing"])
        self.assertEqual(run.transitions(root)[-2:], [("closing", "hold"), ("closing", "done")])
        self.assertEqual(len(hold_comments(run)), 1)
        self.assertEqual(verify_block.parse_block(hold_comments(run)[0]["body"]), (evidence, []))
        self.assertEqual(len(run.forge.issue()["created"]), 1)
        self.assertEqual(len(run.forge.issue()["created"][0]["comments"]), 1)
        self.assertTrue(held_label(run))
        second = self.child(run, "close-out", last=True)
        self.assertNotEqual(second, first)
        children = [{"ac": "AC3", "issue": created[0]["number"]}]
        self.assertEqual(self.stored(second, "split")["children"], children)
        self.assertEqual(self.stored(first, "split")["children"], children)
        self.assertEqual(self.stored(second, "hold-post")["comment_id"], self.stored(first, "hold-post")["comment_id"])
        second_walk = run.transitions(second)
        for transition in (("hold-label", "labelled"), ("once-run", "ran"), ("close", "open-criteria")):
            self.assertIn(transition, second_walk)
        self.assertEqual([r["issue"] for r in self.stored(second, "once-run")["runs"]], [created[0]["number"], 41])
        self.assertEqual(len(run.pulls()), 1)
        self.assertEqual(run.forge.issue()["state"], "open")
        self.assertEqual(run.claims(), [])
        self.assertFalse(run.worktree_path.exists())

    def test_a_continue_after_a_failed_release_resumes_landing_and_closes_out(self):
        run = self.stubbed(lock_release_fails=True)
        self.finish(run, "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        run.forge.ref_store(run.fixture.slug, run.forge.refs())

        self.finish(run, "done")

        self.assertEqual(len(run.runs()), 1)
        continued = [e for e in run.events(root) if e["event"] == "run_continued"]
        self.assertEqual([e["step"] for e in continued], ["landing"])
        self.assertEqual(run.transitions(root)[-2:], [("landing", "done"), ("closing", "done")])
        self.assertEqual(len(run.pulls()), 1)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertEqual(run.forge.issue()["state"], "closed")
        self.assertEqual(run.lock_refs(), {})
        self.assertEqual(run.claims(), [])
        self.assertFalse(run.worktree_path.exists())
        self.assertEqual(self.branches(run), "")


if __name__ == "__main__":
    unittest.main()
