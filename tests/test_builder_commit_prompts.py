"""Tests that the builder prompts tell a builder to commit each piece as its own test passes, and what an `unfinished:` commit is."""

from __future__ import annotations

import unittest
from pathlib import Path

from agent_tools.delivery.new_test_judges import NEW_TEST_JUDGES
from tests.engine_procedure_copies import PROCEDURES

REPO_ROOT = Path(__file__).resolve().parents[1]

TIER = "fast"

BUILDER_PROMPTS = ("outline-slice.md", "direct-implement.md", "direct-fix-lite.md", "direct-fix-escalated.md",
                   "direct-fix-full.md")
PROMPT_CAP_BYTES = 8192


def prompt(name: str) -> str:
    return " ".join((PROCEDURES / name).read_text("utf-8").split())


class BuilderCommitPromptsTest(unittest.TestCase):
    def test_each_builder_prompt_says_to_commit_each_piece_once_its_test_passes(self):
        for name in BUILDER_PROMPTS:
            with self.subTest(prompt=name):
                text = prompt(name)
                self.assertIn("commit each piece of the work (staged by path) as soon as that piece's own test passes, "
                              "so a cut loses at most the piece in hand", text)
                self.assertIn("once for each piece, after that piece's last edit and before its commit", text)
                self.assertNotIn("once, after your last edit", text)
                self.assertLess((PROCEDURES / name).stat().st_size, PROMPT_CAP_BYTES)
        text = prompt("outline-slice.md")
        self.assertIn("A commit whose subject starts with `unfinished:` is the engine's save of a cut session", text)
        self.assertIn("read git log to find it, inspect it, keep what matches, and finish on top of it", text)
        self.assertIn("amending or squashing it into a finished commit is allowed", text)

    def test_each_builder_prompt_has_a_builder_that_adds_a_test_file_satisfy_the_new_test_judges_before_committing(self):
        for name in BUILDER_PROMPTS:
            with self.subTest(prompt=name):
                text = prompt(name)
                self.assertIn(f"also bring in the judges named in `{NEW_TEST_JUDGES}`", text)
                self.assertIn("A change that adds a test file has its `test-files --changed-since <start_head>` run", text)
                self.assertIn("run them and satisfy them before you commit", text)
                self.assertIn("a `TIER` line in the new file (docs/standards/testing.md)", text)
                self.assertLess((PROCEDURES / name).stat().st_size, PROMPT_CAP_BYTES)

    def test_no_builder_prompt_asks_for_seconds_to_be_recorded_by_hand(self):
        for name in BUILDER_PROMPTS:
            with self.subTest(prompt=name):
                text = prompt(name)
                self.assertNotIn("suite_timings.json", text)
                self.assertNotIn("measured seconds", text)
        justfile = (REPO_ROOT / "justfile").read_text("utf-8")
        self.assertNotIn("refresh-suite-timings", justfile)


if __name__ == "__main__":
    unittest.main()
