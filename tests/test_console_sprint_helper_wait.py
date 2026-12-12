"""`sprint report` with a typed wait on a helper: accepted within 30 minutes, refused further or naming none.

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

REASON = "the check of the importer change"
RUN = "2490-20261212T101500Z-ab12"


class HelperWaitReportTest(Case):
    open, goal, port, files, reports = (
        commands.SprintCommandTest.open, commands.SprintCommandTest.goal,
        commands.SprintCommandTest.port, commands.SprintCommandTest.files,
        commands.SprintCommandTest.reports)

    def send(self, svc, sid, secret, path, report):
        path.write_text(json.dumps(report))
        return run_sprint("report", "--sprint", sid, "--secret-file", secret, "--report-file", path,
                          "--port", self.port(svc))

    def test_a_helper_wait_is_accepted_within_30_minutes_and_refused_further_ahead_or_naming_no_helper(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, path = self.reports(svc, sid, REPORT)
        now = datetime.now(timezone.utc).replace(microsecond=0)

        def wait(minutes, helper):
            return {**REPORT, "wait_until": (now + timedelta(minutes=minutes)).isoformat(),
                    "wait_reason": REASON, **({} if helper is None else {"wait_helper": helper})}

        helper = {"kind": "delivery", "id": RUN}
        for report, text in (
                (wait(31, helper), "the report's wait on a helper is more than 30 minutes ahead"),
                (wait(25, {"kind": "delivery"}), None),
                (wait(25, {"id": RUN}), None),
                (wait(25, {"kind": "delivery", "id": "not-a-run"}), None),
                (wait(25, {"kind": "session", "id": "two words"}), None),
                (wait(25, {"kind": "agent", "id": RUN}), None),
                (wait(25, {**helper, "extra": 1}), None),
                ({**REPORT, "wait_helper": helper}, "the report's wait_helper needs a wait_until")):
            with self.subTest(report=report.get("wait_helper"), until=report.get("wait_until")):
                got = self.assert_unchanged(
                    svc, lambda: self.send(svc, sid, secret, path, report))
                none = ("the report's wait on a helper names no helper: give its kind, delivery or "
                        "session, and its id")
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (1, "", f"sprint: refused 409: {text or none}\n"))
        got = self.send(svc, sid, secret, path, wait(25, helper))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: report sent\n", ""))
        token = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        self.assertEqual(svc.recap(sid, token)["report"]["wait_helper"], helper)
        got = self.send(svc, sid, secret, path, wait(120, None))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: report sent\n", ""))
        self.assertNotIn("wait_helper", svc.recap(sid, token)["report"])
