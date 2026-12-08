"""An answer given at a stop of the look is read by one answer fix and the run asks the look again (issue 2363).

The delivery runs the stubbed world (`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that sends a
marked issue down the direct lane: the owner's `changes` answer is applied by a fix that finds nothing to change, so the
run stops at `look-fix`; the owner's continue with an answer file starts a new look run whose `look-answered` gate sends
the answer to the `answer-fix`, whose commit is reviewed, graded and read again before it is published."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import FIXED, PASSING, LookRun, assert_in_order
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the whole-delivery case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("look",), only=("answer-fix", "answer-fixed", "answer-review", "answer-graded",
                                                  "relooked"))
ANSWER = "Greet in French as the fix did, and go on.\n"


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookAnswerTest(LookRun):
    def test_an_answer_at_look_fix_is_read_by_the_answer_fix_and_the_run_asks_the_look_again(self):
        applied = {"reply": {"status": "done", "notes": "already applied", "tests": ["t"], "declines": []},
                   "same_head": {}}
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": applied, "answer-fix": FIXED,
                                                    "answer-review": PASSING})
        procedures, pr, head = self.asked(run)
        self.changes(run, pr, head)
        self.stopped(run, run.deliver(procedures), "look-fix", "owner-decision")
        root = run.runs()[0]
        count = len(run.events(root))
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        done = run.deliver(procedures, answer=answer)

        self.stopped(run, done, "awaiting-look", "owner-look")
        self.assertEqual([e for e in run.events(root)[count:] if e["event"] == "answer_unread"], [])
        newest = self.newest(run)
        assert_in_order(self, run.transitions(newest), ("look-answered", "answer"), ("answer-placed", "placed"),
                        ("answer-bound", "answer"), ("answer-fix", "done"), ("answer-fixed", "committed"),
                        ("answer-review", "pass"), ("answer-graded", "clear"), ("relooked", "first"))
        prompt = (newest / "sessions/answer-fix.1.prompt.md").read_text("utf-8")
        self.assertIn("BEGIN OWNER ANSWER", prompt)
        self.assertIn(ANSWER.strip(), prompt)
        self.assertEqual(self.keys(run).count("owner-fix"), 1)
        self.assertEqual(self.keys(run).count("answer-fix"), 1)
        self.assertNotEqual(run.origin_tip(run.branch), head)


if __name__ == "__main__":
    unittest.main()
