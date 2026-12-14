"""An answer given at a `task` stop that a prove error caused reaches a step that reads it (issue 2318).

One whole stubbed `engine deliver --plan outline` on the fixture project (`tests/engine_stubbed_world.py`) whose test adapter
fails the changed test until a file is committed: the build stops at `task`, the owner's continue starts a new
`outline-build` child, its proof errs again and `prove-fix` reads the answer and commits the repair, with no slice
rebuilt. The routes out of `prove`, `prove-failed` and `prove-fix` are replayed in this process
(`tests/engine_route_walk.py`)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import edges_of
from tests.engine_outline_fixtures import holding
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import IMPLEMENTED as WALKED, PREFLIGHT, Replayed, preflighted, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_check import SHIPPED_INPUTS
from tests.test_engine_outline_route_steps import BUILD_INPUTS, BUILT, SHA, to_the_implement

TIER = "integration"  # the stubbed delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("direct", "outline-build"),
                     only=[f"{name}.{step}" for name in ("direct", "outline-build")
                           for step in ("prove-failed", "prove-fix", "prove-accepted")])

NEW_TEST = "checks/check_farewell.py"
ANSWER = "Fix the failing test file and go on. Do not rebuild the slices.\n"
REASON = "checks/check_a.py does not pass with the change"
ERRORED = {"verdict": "error", "measured": False, "reason": REASON, "tests": [], "passing": [], "named": []}
FIXED = {"status": "done", "start_head": SHA, "commit": SHA, "notes": "n", "tests": []}
ACCEPTED = {**FIXED, "status": "accepted",
            "notes": "the owner accepts checks/check_a.py as unmeasurable here: it needs a display"}
PASSING = {"verdict": "passing", "measured": True, "reason": "", "passing": ["checks/check_a.py"], "test_only": False,
           "named": [{"finding": "checks/check_a.py", "restates": "a test that passes without the change"}],
           "tests": [{"name": "checks/check_a.py", "passes_with_change": True, "fails_without_change": False,
                      "seconds": 0.5}]}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Scenario, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Scenario, Replayed))


class ProveErrorAnswerTest(OutlineScenario):
    def test_an_answer_at_a_task_stop_from_a_prove_error_is_read_by_prove_fix_and_the_run_goes_on_with_no_slice_rebuilt(self):
        build = holding({**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [NEW_TEST]},
                         "commit_again": {"path": NEW_TEST, "text": "def check_farewell():\n    return True\n"}})
        fix = {"reply": {"status": "done", "notes": "n", "tests": [NEW_TEST]},
               "commit": {"path": "fixture/repaired.txt", "text": "repaired\n"}}
        applied = {"reply": {**FIXED, "declines": [], "notes": "the answer asks for no change of its own"}}
        run = self.outlined({"build": build, "answer-apply": applied, "prove-fix": fix}, reads=True, tests="repaired")
        self.finish(run, "task", "owner-decision")
        root = run.runs()[0]
        count, launched = len(run.events(root)), len(run.launches())
        builds, slices = self.named(run, "outline-build"), set(self.named(run, "outline-slice"))
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        done = run.deliver(plan="outline", answer=answer)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        after = run.events(root)[count:]
        self.assertEqual(next(e for e in after if e["event"] == "run_continued")["answer"], ANSWER)
        self.assertEqual([e for e in after if e["event"] == "answer_unread"], [])
        child = self.named(run, "outline-build")[-1]
        self.assertNotIn(child, builds)
        edges = run.transitions(child)
        wanted = [("prove", "error"), ("prove-failed", "answer"), ("prove-fix", "done"), ("prove", "proved")]
        self.assertIn(wanted, [edges[i:i + 4] for i in range(len(edges))])
        prompt = (child / "sessions" / "prove-fix.1.prompt.md").read_text(encoding="utf-8")
        self.assertIn(ANSWER.strip(), prompt)
        self.assertIn("does not pass with the change", prompt)
        self.assertIn(("answer-pending", "answer"), edges)
        starts = [e for e in run.events(child) if e["event"] == "process_started"]
        applying = next(i for i, e in enumerate(starts) if e["step"] == "answer-apply")
        fixing = next(i for i, e in enumerate(starts) if e["step"] == "prove-fix")
        self.assertTrue(starts[applying]["answered"])
        self.assertLess(applying, fixing)
        started = starts[fixing]
        self.assertTrue(started["answered"])
        self.assertEqual([launch for launch in run.launches()[launched:] if launch["key"] == "build"], [])
        for rebuilt in set(self.named(run, "outline-slice")) - slices:
            self.assertEqual(run.transitions(rebuilt), [("slice", "built")])


class ProveFailedRouteTests(Replayed):
    """The routes out of `prove`, `prove-failed` and `prove-fix` of the outline build, replayed."""

    def walk(self, stopped: str | None, *events: list[dict], answered: str | None = None):
        return self.replay("outline-build", {**BUILD_INPUTS, "stopped": stopped, "answered": answered},
                           to_the_implement(), reported("implement", "built", BUILT), *events)

    def test_an_uninterrupted_build_whose_proof_errs_still_stops_at_task_naming_what_the_proof_named(self):
        replay = self.walk(None, reported("prove", "error", ERRORED))

        self.assertEqual(replay.action, Stop("task", "owner-decision", "preflight"))
        self.assertEqual(edges_of(replay)[-2:], [("prove", "error"), ("prove-failed", "stop")])
        self.assertEqual(list(replay.transitions[-1].named), ERRORED["named"])

    def test_a_build_continued_from_task_or_a_proof_stop_sends_an_erring_proof_to_prove_fix(self):
        for stopped in ("task", "test-passes", "prove-unresolved"):
            with self.subTest(stopped=stopped):
                replay = self.walk(stopped, reported("prove", "error", ERRORED))

                self.assertIsInstance(replay.action, StartSession)
                self.assertEqual(replay.action.step, "prove-fix")
                self.assertEqual(dict(replay.action.args)["prove.reason"], ERRORED["reason"])
                self.assertEqual(edges_of(replay)[-1], ("prove-failed", "answer"))

    def test_a_build_continued_from_another_stop_still_stops_at_task(self):
        for stopped in ("direct-review", "slice-conflict"):
            with self.subTest(stopped=stopped):
                replay = self.walk(stopped, reported("prove", "error", ERRORED))

                self.assertEqual(replay.action, Stop("task", "owner-decision", "preflight"))

    def test_prove_fix_done_proves_again_and_a_second_error_ends_at_prove_unresolved(self):
        errs = reported("prove", "error", ERRORED) + reported("prove-fix", "done", FIXED)

        again = self.walk("task", errs)
        second = self.walk("task", errs, reported("prove", "error", ERRORED))

        self.assertIsInstance(again.action, RunCommand)
        self.assertEqual((again.action.step, again.action.visit), ("prove", 2))
        self.assertEqual(second.action, Stop("prove-unresolved", "owner-decision", "preflight"))
        self.assertEqual(edges_of(second)[-2:], [("prove-failed", "answer"), ("prove-fix", "exhausted")])

    def test_a_blocked_prove_fix_ends_at_prove_unresolved_and_one_with_no_reply_at_task(self):
        errs = reported("prove", "error", ERRORED)

        blocked = self.walk("task", errs, reported("prove-fix", "blocked", {**FIXED, "status": "blocked"}))
        silent = self.walk("task", errs, reported("prove-fix", "no-reply"))

        self.assertEqual(blocked.action, Stop("prove-unresolved", "owner-decision", "preflight"))
        self.assertEqual(silent.action, Stop("task", "owner-decision", "preflight"))

    def test_a_prove_fix_that_accepts_the_tests_on_a_standing_answer_goes_on_to_implemented_without_proving_again(self):
        replay = self.walk("task", reported("prove", "error", ERRORED), reported("prove-fix", "accepted", ACCEPTED),
                           answered="task")

        edges = edges_of(replay)
        self.assertEqual(edges[-3:], [("prove-fix", "accepted"), ("prove-accepted", "accepted"), ("implemented", "lite")])
        self.assertEqual([edge for edge in edges if edge[0] == "prove"], [("prove", "error")])

    def test_an_acceptance_with_no_standing_answer_a_blank_reason_or_a_moved_head_ends_at_prove_unresolved(self):
        cases = {"no standing answer": (None, ACCEPTED), "blank reason": ("task", {**ACCEPTED, "notes": "  "}),
                 "moved head": ("task", {**ACCEPTED, "commit": "b" * 40}),
                 "no head": ("task", {**ACCEPTED, "start_head": "", "commit": ""})}
        for label, (answered, reply) in cases.items():
            with self.subTest(label):
                replay = self.walk("task", reported("prove", "error", ERRORED), reported("prove-fix", "accepted", reply),
                                   answered=answered)

                self.assertEqual(replay.action, Stop("prove-unresolved", "owner-decision", "preflight"))
                self.assertEqual(edges_of(replay)[-2:], [("prove-fix", "accepted"), ("prove-accepted", "refused")])

    def test_a_passing_proof_of_a_build_continued_with_an_answer_to_task_goes_to_prove_answer_and_a_plain_continue_stops(self):
        passing = reported("prove", "passing", PASSING)

        answered = self.walk("task", passing, answered="task")
        plain = self.walk("task", passing)

        self.assertIsInstance(answered.action, StartSession)
        self.assertEqual(answered.action.step, "prove-answer")
        self.assertEqual(edges_of(answered)[-1], ("prove-gate", "answer"))
        self.assertEqual(plain.action, Stop("test-passes", "owner-decision", "prove-answer"))

    def test_a_repair_after_an_answered_proof_is_proved_again_before_the_visits_run_out(self):
        steps = (reported("prove", "passing", PASSING) + reported("prove-answer", "done", {**FIXED, "documents": []})
                 + reported("prove", "error", ERRORED) + reported("prove-fix", "done", FIXED))

        replay = self.walk("test-passes", steps)

        self.assertIsInstance(replay.action, RunCommand)
        self.assertEqual((replay.action.step, replay.action.visit), ("prove", 3))

    def test_a_proof_that_passes_after_prove_fix_still_stops_at_test_passes(self):
        replay = self.walk("task", reported("prove", "error", ERRORED), reported("prove-fix", "done", FIXED),
                           reported("prove", "passing", PASSING))

        self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))


class DirectProveFailedRouteTests(Replayed):
    """The routes out of `prove-failed` and `prove-fix` of the direct procedure, replayed."""

    def walk(self, stopped: str | None, *events: list[dict], answered: str | None = None):
        inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "stopped": stopped, "answered": answered}
        return self.replay("direct", inputs, preflighted(PREFLIGHT), reported("implement", "done", WALKED), *events)

    def test_an_erring_proof_stops_at_task_unless_the_run_was_continued_from_a_stop_and_then_prove_fix_runs(self):
        errs = reported("prove", "error", ERRORED)

        plain = self.walk(None, errs)
        continued = self.walk("task", errs)

        self.assertEqual(plain.action, Stop("task", "owner-decision", "implement"))
        self.assertEqual(edges_of(plain)[-2:], [("prove", "error"), ("prove-failed", "stop")])
        self.assertIsInstance(continued.action, StartSession)
        self.assertEqual(continued.action.step, "prove-fix")
        self.assertEqual(dict(continued.action.args)["prove.reason"], ERRORED["reason"])

    def test_a_prove_fix_that_accepts_on_a_standing_answer_goes_on_to_implemented_and_any_other_acceptance_ends_unresolved(self):
        errs = reported("prove", "error", ERRORED)
        accepted = self.walk("task", errs, reported("prove-fix", "accepted", ACCEPTED), answered="task")
        unanswered = self.walk("task", errs, reported("prove-fix", "accepted", ACCEPTED))

        self.assertEqual(edges_of(accepted)[-3:],
                         [("prove-fix", "accepted"), ("prove-accepted", "accepted"), ("implemented", "lite")])
        self.assertEqual(unanswered.action, Stop("prove-unresolved", "owner-decision", "preflight"))
        self.assertEqual(edges_of(unanswered)[-2:], [("prove-fix", "accepted"), ("prove-accepted", "refused")])


if __name__ == "__main__":
    unittest.main()
