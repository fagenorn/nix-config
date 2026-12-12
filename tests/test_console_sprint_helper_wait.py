"""`sprint report` with a typed wait on a helper: accepted within 30 minutes, refused further or naming none.

Run: just agent-workflow-tests
"""
import dataclasses
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.console import nudge
from agent_tools.console.engine_runs import EngineRuns

from . import test_console_idle_service as idle_service
from . import test_console_sprint_command as commands
from .test_console_reports import REPORT
from .test_console_engine_runs import DEAD, LIVE, make_run
from .test_console_sprint_command import run_sprint
from .test_console_sprint_engine import BASE, ROOT, engine_state
from .test_console_view import MIN, R, entry, idle_session, iso, line, session
from .test_console_revive_service import T0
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


def typed_wait(sprint_state, helper, until_ms=R + 25 * MIN):
    """The sprint with its report stating a typed wait on `helper` since the report itself, ending at `until_ms`."""
    report = dataclasses.replace(sprint_state.report, wait_until=iso(until_ms), wait_reason=REASON,
                                 wait_helper=helper, helper_since=iso(R))
    return dataclasses.replace(sprint_state, report=report)


class HelperWaitStateTest(unittest.TestCase):
    now = R + 12 * MIN

    def shown(self, helper, engine_runs=(), sessions=(idle_session,), now=None, until_ms=R + 25 * MIN):
        return entry(line(typed_wait(BASE, helper, until_ms), self.now if now is None else now,
                          sessions=list(sessions), engine_runs=list(engine_runs)))

    def test_the_published_row_carries_the_helper_its_liveness_and_the_waits_age(self):
        run = ("delivery", ROOT)
        live = self.shown(run, [engine_state("sprint-moving.jsonl", LIVE)])
        self.assertEqual(live["helper"], {"kind": "delivery", "name": REASON, "alive": True, "since": iso(R),
                                          "waited_text": "waited 12 min"})
        with self.subTest("the run's engine dies and it is polled again"):
            gone = self.shown(run, [engine_state("sprint-moving.jsonl", DEAD)])
            self.assertEqual((gone["helper"]["alive"], gone["helper"]["name"]), (False, REASON))
            self.assertNotEqual(gone["now_text"], "waiting until")
            self.assertNotEqual(gone["ball"], "waiting")
        with self.subTest("the same wait with no helper still reads waiting until"):
            untyped = self.shown(None, [engine_state("sprint-moving.jsonl", DEAD)])
            self.assertEqual((untyped["now_text"], untyped["ball"], untyped["helper"]), ("waiting until", "waiting", None))
        with self.subTest("a run the console has not seen reads unknown, and the wait holds"):
            unknown = self.shown(run)
            self.assertEqual((unknown["helper"]["alive"], unknown["now_text"]), (None, "waiting until"))
        with self.subTest("the helper is null once the wait's time has passed"):
            self.assertIsNone(self.shown(run, now=R + 26 * MIN)["helper"])
        with self.subTest("the helper is null for a sprint stating no wait"):
            self.assertIsNone(entry(line(BASE, self.now, sessions=[idle_session]))["helper"])

    def test_a_session_wait_reads_alive_while_the_session_works_and_gone_once_it_ends(self):
        helper = ("session", "h1")
        for state, alive in (("working", True), ("waiting_permission", True), ("idle", False), ("ended", False)):
            with self.subTest(state=state):
                got = self.shown(helper, sessions=[idle_session, session("h1", state)])
                self.assertEqual((got["helper"]["kind"], got["helper"]["alive"]), ("session", alive))
                self.assertEqual(got["now_text"] == "waiting until", alive)
        with self.subTest("a session the registry does not list"):
            self.assertIsNone(self.shown(helper)["helper"]["alive"])


class HelperWaitNudgeTest(idle_service.IdleCase):
    def test_a_gone_helper_ends_the_wait_and_the_next_idle_check_nudges_the_manager(self):
        svc, sid = self.idle_service()
        root = tempfile.mkdtemp(prefix="helper-wait-runs-")
        self.addCleanup(shutil.rmtree, root, True)
        make_run(root, RUN, "sprint-moving.jsonl", issue=2490, project="owner/p01")
        probe = [LIVE]
        svc._engine = EngineRuns(root, alive=lambda pid, started: probe[0](pid, started))
        svc.poll_engine_runs()
        self.now[0] = T0 + 60
        svc.send_report(sid, self.secret(sid), {
            **REPORT, "wait_until": idle_service.at(T0 + 60 + 25 * 60), "wait_reason": REASON,
            "wait_helper": {"kind": "delivery", "id": RUN}})
        self.poll(svc, 400)
        self.assertEqual(self.continues(), [])
        probe[0] = DEAD
        svc.poll_engine_runs()
        self.poll(svc, 700)  # past the idle threshold, well before the wait's 1560 s
        self.assertEqual(self.continues(), [
            nudge.Nudge(sid, "continue", self.name(sid), "s-1", "work", "/srv/p01")])
