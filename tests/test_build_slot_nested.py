"""A slot held by a process reaches the builds and tests it starts (#2511, ADR-delivery-042).

`close_fds` would drop the slot's descriptor, so a wrapped recipe nested under a recipe runner would wait for a second
slot; every runner spawn passes `build_slot.fds()` on.
"""

from __future__ import annotations

import io
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import suite_member_env, touched_tests, verification_command
from agent_tools.hosts import build_slot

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
            members, env = suite_member_env.resolve(["a"], text, {}, self.tmp, io.StringIO())
            self.assertEqual((members, env), (["a"], {"a": {"BUILT": "True"}}))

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


if __name__ == "__main__":
    unittest.main()
