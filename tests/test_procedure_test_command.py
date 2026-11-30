"""The builder procedures tell a session to run its test files through the project's declared
`test-files` command (issue 2087): one call, the identical call again on exit 75, never unittest
over several files in one process. The contract declares that command and the justfile defines it."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.project_contract import resolve_project

TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parents[1]
PROCEDURES = REPO_ROOT / "python/agent_tools/delivery/procedures"
BUILDER_PROCEDURES = ("direct-implement", "outline-slice", "direct-fix-lite", "direct-fix-full",
                      "direct-fix-escalated", "verify-fix")


def read(name: str) -> str:
    return (PROCEDURES / f"{name}.md").read_text(encoding="utf-8")


class ProcedureTestCommand(unittest.TestCase):
    def test_each_builder_procedure_names_the_test_files_command_and_forbids_serial_unittest(self):
        for name in BUILDER_PROCEDURES:
            text = read(name)
            with self.subTest(procedure=name):
                self.assertIn("`test-files`", text, "does not name the test-files command")
                self.assertRegex(text, r"(?is)run your \.py and \.sh test files with the project's declared `test-files` command.{0,200}all of them in one call",
                                 "does not tell the session to run all its .py and .sh test files in one test-files call")
                self.assertRegex(text, r"(?i)any other test file.{0,80}with its own project's runner.{0,80}`test-files` accepts only \.py and \.sh files",
                                 "does not send other test kinds to their own runner")
                self.assertNotRegex(text, r"(?i)never (use|run) [^.]*`test-files`", "forbids the test-files command")
                self.assertRegex(text, r"(?s)exit 75.{0,200}no-slot line.{0,300}identical call",
                                 "does not say to rerun the identical call on exit 75 with the no-slot line")
                self.assertRegex(text, r"(?i)never run several test files in one process with python3 -m unittest",
                                 "does not forbid unittest over several files in one process")

    def test_the_contract_declares_test_files(self):
        manifest_dir = REPO_ROOT / "home/common/agent-skills"
        with mock.patch.dict(os.environ, {"AGENT_PLATFORM_ROOT": str(manifest_dir)}):
            commands = resolve_project.resolve(str(REPO_ROOT))["bindings"]["commands"]
        self.assertIn("test-files", commands)
        self.assertEqual(commands["test-files"]["argv"], ["just", "test-files"])
        justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"^test-files \+files:$", justfile, re.M), "the justfile has no test-files recipe")


if __name__ == "__main__":
    unittest.main()
