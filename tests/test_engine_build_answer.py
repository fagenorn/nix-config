"""An answer given at a stop of the build route is applied by the build child before the build runs again (issue 2362).

The `direct` and `outline-build` procedures start at the `answer-located` placement: a command that reports the issue's
worktree, its branch and its published head, and whether a step has already read the standing answer. The decide
`answer-pending` then sends an answer given at a build stop that nothing read to `answer-apply` (one implementer
session that applies the owner's answer as one commit) and every other run on to `preflight`. Each case replays the
shipped procedures in this process (`engine_core.replay`): the core grades each decide step with the real graders and the
action it takes next, with the transitions it took, is what each test reads. The whole-delivery case is
`tests/test_engine_prove_error_answer_on_dotnet.py`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import RunCommand, StartSession
from tests.engine_look_support import HEAD, edges_of, events_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import FULL_CLEAN, LITE_CLEAN, DirectWalk, fixed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING
from tests.test_engine_check import SHIPPED_INPUTS, load

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

STEPS = StepCoverage(PROCEDURES, ("direct", "outline-build"), only=("answer-located", "answer-pending", "answer-apply"))
PROCEDURE_NAMES = ("direct", "outline-build")
LOCATED = ("answer-located", "placed", {"verdict": "placed", "worktree_path": "/w", "branch": "b",
                                        "integration_branch": "main", "head": HEAD, "base": HEAD, "read": False})
READ = ("answer-located", "placed", {**LOCATED[2], "read": True})
APPLIED = ("answer-apply", "done", {"status": "done", "notes": "n", "declines": [], "tests": ["t.py"],
                                    "start_head": HEAD, "commit": "b" * 40})
REENTERING = {"direct": ("direct-fix", "direct-review", "prove-unresolved"),
              "outline-build": ("direct-fix", "direct-review", "prove-unresolved", "task", "split-slice")}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], BuildAnswerReplayTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], BuildAnswerReplayTest)


class BuildAnswerReplayTest(unittest.TestCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on this module's coverage
        return super().run(result)

    def replay_events(self, procedure: str, answered: str | None, events: list[dict]) -> engine_core.Replay:
        inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "answered": answered, "stopped": answered}
        result = engine_core.replay(load(PROCEDURES, procedure), inputs, events)
        reached = {step for step, _ in edges_of(result)} | {event["step"] for event in events}
        self.addCleanup(lambda: STEPS.record({(procedure, step) for step in reached}))
        return result

    def replay(self, procedure: str, answered: str | None, *steps: tuple) -> engine_core.Replay:
        """The procedure replayed over `steps` raw: no helper adds the default placement a walk to the build needs."""
        return self.replay_events(procedure, answered, events_of(steps))

    def test_an_answer_at_a_build_stop_is_placed_and_applied_before_the_preflight(self):
        for procedure in PROCEDURE_NAMES:
            for stop in ("task", "direct-review", "direct-fix"):
                with self.subTest(procedure=procedure, stop=stop):
                    placing = self.replay(procedure, stop)
                    placed = self.replay(procedure, stop, LOCATED)

                    self.assertIsInstance(placing.action, RunCommand)
                    self.assertEqual(placing.action.step, "answer-located")
                    self.assertEqual(edges_of(placing), [])
                    self.assertIsInstance(placed.action, StartSession)
                    self.assertEqual((placed.action.step, placed.action.visit), ("answer-apply", 1))
                    self.assertEqual(edges_of(placed), [("answer-located", "placed"), ("answer-pending", "answer")])

    def test_an_answer_already_read_or_none_walks_on_at_preflight(self):
        for procedure in PROCEDURE_NAMES:
            for answered in (None, "task"):
                with self.subTest(procedure=procedure, answered=answered):
                    result = self.replay(procedure, answered, READ)

                    self.assertIsInstance(result.action, RunCommand)
                    self.assertEqual(result.action.step, "preflight")
                    self.assertEqual(edges_of(result), [("answer-located", "placed"), ("answer-pending", "stop")])

    def test_the_answer_apply_goes_on_at_preflight(self):
        for procedure in PROCEDURE_NAMES:
            with self.subTest(procedure=procedure):
                result = self.replay(procedure, None, LOCATED, APPLIED)

                self.assertIsInstance(result.action, RunCommand)
                self.assertEqual(result.action.step, "preflight")

    def test_a_cut_after_the_answer_apply_launched_resumes_it(self):
        for procedure in PROCEDURE_NAMES:
            with self.subTest(procedure=procedure):
                document = load(PROCEDURES, procedure)
                inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "answered": "task", "stopped": "task"}
                events = events_of((LOCATED,)) + [{"type": "entered", "step": "answer-apply"}]

                self.assertEqual(engine_core.reentry(document, inputs, events, None),
                                 engine_core.Reentry("answer-apply", 1, ()))

    def test_a_carried_child_replays_its_placement_as_first_graded(self):
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])
        stopped = (DirectWalk.from_preflight() + DirectWalk.lite_group(findings) + DirectWalk.marked("lite")
                   + reported("lite-fix", "blocked", fixed(commit="", start_head=HEAD, status="blocked")))
        continued = [{"type": "continued", "step": "lite-fix", "visit": 1}]
        read_first = [("answer-located", "placed"), ("answer-pending", "stop"), ("preflight", "clear")]
        applied_first = [("answer-located", "placed"), ("answer-pending", "answer"), ("answer-apply", "done"),
                         ("preflight", "clear")]
        cases = ((events_of((READ,)), "direct-fix", read_first),
                 (events_of((LOCATED, APPLIED)), None, applied_first))
        for placement, answered, first in cases:
            with self.subTest(first=first):
                result = self.replay_events("direct", answered, placement + stopped + continued)

                self.assertEqual(edges_of(result)[:len(first)], first)
                self.assertIsInstance(result.action, StartSession)
                self.assertEqual((result.action.step, result.action.visit), ("lite-fix", 2))

    def test_a_build_stop_of_a_child_re_enters_the_placement(self):
        for procedure, stops in REENTERING.items():
            for stop in stops:
                with self.subTest(procedure=procedure, stop=stop):
                    self.assertEqual(load(PROCEDURES, procedure)["stops"][stop]["reenter"], "answer-located")


if __name__ == "__main__":
    unittest.main()
