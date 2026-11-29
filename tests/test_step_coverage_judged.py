"""The step coverage of a procedure judged in pieces: a coverage built with a step subset judges only those steps, and every
step of every procedure a coverage module names is judged by one of the coverage modules.

The cases live apart from `tests/test_engine_step_coverage.py` so the engine suite holds the cases it held before its slow
modules were split."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import COVERAGE_MODULES, StepCoverage, check_judged, coverages

TIER = "fast"  # reads the shipped procedure files and imports the coverage modules


class JudgedStepsTest(unittest.TestCase):
    def copy(self) -> Path:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(PROCEDURES, tmp / "procedures")
        return tmp / "procedures"

    def test_a_coverage_built_with_a_step_subset_judges_only_those_steps_and_still_refuses_an_undeclared_one(self):
        procedures = self.copy()
        ids = [step["id"] for step in json.loads((procedures / "deliver.json").read_text("utf-8"))["steps"]]
        kept, left = ids[:2], ids[2:]
        coverage = StepCoverage(procedures, ("deliver",), only=kept)
        coverage.select("m.T.test_a")
        coverage.record({("deliver", step) for step in kept})
        self.assertEqual(coverage.declared(), {("deliver", step) for step in kept})
        self.assertIsNone(coverage.check(["m.T.test_a"]))
        coverage.record({("deliver", left[0])})
        self.assertIsNone(coverage.check(["m.T.test_a"]))
        coverage.record({("deliver", "ghost")})
        with self.assertRaises(AssertionError) as raised:
            coverage.check(["m.T.test_a"])
        self.assertIn("deliver.ghost", str(raised.exception))
        coverage = StepCoverage(procedures, ("deliver",), only=kept)
        coverage.select("m.T.test_a")
        coverage.record({("deliver", kept[0])})
        with self.assertRaises(AssertionError) as raised:
            coverage.check(["m.T.test_a"])
        self.assertIn(f"deliver.{kept[1]}", str(raised.exception))
        self.assertNotIn(f"deliver.{left[0]}", str(raised.exception))

    def test_every_step_of_a_judged_procedure_is_judged_by_some_coverage_module(self):
        given = coverages()
        self.assertEqual(set(given), set(COVERAGE_MODULES))
        self.assertIsNone(check_judged(PROCEDURES, given.values()))

    def test_a_step_no_coverage_module_judges_fails_naming_it(self):
        procedures = self.copy()
        path = procedures / "land-attempt.json"
        procedure = json.loads(path.read_text("utf-8"))
        procedure["steps"].append({**copy.deepcopy(procedure["steps"][0]), "id": "unjudged"})
        path.write_text(json.dumps(procedure, indent=2) + "\n", "utf-8")
        judging = [StepCoverage(procedures, coverage.names,
                                only=[f"{name}.{step}" for name, step in coverage.declared()])
                   for coverage in coverages().values()]
        self.assertIsNone(check_judged(PROCEDURES, judging))
        with self.assertRaises(AssertionError) as raised:
            check_judged(procedures, judging)
        self.assertIn("steps no coverage module judges: ['land-attempt.unjudged']", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
