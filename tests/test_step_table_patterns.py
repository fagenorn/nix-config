"""A step-table or suite pattern that names no file selects nothing and fails no test (issue 1999, AC10).

Each case builds a copy of the repository's tree, so a rename that leaves a glob of
`step_covers.json` or a pattern of the suite recipe naming nothing is the case under test,
not an edit to the real table.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery.suite_patterns import directory_listing, expand
from agent_tools.delivery.touched_tests import SELECTION_ENV, main

TIER = "integration"  # the copy is a git repository

REPO_ROOT = Path(__file__).resolve().parents[1]
TABLE = "python/agent_tools/delivery/step_covers.json"
DEAD_MEMBER = "tests/test_engine_renamed_away_*.py"
DEAD_SOURCE = "python/agent_tools/delivery/renamed_away_*.py"
STEP_CHECK = "RecipeTest.test_a_step_table_glob_that_matches_no_file_is_reported_not_failed"


def tree_files() -> list[str]:
    """The repository's files as git lists them, tracked and untracked, that still exist."""
    out = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "-z", "--cached", "--others",
                          "--exclude-standard"], capture_output=True, check=True).stdout
    names = [n.decode("utf-8") for n in out.split(b"\0") if n]
    return [n for n in names if (REPO_ROOT / n).is_file()]


def git(root: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-C", str(root), "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True, env=env)


class EmptyPatternTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.scratch.cleanup)
        cls.root = Path(cls.scratch.name)
        for name in tree_files():
            target = cls.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / name, target)
        git(cls.root, "init", "-q", "-b", "main")
        git(cls.root, "add", "-A")
        git(cls.root, "commit", "-q", "-m", "copy of the tree")
        table = json.loads((cls.root / TABLE).read_text(encoding="utf-8"))
        table["steps"]["land"]["members"].append(DEAD_MEMBER)
        table["steps"]["land"]["sources"].append(DEAD_SOURCE)
        (cls.root / TABLE).write_text(json.dumps(table, indent=2) + "\n", encoding="utf-8")
        git(cls.root, "add", "-A")
        git(cls.root, "commit", "-q", "-m", "a rename left two globs naming nothing")

    def selection(self) -> tuple[int, dict, list[list[str]]]:
        out = self.root / "selection.json"
        calls: list[list[str]] = []

        def execute(argv, cwd, env=None):
            calls.append(argv)
            return 0
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = main(["--root", str(self.root), "--base", "HEAD~1", "--source-root", "python",
                         "--cover-table", str(self.root / TABLE)], execute=execute)
        return code, json.loads(out.read_text(encoding="utf-8")), calls

    def test_a_step_table_pattern_that_matches_no_file_in_a_copy_of_the_tree_selects_nothing_and_fails_no_test(self):
        code, document, _ = self.selection()
        self.assertEqual(code, 0)
        self.assertLessEqual({DEAD_SOURCE, DEAD_MEMBER}, set(document["unmatched"]))  # a renamed file may add others
        self.assertNotIn("tests/test_engine_land_lock_on_dotnet.py", document["unmatched"])
        env = {**os.environ, "PYTHONPATH": str(self.root / "python"), "WORKFLOW_POLICY_SURFACE": "source"}
        result = subprocess.run(
            [sys.executable, "tests/test_touched_tests.py", STEP_CHECK],
            cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 1 test", result.stderr)

    def test_a_suite_pattern_naming_no_file_adds_no_member_in_a_copy_of_the_tree(self):
        listing = directory_listing(self.root)
        real = expand(["tests/test_touched_tests.py"], listing)
        self.assertEqual(real, ["tests/test_touched_tests.py"])
        self.assertEqual(expand(["tests/test_renamed_away_*.py"], listing), [])
        self.assertEqual(expand(["tests/test_touched_tests.py", "tests/test_renamed_away_*.py"], listing), real)


if __name__ == "__main__":
    unittest.main()
