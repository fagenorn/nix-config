"""`sprint report` with a stated wait: its reason and its limit reach the manager in plain words.

Run: just agent-workflow-tests
"""
import json
from datetime import datetime, timedelta, timezone

from agent_tools.console import sprint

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


class ContractHelperWaitTest(Case):
    def test_the_contract_says_a_wait_on_a_helper_is_at_most_30_minutes_ahead_and_names_the_helper(self):
        text = run_sprint("contract").stdout
        rule = next(p for p in text.split("\n") if p.startswith("Optionally `wait_until`"))
        for phrase in (
                "A wait on a helper, ",
                "a background job or agent you started yourself",
                "`wait_until` at most 30 minutes ahead",
                "`wait_reason` that names the helper",
                "the check of the importer change",
                "a longer wait on a helper is made of fresh reports, each checking the helper first",
                "so a helper that has died is found within 30 minutes",
                "or on a helper (below)",
                "a quota reset, keeps the 24 hours"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rule)

    def test_the_contract_describes_the_typed_wait_on_a_helper(self):
        text = run_sprint("contract").stdout
        rule = " ".join(next(p for p in text.split("\n") if p.startswith("Optionally `wait_until`")).split())
        for phrase in (
                "`wait_helper`",
                '"kind": "delivery" | "session"',
                "the run id engine deliver names, or the session id",
                "`wait_until` at most 30 minutes ahead",
                "a helper found gone ends the wait and you are nudged"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rule)
        helped = " ".join(run_sprint("report", "--help").stdout.split())
        self.assertIn("wait_helper:", helped)
        self.assertIn('"kind": "delivery" | "session"', helped)

    def test_the_report_help_gives_the_30_minute_limit_for_a_helper(self):
        helped = " ".join(run_sprint("report", "--help").stdout.split())
        self.assertIn("at most 30 minutes for a wait on a helper you started", helped)

    def test_the_helper_example_wait_reason_the_owner_reads_is_in_plain_words(self):
        rule = next(p for p in run_sprint("contract").stdout.split("\n")
                    if p.startswith("Optionally `wait_until`"))
        example = "the check of the importer change"
        self.assertIn(f'"{example}"', rule)
        self.assertEqual([f.word for f in sprint.words_found(example)], [])
