"""Tests for `agent_tools.verification.test_record` (issue 2140): the timings and catches record formats.

Every case is pure: rows, faults and text in, rows, faults and text out. Expected values are written by hand.
"""

import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.verification import test_record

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
                  {"name": "tests/a.py", "passed": True, "seconds": 1.5},
                  {"name": "tests/new.py", "passed": True, "seconds": 0.25}]
        merged = test_record.merge_timings(recorded, report, lambda path: path != "tests/gone.py",
                                           separator=SEP, paths=("tests/test_*.py", "tests/*.py"))
        self.assertEqual(merged, {"tests/a.py": 1.5, "tests/b.py": 2.0, "tests/c.py": 4.0,
                                  "tests/new.py": 0.25, "other": 6.0})
        self.assertEqual(recorded["tests/a.py"], 1.0)
        self.assertEqual(test_record.dump_timings(merged),
                         '{\n"other": 6.0,\n"tests/a.py": 1.5,\n"tests/b.py": 2.0,\n'
                         '"tests/c.py": 4.0,\n"tests/new.py": 0.25\n}\n')
        self.assertEqual(test_record.load_timings(test_record.dump_timings(merged)), merged)

    def test_a_case_row_of_a_deleted_file_is_dropped_by_its_test_path(self):
        merged = test_record.merge_timings({"tests/gone.py::Case.test": 5.0, "tests/kept.py::Case.test": 1.0}, [],
                                           lambda path: path == "tests/kept.py", separator=SEP,
                                           paths=("tests/*.py",))
        self.assertEqual(merged, {"tests/kept.py::Case.test": 1.0})

    def test_a_fault_whose_failing_names_are_two_files_credits_neither_and_both_stay_uncaught(self):
        faults = test_record.record_fault([], HEAD, [row("tests/a.py", True), row("tests/b.py", True),
                                                      row("tests/c.py", False)])
        self.assertEqual(faults, [{"proof": HEAD, "failed": ["tests/a.py", "tests/b.py"]}])
        timings = {"tests/a.py": 2.0, "tests/b.py": 3.0, "tests/c.py": 1.0}
        self.assertEqual(test_record.alone_catchers(faults, set(timings), SEP), set())
        self.assertEqual(test_record.uncaught(timings, faults, SEP),
                         [("tests/b.py", 3.0), ("tests/a.py", 2.0), ("tests/c.py", 1.0)])

    def test_a_fault_whose_failing_names_are_two_cases_of_one_file_credits_that_file(self):
        faults = test_record.record_fault([], HEAD, [row("tests/a.py::T.one", True), row("tests/a.py::T.two", True),
                                                      row("tests/b.py::T.one", False)])
        timings = {"tests/a.py": 2.0, "tests/b.py": 3.0, "tests/a.pyc": 1.0}
        self.assertEqual(test_record.alone_catchers(faults, set(timings), SEP), {"tests/a.py"})
        self.assertEqual(test_record.uncaught(timings, faults, SEP), [("tests/b.py", 3.0), ("tests/a.pyc", 1.0)])
        later = test_record.record_fault(faults, OTHER, [row("tests/b.py::T.one", True)])
        self.assertEqual(test_record.uncaught(timings, later, SEP), [("tests/a.pyc", 1.0)])
        tied = {"tests/z.py": 1.0, "tests/y.py": 1.0}
        self.assertEqual(test_record.uncaught(tied, [], SEP), [("tests/y.py", 1.0), ("tests/z.py", 1.0)])

    def test_a_fault_replaces_the_earlier_fault_of_its_proof_and_is_written_sorted_one_per_line(self):
        first = test_record.record_fault([], OTHER, [row("tests/x.py", True)])
        second = test_record.record_fault(first, HEAD, [row("tests/b.py", True), row("tests/a.py", True)])
        third = test_record.record_fault(second, HEAD, [row("tests/c.py", True),
                                                        row("tests/d.py", False, documents="old")])
        self.assertEqual(third, [{"proof": HEAD, "failed": ["tests/c.py"]},
                                 {"proof": OTHER, "failed": ["tests/x.py"]}])
        self.assertEqual(test_record.dump_catches(third),
                         f'[\n{{"proof": "{HEAD}", "failed": ["tests/c.py"]}},\n'
                         f'{{"proof": "{OTHER}", "failed": ["tests/x.py"]}}\n]\n')
        self.assertEqual(test_record.load_catches(test_record.dump_catches(third)), third)
        self.assertEqual(test_record.dump_catches([]), "[]\n")
        self.assertEqual(test_record.record_fault(third, "c" * 40, [row("tests/d.py", False)]), third)

    def test_the_suite_line_gives_the_sums_rounded_for_display_or_says_there_is_no_record(self):
        base = {"tests/old.py": 0.04, "tests/same.py": 10.0, "tests/edit.py": 20.04, "tests/gone.py": 3.04}
        head = {"tests/same.py": 10.0, "tests/edit.py": 21.0, "tests/new.py": 0.04, "tests/new2.py": 0.04}
        head["tests/old.py"] = 0.04
        self.assertEqual(
            test_record.suite_line(base, head, ["tests/edit.py"], SEP),
            "Suite time: 33.1 s before, 31.1 s after; tests added 0.1 s, changed 21.0 s, removed 3.0 s.")
        self.assertEqual(test_record.suite_line(None, head, [], SEP),
                         "Suite time: no record at the merge base; 31.1 s after.")

    def test_the_hand_off_file_is_written_whole_and_read_back_or_refused(self):
        result = {"verdict": "proved", "tests": [row("tests/a.py", True)]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kept" / "branch.json"
            self.assertIsNone(test_record.read_proof(path))
            test_record.write_proof(path, HEAD, result)
            self.assertEqual(test_record.read_proof(path),
                             {"verdict": "proved", "head": HEAD, "tests": result["tests"]})
            test_record.write_proof(path, OTHER, {"verdict": "passing", "tests": []})
            self.assertEqual(test_record.read_proof(path)["head"], OTHER)
            path.write_text(json.dumps({"verdict": "proved", "head": "short", "tests": []}), encoding="utf-8")
            self.assertIsNone(test_record.read_proof(path))
            path.write_text("not json", encoding="utf-8")
            self.assertIsNone(test_record.read_proof(path))


if __name__ == "__main__":
    unittest.main()
