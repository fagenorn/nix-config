"""The console suites' published-view read waits for the republish of a reading it follows.

Run: just agent-workflow-tests
"""
import json
import tempfile
import unittest
from pathlib import Path

from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # the case starts the console's loopback service

NOW = 1794000000
RESET = 1794816000
READING = {"http_status": 200, "status": "allowed", "reset": RESET, "binding": "7d",
           "claim": "seven_day", "account": "acc-1", "session_id": "ses-1",
           "windows": {"7d": {"status": "allowed", "utilization": 0.42, "reset": RESET}}}


class PublishedViewTest(unittest.TestCase):
    def test_a_read_after_a_reading_row_sees_the_view_the_reading_published(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        store = root / "state/console/events.sqlite3"
        registry = root / "state/fleet/registry.json"
        work = root / "accounts/profiles/work"
        support.write_session(work / "sessions", pid=1, session_id="ses-1",
                              cwd=str(root), status="busy")
        (work / ".credentials.json").write_text("cred-secret")
        svc = support.service(self, store, registry, session_dirs=[work / "sessions"],
                              profile_dirs=[work], clock=lambda: NOW, session_poll_seconds=3600)
        with support.hold_the_publish(svc, "capacity.reading"):
            support.post_reading(svc.address, json.dumps(READING).encode())
            support.wait_rows(store, "capacity.reading", 1)
            view = support.published_view(svc)
        self.assertEqual([(e["profile"], e["state"]) for e in view["capacity"]["profiles"]],
                         [("work", "ok")])


if __name__ == "__main__":
    unittest.main()
