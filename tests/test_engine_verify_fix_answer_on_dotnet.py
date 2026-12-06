"""An answer given at a verify stop is read by one more fix when the next verify run's round is spent (issue 2331).

Run 3384's shape: the default entry runs a verification that fails, a blocked fix stops `verify-fix`, and the owner's
continue builds a new `verify` child whose round is spent (it repeats the failure the first fix addressed). The round
went straight to the `verify` stop, so the answer was never read. The `spent-gate` decide step sends a spent round to
`fix` when `run.answered` is a verify stop, once per run. The whole-delivery case runs the stubbed world
(`tests/engine_stubbed_world.py`); the replay cases walk the shipped `verify` procedure in this process."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import StartSession, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_verify_fixtures import FORMAT, FOUR, NO_UNRELATED, PASS_ATTESTED, RETESTED, TWO_SPACES, fixing
from tests.engine_verify_replay import (FIRST, INPUTS, PREFLIGHT, START, VERIFY, FOUND, events_of,
                                        fix_range, fix_reply, round_of)
from tests.test_verify_rounds import FINDING
from tests.engine_verify_rounds_support import RoundsCase
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the whole-delivery case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("verify",), only=("spent-gate",))
ANSWER = "Indent fixture/greeting.json with two spaces and go on.\n"
BLOCKED = {"reply": {"status": "blocked", "notes": "n", "tests": [], "outside_diff": [], "unrelated": NO_UNRELATED},
           "same_head": {}}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class VerifyFixAnswerTest(RoundsCase):
    def test_an_answer_at_verify_fix_after_a_repeated_failure_is_read_by_the_next_fix_and_the_run_lands(self):
        run = self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix#1": BLOCKED,
            "fix#2": fixing("fixture/greeting.json", TWO_SPACES, tests=["checks/check_format.py"]),
            "fix-review": PASS_ATTESTED, "retest": RETESTED})  # the blocked first fix recorded no test, so the landing is retested
        self.stopped(run, run.deliver(plan=None), "verify-fix", "owner-decision")
        first = self.verify(run)
        self.assertIn(("fix", "blocked"), run.transitions(first))
        self.assertIn(("fixed", "not-done"), run.transitions(first))
        root = run.runs()[0]
        count = len(run.events(root))
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        done = run.deliver(plan=None, answer=answer)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual([e for e in run.events(root)[count:] if e["event"] == "answer_unread"], [])
        second = self.verify(run, last=True)
        self.assertNotEqual(second, first)
        walk = run.transitions(second)
        spent = walk.index(("round", "spent"))
        self.assertEqual(walk[spent + 1:spent + 3], [("spent-gate", "answer"), ("fix", "done")])
        prompt = (second / "sessions/fix.1.prompt.md").read_text("utf-8")
        self.assertIn("BEGIN OWNER ANSWER", prompt)
        self.assertIn(ANSWER.strip(), prompt)
        self.merged(run)


class SpentGateReplayTest(unittest.TestCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on this module's coverage
        return super().run(result)

    def replay(self, answered: str | None, *steps: tuple, then: tuple = (), rounds: list | None = None) -> engine_core.Replay:
        """The shipped procedure replayed over `steps`, then (when `then` is given) a continue of the `round` stop and
        `then`'s steps, with `answered` as the stop the standing answer was given at and `rounds` the ledger's."""
        inputs = {**INPUTS, "answered": answered, "rounds": rounds or []}
        events = events_of(steps)
        if then:
            visit = engine_core.result_visits(VERIFY, inputs, events)["round"]
            events += [{"type": "continued", "step": "round", "visit": visit}, *events_of(then)]
        result = engine_core.replay(VERIFY, inputs, events)
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: STEPS.record({("verify", step) for step in reached}))
        return result

    SPENT = (("preflight", "clear", PREFLIGHT), ("checks", "failed", round_of("fix")),
             ("round", "spent", round_of("spent", head=START)))

    def test_a_spent_round_with_an_answer_at_verify_fix_goes_to_the_fix(self):
        result = self.replay("verify-fix", *self.SPENT)

        self.assertEqual((type(result.action), result.action.step), (StartSession, "fix"))
        self.assertIn(("spent-gate", "answer"), edges_of(result))

    def test_a_second_spent_round_after_the_answered_fix_ends_at_verify(self):
        fixed = (*self.SPENT, ("fix", "done", fix_reply(START, FIRST)),
                 ("ws-check", "read", fix_range(START, FIRST)),
                 ("fix-review", "findings", FOUND))
        # the round stop's continue (ordinal 1) rewinds to `round`, which restores the gate's visit count: the round the
        # ledger recorded at that stop (`rounds`) is what tells the gate an answered fix was already walked
        rounds = [{"round": 1, "findings": [FINDING], "from": 1, "until": None}]
        self.assertEqual(self.replay("verify-fix", *fixed, rounds=rounds).action, Stop("verify-round", "nothing", "round"))

        result = self.replay("verify-fix", *fixed, rounds=rounds,
                             then=(("round", "spent", round_of("spent", head=FIRST)),))

        self.assertEqual(result.action, Stop("verify", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-2:], [("round", "spent"), ("spent-gate", "stop")])

    def test_a_spent_round_with_no_answer_stops_at_verify(self):
        result = self.replay(None, *self.SPENT)

        self.assertEqual(result.action, Stop("verify", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-2:], [("round", "spent"), ("spent-gate", "stop")])


if __name__ == "__main__":
    unittest.main()
