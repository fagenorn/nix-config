"""The console rebuilds the page only when its inputs changed, and once a poll round for its clock texts (#2473).

Run: just agent-workflow-tests
"""
import json
import os
import time
import unittest
from unittest import mock

from agent_tools.console import service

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
RESET = 4_000_000_000


def reading(utilization, session_id="ses-1"):
    return json.dumps({"http_status": 200, "status": "allowed", "reset": RESET, "binding": "7d", "claim": "seven_day",
                       "account": "acc-1", "session_id": session_id,
                       "windows": {"7d": {"status": "allowed", "utilization": utilization, "reset": RESET}}}).encode()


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

    def test_under_continuous_writes_each_pass_starts_no_sooner_than_the_interval_after_the_last_one_ended(self):
        support.write_registry(self.registry, support.entries(2))
        mono, waits, starts, ends = [0.0], [], [], []
        pass_seconds = 1.7  # the measured pass cost (ADR-console-126)

        def wait(seconds):
            waits.append(seconds)
            mono[0] += seconds

        svc = self.start(rebuild_dispatch=None, rebuild_interval=service.REBUILD_INTERVAL_SECONDS,
                         monotonic=lambda: mono[0], rebuild_wait=wait, session_poll_seconds=3600)
        mono[0] += 10.0  # long after the startup passes, so the first pass is due at once
        waits.clear()
        real_derive = service.derive_view

        def seam(**kwargs):
            starts.append(mono[0])
            mono[0] += pass_seconds
            ends.append(mono[0])
            if len(starts) < 4:  # a write lands during each of the first three passes
                svc.ingest_hook(support.hook_body("session start", session_id=f"ses-{len(starts)}"), received_ms=HOOK_MS)
            return real_derive(**kwargs)

        with mock.patch.object(service, "derive_view", seam):
            svc.ingest_hook(support.hook_body("session start", session_id="ses-0"), received_ms=HOOK_MS)
            self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertEqual(service.REBUILD_INTERVAL_SECONDS, 1.5)
        self.assertEqual(len(starts), 4)
        self.assertEqual(waits, [service.REBUILD_INTERVAL_SECONDS] * 3)  # the full interval after each pass's end
        gaps = [later - earlier for earlier, later in zip(ends, starts[1:])]
        self.assertTrue(all(gap >= service.REBUILD_INTERVAL_SECONDS - 1e-9 for gap in gaps), gaps)
        self.assertEqual(svc._drawn, svc._marked)

    def test_a_repeated_account_reading_does_not_rebuild_and_a_changed_one_does(self):
        support.write_registry(self.registry, support.entries(2))
        work = self.store.parents[2] / "accounts/profiles/work"
        support.write_session(work / "sessions", pid=os.getpid(), session_id="ses-1",
                              cwd=str(self.store.parents[2]), status="busy")
        (work / ".credentials.json").write_text("cred-secret")
        svc = self.start(session_dirs=[work / "sessions"], profile_dirs=[work], session_poll_seconds=3600)
        self.assertEqual(len(svc.ingest_reading(reading(0.42))), 1)
        self.assertEqual(support.published_view(svc)["capacity"]["profiles"][0]["week_left"], 58)
        held = svc._capacity.readings["work"]
        version, marked, writes = svc.version, svc._marked, rebuilt_writes(svc)
        self.assertEqual(len(svc.ingest_reading(reading(0.42))), 1)  # stored and folded, not drawn again
        self.assertGreater(svc._capacity.readings["work"].seq, held.seq)
        self.assertEqual((svc.version, svc._marked, rebuilt_writes(svc)), (version, marked, writes))
        self.assertEqual(svc._drawn, svc._marked)
        for session_id in ("ses-2", "ses-1"):  # one account's sessions alternate equal readings (#2553)
            held = svc._capacity.readings["work"]
            self.assertEqual(len(svc.ingest_reading(reading(0.42, session_id))), 1)
            self.assertGreater(svc._capacity.readings["work"].seq, held.seq)  # still stored and folded
            self.assertEqual(svc._capacity.readings["work"].session_id, session_id)
            self.assertEqual((svc.version, svc._marked, rebuilt_writes(svc)), (version, marked, writes))
        svc.ingest_reading(reading(0.43))
        self.assertEqual((svc._marked, rebuilt_writes(svc)), (marked + 1, writes + 1))
        self.assertEqual(svc._drawn, svc._marked)
        self.assertGreater(svc.version, version)
        self.assertEqual(support.published_view(svc)["capacity"]["profiles"][0]["week_left"], 57)


def rebuilt_writes(svc):
    return svc._rebuild_tally.get("write", [0, 0.0])[0]


if __name__ == "__main__":
    unittest.main()
