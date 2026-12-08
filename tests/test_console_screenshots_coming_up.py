"""The picture run seeds its `coming-up` state: one check the owner can act on, and a check and a decision that are not ready."""
import tempfile
import time
import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshots as shots

TIER = "fast"


class ComingUpStateTest(unittest.TestCase):
    def test_the_state_is_named_and_seeds_one_ready_check_and_a_check_and_a_decision_blocked_by_a_running_sprints_issue(self) -> None:
        self.assertIn("coming-up", shots.STATES)
        with tempfile.TemporaryDirectory() as tmp:
            fixture = shots.build_fixture(Path(tmp).resolve(), "coming-up", time.time())
            log = shots.EventLog(fixture.store)
            try:
                events = log.events()
            finally:
                log.close()
        seen = {e.payload["issue"]: e.payload for e in events if e.kind == "inbox.seen"}
        sprint = [e.payload for e in events if e.kind == "sprint.reported"]
        (blocker,) = {n for p in seen.values() for n in p.get("blocked_by", [])}
        self.assertEqual(len([p for p in seen.values() if not p.get("blocked_by")]), 1)
        blocked = [p for p in seen.values() if p.get("blocked_by")]
        self.assertEqual([p["blocked_by"] for p in blocked], [[blocker]] * 2)
        self.assertEqual(sorted(p["reason"] for p in blocked), ["decision", "verify-ask"])
        (decision,) = [p for p in blocked if p["reason"] == "decision"]
        self.assertEqual(decision["questions"][0]["options"], ["80", "8080"])
        self.assertEqual([r["report"]["issues"][0]["issue"] for r in sprint], [blocker])


if __name__ == "__main__":
    unittest.main()
