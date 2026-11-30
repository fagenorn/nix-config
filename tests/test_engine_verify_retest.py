"""Tests of the retest of an untested fix in the fix rounds of the shipped `verify` procedure and each stop it reaches. The
retest keeps one whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`), the walk of the route
through the real shell; each stop is replayed in this process.

`engine_core.replay` walks the shipped `verify` procedure over prepared `entered` and `outcome` events (`replayed` in
`tests/engine_verify_replay.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads. The module's coverage judges the steps (`JUDGED`) from the
whole delivery's visits and those transitions: a step it names is also run at step level elsewhere (`verify-rounds retested`
in `tests/test_verify_rounds.py`: a reply with no test, a reply that says dirty and an untracked file whatever the reply
says each answer `untested` or `dirty`). The repeated failure that holds across a stop and a continue is the real `verify-rounds`
command over the ledger of two verify runs of one delivery (`Verification`); the module's runs of the whole delivery take
their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_verify_fixtures import RETESTED
from tests.engine_verify_replay import (FIRST, FOUND, PASSED_REVIEW, PREFLIGHT, SECOND, START, VERIFY_ROUND, Verification, fix_range,
                                        fix_reply, replayed_case, round_of)
from tests.engine_verify_rounds_support import RoundsCase
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the whole delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("preflight", "checks", "round", "fix", "fixed", "ws-check", "fix-review", "narrowing", "rerun", "retest",
          "retested")

STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)
Replayed = replayed_case(STEPS)

# a verify run up to the retest of its untested fix: the round that asks for it and the retest session's reply
RETEST = [("preflight", "clear", PREFLIGHT), ("checks", "failed", {}), ("round", "fix", round_of("fix")),
          ("fix", "done", fix_reply(START, FIRST, tests=[])), ("ws-check", "read", fix_range(START, FIRST)),
          ("fix-review", "pass", PASSED_REVIEW), ("rerun", "passed", {"verdict": "passed", "head": FIRST}),
          ("continued", "round"), ("round", "retest", round_of("retest", head=FIRST, start_head=START)),
          ("retest", "done", {"status": "done", "tests": [], "clean": True})]


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__])


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__])


class RoundsTest(RoundsCase):
    def test_an_untested_fix_is_retested_before_the_run_goes_on(self):
        run = self.untested(RETESTED)

        self.finish(run, "done")

        walk = self.walk(run)
        self.assertIn(("round", "retest"), walk)
        self.assertIn(("retested", "done"), walk[walk.index(("round", "retest")):])
        verify = self.verify(run)
        prompt = self.launch(run, "retest")["prompt"]
        self.assertIn(self.stored(verify, "checks")["head"], prompt)
        self.assertIn(self.stored(verify, "rerun")["head"], prompt)
        self.merged(run)


class RetestStopsTest(Verification, Replayed):
    def test_a_retest_with_no_recorded_test_stops_verify_fix(self):
        result = self.replay(*RETEST, ("retested", "untested"))

        self.assertEqual(result.action, Stop("verify-fix", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-2:], [("retest", "done"), ("retested", "untested")])

    def test_a_retest_that_leaves_the_tree_dirty_stops_verify_fix(self):
        result = self.replay(*RETEST, ("retested", "dirty"))

        self.assertEqual(result.action, Stop("verify-fix", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-2:], [("retest", "done"), ("retested", "dirty")])

    def test_the_repeated_failure_stop_holds_across_a_stop_and_a_continue(self):
        self.failed_verification()
        self.read_round()
        self.fixed(FIRST, FOUND)
        self.continued("round")
        self.read_round()
        self.fixed(SECOND, FOUND, start=FIRST)
        self.continued("round")
        self.assertEqual(self.read_round()["verdict"], "review-spent")
        self.assertEqual(self.halts(), [VERIFY_ROUND, VERIFY_ROUND])
        self.assertEqual(self.replay(*self.walked).action, Stop("verify-fix-review", "owner-decision", "checks"))

        self.again()
        self.failed_verification()

        self.assertEqual(self.read_round()["verdict"], "spent")
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Stop("verify", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-1], ("round", "spent"))
        self.assertEqual(self.sessions(*self.walked), [])


if __name__ == "__main__":
    unittest.main()
