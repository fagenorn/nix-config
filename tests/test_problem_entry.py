"""The one check of a reported problem, and the entry a step posts after it (#2489, ADR-console-139).

Run: just agent-workflow-tests
"""

from __future__ import annotations

import json
import unittest

from agent_tools.delivery import step_problems
from agent_tools.system import problem_entry

TIER = "fast"  # no process, no file: the check and `post` with a recording stand-in for the child run

OK = {"kind": "tool", "what": "just lint cannot start", "evidence": "command not found: just"}


class CheckedTest(unittest.TestCase):
    def refused(self, **member):
        with self.assertRaises(ValueError) as raised:
            problem_entry.checked({**OK, **member})
        return str(raised.exception)

    def test_an_unpaired_surrogate_in_what_or_evidence_is_refused_and_a_paired_one_is_kept(self):
        # SQLite cannot encode it, so the console would answer 500 after the engine graded the reply
        for member in ("what", "evidence"):
            with self.subTest(member=member):
                self.assertIn("surrogate", self.refused(**{member: "lost \ud800 half"}))
        kept = problem_entry.checked({**OK, "what": "emoji \U0001f600 kept"})
        self.assertEqual(kept["what"], "emoji \U0001f600 kept")

    def test_a_control_character_in_what_is_refused_whatever_its_position_and_whitespace_is_collapsed(self):
        # an ESC sequence in what is printed by every manager's `sprint inbox`
        for what in ("\x1b[2Jgone", "ok \x1b]0;title\x07", "csi \x9b2J", "bell\x07", "del\x7f", "nul\x00"):
            with self.subTest(what=what):
                self.assertIn("control", self.refused(what=what))
        self.assertEqual(problem_entry.checked({**OK, "what": "  two \t words  "})["what"], "two words")

    def test_evidence_keeps_its_own_lines_and_tabs(self):
        self.assertEqual(problem_entry.checked({**OK, "evidence": "a\n\tb\x1b[0m"})["evidence"], "a\n\tb\x1b[0m")


class PostTest(unittest.TestCase):
    def posted(self, entry):
        calls = []

        def run(argv, input, **options):
            calls.append(input)
            return type("Done", (), {"returncode": 0, "stderr": ""})()

        step_problems.post([entry], {"CONSOLE_SPRINT_ID": "0123456789abcdef", "CONSOLE_SPRINT_SECRET": "s"}, run=run)
        return [json.loads(call) for call in calls]

    def test_a_validated_entry_is_posted_in_its_normalized_form_never_as_written(self):
        # 17,000 leading spaces pass the check but would exceed the console's request limit as written
        sent = self.posted({"kind": "tool", "what": " " * 17000 + "x", "evidence": " " * 17000 + "y"})
        self.assertEqual(sent, [{"kind": "tool", "what": "x", "evidence": "y"}])


if __name__ == "__main__":
    unittest.main()
