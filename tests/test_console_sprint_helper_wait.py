"""`sprint report` with a typed wait on a helper: accepted within 30 minutes, refused further or naming none.

Run: just agent-workflow-tests
"""
import dataclasses
import json
import shutil
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from fractions import Fraction

from agent_tools.console import nudge, revive, sessions as sessions_module, sprints
from agent_tools.console.engine_runs import EngineRuns
from agent_tools.console.event_log import Event
from agent_tools.console.sprints import Message

from . import test_console_idle_service as idle_service
from . import test_console_sprint_command as commands
from .test_console_reports import REPORT
from .test_console_engine_runs import DEAD, LIVE, make_run
from .test_console_sprint_command import run_sprint
from .test_console_sprint_engine import BASE, ROOT, engine_state
from .test_console_view import MIN, R, entry, idle_session, iso, line, session
from .console_desk_moments import folded_sprint
from .test_console_revive import BASE as REVIVE_BASE, with_rows
from .test_console_revive_service import T0, ReviveCase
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

    def shown(self, helper, engine_runs=(), sessions=(idle_session,), now=None, until_ms=R + 25 * MIN, **extra):
        return entry(line(typed_wait(BASE, helper, until_ms), self.now if now is None else now,
                          sessions=list(sessions), engine_runs=list(engine_runs), **extra))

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
        with self.subTest("a session the registry poll confirmed gone, which the fold no longer lists"):
            got = self.shown(helper, gone_sessions=frozenset({"h1"}))
            self.assertEqual((got["helper"]["alive"], got["now_text"] == "waiting until"), (False, False))

    def test_a_run_a_newer_delivery_of_the_issue_moved_to_the_earlier_runs_is_still_read(self):
        run = ("delivery", ROOT)
        got = self.shown(run, engine_earlier=[engine_state("sprint-moving.jsonl", DEAD)])
        self.assertEqual((got["helper"]["alive"], got["now_text"] == "waiting until"), (False, False))


class HelperEndedUnnoticedTest(unittest.TestCase):
    """The run `sprint-moving.jsonl` ends at R + 2 s (its last event); the wait is stated at R and ends at R + 25 min."""
    END = R + 2_000

    def shown(self, now, until_ms=R + 25 * MIN, sprint_state=BASE, polled=None):
        states, earlier = ([engine_state("sprint-moving.jsonl", DEAD)], []) if polled is None else polled
        return entry(line(typed_wait(sprint_state, ("delivery", ROOT), until_ms), now, sessions=[idle_session],
                          engine_runs=states, engine_earlier=earlier))

    def read(self, got):
        return (got["turn_text"], got["sign"], got["ball"], got["state"])

    def another_run(self, started_ms):
        """The ended run and a second run of the sprint's issue 4 whose process started at `started_ms`."""
        with tempfile.TemporaryDirectory() as tmp:
            make_run(tmp, ROOT, "sprint-moving.jsonl", issue=4, project="p00")
            other = make_run(tmp, "4-20261112T100500Z-cd34", None, issue=4, project="p00", sequence=2)
            (other / "events.jsonl").write_text(
                json.dumps({"at": iso(started_ms), "event": "step_entered", "stage": "building", "step": "build",
                            "visit": 1}) + "\n"
                + json.dumps({"at": iso(started_ms), "event": "process_started", "pid": 4343, "started": iso(started_ms),
                              "step": "build", "visit": 1}) + "\n")
            polled = EngineRuns(Path(tmp), alive=DEAD).poll()
            return list(polled.states), list(polled.earlier)

    def test_an_ended_run_reads_as_needing_its_manager_from_5_minutes_or_its_stated_time_unless_picked_up(self):
        moving = ("moving on its own", "moving", "manager", "on_track")
        stuck = ("may be stuck", "nobody", "nobody", "quiet")
        with self.subTest("4 minutes after the end"):
            self.assertEqual(self.read(self.shown(self.END + 4 * MIN)), moving)
        with self.subTest("5 minutes after the end"):
            self.assertEqual(self.read(self.shown(self.END + 5 * MIN)), stuck)
        with self.subTest("the wait's stated time is 3 minutes after the end"):
            until = self.END + 3 * MIN
            self.assertEqual(self.read(self.shown(self.END + 2 * MIN, until)), moving)
            self.assertEqual(self.read(self.shown(self.END + 3 * MIN, until)), stuck)
        with self.subTest("a later report"):
            report = dataclasses.replace(BASE.report, at=iso(self.END + MIN))
            later = dataclasses.replace(BASE, report=report)
            self.assertEqual(self.read(self.shown(self.END + 6 * MIN, sprint_state=later)), moving)
        with self.subTest("a stored reply"):
            message = Message(9, "text", iso(R), None, "hi", replies=(("on it", iso(self.END + MIN)),))
            replied = dataclasses.replace(BASE, messages=(message,))
            self.assertEqual(self.read(self.shown(self.END + 6 * MIN, sprint_state=replied)), moving)
        with self.subTest("another run of the sprint whose process started after the end"):
            runs = self.another_run(self.END + MIN)
            self.assertEqual(self.read(self.shown(self.END + 6 * MIN, polled=runs)), moving)
        with self.subTest("another run whose process started before the end is no pickup"):
            runs = self.another_run(R + 1_000)
            self.assertEqual(self.read(self.shown(self.END + 6 * MIN, polled=runs)), stuck)


class GoneSessionsTest(unittest.TestCase):
    def test_a_gone_session_stays_gone_until_a_hook_or_a_reading_brings_it_back(self):
        def row(seq, kind, sid="h1"):
            return Event(seq, iso(R), kind, "p00", {"session_id": sid})
        gone = sessions_module.gone_ids([row(1, sessions_module.GONE), row(2, sessions_module.GONE, "h2")])
        self.assertEqual(gone, {"h1", "h2"})
        back = sessions_module.gone_ids([row(3, sessions_module.SEEN)], gone)
        self.assertEqual(back, {"h2"})
        again = sessions_module.gone_ids([row(4, sessions_module.HOOK), row(5, sessions_module.GONE)], back)
        self.assertEqual(again, {"h1", "h2"})


class HelperWaitSinceTest(unittest.TestCase):
    def test_a_report_after_the_previous_wait_ended_starts_the_helper_wait_afresh(self):
        helper = {"kind": "delivery", "id": ROOT}

        def stated(minutes):
            return (R + minutes * MIN, ((4, "building"),), {
                "wait_until": iso(R + minutes * MIN + 25 * MIN), "wait_reason": REASON, "wait_helper": helper})
        for label, later, since in (("while the first wait stands", 10, R), ("after the first wait ended", 26, R + 26 * MIN)):
            with self.subTest(label):
                got = folded_sprint(stated(0), stated(later)).report
                self.assertEqual(got.helper_since, iso(since))


class HelperWaitRevivalTest(unittest.TestCase):
    def test_a_gone_helper_releases_the_wait_that_holds_the_manager_s_revival(self):
        wait = REVIVE_BASE + 3_600_000
        bare = with_rows(lambda rows: [])
        report = dataclasses.replace(bare.report, wait_until=iso(wait), wait_reason=REASON,
                                     wait_helper=("session", "h1"))
        state = dataclasses.replace(bare, report=report)
        self.assertIsNone(revive.next_step(state, 0, REVIVE_BASE, wait - 1, True))
        self.assertEqual(revive.next_step(state, 0, REVIVE_BASE, wait - 1, True, helper_gone=True), "wake")


class HelperWaitBoundaryTest(unittest.TestCase):
    """The 30 minutes are inclusive: exactly 30 is accepted, one microsecond beyond is refused (a fixed clock)."""

    def test_a_helper_wait_exactly_30_minutes_ahead_is_accepted_and_one_microsecond_beyond_refused(self):
        now_ms = 1_800_000_000_000  # 2027-01-15T08:00:00Z
        base = {**REPORT, "wait_reason": REASON, "wait_helper": {"kind": "delivery", "id": RUN}}
        accepted = {**base, "wait_until": "2027-01-15T08:30:00Z"}
        self.assertEqual(sprints.checked_report(accepted, Fraction(now_ms))["wait_helper"], {"kind": "delivery", "id": RUN})
        refused = {**base, "wait_until": "2027-01-15T08:30:00.000001Z"}
        with self.assertRaises(sprints.Refused) as caught:
            sprints.checked_report(refused, Fraction(now_ms))
        self.assertEqual(str(caught.exception), sprints.WAIT_HELPER_TOO_FAR)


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


class HelperSessionNudgeTest(idle_service.IdleCase):
    def test_a_session_helper_the_registry_poll_confirmed_gone_ends_the_wait_and_the_manager_is_nudged(self):
        svc, sid = self.idle_service()
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": "h1", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "working", "name": "helper"})])
        self.now[0] = T0 + 60
        svc.send_report(sid, self.secret(sid), {
            **REPORT, "wait_until": idle_service.at(T0 + 60 + 25 * 60), "wait_reason": REASON,
            "wait_helper": {"kind": "session", "id": "h1"}})
        self.poll(svc, 400)
        self.assertEqual(self.continues(), [])
        self.append(svc, [("session.gone", "owner/p01", {"session_id": "h1"})])
        self.poll(svc, 700)  # well before the wait's 1560 s
        self.assertEqual(self.continues(), [
            nudge.Nudge(sid, "continue", self.name(sid), "s-1", "work", "/srv/p01")])


class HelperWaitReviveTest(ReviveCase):
    def test_a_gone_manager_is_brought_back_once_the_helper_its_wait_names_is_gone(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": "h1", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "working", "name": "helper"})])
        svc.send_report(sid, self.secret(sid), {
            **REPORT, "wait_until": datetime.fromtimestamp(T0 + 25 * 60, timezone.utc).isoformat(),
            "wait_reason": REASON, "wait_helper": {"kind": "session", "id": "h1"}})
        self.tick(svc, 0)
        self.gone(svc)
        self.tick(svc, 120)
        self.assertEqual(self.revives(), [])
        self.append(svc, [("session.gone", "owner/p01", {"session_id": "h1"})])
        self.tick(svc, 130)
        self.assertEqual(self.revives(), [nudge.Nudge(
            sid, "revive", self.name(sid), "s-1", "work", "/srv/p01")])
