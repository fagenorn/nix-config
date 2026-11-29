"""Tests for the suite runner's job count when neither `--jobs` nor `SUITE_RUNNER_JOBS` gives it:
the host declaration's `suite_jobs`, else the derived default (issue 2075). The subprocess cases
point `HOME` at a temporary directory that does or does not hold
`.agents/share/host-declaration.json`.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import suite_runner
from tests.test_suite_runner import PLAIN_MEMBER, REPO_ROOT, SUMMARY, RunnerCase

TIER = "fast"

ENGINE_ONLY = {"schema_version": 1,
               "routes": {"engine": {"support": "supported", "agent_slots": 1}}}


def install_declaration(home: Path, value: dict | None) -> Path:
    """Make `home`; when `value` is given, write it as the installed host declaration."""
    home.mkdir(parents=True, exist_ok=True)
    if value is not None:
        target = home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value), encoding="utf-8")
    return home


class DeclaredJobsTest(unittest.TestCase):
    def test_a_declared_suite_jobs_replaces_the_derived_default(self):
        for cpus in (1, 2, 4, 10, 32, None):
            with self.subTest(cpus=cpus):
                self.assertEqual(suite_runner.default_jobs(cpus, {}, lambda: 16), 16)

    def test_the_environment_wins_over_a_declared_suite_jobs_and_never_reads_it(self):
        declared = mock.Mock(side_effect=AssertionError("read"))
        self.assertEqual(
            suite_runner.default_jobs(10, {suite_runner.JOBS_ENV: "4"}, declared), 4)
        declared.assert_not_called()

    def test_an_empty_environment_value_falls_through_to_the_declared_suite_jobs(self):
        self.assertEqual(
            suite_runner.default_jobs(10, {suite_runner.JOBS_ENV: ""}, lambda: 16), 16)

    def test_nothing_declared_keeps_the_derived_default(self):
        for cpus, expected in ((2, 1), (4, 2), (10, 8), (32, 8), (None, 1)):
            with self.subTest(cpus=cpus):
                self.assertEqual(suite_runner.default_jobs(cpus, {}, lambda: None), expected)

    def test_declared_suite_jobs_reads_the_installed_declaration(self):
        rows = (("no file", None, None),
                ("no member", ENGINE_ONLY, None),
                ("declared", {**ENGINE_ONLY, "suite_jobs": 16}, 16))
        for name, value, expected in rows:
            with self.subTest(name), tempfile.TemporaryDirectory() as raw:
                home = install_declaration(Path(raw), value)
                with mock.patch.dict(os.environ, {"HOME": str(home)}):
                    self.assertEqual(suite_runner.declared_suite_jobs(), expected)
        with self.subTest("invalid"), tempfile.TemporaryDirectory() as raw:
            home = install_declaration(Path(raw), {**ENGINE_ONLY, "suite_jobs": 0})
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                with self.assertRaises(suite_runner.UsageError) as raised:
                    suite_runner.declared_suite_jobs()
            self.assertIn("the host declaration is invalid", str(raised.exception))


class DeclaredCapTest(RunnerCase):
    def home(self, value: dict | None) -> str:
        return str(install_declaration(self.work.parent / "home", value))

    def test_the_eleven_m5_declaration_starts_sixteen_jobs(self):
        home = self.work.parent / "home"
        target = home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        shutil.copyfile(
            REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json", target)
        members = self.barrier_members(*(f"test_p{n}.py" for n in range(17)))
        result = self.run_suite(*members, cap=16, total=17,
                                env={suite_runner.JOBS_ENV: "", "HOME": str(home)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.most_open(result.stdout), 16)
        self.assertEqual(max(self.seen().values()), 16)
        self.assertEqual(SUMMARY.match(result.stdout.splitlines()[-1]).group(4), "16")

    def test_a_declared_suite_jobs_caps_how_many_members_run_at_once(self):
        home = self.home({**ENGINE_ONLY, "suite_jobs": 3})
        members = self.barrier_members(*(f"test_m{n}.py" for n in range(5)))
        result = self.run_suite(*members, cap=3, total=5,
                                env={suite_runner.JOBS_ENV: "", "HOME": home})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.most_open(result.stdout), 3)
        self.assertEqual(max(self.seen().values()), 3)
        self.assertEqual(SUMMARY.match(result.stdout.splitlines()[-1]).group(4), "3")

    def test_the_default_cap_follows_the_cpu_count(self):
        cap = suite_runner.default_jobs(os.cpu_count(), {})
        home = self.home(None)
        members = self.barrier_members(*(f"test_m{n}.py" for n in range(cap + 2)))
        result = self.run_suite(*members, cap=cap, total=cap + 2,
                                env={suite_runner.JOBS_ENV: "", "HOME": home})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.most_open(result.stdout), cap)
        self.assertEqual(SUMMARY.match(result.stdout.splitlines()[-1]).group(4), str(cap))

    def test_help_names_the_command_and_documents_the_default(self):
        result = self.run_suite("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("usage: agent-workflow-tests "),
                        result.stdout[:200])
        self.assertIn("(default: $SUITE_RUNNER_JOBS when set, else the host declaration's "
                      "suite_jobs, else min(8, CPUs - 2))", " ".join(result.stdout.split()))


class DeclaredUsageTest(RunnerCase):
    def test_an_invalid_host_declaration_is_a_usage_error_only_when_it_would_set_the_jobs(self):
        home = str(install_declaration(self.work.parent / "home",
                                       {**ENGINE_ONLY, "suite_jobs": 0}))
        good = self.barrier_members("test_good.py")[0]
        result = self.run_suite(good, env={suite_runner.JOBS_ENV: "", "HOME": home})
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("agent-workflow-tests: error:", result.stderr)
        self.assertIn("the host declaration is invalid", result.stderr)
        self.assertTrue(self.nothing_started())
        explicit = self.run_suite("--jobs", "1", good,
                                  env={suite_runner.JOBS_ENV: "", "HOME": home})
        self.assertEqual(explicit.returncode, 0, explicit.stdout + explicit.stderr)
        environment = self.run_suite(good, env={suite_runner.JOBS_ENV: "2", "HOME": home})
        self.assertEqual(environment.returncode, 0, environment.stdout + environment.stderr)


if __name__ == "__main__":
    unittest.main()
