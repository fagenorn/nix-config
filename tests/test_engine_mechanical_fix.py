"""Contract tests for the mechanical-fix trial switch (#2486): a fix's own review is replaced by the skipped-test lint.

`mechanical-fix lint` judges the branch against its merge base with the skipped-test enforcer alone (B23): a rise is
`rose` with one finding per added skip, no rise is `held`.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_trials, land_tally, mechanical_fix, verify_rounds

from .engine_land_replay import (BASE, CONFLICTED, FIXING, H1, H2, H3, PASS, RED, RESOLVED, LandReplay,
                                 document as land_document, fix_reply as land_fix_reply, published, republished)
from .engine_look_support import FIRST_READ, HEAD, LOOK, PLACED, WORKTREE, Replayed as LookReplayed, edges_of, step_argv
from .engine_procedure_copies import PROCEDURES
from .engine_step_coverage import StepCoverage
from agent_tools.delivery.engine_core import Done, Stop

from .engine_verify_replay import (FIRST, FOUND, PASSED_REVIEW, SECOND, START, VERIFY_ROUND, Verification, fix_reply,
                                   prompt_of, replayed_case)
from .land_ledger_support import AT
from .never_rise_world import commit_all, git, mark_base, repo, write
from .test_verify_rounds import document

TIER = "integration"  # the lint compares two committed revisions, so the case builds a small git world

STEPS = StepCoverage(PROCEDURES, ("verify", "land-attempt", "look"),
                     only=("fix-lint", "lint-narrowing", "land-attempt.ci-mechanical", "land-attempt.merge-mechanical",
                           "look.ci-mechanical", "look.merge-mechanical"))
Replayed = replayed_case(STEPS)
ON = {**engine_trials.read({}), "mechanical-fix": True}
OFF = engine_trials.read({})
HELD = {"verdict": "held", "findings": []}
SKIP = {"severity": "important", "file": "tests/test_a.py", "failing_input": "B23",
        "summary": "the fix adds a skipped test at tests/test_a.py:7; make it run or delete it"}
ROSE = {"verdict": "rose", "findings": [SKIP]}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Replayed, LandReplay, LookReplayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Replayed, LandReplay, LookReplayed))


RUNNING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(1, 1)\n"
SKIPPED = RUNNING + "\n    @unittest.skip('later')\n    def test_two(self):\n        self.assertEqual(1, 1)\n"
ADDED = RUNNING + "\n    def test_two(self):\n        self.assertEqual(1, 1)\n"


def lint(root) -> dict:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mechanical_fix.main(["lint", "--worktree-path", str(root), "--integration-branch", "main"])
    return json.loads(out.getvalue())


def world(tmp, name, fixed_text):
    """A repository whose `origin/main` holds one running test and whose branch commits `fixed_text` over it."""
    (Path(tmp) / name).mkdir()
    root = repo(Path(tmp) / name)
    write(root, "tests/test_a.py", RUNNING)
    commit_all(root, "base")
    mark_base(root)
    git(root, "checkout", "-q", "-b", "fix")
    write(root, "tests/test_a.py", fixed_text)
    commit_all(root, "fix")
    return root


class LintCommandTest(unittest.TestCase):
    def test_a_fix_adding_a_skip_marker_rises_against_the_merge_base_and_one_without_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            rose = lint(world(tmp, "rose", SKIPPED))
            held = lint(world(tmp, "held", ADDED))

        self.assertEqual(rose["verdict"], "rose")
        self.assertEqual([(f["file"], f["failing_input"], f["severity"]) for f in rose["findings"]],
                         [("tests/test_a.py", "B23", "important")])
        self.assertIn("skip", rose["findings"][0]["summary"])
        self.assertEqual(held["verdict"], "held")
        self.assertEqual(held["findings"], [])


    def test_a_bare_suppression_of_another_rule_is_no_skipped_test_and_holds(self):
        marker = "suppress" + "-standard:B5"
        with tempfile.TemporaryDirectory() as tmp:
            answer = lint(world(tmp, "other", ADDED + f"\n\n# {marker}\n"))

        self.assertEqual(answer, {"verdict": "held", "findings": []})


class Switched:
    """A delivery whose every run recorded `trials` on its first event, as the engine writes it."""

    trials = ON

    def run_of(self, procedure, **members):
        run = super().run_of(procedure, **members)
        engine_ledger.append_event(run, {"event": "run_started", "at": AT, "trials": self.trials})
        return run


class VerifyWalk(Switched, Verification, Replayed):
    def failed_fix(self, commit: str = FIRST) -> dict:
        """A verify run's failed read, the round that sends it to a fix, and that fix."""
        self.failed_verification()
        self.read_round()
        return self.fix_checked(START, commit)

    def fix_checked(self, start: str, commit: str) -> dict:
        """A fix that records no test, whose range the real `verify-rounds fix-range` reads: the answer of `ws-check`."""
        self.report("fix", "done", fix_reply(start, commit, tests=[]))
        self.report("fixed", "done")
        check = verify_rounds.fix_range(str(self.repo), START, self.holder)
        return self.report("ws-check", check["verdict"], check)

    def rerun_passed(self, commit: str = FIRST) -> None:
        self.report("rerun", "passed", document("passed", head=commit))
        self.continued("round")


class VerifyRoundTest(VerifyWalk):
    def test_with_the_switch_on_a_failed_check_fix_goes_to_the_rerun_and_the_lint_with_no_fix_review_or_retest_session(self):
        check = self.failed_fix()
        self.report("fix-lint", "held", HELD)
        self.report("lint-narrowing", "rerun-failed-only")
        self.rerun_passed()

        landed = self.read_round()

        self.assertEqual(check["verdict"], "mechanical")
        self.assertEqual(landed["verdict"], "passed")
        history = self.history()
        self.assertEqual(history[history.index(("ws-check", "mechanical")):],
                         [("ws-check", "mechanical"), ("fix-lint", "held"), ("lint-narrowing", "rerun-failed-only"),
                          ("rerun", "passed"), ("round", "passed")])
        self.assertEqual(self.sessions(*self.walked), [("fix", 1)])
        self.assertEqual(self.halts(), [VERIFY_ROUND])

    def test_with_the_switch_on_a_fix_the_lint_never_judged_is_still_retested(self):
        self.failed_fix()
        self.rerun_passed()

        retest = self.read_round()

        self.assertEqual((retest["verdict"], retest["start_head"]), ("retest", START))

    def test_with_the_switch_on_an_untested_fix_of_a_review_finding_is_still_retested(self):
        self.failed_verification()
        self.read_round()
        self.fixed(FIRST, FOUND)
        self.continued("round")
        self.read_round()
        check = self.fix_checked(FIRST, SECOND)
        self.report("fix-review", "pass", PASSED_REVIEW)
        self.report("narrowing", "rerun-failed-only")
        self.rerun_passed(SECOND)

        retest = self.read_round()

        self.assertEqual((check["verdict"], retest["verdict"]), ("unread", "retest"))
        self.assertEqual(retest["start_head"], START)

    def test_with_the_switch_on_a_fix_that_adds_a_skipped_test_fails_the_round_and_the_run_does_not_land(self):
        self.failed_fix()
        self.report("fix-lint", "rose", ROSE)
        self.report("lint-narrowing", "findings")
        self.continued("round")

        again = self.read_round()

        problem = {"id": "skipped-test-lint", "status": "finding", "summary": SKIP["summary"], "file": SKIP["file"],
                   "failing_input": "B23", "kind": "", "reran": False}
        self.assertEqual((again["verdict"], again["problems"][-1]), ("fix", problem))
        second = self.replay(*self.walked).action
        self.assertEqual((second.step, second.visit), ("fix", 2))
        self.assertIn(SKIP["summary"], prompt_of(second))
        self.fix_checked(FIRST, SECOND)
        self.report("fix-lint", "rose", ROSE)
        self.report("lint-narrowing", "findings")
        self.continued("round")

        spent = self.read_round()

        self.assertEqual(spent["verdict"], "review-spent")
        self.assertEqual(spent["named"], [{"finding": f"review: {SKIP['file']}", "restates": "round 2"}])
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Stop("verify-fix-review", "owner-decision", "checks"))
        self.assertNotEqual(result.action, Done())
        self.assertEqual(self.halts(), [VERIFY_ROUND, VERIFY_ROUND])
        self.assertEqual([step for step, _ in self.sessions(*self.walked)], ["fix", "fix"])
        self.assertEqual(self.history()[-2:], [("lint-narrowing", "findings"), ("round", "review-spent")])


class VerifyRoundOffTest(VerifyWalk):
    trials = OFF

    def test_with_the_switch_off_the_same_fix_is_reviewed_and_then_retested(self):
        check = self.failed_fix()
        self.report("fix-review", "pass", PASSED_REVIEW)
        self.report("narrowing", "rerun-failed-only")
        self.rerun_passed()

        retest = self.read_round()

        self.assertEqual((check["verdict"], retest["verdict"]), ("unread", "retest"))
        history = self.history()
        self.assertEqual(history[history.index(("ws-check", "unread")):][:4],
                         [("ws-check", "unread"), ("fix-review", "pass"), ("narrowing", "rerun-failed-only"),
                          ("rerun", "passed")])
        self.assertEqual(history[-1], ("round", "retest"))
        self.assertEqual(self.sessions(*self.walked)[:2], [("fix", 1), ("fix-review", 1)])
        self.assertEqual(self.replay(*self.walked).action.step, "retest")
        self.assertNotIn(("fix-lint", "held"), history)


def red_read(verdict: str) -> tuple:
    return "red", verdict, {"verdict": verdict, "failing": ["Fixture Checks"], "behind": False}


# a red required check read at H1, then the fix session that committed H3 on it, as the landing route walks them
RED_FIX = [("probe", "clean"), RED, red_read("fix"), ("unrelated", "related"), ("fix-unlock", "released"),
           ("ci-fix", "done", land_fix_reply(H1, H3))]
CI_FIXED = {"verdict": "committed", "start_head": H1, "commit": H3, "notes": "n"}


H4 = "4" * 40  # the commit of a merge fix made on the merge a sync review found findings in
MERGE_FIX = land_fix_reply(H2, H4)
MERGE_FIXING = [*published(), *CONFLICTED, *RESOLVED, *FIXING, ("merge-fix", "done", MERGE_FIX)]


class LandWalk(Switched, LandReplay):
    steps = STEPS

    def fix_world(self, fixed: bool = True) -> tuple[Path, str, str]:
        """A worktree whose tip is one commit on `head`, as a fix session leaves it, or `head` itself when the fix made no
        commit: (worktree, head, tip)."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = repo(tmp)
        write(root, "a.txt", "a\n")
        commit_all(root, "base")
        head = git(root, "rev-parse", "HEAD").strip()
        if fixed:
            write(root, "a.txt", "b\n")
            commit_all(root, "fix")
        return root, head, git(root, "rev-parse", "HEAD").strip()

    def merge_fixed_in_world(self, fixed: bool = True) -> dict:
        """What the shipped `merge-fixed` step answers over a merge fix that did, or did not, commit in a real worktree."""
        worktree, head, tip = self.fix_world(fixed)
        where = {"prepare.worktree_path": str(worktree), "prepare.integration_branch": "main", "merge-of.head": head}
        return self.merge_fixed(land_fix_reply(head, tip), **where)

    def fixed(self, reply_step: str = "ci-fix") -> dict:
        """What the shipped `ci-fixed` step's `landing fixed --holder` answers over a committed `reply_step` reply."""
        worktree, head, tip = self.fix_world()
        holder = self.ledger([(reply_step, "done", land_fix_reply(head, tip))])
        return self.command("land-attempt", "ci-fixed", holder,
                            **{"prepare.worktree_path": str(worktree), "expect.head": head})

    def merge_fixed(self, reply: dict = MERGE_FIX, **where) -> dict:
        """What the shipped `merge-fixed` step's `landing fixed --holder` answers over a `merge-fix` reply."""
        values = {f"merge-fix.{name}": value for name, value in reply.items()}
        return self.command("land-attempt", "merge-fixed", self.ledger([*MERGE_FIXING[:-1], ("merge-fix", "done", reply)]),
                            **{"merge-of.head": H2, **values, **where})


class LandingRouteTest(LandWalk):
    def test_with_the_switch_on_a_red_required_check_fix_goes_to_the_lint_and_expect_with_no_ci_review(self):
        steps = [*published(), *RED_FIX, ("ci-fixed", "mechanical", {**CI_FIXED, "verdict": "mechanical"}),
                 ("ci-mechanical", "held", HELD), *republished(H3)]

        result = self.attempt(*steps)

        self.assertEqual(self.fixed()["verdict"], "mechanical")
        self.assertEqual(self.fixed("answer-fix")["verdict"], "committed")  # an owner answer's fix is reviewed as ever
        self.assert_in_order(edges_of(result), ("ci-fixed", "mechanical"), ("ci-mechanical", "held"),
                             ("expect", "clean"), ("push", "ok"))
        self.assertNotIn("ci-review", {step for step, _ in edges_of(result)})
        self.assertEqual(self.sessions(*steps), [("ci-fix", 1)])
        fixed = [("ci-fix", "done", land_fix_reply(H1, H3)), ("ci-fixed", "mechanical", CI_FIXED)]
        self.assertTrue(land_tally.unreviewed(self.ledger(fixed)))
        passed = self.ledger([*fixed, ("ci-mechanical", "held", HELD), ("expect", "clean", {"head": H3})])
        self.assertFalse(land_tally.unreviewed(passed))
        self.assertEqual(land_tally.synced_head(passed), H3)

    def test_with_the_switch_on_a_merge_fix_naming_a_commit_the_worktree_lacks_is_not_done_and_stays_off_the_lint(self):
        worktree, head, _ = self.fix_world()
        where = {"prepare.worktree_path": str(worktree), "prepare.integration_branch": "main", "merge-of.head": head}

        absent = self.merge_fixed(land_fix_reply(head, "9" * 40), **where)

        self.assertEqual((absent["verdict"], self.merge_fixed_in_world()["verdict"]), ("not-done", "mechanical"))

    def test_with_the_switch_on_a_committed_merge_fix_goes_to_the_lint_and_expect_with_no_rereview(self):
        answer = self.merge_fixed_in_world()
        steps = [*MERGE_FIXING, ("merge-fixed", answer["verdict"], answer), ("merge-mechanical", "held", HELD),
                 *republished(H4)]

        result = self.attempt(*steps)

        self.assertEqual(answer, {"verdict": "mechanical"})
        self.assertEqual(self.merge_fixed_in_world(fixed=False)["verdict"], "unchanged")  # no commit: re-reviewed as ever
        self.assert_in_order(edges_of(result), ("merge-fixed", "mechanical"), ("merge-mechanical", "held"),
                             ("expect", "clean"), ("push", "ok"))
        self.assertNotIn("merge-rereview", {step for step, _ in edges_of(result)})
        self.assertEqual(self.sessions(*steps), [("resolve", 1), ("merge-review", 1), ("merge-fix", 1)])
        fixed = [*RESOLVED, *FIXING, ("merge-fix", "done", MERGE_FIX), ("merge-fixed", "mechanical", answer)]
        self.assertTrue(land_tally.unreviewed(self.ledger(fixed)))
        self.assertEqual(land_tally.unpassed_merges(self.ledger(fixed)), [H3])
        passed = self.ledger([*fixed, ("merge-mechanical", "held", HELD), ("expect", "clean", {"head": H4})])
        self.assertFalse(land_tally.unreviewed(passed))
        self.assertEqual(land_tally.unpassed_merges(passed), [])
        self.assertEqual(land_tally.synced_head(passed), H4)


class LandingRouteOffTest(LandWalk):
    trials = OFF

    def test_with_the_switch_off_the_same_fix_is_committed_and_reviewed_by_the_ci_review(self):
        steps = [*published(), *RED_FIX, ("ci-fixed", "committed", CI_FIXED), ("ci-review", "pass", PASS),
                 *republished(H3)]

        result = self.attempt(*steps)

        self.assertEqual(self.fixed()["verdict"], "committed")
        self.assert_in_order(edges_of(result), ("ci-fixed", "committed"), ("ci-review", "pass"), ("expect", "clean"))
        self.assertEqual(self.sessions(*steps), [("ci-fix", 1), ("ci-review", 1)])


class MergeRouteOffTest(LandWalk):
    trials = OFF

    def test_with_the_switch_off_the_same_merge_fix_is_committed_and_re_reviewed(self):
        answer = self.merge_fixed()
        steps = [*MERGE_FIXING, ("merge-fixed", answer["verdict"], answer), ("merge-rereview", "pass", PASS),
                 *republished(H4)]

        result = self.attempt(*steps)

        self.assertEqual(answer, {"verdict": "committed"})
        self.assert_in_order(edges_of(result), ("merge-fixed", "committed"), ("merge-rereview", "pass"),
                             ("expect", "clean"))
        self.assertEqual(self.sessions(*steps)[-2:], [("merge-fix", 1), ("merge-rereview", 1)])


STOPPED = "look-answered"
MECHANICAL = {**CI_FIXED, "start_head": HEAD, "verdict": "mechanical"}
MERGE_MECHANICAL = {"verdict": "mechanical"}
MERGE_FINDING = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
LOOK_CI_FIX = ("ci-fix", "done", land_fix_reply(HEAD, H3))
# a red required check read in a look run and the fix session that committed on it
LOOK_RED = [*FIRST_READ, ("gate", "red", {"verdict": "red", "failing": ["Fixture Checks"]}),
            ("red", "fix", {"verdict": "fix", "failing": ["Fixture Checks"]}), LOOK_CI_FIX]
# a conflict the look resolved, whose merge a review found findings in, and the merge fix that committed on it
LOOK_MERGE = [FIRST_READ[0], FIRST_READ[1], *FIRST_READ[2:], ("gate", "green"), ("required", "green"),
              ("probe", "conflicted"), ("presync", "conflicted"), ("resolve", "done"),
              ("merge-of", "review", {"merge_commit": "d" * 40, "head": HEAD}),
              ("merge-review", "findings", {"verdict": "findings", "findings": [MERGE_FINDING]}),
              ("merge-fixes", "fix"), ("merge-fix", "done", land_fix_reply(HEAD, H3))]


class LookRouteTest(LookReplayed):
    steps = STEPS

    def test_with_the_switch_on_the_look_routes_ci_and_merge_fixes_through_the_lint_back_to_prepare(self):
        ci = self.walk("look", *LOOK_RED, ("ci-fixed", "mechanical", MECHANICAL), ("ci-mechanical", "held", HELD))
        merge = self.walk("look", *LOOK_MERGE, ("merge-fixed", "mechanical", MERGE_MECHANICAL), ("merge-mechanical", "held", HELD))

        self.assertEqual((ci.action.step, merge.action.step), ("prepare", "prepare"))
        self.in_order(edges_of(ci), ("ci-fixed", "mechanical"), ("ci-mechanical", "held"))
        self.in_order(edges_of(merge), ("merge-fixed", "mechanical"), ("merge-mechanical", "held"))
        self.assertEqual(self.sessions("look", *LOOK_RED, ("ci-fixed", "mechanical", MECHANICAL), ("ci-mechanical", "held", HELD))[-1:],
                         [("ci-fix", 1)])
        self.assertEqual(self.sessions("look", *LOOK_MERGE, ("merge-fixed", "mechanical", MERGE_MECHANICAL),
                                       ("merge-mechanical", "held", HELD))[-1:], [("merge-fix", 1)])
        steps = {step for step, _ in edges_of(ci) + edges_of(merge)}
        self.assertFalse(steps & {"ci-review", "merge-rereview"})
        # an unchanged merge fix is re-reviewed as ever
        unchanged = self.walk("look", *LOOK_MERGE, ("merge-fixed", "unchanged"))
        self.assertEqual(unchanged.action.step, "merge-rereview")

    def test_with_the_switch_on_a_rise_in_the_look_stops_at_the_fix_stop_of_its_kind(self):
        rose = ("rose", ROSE)
        ci = self.walk("look", *LOOK_RED, ("ci-fixed", "mechanical", MECHANICAL), ("ci-mechanical", rose[0], rose[1]))
        merge = self.walk("look", *LOOK_MERGE, ("merge-fixed", "mechanical", MERGE_MECHANICAL), ("merge-mechanical", rose[0], rose[1]))

        self.assertEqual(ci.action, Stop("checks-fix", "owner-decision", STOPPED))
        self.assertEqual(merge.action, Stop("sync-fix", "owner-decision", STOPPED))

    def test_the_look_procedure_stays_within_its_step_cap_and_asks_the_holder_of_a_merge_fix(self):
        steps = {step["id"]: step for step in LOOK["steps"]}
        values = {name: "x" for name in steps["merge-fixed"]["in"]} | {"run.holder": "h"}
        argv = step_argv(LOOK, "merge-fixed", values)

        self.assertLessEqual(len(LOOK["steps"]), 60)
        self.assertEqual(argv[argv.index("--holder") + 1], "h")
        self.assertEqual([steps[name]["on"]["held"] for name in ("ci-mechanical", "merge-mechanical")],
                         ["prepare", "prepare"])


class LintVerdictIsNotALockTest(unittest.TestCase):
    def test_a_held_lint_verdict_neither_takes_the_landing_lock_nor_counts_a_wait(self):
        released = [("lock", "held"), ("unlock", "released")]
        pending = [("gate", "pending")] * 2

        self.assertFalse(land_tally.held([*released, ("ci-mechanical", "held")]))
        self.assertFalse(land_tally.held([*released, ("merge-mechanical", "held")]))
        self.assertTrue(land_tally.held([*released, ("lock", "held")]))
        # two pending reads after a lint verdict are two polls of an unlocked landing, not waits holding the lock
        self.assertFalse(land_tally.pending_spent([*released, ("ci-mechanical", "held"), *pending, ("gate", "green"),
                                                   *pending]))


class SkippedFixTest(LandWalk):
    def rose(self, step: str) -> dict:
        """What the shipped lint `step` answers over a branch whose fix added a skipped test."""
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        argv = step_argv(land_document("land-attempt"), step,
                         {**BASE, "prepare.worktree_path": str(world(tmp, "rose", SKIPPED))})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mechanical_fix.main(argv)
        return json.loads(out.getvalue())

    def assert_not_landed(self, result, rose: tuple[str, str], stop: Stop) -> None:
        edges = edges_of(result)
        self.assertEqual(result.action, stop)
        self.assertEqual({step for step, _ in edges[edges.index(rose):]} & {"expect", "push", "lock", "merge-pr"},
                         set())

    def test_with_the_switch_on_a_check_fix_that_adds_a_skipped_test_stops_the_landing(self):
        rose = self.rose("ci-mechanical")
        steps = [*published(), *RED_FIX, ("ci-fixed", "mechanical", {**CI_FIXED, "verdict": "mechanical"}),
                 ("ci-mechanical", rose["verdict"], rose)]

        result = self.attempt(*steps)

        self.assertEqual((rose["verdict"], [finding["failing_input"] for finding in rose["findings"]]),
                         ("rose", ["B23"]))
        self.assert_not_landed(result, ("ci-mechanical", "rose"), Stop("checks-fix", "owner-decision", "renew"))

    def test_with_the_switch_on_a_merge_fix_that_adds_a_skipped_test_stops_the_landing(self):
        rose = self.rose("merge-mechanical")
        steps = [*MERGE_FIXING, ("merge-fixed", "mechanical", MERGE_MECHANICAL),
                 ("merge-mechanical", rose["verdict"], rose)]

        result = self.attempt(*steps)

        self.assertEqual(rose["verdict"], "rose")
        self.assert_not_landed(result, ("merge-mechanical", "rose"), Stop("sync-fix", "owner-decision", "renew"))
        self.assertEqual(self.sessions(*steps), [("resolve", 1), ("merge-review", 1), ("merge-fix", 1)])


if __name__ == "__main__":
    unittest.main()
