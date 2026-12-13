"""Contract tests for the mechanical-fix trial switch (#2486): a fix's own review is replaced by the skipped-test lint.

`mechanical-fix lint` judges the branch against its merge base with the skipped-test enforcer alone (B23): a rise is
`rose` with one finding per added skip, no rise is `held`.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import mechanical_fix

from .never_rise_world import commit_all, git, mark_base, repo, write

TIER = "integration"  # the lint compares two committed revisions, so the case builds a small git world

RUNNING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(1, 1)\n"
SKIPPED = RUNNING + "\n    @unittest.skip('later')\n    def test_two(self):\n        self.assertEqual(1, 1)\n"
ADDED = RUNNING + "\n    def test_two(self):\n        self.assertEqual(1, 1)\n"


def lint(root) -> dict:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mechanical_fix.main(["lint", "--worktree-path", str(root), "--integration-branch", "main"])
    return json.loads(out.getvalue())


def world(tmp, name, fixed_text):
    """A repository whose `origin/main` holds one running test and whose branch commits `fixed_text` over it."""
    (Path(tmp) / name).mkdir()
    root = repo(Path(tmp) / name)
    write(root, "tests/test_a.py", RUNNING)
    commit_all(root, "base")
    mark_base(root)
    git(root, "checkout", "-q", "-b", "fix")
    write(root, "tests/test_a.py", fixed_text)
    commit_all(root, "fix")
    return root


class LintCommandTest(unittest.TestCase):
    def test_a_fix_adding_a_skip_marker_rises_against_the_merge_base_and_one_without_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            rose = lint(world(tmp, "rose", SKIPPED))
            held = lint(world(tmp, "held", ADDED))

        self.assertEqual(rose["verdict"], "rose")
        self.assertEqual([(f["file"], f["failing_input"], f["severity"]) for f in rose["findings"]],
                         [("tests/test_a.py", "B23", "important")])
        self.assertIn("skip", rose["findings"][0]["summary"])
        self.assertEqual(held["verdict"], "held")
        self.assertNotIn("findings", held)


if __name__ == "__main__":
    unittest.main()
