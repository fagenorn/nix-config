"""Tests for `agent_tools.delivery.touched_cases`, over scratch git repositories holding real test text."""

from __future__ import annotations

import ast
import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.touched_cases import cases, proof_cases, proof_selection, target_text

TIER = "fast"

REPO = Path(__file__).resolve().parents[1]
STUBBED_RUN = "tests/test_engine_stubbed_run_on_dotnet.py"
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
            "tests/test_engine_mechanical_fix.py", "tests/test_engine_step_problems.py", "tests/test_engine_verify_checks_continue.py",
            "tests/test_engine_verify_continue.py",
            "tests/test_engine_verify_fix_answer_on_dotnet.py", "tests/test_engine_verify_fix_review.py",
            "tests/test_engine_verify_retest_on_dotnet.py", "tests/test_engine_verify_rounds.py",
            "tests/test_engine_verify_rounds_stops_on_dotnet.py", "tests/test_engine_verify_selection.py"]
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


class ClassGrain(unittest.TestCase):
    def repo(self, scratch: str, text: str) -> Path:
        root = Path(scratch)
        (root / "test_h.py").write_text(text, encoding="utf-8")
        git(root, "init", "--quiet")
        git(root, "add", "test_h.py")
        git(root, "commit", "--quiet", "-m", "base")
        return root

    HELPER = ("import unittest\n\n\nclass Fake:\n    def value(self):\n        return 1\n\n\n"
              "class T(unittest.TestCase):\n    def setUp(self):\n        self.n = 1\n\n"
              "    def test_a(self):\n        self.assertEqual(Fake().value(), 1)\n")

    def test_a_changed_helper_class_gives_the_whole_file_with_the_reason(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = self.repo(scratch, self.HELPER)
            (root / "test_h.py").write_text(self.HELPER.replace("return 1", "return 2"), encoding="utf-8")

            entries = cases(root, "HEAD")

        self.assertEqual(len(entries), 1, entries)
        self.assertEqual(entries[0]["target"], "test_h.py")
        self.assertRegex(entries[0]["reason"], r"helper class `Fake`")

    def test_a_changed_class_level_line_outside_a_method_gives_that_class(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = self.repo(scratch, self.HELPER)
            (root / "test_h.py").write_text(self.HELPER.replace("self.n = 1", "self.n = 2"), encoding="utf-8")

            entries = cases(root, "HEAD")

        self.assertEqual(entries, ["test_h.py::T"])

    def test_a_change_that_only_deletes_a_test_method_line_names_that_method(self):
        text = self.HELPER.replace("        self.assertEqual(Fake().value(), 1)\n",
                                   "        self.assertEqual(Fake().value(), 1)\n        self.assertTrue(True)\n")
        with tempfile.TemporaryDirectory() as scratch:
            root = self.repo(scratch, text)
            (root / "test_h.py").write_text(self.HELPER, encoding="utf-8")

            entries = cases(root, "HEAD")

        self.assertEqual(entries, ["test_h.py::T.test_a"])


class UntrackedFiles(unittest.TestCase):
    def test_an_untracked_binary_file_and_directory_symlink_do_not_stop_the_mapping(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            text = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"
            (root / "test_h.py").write_text(text, encoding="utf-8")
            git(root, "init", "--quiet")
            git(root, "add", "test_h.py")
            git(root, "commit", "--quiet", "-m", "base")
            (root / "test_h.py").write_text(text.replace("pass", "self.assertTrue(True)"), encoding="utf-8")
            (root / "diagram.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe\x00")
            (root / "linked").symlink_to(root / ".git", target_is_directory=True)

            entries = cases(root, "HEAD")

        self.assertEqual(entries, ["test_h.py::T.test_a"])


if __name__ == "__main__":
    unittest.main()


class ProofCases(unittest.TestCase):
    """`proof_cases`: the one target per test case of the named test paths, for the fail proof's two runs (issue 2139)."""

    BASE = ("import unittest\n\n\nclass Mixin:\n    def test_shared(self):\n        pass\n\n\n"
            "class Old(unittest.TestCase):\n    def test_a(self):\n        pass\n\n    def test_b(self):\n        pass\n")
    NEW = ("import unittest\n\nfrom elsewhere import Foreign\n\n\nclass Parent(unittest.TestCase):\n"
           "    def test_inherited(self):\n        pass\n\n\nclass Child(Parent):\n    def test_own(self):\n        pass\n\n\n"
           "class Opaque(Foreign):\n    def test_x(self):\n        pass\n")

    def repo(self, scratch: str) -> Path:
        root = Path(scratch)
        (root / "tests").mkdir()
        (root / "python/agent_tools/delivery").mkdir(parents=True)
        (root / "tests/test_old.py").write_text(self.BASE, encoding="utf-8")
        (root / "src.py").write_text("VALUE = 1\n", encoding="utf-8")
        (root / "justfile").write_text(
            "agent-workflow-tests *args:\n  python3 -m agent_tools.delivery.suite_runner {{args}} \\\n"
            "    'tests/test_*.py'\n", encoding="utf-8")
        (root / STEP_MAP).write_text(
            '{"steps": {"s": {"sources": ["src.py"], "members": ["tests/test_old.py"]}}, "catch_all": {"sources": []}}',
            encoding="utf-8")
        git(root, "init", "--quiet")
        git(root, "add", ".")
        git(root, "commit", "--quiet", "-m", "base")
        return root

    def repo_of(self, scratch: str, base_text: str) -> Path:
        """`repo` with `base_text` committed as the base of `tests/test_old.py`."""
        root = self.repo(scratch)
        (root / "tests/test_old.py").write_text(base_text, encoding="utf-8")
        git(root, "add", "tests/test_old.py")
        git(root, "commit", "--quiet", "--amend", "-m", "base")
        return root

    def test_a_new_file_is_one_target_per_test_case_and_a_class_of_unknown_bases_stays_one_target(self):
        stood_for = (self.NEW + "\n\nclass Base(Foreign, unittest.TestCase):\n    pass\n\n\n"
                     "class Sub(Base):\n    def test_y(self):\n        pass\n")
        parent_and_child = ["tests/test_new.py::Parent.test_inherited", "tests/test_new.py::Child.test_inherited",
                            "tests/test_new.py::Child.test_own", "tests/test_new.py::Opaque"]
        rows = [
            ("a class of unknown bases stays one target", self.NEW, parent_and_child),
            ("an unlistable base class with no test and a subclass is stood for by the subclass", stood_for,
             [*parent_and_child, "tests/test_new.py::Sub"]),
        ]
        for label, text, expected in rows:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                root = self.repo(scratch)
                (root / "tests/test_new.py").write_text(text, encoding="utf-8")

                targets = proof_cases(root, "HEAD", ["tests/test_new.py"])

                self.assertEqual(targets, expected)

    def test_a_base_class_with_no_test_of_its_own_is_its_own_target_when_the_loader_collects_a_test_of_a_mixin(self):
        text = ("import unittest\n\nfrom tests.mixhelp import Mixin\n\n\nclass Base(Mixin, unittest.TestCase):\n    pass\n\n\n"
                "class Sub(Base):\n    def test_shared(self):\n        pass\n")
        rows = [
            ("a mixin that supplies a test the subclass overrides", "class Mixin:\n    def test_shared(self):\n        pass\n",
             ["tests/test_new.py::Base", "tests/test_new.py::Sub"]),
            ("a mixin that supplies no test", "class Mixin:\n    pass\n", ["tests/test_new.py::Sub"]),
        ]
        for label, mixin, expected in rows:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                root = self.repo(scratch)
                (root / "tests/mixhelp.py").write_text(mixin, encoding="utf-8")
                (root / "tests/test_new.py").write_text(text, encoding="utf-8")

                targets = proof_cases(root, "HEAD", ["tests/test_new.py"])

                self.assertEqual(targets, expected)

    def test_a_changed_non_test_path_and_an_unchanged_judge_add_nothing_to_the_named_paths(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = self.repo(scratch)
            (root / "src.py").write_text("VALUE = 2\n", encoding="utf-8")
            (root / "tests/test_old.py").write_text(self.BASE.replace("def test_b(self):\n        pass",
                                                                      "def test_b(self):\n        self.assertTrue(1)"),
                                                    encoding="utf-8")
            (root / "tests/test_new.py").write_text(self.NEW, encoding="utf-8")

            targets = proof_cases(root, "HEAD", ["tests/test_old.py"])

        self.assertEqual(targets, ["tests/test_old.py::Old.test_b"])

    CLASSES = ("import unittest\n\n\nclass Base:\n    def shared(self):\n        return 1\n\n\n"
               "class Old(Base, unittest.TestCase):\n    def helper(self):\n        return 2\n\n"
               "    def test_a(self):\n        self.assertEqual(self.shared(), 1)\n\n"
               "    def test_b(self):\n        self.assertEqual(self.shared(), 1)\n\n\n"
               "class Other(unittest.TestCase):\n    def test_c(self):\n        pass\n")

    def test_a_class_member_change_that_is_not_a_plain_added_member_is_every_test_of_the_class(self):
        def old_gains(member: str, text: str | None = None) -> str:
            return (self.CLASSES if text is None else text).replace("\n\n\nclass Other", f"\n\n{member}\n\n\nclass Other")

        reached = self.CLASSES.replace("def test_b(self):\n        self.assertEqual(self.shared(), 1)",
                                       "def test_b(self):\n        self.later()")
        rows = [
            ("an added setUp", self.CLASSES, old_gains("    def setUp(self):\n        pass")),
            ("an added __init__", self.CLASSES, old_gains("    def __init__(self, *args):\n        super().__init__(*args)")),
            ("an edit of an existing helper method", self.CLASSES, self.CLASSES.replace("return 2", "return 3")),
            ("an added member that an in-file base defines", self.CLASSES,
             old_gains("    def shared(self):\n        return 5")),
            ("an added member that an unchanged method reaches through self", reached,
             old_gains("    def later(self):\n        pass", reached)),
        ]
        for label, base_text, work_text in rows:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                root = self.repo_of(scratch, base_text)
                (root / "tests/test_old.py").write_text(work_text, encoding="utf-8")

                targets = proof_cases(root, "HEAD", ["tests/test_old.py"])

                self.assertEqual(targets, ["tests/test_old.py::Old.test_a", "tests/test_old.py::Old.test_b"])

    def test_a_whole_file_change_is_every_case_of_the_file_and_a_shell_test_is_its_own_target(self):
        mixin_call = self.BASE.replace("def test_shared(self):\n        pass", "def test_shared(self):\n        len([])")
        rows = [
            ("a statement that binds no name", self.BASE, self.BASE + "\n\nif True:\n    pass\n"),
            ("a star import", self.BASE, self.BASE.replace("import unittest\n", "import unittest\nfrom os import *\n")),
            ("an added setUpModule", self.BASE, self.BASE + "\n\ndef setUpModule():\n    pass\n"),
            ("an edit of the base's Mixin class", self.BASE,
             self.BASE.replace("import unittest\n", "import unittest\nimport os\n")
             .replace("def test_shared(self):\n        pass", "def test_shared(self):\n        self.assertTrue(1)")),
            ("a global rebinding", self.BASE, self.BASE + "\n\ndef bump():\n    global Old\n    Old = None\n"),
            ("an added binding of a builtin the base text loads", mixin_call, mixin_call + "\n\nlen = max\n"),
        ]
        for label, base_text, work_text in rows:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                root = self.repo_of(scratch, base_text)
                (root / "tests/test_old.py").write_text(work_text, encoding="utf-8")

                targets = proof_cases(root, "HEAD", ["tests/test_old.py"])

                self.assertEqual(targets, ["tests/test_old.py::Old.test_a", "tests/test_old.py::Old.test_b"])
        with tempfile.TemporaryDirectory() as scratch:
            root = self.repo(scratch)
            (root / "tests/test_old.py").write_text(self.BASE.replace("import unittest\n", "import unittest\nimport os\n"),
                                                    encoding="utf-8")
            (root / "tests/test-shell.sh").write_text("true\n", encoding="utf-8")

            targets = proof_cases(root, "HEAD", ["tests/test_old.py", "tests/test-shell.sh"])

        self.assertEqual(targets, ["tests/test-shell.sh"])

    INHERITED = ("import unittest\n\n\nclass Base(unittest.TestCase):\n    def test_a(self):\n        pass\n\n"
                 "    def test_b(self):\n        pass\n\n    def test_c(self):\n        pass\n\n\n"
                 "class Sub(Base):\n    def test_b(self):\n        pass\n\n    def test_d(self):\n        pass\n")
    DIAMOND = ("import unittest\n\n\nclass Root(unittest.TestCase):\n    def test_x(self):\n        pass\n\n\n"
               "class Left(Root):\n    pass\n\n\nclass Right(Root):\n    def test_x(self):\n        pass\n\n\n"
               "class Leaf(Left, Right):\n    pass\n")
    OPAQUE = ("import unittest\nfrom elsewhere import Foreign\n\n\ndef helper():\n    return 1\n\n\n"
              "class Opaque(Foreign):\n    def test_x(self):\n        pass\n\n\n"
              "class Other(Foreign):\n    def test_y(self):\n        pass\n")

    HOOKED = ("import unittest\n\n\nclass Checks(unittest.TestCase):\n    def setUp(self):\n        self.k = 1\n\n"
              "    def _helper(self):\n        return 1\n\n"
              "    def test_one(self):\n        self.assertEqual(self._helper(), 1)\n\n"
              "    def test_two(self):\n        self.assertEqual(self._helper() * self.k, 1)\n")
    DECORATED = ("import unittest\n\n\ndef configure(level):\n    return lambda cls: cls\n\n\n"
                 "@configure(1)\nclass Checks(unittest.TestCase):\n    def test_one(self):\n        pass\n\n\n"
                 "class Other(unittest.TestCase):\n    def test_two(self):\n        pass\n")

    def test_proof_selection_marks_untouched_every_case_but_an_added_or_edited_test(self):
        path = "tests/test_old.py"
        edit = "def test_{0}(self):\n        self.assertTrue(1)"
        inherited = self.INHERITED.replace("def test_a(self):\n        pass", edit.format("a"), 1).replace(
            "def test_b(self):\n        pass", edit.format("b"), 1)
        root_edited = self.DIAMOND.replace("def test_x(self):\n        pass", "def test_x(self):\n        self.assertTrue(1)", 1)
        right_edited = self.DIAMOND.replace("class Right(Root):\n    def test_x(self):\n        pass",
                                            "class Right(Root):\n    def test_x(self):\n        self.assertTrue(1)")
        opaque = self.OPAQUE.replace("return 1", "return 2 - 1").replace(
            "def test_x(self):\n        pass", "def test_x(self):\n        self.assertTrue(helper())")
        in_file_base = ("import unittest\n\n\nclass BackendChecks:\n    def test_roundtrip(self):\n        pass\n\n\n"
                        "class TestOld(BackendChecks, unittest.TestCase):\n    backend = 1\n")
        in_file_work = in_file_base + "\n\nclass TestNew(BackendChecks, unittest.TestCase):\n    backend = 2\n"
        imported_base = ("import unittest\n\nfrom shared import BackendChecks\n\n\n"
                         "class TestOld(BackendChecks, unittest.TestCase):\n    pass\n")
        imported_work = imported_base + "\n\nclass TestNew(BackendChecks, unittest.TestCase):\n    pass\n"
        reconfigured = in_file_base.replace("backend = 1", "backend = 3")
        checks = [f"{path}::Checks.test_one", f"{path}::Checks.test_two"]
        decorated = self.DECORATED.replace("configure(1)", "configure(2)")
        rows = [
            ("an edited helper method of a test class", self.HOOKED, self.HOOKED.replace("return 1", "return 2 - 1"),
             checks, set(checks)),
            ("an edited setUp of a test class", self.HOOKED, self.HOOKED.replace("self.k = 1", "self.k = 2 - 1"),
             checks, set(checks)),
            ("an edited class decorator", self.DECORATED, decorated,
             [f"{path}::Checks.test_one", f"{path}::Other.test_two"], {f"{path}::Other.test_two"}),
            ("added class that only inherits its tests, in file", in_file_base, in_file_work,
             [f"{path}::TestNew.test_roundtrip"], set()),
            ("added class that only inherits its tests, imported", imported_base, imported_work,
             [f"{path}::TestNew"], set()),
            ("class whose own lines changed", in_file_base, reconfigured, [f"{path}::TestOld.test_roundtrip"], set()),
            ("inherited copies", self.INHERITED, inherited,
             [f"{path}::{name}" for name in ("Base.test_a", "Base.test_b", "Base.test_c", "Sub.test_a", "Sub.test_b",
                                              "Sub.test_c", "Sub.test_d")],
             {f"{path}::{name}" for name in ("Base.test_c", "Sub.test_b", "Sub.test_c", "Sub.test_d")}),
            ("diamond, an edit of the root", self.DIAMOND, root_edited,
             [f"{path}::{name}.test_x" for name in ("Root", "Left", "Right", "Leaf")],
             {f"{path}::Right.test_x", f"{path}::Leaf.test_x"}),
            ("diamond, an edit of the right branch", self.DIAMOND, right_edited,
             [f"{path}::{name}.test_x" for name in ("Root", "Left", "Right", "Leaf")],
             {f"{path}::Root.test_x", f"{path}::Left.test_x"}),
            ("class target", self.OPAQUE, opaque, [f"{path}::Opaque", f"{path}::Other"], {f"{path}::Other"}),
            ("does not parse", self.BASE, self.BASE + "\ndef broken(:\n", [path], set()),
        ]
        for label, base_text, work_text, targets, untouched in rows:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                root = self.repo_of(scratch, base_text)
                (root / path).write_text(work_text, encoding="utf-8")

                selection = proof_selection(root, "HEAD", [path])

                self.assertEqual(selection.targets, proof_cases(root, "HEAD", [path]))
                self.assertEqual(selection.targets, targets)
                self.assertEqual(selection.untouched, untouched)
        with self.subTest("new file"), tempfile.TemporaryDirectory() as scratch:
            root = self.repo(scratch)
            (root / "tests/test_new.py").write_text(self.NEW, encoding="utf-8")

            selection = proof_selection(root, "HEAD", ["tests/test_new.py"])

            self.assertEqual(selection.targets, proof_cases(root, "HEAD", ["tests/test_new.py"]))
            self.assertEqual(selection.untouched, frozenset())

    def test_proof_selection_gives_every_target_a_digest(self):
        path = "tests/test_old.py"
        work = self.BASE.replace("def test_a(self):\n        pass", "def test_a(self):\n        self.assertTrue(1)")
        for label, base_text, work_text, paths in [
            ("an edited test", self.BASE, work, [path]),
            ("a file that does not parse", self.BASE, self.BASE + "\ndef broken(:\n", [path]),
            ("a path that is not a .py file", self.BASE, self.BASE, ["data.txt"]),
        ]:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                root = self.repo_of(scratch, base_text)
                (root / path).write_text(work_text, encoding="utf-8")
                (root / "data.txt").write_text("x\n", encoding="utf-8")

                selection = proof_selection(root, "HEAD", paths)

                self.assertTrue(selection.targets)
                self.assertEqual(set(selection.texts), set(selection.targets))
                for digest in selection.texts.values():
                    self.assertRegex(digest, r"^[0-9a-f]{64}$")


class TargetText(unittest.TestCase):
    """`target_text`: the digest of the text of one case, which a documented case is kept against."""

    PAIR = ("import unittest\n\n\nclass PairTest(unittest.TestCase):\n    def test_one(self):\n        self.assertTrue(True)\n\n"
            "    def test_two(self):\n        self.assertEqual(1, 1)\n")
    INHERITED = ("import unittest\n\n\nclass Parent(unittest.TestCase):\n    def test_inherited(self):\n"
                 "        self.assertEqual(1, 1)\n\n\nclass Child(Parent):\n    pass\n")
    IMPORTED = ("from support import Harness\n\n\ndef helper():\n    return 1\n\n\nclass Parent(Harness):\n"
                "    def test_inherited(self):\n        self.assertEqual(1, 1)\n\n\nclass Child(Parent):\n    marker = 1\n")

    def digest(self, text: str, name: str) -> str:
        return target_text(ast.parse(text), text.encode(), name)

    def test_a_cases_digest_ignores_a_sibling_test_and_follows_its_own_body(self):
        edited = self.PAIR.replace("self.assertEqual(1, 1)", "self.assertEqual(2, 2)")

        self.assertEqual(self.digest(self.PAIR, "PairTest.test_one"), self.digest(edited, "PairTest.test_one"))
        self.assertNotEqual(self.digest(self.PAIR, "PairTest.test_two"), self.digest(edited, "PairTest.test_two"))
        self.assertRegex(self.digest(self.PAIR, "PairTest.test_one"), r"^[0-9a-f]{64}$")

    def test_a_cases_digest_ignores_a_sibling_test_added_between_or_removed_or_appended(self):
        appended = self.PAIR + "\n    def test_three(self):\n        self.assertTrue(1 == 1)\n"
        between = self.PAIR.replace("    def test_two", "    def test_new(self):\n        pass\n\n    def test_two")
        removed = self.PAIR.replace("\n    def test_two(self):\n        self.assertEqual(1, 1)\n", "")

        for edited in (appended, between, removed):
            self.assertEqual(self.digest(self.PAIR, "PairTest.test_one"), self.digest(edited, "PairTest.test_one"))
        for edited in (appended, between):
            self.assertEqual(self.digest(self.PAIR, "PairTest.test_two"), self.digest(edited, "PairTest.test_two"))

    def test_a_comment_after_the_last_test_leaves_every_digest_unchanged_when_a_test_is_appended(self):
        commented = self.PAIR + "        # the last assertion above is the whole case\n"
        appended = commented + "\n    def test_three(self):\n        self.assertTrue(1 == 1)\n"
        leading = self.PAIR + "\n    # the third case\n    def test_three(self):\n        self.assertTrue(1 == 1)\n"

        for before, after in ((commented, appended), (self.PAIR, leading)):
            for name in ("PairTest.test_one", "PairTest.test_two"):
                self.assertEqual(self.digest(before, name), self.digest(after, name))

    def test_a_blank_line_inside_a_helper_method_still_changes_the_digest(self):
        base = ("import unittest\n\n\nclass A(unittest.TestCase):\n    def helper(self):\n        x = 1\n        return x\n\n"
                "    def test_a(self):\n        self.assertTrue(self.helper())\n")
        edited = base.replace("x = 1\n", "x = 1\n\n")

        self.assertNotEqual(self.digest(base, "A.test_a"), self.digest(edited, "A.test_a"))

    def test_a_case_inherited_from_an_in_file_parent_changes_digest_with_the_parent(self):
        edited = self.INHERITED.replace("self.assertEqual(1, 1)", "self.assertEqual(2, 2)")

        self.assertNotEqual(self.digest(self.INHERITED, "Child.test_inherited"), self.digest(edited, "Child.test_inherited"))

    def test_a_class_targets_digest_changes_when_an_in_file_parent_method_is_edited(self):
        edited = self.IMPORTED.replace("self.assertEqual(1, 1)", "self.assertEqual(2, 2)")
        helped = self.IMPORTED.replace("return 1", "return 2 - 1")

        self.assertNotEqual(self.digest(self.IMPORTED, "Child"), self.digest(edited, "Child"))
        self.assertEqual(self.digest(self.IMPORTED, "Child"), self.digest(helped, "Child"))

    def test_an_unresolvable_target_gets_the_whole_files_digest(self):
        source = self.PAIR.encode()
        tree = ast.parse(self.PAIR)
        whole = hashlib.sha256(source).hexdigest()

        self.assertEqual(target_text(None, b"x", "A.test_a"), hashlib.sha256(b"x").hexdigest())
        self.assertEqual(target_text(tree, source, ""), whole)
        self.assertEqual(target_text(tree, source, "Missing.test_x"), whole)
        self.assertEqual(target_text(tree, source, "PairTest.test_missing"), whole)
