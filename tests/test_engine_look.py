"""Scenario tests for the `look` procedure's first stop and the owner's answers: a marked delivery stops at
`awaiting-look` with an open pull request, and a continue reads the owner's answer first. Each run is a whole stubbed
`engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that
sends a marked issue down the direct lane (`marked_on_the_direct_lane`). The module checks the coverage of the `look`
steps it judges (`JUDGED`) from its own runs, and its runs take their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import subprocess
import sys
import unittest

from agent_tools.delivery import look_marker
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import ASKED, FIXING, LookRun
from tests.engine_procedure_copies import PROCEDURES, marked_on_the_direct_lane
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "reread", "reasked", "owner-fix", "owner-fixed", "owner-review",
          "owner-graded", "reverify")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookTest(LookRun):
    def test_a_marked_issue_stops_at_awaiting_look_with_an_open_pull_request_and_nothing_merged(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures = marked_on_the_direct_lane(run.tmp)

        done = run.deliver(procedures)

        self.stopped(run, done, "awaiting-look", "owner-look")
        look = self.child(run, "look")
        seen = self.stored(look, "answer")
        pull = run.pulls()[0]
        self.assertEqual((seen["verdict"], seen["pr"], seen["head"]),
                         ("needed", pull["number"], run.origin_tip(run.branch)))
        self.assertEqual(pull["state"], "OPEN")
        self.assertFalse(self.merged(run, seen["head"]))
        transitions = run.transitions(look)
        for edge in (("looked", "first"), ("gate", "green"), ("required", "green")):
            self.assertIn(edge, transitions)
        self.assertIn(("look-gate", "marked"), run.transitions(run.runs()[0]))
        self.assertEqual(set(self.entered(run, look)),
                         {"renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened",
                          "gate", "required", "probe", "answer"})
        self.assertEqual(run.lock_refs(), {})

    def test_a_continue_with_no_approval_starts_no_session_and_one_after_an_approval_merges(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures, pr, h1 = self.asked(run)
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(len(run.launches()), launched)
        self.assertEqual(run.transitions(self.newest(run)), ASKED)
        self.assertEqual(len(run.runs()), 1)
        self.assertEqual(self.entered(run, run.runs()[0]).count("verification"), 1)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        run.post_comment(look_marker.approval_body(run.issue, pr, h1, "approved", "m1"))

        done = run.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        pull = run.pulls()[0]
        self.assertEqual(pull["state"], "MERGED")
        self.assertEqual(pull["headRefOid"], h1)
        self.assertTrue(self.merged(run, h1))
        transitions = run.transitions(run.runs()[0])
        self.assertIn(("looking", "done"), transitions)
        self.assertIn(("landing", "done"), transitions)

    def test_a_continue_with_the_base_moved_and_no_answer_starts_no_session(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures, _, h1 = self.asked(run)
        run.commit_to_main("fixture/elsewhere.txt", "x\n")
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(len(run.launches()), launched)
        self.assertEqual(run.transitions(self.newest(run)), ASKED)
        self.assertEqual(run.origin_tip(run.branch), h1)

    def test_a_changes_answer_makes_one_fix_one_review_and_a_second_awaiting_look_at_the_new_head(self):
        run = self.stubbed(body=LOOK_BODY, replies=FIXING)
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(self.keys(run).count("owner-fix"), 1)
        self.assertEqual(self.keys(run).count("owner-review"), 1)
        self.assertIn("greet in French too", self.launch(run, "owner-fix")["prompt"])
        h2 = run.origin_tip(run.branch)
        self.assertNotEqual(h2, h1)
        look = self.newest(run)
        seen = self.stored(look, "answer")
        self.assertEqual(seen["head"], h2)
        self.assertIsNone(seen["answer"])
        fix = self.stored(look, "owner-fix")
        listed = subprocess.run([REAL_GIT, "-C", run.bare, "log", "--format=%H", f"{h1}..{h2}"],
                                capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(listed, [fix["commit"]])
        self.assertEqual(len(run.pulls()), 1)
        pull = run.pulls()[0]
        self.assertEqual((pull["number"], pull["state"]), (pr, "OPEN"))
        transitions = run.transitions(look)
        walk = [("reread", "needed"), ("reasked", "changes"), ("owner-fixed", "committed"), ("owner-review", "pass"),
                ("owner-graded", "clear"), ("prepare", "unverified"), ("reverify", "done"), ("push", "ok"),
                ("answer", "needed")]
        cursor = 0
        for edge in transitions:
            if cursor < len(walk) and edge == walk[cursor]:
                cursor += 1
        self.assertEqual(cursor, len(walk), transitions)

    def test_a_fix_answer_runs_one_fix_and_the_helpers_verdict_decides_the_moved_head(self):
        run = self.stubbed(body=LOOK_BODY, replies=FIXING)
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1, answer="fix", words="make it bold")

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(self.keys(run).count("owner-fix"), 1)
        self.assertEqual(self.keys(run).count("owner-review"), 1)
        h2 = run.origin_tip(run.branch)
        self.assertNotEqual(h2, h1)
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], h2)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        self.assertFalse(self.merged(run, h2))


if __name__ == "__main__":
    unittest.main()
