"""Scenario tests for the planned route of the shipped `deliver` procedure: the plan, its review and its one revise,
each run as a whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks
the coverage of the `deliver` steps it judges (`JUDGED`)."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_plan_fixtures import (NOHUP_PLAN_TEXT, PLAN_PASS_BLOCKED, PLAN_TEXT, PLANNED, PLANNED_REPLIES,
                                        REVISED_PLAN_TEXT, REVISED_REPLIES, plan_file)
from tests.engine_planned_support import Planned
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("start", "issue", "lane", "plan-preflight", "plan", "plan-read", "plan-review", "plan-graded",
          "plan-revise", "plan-reread", "plan-rereview", "plan-regraded", "plan-note", "plan-revised-note",
          "direct-lane", "verification", "look-gate", "looking", "landing", "closing")
STEPS = StepCoverage(PROCEDURES, ("deliver",), only=JUDGED)


class PlannedRouteTest(Planned):
    def test_a_standard_issue_walks_plan_review_direct_verify_landing_to_done_with_the_plan_as_the_brief(self):
        run = self.stubbed(body=self.STANDARD, replies=PLANNED_REPLIES)

        self.finish(run, "done")

        self.assertEqual(run.transitions(run.runs()[0]),
                         [("start", "done"), ("issue", "read"), ("lane", "standard"), ("plan-preflight", "clear"),
                          ("plan", "planned"), ("plan-read", "read"), ("plan-review", "pass"),
                          ("plan-graded", "clean"), ("plan-note", "posted"), ("direct-lane", "done"),
                          ("verification", "done"), ("look-gate", "unmarked"), ("landing", "done"),
                          ("closing", "done")])
        self.assertEqual(self.keys(run), ["applies", "plan", "plan-review", "implement", "lite-review"])
        self.assertIn(str(run.worktree_path), self.launch(run, "plan")["prompt"])
        self.assertIn(PLAN_TEXT, self.launch(run, "plan-review")["prompt"])
        self.assertIn(PLAN_TEXT, self.launch(run, "implement")["prompt"])
        self.assertIn(f"BEGIN APPROVED PLAN\n{PLAN_TEXT}\nEND APPROVED PLAN", self.launch(run, "implement")["prompt"])
        self.assertFalse(run.worktree_path.exists())
        pulls = run.pulls()
        self.assertEqual([p["state"] for p in pulls], ["MERGED"])
        self.assertEqual(run.origin_tip("main"), pulls[0]["mergeCommit"]["oid"])
        self.assertEqual(len(run.runs()), 1)
        self.assertEqual(len([c for c in run.children(run.runs()[0])
                              if json.loads((c / "run.json").read_text("utf-8"))["procedure"] == "direct"]), 1)

    def test_a_plan_review_with_findings_gets_exactly_one_revise_and_the_revised_plan_briefs_the_implementer(self):
        run = self.stubbed(body=self.STANDARD, replies=REVISED_REPLIES)

        self.finish(run, "done")

        self.assertEqual(self.keys(run), ["applies", "plan", "plan-review", "plan-revise", "plan-rereview",
                                          "implement", "lite-review"])
        self.assertIn("task 1 names no proving test", self.launch(run, "plan-revise")["prompt"])
        self.assertIn(REVISED_PLAN_TEXT, self.launch(run, "plan-rereview")["prompt"])
        brief = self.launch(run, "implement")["prompt"]
        self.assertIn(REVISED_PLAN_TEXT, brief)
        self.assertNotIn(PLAN_TEXT, brief)
        self.assertEqual(run.transitions(run.runs()[0])[3:14],
                         [("plan-preflight", "clear"), ("plan", "planned"), ("plan-read", "read"),
                          ("plan-review", "findings"), ("plan-graded", "findings"), ("open-findings", "read"),
                          ("plan-revise", "planned"),
                          ("plan-reread", "read"), ("plan-rereview", "pass"), ("plan-regraded", "clean"),
                          ("plan-revised-note", "posted")])

    def test_a_pass_verdict_carrying_a_blocking_finding_is_revised_not_posted(self):
        run = self.stubbed(body=self.STANDARD, replies={**REVISED_REPLIES, "plan-review": PLAN_PASS_BLOCKED})

        self.finish(run, "done")

        self.assertEqual(self.keys(run)[:5], ["applies", "plan", "plan-review", "plan-revise", "plan-rereview"])
        self.assertIn(("plan-graded", "findings"), run.transitions(run.runs()[0]))
        self.assertNotIn(("plan-note", "posted"), run.transitions(run.runs()[0]))

    def test_a_pass_re_review_carrying_a_blocking_finding_is_refused_and_builds_nothing(self):
        run = self.stubbed(body=self.STANDARD, replies={**REVISED_REPLIES, "plan-rereview": PLAN_PASS_BLOCKED})

        self.finish(run, "plan-refused", "owner-decision")

        self.assertEqual(run.pulls(), [])
        self.assertEqual(self.branch_commits(run), [])

    def test_a_marked_issue_plans_on_the_standard_lane_and_stops_at_awaiting_look(self):
        run = self.stubbed(body=LOOK_BODY, replies=PLANNED_REPLIES)

        done = run.deliver()

        self.stopped(run, done, "awaiting-look", "owner-look")
        transitions = run.transitions(run.runs()[0])
        walked = [edge for edge in transitions if edge in (
            ("lane", "standard"), ("plan-note", "posted"), ("direct-lane", "done"), ("verification", "done"),
            ("look-gate", "marked"))]
        self.assertEqual(walked, [("lane", "standard"), ("plan-note", "posted"), ("direct-lane", "done"),
                                  ("verification", "done"), ("look-gate", "marked")])
        self.assertEqual(transitions[-1], ("looking", "awaiting-look"))
        self.assertEqual(self.keys(run)[:3], ["applies", "plan", "plan-review"])
        self.assertEqual([pull["state"] for pull in run.pulls()], ["OPEN"])
        seen = self.stored(self.child(run, "look"), "answer")
        head = run.origin_tip(run.branch)
        self.assertEqual((seen["verdict"], seen["head"]), ("needed", head))
        self.assertNotEqual(subprocess.run([REAL_GIT, "-C", run.bare, "merge-base", "--is-ancestor", head, "main"],
                                           check=False).returncode, 0)

    def test_a_plan_that_mentions_nohup_is_posted_and_briefs_the_implementer(self):
        replies = {**PLANNED_REPLIES, "plan": {"reply": PLANNED, "leave": plan_file(NOHUP_PLAN_TEXT)}}
        run = self.stubbed(body=self.STANDARD, replies=replies)

        self.finish(run, "done")

        self.assertIn(NOHUP_PLAN_TEXT, self.launch(run, "implement")["prompt"])


if __name__ == "__main__":
    unittest.main()
