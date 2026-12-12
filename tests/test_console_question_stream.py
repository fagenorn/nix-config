"""The project question read as it runs (#2783): what the box shows of an answer, line by line.

Run: just agent-workflow-tests
"""

from __future__ import annotations

TIER = "fast"

import unittest

from agent_tools.console import project_question
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_project_question import FAKE_CREDENTIALS

NOTE = project_question.WITHHELD_TEXT


class ShownLinesTest(unittest.TestCase):
    def test_a_secret_split_across_two_lines_is_shown_on_neither_and_withhold_is_unchanged(self):
        token = FAKE_CREDENTIALS["github"]
        assignment = FAKE_CREDENTIALS["assignment"]
        split = {
            "github token": (token[:20], token[20:]),
            "token assignment": (assignment[:9], assignment[9:]),
            "address": ("write to someone@", "example.org"),
        }
        for name, (first, second) in split.items():
            with self.subTest(split=name):
                text = f"Answer: before\n{first}\n{second}\nafter"
                # Neither half is a credential or an address alone, so the store keeps both, as it does today.
                self.assertEqual(project_question.withhold(text), (text, 0))
                expected = f"Answer: before\nafter\n{NOTE}"
                self.assertEqual(project_question.shown_text(text), expected)
                self.assertEqual(project_question.shown_text(project_question.withhold(text)[0]), expected)
                self.assertEqual(project_question.released_text(text.split("\n")), f"Answer: before\n{NOTE}")
                self.assertEqual(project_question.released_text(text.split("\n") + ["tail"]),
                                 f"Answer: before\nafter\n{NOTE}")
        # A join with a space between also counts: the assignment's value after a line break.
        self.assertEqual(project_question.shown_text("GH_TOKEN=\nabc123def456\nend"), f"end\n{NOTE}")

        lines = {**{name: f"why does {value} fail?" for name, value in FAKE_CREDENTIALS.items()},
                 "email": "ask someone@example.org"}
        self.assertEqual([n for n, _ in project_question.CREDENTIAL_SHAPES], list(FAKE_CREDENTIALS))
        for name, line in lines.items():
            with self.subTest(shape=name):
                text = f"before\n{line}\nafter"
                expected = f"before\nafter\n{NOTE}"
                self.assertEqual(project_question.withhold(text), (expected, 1))
                self.assertEqual(project_question.shown_text(text), expected)
                self.assertEqual(project_question.shown_text(project_question.withhold(text)[0]), expected)
                self.assertEqual(project_question.released_text(text.split("\n")), f"before\n{NOTE}")
                self.assertEqual(project_question.released_text(text.split("\n") + ["tail"]), expected)
