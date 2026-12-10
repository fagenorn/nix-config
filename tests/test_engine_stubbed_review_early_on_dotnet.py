"""Tests of the early publish and the early checks of the final review (issue 2022): the shipped `direct` and
`outline-build` procedures push the branch, open a draft pull request and start the local checks in the same step as the
review group, instead of after the review.

One whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) reads the ledger order of a
lite review that finds, a fix and a clean re-review: the `publish` child's push and draft create come after
`implemented` and before the review group, the group enters `lite-checks` beside `lite-review` and `lite-independent`
before any review outcome, the pull request is first created at the pre-review head, and the merged head is the head the
re-review passed. The full lane and the `outline-build` lanes are replayed in this process: `engine_core.replay` walks the
shipped procedure over prepared `entered` and `outcome` events (`tests/engine_route_walk.py`) and the transitions it took,
with the action it reaches, are what each test reads. The module's coverage judges the steps it names (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import engine_core
from tests.engine_fixture import AdoptedFixtures, FixtureProject
from tests.engine_guards import payloads
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import FULL_CLEAN, LITE_CLEAN, DirectWalk, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, FINDING, Landing, committing, lite_findings
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_outline_route_steps import BUILD_INPUTS, BUILT, to_the_review

TIER = "integration"  # the stubbed delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("direct.lite-publish", "direct.lite-checks", "direct.full-publish", "direct.full-checks",
          "outline-build.lite-publish", "outline-build.lite-checks", "outline-build.full-publish",
          "outline-build.full-checks", "publish.prepare", "publish.push", "publish.pushed", "publish.find-pull",
          "publish.create", "verify.early", "verify.narrowed", "direct.lite-repush",
          "direct.lite-reprove")
STEPS = StepCoverage(PROCEDURES, ("direct", "outline-build", "publish", "verify"), only=JUDGED)


def entered(events: list[dict], step: str) -> int:
    return next(index for index, event in enumerate(events) if event["event"] == "step_entered" and event["step"] == step)


class EarlyPublishTest(Landing):
    def publish_of(self, run, direct) -> object:
        return next(child for child in run.children(direct)
                    if json.loads((child / "run.json").read_text("utf-8"))["procedure"] == "publish")

    def test_the_checks_and_the_push_start_with_the_review_group_and_the_run_lands_the_reviewed_head(self):
        fix = committing("fixture/second.py", "SECOND = 2\n")
        run = self.stubbed(replies={"lite-review": lite_findings(), "lite-fix": fix,
                                    "lite-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        direct = self.child(run, "direct")
        publish = self.publish_of(run, direct)
        events = run.events(direct)
        group = entered(events, "lite-group")
        order = [(event["event"], event["step"]) for event in events[:group] if event["event"] != "run_started"]
        self.assertLess(order.index(("transition_taken", "implemented")), order.index(("call", "lite-publish")))
        self.assertLess(order.index(("call", "lite-publish")), order.index(("outcome_graded", "lite-publish")))
        self.assertEqual([(item["end"], item["run"]) for item in self.stored(direct, "lite-publish")["items"]],
                         [("done", publish.name)])
        self.assertEqual([e["step"] for e in run.events(publish) if e["event"] == "step_entered"],
                         ["prepare", "push", "pushed", "find-pull", "create"])
        outcomes = [index for index, event in enumerate(events)
                    if event["event"] == "outcome_graded" and event["step"] in ("lite-review", "lite-independent")]
        for member in ("lite-checks", "lite-review", "lite-independent"):
            self.assertGreater(entered(events, member), group)
            self.assertLess(entered(events, member), min(outcomes), member)
        self.assertEqual(self.stored(direct, "lite-checks")["verdict"], "passed")

        pre_review = self.stored(direct, "implement")["commit"]
        reviewed = self.stored(direct, "lite-fix")["commit"]
        self.assertNotEqual(pre_review, reviewed)
        self.assertEqual(self.stored(publish, "prepare")["head"], pre_review)
        self.assertEqual(self.stored(publish, "pushed")["verdict"], "pushed")
        self.assertEqual(self.stored(direct, "lite-checks")["head"], pre_review)
        self.assertEqual(self.stored(direct, "lite-rereview")["verdict"], "pass")
        commands = [line["payload"]["tool_input"]["command"] for line in payloads(run.guard_log)]
        pushes = [index for index, text in enumerate(commands) if text == f"git -C {run.fixture.root} push origin {run.branch}"]
        creates = [index for index, text in enumerate(commands) if text.startswith("gh pr create ")]
        self.assertEqual(len(creates), 1, commands)
        self.assertIn(" --draft --base main --head ", commands[creates[0]])
        self.assertLess(pushes[0], creates[0])
        merges = [text for text in commands if text.startswith("gh pr merge ")]
        self.assertEqual(len(merges), 1, merges)
        self.assertIn(f"--match-head-commit {reviewed} ", merges[0])
        self.assertEqual([(p["state"], p["isDraft"], p["headRefOid"]) for p in run.pulls()],
                         [("MERGED", False, reviewed)])

    def narrowed_run(self, fix_path: str):
        """A delivery whose `test` id covers `fixture/farewell.py` (the implementation's file) and whose `lint` id
        is unconditional, with a review fix that commits `fix_path`; returns the run and its pre-review and fix heads."""
        covers = {"test": {"when_changed": ["fixture/farewell.py"], "skip_reason": "farewell.py is unchanged"}}
        run = self.stubbed(conditions=covers, replies={
            "lite-review": lite_findings(), "lite-fix": committing(fix_path, "SECOND = 2\n"),
            "lite-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        direct, verify = self.child(run, "direct"), self.child(run, "verify")
        pre_review = self.stored(direct, "implement")["commit"]
        reviewed = self.stored(direct, "lite-fix")["commit"]
        self.assertNotEqual(pre_review, reviewed)
        self.assertEqual([e["step"] for e in run.events(verify) if e["event"] == "step_entered"],
                         ["preflight", "early", "narrowed", "round"])
        self.assertEqual(run.transitions(verify), [("preflight", "clear"), ("early", "moved"),
                                                   ("narrowed", "passed"), ("round", "passed")])
        early = self.stored(verify, "early")
        self.assertEqual((early["verdict"], early["head"], early["commit"]), ("moved", pre_review, reviewed))
        narrowed = self.stored(verify, "narrowed")
        self.assertEqual((narrowed["verdict"], narrowed["head"]), ("passed", reviewed))
        self.assertEqual([r["id"] for r in narrowed["results"]], FixtureProject.VERIFICATION)
        self.assertEqual([r["status"] for r in narrowed["results"]], ["pass", "pass"])
        self.assertEqual(self.stored(verify, "round")["head"], reviewed)
        gate = self.stored(self.attempt(run), "gate")
        self.assertEqual((gate["verdict"], gate["head"]), ("green", reviewed))
        self.assertEqual([p["headRefOid"] for p in run.pulls()], [reviewed])
        return {result["id"]: result for result in narrowed["results"]}, pre_review

    def test_a_review_fix_reruns_only_the_affected_checks_and_the_gate_waits_for_the_fix_heads_ci(self):
        results, pre_review = self.narrowed_run("fixture/second.py")

        self.assertEqual((results["lint"].get("narrowed"), results["lint"].get("base")), (True, pre_review))
        self.assertNotIn("carried_from", results["lint"])
        self.assertEqual(results["test"]["carried_from"], pre_review)
        self.assertNotIn("narrowed", results["test"])

    def test_a_review_fix_that_touches_what_a_check_covers_reruns_that_check_too(self):
        results, pre_review = self.narrowed_run("fixture/farewell.py")

        for result in results.values():
            self.assertEqual((result.get("narrowed"), result.get("base")), (True, pre_review), result)
            self.assertNotIn("carried_from", result)

    def test_no_merge_happens_on_a_head_the_review_did_not_pass(self):
        fix = committing("fixture/second.py", "SECOND = 2\n")
        new = dict(FINDING, file="fixture/second.py:1", summary="new defect")
        replies = {"lite-review": lite_findings(), "lite-fix": fix,
                   "lite-fix.2": committing("fixture/third.py", "THIRD = 3\n"),
                   "lite-rereview.1": {"verdict": "findings", "findings": [new]}}
        stopped = self.stubbed(replies={**replies, "lite-rereview.2": {
            "verdict": "findings", "findings": [dict(new, restates="round-1:1")]}})
        passed = self.stubbed(replies={**replies, "lite-rereview.2": CLEAN_REREVIEW})

        self.finish(stopped, "direct-review", "owner-decision")
        self.finish(passed, "done")

        direct = self.child(stopped, "direct")
        pre_review = self.stored(direct, "implement")["commit"]
        fixed = self.stored(direct, "lite-fix", 2)["commit"]
        self.assertNotEqual(pre_review, fixed)
        events = stopped.events(direct)
        self.assertLess(entered(events, "lite-repush"), entered(events, "lite-rereview"))
        for visit in (1, 2):
            self.assertEqual([item["end"] for item in self.stored(direct, "lite-repush", visit)["items"]], ["done"])
        self.assertFalse([text for text in self.commands(stopped) if text.startswith("gh pr merge ")])
        self.assertEqual([(p["state"], p["isDraft"]) for p in stopped.pulls()], [("OPEN", True)])
        self.assertEqual(self.pushed_tip(stopped), fixed)  # an open pull request's head is its branch's tip on origin
        merges = [text for text in self.commands(passed) if text.startswith("gh pr merge ")]
        landed = self.stored(self.child(passed, "direct"), "lite-fix", 2)["commit"]
        self.assertEqual(len(merges), 1, merges)
        self.assertIn(f"--match-head-commit {landed} ", merges[0])
        self.assertEqual([(p["state"], p["headRefOid"]) for p in passed.pulls()], [("MERGED", landed)])

    def pushed_tip(self, run) -> str:
        return run.world.git(run.fixture.root, "--git-dir", run.bare, "rev-parse", f"refs/heads/{run.branch}").strip()

    @staticmethod
    def commands(run) -> list[str]:
        return [line["payload"]["tool_input"]["command"] for line in payloads(run.guard_log)]


class EarlyReplayTest(DirectWalk):
    def test_a_sensitive_change_publishes_then_enters_the_full_group_with_the_checks_beside_the_reviews(self):
        published = self.direct(self.built(sensitive=True), reported("full-publish", "done", self.ended("done")))
        replay = self.direct(self.built(sensitive=True), self.full_group(FULL_CLEAN))

        self.assertEqual(edges_of(published)[-2:], [("implemented", "full"), ("full-publish", "done")])
        self.assertEqual((type(published.action), published.action.step), (engine_core.RunGroup, "full-group"))
        self.assertEqual([member.step for member in published.action.members],
                         ["full-review", "full-independent", "full-checks"])
        self.assertEqual(edges_of(replay)[-3:], [("full-publish", "done"), ("full-group", "pass"),
                                                 ("full-tally", "clean")])
        self.assertEqual(replay.action, engine_core.Done())


class EarlyOutlineBuildTest(DirectWalk):
    def build(self, *events: list[dict]) -> engine_core.Replay:
        return self.replay("outline-build", BUILD_INPUTS, *events)

    def test_each_outline_build_lane_publishes_then_enters_its_group_with_the_checks(self):
        lite = self.build(to_the_review(), reported("lite-publish", "done", self.ended("done")))
        sensitive = to_the_review(dict(BUILT, sensitive=True))
        full = self.build(sensitive, reported("full-publish", "done", self.ended("done")))
        before = {"lite": self.build(to_the_review()), "full": self.build(sensitive)}

        for lane, replay in (("lite", lite), ("full", full)):
            with self.subTest(lane):
                called = before[lane].action
                self.assertEqual((type(called), called.step, called.procedure),
                                 (engine_core.RunCall, f"{lane}-publish", "publish"))
                self.assertEqual([member.step for member in replay.action.members],
                                 [f"{lane}-review", f"{lane}-independent", f"{lane}-checks"])
        done_lite = self.build(to_the_review(), self.lite_group(LITE_CLEAN))
        done_full = self.build(sensitive, self.full_group(FULL_CLEAN))
        self.assertEqual(edges_of(done_lite)[-3:], [("lite-publish", "done"), ("lite-group", "pass"),
                                                    ("lite-tally", "clean")])
        self.assertEqual(edges_of(done_full)[-3:], [("full-publish", "done"), ("full-group", "pass"),
                                                    ("full-tally", "clean")])
