"""Tests for the suite runner's `--results` option (issue 2139): the nix-config adapter of the fail proof.

`--results <path>` writes the common form `{"tests": [{"name", "passed", "seconds"}]}`, one entry per run member,
which `fail_proof.read_form` reads. The runner runs as a subprocess over small stub test files.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from agent_tools.delivery import fail_proof

TIER = "fast"

SKIP_REASON = "a reason of this test's own: not measured"

PYTHON_PATH = str(Path(__file__).resolve().parents[1] / "python")

GOOD = textwrap.dedent('''\
    import unittest


    class Case(unittest.TestCase):
        def test_one(self):
            pass
''')
BAD = GOOD.replace("pass", "self.fail('red')")


class SuiteRunnerResultsTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name) / "work"
        self.directory.mkdir()
        self.scratch = Path(scratch.name) / "scratch"  # a small directory: the runner sweeps the one it makes its own in
        self.scratch.mkdir()
        (self.directory / "good.py").write_text(GOOD, encoding="utf-8")
        (self.directory / "bad.py").write_text(BAD, encoding="utf-8")

    def run_runner(self, *argv: str, member_env: str = "", skip_place: str = "") -> subprocess.CompletedProcess[str]:
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("GIT_", "SUITE_RUNNER_", "SUITE_PART_"))}
        environment["PYTHONPATH"] = PYTHON_PATH
        environment["SUITE_RUNNER_SCRATCH"] = str(self.scratch)
        if member_env:
            environment["SUITE_RUNNER_MEMBER_ENV"] = member_env
        if skip_place:
            environment["SUITE_RUNNER_SKIP_PLACE"] = skip_place
        return subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.suite_runner", *argv],
            cwd=self.directory, env=environment, capture_output=True, text=True, check=False)

    def test_a_member_whose_variable_command_fails_is_a_row_that_ran_nothing_with_the_reason_beside_the_run_ones(self):
        completed = self.run_runner("--jobs", "1", "--results", "results.json", "good.py", "bad.py",
                                    member_env="bad.py=TOOL_FOR_BAD=false")

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        form = json.loads((self.directory / "results.json").read_text(encoding="utf-8"))
        self.assertEqual([(row["name"], row["passed"]) for row in form["tests"]], [("good.py", True), ("bad.py", False)])
        self.assertEqual(form["tests"][1], {"name": "bad.py", "passed": False, "seconds": 0, "ran": False,
                                            "reason": "TOOL_FOR_BAD is unavailable (false exited 1)"})
        self.assertNotIn("ran", form["tests"][0])

    def test_when_every_member_is_removed_the_results_still_hold_each_as_a_row_that_ran_nothing(self):
        completed = self.run_runner("--results", "results.json", "good.py", "bad.py",
                                    member_env="*.py=TOOL_FOR_ALL=false")

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("nothing left to run", completed.stdout)
        form = json.loads((self.directory / "results.json").read_text(encoding="utf-8"))
        self.assertEqual([(row["name"], row["ran"], row["reason"]) for row in form["tests"]],
                         [(name, False, "TOOL_FOR_ALL is unavailable (false exited 1)") for name in ("good.py", "bad.py")])

    def test_results_file_is_the_form_fail_proof_reads(self):
        completed = self.run_runner("--jobs", "2", "--results", "out/results.json",
                                    "good.py", "bad.py::Case.test_one")

        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
        raw = (self.directory / "out" / "results.json").read_bytes()
        form = json.loads(raw)
        self.assertEqual(sorted(form), ["tests"])
        self.assertEqual(sorted((row["name"], row["passed"]) for row in form["tests"]),
                         [("bad.py::Case.test_one", False), ("good.py", True)])
        for row in form["tests"]:
            self.assertEqual(sorted(row), ["name", "passed", "seconds"])
            self.assertGreater(row["seconds"], 0)
        read = fail_proof.read_form(raw, "the suite runner", completed.returncode, ["good.py", "bad.py"])
        self.assertEqual({name: row["passed"] for name, row in read.items()},
                         {"good.py": True, "bad.py::Case.test_one": False})

        lone = {"name": "tests/test_lone.py::Lone", "passed": False, "seconds": 0.1}
        rows = [
            ("an empty list names the paths it was given", {"tests": []},
             ["tests/test_a.py", "tests/test_b.py"], ["tests/test_a.py", "tests/test_b.py", "reported no tests"]),
            ("a ran that is not a boolean is not the form", {"tests": [{**lone, "ran": "no"}]}, ["tests/test_lone.py"],
             ["is not name, passed and seconds"]),
            ("an untouched that is not a boolean is not the form", {"tests": [{**lone, "untouched": "yes"}]},
             ["tests/test_lone.py"], ["is not name, passed and seconds"]),
        ]
        for label, form, paths, words in rows:
            with self.subTest(label), self.assertRaises(fail_proof.ProofError) as refused:
                fail_proof.read_form(json.dumps(form).encode(), "the run", 5, paths)
            for word in words:
                self.assertIn(word, str(refused.exception))

        read = fail_proof.read_form(json.dumps({"tests": [{**lone, "ran": False}]}).encode(), "the run", 5,
                                    ["tests/test_lone.py"])
        self.assertIs(read["tests/test_lone.py::Lone"]["ran"], False)
        self.assertIs(read["tests/test_lone.py::Lone"]["passed"], False)

        # Each run overwrites the file.
        self.run_runner("--jobs", "1", "--results", "out/results.json", "good.py")
        again = json.loads((self.directory / "out" / "results.json").read_text(encoding="utf-8"))
        self.assertEqual([row["name"] for row in again["tests"]], ["good.py"])

    def test_a_case_whose_class_fixture_skips_is_recorded_as_not_run_never_as_passing(self):
        (self.directory / "skipped.py").write_text(
            "import unittest\n\n\nclass Skipped(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls):\n        raise unittest.SkipTest('no fixture')\n\n"
            "    def test_one(self):\n        pass\n", encoding="utf-8")
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs):
                self.run_runner("--jobs", jobs, "--results", "out/results.json", "skipped.py::Skipped", "good.py")
                form = json.loads((self.directory / "out" / "results.json").read_text(encoding="utf-8"))
                rows = {row["name"]: row for row in form["tests"]}
                self.assertEqual(rows["skipped.py::Skipped"]["ran"], False)
                self.assertEqual(rows["skipped.py::Skipped"]["passed"], False)
                self.assertNotIn("ran", rows["good.py"])
        (self.directory / "decorated.py").write_text(
            "import unittest\n\n\n@unittest.skipUnless(False, 'no')\nclass Decorated(unittest.TestCase):\n"
            "    def test_one(self):\n        pass\n\n\nclass InBody(unittest.TestCase):\n"
            "    def test_one(self):\n        self.skipTest('no')\n", encoding="utf-8")
        self.run_runner("--jobs", "1", "--results", "out/results.json", "decorated.py::Decorated",
                        "decorated.py::InBody", "good.py")
        form = json.loads((self.directory / "out" / "results.json").read_text(encoding="utf-8"))
        rows = {row["name"]: row for row in form["tests"]}
        for name in ("decorated.py::Decorated", "decorated.py::InBody"):
            self.assertEqual((rows[name]["ran"], rows[name]["passed"]), (False, False), name)
        self.assertNotIn("ran", rows["good.py"])
        # Outside a measured run the same case still passes, as unittest has it.
        # (the fixture's reason is on no online allowance, so the run's exit is 1 for the skip, though no member failed;
        # online, not local, because a local run on a host no allowance names is unmeasured and exits 0)
        plain = self.run_runner("--jobs", "1", "skipped.py::Skipped", skip_place="online")
        self.assertIn("suite-runner: summary members=1 passed=1 failed=0", plain.stdout)
        self.assertEqual(plain.returncode, 1, plain.stdout + plain.stderr)
        self.assertIn("suite-runner: skip refused: no fixture", plain.stdout)

    def test_a_case_skipped_with_a_reason_of_its_own_is_unmeasured_with_that_reason(self):
        (self.directory / "skipping.py").write_text(
            "import unittest\n\n\nclass Skipping(unittest.TestCase):\n"
            f"    def test_one(self):\n        self.skipTest({SKIP_REASON!r})\n", encoding="utf-8")
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs):
                self.run_runner("--jobs", jobs, "--results", "out/results.json",
                                "skipping.py::Skipping", "good.py")
                path = self.directory / "out" / "results.json"
                rows = {row["name"]: row for row in json.loads(path.read_text(encoding="utf-8"))["tests"]}
                row = rows["skipping.py::Skipping"]
                self.assertEqual({key: row[key] for key in ("passed", "ran", "reason")},
                                 {"passed": False, "ran": False, "reason": SKIP_REASON})
                self.assertNotIn("ran", rows["good.py"])
                self.assertNotIn("reason", rows["good.py"])
                read = fail_proof.read_form(path.read_bytes(), "the run", 1, ["skipping.py"])
                self.assertEqual(fail_proof.no_test_ran(["skipping.py::Skipping"], read),
                                 f"no test ran in skipping.py::Skipping: {SKIP_REASON}")

    def test_a_serial_measured_run_does_not_wait_for_a_leftover_process_that_holds_the_members_stderr(self):
        pidfile = self.directory / "leftover.pid"
        (self.directory / "leaves.py").write_text(
            "import subprocess\nimport sys\nimport unittest\n\n\nclass Leaves(unittest.TestCase):\n"
            "    def test_one(self):\n"
            "        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],\n"
            "                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True)\n"
            f"        open({str(pidfile)!r}, 'w').write(str(child.pid))\n"
            "        self.skipTest('left a process behind')\n", encoding="utf-8")

        def end_leftover():
            if pidfile.exists():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(pidfile.read_text()), signal.SIGKILL)
        self.addCleanup(end_leftover)
        started = time.monotonic()
        self.run_runner("--jobs", "1", "--results", "out/results.json", "leaves.py::Leaves", "good.py")
        self.assertLess(time.monotonic() - started, 20)  # the leftover sleeps 30 s
        rows = {row["name"]: row for row in json.loads(
            (self.directory / "out" / "results.json").read_text(encoding="utf-8"))["tests"]}
        self.assertEqual(rows["leaves.py::Leaves"]["reason"], "left a process behind")

    def test_proof_base_runs_each_case_of_the_named_paths_as_a_member_of_its_own(self):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        for argv in (["init", "-q"], ["add", "good.py", "bad.py"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                      "commit", "-q", "-m", "base"]):
            subprocess.run(["git", *argv], cwd=self.directory, env=environment, check=True, capture_output=True)
        (self.directory / "new_two.py").write_text(
            GOOD + "\n    def test_two(self):\n        self.fail('red')\n", encoding="utf-8")

        completed = self.run_runner("--jobs", "2", "--proof-base", "HEAD", "--results", "out/results.json",
                                    "--", "new_two.py")

        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
        form = json.loads((self.directory / "out" / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted((row["name"], row["passed"]) for row in form["tests"]),
                         [("new_two.py::Case.test_one", True), ("new_two.py::Case.test_two", False)])

    def test_proof_base_marks_each_case_the_change_neither_adds_nor_edits_untouched(self):
        helped = textwrap.dedent('''\
            import unittest


            def helper():
                return 1


            class Case(unittest.TestCase):
                def test_one(self):
                    self.assertEqual(helper(), 1)
        ''')
        (self.directory / "helped.py").write_text(helped, encoding="utf-8")
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        for argv in (["init", "-q"], ["add", "helped.py"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                      "commit", "-q", "-m", "base"]):
            subprocess.run(["git", *argv], cwd=self.directory, env=environment, check=True, capture_output=True)
        (self.directory / "helped.py").write_text(
            helped.replace("return 1", "return 2 - 1") + "\n    def test_two(self):\n        pass\n", encoding="utf-8")

        completed = self.run_runner("--jobs", "2", "--proof-base", "HEAD", "--results", "out/results.json",
                                    "--", "helped.py")

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        form = json.loads((self.directory / "out" / "results.json").read_text(encoding="utf-8"))
        rows = {row["name"]: row for row in form["tests"]}
        self.assertEqual(sorted(rows), ["helped.py::Case.test_one", "helped.py::Case.test_two"])
        self.assertEqual(sorted(rows["helped.py::Case.test_one"]), ["name", "passed", "seconds", "text", "untouched"])
        self.assertIs(rows["helped.py::Case.test_one"]["untouched"], True)
        self.assertEqual(sorted(rows["helped.py::Case.test_two"]), ["name", "passed", "seconds", "text"])

    def test_proof_base_rows_carry_the_digest_of_each_cases_own_text(self):
        paired = textwrap.dedent('''\
            import unittest


            class Case(unittest.TestCase):
                def test_one(self):
                    self.assertTrue(True)

                def test_two(self):
                    self.assertEqual(1, 1)
        ''')
        (self.directory / "paired.py").write_text("import unittest\n", encoding="utf-8")
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        for argv in (["init", "-q"], ["add", "paired.py"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                      "commit", "-q", "-m", "base"]):
            subprocess.run(["git", *argv], cwd=self.directory, env=environment, check=True, capture_output=True)
        rows = []
        for text in (paired, paired.replace("self.assertEqual(1, 1)", "self.assertEqual(2, 2)")):
            (self.directory / "paired.py").write_text(text, encoding="utf-8")

            completed = self.run_runner("--jobs", "2", "--proof-base", "HEAD", "--results", "out/results.json",
                                        "--", "paired.py")

            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            form = json.loads((self.directory / "out" / "results.json").read_text(encoding="utf-8"))
            rows.append({row["name"]: row for row in form["tests"]})
        first, second = rows

        self.assertEqual(sorted(first), ["paired.py::Case.test_one", "paired.py::Case.test_two"])
        for row in (*first.values(), *second.values()):
            self.assertRegex(row["text"], r"^[0-9a-f]{64}$")
        self.assertEqual(second["paired.py::Case.test_one"]["text"], first["paired.py::Case.test_one"]["text"])
        self.assertNotEqual(second["paired.py::Case.test_two"]["text"], first["paired.py::Case.test_two"]["text"])


if __name__ == "__main__":
    unittest.main()
