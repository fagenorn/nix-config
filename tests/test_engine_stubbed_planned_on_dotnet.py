"""Tests of the planned route of the shipped `deliver` procedure: the plan, its review and its one revise.

The one whole delivery here is reference row 2 of the test pass, the blueprint route: a standard-lane issue run as a
stubbed `engine deliver` child process on the fixture project (`tests/engine_stubbed_world.py`). Every other branch is
the step that decides it, replayed in this process: `engine_core.replay` walks the shipped `deliver` and `direct`
procedures over prepared `entered` and `outcome` events (`tests/engine_planned_support.py`), the core grading the plan
review with the real `GRADERS` itself, and the prompts are the shipped `.md` prompts rendered with the arguments of
the `StartSession` action the walk reaches. The plan posted, the plan the preflight names for the implementer and the
plan comment of another run are `tests/test_issue_setup.py`'s `plan-read`, `plan-note` and `preflight`. The module
checks the coverage of the `deliver` steps it judges (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery.engine_core import RunCommand, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_plan_fixtures import (NOHUP_PLAN_TEXT, PLAN_FINDINGS, PLAN_PASS, PLAN_PASS_BLOCKED, PLAN_TASK, PLAN_TEXT,
                                        PLANNED, PLANNED_REPLIES, REVISED_PLAN_TEXT)
from tests.engine_planned_support import Planned, PlannedWalk, asked, planning_setup, revised
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import ARM_OFF, Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Scenario, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Scenario, Replayed))


JUDGED = ("start", "issue", "lane", "plan-preflight", "plan", "plan-tested", "plan-read", "plan-review",
          "plan-graded", "plan-revise", "replan-tested", "plan-reread", "plan-rereview", "plan-regraded", "plan-note", "plan-revised-note",
          "direct-lane", "verification", "look-gate", "looking", "land-gate", "landing", "closing")
STEPS = StepCoverage(PROCEDURES, ("deliver",), only=JUDGED)


class PlannedRouteTest(Planned):
    def test_a_standard_issue_walks_plan_review_direct_verify_landing_to_done_with_the_plan_as_the_brief(self):
        run = self.stubbed(body=self.STANDARD, replies=PLANNED_REPLIES)

        self.finish(run, "done")

        self.assertEqual(run.transitions(run.runs()[0]),
                         [("start", "done"), ("issue", "read"), ("lane", "standard"), ("plan-preflight", "clear"),
                          ("plan", "planned"), ("plan-tested", "tested"), ("plan-read", "read"),
                          ("plan-review", "pass"),
                          ("plan-graded", "clean"), ("plan-note", "posted"), ("stack-sync-build", "free"),
                          ("review-arm", "off"), ("direct-lane", "done"), ("stack-sync-verify", "free"), ("verification", "done"), ("look-gate", "unmarked"), ("land-gate", "free"), ("landing", "done"),
                          ("closing", "done")])
        self.assertEqual(self.keys(run), ["plan", "plan-review", "implement", "lite-review"])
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


class PlannedBranchTest(PlannedWalk):
    def test_a_plan_review_with_findings_gets_exactly_one_revise_and_the_revised_plan_briefs_the_implementer(self):
        review = asked(PLAN_FINDINGS)
        opened = reported("open-findings", "read", {"findings": [PLAN_FINDINGS["findings"][0]]})
        revise = reported("plan-revise", "planned", {"task_numbers": [1], "tasks": [PLAN_TASK], "declines": []})
        reread = reported("plan-reread", "read", {"text": REVISED_PLAN_TEXT, "digest": "d2"})

        synced = self.deliver(review, revised(PLAN_PASS), reported("plan-revised-note", "posted"))
        self.assertEqual(synced.action.step, "stack-sync-build", "the blocker is synced in before the lane starts")
        replay = self.deliver(review, revised(PLAN_PASS), reported("plan-revised-note", "posted"),
                              reported("stack-sync-build", "free", {"verdict": "free"}))

        self.assertEqual(self.edges(replay)[3:16],
                         [("plan-preflight", "clear"), ("plan", "planned"), ("plan-tested", "tested"),
                          ("plan-read", "read"), ("plan-review", "findings"), ("plan-graded", "findings"),
                          ("open-findings", "read"), ("plan-revise", "planned"), ("replan-tested", "tested"),
                          ("plan-reread", "read"), ("plan-rereview", "pass"), ("plan-regraded", "clean"),
                          ("plan-revised-note", "posted")])
        self.assertIn("task 1 names no proving test", self.prompt_of(self.deliver(review, opened), "plan-revise"))
        self.assertIn(REVISED_PLAN_TEXT, self.prompt_of(self.deliver(review, opened, revise, reread), "plan-rereview"))
        self.assertIsInstance(replay.action, RunCommand)
        self.assertEqual(replay.action.step, "review-arm")
        brief = self.implementer_brief(REVISED_PLAN_TEXT)
        self.assertIn(f"BEGIN APPROVED PLAN\n{REVISED_PLAN_TEXT}\nEND APPROVED PLAN", brief)
        self.assertNotIn(PLAN_TEXT, brief)

    def test_a_pass_verdict_carrying_a_blocking_finding_is_revised_not_posted(self):
        replay = self.deliver(asked(PLAN_PASS_BLOCKED), revised(PLAN_PASS), reported("plan-revised-note", "posted"))

        edges = self.edges(replay)
        self.assertEqual(edges[edges.index(("plan-review", "pass")) + 1], ("plan-graded", "findings"))
        self.assertNotIn(("plan-note", "posted"), edges)
        self.assertIn(("plan-revised-note", "posted"), edges)

    def test_a_plan_whose_task_numbers_pick_a_task_its_tasks_do_not_hold_is_refused_before_each_review(self):
        stopped = Stop("plan-refused", "owner-decision", "open-findings")
        first = self.deliver(planning_setup() + reported("plan", "planned", dict(PLANNED, task_numbers=[1], tasks=[])))

        self.assertEqual(first.action, stopped)
        self.assertEqual(self.edges(first)[-1], ("plan-tested", "untested"))

        revised_mismatch = reported("plan-revise", "planned", dict(PLANNED, task_numbers=[1], tasks=[], declines=[]))
        second = self.deliver(asked(PLAN_FINDINGS), reported("open-findings", "read", {"findings": []}), revised_mismatch)

        self.assertEqual(second.action, stopped)
        self.assertEqual(self.edges(second)[-1], ("replan-tested", "untested"))

    def test_a_pass_re_review_carrying_a_blocking_finding_is_refused_and_builds_nothing(self):
        replay = self.deliver(asked(PLAN_FINDINGS), revised(PLAN_PASS_BLOCKED))

        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "open-findings"))
        self.assertNotIn("direct-lane", [step for step, _ in self.edges(replay)])

    def test_a_marked_issue_plans_on_the_standard_lane_and_stops_at_awaiting_look(self):
        replay = self.deliver(asked(PLAN_PASS, marked=True), reported("plan-note", "posted"),
                              reported("stack-sync-build", "free", {"verdict": "free"}),
                              reported("review-arm", "off", ARM_OFF),
                              reported("direct-lane", "done", self.ended("done")),
                              reported("stack-sync-verify", "free", {"verdict": "free"}),
                              reported("verification", "done", self.ended("done")),
                              reported("looking", "awaiting-look", self.ended("awaiting-look")))

        transitions = self.edges(replay)
        walked = [edge for edge in transitions if edge in (
            ("lane", "standard"), ("plan-note", "posted"), ("review-arm", "off"), ("direct-lane", "done"), ("verification", "done"),
            ("look-gate", "marked"))]
        self.assertEqual(walked, [("lane", "standard"), ("plan-note", "posted"), ("review-arm", "off"), ("direct-lane", "done"),
                                  ("verification", "done"), ("look-gate", "marked")])
        self.assertEqual(transitions[-1], ("looking", "awaiting-look"))
        self.assertEqual(replay.action, Stop("awaiting-look", "owner-look", "looking"))

    def test_a_plan_that_mentions_the_detach_command_briefs_the_implementer(self):
        self.assertIn(f"BEGIN APPROVED PLAN\n{NOHUP_PLAN_TEXT}\nEND APPROVED PLAN",
                      self.implementer_brief(NOHUP_PLAN_TEXT))


if __name__ == "__main__":
    unittest.main()
