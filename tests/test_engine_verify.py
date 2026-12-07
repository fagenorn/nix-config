"""Branch tests of the verification of the shipped `verify` procedure: the failing id with no fix, the untested fix and its
retest, a failure a fix addressed that fails again, a verification that fails on a new check each round and a fix cut by its
wall bound. Each is replayed in this process.

`engine_core.replay` walks the shipped `verify` procedure over prepared `entered` and `outcome` events (`replayed` in
`tests/engine_verify_replay.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads. Each round a test walks is the answer of the real
`verify-rounds round-reviewed` command over an engine ledger of the steps before it (`Verification`), so a repeated failure
is `spent` and named, an untested fix is `retest` from the verified head before it and a new failure is a new `fix`. The
module's coverage judges the steps (`JUDGED`) from those transitions: a step it names is walked here and run at step level
elsewhere (`verified-tree` in `tests/test_verified_tree.py` and `tests/test_verified_tree_narrowed.py`, `verify-rounds` in
`tests/test_verify_rounds.py`, the graders in `tests/test_engine_graders.py`); the whole stubbed delivery of
`tests/test_engine_verify_retest_on_dotnet.py` keeps the one walk of the route through the real shell. The unusable fix review asked
once more is `tests/test_engine_verify_fix_review.py`'s, a condition that matches no changed path is
`test_verified_tree.RunTest`'s and the narrowed rerun of the failed id and the touched tests of the fix is
`tests/test_verified_tree_narrowed.py`'s."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_ledger, engine_rounds, verify_rounds
from agent_tools.delivery.engine_core import Done, Stop
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_verify_replay import (FIRST, PASSED_REVIEW, PREFLIGHT, SECOND, START, THIRD, VERIFY_ROUND, Verification, fix_range,
                                        replayed_case, round_of)
from tests.test_verify_rounds import LINT_PASS, document, failing

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("preflight", "checks", "round", "fix", "fixed", "ws-check", "fix-review", "narrowing", "rerun", "retest",
          "retested")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)
Replayed = replayed_case(STEPS)

MEMBER_A = "checks/check_member_a.py"
MEMBER_B = "checks/check_member_b.py"
VERIFY = Stop("verify", "owner-decision", "checks")


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def failing_on(*members: str, head: str = START) -> dict:
    """A failed read of the checks whose `test` id failed on `members`, the way the suite runner records them."""
    return document("failed", head=head, results=[LINT_PASS, failing("s", failed=list(members))])


class StubbedVerifyTest(Verification, Replayed):
    def fixing(self, commit: str, member: str, start: str = START, again: dict | None = None) -> None:
        """A fix of the round just read that ran `member`, its reviewed range and the narrowed rerun that read `again`."""
        self.fixed(commit, PASSED_REVIEW, narrowing="rerun-failed-only", start=start, tests=[member])
        self.report("rerun", "failed" if again else "passed", again or document("passed", head=commit))
        self.continued("round")

    def test_a_failing_verification_id_with_no_fix_reply_stops_verify_fix(self):
        steps = [("preflight", "clear", PREFLIGHT), ("checks", "failed", {}), ("round", "fix", round_of("fix")),
                 ("fix", "no-reply")]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("verify-fix", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-2:], [("round", "fix"), ("fix", "no-reply")])

    def test_an_untested_fix_is_reviewed_narrowed_and_retested(self):
        self.failed_verification()
        self.read_round()
        self.fixed(FIRST, PASSED_REVIEW, narrowing="rerun-failed-only", tests=[])
        self.report("rerun", "passed", document("passed", head=FIRST))
        self.continued("round")

        answer = self.read_round()

        self.assertEqual((answer["verdict"], answer["start_head"], answer["head"]), ("retest", START, FIRST))
        self.assertEqual(self.halts(), [VERIFY_ROUND])
        self.report("retest", "done", {"status": "done", "tests": ["checks/check_format.py"], "clean": True})
        self.report("retested", "done", {"verdict": "done"})
        self.assertEqual(self.replay(*self.walked).action, Done())
        history = self.history()
        for edge in (("round", "fix"), ("fixed", "done"), ("ws-check", "read"), ("fix-review", "pass"),
                     ("narrowing", "rerun-failed-only"), ("round", "retest"), ("retested", "done")):
            self.assertIn(edge, history)

    def test_a_round_that_fails_on_the_member_the_previous_fix_addressed_stops_verify(self):
        again = failing_on(MEMBER_A, head=FIRST)
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "failed", failing_on(MEMBER_A))
        self.read_round()
        self.fixing(FIRST, MEMBER_A, again=again)

        spent = self.read_round()

        self.assertEqual(spent["verdict"], "spent")
        self.assertEqual(self.halts(), [VERIFY_ROUND])
        self.assertIn(["test", MEMBER_A], spent["repeated"])
        self.assertEqual(spent["named"], [{"finding": f"test: {MEMBER_A}", "restates": "round 1"}])
        self.assertEqual(self.replay(*self.walked).action, VERIFY)
        self.assertEqual([step for step, _ in self.sessions(*self.walked)].count("fix"), 1)

    def test_a_second_fix_that_leaves_a_failure_an_earlier_fix_addressed_stops_verify_naming_it(self):
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "failed", failing_on(MEMBER_A))
        self.read_round()
        self.fixing(FIRST, MEMBER_A, again=failing_on(MEMBER_B, head=FIRST))
        self.read_round()
        self.fixing(SECOND, MEMBER_B, start=FIRST, again=failing_on(MEMBER_A, head=SECOND))

        spent = self.read_round()

        named = [{"finding": f"test: {MEMBER_A}", "restates": "round 1"}]
        self.assertEqual((spent["verdict"], spent["named"]), ("spent", named))
        self.assertEqual(self.halts(), [VERIFY_ROUND] * 2)
        self.assertEqual(self.replay(*self.walked).action, VERIFY)
        self.assertEqual([step for step, _ in self.sessions(*self.walked)].count("fix"), 2)
        stop = self.replay(*self.walked).transitions[-1]
        self.assertEqual((stop.step, stop.outcome, stop.target), ("spent-gate", "stop", "verify"))
        self.assertEqual(list(stop.named), named)
        ledger = engine_ledger.replay(self.verify / "events.jsonl")
        self.assertEqual(engine_rounds.stop_names(self.verify, ledger, stop), named)
        self.assertEqual(engine_rounds.named_sentence(named), f" test: {MEMBER_A} restates round 1.")

    def test_a_verify_failing_on_a_new_check_in_each_of_three_rounds_fixes_each_and_passes_on_the_fourth(self):
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "failed", failing_on("checks/check_first.py"))
        verdicts = [self.read_round()["verdict"]]
        self.fixing(FIRST, "checks/check_first.py", again=failing_on("checks/check_second.py", head=FIRST))
        verdicts.append(self.read_round()["verdict"])
        self.fixing(SECOND, "checks/check_second.py", start=FIRST, again=failing_on("checks/check_third.py", head=SECOND))
        verdicts.append(self.read_round()["verdict"])
        self.fixing(THIRD, "checks/check_third.py", start=SECOND)
        verdicts.append(self.read_round()["verdict"])

        self.assertEqual(verdicts, ["fix", "fix", "fix", "passed"])
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Done())
        self.assertEqual(self.halts(), [VERIFY_ROUND] * 3)
        self.assertEqual([step for step, _ in self.sessions(*self.walked)].count("fix"), 3)
        self.assertNotIn(("round", "spent"), self.history())

    def test_a_verify_fix_that_commits_and_is_cut_by_its_wall_bound_goes_on_to_the_checks(self):
        self.failed_verification()
        self.read_round()
        self.report("fix", "out-of-bounds", {"bound": "wall"})
        self.report("ws-check", "read", fix_range(START, FIRST, notes=verify_rounds.CUT_NOTES))
        self.report("fix-review", "pass", PASSED_REVIEW)
        self.report("narrowing", "rerun-failed-only")
        self.report("rerun", "passed", document("passed", head=FIRST))
        self.continued("round")

        answer = self.read_round()

        self.assertEqual((answer["verdict"], answer["head"]), ("retest", FIRST))
        self.assertEqual(self.halts(), [VERIFY_ROUND])
        history = self.history()
        self.assertEqual(history[history.index(("fix", "out-of-bounds")) + 1], ("ws-check", "read"))
        self.assertIn(("fix-review", "pass"), history)
        self.assertIn(("rerun", "passed"), history)
        self.assertEqual(self.replay(*self.walked).action.step, "retest")


if __name__ == "__main__":
    unittest.main()
