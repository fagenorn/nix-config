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
    for name in [name for name in environment if name.startswith("GIT_")]:
        del environment[name]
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


def git(directory: Path, *argv: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=scratch", "-c", "user.email=scratch@example.invalid",
         "-c", "commit.gpgsign=false", *argv],
        cwd=directory, check=True, capture_output=True, text=True)


class ChangedSince(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        (self.directory / "test_a.py").write_text(STUB, encoding="utf-8")
        (self.directory / "test_b.py").write_text(
            "import os\nimport unittest\n\n\ndef helper():\n    return 1\n\n\n"
            "class Third(unittest.TestCase):\n    def test_five(self):\n"
            "        with open(os.environ['CASES_TEST_RECORD'], 'a', encoding='utf-8') as handle:\n"
            "            handle.write(self.id() + '\\n')\n", encoding="utf-8")
        git(self.directory, "init", "--quiet")
        git(self.directory, "add", ".")
        git(self.directory, "commit", "--quiet", "-m", "base")

    def recorded(self) -> list[str]:
        path = self.directory / "record.txt"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def test_changed_since_runs_the_changed_method_and_prints_the_whole_file_reason(self):
        stub = (self.directory / "test_a.py").read_text(encoding="utf-8")
        edited = stub.replace("    def test_two(self):\n        note(self)\n",
                              "    def test_two(self):\n        note(self)\n        self.assertTrue(True)\n")
        self.assertNotEqual(edited, stub)
        (self.directory / "test_a.py").write_text(edited, encoding="utf-8")
        helper = (self.directory / "test_b.py").read_text(encoding="utf-8")
        (self.directory / "test_b.py").write_text(helper.replace("return 1", "return 2"), encoding="utf-8")

        completed = run_runner(self.directory, "--changed-since", "HEAD")

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        output = completed.stdout
        self.assertIn("suite-runner: case test_a.py::First.test_two\n", output)
        self.assertRegex(
            output, r"(?m)^suite-runner: whole test_b\.py: module-level helper `helper`.*$")
        self.assertIn("suite-runner: summary members=2 passed=2 failed=0", output)
        self.assertEqual(sorted(self.recorded()), ["test_a.First.test_two", "test_b.Third.test_five"])


VARIABLE_STUB = textwrap.dedent('''\
    import os
    import unittest


    class Variable(unittest.TestCase):
        def test_it(self):
            seen = (os.path.basename(__file__), os.environ.get("MEMBER_TOOL", "<unset>"),
                    os.environ.get("SUITE_RUNNER_MEMBER_ENV", "<unset>"))
            with open(os.environ["CASES_TEST_RECORD"], "a", encoding="utf-8") as handle:
                handle.write(" ".join(seen) + "\\n")
''')


class MemberVariable(unittest.TestCase):
    """`SUITE_RUNNER_MEMBER_ENV` (issue 2355): a variable for the members its glob matches, made after selection."""

    GLOB = "test_*_on_dotnet.py"

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        for name in ("test_plain.py", "test_x_on_dotnet.py"):
            (self.directory / name).write_text(VARIABLE_STUB, encoding="utf-8")
        git(self.directory, "init", "--quiet")
        git(self.directory, "add", ".")
        git(self.directory, "commit", "--quiet", "-m", "base")

    def run_with(self, command: str, *argv: str, env: dict[str, str] | None = None, jobs: int = 2):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("GIT_", "SUITE_RUNNER_", "MEMBER_TOOL"))}
        environment.update({"PYTHONPATH": PYTHON_PATH, "CASES_TEST_RECORD": str(self.directory / "record.txt"),
                            **({"SUITE_RUNNER_MEMBER_ENV": f"{self.GLOB}=MEMBER_TOOL={command}"} if command else {}),
                            **(env or {})})
        return subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.suite_runner", "--jobs", str(jobs), *argv],
            cwd=self.directory, env=environment, capture_output=True, text=True, check=False)

    def recorded(self) -> list[str]:
        path = self.directory / "record.txt"
        return sorted(path.read_text(encoding="utf-8").splitlines()) if path.exists() else []

    def test_the_variable_reaches_only_the_matching_members_and_not_the_setting_itself(self):
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                (self.directory / "record.txt").unlink(missing_ok=True)
                done = self.run_with("sh -c 'echo /built/tool'", "test_plain.py", "test_x_on_dotnet.py", jobs=jobs)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(self.recorded(), ["test_plain.py <unset> <unset>",
                                                   "test_x_on_dotnet.py /built/tool <unset>"])

    def test_a_failing_command_skips_the_matching_members_and_the_rest_run(self):
        done = self.run_with("sh -c 'exit 3'", "test_plain.py", "test_x_on_dotnet.py")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("suite-runner: skipped 1: MEMBER_TOOL is unavailable (sh -c 'exit 3' exited 3): "
                      "test_x_on_dotnet.py\n", done.stderr)
        self.assertEqual(self.recorded(), ["test_plain.py <unset> <unset>"])

    def test_a_member_the_changed_since_selection_adds_is_skipped_after_the_selection(self):
        # Named or not, a member is judged once the runner has selected it: the build cannot run, so it is dropped.
        (self.directory / "test_x_on_dotnet.py").write_text(VARIABLE_STUB + "# edited\n", encoding="utf-8")
        done = self.run_with("sh -c 'exit 3'", "--changed-since", "HEAD", "test_x_on_dotnet.py", "test_plain.py")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("skipped 1: MEMBER_TOOL is unavailable (sh -c 'exit 3' exited 3): test_x_on_dotnet.py\n",
                      done.stderr)
        self.assertEqual(self.recorded(), ["test_plain.py <unset> <unset>"])
        (self.directory / "record.txt").unlink()
        done = self.run_with("sh -c 'exit 3'", "--changed-since", "HEAD", "test_plain.py")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("skipped 1: MEMBER_TOOL is unavailable", done.stderr)
        self.assertEqual(self.recorded(), ["test_plain.py <unset> <unset>"])

    def test_a_member_the_changed_since_selection_alone_adds_gets_the_variable_or_is_skipped(self):
        (self.directory / "test_x_on_dotnet.py").write_text(VARIABLE_STUB + "# edited\n", encoding="utf-8")
        done = self.run_with("sh -c 'echo /built/tool'", "--changed-since", "HEAD")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.recorded(), ["test_x_on_dotnet.py /built/tool <unset>"])
        (self.directory / "record.txt").unlink()
        done = self.run_with("sh -c 'exit 3'", "--changed-since", "HEAD", "--results", "out.json")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("suite-runner: nothing left to run\n", done.stdout)
        self.assertEqual(self.recorded(), [])
        self.assertEqual(json.loads((self.directory / "out.json").read_text(encoding="utf-8")),
                         {"tests": [{"name": "test_x_on_dotnet.py", "passed": False, "seconds": 0, "ran": False,
                                     "reason": "MEMBER_TOOL is unavailable (sh -c 'exit 3' exited 3)"}]})

    def test_a_command_that_cannot_start_skips_the_matching_members(self):
        done = self.run_with("/nonexistent/tool", "test_plain.py", "test_x_on_dotnet.py")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("(/nonexistent/tool could not start: ", done.stderr)
        self.assertEqual(self.recorded(), ["test_plain.py <unset> <unset>"])

    def test_a_value_the_environment_has_is_kept_and_an_empty_one_is_made(self):
        done = self.run_with("sh -c 'exit 3'", "test_x_on_dotnet.py", env={"MEMBER_TOOL": "/given"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.recorded(), ["test_x_on_dotnet.py /given <unset>"])
        (self.directory / "record.txt").unlink()
        done = self.run_with("sh -c 'echo /built/tool'", "test_x_on_dotnet.py", env={"MEMBER_TOOL": ""})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.recorded(), ["test_x_on_dotnet.py /built/tool <unset>"])

    def test_no_matching_member_runs_no_command_and_a_malformed_value_is_a_usage_error(self):
        done = self.run_with("sh -c 'exit 3'", "test_plain.py")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("skipped", done.stderr)
        for value in ("test_*.py", "test_*.py=MEMBER_TOOL", "test_*.py=MEMBER_TOOL=", "=MEMBER_TOOL=x",
                      "test_*.py=not a name=x", "test_*.py=MEMBER_TOOL='"):
            with self.subTest(value=value):
                done = self.run_with("", "test_plain.py", env={"SUITE_RUNNER_MEMBER_ENV": value})
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
