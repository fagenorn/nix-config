"""A manager's request records what it waited for, and a slow one is named on stderr (#2473).

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import re
import threading
import time
import unittest

from agent_tools.console import service

from . import console_test_support as support
from .test_console_briefs import GOAL_TEXT, JSON, PARTS
from .test_console_reports import REPORT, REPORT_PATH
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log
HOLD_SECONDS = 2.2
SLOW_LINE = re.compile(
    r"^console: slow_request (?P<path>\S+) wait=(?P<wait>[0-9.]+) held=(?P<held>[0-9.]+) "
    r"peer=(?P<peer>[0-9.]+)$", re.MULTILINE)


class RequestTimingTest(Case):
    def started(self, svc):
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        return sid, secret

    def test_a_manager_write_held_behind_the_lock_logs_its_wait_hold_and_caller_check(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start()
        sid, secret = self.started(svc)
        body = json.dumps({"sprint_id": sid, "secret": secret, "report": REPORT}).encode()
        holding, release = threading.Event(), threading.Event()

        def hold():
            with svc._ingest:
                holding.set()
                release.wait(HOLD_SECONDS)

        holder = threading.Thread(target=hold)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            holder.start()
            self.assertTrue(holding.wait(5))
            status, _, answer = support.post_page(svc.address, REPORT_PATH, JSON, body)
            holder.join()
        self.assertEqual(status, 200, answer)
        lines = [m for m in SLOW_LINE.finditer(errors.getvalue())]
        self.assertEqual([m["path"] for m in lines], [REPORT_PATH], errors.getvalue())
        self.assertGreaterEqual(float(lines[0]["wait"]), 2.0)
        self.assertLess(float(lines[0]["held"]), 1.0)


if __name__ == "__main__":
    unittest.main()
