"""Retention keeps an open person check's whole history, so its handoff clock survives (#2276)."""
import dataclasses
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_tools.console import event_log, held_checks
from agent_tools.console.event_log import EventLog
from agent_tools.console.view import inbox_records

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import A, R, reported, started

TIER = "fast"

DAY0 = datetime(2026, 8, 1, 10, 0, tzinfo=timezone.utc)
LOGIN = "c1@example.com"
SPRINT = dataclasses.replace(reported(started(A), R, issues=((7, "building"),)), started_by=LOGIN)


def stamp(days):
    return (DAY0 + timedelta(days=days)).isoformat(timespec="microseconds")


def millis(days):
    return int((DAY0 + timedelta(days=days)).timestamp() * 1000)


def sprint_of(project_id, issue):
    return SPRINT


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = stamp(0)
        self.log = EventLog(Path(self.tmp.name) / "console" / "events.sqlite3", clock=lambda: self.now)
        self.addCleanup(self.log.close)

    def check(self, **extra):
        return {"key": "owner/p00/7", "project_id": "owner/p00", "issue": 7, "version": "v1",
                "reason": "verify-ask", "kind": "manual-check", "answers": ["passed", "failed", "note"],
                "answered": False, **extra}

    def append(self, days, kind, payload):
        self.now = stamp(days)
        self.log.append([(kind, "owner/p00", payload)])

    def retain_at(self, days):
        self.now = stamp(days)
        return self.log.retain()

    def test_an_open_person_check_keeps_its_first_ready_row_past_the_cutoff(self):
        self.append(0, "inbox.seen", self.check())
        self.append(1, "inbox.changed", self.check(version="v2"))
        self.retain_at(95)
        record = inbox_records(self.log.events())[("owner/p00", "owner/p00/7")]
        self.assertEqual(record.ready_since, stamp(0))
        self.assertIsNone(held_checks.addressee(record, sprint_of, millis(95)))

    def test_the_same_rows_answered_leave_no_row_of_the_key(self):
        self.append(0, "inbox.seen", self.check())
        self.append(1, "inbox.changed", self.check(version="v2", answered=True))
        self.retain_at(95)
        self.assertEqual(self.log.events(), [])

    def test_a_gone_or_unregistered_or_other_kind_check_is_not_kept(self):
        self.append(0, "inbox.seen", self.check())
        self.append(1, "inbox.gone", {"key": "owner/p00/7"})
        self.append(0, "inbox.seen", self.check(key="k2", kind="act"))
        self.append(0, "inbox.seen", self.check(key="k3"))
        self.append(1, "project.unregistered", {"root": "/srv/p00"})
        self.retain_at(95)
        self.assertEqual([e for e in self.log.events() if e.kind.startswith("inbox.")], [])

    def test_a_check_that_went_and_came_back_keeps_only_its_second_lifetime(self):
        review = self.check(key="owner/p00#7/ac1", reason="owner-review", kind="owner-review",
                            answers=["passed", "note"])
        self.append(0, "inbox.seen", review)
        self.append(1, "inbox.gone", {"key": review["key"]})
        self.append(93, "inbox.seen", review)
        key = ("owner/p00", review["key"])
        before = inbox_records(self.log.events())[key]
        self.assertEqual(before.ready_since, stamp(93))
        self.retain_at(94)
        record = inbox_records(self.log.events())[key]
        self.assertEqual(record.ready_since, stamp(93))
        self.assertEqual(held_checks.addressee(record, sprint_of, millis(94)), LOGIN)

    def test_a_pass_over_many_old_open_checks_costs_what_the_log_holds_not_its_square(self):
        count = 500
        self.log.append([("inbox.seen", "owner/p00", self.check(key=f"owner/p00/{n}", issue=n))
                         for n in range(count)])
        self.now = stamp(95)
        steps = [0]

        def tick():
            steps[0] += 1000
            return 0

        self.log._connection.set_progress_handler(tick, 1000)
        self.log.retain()
        self.log._connection.set_progress_handler(None, 0)
        # Measured: about 210 SQLite steps a row grouped, about 5,400 a row (and doubling with the log) correlated.
        self.assertLess(steps[0], 600 * count)
        self.assertEqual(len([e for e in self.log.events() if e.kind == "inbox.seen"]), count)

    def test_the_retained_kinds_are_the_person_kinds(self):
        self.assertEqual(event_log.PERSON_CHECK_KINDS, held_checks.PERSON_KINDS)


if __name__ == "__main__":
    unittest.main()
