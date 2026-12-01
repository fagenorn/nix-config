"""Tests for `agent_tools.delivery.touched_cases`, over scratch git repositories holding real test text."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.touched_cases import cases

TIER = "fast"

REPO = Path(__file__).resolve().parents[1]
STUBBED_RUN = "tests/test_engine_stubbed_run.py"
CLAIM = "ClaimTest.test_a_claim_held_by_another_holder_stops_at_claimed"


def git(root: Path, *argv: str) -> None:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    subprocess.run(
        ["git", "-c", "user.name=scratch", "-c", "user.email=scratch@example.invalid",
         "-c", "commit.gpgsign=false", *argv],
        cwd=root, env=environment, check=True, capture_output=True, text=True)


class MethodGrain(unittest.TestCase):
    def test_one_changed_method_of_the_stubbed_run_file_names_that_method(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "tests").mkdir()
            text = (REPO / STUBBED_RUN).read_text(encoding="utf-8")
            (root / STUBBED_RUN).write_text(text, encoding="utf-8")
            git(root, "init", "--quiet")
            git(root, "add", STUBBED_RUN)
            git(root, "commit", "--quiet", "-m", "base")
            anchor = '        self.assertNotIn("worktree", self.walked(replay))\n'
            self.assertEqual(text.count(anchor), 1)
            (root / STUBBED_RUN).write_text(
                text.replace(anchor, anchor + '        self.assertTrue(replay.transitions)\n'),
                encoding="utf-8")

            targets = cases(root, "HEAD")

        self.assertEqual(targets, [f"{STUBBED_RUN}::{CLAIM}"])


if __name__ == "__main__":
    unittest.main()
