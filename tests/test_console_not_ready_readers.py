"""A card that is not ready waits on nobody for the manager's waiting count and the digest's moments (#1805)."""
import unittest
from datetime import datetime, timezone

from agent_tools.console import sprints
from agent_tools.console.digest import SPRINT_STATE_MOMENT, moments
from agent_tools.console.event_log import BRIEF_APPROVED, BRIEF_SENT, GOAL_STATED, SPRINT_REPORTED, Event
from agent_tools.console.view import InboxRecord

from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_briefs import PARTS
from .test_console_digest import at
from .test_console_service import Case, clocks

TIER = "integration"
SID, GOAL = "a" * 16, "make the importer resumable"


def named_item(**fields):
    return {"project_id": "owner/p00", "issue": 12, "key": "k", "answered": False, **fields}


class NotReadyDigestTest(unittest.TestCase):
    def test_a_blocked_check_names_no_sprint_waiting_on_you(self):
        row = {"sprint_id": SID, "goal": GOAL}
        rows = [
            Event(1, at(1), GOAL_STATED, "owner/p00", row),
            Event(2, at(2), BRIEF_SENT, "owner/p00", {
                **row, "version": 1,
                "brief": {"done": "d", "excluded": ["x"], "slices": ["a"], "risks": ["r"], "asks": ["q"]}}),
            Event(3, at(3), BRIEF_APPROVED, "owner/p00", {**row, "version": 1}),
            Event(4, at(4), SPRINT_REPORTED, "owner/p00", {
                "sprint_id": SID, "goal": GOAL, "report": {
                    "status": "one slice is building", "phase": "running", "milestone": "Importer resumes",
                    "tracker_url": "https://github.com/owner/p00/milestone/3",
                    "issues": [{"issue": 12, "stage": "building"}], "inbox": [12], "next": "start the slice"}})]

        def said(item):
            found = moments(rows, {}, {("owner/p00", "k"): InboxRecord(item, at(0), at(0))})
            return [m.sentence for m in found if m.kind == SPRINT_STATE_MOMENT]

        self.assertEqual(said(named_item(blocked_by=[])),
                         [f"The sprint for owner/p00 changed to waiting on you: {GOAL}"])
        self.assertEqual(said(named_item(blocked_by=[40])), [])


class NotReadyWaitingTest(Case):
    def test_a_blocked_check_a_sprint_names_is_not_a_wait_on_the_owner(self):
        now = [datetime(2026, 11, 16, tzinfo=timezone.utc).timestamp()]
        item = {"key": "octo/p00#7/9001", "project_id": "owner/p00", "repo": "octo/p00",
                "issue": 7, "comment_id": 9001, "url": "https://example.test/7", "reason": "verify-ask",
                "kind": "manual-check", "question": "Read the hourly rows.", "questions": [], "items": [],
                "answers": ["passed", "failed", "note"], "answered": False, "held_work": 1,
                "blocking": [], "blocked_by": [40]}
        current = [item]
        svc = self.start(support.entries(1), tracker=lambda project_id, slug, *, cancelled: [current[0]],
                         slug_of=lambda root: "octo/p00", activity=lambda root: now[0], **clocks(now))
        sid = svc.state_goal("owner/p00", GOAL)
        secret = sprints.read_secret(self.store.with_name(sprints.SECRETS_DIR), sid)
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p00", sid, 1)
        svc.send_report(sid, secret, {
            "status": "one slice is queued", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/milestone/3",
            "issues": [{"issue": 7, "stage": "queued"}], "inbox": [], "next": "start the slice"})
        svc.poll_tracker()
        with svc._ingest:
            self.assertEqual(svc._waiting(svc._sprints[sid]), 0)
        current[0] = {**item, "blocked_by": []}
        svc.poll_tracker()
        with svc._ingest:
            self.assertEqual(svc._waiting(svc._sprints[sid]), 1)
        svc.close()


if __name__ == "__main__":
    unittest.main()
