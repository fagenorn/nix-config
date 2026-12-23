"""A new test file joins the suite and a touched run with no edit to any list (issue 2078).

Each case builds a copy of the repository's test files and its real justfile in a temporary
directory, adds one test file there and reads the suite's members, the touched run's
selection or the runner's own run.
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

from agent_tools.delivery.suite_patterns import directory_listing
from agent_tools.delivery.suite_runner import suite_members
from agent_tools.delivery.touched_tests import SELECTION_ENV, main

TIER = "integration"  # builds git repositories and runs the suite runner

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_DIRECTORIES = ("tests", "home/common/agent-skills/tests", "workbench/tests")
SHELL_MEMBER = "home/common/agent-skills/evals/tests/test-run-eval-tree.sh"
EXCEPTIONS = (
    "tests/test_agent_tools_launchers.py", "tests/test_claude_code_installed.py",
    "tests/test_claude_permission_guard.py", "tests/test_claude_permission_guard_own_files.py",
    "tests/test_impeccable_installed.py", "tests/test_promotion_installed.py",
    "tests/test_omlx_configure.py", "tests/test_engine_cut_sweep_daily.py")
COVER = "python/agent_tools/delivery/engine*.py=tests/test_engine_*.py"
# The selector picks any member whose text holds a changed path, so these names are never spelled out whole.
TAIL = "zz_added_without_a_list"
NEW_MEMBER = f"tests/test_{TAIL}.py"
NEW_SKILL_MEMBER = f"home/common/agent-skills/tests/test_{TAIL}.py"
NON_ASCII_MEMBER = f"tests/test_caf\u00e9_{TAIL}.py"
NEW_COVERED = f"tests/test_engine_{TAIL}.py"
# A member that lists every module under `tests/` reads a new test file, so a touched run selects it beside the new member.
TESTS_LISTER = "tests/test_process_programs_" + "by_path.py"
ENGINE_SOURCE = "python/agent_tools/delivery/engine.py"


def copy_of_the_tree(root: Path) -> None:
    """The real justfile and every real test file's name and text, under `root`."""
    shutil.copy(REPO_ROOT / "justfile", root / "justfile")
    for directory in TEST_DIRECTORIES:
        (root / directory).mkdir(parents=True)
        for path in (REPO_ROOT / directory).glob("test_*.py"):
            shutil.copy(path, root / directory / path.name)
    (root / SHELL_MEMBER).parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / SHELL_MEMBER, root / SHELL_MEMBER)


def write(root: Path, name: str, text: str = "") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(root: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


def members_of(root: Path) -> list[str]:
    return suite_members((root / "justfile").read_text("utf-8"), root)


def touched_selection(root: Path, scratch: Path) -> list[str]:
    """The members `test-touched` selects for `base...HEAD`, with its commands stubbed."""
    record = scratch / "selection.json"
    launched: list[list[str]] = []
    previous = os.environ.get(SELECTION_ENV)
    os.environ[SELECTION_ENV] = str(record)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            code = main(["--base", "base", "--root", str(root), "--source-root", "python",
                         "--cover", COVER],
                        execute=lambda argv, cwd, extra=None: launched.append(argv) or 0)
    finally:
        if previous is None:
            del os.environ[SELECTION_ENV]
        else:
            os.environ[SELECTION_ENV] = previous
    assert code == 0, code
    selected = json.loads(record.read_text("utf-8"))["selected"]
    assert launched and launched[0][-len(selected):] == selected, (launched, selected)
    return selected


class MembersByPatternTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.root = self.scratch / "tree"
        self.root.mkdir()
        copy_of_the_tree(self.root)

    def test_a_new_test_file_is_a_member_with_no_edit_to_the_justfile(self):
        before = members_of(self.root)
        write(self.root, NEW_MEMBER)
        after = members_of(self.root)
        self.assertNotIn(NEW_MEMBER, before)
        self.assertEqual(sorted(set(after) - set(before)), [NEW_MEMBER])
        self.assertEqual(sorted(set(before) - set(after)), [])

    def test_a_new_skill_test_file_is_a_member_too(self):
        write(self.root, NEW_SKILL_MEMBER)
        self.assertIn(NEW_SKILL_MEMBER, members_of(self.root))

    def test_the_stated_exceptions_stay_out_and_the_shell_member_stays_in(self):
        members = members_of(self.root)
        for excepted in EXCEPTIONS:
            self.assertTrue((self.root / excepted).is_file(), excepted)
            self.assertNotIn(excepted, members)
        self.assertIn(SHELL_MEMBER, members)

    def test_a_touched_run_selects_a_new_test_file_that_changed(self):
        write(self.root, "README", "x")
        git(self.root, "init", "-q", "-b", "base")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "checkout", "-q", "-b", "work")
        write(self.root, NEW_MEMBER)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "work")
        self.assertEqual(sorted(touched_selection(self.root, self.scratch)), sorted([NEW_MEMBER, TESTS_LISTER]))

    def test_a_touched_run_selects_a_new_test_file_with_a_non_ascii_name(self):
        write(self.root, "README", "x")
        git(self.root, "init", "-q", "-b", "base")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "checkout", "-q", "-b", "work")
        write(self.root, NON_ASCII_MEMBER)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "work")
        self.assertEqual(sorted(touched_selection(self.root, self.scratch)), sorted([NON_ASCII_MEMBER, TESTS_LISTER]))

    def test_a_cover_rule_selects_a_new_test_file_with_no_edit_to_any_list(self):
        write(self.root, ENGINE_SOURCE, "x = 1\n")
        write(self.root, NEW_COVERED)
        git(self.root, "init", "-q", "-b", "base")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "checkout", "-q", "-b", "work")
        write(self.root, ENGINE_SOURCE, "x = 2\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "work")
        selected = touched_selection(self.root, self.scratch)
        self.assertIn(NEW_COVERED, selected)

    def run_runner(self, *entries: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")}
        return subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.suite_runner", "--jobs", "1", *entries],
            cwd=self.root, env=env, capture_output=True, text=True)

    def write_sentinel_test(self, name: str, sentinel: str) -> None:
        write(self.root, name, "import unittest\nfrom pathlib import Path\n\n"
                               "class T(unittest.TestCase):\n    def test_runs(self):\n"
                               f"        Path({sentinel!r}).write_text('ran')\n")

    def test_the_runner_runs_a_new_test_file_given_only_the_patterns(self):
        self.write_sentinel_test("tests/test_zz_runs.py", "runs.txt")
        self.write_sentinel_test("tests/test_zz_excluded.py", "excluded.txt")
        run = self.run_runner("tests/test_zz_*.py", "!tests/test_zz_excluded.py")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual((self.root / "runs.txt").read_text("utf-8"), "ran")
        self.assertFalse((self.root / "excluded.txt").exists())

    def test_the_runner_runs_a_path_with_a_wildcard_character_and_no_other_file(self):
        self.write_sentinel_test("tests/test_zz_a[1].py", "literal.txt")
        self.write_sentinel_test("tests/test_zz_a1.py", "other.txt")
        run = self.run_runner("tests/test_zz_a[1].py")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual((self.root / "literal.txt").read_text("utf-8"), "ran")
        self.assertFalse((self.root / "other.txt").exists())

    def test_a_listing_reads_a_missing_directory_as_empty_and_raises_on_an_unreadable_one(self):
        listing = directory_listing(self.root)
        self.assertEqual(listing("no/such/directory"), [])
        with mock.patch("os.listdir", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                listing("tests")


if __name__ == "__main__":
    unittest.main()
