"""`suite_refresh` over fixture shard reports, timings files and a main record (issue 2549, slice 1).

`RefreshTest` runs the module's commands on fixture files in a temporary checkout and reads the files they write
and the lines they print.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import suite_refresh

TIER = "fast"  # in-process commands over small temporary files


def report(*rows: tuple[str, float]) -> dict:
    return {"version": 1, "timings": [{"member": member, "seconds": seconds, "passed": True}
                                      for member, seconds in rows]}


class RefreshTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        self.root = self.work / "checkout"
        for name in ("a", "cases", "kept", "other", "only_committed", "slow_main", "new_member"):
            self.write(self.root / "tests" / f"{name}.py", "")

    def write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def json_file(self, name: str, value: object) -> str:
        return str(self.write(self.work / name, json.dumps(value)))

    def run_main(self, *argv: str, **kwargs) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = suite_refresh.main([*argv, "--root", str(self.root)], **kwargs)
        return code, out.getvalue()

    def read(self, path: str | Path) -> dict:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def test_every_report_member_is_written_at_its_measured_seconds_and_only_a_main_measured_member_the_refresh_loses_fails_the_check(self):
        base = self.json_file("base.json", {"tests/a.py": 1.0, "tests/cases.py": 99.0, "tests/stale.py": 5.0,
                                            "tests/kept.py": 7.0, "tests/other.py::X": 3.0})
        first = self.json_file("r1.json", report(("tests/a.py", 12.5), ("tests/cases.py::One", 20.0),
                                                 ("tests/slow_main.py", 31.0)))
        second = self.json_file("r2.json", report(("tests/cases.py::Two", 15.0), ("tests/removed.py", 40.0)))
        refreshed = str(self.work / "refreshed.json")

        code, _ = self.run_main("refresh", "--timings", base, "--report", first, "--report", second,
                                "--out", refreshed)
        self.assertEqual(code, 0)
        expected = {"tests/a.py": 12.5, "tests/cases.py::One": 20.0, "tests/cases.py::Two": 15.0,
                    "tests/cases.py": 35.0, "tests/slow_main.py": 31.0, "tests/kept.py": 7.0,
                    "tests/other.py::X": 3.0}
        with self.subTest("every report member at its measured seconds, a case's file row summed"):
            self.assertEqual(self.read(refreshed), expected)
        with self.subTest("sorted, one row per line"):
            lines = Path(refreshed).read_text(encoding="utf-8").splitlines()
            rows = [line for line in lines if line.strip().startswith('"')]
            self.assertEqual(len(rows), len(expected))
            self.assertEqual([row.split('"')[1] for row in rows], sorted(expected))

        with self.subTest("the overlay keeps a committed row the refreshed file lacks and drops a gone file's"):
            committed = self.json_file("committed.json", {"tests/a.py": 1.0, "tests/only_committed.py": 4.0,
                                                          "tests/gone.py": 9.0})
            overlaid = str(self.work / "overlaid.json")
            code, _ = self.run_main("overlay", "--base", committed, "--over", refreshed, "--out", overlaid)
            self.assertEqual(code, 0)
            self.assertEqual(self.read(overlaid), {**expected, "tests/only_committed.py": 4.0})

        record = self.work / "record"
        code, _ = self.run_main("record", "--base", base, "--report", first, "--report", second,
                                "--timings", refreshed, "--out", str(record))
        self.assertEqual(code, 0)
        with self.subTest("the main record layout"):
            self.assertEqual(self.read(record / "base.json"), self.read(base))
            self.assertEqual(self.read(record / "timings.json"), expected)
            self.assertEqual(self.read(record / "reports" / "1.json"), self.read(first))
            self.assertEqual(self.read(record / "reports" / "2.json"), self.read(second))

        schedule = self.json_file("schedule.json", expected)
        branch = self.json_file("branch.json", report(("tests/a.py", 12.5)))

        def without(member: str):
            def stub(base_timings, reports, exists):
                rows = suite_refresh.refresh(base_timings, reports, exists)
                rows.pop(member)
                return rows
            return stub

        def below_half(base_timings, reports, exists):
            rows = suite_refresh.refresh(base_timings, reports, exists)
            rows["tests/slow_main.py"] = 10.0
            return rows

        drift = ("drift", "--timings", schedule, "--report", branch, "--main", str(record), "--fail")
        with self.subTest("a main member the refresh drops fails the check and is named"):
            code, text = self.run_main(*drift, refresh=without("tests/slow_main.py"))
            self.assertEqual(code, 1)
            self.assertIn("tests/slow_main.py", text)
        with self.subTest("a main member recorded below half its time fails the check"):
            code, text = self.run_main(*drift, refresh=below_half)
            self.assertEqual(code, 1)
            self.assertIn("tests/slow_main.py", text)
        with self.subTest("a stub's loss does not fail without --fail"):
            code, text = self.run_main(*drift[:-1], refresh=without("tests/slow_main.py"))
            self.assertEqual(code, 0)
            self.assertIn("tests/slow_main.py", text)
        with self.subTest("the real refresh over the record is clean, and the removed file is printed"):
            code, text = self.run_main(*drift)
            self.assertEqual(code, 0)
            self.assertIn("tests/removed.py", text)
            self.assertIn("removed", text)
            self.assertNotIn("tests/slow_main.py", text)

        with self.subTest("a branch's new 31 s member is printed and never fails"):
            new = self.json_file("new.json", report(("tests/new_member.py", 31.0), ("tests/a.py", 12.5)))
            code, text = self.run_main("drift", "--timings", schedule, "--report", new, "--main", str(record),
                                       "--fail")
            self.assertEqual(code, 0)
            self.assertIn("tests/new_member.py", text)
            self.assertIn("not yet measured on main", text)
            self.assertNotIn("tests/a.py", text)

        for label, main in (("missing", self.work / "no_such_record"), ("empty", self.work / "empty")):
            with self.subTest(f"a {label} record says so and exits 0"):
                main.parent.mkdir(exist_ok=True)
                if label == "empty":
                    main.mkdir(exist_ok=True)
                code, text = self.run_main("drift", "--timings", schedule, "--report", branch, "--main", str(main),
                                           "--fail")
                self.assertEqual(code, 0)
                self.assertIn("no green main run has been refreshed", text)

        with self.subTest("a malformed record is a usage error"):
            broken = self.work / "broken"
            self.write(broken / "base.json", "not json")
            code, _ = self.run_main("drift", "--timings", schedule, "--report", branch, "--main", str(broken),
                                    "--fail")
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
