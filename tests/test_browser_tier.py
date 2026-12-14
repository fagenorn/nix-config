"""The browser tier runner of `agent_tools.delivery.browser_tier` (#2586).

Measures which console test files it runs, the one retry after a playwright timeout or launch error,
that an assertion failure is never retried, and the report it writes, over fixture files in a
temporary root.

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import browser_tier
from agent_tools.delivery.cleanup_issue import Issue

TIER = "fast"  # it runs a few tiny fixture files in child processes

FLAKY = '''\
import os
import unittest
from pathlib import Path

from tests.console_browser import chromium_or_skip


class FlakyTest(unittest.TestCase):
    def test_it(self):
        chromium_or_skip(self)
        marker = Path(os.environ["FIXTURE_MARKER"])
        runs = int(marker.read_text()) if marker.exists() else 0
        marker.write_text(str(runs + 1))
        if os.environ.get("CONSOLE_REQUIRE_CHROMIUM") != "1":
            self.fail("the tier must set CONSOLE_REQUIRE_CHROMIUM=1")
        if runs == 0:
            raise TimeoutError("Page.goto: Timeout 30000ms exceeded")
'''

STUCK = '''\
import unittest

from tests.console_browser import chromium_or_skip


class StuckTest(unittest.TestCase):
    def test_it(self):
        chromium_or_skip(self)
        raise TimeoutError("Page.goto: Timeout 30000ms exceeded")
'''

WRONG = '''\
import unittest

from tests.console_browser import chromium_or_skip


class WrongTest(unittest.TestCase):
    def test_it(self):
        chromium_or_skip(self)
        self.assertEqual(1, 2)
'''

HELPER = '''\
import unittest


def chromium_or_skip(test: unittest.TestCase) -> None:
    """The fixture's helper: it never skips."""
'''

HELPER_PASSING = '''\
import unittest

from tests.console_browser import chromium_or_skip


class OkTest(unittest.TestCase):
    def test_it(self):
        chromium_or_skip(self)
'''

NOT_BROWSER = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n"


def tier_root(root: Path, **files: str) -> None:
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("")
    (root / "tests" / "console_browser.py").write_text(HELPER)
    for name, source in files.items():
        (root / "tests" / f"test_console_{name}.py").write_text(source)


def fixture_tier(case: unittest.TestCase, **files: str) -> tuple[Path, Path, Path]:
    """A temporary tier root holding `files`, with its marker and report paths, removed after `case`."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    tier_root(root, **files)
    return root, root / "marker", root / "report.json"


class RepositoryFilesTest(unittest.TestCase):
    def test_every_console_file_that_drives_chromium_through_a_base_class_is_run_by_the_tier(self):
        found = browser_tier.files(Path(__file__).resolve().parents[1])
        self.assertIn("tests/test_console_home_page.py", found)


class RetryTest(unittest.TestCase):
    def tier(self, **files: str):
        root, marker, report = fixture_tier(self, **files)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(
                "os.environ", {"FIXTURE_MARKER": str(marker)}):
            code = browser_tier.run(root, report)
        return code, out.getvalue(), json.loads(report.read_text()), marker

    def test_a_file_failing_on_a_browser_timeout_runs_once_more_and_the_retry_is_named_and_counted(self):
        code, out, report, marker = self.tier(flaky=FLAKY, plain=NOT_BROWSER)
        self.assertEqual(code, 0, out)
        self.assertEqual(marker.read_text(), "2")
        self.assertIn("browser-tier: retry tests/test_console_flaky.py: TimeoutError", out)
        self.assertEqual(out.count("browser-tier: retry"), 1)
        self.assertEqual(report["retries"], 1)
        self.assertEqual([(r["file"], r["passed"], r["retried"], r["retry_reason"]) for r in report["files"]],
                         [("tests/test_console_flaky.py", True, True, "TimeoutError")])
        self.assertEqual(set(report["files"][0]), {"file", "passed", "seconds", "retried", "retry_reason", "flaky"})
        self.assertTrue(report["files"][0]["flaky"])

    def test_a_file_failing_on_an_assertion_runs_once_and_fails_the_tier(self):
        code, out, report, _ = self.tier(wrong=WRONG)
        self.assertEqual(code, 1, out)
        self.assertNotIn("browser-tier: retry", out)
        self.assertEqual(report["retries"], 0)
        self.assertEqual([(r["passed"], r["retried"], r["retry_reason"]) for r in report["files"]],
                         [(False, False, None)])
        self.assertFalse(report["files"][0]["flaky"])

    def test_a_file_failing_on_both_tries_is_failing_and_never_counted_toward_a_flaky_filing_while_one_passing_on_its_retry_is(self):
        code, out, report, _ = self.tier(flaky=FLAKY, stuck=STUCK)
        self.assertEqual(code, 1, out)
        stuck, flaky = sorted(report["files"], key=lambda row: row["file"] != "tests/test_console_stuck.py")
        self.assertEqual((stuck["passed"], stuck["retried"], stuck["flaky"]), (False, True, False))
        self.assertEqual((flaky["passed"], flaky["retried"], flaky["flaky"]), (True, True, True))
        self.assertIn("browser-tier: failing tests/test_console_stuck.py: failed on both tries", out)
        self.assertNotIn("failing tests/test_console_flaky.py", out)
        with tempfile.TemporaryDirectory() as tmp:
            kept, history = Path(tmp) / "report.json", Path(tmp) / "history.json"
            kept.write_text(json.dumps(report))
            for _ in range(3):
                self.assertEqual(browser_tier.main(["history", "--report", str(kept), "--history", str(history)]), 0)
            runs = browser_tier.read_history(history)
            self.assertEqual(runs, [["tests/test_console_flaky.py"]] * 3)
            self.assertEqual(browser_tier.repeated(runs), ["tests/test_console_flaky.py"])


class NamedFilesTest(unittest.TestCase):
    """`run --files` runs only the named console browser files, in the given order (#2636)."""

    def tier(self, flags, **fixtures):
        root, marker, report = fixture_tier(self, **fixtures)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(
                "os.environ", {"FIXTURE_MARKER": str(marker)}):
            code = browser_tier.main(["run", "--root", str(root), "--report", str(report), *flags])
        rows = json.loads(report.read_text())["files"] if report.exists() else None
        return code, out.getvalue(), err.getvalue(), rows, marker

    def test_only_the_named_files_run_in_the_given_order_with_the_retry_and_the_report(self):
        # discovery order is flaky, stuck, wrong, wrong_ok: the request reverses the two it names
        code, out, _, rows, marker = self.tier(
            ["--files", "tests/test_console_wrong_ok.py", "tests/test_console_flaky.py"],
            flaky=FLAKY, wrong_ok=HELPER_PASSING, wrong=WRONG, stuck=STUCK)
        self.assertEqual(code, 0, out)
        self.assertEqual([row["file"] for row in rows],
                         ["tests/test_console_wrong_ok.py", "tests/test_console_flaky.py"])
        self.assertEqual(marker.read_text(), "2")
        self.assertIn("browser-tier: retry tests/test_console_flaky.py: TimeoutError", out)
        self.assertEqual(set(rows[1]), {"file", "passed", "seconds", "retried", "retry_reason", "flaky"})
        self.assertEqual([row["retried"] for row in rows], [False, True])
        self.assertNotIn("test_console_wrong.py", out)
        self.assertNotIn("test_console_stuck.py", out)

    def test_a_named_file_that_is_not_a_console_browser_test_file_is_refused_before_anything_runs(self):
        for bad in ("tests/test_console_plain.py", "tests/test_console_typo.py", "tests/other.py"):
            with self.subTest(bad=bad):
                code, out, err, rows, marker = self.tier(
                    ["--files", "tests/test_console_flaky.py", bad], flaky=FLAKY, plain=NOT_BROWSER)
                self.assertEqual(code, 2)
                self.assertIn(bad, err)
                self.assertEqual((out, rows), ("", None))
                self.assertFalse(marker.exists())

    def test_a_file_named_twice_runs_once_and_its_retry_is_the_only_second_run(self):
        code, out, _, rows, _ = self.tier(
            ["--files", "tests/test_console_stuck.py", "tests/../tests/test_console_stuck.py",
             "--files", "tests/test_console_stuck.py"], stuck=STUCK)
        self.assertEqual(code, 1, out)
        self.assertEqual([row["file"] for row in rows], ["tests/test_console_stuck.py"])
        self.assertEqual(out.count("browser-tier: retry"), 1)
        self.assertEqual(out.count("browser-tier: failing"), 1)

    def test_repeating_the_flag_adds_to_the_list_and_a_bad_name_in_any_occurrence_is_refused(self):
        code, out, _, rows, _ = self.tier(
            ["--files", "tests/test_console_wrong_ok.py", "--files", "tests/test_console_flaky.py"],
            flaky=FLAKY, wrong_ok=HELPER_PASSING)
        self.assertEqual(code, 0, out)
        self.assertEqual([row["file"] for row in rows],
                         ["tests/test_console_wrong_ok.py", "tests/test_console_flaky.py"])
        code, out, err, rows, marker = self.tier(
            ["--files", "tests/test_console_typo.py", "--files", "tests/test_console_flaky.py"], flaky=FLAKY)
        self.assertEqual(code, 2)
        self.assertIn("tests/test_console_typo.py", err)
        self.assertEqual((out, rows, marker.exists()), ("", None, False))

    def test_a_python_source_as_the_report_is_refused_and_the_source_is_left_alone(self):
        root, marker, _ = fixture_tier(self, flaky=FLAKY)
        source = root / "tests" / "test_console_flaky.py"
        before = source.read_text()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(
                "os.environ", {"FIXTURE_MARKER": str(marker)}):
            code = browser_tier.main(["run", "--root", str(root), "--report", str(source)])
        self.assertEqual(code, 2)
        self.assertIn(str(source), err.getvalue())
        self.assertEqual((out.getvalue(), source.read_text(), marker.exists()), ("", before, False))


A_FILE = "tests/test_console_a.py"
B_FILE = "tests/test_console_b.py"


class StubTracker:
    """The forge's open issues and the issues filed through it, with no network."""

    def __init__(self, issues=()):
        self.issues = list(issues)
        self.created = []

    def open_issues(self):
        return self.issues

    def trusted_writer(self):
        return True

    def create(self, title, body):
        self.created.append((title, body))
        return 100 + len(self.created)


class FlakyTest(unittest.TestCase):
    def filed(self, runs, issues=()):
        tracker = StubTracker(issues)
        out = browser_tier.file_flaky(tracker, runs)
        return tracker.created, out

    def test_a_file_retried_on_three_runs_in_a_row_is_filed_once_as_flaky(self):
        created, out = self.filed([[A_FILE, B_FILE], [A_FILE], [A_FILE, B_FILE]])
        self.assertEqual(len(created), 1)
        title, body = created[0]
        self.assertIn(A_FILE, title)
        self.assertIn(f"<!-- agent:browser-flaky v1 file={A_FILE} -->", body.splitlines())
        self.assertNotIn(B_FILE, title + body)
        self.assertEqual(out, [{"file": A_FILE, "action": "filed", "issue": 101}])

        # one of the three runs did not retry the file, or only two runs are kept: nothing is filed
        self.assertEqual(self.filed([[A_FILE], [], [A_FILE]])[0], [])
        self.assertEqual(self.filed([[A_FILE], [A_FILE]])[0], [])

        # an open flaky issue already names the file: nothing is filed, and another file's issue does not count
        marked = f"intro\n<!-- agent:browser-flaky v1 file={A_FILE} -->\n"
        created, out = self.filed([[A_FILE]] * 3, [Issue(7, marked)])
        self.assertEqual((created, out), ([], [{"file": A_FILE, "action": "open", "issue": 7}]))
        other = f"<!-- agent:browser-flaky v1 file={B_FILE} -->"
        self.assertEqual(len(self.filed([[A_FILE]] * 3, [Issue(8, other)])[0]), 1)

    def test_the_history_appends_this_runs_retried_files_and_keeps_the_last_three_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, history = Path(tmp) / "report.json", Path(tmp) / "kept" / "history.json"
            for retried in ([A_FILE], [], [B_FILE], [A_FILE, B_FILE]):
                report.write_text(json.dumps({"retries": len(retried), "files": [
                    {"file": A_FILE, "passed": True, "seconds": 1, "retried": A_FILE in retried, "flaky": A_FILE in retried,
                     "retry_reason": None},
                    {"file": B_FILE, "passed": True, "seconds": 1, "retried": B_FILE in retried, "flaky": B_FILE in retried,
                     "retry_reason": None}]}))
                self.assertEqual(browser_tier.main(["history", "--report", str(report),
                                                    "--history", str(history)]), 0)
            self.assertEqual(json.loads(history.read_text()), {"runs": [[], [B_FILE], [A_FILE, B_FILE]]})
            self.assertEqual(browser_tier.read_history(Path(tmp) / "none.json"), [])


if __name__ == "__main__":
    unittest.main()
