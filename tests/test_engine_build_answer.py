"""An answer given at a stop of the build route is applied by the build child before the build runs again (issue 2362).

The `direct` and `outline-build` procedures read their preflight first, then reach the `answer-located` placement: a
command that reports the worktree and branch the preflight named (the approved outline's, for a build of an outline),
its published head, and whether a step has already read the standing answer. The decide `answer-pending` then sends an
answer given at a build stop that nothing read to `answer-apply` (one implementer session in that worktree that applies
the owner's answer as one commit) and every other run on to the build. An `answer-apply` that does not finish stops the
run at `answer-failed`, which re-enters the preflight so a new answer is placed and applied again. Each case replays the
shipped procedures in this process (`engine_core.replay`): the core grades each decide step with the real graders and the
action it takes next, with the transitions it took, is what each test reads. The whole-delivery case is
`tests/test_engine_prove_error_answer_on_dotnet.py`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from tests.engine_look_support import HEAD, edges_of, events_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import IMPLEMENTED, LITE_CLEAN, PREFLIGHT, UNMEASURED, DirectWalk, fixed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING
from tests.test_engine_check import SHIPPED_INPUTS, load
from tests.test_engine_outline_route_steps import BUILD_PREFLIGHT

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

STEPS = StepCoverage(PROCEDURES, ("direct", "outline-build"),
                     only=("preflight", "answer-located", "answer-pending", "answer-apply"))
PROCEDURE_NAMES = ("direct", "outline-build")
PREFLIGHTS = {"direct": PREFLIGHT, "outline-build": BUILD_PREFLIGHT}
BUILD = {"direct": "implement", "outline-build": "lanes"}  # the step the build goes on at when no answer is applied
LOCATED = ("answer-located", "placed", {"verdict": "placed", "worktree_path": "/w", "branch": "b",
                                        "integration_branch": "main", "head": HEAD, "base": HEAD, "read": False})
READ = ("answer-located", "placed", {**LOCATED[2], "read": True})
APPLIED = ("answer-apply", "done", {"status": "done", "notes": "n", "declines": [], "tests": ["t.py"],
                                    "start_head": HEAD, "commit": "b" * 40})
REENTERING = {"direct": ("direct-fix", "direct-review", "prove-unresolved", "answer-failed"),
              "outline-build": ("direct-fix", "direct-review", "prove-unresolved", "task", "split-slice",
                                "answer-failed")}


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

    def replay(self, procedure: str, answered: str | None, *steps: tuple, preflight: dict | None = None,
               outcome: str = "clear") -> engine_core.Replay:
        """The procedure replayed over its preflight and `steps` raw: no helper adds the default placement."""
        first = reported("preflight", outcome, PREFLIGHTS[procedure] if preflight is None else preflight)
        return self.replay_events(procedure, answered, first + events_of(steps))

    def test_an_answer_at_a_build_stop_is_placed_and_applied_before_the_build(self):
        for procedure in PROCEDURE_NAMES:
            for stop in ("task", "direct-review", "direct-fix", "answer-failed"):
                with self.subTest(procedure=procedure, stop=stop):
                    placing = self.replay(procedure, stop)
                    placed = self.replay(procedure, stop, LOCATED)

                    self.assertIsInstance(placing.action, RunCommand)
                    self.assertEqual(placing.action.step, "answer-located")
                    self.assertEqual(edges_of(placing), [("preflight", "clear")])
                    self.assertIsInstance(placed.action, StartSession)
                    self.assertEqual((placed.action.step, placed.action.visit), ("answer-apply", 1))
                    self.assertEqual(edges_of(placed), [("preflight", "clear"), ("answer-located", "placed"),
                                                        ("answer-pending", "answer")])

    def test_an_answer_already_read_or_none_walks_on_into_the_build(self):
        for procedure in PROCEDURE_NAMES:
            for answered in (None, "task"):
                with self.subTest(procedure=procedure, answered=answered):
                    result = self.replay(procedure, answered, READ)

                    self.assertEqual(result.action.step, BUILD[procedure])
                    self.assertEqual(edges_of(result), [("preflight", "clear"), ("answer-located", "placed"),
                                                        ("answer-pending", "stop")])

    def test_a_fresh_delivery_with_no_answer_never_launches_the_answer_apply(self):
        for procedure in PROCEDURE_NAMES:
            with self.subTest(procedure=procedure):
                result = self.replay(procedure, None, READ)

                self.assertEqual(edges_of(result)[:3],
                                 [("preflight", "clear"), ("answer-located", "placed"), ("answer-pending", "stop")])
                self.assertNotIn("answer-apply", {step for step, _ in edges_of(result)})

    def test_the_answer_apply_goes_on_into_the_build(self):
        for procedure in PROCEDURE_NAMES:
            with self.subTest(procedure=procedure):
                result = self.replay(procedure, "task", LOCATED, APPLIED)

                self.assertEqual(result.action.step, BUILD[procedure])
                self.assertEqual(edges_of(result)[-1], ("answer-apply", "done"))

    def test_an_answer_apply_that_does_not_finish_stops_at_answer_failed_and_never_goes_on_to_the_build(self):
        blocked = ("answer-apply", "blocked", {**APPLIED[2], "status": "blocked"})
        for procedure in PROCEDURE_NAMES:
            for step in (blocked, ("answer-apply", "no-reply"), ("answer-apply", "out-of-bounds")):
                with self.subTest(procedure=procedure, outcome=step[1]):
                    result = self.replay(procedure, "task", LOCATED, step)

                    self.assertEqual(result.action, Stop("answer-failed", "owner-decision", "preflight"))
                    self.assertEqual(edges_of(result)[-1], ("answer-apply", step[1]))
                    self.assertNotIn(BUILD[procedure], {name for name, _ in edges_of(result)})

    def test_a_continue_from_answer_failed_with_a_new_answer_applies_it_again(self):
        blocked = ("answer-apply", "blocked", {**APPLIED[2], "status": "blocked"})
        for procedure in PROCEDURE_NAMES:
            with self.subTest(procedure=procedure):
                document = load(PROCEDURES, procedure)
                first = reported("preflight", "clear", PREFLIGHTS[procedure]) + events_of((LOCATED, blocked))
                inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "answered": None, "stopped": "task"}
                self.assertEqual(engine_core.replay(document, inputs, first).action,
                                 Stop("answer-failed", "owner-decision", "preflight"))
                again = [{"type": "continued", "step": "preflight", "visit": 1}]
                placing = engine_core.replay(document, {**inputs, "answered": "answer-failed", "stopped": "answer-failed"},
                                             first + again + reported("preflight", "clear", PREFLIGHTS[procedure]))
                applying = engine_core.replay(document, {**inputs, "answered": "answer-failed", "stopped": "answer-failed"},
                                              first + again + reported("preflight", "clear", PREFLIGHTS[procedure])
                                              + events_of((LOCATED,)))

                self.assertEqual((placing.action.step, applying.action.step), ("answer-located", "answer-apply"))
                self.assertEqual(applying.action.visit, 2)

    def test_a_cut_after_the_answer_apply_launched_resumes_it(self):
        for procedure in PROCEDURE_NAMES:
            with self.subTest(procedure=procedure):
                result = self.replay_events(procedure, "task", reported("preflight", "clear", PREFLIGHTS[procedure])
                                            + events_of((LOCATED,)) + [{"type": "entered", "step": "answer-apply"}])

                self.assertIsInstance(result.action, StartSession)
                self.assertEqual((result.action.step, result.action.visit), ("answer-apply", 1))

    def test_a_cut_answer_apply_whose_preflight_read_changed_rewinds_to_the_preflight_and_applies_the_answer_again(self):
        for procedure in PROCEDURE_NAMES:
            with self.subTest(procedure=procedure):
                preflight = reported("preflight", "clear", PREFLIGHTS[procedure])
                cut = preflight + events_of((LOCATED,)) + [{"type": "entered", "step": "answer-apply"}]
                inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "answered": "task", "stopped": "task"}

                point = engine_core.reentry(load(PROCEDURES, procedure), inputs, cut, None)
                # the rewind keeps the preflight and the placement the tally grades unread (a cut answer-apply)
                again = self.replay_events(procedure, "task", preflight + events_of((LOCATED,)))

                # direct reads its issue (a read, always stale); outline-build's preflight holds for the run
                self.assertEqual(point, {"direct": engine_core.Reentry("preflight", 1, ("preflight",)),
                                         "outline-build": engine_core.Reentry("answer-apply", 1, ())}[procedure])
                self.assertIsInstance(again.action, StartSession)
                self.assertEqual(again.action.step, "answer-apply")
                self.assertNotIn(BUILD[procedure], {step for step, _ in edges_of(again)})

    def test_a_carried_child_replays_its_placement_as_first_graded(self):
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])
        built = reported("implement", "done", IMPLEMENTED) + reported("prove", "unmeasured", UNMEASURED)
        stopped = (built + DirectWalk.lite_group(findings) + DirectWalk.marked("lite")
                   + reported("lite-fix", "blocked", fixed(commit="", start_head=HEAD, status="blocked")))
        continued = [{"type": "continued", "step": "lite-fix", "visit": 1}]
        preflight = reported("preflight", "clear", PREFLIGHT)
        read_first = [("preflight", "clear"), ("answer-located", "placed"), ("answer-pending", "stop"),
                      ("implement", "done")]
        applied_first = [("preflight", "clear"), ("answer-located", "placed"), ("answer-pending", "answer"),
                         ("answer-apply", "done"), ("implement", "done")]
        cases = ((events_of((READ,)), "direct-fix", read_first),
                 (events_of((LOCATED, APPLIED)), None, applied_first))
        for placement, answered, first in cases:
            with self.subTest(first=first):
                result = self.replay_events("direct", answered, preflight + placement + stopped + continued)

                self.assertEqual(edges_of(result)[:len(first)], first)
                self.assertIsInstance(result.action, StartSession)
                self.assertEqual((result.action.step, result.action.visit), ("lite-fix", 2))

    def test_a_build_stop_of_a_child_re_enters_the_preflight(self):
        for procedure, stops in REENTERING.items():
            for stop in stops:
                with self.subTest(procedure=procedure, stop=stop):
                    self.assertEqual(load(PROCEDURES, procedure)["stops"][stop]["reenter"], "preflight")

    def test_an_issue_parked_or_closed_during_the_answer_wait_stops_before_any_edit(self):
        for outcome in ("parked", "closed"):
            with self.subTest(outcome=outcome):
                result = self.replay("direct", "direct-fix", preflight={**PREFLIGHT, "verdict": outcome}, outcome=outcome)

                self.assertEqual(result.action, Stop("setup", "owner-decision", "preflight"))
                self.assertEqual(edges_of(result), [("preflight", outcome)])

    def test_the_placement_and_the_answer_session_are_bound_to_the_preflights_worktree_and_branch(self):
        approved = {**BUILD_PREFLIGHT, "worktree_path": "/approved", "branch": "approved-branch"}
        for procedure, preflight in (("direct", {**PREFLIGHT, "worktree_path": "/approved", "branch": "approved-branch"}),
                                     ("outline-build", approved)):
            with self.subTest(procedure=procedure):
                steps = {step["id"]: step for step in load(PROCEDURES, procedure)["steps"]}
                placing = self.replay(procedure, "task", preflight=preflight)

                self.assertEqual(dict(placing.action.args)["preflight.worktree_path"], "/approved")
                self.assertEqual(dict(placing.action.args)["preflight.branch"], "approved-branch")
                self.assertEqual(steps["answer-apply"]["worktree"],
                                 {"path": "preflight.worktree_path", "branch": "preflight.branch"})
                self.assertEqual(steps["answer-apply"]["on"]["done"], BUILD[procedure])


if __name__ == "__main__":
    unittest.main()
