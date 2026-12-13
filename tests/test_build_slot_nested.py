"""A slot held by a process reaches the builds and tests it starts (#2511, ADR-delivery-042).

`close_fds` would drop the slot's descriptor, so a wrapped recipe nested under a recipe runner would wait for a second
slot; every runner spawn passes `build_slot.fds()` on. The same holds for the engine's heavy-step programs, whose spawns
also keep the environment names the slot is found by.
"""

from __future__ import annotations

import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_session, holding, look_shoot, suite_member_env, touched_tests, verification_command
from agent_tools.hosts import build_slot
from agent_tools.verification import verified_tree, verify_exec

TIER = "fast"  # standard library only; each site starts one tiny child

REPO_PYTHON = str(Path(__file__).resolve().parents[1] / "python")
PROBE = """\
import os, sys
sys.path.insert(0, os.environ["PROBE_PYTHONPATH"])
from agent_tools.hosts import build_slot
answer = str(build_slot.inherited(os.environ))
with open(os.environ["PROBE_REPORT"], "a") as report:
    report.write(answer + "\\n")
print(answer)
"""


DOTNET_PROBE = """\
import os, sys
with open(os.environ["PROBE_REPORT"], "a") as report:
    report.write(",".join(os.environ.get(k, "-") for k in ("UseSharedCompilation", "MSBUILDDISABLENODEREUSE")) + "\\n")
"""


class DotnetServerOffTest(unittest.TestCase):
    """Every command started inside a held slot runs with the .NET compiler server and node reuse off, so a build
    leaves no server holding the slot (#2511, 9 Dec)."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.probe = self.tmp / "probe.py"
        self.probe.write_text(DOTNET_PROBE, encoding="utf-8")
        self.report = self.tmp / "report"
        patched = mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(self.tmp / "slots"),
                                               "PROBE_REPORT": str(self.report)})
        patched.start()
        self.addCleanup(patched.stop)
        counted = mock.patch.object(build_slot, "pool", return_value=None)  # a count host, whatever this host declares: no start spacing between holds
        counted.start()
        self.addCleanup(counted.stop)
        os.environ.pop(build_slot.ENV, None)
        for name in build_slot.DOTNET_ENV:
            os.environ.pop(name, None)
        self.argv = [sys.executable, str(self.probe)]

    def test_a_command_started_with_a_held_slot_gets_the_compiler_server_off_and_one_without_a_slot_does_not(self) -> None:
        def execute() -> None:
            self.assertEqual(touched_tests.default_execute(self.argv, self.tmp), 0)

        def execute_with_overlay() -> None:
            self.assertEqual(touched_tests.default_execute(self.argv, self.tmp, {"MEMBER": "1"}), 0)

        def execute_exact() -> None:  # test-touched's `dotnet test`: the environment is its own, whole
            self.assertEqual(touched_tests.default_execute(
                self.argv, self.tmp, touched_tests.ExactEnv({"PATH": os.environ["PATH"],
                                                             "PROBE_REPORT": str(self.report)})), 0)

        for name, call in [("default_execute", execute), ("default_execute with an overlay", execute_with_overlay),
                           ("default_execute with an exact environment", execute_exact)]:
            with self.subTest(site=name, held=True):
                self.report.unlink(missing_ok=True)
                with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
                    call()
                self.assertEqual(self.report.read_text(encoding="utf-8").split(), ["false,1"])
            with self.subTest(site=name, held=False):
                self.report.unlink(missing_ok=True)
                call()
                self.assertEqual(self.report.read_text(encoding="utf-8").split(), ["-,-"])

    def test_the_engine_heavy_step_spawn_environment_gets_the_compiler_server_off_with_its_slot_only(self) -> None:
        with build_slot.take(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0) as slot:
            held = build_slot.with_slot({"PATH": "/bin"}, slot)
        self.assertEqual({name: held[name] for name in build_slot.DOTNET_ENV}, build_slot.DOTNET_ENV)
        self.assertFalse(set(build_slot.DOTNET_ENV) & set(build_slot.with_slot({"PATH": "/bin"}, None)))
        # The hand-down marker rides every start of the engine, with a slot or without one.
        self.assertEqual(held[build_slot.HANDED_ENV], "1")
        self.assertEqual(build_slot.with_slot({"PATH": "/bin"}, None)[build_slot.HANDED_ENV], "1")

    def test_the_session_environment_carries_the_hand_down_marker(self) -> None:
        self.assertEqual(engine_session.session_environment({"PATH": "/bin"})[build_slot.HANDED_ENV], "1")

    def test_a_session_environment_with_a_slot_drops_a_hand_down_marker_it_inherited(self) -> None:
        with build_slot.take(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0) as slot:
            held = engine_session.session_environment({"PATH": "/bin", build_slot.HANDED_ENV: "1", build_slot.ENV: "stale"}, slot)
        self.assertNotIn(build_slot.HANDED_ENV, held)
        self.assertEqual(held[build_slot.ENV], f"{slot.path}:{slot.descriptor}")


class RecipeRunnerSpawnTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.probe = self.tmp / "probe.py"
        self.probe.write_text(PROBE, encoding="utf-8")
        self.report = self.tmp / "report"
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        fake_just = bin_dir / "just"  # `just build` and `just agent-workflow-tests` reach the probe through PATH
        fake_just.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.probe}"\n', encoding="utf-8")
        fake_just.chmod(fake_just.stat().st_mode | stat.S_IXUSR)
        patched = mock.patch.dict(os.environ, {
            build_slot.DIR_ENV: str(self.tmp / "slots"), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "PROBE_PYTHONPATH": REPO_PYTHON, "PROBE_REPORT": str(self.report)})
        patched.start()
        self.addCleanup(patched.stop)
        counted = mock.patch.object(build_slot, "pool", return_value=None)  # a count host, whatever this host declares: no start spacing between holds
        counted.start()
        self.addCleanup(counted.stop)
        os.environ.pop(build_slot.ENV, None)
        self.probe_argv = [sys.executable, str(self.probe)]

    def test_a_command_each_recipe_runner_starts_inside_a_held_slot_holds_that_slot(self) -> None:
        def verification() -> None:
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(verification_command.run("test", self.tmp), [])

        def execute() -> None:
            self.assertEqual(touched_tests.default_execute(self.probe_argv, self.tmp), 0)

        def execute_with_overlay() -> None:
            self.assertEqual(touched_tests.default_execute(self.probe_argv, self.tmp, {"MEMBER": "1"}), 0)

        def capture() -> None:
            self.assertEqual(touched_tests.default_capture(self.probe_argv, self.tmp), (0, "True\n"))

        def member_env() -> None:
            text = f"*=BUILT={sys.executable} {self.probe}"
            members, env, reason = suite_member_env.resolve(["a"], text, {}, self.tmp, io.StringIO())
            self.assertEqual((members, env, reason), (["a"], {"a": {"BUILT": "True"}}, ""))

        sites = [("verification_command.run", verification, ["True", "True"]),
                 ("touched_tests.default_execute", execute, ["True"]),
                 ("touched_tests.default_execute with an overlay", execute_with_overlay, ["True"]),
                 ("touched_tests.default_capture", capture, ["True"]),
                 ("suite_member_env.resolve", member_env, ["True"])]
        for name, call, expected in sites:
            with self.subTest(site=name):
                self.report.unlink(missing_ok=True)
                with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
                    call()
                self.assertEqual(self.report.read_text(encoding="utf-8").split(), expected)


class HeavyStepSpawnTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.probe = self.tmp / "probe.py"
        self.probe.write_text(PROBE, encoding="utf-8")
        self.report = self.tmp / "report"
        (self.tmp / "home").mkdir()
        patched = mock.patch.dict(os.environ, {
            build_slot.DIR_ENV: str(self.tmp / "slots"), "HOME": str(self.tmp / "home"),
            "VERIFY_SLOT_DIR": str(self.tmp / "verify-slots"), "PYTHONPATH": REPO_PYTHON,
            "PROBE_PYTHONPATH": REPO_PYTHON, "PROBE_REPORT": str(self.report)})
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop(build_slot.ENV, None)
        self.probe_argv = [sys.executable, str(self.probe)]

    def test_a_command_each_heavy_step_program_starts_inside_its_slot_holds_that_slot(self) -> None:
        def slotted() -> None:
            result = verified_tree._slotted(
                self.probe_argv, str(self.tmp), self.tmp / "slot-report", self.tmp / "selection")
            self.assertEqual(result[0], 0, result[1])

        def execute() -> None:
            self.assertEqual(verify_exec.execute(self.probe_argv, self.tmp).exit, 0)

        def verify_run() -> None:
            with mock.patch.object(holding, "sibling_argv", return_value=self.probe_argv):
                self.assertEqual(holding.verify_run("host", "owner/repo", 1), 0)

        def shoot() -> None:
            entry = {"argv": self.probe_argv, "cwd": str(self.tmp / "root"), "env": ["PROBE_PYTHONPATH", "PROBE_REPORT"]}
            checkout = self.tmp / "checkout"
            checkout.mkdir(exist_ok=True)
            with mock.patch.object(look_shoot, "git", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                    mock.patch.object(look_shoot, "remove_checkout"):
                # the probe draws no picture, so the run reads as empty; only its report matters
                self.assertEqual(look_shoot.run_in_checkout(self.tmp / "root", checkout, "0" * 40, entry, "out", "look"), [])

        for name, call in [("verified_tree._slotted", slotted), ("verify_exec.execute", execute),
                           ("holding.verify_run", verify_run), ("look_shoot.run_in_checkout", shoot)]:
            with self.subTest(site=name):
                self.report.unlink(missing_ok=True)
                with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
                    call()
                self.assertEqual(self.report.read_text(encoding="utf-8").split(), ["True"])


if __name__ == "__main__":
    unittest.main()
