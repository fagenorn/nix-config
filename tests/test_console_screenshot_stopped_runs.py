"""The `stopped-runs` console screenshot: three runs stopped for the owner's decision, of a closed, an open and an unknown issue (#2357).

The stand-in tracker reads the first issue closed and the second open and does not know the third, so the started console draws run lines
for the open and the unknown issue only and no stop card.
Run: just agent-workflow-tests
"""
import tempfile
import time
import unittest
from pathlib import Path

from . import console_screenshot_stand_ins as stand_ins, console_screenshots as shots
from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # a fixture console started over a seeded engine-runs root


class StoppedRunsShotTest(unittest.TestCase):
    def test_the_stopped_runs_shot_shows_the_open_and_unknown_runs_and_not_the_closed_one(self) -> None:
        self.assertIn("stopped-runs", shots.STATES)
        with tempfile.TemporaryDirectory() as tmp:
            now_s = time.time()
            svc = shots.start_service(shots.build_fixture(Path(tmp), "stopped-runs", now_s), now_s, [])
            try:
                derived = support.published_view(svc)
            finally:
                svc.close()
        (web,) = [e for e in derived["entries"] if e["project_id"] == shots.PROJECTS[0]]
        self.assertEqual(sorted(run["issue"] for run in web["engine_runs"]),
                         [stand_ins.OPEN_ISSUE, stand_ins.UNKNOWN_ISSUE])
        self.assertEqual({run["text"] for run in web["engine_runs"]}, {"its manager is working on it"})
        self.assertEqual([i for i in derived["inbox"]["open"] if i["reason"] == "stopped_run"], [])


if __name__ == "__main__":
    unittest.main()
