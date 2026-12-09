"""The console rebuilds the page only when its inputs changed, and once a poll round for its clock texts (#2473).

Run: just agent-workflow-tests
"""
import json
import time
import unittest
from unittest import mock

from . import console_test_support as support
from .test_console_briefs import GOAL_TEXT
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log
ROUNDS = 3
MINUTE = 60
HOOK_MS = 1_794_000_000_000
IDLE_STEPS = ("poll_sessions", "poll_deliveries", "poll_engine_runs")
CAUSES = (*IDLE_STEPS, "hook", "clock")


def rebuilt(svc):
    return {cause: svc._rebuild_tally.get(cause, [0, 0.0])[0] for cause in CAUSES}


class IdleRebuildTest(Case):
    def test_idle_poll_rounds_and_an_unchanged_hook_do_not_rebuild_the_view(self):
        support.write_registry(self.registry, support.entries(2))
        now = [time.time() + 5]  # after the goal's stated time, which the log takes from its own clock
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600)
        svc.state_goal("owner/p01", GOAL_TEXT)
        for _ in range(2):  # the first readings are changes, and a choice noted after one is seen by the next
            for step in IDLE_STEPS:
                getattr(svc, step)()
        version, before = svc.version, rebuilt(svc)
        for _ in range(ROUNDS):
            for step in IDLE_STEPS:
                getattr(svc, step)()
            svc.poll_clock()
        with mock.patch.object(svc, "_fold"):  # a hook whose row changes nothing the view is derived from
            svc.ingest_hook(support.hook_body("other notification"), received_ms=HOOK_MS)
        after = rebuilt(svc)
        self.assertEqual({cause: after[cause] - before[cause] for cause in CAUSES},
                         {**dict.fromkeys(IDLE_STEPS, 0), "hook": 0, "clock": ROUNDS})
        self.assertEqual(svc.version, version)
        self.assertIn("goal set just now", json.dumps(support.published_view(svc)))
        now[0] += MINUTE
        svc.poll_clock()
        self.assertIn("goal set 1 min ago", json.dumps(support.published_view(svc)))
        self.assertEqual(svc.version, version + 1)
        svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
        self.assertEqual(rebuilt(svc)["hook"], after["hook"] + 1)  # a hook that changes a session still rebuilds


if __name__ == "__main__":
    unittest.main()
