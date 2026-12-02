"""The `prove` step of the shipped `direct` and `outline-build` procedures (issue 2139): after the build, the
`fail-proof prove` command runs the project's declared tests without the change, and its stored result is the run's
record of what was measured.

One whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) with no `tests` declaration
reaches `done` along the route it took before, and a second whose contract declares the member but whose change holds
no test says so; each reads `results/prove.<visit>.json`. The routes out of the step, in both procedures, are replayed
in this process: `engine_core.replay` walks the shipped procedure over prepared `entered` and `outcome` events
(`tests/engine_route_walk.py`). The proof itself is `tests/test_fail_proof.py`'s. The module's coverage judges the
`prove` step of each procedure (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_route_walk import IMPLEMENTED, PREFLIGHT, UNMEASURED, DirectWalk, Replayed, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_stubbed_scenario import Landing
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_check import load
from tests.test_engine_outline_route_steps import BUILD_INPUTS, BUILT, to_the_implement

TIER = "integration"  # the stubbed deliveries build a repository and run the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("direct.prove", "outline-build.prove")
STEPS = StepCoverage(PROCEDURES, ("direct", "outline-build"), only=JUDGED)

PROVED = {"verdict": "proved", "measured": True, "reason": "", "passing": [],
          "tests": [{"name": "checks/check_greet.py", "passes_with_change": True,
                     "fails_without_change": True, "seconds": 0.5}]}
ERRORED = {"verdict": "error", "measured": False, "reason": "the run with the change wrote no readable results",
           "tests": [], "passing": []}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Landing, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Landing, Replayed))


class FailProofStepTests(Landing):
    def proved_by(self, run) -> dict:
        direct = self.child(run, "direct")
        self.assertIn(("prove", "unmeasured"), run.transitions(direct))
        self.assertEqual(run.transitions(direct)[:3], [("preflight", "clear"), ("implement", "done"),
                                                       ("prove", "unmeasured")])
        event = next(e for e in run.events(direct) if e["event"] == "result_stored" and e["step"] == "prove")
        self.assertEqual(event["result"], "results/prove.1.json")
        return self.stored(direct, "prove")

    def test_contract_without_tests_delivers_and_records_not_measured(self):
        run = self.stubbed()

        self.finish(run, "done")

        stored = self.proved_by(run)
        self.assertEqual((stored["verdict"], stored["measured"], stored["reason"]),
                         ("unmeasured", False, "no tests declaration"))
        self.assertEqual(stored["tests"], [])
        direct = self.child(run, "direct")
        for edge in (("implemented", "lite"), ("lite-group", "pass"), ("lite-tally", "clean")):
            self.assertIn(edge, run.transitions(direct))
        self.assertEqual(self.keys(run), ["applies", "implement", "lite-review"])

    def test_contract_declaring_tests_over_a_change_with_no_test_records_that_no_test_changed(self):
        run = self.stubbed(tests="declared")

        self.finish(run, "done")

        stored = self.proved_by(run)
        self.assertEqual((stored["verdict"], stored["measured"], stored["reason"]),
                         ("unmeasured", False, "no changed test"))


class ProveRouteTests(DirectWalk):
    def direct_prove(self, outcome: str, result: dict):
        return self.direct(reported("preflight", "clear", PREFLIGHT), reported("implement", "done", IMPLEMENTED),
                           reported("prove", outcome, result))

    def build_prove(self, outcome: str, result: dict):
        return self.replay("outline-build", BUILD_INPUTS, to_the_implement(),
                           reported("implement", "built", BUILT), reported("prove", outcome, result))

    def test_proved_and_unmeasured_go_on_to_the_review_in_both_procedures(self):
        for outcome, result in (("proved", PROVED), ("unmeasured", UNMEASURED)):
            for replay in (self.direct_prove(outcome, result), self.build_prove(outcome, result)):
                with self.subTest(outcome=outcome):
                    self.assertEqual(edges_of(replay)[-2:], [("prove", outcome), ("implemented", "lite")])

    def test_an_error_stops_at_task_in_both_procedures(self):
        direct, build = self.direct_prove("error", ERRORED), self.build_prove("error", ERRORED)

        self.assertEqual(direct.action, Stop("task", "owner-decision", "implement"))
        self.assertEqual(build.action, Stop("task", "owner-decision", "lanes"))
        for replay in (direct, build):
            self.assertEqual(edges_of(replay)[-1], ("prove", "error"))

    def test_the_step_proves_the_built_head_against_the_integration_branch_in_the_runs_directory(self):
        for name in ("direct", "outline-build"):
            step = next(s for s in load(PROCEDURES, name)["steps"] if s["id"] == "prove")
            self.assertEqual((step["kind"], step["command"], step["subcommand"]), ("command", "fail-proof", "prove"))
            self.assertEqual(step["in"], ["run.repo_root", "preflight.integration_branch", "preflight.branch",
                                          "run.root_dir", "run.documents"])
            self.assertIn("root_dir", load(PROCEDURES, name)["inputs"])


if __name__ == "__main__":
    unittest.main()
