"""Contract tests for `verify_rounds` (`agent_tools.delivery.verify_rounds`): the round, fix-range and retest
readings of a delivery's verification, read from its engine ledger, its contract and its worktree.

Ledgers are built with `engine_ledger` under the fixture project's temporary `HOME`; the cases that read
the contract or the worktree run against the committed fixture repository.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, size_caps, verify_rounds
from agent_tools.verification import verified_tree
from tests.land_ledger_support import LedgerMaker
from tests.test_verified_tree import HERMETIC_GIT, ProjectCase

TIER = "fast"

S = "1" * 40
C = "2" * 40
H = "3" * 40
LINT_PASS = {"id": "lint", "status": "pass", "exit": 0, "summary": ""}


def failing(summary: str = "boom", **extra) -> dict:
    return {"id": "test", "status": "fail", "exit": 1, "summary": summary, **extra}


def document(verdict: str, head: str = H, results: list | None = None, clean: bool = True) -> dict:
    return {"verdict": verdict, "head": head, "clean": clean,
            "results": [LINT_PASS] if results is None else results}


FAILED = document("failed", results=[LINT_PASS, failing("s")])
TEST_PROBLEM = {"id": "test", "status": "fail", "summary": "s", "reran": False}
FINDING = {"severity": "important", "file": "fixture/greeting.json:2", "failing_input": "indent 2",
           "summary": "the moved test dropped an assertion", "kind": "weak-test"}
MINOR = dict(FINDING, severity="minor", summary="a style point")
REVIEW_PROBLEM = {"id": "review", "status": "finding", "summary": FINDING["summary"], "file": FINDING["file"],
                  "failing_input": FINDING["failing_input"], "kind": FINDING["kind"], "reran": False}


class Delivery(LedgerMaker):
    """A delivery's ledger the test builds, under a temporary `HOME`."""

    def start_delivery(self, home: Path) -> None:
        patch = mock.patch.dict(os.environ, {**HERMETIC_GIT, "HOME": str(home)})
        patch.start()
        self.addCleanup(patch.stop)
        self.use_home(home)
        (self.procedures / "verify.json").write_text("{}", encoding="utf-8")
        self.root = self.run_of("deliver")
        self.holder = "host-a/" + self.root.name
        self.calls = 0

    def verify_run(self) -> Path:
        run = self.run_of("verify", parent=self.root)
        self.calls += 1
        self.call(self.root, run, self.calls)
        return run

    def round(self, reviewed: bool = True) -> dict:
        return verify_rounds.answer(self.holder, str(self.repo), reviewed=reviewed)

    def verified(self, document: dict, step: str = "checks", run: Path | None = None) -> Path:
        run = run or self.verify_run()
        self.visit(run, step, 1, document["verdict"], document)
        return run

    def fix(self, run: Path, visit: int = 1, tests: list | None = None, **extra) -> None:
        result = {"status": "done", "tests": [] if tests is None else tests, **extra}
        self.visit(run, "fix", visit, "done", result)

    def ws_check(self, run: Path, start: str, commit: str, visit: int = 1) -> None:
        self.visit(run, "ws-check", visit, "read",
                   {"verdict": "read", "start_head": start, "commit": commit})


    def graded(self, run: Path, visit: int, read: dict, *extra: dict) -> None:
        """The `round` result graded for `read` (plus the `extra` problems) just before the fix of the same visit."""
        problems = [{"id": r["id"], "status": "fail", "summary": r["summary"], "reran": False}
                    for r in read["results"] if r["status"] == "fail"]
        self.visit(run, "round", visit, "fix", {"results": read["results"], "problems": [*problems, *extra]})

    def reviewed(self, run: Path, fix_visit: int, step: str = "fix-review", narrowing: str = "narrowing") -> None:
        """The round graded before a fix (a second one carries the earlier review's finding), the fix, its review
        that returned `FINDING` and the narrowing that took those findings to `round`."""
        self.graded(run, fix_visit, FAILED, *([REVIEW_PROBLEM] if fix_visit > 1 else []))
        self.fix(run, fix_visit, tests=["just test"])
        self.visit(run, step, fix_visit, "findings", {"verdict": "findings", "findings": [FINDING, MINOR]})
        self.visit(run, narrowing, fix_visit, "findings", {})


class LedgerCase(Delivery, unittest.TestCase):
    """A delivery with no repository: the contract read is replaced by an empty list of guards."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.start_delivery(Path(scratch.name).resolve())
        guards = mock.patch.object(verify_rounds, "_guards", return_value=[])
        guards.start()
        self.addCleanup(guards.stop)
        self.repo = Path(scratch.name)


class RoundCase(Delivery, ProjectCase):
    """A fixture repository plus a delivery whose verify runs the test builds."""

    def setUp(self):
        super().setUp()
        self.start_delivery(self.scratch / "home")


class RoundTest(LedgerCase):
    def test_a_failed_verification_with_a_round_left_answers_fix_with_its_problems(self):
        self.verified(FAILED)
        answer = self.round()
        self.assertEqual(answer["verdict"], "fix")
        self.assertEqual(answer["head"], H)
        self.assertIs(answer["clean"], True)
        self.assertEqual(answer["problems"],
                         [{"id": "test", "status": "fail", "summary": "s", "reran": False}])
        self.assertEqual(answer["results"], FAILED["results"])
        self.assertEqual(answer["start_head"], "")
        self.assertIsInstance(answer["guards"], list)

    def test_a_member_that_failed_in_an_earlier_launch_reaches_the_fix_round_though_the_last_launch_passed(self):
        """`test-touched` runs one suite-runner launch per environment and exits with the first non-zero code, so a
        failure of the first launch is followed by the green output of the last one."""
        first = ("suite-runner: begin tests/test_a.py\n"
                 "AssertionError: 'hello' != 'goodbye'\n"
                 "suite-runner: end tests/test_a.py failed exit=1 1.0s\n"
                 "suite-runner: failed tests/test_a.py\n"
                 "suite-runner: summary members=1 passed=0 failed=1 jobs=1 wall=1.0s cpu=1.0s\n")
        last = "".join(f"suite-runner: begin tests/test_{n}.py\nOK\n"
                       f"suite-runner: end tests/test_{n}.py passed exit=0 1.0s\n" for n in range(12))
        command = {"argv": ["unused"], "cwd": str(self.repo), "env": []}
        with mock.patch.object(verified_tree, "_slotted", return_value=(1, first + last)), \
                mock.patch("sys.stderr", io.StringIO()):
            result = verified_tree._run_command("test", command, [], self.repo)
        self.verified(document("failed", results=[LINT_PASS, result]))
        [problem] = self.round()["problems"]
        self.assertEqual(problem["id"], "test")
        self.assertIn("tests/test_a.py", problem["summary"])
        self.assertIn("AssertionError: 'hello' != 'goodbye'", problem["summary"])

    def failed_summary(self, output: str) -> str:
        """The summary of the fix round's one problem, for a `test` command that exited 1 with `output`."""
        command = {"argv": ["unused"], "cwd": str(self.repo), "env": []}
        with mock.patch.object(verified_tree, "_slotted", return_value=(1, output)), \
                mock.patch("sys.stderr", io.StringIO()):
            result = verified_tree._run_command("test", command, [], self.repo)
        self.verified(document("failed", results=[LINT_PASS, result]))
        [problem] = self.round()["problems"]
        return problem["summary"]

    def test_every_failed_member_of_every_launch_reaches_the_fix_round_and_a_repeated_member_keeps_its_last_failure(self):
        """Two launches each fail a different member and one fails `a` again: both members stay, `a` with its last text."""
        def block(member: str, text: str, state: str = "failed") -> str:
            return (f"suite-runner: begin {member}\n{text}\n"
                    f"suite-runner: end {member} {state} exit=1 1.0s\n")
        output = (block("tests/test_a.py", "first failure of a") + block("tests/test_b.py", "failure of b")
                  + block("tests/test_c.py", "OK", "passed")
                  + block("tests/test_a.py", "second failure of a") + block("tests/test_d.py", "OK", "passed"))
        summary = self.failed_summary(output)
        self.assertIn("failure of b", summary)
        self.assertIn("second failure of a", summary)
        self.assertNotIn("first failure of a", summary)
        self.assertNotIn("tests/test_c.py", summary)

    def test_a_failure_outside_the_member_blocks_stays_beside_a_failed_member(self):
        """`test-touched` runs the .NET tests after the suite, whose failure the suite runner does not frame."""
        output = ("suite-runner: begin tests/test_a.py\nAssertionError: suite\n"
                  "suite-runner: end tests/test_a.py failed exit=1 1.0s\n"
                  "Failed MyApp.Tests.Thing [3 ms]\nError Message: dotnet failure\n")
        summary = self.failed_summary(output)
        self.assertIn("AssertionError: suite", summary)
        self.assertIn("dotnet failure", summary)

    def test_a_failed_member_whose_output_ends_without_a_newline_is_found_and_hides_no_later_block(self):
        """The serial runner writes a member's end marker straight after its unterminated output."""
        output = ("suite-runner: begin tests/test_a.py\nAssertionError: unterminated"
                  "suite-runner: end tests/test_a.py failed exit=1 1.0s\n"
                  "suite-runner: begin tests/test_b.py\npartial"
                  "suite-runner: end tests/test_b.py failed exit=1 1.0s\n"
                  "suite-runner: begin tests/test_c.py\nlost with no end line\n"
                  "suite-runner: begin tests/test_d.py\nAssertionError: after the unclosed block\n"
                  "suite-runner: end tests/test_d.py failed exit=1 1.0s\n"
                  + "".join(f"suite-runner: begin tests/test_{n}.py\nOK\n"
                            f"suite-runner: end tests/test_{n}.py passed exit=0 1.0s\n" for n in range(12)))
        summary = self.failed_summary(output)
        self.assertIn("AssertionError: unterminated", summary)
        self.assertIn("partial", summary)
        self.assertIn("AssertionError: after the unclosed block", summary)

    def test_a_failure_the_fix_of_an_earlier_verify_run_addressed_is_spent_and_named(self):
        first = self.verify_run()
        self.graded(first, 1, FAILED)
        self.fix(first)
        self.verified(FAILED)
        answer = self.round()
        self.assertEqual(answer["verdict"], "spent")
        self.assertEqual(answer["repeated"], [["test"]])
        self.assertEqual(answer["named"], [{"finding": "test", "restates": "round 1"}])

    def test_a_fix_that_called_the_failure_unrelated_addressed_nothing_so_the_same_failure_is_no_repeat(self):
        first = self.verify_run()
        self.graded(first, 1, FAILED)
        self.fix(first)
        self.visit(first, "fixed", 1, "unrelated", {})
        self.verified(FAILED)

        answer = self.round()

        self.assertEqual((answer["verdict"], answer["repeated"], answer["named"]), ("fix", [], []))

    def test_a_real_fix_after_an_unrelated_one_is_named_round_2(self):
        first = self.verify_run()
        self.graded(first, 1, FAILED)
        self.fix(first)
        self.visit(first, "fixed", 1, "unrelated", {})
        second = self.verify_run()
        self.graded(second, 1, FAILED)
        self.fix(second)
        self.verified(FAILED)

        answer = self.round()

        self.assertEqual(answer["named"], [{"finding": "test", "restates": "round 2"}])

    def look_run(self, *entered: str) -> Path:
        """A run of the `look` procedure the delivery called next, which entered the steps `entered`."""
        look = self.run_of("look", parent=self.root)
        self.calls += 1
        self.call(self.root, look, self.calls)
        for step in entered:
            self.enter(look, step)
        return look

    def verify_run_in(self, look: Path) -> Path:
        """A run of `verify` the `look` run called itself, as the shipped procedure does after the owner's fix."""
        run = self.run_of("verify", parent=look)
        self.call(look, run, 1)
        return run

    def test_a_failure_fixed_before_the_look_is_no_repeat_for_the_verify_run_after_the_owners_look_fix(self):
        first = self.verify_run()
        self.graded(first, 1, FAILED)
        self.fix(first)
        look = self.look_run("owner-fix")
        self.verified(FAILED, run=self.verify_run_in(look))

        answer = self.round()

        self.assertEqual((answer["verdict"], answer["repeated"], answer["named"]), ("fix", [], []))

    def test_a_committed_answer_fix_in_the_look_opens_a_new_round_window(self):
        first = self.verify_run()
        self.graded(first, 1, FAILED)
        self.fix(first)
        look = self.look_run()
        self.visit(look, "answer-fixed", 1, "committed", {})
        self.verified(FAILED, run=self.verify_run_in(look))

        answer = self.round()

        self.assertEqual((answer["verdict"], answer["repeated"], answer["named"]), ("fix", [], []))

    def test_an_unchanged_answer_retry_keeps_the_failure_spent(self):
        first = self.verify_run()
        self.graded(first, 1, FAILED)
        self.fix(first)
        look = self.look_run("answer-fix")
        self.visit(look, "answer-fixed", 1, "unchanged", {})
        self.verified(FAILED, run=self.verify_run_in(look))

        answer = self.round()

        self.assertEqual((answer["verdict"], answer["repeated"]), ("spent", [["test"]]))

    def test_a_look_run_that_made_no_owner_fix_leaves_the_failure_its_earlier_fix_addressed_spent(self):
        first = self.verify_run()
        self.graded(first, 1, FAILED)
        self.fix(first)
        self.look_run("looked", "reread")
        self.verified(FAILED)

        answer = self.round()

        self.assertEqual((answer["verdict"], answer["repeated"]), ("spent", [["test"]]))

    def test_one_fix_over_two_verify_runs_leaves_a_round(self):
        first = self.verify_run()
        self.fix(first)
        self.verified(FAILED)
        self.assertEqual(self.round()["verdict"], "fix")

    def test_a_failure_two_fixes_of_one_verify_run_addressed_names_the_earliest_round(self):
        run = self.verify_run()
        self.graded(run, 1, FAILED)
        self.fix(run, 1)
        self.graded(run, 2, FAILED)
        self.fix(run, 2)
        self.visit(run, "checks", 1, "failed", FAILED)
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["named"]),
                         ("spent", [{"finding": "test", "restates": "round 1"}]))

    def test_any_number_of_fixes_leave_a_round_while_each_round_fails_on_a_new_member(self):
        run = self.verify_run()
        for number, member in enumerate(("a", "b", "c"), 1):
            self.graded(run, number, document("failed", results=[failing("s", failed=[member])]))
            self.fix(run, number)
        self.visit(run, "checks", 1, "failed", document("failed", results=[failing("s", failed=["d"])]))
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["repeated"], answer["named"]), ("fix", [], []))

    def test_a_member_an_earlier_fix_addressed_is_repeated_though_the_round_also_fails_on_a_new_one(self):
        run = self.verify_run()
        self.graded(run, 1, document("failed", results=[failing("s", failed=["a"])]))
        self.fix(run, 1)
        self.graded(run, 2, document("failed", results=[failing("s", failed=["b"])]))
        self.fix(run, 2)
        self.visit(run, "checks", 1, "failed", document("failed", results=[failing("s", failed=["a", "c"])]))
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["repeated"], answer["named"]),
                         ("spent", [["test", "a"]], [{"finding": "test: a", "restates": "round 1"}]))

    def test_a_failure_on_one_member_does_not_repeat_the_id_failing_on_no_named_member(self):
        run = self.verify_run()
        self.graded(run, 1, FAILED)
        self.fix(run, 1)
        self.visit(run, "checks", 1, "failed", document("failed", results=[failing("s", failed=["a"])]))
        self.assertEqual(self.round()["verdict"], "fix")

    def test_a_dirty_tree_with_the_summary_an_earlier_fix_addressed_is_spent(self):
        run = self.verify_run()
        dirty = document("dirty", clean=False)
        self.visit(run, "round", 1, "fix", {"results": dirty["results"], "problems": [
            {"id": "?", "status": "dirty", "summary": verify_rounds.DIRTY, "reran": False}]})
        self.fix(run, 1)
        self.visit(run, "checks", 1, "dirty", dirty)
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["named"]), ("spent", [{"finding": "?", "restates": "round 1"}]))

    def test_the_latest_of_checks_and_rerun_is_the_verification_read(self):
        run = self.verified(FAILED)
        self.visit(run, "rerun", 1, "passed", document("passed"))
        self.assertEqual(self.round()["verdict"], "passed")

    def test_a_no_slot_failure_answers_verify(self):
        self.verified(document("failed", results=[failing("slots", no_slot=True)]))
        self.assertEqual(self.round()["verdict"], "verify")

    def test_a_no_slot_failure_in_a_dirty_verification_answers_verify(self):
        self.verified(document("failed", clean=False, results=[failing("slots", no_slot=True)]))
        self.assertEqual(self.round()["verdict"], "verify")

    def test_a_dirty_verification_answers_fix_with_the_dirty_problem(self):
        self.verified(document("dirty", clean=False))
        answer = self.round()
        self.assertEqual(answer["verdict"], "fix")
        self.assertEqual(answer["problems"], [{"id": "?", "status": "dirty",
                                               "summary": verify_rounds.DIRTY, "reran": False}])

    def test_a_verification_whose_head_moved_answers_fix_with_the_moved_problem(self):
        self.verified(document("dirty", clean=True))
        answer = self.round()
        self.assertEqual(answer["verdict"], "fix")
        self.assertEqual(answer["problems"], [{"id": "?", "status": "dirty",
                                               "summary": verify_rounds.MOVED, "reran": False}])

    def test_an_error_verdict_answers_verify(self):
        self.verified(document("error"))
        self.assertEqual(self.round()["verdict"], "verify")

    def test_a_failure_that_failed_its_rerun_again_is_marked_reran_in_problems(self):
        self.verified(document("failed", results=[failing("again", reran=True), failing("once")]))
        self.assertEqual([(p["summary"], p["reran"]) for p in self.round()["problems"]],
                         [("again", True), ("once", False)])

    def test_a_pass_with_no_untested_fix_answers_passed(self):
        self.verified(document("passed"))
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["start_head"], answer["problems"]), ("passed", "", []))

    def test_a_pass_after_an_untested_fix_answers_retest_from_the_verified_head_before_it(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["start_head"], answer["head"]), ("retest", S, C))

    def test_a_fix_reply_naming_its_new_commit_as_its_start_is_still_untested(self):
        run = self.verified(FAILED)
        self.fix(run, start_head=C, commit=C)
        self.ws_check(run, S, C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.assertEqual(self.round()["start_head"], S)

    def test_a_fix_whose_ws_check_recorded_nothing_is_untested_from_the_failed_verifications_head(self):
        run = self.verified(FAILED)
        self.fix(run, start_head=C, commit=C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["start_head"]), ("retest", H))

    def test_a_fix_agent_that_never_replied_is_untested_across_a_continue(self):
        first = self.verified(FAILED)
        self.enter(first, "fix")
        later = self.verify_run()
        self.visit(later, "checks", 1, "passed", document("passed", head=C))
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["start_head"]), ("retest", H))

    def test_a_ws_check_with_no_start_falls_back_to_the_failed_verifications_head(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, "", "")
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.assertEqual(self.round()["start_head"], H)

    def test_a_fix_that_left_the_head_where_the_failure_was_needs_no_retest(self):
        run = self.verified(FAILED)
        self.fix(run)
        later = self.verify_run()
        self.visit(later, "checks", 1, "passed", document("passed", head=H))
        self.assertEqual(self.round()["verdict"], "passed")

    def test_a_verification_at_a_head_other_than_the_reviewed_fix_answers_verify(self):
        run = self.verified(FAILED)
        self.fix(run, tests=["just test"])
        self.ws_check(run, S, C)
        self.visit(run, "checks", 2, "passed", document("passed", head=H))
        self.assertEqual(self.round()["verdict"], "verify")

    def test_a_verification_at_the_reviewed_fix_is_not_unreviewed(self):
        run = self.verified(FAILED)
        self.fix(run, tests=["just test"])
        self.ws_check(run, S, C)
        self.visit(run, "checks", 2, "passed", document("passed", head=C))
        self.assertEqual(self.round()["verdict"], "passed")

    def test_findings_of_the_first_fix_review_answer_fix_with_the_check_problems_and_the_blocking_findings(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        answer = self.round()
        self.assertEqual(answer["verdict"], "fix")
        self.assertEqual(answer["head"], H)
        self.assertEqual(answer["problems"], [
            {"id": "test", "status": "fail", "summary": "s", "reran": False},
            {"id": "review", "status": "finding", "summary": FINDING["summary"], "file": FINDING["file"],
             "failing_input": FINDING["failing_input"], "kind": FINDING["kind"], "reran": False}])

    def test_a_finding_the_previous_fix_addressed_answers_review_spent_naming_it(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        self.reviewed(run, 2)
        answer = self.round()
        self.assertEqual(answer["verdict"], "review-spent")
        self.assertEqual(answer["named"], [{"finding": f"review: {FINDING['file']}", "restates": "round 2"}])

    def test_a_new_finding_after_a_fix_that_addressed_the_checks_answers_fix(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        self.reviewed(run, 2)
        self.visit(run, "fix-review", 3, "findings", {"verdict": "findings", "findings": [
            dict(FINDING, file="fixture/other.json:1")]})
        self.visit(run, "narrowing", 3, "findings", {})
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["repeated"]), ("fix", []))

    def test_a_stored_lint_narrowing_with_findings_is_the_rounds_finding_until_a_later_lint_grades(self):
        """An ended trial's ledger: the skipped-test finding is not lost, nor the check failure called a repeat."""
        run = self.verified(FAILED)
        self.graded(run, 1, FAILED)
        self.fix(run, 1, tests=["just test"])
        skip = {"summary": "adds a skip", "file": "t.py:3", "failing_input": "t", "kind": "skip"}
        self.visit(run, "fix-lint", 1, "findings", {"verdict": "findings", "findings": [skip]})
        self.visit(run, "lint-narrowing", 1, "findings", {})
        answer = self.round()
        self.assertEqual(answer["verdict"], "fix")
        self.assertIn({"id": "skipped-test-lint", "status": "finding", "summary": "adds a skip", "file": "t.py:3",
                       "failing_input": "t", "kind": "skip", "reran": False}, answer["problems"])
        self.visit(run, "fix-lint", 2, "held", {"verdict": "held"})
        self.assertNotIn("skipped-test-lint", [p["id"] for p in self.round()["problems"]])

    def test_findings_of_the_second_ask_of_the_review_carry_that_replys_findings(self):
        run = self.verified(FAILED)
        self.fix(run, 1)
        self.visit(run, "fix-review", 1, "findings", {"verdict": "findings", "findings": [dict(FINDING, summary="first")]})
        self.visit(run, "narrowing", 1, "unusable", {})
        self.visit(run, "fix-review-again", 1, "findings",
                   {"verdict": "findings", "findings": [dict(FINDING, summary="again")]})
        self.visit(run, "narrowing-again", 1, "findings", {})
        self.assertEqual([p["summary"] for p in self.round()["problems"]], ["s", "again"])

    def test_a_finding_the_fix_of_an_earlier_verify_run_addressed_answers_review_spent(self):
        first = self.verified(FAILED)
        self.reviewed(first, 1)
        self.reviewed(first, 2)
        second = self.verify_run()
        self.visit(second, "checks", 1, "failed", FAILED)
        self.reviewed(second, 1)
        self.assertEqual(self.round()["verdict"], "review-spent")

    def test_a_verification_read_after_the_findings_is_answered_as_a_verification(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        self.fix(run, 2)
        self.visit(run, "fix-review", 2, "pass", {"verdict": "pass", "findings": []})
        self.visit(run, "narrowing", 2, "rerun-all", {})
        self.visit(run, "checks", 2, "failed", FAILED)
        answer = self.round()
        self.assertEqual((answer["verdict"], [p["id"] for p in answer["problems"]]), ("spent", ["test"]))

    def test_findings_stay_outstanding_when_the_run_is_continued_before_the_second_fix_starts(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        self.visit(run, "preflight", 2, "clear", {})
        self.visit(run, "checks", 2, "passed", document("passed"))
        answer = self.round()
        self.assertEqual(answer["verdict"], "fix")
        self.assertEqual([p["id"] for p in answer["problems"]], ["review"])

    def test_findings_stay_outstanding_when_the_run_is_continued_during_the_second_fix(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        self.graded(run, 2, FAILED, REVIEW_PROBLEM)
        self.enter(run, "fix", 2)
        self.visit(run, "preflight", 2, "clear", {})
        self.visit(run, "checks", 2, "passed", document("passed"))
        self.assertEqual(self.round()["verdict"], "review-spent")

    def test_a_later_review_resolves_the_findings_so_a_passing_read_passes(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        self.fix(run, 2, tests=["just test"])
        self.visit(run, "fix-review", 2, "pass", {"verdict": "pass", "findings": []})
        self.visit(run, "narrowing", 2, "rerun-all", {})
        self.visit(run, "checks", 2, "passed", document("passed"))
        self.assertEqual(self.round()["verdict"], "passed")

    def test_the_unversioned_round_never_reads_review_findings(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        answer = self.round(reviewed=False)
        self.assertEqual((answer["verdict"], [p["id"] for p in answer["problems"]]), ("spent", ["test"]))
        self.reviewed(run, 2)
        self.assertEqual(self.round(reviewed=False)["verdict"], "spent")

    def test_the_answer_carries_the_digest_of_its_results(self):
        self.verified(FAILED)
        expected = hashlib.sha256(json.dumps(FAILED["results"], sort_keys=True, separators=(",", ":"))
                                  .encode("utf-8")).hexdigest()
        self.assertEqual(self.round()["digest"], expected)

    def test_an_unread_fix_range_with_no_test_is_untested(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, "")
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        answer = self.round()
        self.assertEqual((answer["verdict"], answer["start_head"]), ("retest", S))

    def test_two_untested_fixes_keep_the_earliest_start(self):
        first = self.verified(FAILED)
        self.fix(first)
        self.ws_check(first, S, C)
        second = self.verify_run()
        self.fix(second)
        self.ws_check(second, C, H)
        self.visit(second, "rerun", 1, "passed", document("passed"))
        self.assertEqual(self.round()["start_head"], S)

    def test_a_retested_done_clears_the_untested_range(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, C)
        self.visit(run, "retested", 1, "done", {"verdict": "done"})
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.assertEqual(self.round()["verdict"], "passed")

    def test_a_fix_that_recorded_a_test_or_did_not_move_the_head_is_not_untested(self):
        run = self.verified(FAILED)
        self.fix(run, 1, tests=["just test"])
        self.ws_check(run, S, C, 1)
        self.fix(run, 2, tests=[" "])
        self.ws_check(run, C, C, 2)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.assertEqual(self.round()["verdict"], "passed")

    def test_a_holder_with_no_verification_answers_the_error_codes(self):
        with self.assertRaises(verify_rounds.TallyError) as bare:
            verify_rounds.answer(self.holder, str(self.repo))
        self.assertEqual(bare.exception.code, "no_verify_run")
        self.verify_run()
        with self.assertRaises(verify_rounds.TallyError) as unread:
            verify_rounds.answer(self.holder, str(self.repo))
        self.assertEqual(unread.exception.code, "no_verification")


class CommandLineTest(RoundCase):
    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-m", "agent_tools.delivery.verify_rounds", *args],
                              cwd=self.repo, capture_output=True, text=True, check=False,
                              env={**self.env, "PYTHONPATH": os.pathsep.join(sys.path)})

    def test_a_holder_with_no_run_answers_error_with_exit_1(self):
        done = self.run_tool("round", "--holder", "h/none", "--worktree-path", str(self.repo))
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(done.stdout.count("\n"), 1)
        self.assertEqual(json.loads(done.stdout)["verdict"], "error")
        self.assertEqual(json.loads(done.stdout)["error"], "no_run")

    def test_a_round_prints_one_line_and_exits_0(self):
        self.verified(FAILED)
        done = self.run_tool("round", "--holder", self.holder, "--worktree-path", str(self.repo))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.count("\n"), 1)
        self.assertEqual(sorted(json.loads(done.stdout)),
                         ["clean", "digest", "guards", "head", "named", "problems", "repeated", "results",
                          "start_head", "verdict"])

    def test_the_versioned_round_prints_one_line_and_reads_review_findings(self):
        run = self.verified(FAILED)
        self.reviewed(run, 1)
        done = self.run_tool("round-reviewed", "--holder", self.holder, "--worktree-path", str(self.repo))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["verdict"], "fix")
        self.assertIn("review", [p["id"] for p in json.loads(done.stdout)["problems"]])
        plain = self.run_tool("round", "--holder", self.holder, "--worktree-path", str(self.repo))
        self.assertEqual([p["id"] for p in json.loads(plain.stdout)["problems"]], ["test"])

    def test_a_missing_flag_is_a_usage_error_with_exit_1(self):
        for argv in (("round", "--holder", "h/x"), ("fix-range", "--worktree-path", str(self.repo)),
                     ("retested",), ()):
            done = self.run_tool(*argv)
            self.assertEqual(done.returncode, 1, argv)
            self.assertEqual(json.loads(done.stdout)["error"], "usage", argv)

    def test_the_fix_range_reads_the_live_head_and_the_range(self):
        (self.repo / "a.json").write_text(json.dumps({"a": {"b": 1}}, indent=4) + "\n")
        self.commit_all("add a.json")
        start = self.git("rev-parse", "HEAD")
        (self.repo / "a.json").write_text(json.dumps({"a": {"b": 1}}, indent=2) + "\n")
        self.commit_all("re-indent")
        done = self.run_tool("fix-range", "--worktree-path", str(self.repo), "--head", start)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout),
                         {"verdict": "read", "start_head": start, "commit": self.git("rev-parse", "HEAD"),
                          "whitespace_only": True, "changed_paths": ["a.json"]})

    def test_a_fix_range_with_an_unknown_start_is_unread_but_names_the_live_head_the_rerun_binds_to(self):
        done = self.run_tool("fix-range", "--worktree-path", str(self.repo), "--head", "f" * 40)
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = json.loads(done.stdout)
        self.assertEqual((answer["verdict"], answer["whitespace_only"], answer["changed_paths"],
                          answer["commit"], answer["start_head"]), ("unread", False, [], self.git("rev-parse", "HEAD"), "f" * 40))
        self.assertTrue(answer["detail"])


class GuardsTest(RoundCase):
    def declare(self, ids: dict, conditions: dict | None = None, before: list | None = None) -> None:
        path = self.repo / ".agents" / "project.json"
        contract = json.loads(path.read_text(encoding="utf-8"))
        bindings = contract["bindings"]
        bindings["commands"] = {name: {"argv": [sys.executable, name], "cwd": cwd, "env": []}
                                for name, cwd in ids.items()}
        bindings["workflow"]["verification"] = list(ids)
        bindings["workflow"].pop("verification_before_pull_request", None)
        bindings["workflow"].pop("verification_conditions", None)
        if conditions is not None:
            bindings["workflow"]["verification_conditions"] = conditions
        if before is not None:
            bindings["workflow"]["verification_before_pull_request"] = before
        path.write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")
        (self.repo / "sub").mkdir(exist_ok=True)

    def guards(self) -> list:
        self.verified(FAILED)
        return self.round()["guards"]

    def test_the_guards_are_the_contracts_pre_commit_commands(self):
        self.declare({"lint": ".", "test": "sub", "suite": "."},
                     conditions={"lint": {"pre_commit": True}})
        self.assertEqual(self.guards(),
                         [{"id": "lint", "argv": [sys.executable, "lint"], "cwd": str(self.repo.resolve())}])

    def test_with_no_pre_commit_flag_the_guards_are_the_verified_ids(self):
        self.declare({"lint": ".", "test": "sub", "suite": "."}, before=["test", "lint"])
        found = self.guards()
        self.assertEqual([g["id"] for g in found], ["test", "lint"])
        self.assertEqual(found[0], {"id": "test", "argv": [sys.executable, "test"],
                                    "cwd": str((self.repo / "sub").resolve())})
        self.assertTrue(all(os.path.isabs(g["cwd"]) for g in found))

    def test_a_refused_contract_is_contract_refused(self):
        (self.repo / ".agents" / "project.json").write_text("{}", encoding="utf-8")
        self.verified(FAILED)
        with self.assertRaises(verify_rounds.TallyError) as refused:
            self.round()
        self.assertEqual(refused.exception.code, "contract_refused")


class RetestedTest(RoundCase):
    def setUp(self):
        super().setUp()
        self.head = self.git("rev-parse", "HEAD")

    def reread(self, round_head=None, reply=True, **members):
        """The answer for a fresh verify run holding a `round` result and, unless `reply` is false, a retest."""
        run = self.verify_run()
        head = round_head or self.head
        self.visit(run, "round", 1, "passed", {"verdict": "passed", "head": head})
        if reply:
            members = {"status": "done", "start_head": self.head, "commit": self.head, "clean": True,
                       "tests": ["just test"], **members}
            self.visit(run, "retest", 1, "done", members)
        return verify_rounds.retested(self.holder, str(self.repo))

    def test_a_clean_tested_retest_at_the_verified_head_is_done(self):
        self.assertEqual(self.reread()["verdict"], "done")

    def test_a_retest_that_does_not_speak_for_the_round_is_untested(self):
        for members in ({"status": "blocked"}, {"start_head": "4" * 40}, {"commit": "4" * 40},
                        {"tests": [" "]}, {"round_head": "4" * 40}):
            with self.subTest(members):
                answer = self.reread(**members)
                self.assertEqual((answer["verdict"], answer["detail"]),
                                 ("untested", verify_rounds.UNTESTED))

    def test_a_head_that_moved_after_the_round_is_untested(self):
        (self.repo / "later.txt").write_text("later\n")
        self.commit_all("later")
        self.assertEqual(self.reread()["verdict"], "untested")

    def test_a_retest_with_no_reply_is_untested(self):
        self.assertEqual(self.reread(reply=False)["verdict"], "untested")

    def test_a_reply_that_says_dirty_is_dirty(self):
        answer = self.reread(clean=False)
        self.assertEqual((answer["verdict"], answer["detail"]), ("dirty", verify_rounds.RETEST_DIRTY))

    def test_an_untracked_file_is_dirty_when_git_is_set_to_hide_untracked_files(self):
        self.git("config", "status.showUntrackedFiles", "no")
        (self.repo / "scratch.txt").write_text("x\n")
        self.assertEqual(self.reread(clean=True)["verdict"], "dirty")

    def test_an_untracked_file_is_dirty_whatever_the_reply_says(self):
        (self.repo / "scratch.txt").write_text("x\n")
        self.assertEqual(self.reread(clean=True)["verdict"], "dirty")


class EarlyTest(RoundCase):
    """`early`: the checks that ran beside the final review, read against the worktree after a review fix."""

    def setUp(self):
        super().setUp()
        (self.procedures / "direct.json").write_text("{}", encoding="utf-8")
        self.head = self.git("rev-parse", "HEAD")

    def checked(self, verdict: str, results: list | None = None) -> dict:
        """A direct run whose `lite-checks` ended `verdict` at the current head; returns the stored results.

        A passed result also leaves the covering `verified-tree.json` record, as the run that passed it does."""
        results = results or ([LINT_PASS] if verdict == "passed" else [LINT_PASS, failing("s")])
        run = self.run_of("direct", parent=self.root)
        self.call(self.root, run, 1)
        self.visit(run, "lite-checks", 1, verdict, {"verdict": verdict, "head": self.head, "clean": True,
                                                    "results": results, "tree": "t"})
        if verdict == "passed":
            self.record(verified_tree.current_tree(self.repo))
        return {"results": results}

    def record(self, tree: str) -> None:
        verified_tree._write_atomically(verified_tree.record_path(self.repo), {
            "schema": verified_tree.SCHEMA, "tree": tree, "verification": ["lint", "test"]})

    def fixed(self) -> str:
        (self.repo / "fix.txt").write_text("a fix\n")
        self.git("add", "fix.txt")
        self.commit_all("a review fix")
        return self.git("rev-parse", "HEAD")

    def test_a_passed_early_result_and_a_review_fix_commit_answer_moved_with_the_fix_head(self):
        stored = self.checked("passed")
        fix = self.fixed()

        answer = verify_rounds.early(self.holder, str(self.repo))

        self.assertEqual(answer, {"verdict": "moved", "head": self.head, "commit": fix,
                                  "digest": verified_tree.results_digest(stored["results"])})

    def test_a_failed_early_result_and_a_review_fix_commit_answer_none_so_the_plain_checks_run(self):
        self.checked("failed")
        self.fixed()

        self.assertEqual(verify_rounds.early(self.holder, str(self.repo)), {"verdict": "none"})

    def test_reverify_and_prepare_read_one_flaky_pass_alike_and_an_uncovered_tree_is_retested(self):
        """Issue 2675: a flaky pass in last.json is `current` only while the record covers the tree, as for prepare."""
        flaky = {"id": "test", "status": "pass", "exit": 0, "summary": "passed", "flaky": "flaked",
                 "flaky_members": ["deploy/ci/throwaway-postgres-interrupt.test.sh"]}
        stored = self.checked("passed", [LINT_PASS, flaky])
        verified_tree._write_atomically(verified_tree.last_path(self.repo), {
            "head": self.head, "results": stored["results"], "schema": verified_tree.LAST_SCHEMA, "tree": "t"})

        self.assertTrue(verified_tree.covers(self.repo))
        self.assertEqual(verify_rounds.early(self.holder, str(self.repo))["verdict"], "current")

        verified_tree.record_path(self.repo).unlink()
        self.assertFalse(verified_tree.covers(self.repo))
        self.assertEqual(verify_rounds.early(self.holder, str(self.repo)), {"verdict": "none"})

        self.record("0" * 40)
        self.assertFalse(verified_tree.covers(self.repo))
        self.assertEqual(verify_rounds.early(self.holder, str(self.repo)), {"verdict": "none"})

    def test_a_verify_run_that_stopped_unrelated_leaves_no_early_result_current_for_the_retry(self):
        """Issue 2829: the retry after `verify-unrelated` must run the checks again, though HEAD is unchanged."""
        stored = self.checked("passed")
        verified_tree._write_atomically(verified_tree.last_path(self.repo), {
            "head": self.head, "results": stored["results"], "schema": verified_tree.LAST_SCHEMA, "tree": "t"})
        self.assertEqual(verify_rounds.early(self.holder, str(self.repo))["verdict"], "current")
        stopped = self.verify_run()
        self.enter(stopped, "fixed")
        engine_ledger.append_event(stopped, {"event": "stop_reached", "at": "2026-11-24T09:00:00Z", "step": "fixed",
                                             "stop": "verify-unrelated", "need": "owner-decision"})
        self.enter(self.verify_run(), "preflight")

        self.assertEqual(verify_rounds.early(self.holder, str(self.repo)), {"verdict": "none"})

    def test_a_retry_interrupted_by_an_engine_updated_stop_before_early_still_leaves_no_early_result_current(self):
        """Issue 2829: an `engine-updated` stop in the retry's verify run is walked on, so it hides no `verify-unrelated`."""
        stored = self.checked("failed")
        verified_tree._write_atomically(verified_tree.last_path(self.repo), {
            "head": self.head, "results": stored["results"], "schema": verified_tree.LAST_SCHEMA, "tree": "t"})
        stopped = self.verify_run()
        self.enter(stopped, "fixed")
        engine_ledger.append_event(stopped, {"event": "stop_reached", "at": "2026-11-24T09:00:00Z", "step": "fixed",
                                             "stop": "verify-unrelated", "need": "nothing"})
        retry = self.verify_run()
        self.enter(retry, "preflight")
        engine_ledger.append_event(retry, {"event": "stop_reached", "at": "2026-11-24T09:00:01Z", "step": "preflight",
                                           "stop": "engine-updated", "need": "nothing"})

        self.assertEqual(verify_rounds.early(self.holder, str(self.repo)), {"verdict": "none"})


class VerifiedTest(RoundCase):
    """`verified`: a delivery whose verify run passed and reached done, read against the worktree's HEAD."""

    def done_at_head(self, head: str | None = None, covered: bool = True) -> Path:
        """A verify run that passed and reached done; it leaves the covering record a passed run leaves, unless `covered` is False."""
        run = self.verified(document("passed", head=head or self.git("rev-parse", "HEAD")))
        engine_ledger.append_event(run, {"event": "run_done", "at": "2026-11-24T09:00:00Z"})
        if covered:
            verified_tree._write_atomically(verified_tree.record_path(self.repo), {
                "schema": verified_tree.SCHEMA, "tree": verified_tree.current_tree(self.repo),
                "verification": ["lint", "test"]})
        return run

    def test_a_done_verify_run_at_the_worktrees_head_answers_current_and_a_later_commit_answers_moved(self):
        head = self.git("rev-parse", "HEAD")
        self.done_at_head()

        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo)),
                         {"verdict": "current", "head": head})

        (self.repo / "later.txt").write_text("a later commit\n")
        self.commit_all("a later commit")

        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo)),
                         {"verdict": "moved", "head": head, "commit": self.git("rev-parse", "HEAD")})

    def test_a_done_verify_run_at_a_tree_no_record_covers_answers_none_so_it_is_verified_again(self):
        """Issue 2675: `verified` reads the covering record as `early` and `landing prepare` do."""
        self.done_at_head(covered=False)
        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo)), {"verdict": "none"})

        self.done_at_head()
        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo))["verdict"], "current")

        verified_tree._write_atomically(verified_tree.record_path(self.repo), {
            "schema": verified_tree.SCHEMA, "tree": "0" * 40, "verification": ["lint", "test"]})
        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo)), {"verdict": "none"})

    def test_a_dirty_tree_at_the_verified_head_answers_moved(self):
        head = self.git("rev-parse", "HEAD")
        self.done_at_head()
        (self.repo / "edit.txt").write_text("an uncommitted edit\n")

        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo)),
                         {"verdict": "moved", "head": head, "commit": head})

    def test_an_untracked_file_at_the_verified_head_answers_moved_when_git_is_set_to_hide_untracked_files(self):
        head = self.git("rev-parse", "HEAD")
        self.done_at_head()
        self.git("config", "status.showUntrackedFiles", "no")
        (self.repo / "new_source.py").write_text("x = 1\n")

        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo)),
                         {"verdict": "moved", "head": head, "commit": head})

    def test_a_verify_run_that_stopped_answers_none(self):
        self.verified(document("passed", head=self.git("rev-parse", "HEAD")))

        self.assertEqual(verify_rounds.verified(self.holder, str(self.repo)), {"verdict": "none"})

    def test_the_command_prints_the_verdict_and_a_delivery_with_no_verify_run_answers_none(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = verify_rounds.main(["verified", "--holder", self.holder, "--worktree-path", str(self.repo)])

        self.assertEqual((code, json.loads(out.getvalue())), (0, {"verdict": "none"}))


class CutSessionTest(RoundCase):
    """A fix or retest session cut by its wall bound stores `{bound}`, no reply: the worktree says what it did."""

    def setUp(self):
        super().setUp()
        self.head = self.git("rev-parse", "HEAD")

    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-m", "agent_tools.delivery.verify_rounds", *args],
                              cwd=self.repo, capture_output=True, text=True, check=False,
                              env={**self.env, "PYTHONPATH": os.pathsep.join(sys.path)})

    def commit_on_top(self) -> str:
        (self.repo / "cut.txt").write_text("cut\n")
        self.commit_all("the cut session's commit")
        return self.git("rev-parse", "HEAD")

    def fixed(self, **reply) -> Path:
        """A verify run whose latest round is graded and whose fix stored `reply` (a fired bound's by default)."""
        run = self.verify_run()
        self.visit(run, "round", 1, "fix", {"verdict": "fix", "head": self.head, "results": [], "problems": []})
        self.visit(run, "fix", 1, "out-of-bounds", reply or {"bound": "wall-time"})
        return run

    def range(self) -> dict:
        return verify_rounds.fix_range(str(self.repo), self.head, self.holder)

    def test_a_fix_that_replied_gives_its_notes_and_outside_diff(self):
        self.fixed(status="done", notes="the notes", outside_diff=["a.txt"], tests=["t"])
        commit = self.commit_on_top()
        answer = self.range()
        self.assertEqual((answer["verdict"], answer["commit"], answer["notes"], answer["outside_diff"]),
                         ("read", commit, "the notes", ["a.txt"]))

    def test_a_fix_reply_outside_diff_entry_with_its_file_and_why_reaches_the_reviewer_whole(self):
        entry = {"file": "checks/data.json", "why": "the delivery's environment wrote it"}
        self.fixed(status="done", notes="n", outside_diff=[entry, {"file": 3, "why": "x"}, "b.txt"], tests=["t"])
        self.commit_on_top()
        self.assertEqual(self.range()["outside_diff"], [entry, "b.txt"])

    def test_a_cut_fix_that_committed_on_the_verified_head_is_read_with_notes_saying_so(self):
        self.fixed()
        commit = self.commit_on_top()
        answer = self.range()
        self.assertEqual((answer["verdict"], answer["start_head"], answer["commit"], answer["changed_paths"],
                          answer["outside_diff"], answer["notes"]),
                         ("read", self.head, commit, ["cut.txt"], [], verify_rounds.CUT_NOTES))

    def test_a_cut_fix_that_left_no_commit_or_a_dirty_tree_is_uncommitted(self):
        self.fixed()
        self.assertEqual(self.range()["verdict"], "uncommitted")
        (self.repo / "cut.txt").write_text("cut\n")
        self.assertEqual(self.range()["verdict"], "uncommitted")
        self.commit_all("committed")
        (self.repo / "more.txt").write_text("more\n")
        self.assertEqual(self.range()["verdict"], "uncommitted")

    def test_a_cut_fix_of_an_earlier_round_is_not_the_current_rounds_reply(self):
        run = self.fixed(status="done", notes="earlier", outside_diff=[], tests=["t"])
        self.visit(run, "round", 2, "fix", {"verdict": "fix", "head": self.head, "results": [], "problems": []})
        self.enter(run, "fix", 2)
        self.commit_on_top()
        self.assertEqual(self.range()["notes"], verify_rounds.CUT_NOTES)

    def test_the_fix_range_without_a_holder_reads_no_ledger(self):
        answer = verify_rounds.fix_range(str(self.repo), self.head)
        self.assertEqual((answer["verdict"], "notes" in answer), ("read", False))

    def test_the_fix_range_command_takes_an_optional_holder(self):
        self.fixed()
        commit = self.commit_on_top()
        done = self.run_tool("fix-range", "--worktree-path", str(self.repo), "--head", self.head,
                             "--holder", self.holder)
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = json.loads(done.stdout)
        self.assertEqual((answer["verdict"], answer["commit"], answer["notes"]),
                         ("read", commit, verify_rounds.CUT_NOTES))

    def cut_retest(self) -> str:
        run = self.verify_run()
        self.visit(run, "round", 1, "retest", {"verdict": "retest", "head": self.head})
        self.visit(run, "retest", 1, "out-of-bounds", {"bound": "wall-time"})
        return verify_rounds.retested(self.holder, str(self.repo))["verdict"]

    def test_a_cut_retest_that_left_the_head_and_the_tree_alone_is_cut(self):
        self.assertEqual(self.cut_retest(), "cut")

    def test_a_cut_retest_that_committed_is_committed(self):
        self.commit_on_top()
        self.assertEqual(self.cut_retest(), "committed")

    def test_a_cut_retest_that_left_the_tree_dirty_is_untested(self):
        (self.repo / "scratch.txt").write_text("x\n")
        self.assertEqual(self.cut_retest(), "untested")

    def test_a_pass_after_a_cut_retest_at_the_same_head_clears_the_pending_start(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.assertEqual(self.round()["verdict"], "retest")
        self.visit(run, "retested", 1, "cut", {"verdict": "cut"})
        self.visit(run, "checks", 2, "passed", document("passed", head=C))
        self.assertEqual(self.round()["verdict"], "passed")

    def test_a_synced_pass_that_skipped_every_check_after_a_cut_retest_leaves_the_start_pending(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.visit(run, "retested", 1, "cut", {"verdict": "cut"})
        skipped = {"id": "lint", "status": "skipped", "summary": "passed earlier", "reason": "passed earlier"}
        self.visit(run, "checks", 2, "passed", {**document("passed", head=C, results=[skipped]), "synced_since": C})
        self.assertEqual(verify_rounds.untested_start(verify_rounds.verify_runs(self.holder)), S)

    def test_a_pass_at_a_new_head_after_a_committed_retest_clears_the_pending_start(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.assertEqual(self.round()["verdict"], "retest")
        self.visit(run, "retested", 1, "committed", {"verdict": "committed"})
        self.visit(run, "checks", 2, "passed", document("passed", head=H))
        self.assertIsNone(verify_rounds.untested_start(verify_rounds.verify_runs(self.holder)))

    def test_a_pass_at_the_same_head_after_a_committed_retest_leaves_the_start_pending(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.visit(run, "retested", 1, "committed", {"verdict": "committed"})
        self.visit(run, "checks", 2, "passed", document("passed", head=C))
        self.assertEqual(verify_rounds.untested_start(verify_rounds.verify_runs(self.holder)), S)

    def test_a_pass_at_another_head_after_a_cut_retest_leaves_the_start_pending(self):
        run = self.verified(FAILED)
        self.fix(run)
        self.ws_check(run, S, C)
        self.visit(run, "rerun", 1, "passed", document("passed", head=C))
        self.visit(run, "retested", 1, "cut", {"verdict": "cut"})
        self.visit(run, "checks", 2, "passed", document("passed", head=H))
        self.assertEqual(verify_rounds.untested_start(verify_rounds.verify_runs(self.holder)), S)


class PackageTest(unittest.TestCase):
    def test_no_engine_module_imports_verify_rounds(self):
        directory = Path(engine_ledger.__file__).parent
        self.assertNotIn(directory / "verify_rounds.py", size_caps.engine_modules(directory))


if __name__ == "__main__":
    unittest.main()
