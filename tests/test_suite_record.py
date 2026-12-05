"""Tests for `agent_tools.verification.suite_record` (issue 2140): the timings and catches record formats.

Every case is pure: rows, faults and text in, rows, faults and text out. Expected values are written by hand.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.verification import suite_record

TIER = "fast"

HEAD = "a" * 40
OTHER = "b" * 40
SEP = "::"


def row(name, fails, **more):
    return {"name": name, "passes_with_change": True, "fails_without_change": fails, "seconds": 1.0, **more}


class TestRecordTest(unittest.TestCase):
    def test_a_report_replaces_passed_rows_drops_removed_tests_and_keeps_the_rest(self):
        recorded = {"tests/a.py": 1.0, "tests/b.py": 2.0, "tests/gone.py": 3.0, "tests/c.py": 4.0,
                    "tests/gone.py::Case.test": 5.0, "other": 6.0}
        report = [{"name": "tests/b.py", "passed": False, "seconds": 9.9},
                  {"name": "tests/a.py", "passed": True, "seconds": 2.0},
                  {"name": "tests/c.py", "passed": True, "seconds": 4.1},
                  {"name": "tests/new.py", "passed": True, "seconds": 0.25}]
        merged = suite_record.merge_timings(recorded, report, lambda path: path != "tests/gone.py",
                                           separator=SEP, paths=("tests/test_*.py", "tests/*.py"))
        self.assertEqual(merged, {"tests/a.py": 2.0, "tests/b.py": 2.0, "tests/c.py": 4.0,
                                  "tests/new.py": 0.25, "other": 6.0})
        self.assertEqual(recorded["tests/a.py"], 1.0)
        self.assertEqual(suite_record.dump_timings(merged),
                         '{\n"other": 6.0,\n\n"tests/a.py": 2.0,\n\n"tests/b.py": 2.0,\n\n'
                         '"tests/c.py": 4.0,\n\n"tests/new.py": 0.25\n}\n')
        self.assertEqual(suite_record.load_timings(suite_record.dump_timings(merged)), merged)

    def test_a_case_row_of_a_deleted_file_is_dropped_by_its_test_path(self):
        merged = suite_record.merge_timings({"tests/gone.py::Case.test": 5.0, "tests/kept.py::Case.test": 1.0}, [],
                                           lambda path: path == "tests/kept.py", separator=SEP,
                                           paths=("tests/*.py",))
        self.assertEqual(merged, {"tests/kept.py::Case.test": 1.0})

    def test_a_fault_whose_failing_names_are_two_files_credits_neither_and_both_stay_uncaught(self):
        faults = suite_record.record_fault([], HEAD, [row("tests/a.py", True), row("tests/b.py", True),
                                                      row("tests/c.py", False)])
        self.assertEqual(faults, [{"proof": HEAD, "failed": ["tests/a.py", "tests/b.py"]}])
        timings = {"tests/a.py": 2.0, "tests/b.py": 3.0, "tests/c.py": 1.0}
        self.assertEqual(suite_record.alone_catchers(faults, set(timings), SEP), set())
        self.assertEqual(suite_record.uncaught(timings, faults, SEP),
                         [("tests/b.py", 3.0), ("tests/a.py", 2.0), ("tests/c.py", 1.0)])

    def test_a_fault_whose_failing_names_are_two_cases_of_one_file_credits_that_file(self):
        faults = suite_record.record_fault([], HEAD, [row("tests/a.py::T.one", True), row("tests/a.py::T.two", True),
                                                      row("tests/b.py::T.one", False)])
        timings = {"tests/a.py": 2.0, "tests/b.py": 3.0, "tests/a.pyc": 1.0}
        self.assertEqual(suite_record.alone_catchers(faults, set(timings), SEP), {"tests/a.py"})
        self.assertEqual(suite_record.uncaught(timings, faults, SEP), [("tests/b.py", 3.0), ("tests/a.pyc", 1.0)])
        later = suite_record.record_fault(faults, OTHER, [row("tests/b.py::T.one", True)])
        self.assertEqual(suite_record.uncaught(timings, later, SEP), [("tests/a.pyc", 1.0)])
        tied = {"tests/z.py": 1.0, "tests/y.py": 1.0}
        self.assertEqual(suite_record.uncaught(tied, [], SEP), [("tests/y.py", 1.0), ("tests/z.py", 1.0)])

    def test_a_fault_naming_a_case_credits_only_the_most_specific_row_it_maps_to(self):
        faults = [{"proof": HEAD, "failed": ["tests/a.py::Case.test_x"]}]
        timings = {"tests/a.py": 5.0, "tests/a.py::Case.test_x": 1.0}
        self.assertEqual(suite_record.alone_catchers(faults, set(timings), SEP), {"tests/a.py::Case.test_x"})
        self.assertEqual(suite_record.uncaught(timings, faults, SEP), [("tests/a.py", 5.0)])

    def test_edits_of_adjacent_rows_on_two_branches_merge_without_a_conflict(self):
        def write(root, timings):
            (root / "t.json").write_text(suite_record.dump_timings(timings), encoding="utf-8")

        def git(root, *args):
            env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                   "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
            return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, env=env, check=False)

        base = {"tests/a.py": 1.0, "tests/b.py": 2.0, "tests/c.py": 3.0, "tests/d.py": 4.0, "tests/e.py": 5.0}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, "init", "-q", "-b", "main")
            write(root, base)
            git(root, "add", "t.json")
            git(root, "commit", "-q", "-m", "base")
            git(root, "checkout", "-q", "-b", "one")
            write(root, {**base, "tests/b.py": 9.0})
            git(root, "commit", "-q", "-am", "one")
            git(root, "checkout", "-q", "main")
            git(root, "checkout", "-q", "-b", "two")
            write(root, {**base, "tests/c.py": 8.0, "tests/f.py": 0.5})
            git(root, "commit", "-q", "-am", "two")
            merged = git(root, "merge", "-q", "--no-edit", "one")
            self.assertEqual(merged.returncode, 0, merged.stdout + merged.stderr)
            self.assertEqual(suite_record.load_timings((root / "t.json").read_text(encoding="utf-8")),
                             {**base, "tests/b.py": 9.0, "tests/c.py": 8.0, "tests/f.py": 0.5})

    def test_a_fault_replaces_the_earlier_fault_of_its_proof_and_is_written_sorted_one_per_line(self):
        first = suite_record.record_fault([], OTHER, [row("tests/x.py", True)])
        second = suite_record.record_fault(first, HEAD, [row("tests/b.py", True), row("tests/a.py", True)])
        third = suite_record.record_fault(second, HEAD, [row("tests/c.py", True),
                                                        row("tests/d.py", False, documents="old")])
        self.assertEqual(third, [{"proof": HEAD, "failed": ["tests/c.py"]},
                                 {"proof": OTHER, "failed": ["tests/x.py"]}])
        self.assertEqual(suite_record.dump_catches(third),
                         f'[\n{{"proof": "{HEAD}", "failed": ["tests/c.py"]}},\n\n'
                         f'{{"proof": "{OTHER}", "failed": ["tests/x.py"]}}\n]\n')
        self.assertEqual(suite_record.load_catches(suite_record.dump_catches(third)), third)
        self.assertEqual(suite_record.dump_catches([]), "[]\n")
        self.assertEqual(suite_record.record_fault(third, "c" * 40, [row("tests/d.py", False)]), third)

    def test_the_suite_line_gives_the_sums_rounded_for_display_or_says_there_is_no_record(self):
        base = {"tests/old.py": 0.04, "tests/same.py": 10.0, "tests/edit.py": 20.04, "tests/gone.py": 3.04}
        head = {"tests/same.py": 10.0, "tests/edit.py": 21.0, "tests/new.py": 0.04, "tests/new2.py": 0.04}
        head["tests/old.py"] = 0.04
        self.assertEqual(
            suite_record.suite_line(base, head, ["tests/edit.py"], SEP),
            "Suite time: 33.1 s before, 31.1 s after; tests added 0.1 s, changed 21.0 s, removed 3.0 s.")
        self.assertEqual(suite_record.suite_line(None, head, [], SEP),
                         "Suite time: no record at the merge base; 31.1 s after.")

    def test_the_hand_off_file_is_written_whole_and_read_back_or_refused(self):
        result = {"verdict": "proved", "tests": [row("tests/a.py", True)]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kept" / "branch.json"
            self.assertIsNone(suite_record.read_proof(path))
            suite_record.write_proof(path, HEAD, result)
            self.assertEqual(suite_record.read_proof(path),
                             {"verdict": "proved", "head": HEAD, "tests": result["tests"]})
            suite_record.write_proof(path, OTHER, {"verdict": "passing", "tests": []})
            self.assertEqual(suite_record.read_proof(path)["head"], OTHER)
            path.write_text(json.dumps({"verdict": "proved", "head": "short", "tests": []}), encoding="utf-8")
            self.assertIsNone(suite_record.read_proof(path))
            path.write_text("not json", encoding="utf-8")
            self.assertIsNone(suite_record.read_proof(path))


if __name__ == "__main__":
    unittest.main()
