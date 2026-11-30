"""Scenario tests for the verification of the shipped `deliver` procedure: the failing id, the untested fix and the
selection of the checks, each run as a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`). The module checks the coverage of the `verify` steps it judges (`JUDGED`)."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures, FixtureProject
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_verify_fixtures import (ATTESTED, FORMAT, FOUR, PASS_ATTESTED, PASS_PLAIN, RETESTED, TWO_SPACES,
                                          fixing, implementing)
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


JUDGED = ("preflight", "checks", "round", "fix", "fixed", "ws-check", "fix-review", "narrowing", "fix-review-again",
          "narrowing-again", "rerun", "retest", "retested")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)

MEMBER_A = "checks/check_member_a.py"
MEMBER_B = "checks/check_member_b.py"
# A check that fails and records itself the way the suite runner does: a line `suite-runner: failed <member>`.
FAILS_ON_A = {MEMBER_A: (
    "import sys\nimport unittest\n\n\nclass MemberATest(unittest.TestCase):\n    def test_a(self):\n"
    f"        sys.stderr.write('\\nsuite-runner: failed {MEMBER_A}\\n')\n        self.fail('a')\n")}


def _fails_until(member: str, needs: str, after: str | None = None) -> str:
    """A check that records `member` as failed, the way the suite runner does, until the fix has added `needs`; it
    stays silent until `after` exists, so each round fails on one member only."""
    gate = "" if after is None else f"        if not (ROOT / {after!r}).exists():\n            return\n"
    return ("import sys\nimport unittest\nfrom pathlib import Path\n\nROOT = Path(__file__).resolve().parents[1]\n\n\n"
            "class MemberTest(unittest.TestCase):\n    def test_member(self):\n" + gate +
            f"        if (ROOT / {needs!r}).exists():\n            return\n"
            f"        sys.stderr.write('\\nsuite-runner: failed checks/check_{member}.py\\n')\n"
            "        self.fail('member')\n")


# Three members that fail one after another: the first until the fix adds fixture/second.py, the second then until it
# adds fixture/third.py, the third then until it adds fixture/fourth.py.
FAILS_IN_TURN = {
    "checks/check_first.py": _fails_until("first", "fixture/second.py"),
    "checks/check_second.py": _fails_until("second", "fixture/third.py", after="fixture/second.py"),
    "checks/check_third.py": _fails_until("third", "fixture/fourth.py", after="fixture/third.py")}

# Member A fails at first and again once the second fix has added fixture/third.py; member B fails in between.
FAILS_ON_A_THEN_B_THEN_A = {
    MEMBER_A: (
        "import sys\nimport unittest\nfrom pathlib import Path\n\nROOT = Path(__file__).resolve().parents[1]\n\n\n"
        "class MemberATest(unittest.TestCase):\n    def test_a(self):\n"
        "        if (ROOT / 'fixture/second.py').exists() and not (ROOT / 'fixture/third.py').exists():\n"
        "            return\n"
        f"        sys.stderr.write('\\nsuite-runner: failed {MEMBER_A}\\n')\n        self.fail('a')\n"),
    MEMBER_B: (
        "import sys\nimport unittest\nfrom pathlib import Path\n\nROOT = Path(__file__).resolve().parents[1]\n\n\n"
        "class MemberBTest(unittest.TestCase):\n    def test_b(self):\n"
        "        if not (ROOT / 'fixture/second.py').exists() or (ROOT / 'fixture/third.py').exists():\n"
        "            return\n"
        f"        sys.stderr.write('\\nsuite-runner: failed {MEMBER_B}\\n')\n        self.fail('b')\n")}

# The fixture's main branch with `fixture/greet.py` not compiling (so `lint` fails until the fix) and three suite members:
# `check_member_a` fails with it, `check_member_b` passes, and both name `fixture/first.py`, so a change to it selects both.
BROKEN_GREET = 'def greet(name: str) -> str\n    return f"Hello, {name}."\n'
FIXED_GREET = 'def greet(name: str) -> str:\n    return f"Hello, {name}."\n'
MEMBER_A_CHECK = ("# covers fixture/first.py\nimport unittest\n\nfrom fixture.greet import greet\n\n\n"
                  "class MemberATest(unittest.TestCase):\n    def test_a(self):\n"
                  "        self.assertEqual(greet('Ada'), 'Hello, Ada.')\n")
MEMBER_B_CHECK = ("# covers fixture/first.py\nimport unittest\n\n\nclass MemberBTest(unittest.TestCase):\n"
                  "    def test_b(self):\n        self.assertTrue(True)\n")
SUITE = ("agent-workflow-tests *args:\n  runner {{args}} \\\n    checks/check_greet.py \\\n"
         "    checks/check_other.py \\\n    checks/check_member_a.py \\\n    checks/check_member_b.py\n")
LINT_AND_A_FAIL = {"fixture/greet.py": BROKEN_GREET, "suite.just": SUITE,
                   "checks/check_member_a.py": MEMBER_A_CHECK, "checks/check_member_b.py": MEMBER_B_CHECK}


class StubbedVerifyTest(Scenario):
    def test_a_failing_verification_id_with_no_fix_reply_stops_verify_fix(self):
        broken = implementing("fixture/greet.py", 'def greet(name: str) -> str:\n    return f"Hi, {name}."\n')
        run = self.stubbed(replies={"implement": broken})

        self.finish(run, "verify-fix", "owner-decision")

        checks = self.stored(self.child(run, "verify"), "checks")
        self.assertEqual(checks["verdict"], "failed")
        self.assertEqual({r["id"]: r["status"] for r in checks["results"]}, {"lint": "pass", "test": "fail"})
        self.assertIs(next(r for r in checks["results"] if r["id"] == "test")["reran"], True)

    def test_an_untested_fix_is_reviewed_narrowed_and_retested(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix": fixing("fixture/greeting.json", TWO_SPACES), "fix-review": PASS_ATTESTED,
            "retest": RETESTED})

        self.finish(run, "done")

        walk = run.transitions(self.child(run, "verify"))
        for edge in (("round", "fix"), ("fixed", "done"), ("ws-check", "read"), ("fix-review", "pass"),
                     ("narrowing", "rerun-failed-only"), ("round", "retest"), ("retested", "done")):
            self.assertIn(edge, walk)

    def test_an_unusable_fix_review_is_asked_once_more_and_the_second_reply_is_narrowed(self):
        unusable = {"verdict": "findings", **ATTESTED,
                    "findings": [{"severity": "important", "file": "", "failing_input": "",
                                  "summary": "s", "kind": "other"}]}
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix": fixing("fixture/greeting.json", TWO_SPACES),
            "fix-review": unusable, "fix-review-again": PASS_ATTESTED, "retest": RETESTED})

        self.finish(run, "done")

        walk = run.transitions(self.child(run, "verify"))
        for edge in (("narrowing", "unusable"), ("fix-review-again", "pass"),
                     ("narrowing-again", "rerun-failed-only")):
            self.assertIn(edge, walk)

    def test_an_id_whose_condition_matches_no_changed_path_is_recorded_skipped_with_its_reason(self):
        conditions = {"lint": {"when_changed": ["docs/**"], "skip_reason": "no documentation changed"}}
        run = self.stubbed(conditions=conditions)

        self.finish(run, "done")

        results = self.stored(self.child(run, "verify"), "checks")["results"]
        self.assertEqual([r["id"] for r in results], FixtureProject.VERIFICATION)
        lint, test = results
        self.assertEqual((lint["status"], lint["reason"]), ("skipped", "no documentation changed"))
        self.assertEqual(test["status"], "pass")

    def test_a_round_that_fails_on_the_member_the_previous_fix_addressed_stops_verify(self):
        run = self.stubbed(extra_files=FAILS_ON_A, replies={
            "fix.1": fixing("fixture/second.py", "SECOND = 1\n", tests=[MEMBER_A]),
            "fix.2": fixing("fixture/third.py", "THIRD = 1\n", tests=[MEMBER_A]), "fix-review": PASS_PLAIN})

        self.finish(run, "verify", "owner-decision")

        verify = self.child(run, "verify", last=True)
        self.assertEqual(sum(1 for e in run.events(verify) if e["event"] == "step_entered" and e["step"] == "fix"), 1)
        spent = self.stored(verify, "round", 2)
        self.assertEqual(spent["verdict"], "spent")
        self.assertIn(["test", MEMBER_A], spent["repeated"])
        self.assertEqual(spent["named"], [{"finding": f"test: {MEMBER_A}", "restates": "round 1"}])

    def test_a_second_fix_that_leaves_a_failure_an_earlier_fix_addressed_stops_verify_naming_it(self):
        run = self.stubbed(extra_files=FAILS_ON_A_THEN_B_THEN_A, replies={
            "fix.1": fixing("fixture/second.py", "SECOND = 1\n", tests=[MEMBER_A]),
            "fix.2": fixing("fixture/third.py", "THIRD = 1\n", tests=[MEMBER_B]), "fix-review": PASS_PLAIN})

        line = self.finish(run, "verify", "owner-decision")

        verify = self.child(run, "verify", last=True)
        self.assertEqual(sum(1 for e in run.events(verify) if e["event"] == "step_entered" and e["step"] == "fix"), 2)
        named = [{"finding": f"test: {MEMBER_A}", "restates": "round 1"}]
        stop = [e for e in run.events(verify) if e["event"] == "stop_reached"][-1]
        self.assertEqual(stop["named"], named)
        self.assertTrue(line["detail"].endswith(f"test: {MEMBER_A} restates round 1."), line["detail"])

    def test_a_verify_failing_on_a_new_check_in_each_of_three_rounds_fixes_each_and_passes_on_the_fourth(self):
        run = self.stubbed(extra_files=FAILS_IN_TURN, replies={
            "fix.1": fixing("fixture/second.py", "SECOND = 1\n", tests=["checks/check_first.py"]),
            "fix.2": fixing("fixture/third.py", "THIRD = 1\n", tests=["checks/check_second.py"]),
            "fix.3": fixing("fixture/fourth.py", "FOURTH = 1\n", tests=["checks/check_third.py"]),
            "fix-review": PASS_PLAIN})

        self.finish(run, "done")

        verify = self.child(run, "verify", last=True)
        events = run.events(verify)
        self.assertEqual(sum(1 for e in events if e["event"] == "step_entered" and e["step"] == "fix"), 3)
        self.assertEqual(sum(1 for e in events if e["event"] == "review_round"), 3)
        self.assertNotIn(("round", "spent"), run.transitions(verify))
        self.assertFalse([e for e in events if e["event"] == "stop_reached"])

    def test_after_a_fix_touching_one_file_the_rerun_runs_the_failed_checks_and_only_that_files_touched_tests(self):
        run = self.stubbed(before_pull_request=True, extra_files=LINT_AND_A_FAIL, replies={
            "implement": implementing("fixture/first.py", "FIRST = 1\n", tests=[MEMBER_A]),
            "fix": fixing("fixture/greet.py", FIXED_GREET, tests=["checks/check_greet.py"]),
            "fix-review": PASS_PLAIN})

        self.finish(run, "done")

        verify = self.child(run, "verify")
        first = self.stored(verify, "checks")
        self.assertEqual([(r["id"], r["status"]) for r in first["results"]],
                         [("lint", "fail"), ("test-touched", "fail")])
        self.assertEqual(first["results"][1]["failed"], [MEMBER_A])
        self.assertEqual(first["results"][1]["selection"]["selected"], [MEMBER_A, MEMBER_B])
        rerun = self.stored(verify, "rerun")
        self.assertEqual(rerun["verdict"], "passed")
        lint, touched = rerun["results"]
        base = first["head"]
        self.assertEqual((lint["status"], lint["narrowed"], lint["base"]), ("pass", True, base))
        self.assertEqual((touched["status"], touched["narrowed"], touched["base"]), ("pass", True, base))
        self.assertEqual(touched["selection"]["members"], [MEMBER_A])
        self.assertEqual(touched["selection"]["selected"], ["checks/check_greet.py", MEMBER_A])
        self.assertEqual(touched["selection"]["changed"], ["fixture/greet.py"])
        self.assertIn(("narrowing", "rerun-failed-only"), run.transitions(verify))
        self.assertEqual(run.transitions(verify).count(("checks", "failed")), 1)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")

    def test_a_verify_fix_that_commits_and_is_cut_by_its_wall_bound_goes_on_to_the_checks(self):
        cut = {**fixing("fixture/second.py", "SECOND = 1\n", tests=[]), "result": "max-turns"}
        run = self.stubbed(extra_files={"checks/check_first.py": FAILS_IN_TURN["checks/check_first.py"]}, replies={
            "fix": cut, "fix-review": PASS_PLAIN, "retest": RETESTED})

        self.finish(run, "done")

        verify = self.child(run, "verify", last=True)
        walk = run.transitions(verify)
        self.assertIn(("fix", "out-of-bounds"), walk)
        self.assertEqual(walk[walk.index(("fix", "out-of-bounds")) + 1], ("ws-check", "read"))
        self.assertIn(("fix-review", "pass"), walk)
        self.assertIn(("rerun", "passed"), walk)
        self.assertFalse([e for e in run.events(verify) if e["event"] == "stop_reached"])
        rerun = self.stored(verify, "rerun")
        self.assertEqual(rerun["head"], self.stored(verify, "ws-check")["commit"])
        self.assertEqual(rerun["verdict"], "passed")
        self.assertIn("cut by its wall bound", self.stored(verify, "ws-check")["notes"])


if __name__ == "__main__":
    unittest.main()
