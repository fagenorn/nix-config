"""The stop of the fail proof (issue 2139): a test that passes with the change removed stops the run at `test-passes`,
which names it, and the stop re-enters the `prove-answer` step, which fixes the test or documents the behaviour it covers.

One whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) whose contract declares
`workflow.tests` with an adapter that passes every test whatever the change: the stop names the new test and no reviewer
ran. The continue runs `prove-answer`, whose reply documents the test, `prove` runs again with that answer and the review
packet carries the behaviour beside the test's row. The routes out of `prove` and `prove-answer`, in both shipped
procedures, are replayed in this process (`tests/engine_route_walk.py`)."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import IMPLEMENTED as WALKED, PREFLIGHT, SHA, DirectWalk, Replayed, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Landing
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_check import SHIPPED_INPUTS
from tests.test_engine_outline_route_steps import BUILD_INPUTS, BUILT as BUILT_SLICE, to_the_implement

TIER = "integration"  # the stubbed delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
JUDGED = ("direct.prove", "direct.prove-gate", "direct.prove-answer", "outline-build.prove", "outline-build.prove-gate",
          "outline-build.prove-answer")
STEPS = StepCoverage(PROCEDURES, ("direct", "outline-build"), only=JUDGED)

NEW_TEST = "checks/check_farewell.py"
BEHAVIOUR = "farewell() already said goodbye before this change"
BUILT = {**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [NEW_TEST]},
         "commit_again": {"path": NEW_TEST, "text": "def check_farewell():\n    return True\n"}}
DOCUMENTS = {"reply": {"status": "done", "notes": "n", "tests": [],
                       "documents": [{"test": NEW_TEST, "behaviour": BEHAVIOUR}]}, "same_head": {}}


NAMED = [{"finding": NEW_TEST, "restates": "a test that passes without the change"}]
PASSING = {"verdict": "passing", "measured": True, "reason": "", "passing": [NEW_TEST], "named": NAMED,
           "tests": [{"name": NEW_TEST, "passes_with_change": True, "fails_without_change": False, "seconds": 0.5}]}
PROVED = {**PASSING, "verdict": "proved", "passing": [], "named": []}
ANSWERED = {"status": "done", "start_head": SHA, "commit": SHA, "notes": "n", "tests": [],
            "documents": [{"test": NEW_TEST, "behaviour": BEHAVIOUR}]}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Landing, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Landing, Replayed))


class FailProofStopTests(Landing):
    def test_test_passing_without_the_change_stops_naming_it(self):
        again = {"reply": BUILT["reply"], "same_head": {}}  # the continued run's build session: the change is made
        run = self.stubbed(tests="declared",
                           replies={"implement": BUILT, "implement#2": again, "prove-answer": DOCUMENTS})

        line = self.finish(run, "test-passes", "owner-decision")

        self.assertIn(NEW_TEST, line["detail"])
        self.assertEqual(self.keys(run), ["applies", "implement"])  # no reviewer ran
        stopped = self.child(run, "direct")
        self.assertEqual(self.stored(stopped, "prove")["passing"], [NEW_TEST])
        self.assertEqual(run.transitions(stopped)[-2:], [("prove", "passing"), ("prove-gate", "stop")])

        self.finish(run, "done")

        self.assertEqual(self.keys(run), ["applies", "implement", "implement", "prove-answer", "lite-review"])
        direct = self.child(run, "direct", last=True)
        self.assertEqual(run.transitions(direct)[:6], [("preflight", "clear"), ("implement", "done"), ("prove", "passing"),
                                                       ("prove-gate", "answer"), ("prove-answer", "done"),
                                                       ("prove", "proved")])
        stored = self.stored(direct, "prove", 2)
        self.assertEqual((stored["verdict"], stored["passing"]), ("proved", []))
        (row,) = stored["tests"]
        self.assertEqual((row["name"], row["fails_without_change"], row["documents"]), (NEW_TEST, False, BEHAVIOUR))
        prompt = (direct / "sessions" / "lite-review.1.prompt.md").read_text(encoding="utf-8")
        self.assertIn(json.dumps(BEHAVIOUR), prompt)


class ProveAnswerRouteTests(DirectWalk):
    """The routes out of `prove`, its gate and `prove-answer`, replayed in both shipped procedures."""

    def walk(self, procedure: str, stopped: str | None, *events: list[dict], documents=()):
        """`procedure` replayed to its first proof, then over `events`, as a run continued from `stopped`."""
        if procedure == "direct":
            inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "documents": list(documents), "stopped": stopped}
            return self.replay(procedure, inputs, reported("preflight", "clear", PREFLIGHT),
                               reported("implement", "done", WALKED), *events)
        inputs = {**BUILD_INPUTS, "documents": list(documents), "stopped": stopped}
        return self.replay(procedure, inputs, to_the_implement(), reported("implement", "built", BUILT_SLICE), *events)

    def each(self, stopped: str | None, *events: list[dict], documents=()):
        return {name: self.walk(name, stopped, *events, documents=documents) for name in ("direct", "outline-build")}

    def test_a_passing_proof_stops_at_test_passes_naming_each_test_and_the_stop_asks_the_answer_step(self):
        for name, replay in self.each(None, reported("prove", "passing", PASSING)).items():
            with self.subTest(procedure=name):
                self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))
                self.assertEqual(edges_of(replay)[-2:], [("prove", "passing"), ("prove-gate", "stop")])
                self.assertEqual(list(replay.transitions[-1].named), NAMED)

    def test_a_run_continued_from_the_stop_answers_it_and_proves_again_with_the_documents(self):
        for stopped in ("test-passes", "prove-unresolved"):
            for name, replay in self.each(stopped, reported("prove", "passing", PASSING)).items():
                with self.subTest(procedure=name, stopped=stopped):
                    self.assertIsInstance(replay.action, StartSession)
                    self.assertEqual(replay.action.step, "prove-answer")
                    self.assertEqual(dict(replay.action.args)["prove.passing"], [NEW_TEST])
                    self.assertEqual(edges_of(replay)[-1], ("prove-gate", "answer"))
        documents = ANSWERED["documents"]
        events = reported("prove", "passing", PASSING) + reported("prove-answer", "done", ANSWERED)
        for name, replay in self.each("test-passes", events, documents=documents).items():
            with self.subTest(procedure=name):
                self.assertIsInstance(replay.action, RunCommand)
                self.assertEqual((replay.action.step, replay.action.visit), ("prove", 2))
                self.assertEqual(dict(replay.action.args)["run.documents"], documents)

    def test_a_documented_proof_goes_on_to_the_review_and_a_proof_that_still_passes_ends_at_prove_unresolved(self):
        events = reported("prove", "passing", PASSING) + reported("prove-answer", "done", ANSWERED)
        for name, replay in self.each("test-passes", events, reported("prove", "proved", PROVED)).items():
            with self.subTest(procedure=name, proof="proved"):
                self.assertEqual(edges_of(replay)[-2:], [("prove", "proved"), ("implemented", "lite")])
        for name, replay in self.each("test-passes", events, reported("prove", "passing", PASSING)).items():
            with self.subTest(procedure=name, proof="passing"):
                self.assertEqual(replay.action, Stop("prove-unresolved", "owner-decision", "implemented"))
                self.assertEqual(edges_of(replay)[-2:], [("prove-gate", "answer"), ("prove-answer", "exhausted")])

    def test_an_answer_that_is_blocked_ends_at_prove_unresolved_and_one_with_no_reply_at_test_passes(self):
        passing = reported("prove", "passing", PASSING)
        for name, replay in self.each("test-passes", passing, reported("prove-answer", "blocked", ANSWERED)).items():
            with self.subTest(procedure=name, answer="blocked"):
                self.assertEqual(replay.action, Stop("prove-unresolved", "owner-decision", "implemented"))
        for name, replay in self.each("test-passes", passing, reported("prove-answer", "no-reply")).items():
            with self.subTest(procedure=name, answer="no-reply"):
                self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))

    def test_a_stop_other_than_the_proofs_does_not_send_a_passing_proof_to_the_answer_step(self):
        for name, replay in self.each("direct-review", reported("prove", "passing", PASSING)).items():
            with self.subTest(procedure=name):
                self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))


if __name__ == "__main__":
    unittest.main()
