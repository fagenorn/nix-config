"""Scenario tests for the `look` procedure's recovery from a red check: the one fix and its review, a reviewed fix a verify
stop kept from the push, a second red read, a stale red and a pull request closed between two pushes. Each run is a
whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) over a copy of the shipped
procedures that sends a marked issue down the direct lane. The module checks the coverage of the `look` steps it
judges (`JUDGED`) from its own runs, and its runs take their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import CI_FIXING, PASSING, LookRecovery
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED, Scenario, committing
from tests.engine_stubbed_world import GREEN
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "red", "stale", "ci-fix", "ci-fixed", "ci-review", "reverify")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

RERAN = {"reply": {"status": "done", "notes": "runner lost", "tests": [], "declines": []}, "same_head": {}}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookRedCheckTest(LookRecovery):
    def test_one_red_check_in_the_look_gets_one_fix_its_review_and_a_reverified_head(self):
        run, procedures = self.asked_run(rollups=[RED, GREEN], replies=CI_FIXING)

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.in_order(self.walk(run), ("gate", "red"), ("red", "fix"), ("ci-fixed", "committed"),
                      ("ci-review", "pass"), ("prepare", "unverified"), ("reverify", "done"), ("gate", "green"),
                      ("required", "green"))
        self.assertEqual(self.count(run, "ci-fix"), 1)
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], run.origin_tip(run.branch))
        self.assertEqual(run.lock_refs(), {})

    def test_a_reviewed_ci_fix_kept_from_the_push_by_a_verify_stop_is_published_at_the_continue(self):
        broken = committing("fixture/greet.py", "def greet(name: str) -> str:\n    return 'nope'\n",
                            tests=["checks/check_greet.py"])
        run, procedures = self.asked_run(rollups=[RED, GREEN, GREEN, GREEN],
                                         replies={"ci-fix": broken, "ci-review": PASSING})
        self.stopped(run, run.deliver(procedures), "verify-fix", "owner-decision")
        self.in_order(self.walk(run), ("ci-fixed", "committed"), ("ci-review", "pass"), ("prepare", "unverified"),
                      ("reverify", "verify-fix"))
        published = run.origin_tip(run.branch)
        # the owner settles the verify stop: the fix is repaired by a commit of the worktree and retested
        original = run.world.git(run.worktree_path, "show", f"{published}:fixture/greet.py")
        (run.worktree_path / "fixture/greet.py").write_text(original, "utf-8")
        run.world.git(run.worktree_path, "commit", "-qam", "owner repair")
        repaired = run.world.git(run.worktree_path, "rev-parse", "HEAD").strip()
        run.answer("retest", {"reply": {"status": "done", "notes": "n", "tests": ["checks/check_greet.py"],
                                        "clean": True}, "same_head": {}})

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(run.origin_tip(run.branch), repaired)
        self.assertNotEqual(repaired, published)
        self.in_order(self.walk(run), ("looked", "first"), ("push", "ok"), ("answer", "needed"))
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], repaired)

    def test_a_ci_fix_that_commits_and_is_cut_by_its_wall_bound_goes_on_to_review_and_the_checks(self):
        cut = {**committing("fixture/fix.py", "FIXED = 1\n", tests=[]), "result": "max-turns"}
        run, procedures = self.asked_run(rollups=[RED, GREEN], replies={"ci-fix": cut, "ci-review": PASSING})

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.in_order(self.walk(run), ("ci-fix", "out-of-bounds"), ("ci-fixed", "committed"), ("ci-review", "pass"),
                      ("gate", "green"))
        self.assertNotIn(("ci-fix", "checks-fix"), self.walk(run))
        self.assertIn("cut by its wall bound", self.stored(self.newest(run), "ci-fixed")["notes"])

    def test_a_second_red_read_in_the_look_stops_checks_after_the_one_fix(self):
        run, procedures = self.asked_run(rollups=[RED, RED], replies=CI_FIXING)

        self.stopped(run, run.deliver(procedures), "checks", "owner-decision")

        self.assertIn(("red", "checks"), self.walk(run))
        self.assertEqual(self.count(run, "ci-fix"), 1)

    def test_a_stale_red_after_a_rerun_in_the_look_polls_once_more(self):
        run, procedures = self.asked_run(rollups=[RED], replies={
            "ci-fix": RERAN, "stale": {"verdict": "stale", "reran": [1], "notes": "n"}})

        self.stopped(run, run.deliver(procedures), "checks", "owner-decision")

        self.in_order(self.walk(run), ("ci-fixed", "unchanged"), ("red", "stale"), ("stale", "stale"))
        self.assertEqual(self.count(run, "stale"), 1)

    def test_a_pull_request_closed_between_two_pushes_stops_at_look_approve(self):
        run, procedures = self.asked_run(rollups=[RED, GREEN], forge_events=("close-pull",), replies=CI_FIXING)

        self.stopped(run, run.deliver(procedures), "look-approve", "owner-decision")

        self.assertIn(("find-pull", "closed"), self.walk(run))
        self.assertEqual(len(run.pulls()), 1)
        self.assertEqual(self.entered(run, self.newest(run)).count("create"), 1)


if __name__ == "__main__":
    unittest.main()
