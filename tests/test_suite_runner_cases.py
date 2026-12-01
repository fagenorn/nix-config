"""Tests for the suite runner's test cases: a `.py` member followed by `::Class` or `::Class.method`.

The cases run `python -m agent_tools.delivery.suite_runner` as a subprocess in a fresh work
directory over small stub test files that append their test's id to `CASES_TEST_RECORD`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

TIER = "fast"

PYTHON_PATH = str(Path(__file__).resolve().parents[1] / "python")

STUB = textwrap.dedent('''\
    import os
    import unittest


    def note(test):
        with open(os.environ["CASES_TEST_RECORD"], "a", encoding="utf-8") as handle:
            handle.write(test.id() + "\\n")


    class First(unittest.TestCase):
        def test_one(self):
            note(self)

        def test_two(self):
            note(self)


    class Second(unittest.TestCase):
        def test_three(self):
            note(self)

        def test_four(self):
            note(self)
''')


def run_runner(directory: Path, *members: str, jobs: int = 2) -> subprocess.CompletedProcess[str]:
    environment = {
        **os.environ, "PYTHONPATH": PYTHON_PATH,
        "CASES_TEST_RECORD": str(directory / "record.txt"),
        "SUITE_RUNNER_REPORT": "report.json",
    }
    environment.pop("SUITE_RUNNER_SHARD", None)
    return subprocess.run(
        [sys.executable, "-m", "agent_tools.delivery.suite_runner", "--jobs", str(jobs), *members],
        cwd=directory, env=environment, capture_output=True, text=True, check=False)


class SuiteRunnerCases(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        for name in ("whole", "classes", "methods"):
            (self.directory / f"{name}.py").write_text(STUB, encoding="utf-8")

    def recorded(self) -> list[str]:
        path = self.directory / "record.txt"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def test_a_file_a_class_and_a_method_each_run_and_report_like_a_file(self):
        members = ["whole.py", "classes.py::Second", "methods.py::First.test_two"]

        completed = run_runner(self.directory, *members)

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        output = completed.stdout
        for member in members:
            self.assertRegex(output, rf"(?m)^suite-runner: begin {re.escape(member)}$")
            self.assertRegex(
                output, rf"(?m)^suite-runner: end {re.escape(member)} passed exit=0 \d+\.\ds$")
            self.assertRegex(
                output, rf"(?m)^suite-runner: +\d+\.\ds wall +\d+\.\ds cpu passed {re.escape(member)}$")
        self.assertIn("suite-runner: summary members=3 passed=3 failed=0", output)
        report = json.loads((self.directory / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["members"], 3)
        self.assertEqual(sorted(row["member"] for row in report["timings"]), sorted(members))
        self.assertEqual(sorted(self.recorded()), sorted([
            "whole.First.test_one", "whole.First.test_two",
            "whole.Second.test_three", "whole.Second.test_four",
            "classes.Second.test_three", "classes.Second.test_four",
            "methods.First.test_two"]))
        block = output.split("suite-runner: begin methods.py::First.test_two\n")[1]
        self.assertIn("Ran 1 test in", block.split("suite-runner: end ")[0])


if __name__ == "__main__":
    unittest.main()
