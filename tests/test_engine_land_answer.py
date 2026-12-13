"""A granted answer at a landing stop runs the `land-answer` round (issue 2573).

`deliver` names `answer-round`, a `call` step of the `land-answer` procedure that only a granted continue enters
(`grant`), and the stop `land-answer`, which every stop of the round ends at and which re-enters the round. The round
places the answer's worktree (`answer-placed`), pulls its pull request (`pull`), frees the land lock (`free`), runs the
answer fix (`answer-fix`, `answer-fixed`), has it reviewed (`answer-review`, `answer-graded`) and ends `done`, after which
`deliver` goes back to `verification`. Each case replays the shipped procedures in this process (`engine_core.replay`),
the core grading each decide step with the real graders; the action it takes next and the transitions it took are what
each test reads."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import engine_core, engine_session
from agent_tools.delivery.engine_core import Done, RunCall, StartSession, Stop
from tests.engine_look_support import HEAD, edges_of, ended, events_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_land_attempt_lock_steps import Walk, steps

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

DELIVER = json.loads((PROCEDURES / "deliver.json").read_text("utf-8"))
ROUND = json.loads((PROCEDURES / "land-answer.json").read_text("utf-8"))
DELIVERED = {"holder": "h", "issue": "1", "repo": "o/r", "repo_root": "/r", "answers": None}
ROUND_INPUTS = {key: DELIVERED[key] for key in ("holder", "issue", "repo", "repo_root")}
GRANTED = {"type": "continued", "step": "answer-round", "visit": None, "granted": True}
STEPS = StepCoverage(PROCEDURES, ("land-answer", "deliver", "default", "outline"),
                     only=("deliver.answer-round", "default.answer-round", "outline.answer-round",
                           *(f"land-answer.{step['id']}" for step in ROUND["steps"])))
H2 = "b" * 40
MERGE = "c" * 40
PLACED = ("answer-placed", "placed", {"worktree_path": "/w", "branch": "b", "integration_branch": "main",
                                      "head": HEAD, "base": HEAD, "read": False, "merge": MERGE})
PULLED = ("pull", "open", {"pr": 7})
FREED = ("free", "released")
FIXED = ("answer-fix", "done", {"status": "done", "notes": "n", "declines": [], "tests": ["checks/check_greet.py"],
                                "start_head": HEAD, "commit": H2})
COMMITTED = ("answer-fixed", "committed", {"verdict": "committed", "start_head": HEAD, "commit": H2, "notes": "n"})
PASS = ("answer-review", "pass", {"verdict": "pass", "findings": []})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replaying)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replaying)


class Replaying(unittest.TestCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on this module's coverage
        return super().run(result)


class LandAnswerReplayTest(Replaying, Walk):
    """The round replayed in this process; the `Walk` world holds the land lock the round's `free` step is run against."""


    def replay(self, *steps: tuple) -> engine_core.Replay:
        result = engine_core.replay(ROUND, ROUND_INPUTS, events_of(steps))
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: STEPS.record({("land-answer", step) for step in reached}))
        return result

    def test_the_round_frees_the_held_land_lock_before_its_fix_and_its_done_re_enters_verification(self):
        self.stub("opened", "open", result={"verdict": "open", "pr": 7})
        self.lock_held_at_head()  # the delivery's `land-attempt` child holds the lock at its head
        held = self.lock
        self.assertEqual(held, self.head)

        freed = self.run_command(steps("land-answer")["free"])  # the round's own `free` step, through `landing.main`

        self.assertEqual(freed["verdict"], "released")
        self.assertEqual([self.sha_of(argv) for argv in self.releases()], [held])
        self.assertIsNone(self.lock)
        before_fix = self.replay(PLACED, PULLED, ("free", freed["verdict"], freed)).action
        self.assertIsInstance(before_fix, StartSession)
        self.assertEqual((before_fix.step, before_fix.role), ("answer-fix", "implementer"))
        self.assertIsInstance(self.replay(PLACED, PULLED, FREED, FIXED, COMMITTED, PASS).action, Done)
        entered = engine_core.replay(DELIVER, DELIVERED, [GRANTED, *events_of(
            (("answer-round", "done", ended("done")),))]).action
        self.assertEqual((entered.step, entered.procedure), ("verification", "verify"))

    def test_the_round_walks_every_step_to_done_in_order(self):
        result = self.replay(PLACED, PULLED, FREED, FIXED, COMMITTED, PASS)

        self.assertIsInstance(result.action, Done)
        self.assertEqual(edges_of(result), [("answer-placed", "placed"), ("pull", "open"), ("free", "released"),
                                            ("answer-fix", "done"), ("answer-fixed", "committed"),
                                            ("answer-review", "pass"), ("answer-graded", "clear")])

    def test_a_fix_that_changed_nothing_ends_the_round_done(self):
        result = self.replay(PLACED, PULLED, FREED, FIXED, ("answer-fixed", "unchanged"))

        self.assertIsInstance(result.action, Done)

    def test_the_answer_review_reads_the_refused_merge_its_placement_named(self):
        action = self.replay(PLACED, PULLED, FREED, FIXED, COMMITTED).action

        self.assertIsInstance(action, StartSession)
        self.assertEqual(action.step, "answer-review")
        self.assertIn(("answer-placed.merge", MERGE), action.args)
        prompt = engine_session.render_prompt((PROCEDURES / action.prompt).read_text("utf-8"), action.args)
        self.assertIn(f"diff {MERGE}^1 {MERGE}", prompt)
        self.assertIn(f"diff {MERGE}^2 {MERGE}", prompt)
        self.assertIn(f"rev-list --first-parent --merges {MERGE}..{H2}", prompt)  # a later merge may hold the refusal
        self.assertIn(f"still missing at {H2}", prompt)  # a drop the fix restored is no finding

    def test_the_answer_fix_check_is_told_the_integration_branch_to_grade_a_clean_sync_with_main(self):
        fixed = next(step for step in ROUND["steps"] if step["id"] == "answer-fixed")

        self.assertEqual(fixed["subcommand"], "fixed")
        self.assertIn("answer-placed.integration_branch", fixed["in"])

    def test_each_failure_of_the_round_stops_it_at_a_stop_that_re_enters_the_placement(self):
        for name, steps, stop in (("a placement that errored", (("answer-placed", "error"),), "fix-stopped"),
                                  ("a closed pull request", (PLACED, ("pull", "closed")), "pull-stopped"),
                                  ("a lock left held", (PLACED, PULLED, ("free", "unreleased")), "unreleased-lock"),
                                  ("an unreviewed fix", (PLACED, PULLED, FREED, FIXED, COMMITTED,
                                                         ("answer-review", "findings", {"verdict": "findings",
                                                                                        "findings": []})),
                                   "review-stopped")):
            with self.subTest(name):
                action = self.replay(*steps).action

                self.assertEqual(action, Stop(stop, "owner-decision", "answer-placed"))


class DeliverAnswerRoundTest(Replaying):
    def replay(self, *steps: tuple, entry: str = "deliver") -> engine_core.Replay:
        procedure = DELIVER if entry == "deliver" else json.loads((PROCEDURES / f"{entry}.json").read_text("utf-8"))
        result = engine_core.replay(procedure, DELIVERED, [GRANTED, *events_of(steps)])
        self.addCleanup(lambda: STEPS.record({(entry, "answer-round")}))
        return result

    def test_the_default_and_outline_entries_enter_the_round_on_a_granted_continue_too(self):
        for entry in ("default", "outline"):
            with self.subTest(entry):
                action = self.replay(entry=entry).action
                self.assertIsInstance(action, RunCall)
                self.assertEqual((action.step, action.procedure, action.visit), ("answer-round", "land-answer", 1))
                done = self.replay(("answer-round", "done", ended("done")), entry=entry).action
                self.assertEqual((done.step, done.procedure), ("verification", "verify"))

    def test_a_granted_continue_enters_the_round_whatever_step_was_pending(self):
        action = self.replay().action

        self.assertIsInstance(action, RunCall)
        self.assertEqual((action.step, action.procedure, action.visit), ("answer-round", "land-answer", 1))

    def test_a_finished_round_returns_to_verification_and_a_failed_one_stops_at_land_answer(self):
        done = self.replay(("answer-round", "done", ended("done"))).action
        self.assertIsInstance(done, RunCall)
        self.assertEqual((done.step, done.procedure), ("verification", "verify"))
        for outcome in ("pull-stopped", "unreleased-lock", "fix-stopped", "review-stopped"):
            with self.subTest(outcome):
                stopped = self.replay(("answer-round", outcome, ended(outcome))).action
                self.assertEqual(stopped, Stop("land-answer", "owner-decision", "answer-round"))
        self.assertEqual(self.replay(("answer-round", "claim-lost", ended("claim-lost"))).action,
                         Stop("claim-lost", "owner-decision", "start"))


if __name__ == "__main__":
    unittest.main()
