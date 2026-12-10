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

NOT_BROWSER = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n"


def tier_root(root: Path, **files: str) -> None:
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("")
    (root / "tests" / "console_browser.py").write_text(HELPER)
    for name, source in files.items():
        (root / "tests" / f"test_console_{name}.py").write_text(source)


class RetryTest(unittest.TestCase):
    def tier(self, **files: str):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        tier_root(root, **files)
        marker = root / "marker"
        report = root / "report.json"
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
        self.assertEqual(set(report["files"][0]), {"file", "passed", "seconds", "retried", "retry_reason"})

    def test_a_file_failing_on_an_assertion_runs_once_and_fails_the_tier(self):
        code, out, report, _ = self.tier(wrong=WRONG)
        self.assertEqual(code, 1, out)
        self.assertNotIn("browser-tier: retry", out)
        self.assertEqual(report["retries"], 0)
        self.assertEqual([(r["passed"], r["retried"], r["retry_reason"]) for r in report["files"]],
                         [(False, False, None)])


if __name__ == "__main__":
    unittest.main()
