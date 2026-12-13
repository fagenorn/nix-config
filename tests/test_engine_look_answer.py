"""An answer given at a stop of the look route is read by the look run's answer fix (issue 2363).

The look run's first step is the `look-answered` gate: an answer at a stop of the look route (the verify, checks, sync and
look stops) goes to `answer-placed` (the worktree and the published head), then `answer-bound` (an answer a step already
read is not applied again) and `answer-fix`, whose commit is checked by `answer-fixed`, reviewed by `answer-review`,
graded by `look-reviewed` and read again by `relooked` before `prepare`. Each case replays the shipped `look` procedure in
this process (`engine_core.replay`): the core grades each decide step with the real graders and the action it takes next,
with the transitions it took, is what each test reads. The whole-delivery case is `tests/test_engine_look_answer_on_dotnet.py`."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import engine_core, engine_session
from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from tests.engine_look_support import DELIVERED, HEAD, HOLDER, LOOK, Replayed, edges_of, ended, events_of, sessions_along
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_engine_graders import NAMED

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

STEPS = StepCoverage(PROCEDURES, ("look",), only=("look-answered", "answer-placed", "answer-bound", "answer-fix",
                                                  "answer-fixed", "answer-review", "answer-graded", "relooked"))
H2 = "b" * 40
LOOK_STOPS = ("look", "look-approve", "look-fix", "look-fix-review", "look-checks", "look-checks-fix",
              "look-checks-fix-review")  # the composites' stops of the look call that re-enter it
PLACED_AT = ("answer-placed", "placed", {"worktree_path": "/w", "branch": "b", "integration_branch": "main",
                                         "head": HEAD, "base": HEAD, "read": False})
DONE = ("answer-fix", "done", {"status": "done", "notes": "n", "declines": [], "tests": ["checks/check_greet.py"],
                               "start_head": HEAD, "commit": H2})
COMMITTED = ("answer-fixed", "committed", {"verdict": "committed", "start_head": HEAD, "commit": H2, "notes": "n"})
PASS = ("answer-review", "pass", {"verdict": "pass", "findings": []})
RELOOKED_FIRST = ("relooked", "first", {"verdict": "first", "worktree_path": "/w", "branch": "b",
                                        "integration_branch": "main"})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], LookAnswerReplayTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], LookAnswerReplayTest)


class LookAnswerReplayTest(unittest.TestCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on this module's coverage
        return super().run(result)

    def replay(self, answered: str | None, *steps: tuple) -> engine_core.Replay:
        result = engine_core.replay(LOOK, {**HOLDER, "answered": answered}, events_of(steps))
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: STEPS.record({("look", step) for step in reached}))
        return result

    def test_an_answer_at_a_look_stop_goes_through_both_gates_to_the_answer_fix(self):
        for answered in ("look-fix", "look-checks", "sync"):
            with self.subTest(answered=answered):
                placing = self.replay(answered)
                placed = self.replay(answered, PLACED_AT)

                self.assertIsInstance(placing.action, RunCommand)
                self.assertEqual(placing.action.step, "answer-placed")
                self.assertEqual(edges_of(placing), [("look-answered", "answer")])
                self.assertIsInstance(placed.action, StartSession)
                self.assertEqual((placed.action.step, placed.action.visit), ("answer-fix", 1))
                self.assertEqual(edges_of(placed), [("look-answered", "answer"), ("answer-placed", "placed"),
                                                    ("answer-bound", "answer")])

    def test_no_look_answer_walks_on_at_renew(self):
        for answered in (None, "task", "test-passes"):
            with self.subTest(answered=answered):
                result = self.replay(answered)

                self.assertIsInstance(result.action, RunCommand)
                self.assertEqual(result.action.step, "renew")
                self.assertEqual(edges_of(result), [("look-answered", "unanswered")])

    def test_an_answer_a_step_already_read_is_not_applied_again(self):
        read = ("answer-placed", "placed", {**PLACED_AT[2], "read": True})

        result = self.replay("look-fix", read)

        self.assertIsInstance(result.action, RunCommand)
        self.assertEqual(result.action.step, "renew")
        self.assertEqual(edges_of(result)[-1], ("answer-bound", "unanswered"))
        self.assertNotIn(("answer-fix", 1), sessions_along(lambda *steps: self.replay("look-fix", *steps), read))

    def test_an_answer_commit_is_reviewed_graded_and_relooked_before_prepare(self):
        fixed = (PLACED_AT, DONE)
        fixing = self.replay("look-fix-review", *fixed)
        self.assertEqual(fixing.action.step, "answer-fixed")
        self.assertEqual({key: dict(fixing.action.args)[key] for key in
                          ("run.holder", "answer-placed.worktree_path", "answer-placed.head")},
                         {"run.holder": "h", "answer-placed.worktree_path": "/w", "answer-placed.head": HEAD})
        reviewing = self.replay("look-fix-review", *fixed, COMMITTED)
        self.assertEqual((type(reviewing.action), reviewing.action.step, reviewing.action.visit),
                         (StartSession, "answer-review", 1))
        graded = self.replay("look-fix-review", *fixed, COMMITTED, PASS)
        self.assertEqual((type(graded.action), graded.action.step), (RunCommand, "relooked"))
        self.assertIn(("answer-graded", "clear"), edges_of(graded))
        self.assertEqual(dict(graded.action.args)["answer-fixed.commit"], H2)
        prepared = self.replay("look-fix-review", *fixed, COMMITTED, PASS, RELOOKED_FIRST)
        self.assertEqual((type(prepared.action), prepared.action.step), (RunCommand, "prepare"))
        closed = self.replay("look-fix-review", *fixed, COMMITTED, PASS,
                             ("relooked", "closed", {"verdict": "closed", "pr": 7, "state": "CLOSED"}))
        self.assertEqual(closed.action, Stop("look-approve", "owner-decision", "look-answered"))
        moved = self.replay("look-fix-review", *fixed, COMMITTED, PASS, ("relooked", "moved", {"verdict": "moved"}))
        self.assertEqual(moved.action, Stop("head-moved", "owner-decision", "look-answered"))

    def test_a_review_pass_with_a_blocking_finding_stops_at_look_fix_review(self):
        result = self.replay("look-fix", PLACED_AT, DONE, COMMITTED,
                             ("answer-review", "pass", {"verdict": "pass", "findings": [NAMED]}))

        self.assertEqual(result.action, Stop("look-fix-review", "owner-decision", "look-answered"))
        self.assertEqual(edges_of(result)[-1], ("answer-graded", "findings"))

    def test_an_unchanged_answer_re_establishes_the_head_before_prepare(self):
        result = self.replay("look-fix", PLACED_AT, ("answer-fix", "done", {**DONE[2], "commit": HEAD}),
                             ("answer-fixed", "unchanged", {"verdict": "unchanged", "start_head": HEAD,
                                                            "commit": HEAD, "notes": "n"}))

        self.assertEqual((type(result.action), result.action.step), (RunCommand, "relooked"))
        self.assertEqual(dict(result.action.args)["answer-fixed.commit"], HEAD)
        self.assertNotIn("answer-review", {step for step, _ in edges_of(result)})

    def test_a_cut_answer_fixer_is_checked_by_answer_fixed(self):
        for outcome in ("no-reply", "out-of-bounds"):
            with self.subTest(outcome=outcome):
                result = self.replay("look-fix", PLACED_AT, ("answer-fix", outcome, {}))

                self.assertEqual((type(result.action), result.action.step), (RunCommand, "answer-fixed"))
        refused = self.replay("look-fix", PLACED_AT, DONE, ("answer-fixed", "not-done", {"verdict": "not-done"}))
        self.assertEqual(refused.action, Stop("look-fix", "owner-decision", "look-answered"))

    def test_the_answer_fix_check_receives_the_placement_base_to_judge_an_unchanged_reply_against(self):
        result = self.replay("look-fix", PLACED_AT, DONE)

        self.assertEqual(result.action.step, "answer-fixed")
        self.assertEqual(dict(result.action.args)["answer-placed.base"], HEAD)

    def test_the_answer_review_prompt_does_not_promise_a_second_review_its_step_never_takes(self):
        review = next(step for step in LOOK["steps"] if step["id"] == "answer-review")
        text = " ".join((PROCEDURES / "look-answer-review.md").read_text("utf-8").split())

        self.assertEqual(review["max_visits"], 1)
        self.assertNotIn("this step runs once more", text)

    def test_the_answer_reviewer_receives_the_range_from_the_published_base_to_the_answer_commit(self):
        local = "c" * 40  # a local head ahead of the published head
        placed = ("answer-placed", "placed", {**PLACED_AT[2], "head": local, "base": HEAD})
        done = ("answer-fix", "done", {**DONE[2], "start_head": local})
        committed = ("answer-fixed", "committed", {**COMMITTED[2], "start_head": local})

        action = self.replay("look-fix", placed, done, committed).action
        text = engine_session.render_prompt((PROCEDURES / "look-answer-review.md").read_text("utf-8"), action.args)

        self.assertEqual((type(action), action.step, action.visit), (StartSession, "answer-review", 1))
        self.assertIn(f"{HEAD}..{H2}", text)
        self.assertNotIn(f"{local}..{H2}", text)
        self.assertNotIn("origin/", text)

    def test_every_look_stop_re_enters_the_answer_gate(self):
        document = json.loads((PROCEDURES / "look.json").read_text("utf-8"))

        for name, stop in document["stops"].items():
            with self.subTest(stop=name):
                self.assertEqual(stop["reenter"], "look-answered")
        self.assertEqual(document["steps"][0]["id"], "look-answered")

    # Not a regression test of the checks deletion (ADR-delivery-055): main already re-enters the look call at a
    # composite look stop, so this passes without the change. It was edited only to follow the deletion, by walking
    # the look through the published step, and it guards the re-entry the look stops declare.
    def test_a_composite_look_stop_re_enters_the_look_call(self):
        document = json.loads((PROCEDURES / "deliver.json").read_text("utf-8"))
        for child_end, stop in (("look-fix", "look-fix"), ("look-fix-review", "look-fix-review")):
            with self.subTest(procedure="deliver", stop=stop):
                events = events_of([*DELIVERED, ("looking", child_end, ended(child_end))])

                stopped = engine_core.replay(document, HOLDER, events)
                point = engine_core.reentry(document, HOLDER, events)

                self.assertEqual(stopped.action, Stop(stop, "owner-decision", "looking"))
                self.assertEqual(point.step, "looking")
        # the `look-checks*` declarations stay, though the look raises none (ADR-delivery-055): a run parked at one is continued
        for name in ("deliver", "default", "outline"):
            stops = json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))["stops"]
            for stop in LOOK_STOPS:
                with self.subTest(procedure=name, stop=stop):
                    self.assertEqual(stops[stop]["reenter"], "looking")


if __name__ == "__main__":
    unittest.main()
