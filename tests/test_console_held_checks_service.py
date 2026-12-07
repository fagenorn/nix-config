"""The service keeps reading a project that holds an open check that needs a person (#2276).

Run: just agent-workflow-tests
"""
import json
import unittest
from datetime import datetime, timezone

from agent_tools.console import event_log
from agent_tools.console.event_log import EventLog

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_tracker import Case, Scripted

TIER = "integration"  # a live console service and its sqlite log

DAY = 86_400
PROJECT = "owner/p00"
SPRINT = "a" * 16
GOAL = "make the importer resumable"
COLLEAGUE = "c1@example.com"
CHECK = {"key": "octo/p00#7/ac1", "project_id": PROJECT, "repo": "octo/p00", "issue": 7, "comment_id": 11,
         "url": "https://github.com/octo/p00/issues/7#issuecomment-11", "reason": "verify-ask",
         "kind": "manual-check", "question": "Read the hourly rows.", "questions": [], "items": [],
         "answers": ["passed", "failed", "note"], "answered": False, "held_work": 1, "blocking": [],
         "version": "v1"}
APPROVAL = {**CHECK, "key": "octo/p00#7/pay", "kind": "approval", "answers": ["approve", "note"]}


class HeldChecksServiceTest(Case):
    def setUp(self):
        super().setUp()
        self.now = [datetime(2026, 11, 12, 10, 0, tzinfo=timezone.utc).timestamp()]

    def stamp(self):
        return datetime.fromtimestamp(self.now[0], timezone.utc).isoformat(timespec="microseconds")

    def started(self):
        """A sprint of the project, started by a colleague, whose report names issue 7."""
        row = {"sprint_id": SPRINT, "goal": GOAL}
        brief = {"done": "d", "excluded": ["x"], "slices": ["a"], "risks": ["r"], "asks": ["q"]}
        report = {"status": "one slice is building", "phase": "running", "milestone": "Importer resumes",
                  "tracker_url": "https://github.com/owner/p00/milestone/3",
                  "issues": [{"issue": 7, "stage": "landed"}, {"issue": 8, "stage": "building"}],
                  "inbox": [], "next": "start the resume slice"}
        EventLog(self.store, clock=self.stamp).append([
            (event_log.GOAL_STATED, PROJECT, {**row, "by": COLLEAGUE}),
            (event_log.BRIEF_SENT, PROJECT, {**row, "version": 1, "brief": brief}),
            (event_log.BRIEF_APPROVED, PROJECT, {**row, "version": 1}),
            (event_log.SPRINT_REPORTED, PROJECT, {**row, "report": report})])

    def service(self, tracker):
        self.started()
        return self.open(tracker, clock=lambda: self.now[0], log_clock=self.stamp, activity=lambda root: None)

    def test_a_tracker_answer_on_an_idle_project_during_the_three_days_reaches_no_owner(self):
        tracker = Scripted([CHECK], [{**CHECK, "answered": True}])
        svc = self.service(tracker)
        svc.poll_tracker()
        self.assertEqual(len(tracker.calls), 1)
        self.now[0] += 2 * DAY
        svc.poll_tracker()
        self.assertEqual(len(tracker.calls), 2)
        self.now[0] += DAY + 60
        svc._publish()
        shown = json.loads(svc.view_bytes)
        held = [i for part in ("open", "coming_up") for i in shown["inbox"][part]
                if i.get("reason") == "held_checks"]
        self.assertEqual(held, [])
        self.assertNotIn(CHECK["key"], [i["key"] for i in shown["inbox"]["open"]])
        answered = [i for i in shown["inbox"]["answered"] if i["key"] == CHECK["key"]]
        self.assertEqual([i["answered"] for i in answered], [True])

    def test_a_project_with_no_open_person_check_is_not_read_when_idle(self):
        tracker = Scripted([APPROVAL])
        svc = self.service(tracker)
        svc.poll_tracker()
        self.now[0] += 2 * DAY
        svc.poll_tracker()
        self.assertEqual(len(tracker.calls), 1)


if __name__ == "__main__":
    unittest.main()
