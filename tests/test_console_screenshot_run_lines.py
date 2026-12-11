"""The `project-run-lines` console screenshot: one project's run lines, a run stopped at a stop of each kind, a moving run and done runs (#2453),
a run stopped with its manager for days and a run with an unread answer (#2603).

The stand-in tracker reads every one of those issues open, so the started console draws a line for each, and the shot's picture is the lead's
before and after look: a base console draws the old "stopped at ..." lines.
Run: just agent-workflow-tests
"""
import tempfile
import time
import unittest
from pathlib import Path

from . import console_screenshot_run_lines as run_lines, console_screenshots as shots
from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # a fixture console started over a seeded engine-runs root

# What each seeded run reads, from the five statements the issue names (#2453).
STOP_STATEMENTS = {"stopped-by-request": "held on request", "land-contended": "waiting for its turn",
                   "awaiting-look": "needs you", "hold": "its manager is working on it",
                   "close-out": "its manager is working on it", "plan-refused": "its manager is working on it",
                   "ineligible": "its manager is working on it"}


class RunLinesShotTest(unittest.TestCase):
    def test_the_run_lines_shot_seeds_one_run_of_each_who(self) -> None:
        self.assertIn("project-run-lines", shots.STATES)
        with tempfile.TemporaryDirectory() as tmp:
            now_s = time.time()
            svc = shots.start_service(shots.build_fixture(Path(tmp), "project-run-lines", now_s), now_s, [])
            try:
                derived = support.published_view(svc)
            finally:
                svc.close()
        (web,) = [e for e in derived["entries"] if e["project_id"] == shots.PROJECTS[0]]
        runs = {run["issue"]: run for run in web["engine_runs"]}
        self.assertEqual({run["who"] for run in runs.values()}, {"request", "turn", "you", "manager", "done"})
        for stop, text in STOP_STATEMENTS.items():
            with self.subTest(stop=stop):
                self.assertEqual(runs[run_lines.STOP_ISSUES[stop]]["text"], text)
        # The first look run has a card (the seeded check on its issue), the second has none: only the first reads needs you (#2453).
        self.assertEqual(runs[run_lines.CARDED_ISSUE]["who"], "you")
        self.assertEqual((runs[run_lines.UNCARDED_ISSUE]["who"], runs[run_lines.UNCARDED_ISSUE]["text"]),
                         ("manager", "its manager is working on it"))
        self.assertEqual(runs[run_lines.MOVING_ISSUE]["text"], "its manager is working on it, building")
        # A run stopped with its manager for days says since when; one stopped today and the moving run keep their words (#2603).
        stale = runs[run_lines.STALE_ISSUE]
        self.assertEqual((stale["text"], stale["who"], stale["since"] is not None), ("stopped, with its manager, since", "manager", True))
        self.assertIsNone(runs[run_lines.STOP_ISSUES["hold"]]["since"])
        unread = runs[run_lines.UNREAD_ISSUE]
        self.assertEqual((unread["text"], unread["since"], unread["unread"]),
                         ("its manager is working on it", None, "an answer given to it was not taken up"))
        for run in runs.values():
            with self.subTest(issue=run["issue"]):
                self.assertNotRegex(run["text"] + (run["unread"] or ""), r"(?i)\byour\b")
        self.assertEqual([runs[issue]["text"] for issue in run_lines.DONE_ISSUES], ["done"] * len(run_lines.DONE_ISSUES))
        self.assertGreaterEqual(len(run_lines.DONE_ISSUES), 3)
        self.assertEqual(len(runs), len(STOP_STATEMENTS) + 4 + len(run_lines.DONE_ISSUES))
        self.assertEqual([run["text"] for run in runs.values() if "stopped at" in run["text"]], [])


if __name__ == "__main__":
    unittest.main()
