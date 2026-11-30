"""The builder procedures tell a session to run its test files through the project's declared
`test-files` command (issue 2087): one call, the identical call again on exit 75, never unittest
over several files in one process. The contract declares that command and the justfile defines it."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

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
                self.assertRegex(text, r"(?s)exit 75.{0,200}no-slot line.{0,300}identical call",
                                 "does not say to rerun the identical call on exit 75 with the no-slot line")
                self.assertRegex(text, r"(?i)never run several test files in one process with python3 -m unittest",
                                 "does not forbid unittest over several files in one process")

    def test_the_contract_declares_test_files(self):
        commands = resolve_project.resolve(str(REPO_ROOT))["bindings"]["commands"]
        self.assertIn("test-files", commands)
        self.assertEqual(commands["test-files"]["argv"], ["just", "test-files"])
        justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"^test-files \+files:$", justfile, re.M), "the justfile has no test-files recipe")


if __name__ == "__main__":
    unittest.main()
