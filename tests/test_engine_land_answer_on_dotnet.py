"""A granted answer at a landing stop runs one fix round, then the checks, the review and the gate, and lands (issue 2573).

The delivery runs the stubbed world (`tests/engine_stubbed_world.py`): its pull request is closed before the run, so the
land attempt stops at `land`. The pull request is opened again and the owner's continue with `--answer` and `--grant owner`
enters the `land-answer` round (`deliver`'s `answer-round`), whose `answer-fix` reads the answer; `deliver` then runs the
verification, the look gate and the land gate again, and a new land attempt takes the lock and merges."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing
from tests.engine_look_support import FIXED, PASSING, assert_in_order
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the whole-delivery case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("land-answer",), only=("answer-placed", "pull", "free", "answer-fix", "answer-fixed",
                                                         "answer-review", "answer-graded"))
ANSWER = "Greet in French as the fix did, and go on.\n"


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LandAnswerTest(Landing):
    def test_a_granted_answer_at_a_landing_stop_runs_one_fix_round_then_the_checks_review_and_gate_and_lands(self):
        run = self.stubbed(forge_events=("close-pull",), replies={"answer-fix": FIXED, "answer-review": PASSING})
        self.finish(run, "land", "owner-decision")
        run.reopen_pull(1)
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        done = run.deliver(answer=answer, grant="owner")

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        root = run.runs()[0]
        calls = [e["step"] for e in run.events(root) if e["event"] == "step_entered"]
        self.assertEqual(calls.count("answer-round"), 1)
        round_run = self.child(run, "land-answer")
        assert_in_order(self, run.transitions(round_run), ("answer-placed", "placed"), ("pull", "open"),
                        ("free", "released"), ("answer-fix", "done"), ("answer-fixed", "committed"),
                        ("answer-review", "pass"), ("answer-graded", "clear"))
        self.assertEqual(self.keys(run).count("answer-fix"), 1)
        prompt = (round_run / "sessions/answer-fix.1.prompt.md").read_text("utf-8")
        self.assertIn("BEGIN OWNER ANSWER", prompt)
        self.assertIn(ANSWER.strip(), prompt)
        self.assertLess(self.keys(run).index("answer-fix"), self.keys(run).index("answer-review"))
        walk = run.transitions(root)
        assert_in_order(self, walk, ("answer-round", "done"), ("verification", "done"))
        self.assertEqual([step for step, _ in walk[walk.index(("answer-round", "done")):]
                          if step in ("look-gate", "land-gate", "landing")], ["look-gate", "land-gate", "landing"])
        self.assertEqual([p["state"] for p in run.pulls()], ["MERGED"])
        self.assertEqual(run.lock_refs(), {})
        self.assertIn("Bonjour", self.main_file(run, "fixture/greet_fr.py"))
        continued = [e for e in run.events(root) if e["event"] == "run_continued" and "grant" in e]
        self.assertEqual([(e["step"], e["grant"]) for e in continued], [("answer-round", {"by": "owner"})])
        status = json.loads(run.status().stdout)
        self.assertEqual([(g["by"], g["stop"]) for g in status["grants"]], [("owner", "land")])


if __name__ == "__main__":
    unittest.main()
