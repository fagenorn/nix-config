"""`sprint report` with a stated wait: its reason and its limit reach the manager in plain words.

Run: just agent-workflow-tests
"""
import json
from datetime import datetime, timedelta, timezone

from . import test_console_sprint_command as commands
from .test_console_reports import REPORT
from .test_console_sprint_command import run_sprint
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

REASON = "the daily verification workflow"


class SprintWaitTest(Case):
    open, goal, port, files, reports = (
        commands.SprintCommandTest.open, commands.SprintCommandTest.goal,
        commands.SprintCommandTest.port, commands.SprintCommandTest.files,
        commands.SprintCommandTest.reports)

    def test_a_wait_beyond_a_day_or_without_a_reason_is_refused_in_plain_words_and_nothing_is_stored(self):
        svc = self.open()
        sid = self.goal(svc)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        secret, path = self.reports(svc, sid, REPORT)
        for report, text in (
                ({**REPORT, "wait_until": (now + timedelta(hours=25)).isoformat(),
                  "wait_reason": REASON},
                 "the report's wait_until is more than 24 hours ahead"),
                ({**REPORT, "wait_until": (now + timedelta(hours=2)).isoformat()},
                 "the report's wait_until needs a wait_reason: "
                 "one line saying what the sprint waits for")):
            with self.subTest(text=text):
                path.write_text(json.dumps(report))
                got = self.assert_unchanged(svc, lambda: run_sprint(
                    "report", "--sprint", sid, "--secret-file", secret, "--report-file", path,
                    "--port", self.port(svc)))
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (1, "", f"sprint: refused 409: {text}\n"))

    def test_a_wait_with_its_reason_is_sent_and_recap_reads_it_back(self):
        svc = self.open()
        sid = self.goal(svc)
        until = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=2)
        secret_file, path = self.reports(
            svc, sid, {**REPORT, "wait_until": until.isoformat(), "wait_reason": REASON})
        got = run_sprint("report", "--sprint", sid, "--secret-file", secret_file,
                         "--report-file", path, "--port", self.port(svc))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: report sent\n", ""))
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        report = svc.recap(sid, secret)["report"]
        self.assertEqual((report["wait_until"], report["wait_reason"]),
                         (until.isoformat(), REASON))
