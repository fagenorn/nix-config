"""Branch test of the checks verify selects before a pull request, replayed in this process: a verification that passes with
the selection and the slot seconds each check recorded goes through the round to `done` and starts no session.

`engine_core.replay` walks the shipped `verify` procedure over prepared `entered` and `outcome` events (`replayed` in
`tests/engine_verify_replay.py`); the round is the answer of the real `verify-rounds round-reviewed` command over an engine
ledger of the read before it (`Verification`), so the results the read recorded, selection and slot seconds included, are the
ones the round carries on. The module's coverage judges the steps (`JUDGED`) from those transitions: a step it names is walked
here and run at step level elsewhere (`verified-tree run` in `tests/test_verified_tree.py`, which runs each id in the verify
slot and reports its slot seconds and the selection the command wrote; the selection itself in
`tests/test_touched_tests.py`; the preflight in `tests/test_issue_setup.py`); the continued verification a clean sync skips is
`tests/test_engine_verify_continue.py`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery.engine_core import Done
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_verify_replay import PREFLIGHT, Verification, replayed_case
from tests.test_verify_rounds import document

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("preflight", "checks", "round")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)
Replayed = replayed_case(STEPS)

SELECTION = {"base": "origin/main", "changed": ["fixture/greet.py"], "full": False, "full_because": [],
             "selected": ["checks/check_greet.py"],
             "rules": {"build_when": [], "covers": {"fixture/greet.py": ["checks/check_greet.py"]},
                       "dotnet_inputs": {}, "dotnet_tests": False, "pairs": {}, "source_roots": [],
                       "suite_file": "suite.just"}}
RESULTS = [{"id": "lint", "status": "pass", "exit": 0, "summary": "", "waited_seconds": 0.0, "held_seconds": 1.5},
           {"id": "test-touched", "status": "pass", "exit": 0, "summary": "", "waited_seconds": 0.5,
            "held_seconds": 2.0, "selection": SELECTION}]


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class VerifyTest(Verification, Replayed):
    def test_before_a_pull_request_verify_runs_lint_and_the_touched_checks_and_records_the_selection_and_slot_seconds(self):
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "passed", document("passed", results=RESULTS))

        answer = self.read_round()

        self.assertEqual((answer["verdict"], answer["problems"]), ("passed", []))
        self.assertEqual([(r["id"], r["status"]) for r in answer["results"]], [("lint", "pass"), ("test-touched", "pass")])
        self.assertEqual(answer["results"][1]["selection"], SELECTION)
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Done())
        self.assertEqual(edges_of(result), [("preflight", "clear"), ("early", "none"), ("checks", "passed"), ("round", "passed")])
        self.assertEqual(self.sessions(*self.walked), [])


if __name__ == "__main__":
    unittest.main()
