"""Tests of the continues of the close-out of the shipped `deliver` procedure: the run cut after the hold comment and the
continue after a failed release.

The continue after a failed release is reference row 4 of the test pass (issue 2061): the one whole stubbed `engine
deliver` on the fixture project (`tests/engine_stubbed_world.py`) this module keeps. It stops at `unreleased-lock`, needs
the owner, and its continue re-enters at `landing` and ends done.

The run cut after the hold comment and continued is tested in this process: the hold's write steps (`hold-split`,
`hold-post`, `hold-label`, `hold-run`) run through `closing.main` with the arguments the shipped step's own `in` list names,
over the fake forge's comment store, once for the cut run (its label refused once) and once for the continued run, and
`engine_core.replay` walks the shipped `close-out` and `deliver` procedures over the results: the continued run takes
the posted fence and the split issue the first one left, and `closing` is the step the continue re-enters. The module checks
the coverage of the `close-out` steps it judges (`JUDGED`) from the kept delivery's runs and those replays together; the
hold comment and the code criteria are `tests/test_engine_stubbed_close_out_on_dotnet.py`."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, holding
from agent_tools.delivery.engine_core import Done, RunCall, Stop
from agent_tools.verification import verify_block
from tests.engine_close_out_support import CloseOut
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import BRANCH, CLOSE_OUT_INPUTS, HEAD, MERGE, CloseOutWalk, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import EVIDENCE_BODY, EVIDENCE_CHECK, NOT_BEFORE, REGRADED, drafted
from tests.forge_world import ForgeWorld
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_closing import LABEL_CREATE, call, store_gh
from tests.test_engine_check import load
from tests.test_landing_on_dotnet import ISSUE, SLUG

TIER = "integration"  # the kept delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("read", "hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint", "split",
          "hold-post", "hold-label", "once-run", "remove", "forward", "delete", "gone", "release", "close")
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=JUDGED)

HUMAN_CHECK = {"ac": "AC3", "kind": "human", "host": "any", "when": NOT_BEFORE,
               "run": {"ask": "Does the greeting read well?"}, "reason": "taste"}

SPLIT_BODY = EVIDENCE_BODY + "- [ ] [human] the greeting reads well\n"
CRITERIA = holding.criteria(SPLIT_BODY)
CLOSE_OUT = load(PROCEDURES, "close-out")
REPO_ROOT = Path(__file__).resolve().parents[1]


class CloseOutContinueTest(CloseOut):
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


class CloseOutCutTest(CloseOutWalk):
    def setUp(self) -> None:
        self.forge = ForgeWorld(self)

    def hold(self, step: str, exit: int = 0, **values) -> dict:
        """The shipped close-out `step` run through `closing.main` with the arguments its own `in` list names."""
        status, answer = call(self.env, *step_argv(CLOSE_OUT, step, {
            "run.repo": SLUG, "run.issue": ISSUE, "run.repo_root": str(REPO_ROOT), "read.pr": 7,
            "read.merge_commit": MERGE,
            "hold-facts.pr_head": HEAD, "hold-facts.pr_branch": BRANCH, "hold-facts.workflows": ["Fixture"],
            "hold-facts.blocks": [50], "hold-facts.criteria": CRITERIA, "hold-look.answered": [],
            "run.holder": "mac-studio/run-1", **values}))
        self.assertEqual(status, exit, answer)
        return answer

    def test_a_run_cut_after_the_hold_comment_and_continued_leaves_one_hold_comment_and_one_split_issue(self):
        self.forge.comment_store(SLUG, ISSUE, [], labels=[], fail_once=["add_label:needs-verification"])
        self.forge.respond("gh", LABEL_CREATE)
        self.env = store_gh(self.forge, SPLIT_BODY)
        draft = drafted(EVIDENCE_CHECK, HUMAN_CHECK)
        gate = holding.gate(criteria=CRITERIA, posted=[], blocks=[50], answered=[], written=draft["written"],
                            merge=MERGE, issue=ISSUE, declared=["lint", "test"])
        self.assertEqual(gate["verdict"], "ready")
        evidence = {"v": 1, "merge": MERGE, "checks": [EVIDENCE_CHECK]}
        self.assertEqual((gate["block"], [entry["ac"] for entry in gate["split"]]), (evidence, ["AC3"]))
        held = {"hold-gate.block": gate["block"], "hold-gate.split": gate["split"]}

        first_lint = self.hold("hold-lint", **held)
        split = self.hold("split", **held)
        posted = self.hold("hold-post", **held, **{"split.children": split["children"]})
        labelled = self.hold("hold-label", exit=1)

        self.assertEqual((first_lint["verdict"], split["verdict"], posted["verdict"], labelled["verdict"]),
                         ("valid", "split", "posted", "error"))
        comments = [c for c in self.forge.stored() if "```" in c["body"]]
        self.assertEqual(len(comments), 1)
        self.assertEqual(verify_block.parse_block(comments[0]["body"]), (evidence, []))
        self.assertFalse(self.forge.issue()["labels"])
        (created,) = self.forge.issue()["created"]
        self.assertEqual(created["body"].split("\n", 1)[0], holding.split_line(ISSUE, "AC3", MERGE))
        self.assertEqual(created["labels"], ["needs-verification"])
        self.assertEqual(len(created["comments"]), 1)
        self.assertEqual(verify_block.parse_block(created["comments"][0]["body"]),
                         ({"v": 1, "merge": MERGE, "checks": [HUMAN_CHECK]}, []))
        to_the_label = (self.to_the_draft(CRITERIA, draft, blocks=[50]) + reported("hold-gate", "ready", gate)
                        + reported("regrade", "met", REGRADED) + reported("graded", "met", {"verdict": "met"})
                        + reported("hold-lint", "valid", first_lint) + reported("split", "split", split)
                        + reported("hold-post", "posted", posted))
        cut = self.close_out(to_the_label, reported("hold-label", "error", labelled))
        self.assertEqual(cut.action, Stop("hold", "owner-decision", "read"))
        self.assertIn(("hold-label", "error"), edges_of(cut))
        stopped = self.deliver_to_closing(reported("closing", "hold", self.ended("hold")))
        self.assertEqual(stopped.action, Stop("hold", "owner-decision", "closing"))

        # the continue: a new close-out run reads the fences the first one left, and each step finds its work done
        with mock.patch.dict(os.environ, self.env):
            fences = holding.posted_fences(SLUG, ISSUE, MERGE)
        self.assertEqual([(fence["issue"], fence["merge"]) for fence in fences],
                         [(ISSUE, MERGE), (created["number"], MERGE)])
        again = holding.gate(criteria=CRITERIA, posted=fences, blocks=[50], answered=[], written=draft["written"],
                             merge=MERGE, issue=ISSUE, declared=["lint", "test"])
        self.assertEqual(again["verdict"], "ready")
        held = {"hold-gate.block": again["block"], "hold-gate.split": again["split"]}

        second_lint = self.hold("hold-lint", **held)
        resplit = self.hold("split", **held)
        reposted = self.hold("hold-post", **held, **{"split.children": resplit["children"]})
        relabelled = self.hold("hold-label")
        with mock.patch.object(holding, "verify_run", return_value=0) as ran:
            once = self.hold("once-run", **{"hold-post.verdict": reposted["verdict"],
                                            "split.children": resplit["children"]})

        self.assertEqual((second_lint["verdict"], resplit["verdict"], reposted["verdict"], relabelled["verdict"]),
                         ("valid", "split", "posted", "labelled"))
        self.assertEqual(resplit["children"], split["children"])
        self.assertEqual(reposted["comment_id"], posted["comment_id"])
        self.assertEqual(len([c for c in self.forge.stored() if "```" in c["body"]]), 1)
        self.assertEqual(len(self.forge.issue()["created"]), 1)
        self.assertEqual(len(self.forge.issue()["created"][0]["comments"]), 1)
        self.assertEqual(self.forge.issue()["labels"], ["needs-verification"])
        self.assertEqual([call.args[2] for call in ran.call_args_list], [created["number"], ISSUE])
        self.assertEqual([run["issue"] for run in once["runs"]], [created["number"], ISSUE])
        second = (self.to_the_draft(CRITERIA, draft, posted=fences, blocks=[50]) + reported("hold-gate", "ready", again)
                  + reported("regrade", "met", REGRADED) + reported("graded", "met", {"verdict": "met"})
                  + reported("hold-lint", "valid", second_lint) + reported("split", "split", resplit)
                  + reported("hold-post", "posted", reposted) + reported("hold-label", "labelled", relabelled)
                  + reported("once-run", "ran", once) + reported("remove", "removed") + reported("forward", "forwarded")
                  + reported("delete", "ok") + reported("gone", "gone") + reported("release", "released"))
        resumed = self.close_out(second, reported("close", "open-criteria"))
        self.assertEqual(resumed.action, Done())
        for edge in (("hold-label", "labelled"), ("once-run", "ran"), ("close", "open-criteria")):
            self.assertIn(edge, edges_of(resumed))
        stopped = self.events_to_closing() + reported("closing", "hold", self.ended("hold"))
        entry = engine_core.reentry(load(PROCEDURES, "deliver"), CLOSE_OUT_INPUTS, stopped, HEAD)
        self.assertEqual((entry.step, entry.visit), ("closing", 1))
        cut_at_closing = [reported("closing", "hold", self.ended("hold")),
                          [{"type": "continued", "step": entry.step, "visit": entry.visit}]]
        reentered = self.deliver_to_closing(*cut_at_closing)
        self.assertEqual((type(reentered.action), reentered.action.step, reentered.action.procedure),
                         (RunCall, "closing", "close-out"))
        continued = self.deliver_to_closing(*cut_at_closing, reported("closing", "done", self.ended("done")))
        self.assertEqual(continued.action, Done())
        self.assertEqual(edges_of(continued)[-2:], [("landing", "done"), ("closing", "done")])


if __name__ == "__main__":
    unittest.main()
