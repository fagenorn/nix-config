"""Scenario tests for the checks verify selects, each run as a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`). The module checks the coverage of the `verify` steps it judges (`JUDGED`); the
verification a continued run skips is `tests/test_engine_stubbed_verify_continue.py`."""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_verify_fixtures import implementing
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("preflight", "checks", "round")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)


class VerifyTest(Scenario):
    def test_before_a_pull_request_verify_runs_lint_and_the_touched_checks_and_records_the_selection_and_slot_seconds(self):
        greet = 'def greet(name: str) -> str:\n    return "Hello, " + name + "."\n'
        run = self.stubbed(before_pull_request=True,
                           replies={"implement": implementing("fixture/greet.py", greet)})

        self.finish(run, "done")

        verify = self.child(run, "verify")
        event = next(e for e in run.events(verify) if e["event"] == "result_stored" and e["step"] == "checks")
        checks = json.loads((verify / event["result"]).read_text("utf-8"))
        self.assertEqual(checks["verdict"], "passed")
        self.assertEqual([(r["id"], r["status"]) for r in checks["results"]],
                         [("lint", "pass"), ("test-touched", "pass")])
        self.assertEqual(checks["results"][1]["selection"],
                         {"base": "origin/main", "changed": ["fixture/greet.py"], "full": False,
                          "full_because": [], "selected": ["checks/check_greet.py"],
                          "rules": {"build_when": [], "covers": {"fixture/greet.py": ["checks/check_greet.py"]},
                                    "dotnet_inputs": {}, "dotnet_tests": False, "pairs": {},
                                    "source_roots": [],
                                    "suite_file": "suite.just"}})
        for result in checks["results"]:
            for member in ("waited_seconds", "held_seconds"):
                self.assertNotIsInstance(result[member], bool)
                self.assertIsInstance(result[member], (int, float))
                self.assertGreaterEqual(result[member], 0)
        self.assertEqual(len(run.slot_history()), 2)


if __name__ == "__main__":
    unittest.main()
