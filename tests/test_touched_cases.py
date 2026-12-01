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
STEP_MAP = "python/agent_tools/delivery/step_covers.json"
VERIFY_SOURCE = "python/agent_tools/delivery/verify_rounds.py"
ENGINE_SOURCE = "python/agent_tools/delivery/engine.py"
CLAIM = "ClaimTest.test_a_claim_held_by_another_holder_stops_at_claimed"


def git(root: Path, *argv: str) -> None:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    subprocess.run(
        ["git", "-c", "user.name=scratch", "-c", "user.email=scratch@example.invalid",
         "-c", "commit.gpgsign=false", *argv],
        cwd=root, env=environment, check=True, capture_output=True, text=True)


def stubbed_run_repo(scratch: str) -> tuple[Path, str]:
    """A scratch repository whose one commit holds the real text of the stubbed run file."""
    root = Path(scratch)
    (root / "tests").mkdir()
    text = (REPO / STUBBED_RUN).read_text(encoding="utf-8")
    (root / STUBBED_RUN).write_text(text, encoding="utf-8")
    git(root, "init", "--quiet")
    git(root, "add", STUBBED_RUN)
    git(root, "commit", "--quiet", "-m", "base")
    return root, text


def edit(root: Path, text: str, anchor: str, addition: str) -> None:
    """Write `text` with `addition` after the one `anchor` line into the stubbed run file."""
    assert text.count(anchor) == 1, anchor
    (root / STUBBED_RUN).write_text(text.replace(anchor, anchor + addition), encoding="utf-8")


class MethodGrain(unittest.TestCase):
    def test_one_changed_method_of_the_stubbed_run_file_names_that_method(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, text = stubbed_run_repo(scratch)
            edit(root, text, '        self.assertNotIn("worktree", self.walked(replay))\n',
                 "        self.assertTrue(replay.transitions)\n")

            targets = cases(root, "HEAD")

        self.assertEqual(targets, [f"{STUBBED_RUN}::{CLAIM}"])


class WholeFile(unittest.TestCase):
    def test_a_changed_module_level_helper_gives_the_whole_file_with_the_reason(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, text = stubbed_run_repo(scratch)
            edit(root, text,
                 '    """The events of a setup from its contract through the preflight, then the '
                 '`(step, outcome[, result])` of `steps`."""\n',
                 "    steps = tuple(steps)\n")

            entries = cases(root, "HEAD")

        self.assertEqual(len(entries), 1, entries)
        self.assertEqual(entries[0]["target"], STUBBED_RUN)
        self.assertRegex(entries[0]["reason"], r"module-level helper `checked`")

    def test_a_changed_set_up_module_gives_the_whole_file_with_the_reason(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, text = stubbed_run_repo(scratch)
            edit(root, text, "    unittest.addModuleCleanup(FIXTURES.close)\n", "    FIXTURES.touch()\n")

            entries = cases(root, "HEAD")

        self.assertEqual(len(entries), 1, entries)
        self.assertEqual(entries[0]["target"], STUBBED_RUN)
        self.assertRegex(entries[0]["reason"], r"module-level fixture `setUpModule`")

    def test_a_whole_file_absorbs_the_case_targets_of_its_file(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, text = stubbed_run_repo(scratch)
            edit(root, text, '        self.assertNotIn("worktree", self.walked(replay))\n',
                 "        self.assertTrue(replay.transitions)\n")
            edit_text = (root / STUBBED_RUN).read_text(encoding="utf-8")
            edit(root, edit_text, "    unittest.addModuleCleanup(FIXTURES.close)\n", "    FIXTURES.touch()\n")

            entries = cases(root, "HEAD")

        self.assertEqual([entry["target"] for entry in entries], [STUBBED_RUN])

    def test_a_changed_class_that_another_class_subclasses_gives_the_whole_file(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, text = stubbed_run_repo(scratch)
            edit(root, text, "class SetupWalk(Replayed):\n", '    """Shared by the refusal and claim walks."""\n')

            entries = cases(root, "HEAD")

        self.assertEqual([entry["target"] for entry in entries], [STUBBED_RUN])
        self.assertRegex(entries[0]["reason"], r"class `SetupWalk` is subclassed by `RefusalTest`")

    def test_a_changed_class_decorator_gives_the_whole_file(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            decorated = "@unittest.skipIf(False, 'x')\nclass Case(unittest.TestCase):\n    def test_a(self):\n        pass\n"
            (root / "test_decorated.py").write_text("import unittest\n\n\n" + decorated, encoding="utf-8")
            git(root, "init", "--quiet")
            git(root, "add", "test_decorated.py")
            git(root, "commit", "--quiet", "-m", "base")
            (root / "test_decorated.py").write_text(
                "import unittest\n\n\n" + decorated.replace("False", "True"), encoding="utf-8")

            entries = cases(root, "HEAD")

        self.assertEqual([entry["target"] for entry in entries], ["test_decorated.py"])
        self.assertRegex(entries[0]["reason"], r"decorator of class `Case`")

    def test_a_new_untracked_test_file_gives_the_whole_file(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, _ = stubbed_run_repo(scratch)
            (root / "tests" / "test_fresh.py").write_text(
                "import unittest\n\n\nclass Fresh(unittest.TestCase):\n    def test_a(self):\n        pass\n",
                encoding="utf-8")

            entries = cases(root, "HEAD")

        self.assertEqual([entry["target"] for entry in entries], ["tests/test_fresh.py"])
        self.assertRegex(entries[0]["reason"], r"new test file")

    def test_a_staged_new_test_file_gives_the_whole_file(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, _ = stubbed_run_repo(scratch)
            (root / "tests" / "test_fresh.py").write_text(
                "import unittest\n\n\nclass Fresh(unittest.TestCase):\n    def test_a(self):\n        pass\n",
                encoding="utf-8")
            git(root, "add", "tests/test_fresh.py")

            entries = cases(root, "HEAD")

        self.assertEqual([entry["target"] for entry in entries], ["tests/test_fresh.py"])
        self.assertRegex(entries[0]["reason"], r"new test file")

    def test_a_file_that_does_not_parse_gives_the_whole_file(self):
        with tempfile.TemporaryDirectory() as scratch:
            root, text = stubbed_run_repo(scratch)
            (root / STUBBED_RUN).write_text(text + "\ndef broken(:\n", encoding="utf-8")

            entries = cases(root, "HEAD")

        self.assertEqual([entry["target"] for entry in entries], [STUBBED_RUN])
        self.assertRegex(entries[0]["reason"], r"does not parse")


class StepMap(unittest.TestCase):
    def step_repo(self, scratch: str) -> Path:
        """A scratch repository with the real step map, a suite recipe over `tests/test_*.py`, one
        empty member per test file of the real tests directory and one source file per step source."""
        root = Path(scratch)
        (root / "tests").mkdir()
        (root / "python/agent_tools/delivery").mkdir(parents=True)
        (root / STEP_MAP).write_text((REPO / STEP_MAP).read_text(encoding="utf-8"), encoding="utf-8")
        (root / "justfile").write_text(
            "agent-workflow-tests *args:\n"
            "  python3 -m agent_tools.delivery.suite_runner {{args}} \\\n"
            "    'tests/test_*.py'\n", encoding="utf-8")
        for member in (REPO / "tests").glob("test_engine_*.py"):
            (root / "tests" / member.name).write_text("", encoding="utf-8")
        for source in (VERIFY_SOURCE, ENGINE_SOURCE):
            (root / source).write_text("VALUE = 1\n", encoding="utf-8")
        git(root, "init", "--quiet")
        git(root, "add", ".")
        git(root, "commit", "--quiet", "-m", "base")
        return root

    def test_a_changed_step_source_names_that_steps_members_and_a_catch_all_source_names_none(self):
        verify_members = [
            "tests/test_engine_verify_continue.py", "tests/test_engine_verify_fix_review.py",
            "tests/test_engine_verify_retest.py", "tests/test_engine_verify_rounds.py",
            "tests/test_engine_verify_rounds_stops.py", "tests/test_engine_verify_selection.py"]
        with tempfile.TemporaryDirectory() as scratch:
            root = self.step_repo(scratch)
            (root / VERIFY_SOURCE).write_text("VALUE = 2\n", encoding="utf-8")
            verify = cases(root, "HEAD")
            (root / VERIFY_SOURCE).write_text("VALUE = 1\n", encoding="utf-8")
            (root / ENGINE_SOURCE).write_text("VALUE = 2\n", encoding="utf-8")
            engine = cases(root, "HEAD")

        reason = f"step verify of the step map names it for {VERIFY_SOURCE}"
        self.assertEqual(verify, [{"target": member, "reason": reason} for member in verify_members])
        self.assertEqual(engine, [])


if __name__ == "__main__":
    unittest.main()
