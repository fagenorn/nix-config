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
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_shell
from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import (BRIEF_FILLED, FINDING, FULL_CLEAN, IMPLEMENTED as WALKED, LITE_CLEAN, PREFLIGHT, SHA, UNMEASURED, DirectWalk,
                                     Replayed, edges_of, fixed, preflighted, reported)
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Landing
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_check import SHIPPED_INPUTS, load
from tests.test_engine_outline_route_steps import BUILD_INPUTS, BUILT as BUILT_SLICE, to_the_implement

TIER = "integration"  # the stubbed delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
JUDGED = ("direct.prove", "direct.prove-gate", "direct.prove-answer", "outline-build.prove", "outline-build.prove-gate",
          "outline-build.prove-answer", "direct.lite-reprove-gate", "direct.full-reprove-gate")
STEPS = StepCoverage(PROCEDURES, ("direct", "outline-build"), only=JUDGED)

NEW_TEST = "checks/check_farewell.py"
BEHAVIOUR = "farewell() already said goodbye before this change"
BUILT = {**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [NEW_TEST]},
         "commit_again": {"path": NEW_TEST, "text": "def check_farewell():\n    return True\n"}}
DOCUMENTS = {"reply": {"status": "done", "notes": "n", "tests": [],
                       "documents": [{"test": NEW_TEST, "behaviour": BEHAVIOUR}]}, "same_head": {}}


GUARDS = "checks/check_guards.py"
GUARDS_BASE = ("def helper():\n    return True\n\n\ndef check_guard_one():\n    return helper()\n\n\n"
               "def check_guard_two():\n    return helper()\n")
HELPER_EDITED = GUARDS_BASE.replace("    return True\n", "    return not False\n", 1)
HELPED = {**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [GUARDS]},
          "commit_again": {"path": GUARDS, "text": HELPER_EDITED}}

NAMED = [{"finding": NEW_TEST, "restates": "a test that passes without the change"}]
PASSING = {"verdict": "passing", "measured": True, "reason": "", "passing": [NEW_TEST], "named": NAMED, "test_only": False,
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
        self.assertEqual(self.keys(run), ["implement"])  # no reviewer ran
        stopped = self.child(run, "direct")
        self.assertEqual(self.stored(stopped, "prove")["passing"], [NEW_TEST])
        self.assertEqual(run.transitions(stopped)[-2:], [("prove", "passing"), ("prove-gate", "stop")])

        self.finish(run, "done")

        self.assertEqual(self.keys(run), ["implement", "implement", "prove-answer", "lite-review"])
        direct = self.child(run, "direct", last=True)
        self.assertEqual(run.transitions(direct)[:8], [("preflight", "clear"), ("answer-located", "placed"),
                                                       ("answer-pending", "stop"), ("implement", "done"), ("prove", "passing"),
                                                       ("prove-gate", "answer"), ("prove-answer", "done"),
                                                       ("prove", "proved")])
        stored = self.stored(direct, "prove", 2)
        self.assertEqual((stored["verdict"], stored["passing"]), ("proved", []))
        (row,) = stored["tests"]
        self.assertEqual((row["name"], row["fails_without_change"], row["documents"]), (NEW_TEST, False, BEHAVIOUR))
        prompt = (direct / "sessions" / "lite-review.1.prompt.md").read_text(encoding="utf-8")
        self.assertIn(json.dumps(BEHAVIOUR), prompt)


    def test_three_entries_at_the_same_stop_naming_nothing_new_end_with_one_card_and_no_fourth_entry(self):
        blocked = {"reply": {**DOCUMENTS["reply"], "status": "blocked", "documents": []}, "same_head": {}}
        again = {"reply": BUILT["reply"], "same_head": {}}
        run = self.stubbed(tests="declared", replies={
            "implement": BUILT, "implement#2": again, "implement#3": again, "implement#4": again,
            "prove-answer": blocked, "prove-answer#2": blocked, "prove-answer#3": blocked,
            "answer-apply": {"reply": {"status": "done", "notes": "the answer asks for no change of its own",
                                       "tests": [], "declines": []}, "same_head": {}}})
        self.finish(run, "test-passes", "owner-decision")
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text("keep going\n", encoding="utf-8")

        lines = [self.stopped(run, run.deliver(answer=answer), "prove-unresolved", "owner-decision") for _ in range(3)]

        root = run.runs()[0]
        calls = lambda: [e for e in run.events(root) if e["event"] == "call" and e["step"] == "direct-lane"]
        held, events = (root / engine_ledger.HOLDER_FILE).read_bytes(), (root / "events.jsonl").read_bytes()
        self.assertEqual([line.get("repeated") for line in lines], [None, None, 3])
        self.assertIn("third build entry in a row to reach the stop prove-unresolved", lines[2]["detail"])
        self.assertIn("raise one card for the owner", lines[2]["detail"])
        stops = [e for e in run.events(root) if e["event"] == "stop_reached"]
        self.assertEqual([e.get("repeated") for e in stops], [None, None, None, 3])
        self.assertEqual(len(calls()), 4)
        self.assertEqual([e for child in run.children(root) for e in run.events(child)
                          if e["event"] == "stop_reached" and "repeated" in e], [])

        refused = run.deliver()

        self.assertEqual(refused.returncode, engine_shell.EXIT_REFUSED, refused.stdout + refused.stderr)
        self.assertIn("three build entries in a row", refused.stdout + refused.stderr)
        self.assertEqual((root / engine_ledger.HOLDER_FILE).read_bytes(), held)
        self.assertEqual((root / "events.jsonl").read_bytes(), events)
        self.assertEqual(len(calls()), 4)

    def test_a_run_whose_only_passing_tests_are_untouched_goes_on_to_the_review_with_warnings(self):
        run = self.stubbed(tests="untouched", extra_files={GUARDS: GUARDS_BASE}, replies={"implement": HELPED})

        self.finish(run, "done")

        self.assertEqual(self.keys(run), ["implement", "lite-review"])  # no prove-answer
        direct = self.child(run, "direct")
        self.assertEqual(run.transitions(direct)[:5], [("preflight", "clear"), ("answer-located", "placed"),
                                                       ("answer-pending", "stop"), ("implement", "done"), ("prove", "proved")])
        stored = self.stored(direct, "prove")
        self.assertEqual((stored["verdict"], stored["passing"], stored["warnings"]),
                         ("proved", [], [f"{GUARDS}::check_guard_one", f"{GUARDS}::check_guard_two"]))
        self.assertTrue(stored["tests"])
        self.assertTrue(all(row["untouched"] for row in stored["tests"]), stored["tests"])


class ProveAnswerRouteTests(DirectWalk):
    """The routes out of `prove`, its gate and `prove-answer`, replayed in both shipped procedures."""

    def walk(self, procedure: str, stopped: str | None, *events: list[dict], documents=()):
        """`procedure` replayed to its first proof, then over `events`, as a run continued from `stopped`."""
        if procedure == "direct":
            inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "documents": list(documents), "stopped": stopped}
            return self.replay(procedure, inputs, preflighted(PREFLIGHT),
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
                self.assertEqual(replay.action, Stop("prove-unresolved", "owner-decision", "preflight"))
                self.assertEqual(edges_of(replay)[-2:], [("prove-gate", "answer"), ("prove-answer", "exhausted")])

    def test_an_answer_that_is_blocked_ends_at_prove_unresolved_and_one_with_no_reply_at_test_passes(self):
        passing = reported("prove", "passing", PASSING)
        for name, replay in self.each("test-passes", passing, reported("prove-answer", "blocked", ANSWERED)).items():
            with self.subTest(procedure=name, answer="blocked"):
                self.assertEqual(replay.action, Stop("prove-unresolved", "owner-decision", "preflight"))
        for name, replay in self.each("test-passes", passing, reported("prove-answer", "no-reply")).items():
            with self.subTest(procedure=name, answer="no-reply"):
                self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))

    def test_a_stop_other_than_the_proofs_does_not_send_a_passing_proof_to_the_answer_step(self):
        for name, replay in self.each("direct-review", reported("prove", "passing", PASSING)).items():
            with self.subTest(procedure=name):
                self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))


class ReproveRouteTests(DirectWalk):
    """The proof of a review fix's head (issue 2139): a fix commit may add or weaken a test, so the re-review reads a proof
    taken after the fix, and a proof that still passes or fails ends the run instead of reaching the re-review."""

    ERRORED = {"verdict": "error", "measured": False, "reason": "no results", "tests": [], "passing": []}

    def after_fix(self, route: str, outcome: str, result: dict, briefed: bool = False):
        # the build proof carries `named` (empty), as the command's every result does: the gate of a re-prove reads it
        if route == "lite":
            before = self.built_named() + self.lite_group({**LITE_CLEAN, "verdict": "findings", "findings": [FINDING]})
        else:
            before = self.built_named(sensitive=True) + self.full_group({**FULL_CLEAN, "verdict": "findings", "findings": [FINDING]})
        return self.direct(before, self.marked(route), reported(f"{route}-fix", "done", fixed()),
                           self.published_again(route), reported(f"{route}-reprove", outcome, result),
                           reported(f"{route}-brief", "filled", BRIEF_FILLED) if briefed else [])

    def built_named(self, **members) -> list[dict]:
        return self.built(**members)[:-2] + reported("prove", "unmeasured", {**UNMEASURED, "named": []})

    @staticmethod
    def published_again(route: str) -> list[dict]:
        return reported(f"{route}-repush", "done", Replayed.ended("done"))

    def test_the_re_review_reads_the_proof_taken_after_the_fix(self):
        for route in ("lite", "full"):
            for outcome, result in (("proved", PROVED), ("unmeasured", UNMEASURED)):
                with self.subTest(route=route, outcome=outcome):
                    self.assertEqual(self.after_fix(route, outcome, result).action.step, f"{route}-brief")
                    replay = self.after_fix(route, outcome, result, briefed=True)
                    self.assertEqual(replay.action.step, f"{route}-rereview")
                    args = dict(replay.action.args)
                    self.assertEqual(args[f"{route}-reprove.tests"], result["tests"])
                    self.assertEqual(args[f"{route}-reprove.reason"], result["reason"])
                    self.assertFalse([path for path in args if path.startswith("prove.")], sorted(args))
                    self.assertEqual(edges_of(replay)[-4:], [(f"{route}-fixed", "done"), (f"{route}-repush", "done"),
                                                             (f"{route}-reprove", outcome),
                                                             (f"{route}-brief", "filled")])

    def test_a_proof_after_the_fix_that_still_passes_goes_to_prove_gate_and_one_that_fails_ends_at_prove_unresolved(self):
        for route in ("lite", "full"):
            with self.subTest(route=route, outcome="passing"):
                replay = self.after_fix(route, "passing", PASSING)
                self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))
                self.assertEqual(edges_of(replay)[-2:], [(f"{route}-reprove", "passing"), (f"{route}-reprove-gate", "stop")])
            with self.subTest(route=route, outcome="error"):
                replay = self.after_fix(route, "error", self.ERRORED)
                self.assertEqual(replay.action, Stop("prove-unresolved", "owner-decision", "preflight"))
                self.assertEqual(edges_of(replay)[-1], (f"{route}-reprove", "error"))

    def test_every_route_of_both_procedures_proves_the_fixed_head_before_its_re_review(self):
        for name in ("direct", "outline-build"):
            steps = {step["id"]: step for step in load(PROCEDURES, name)["steps"]}
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    self.assertEqual(steps[f"{route}-repush"]["on"], {"done": f"{route}-reprove",
                                                                      "exhausted": "prove-unresolved"})
                    self.assertEqual(steps[f"{route}-reprove"]["command"], "fail-proof")
                    self.assertEqual(steps[f"{route}-reprove"]["in"], steps["prove"]["in"])
                    self.assertEqual(steps[f"{route}-reprove"]["on"]["proved"], f"{route}-brief")
                    self.assertEqual(steps[f"{route}-reprove"]["on"]["passing"], f"{route}-reprove-gate")
                    self.assertEqual({steps[f"{route}-reprove"]["on"][outcome]
                                      for outcome in ("error", "refused", "exhausted")}, {"prove-unresolved"})
                    self.assertTrue({f"{route}-reprove.tests", f"{route}-reprove.measured", f"{route}-reprove.reason"}
                                    <= set(steps[f"{route}-rereview"]["in"]))
                    self.assertFalse([path for path in steps[f"{route}-rereview"]["in"] if path.startswith("prove.")])


if __name__ == "__main__":
    unittest.main()
