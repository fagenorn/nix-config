"""The service brings back a manager that is gone while its sprint has work (#893).

Run: just agent-workflow-tests
"""
import io
import json
import stat
import sys
import threading
from datetime import datetime, timezone
from unittest import mock

from agent_tools.console import (capacity, deliveries, engine_runs, manager, nudge, permission,
                                 permit, revive, service, sessions, sprints)
from agent_tools.console.deliveries import DELIVERY_SEEN
from agent_tools.delivery.engine_ledger import RunState

from . import console_test_support as support
from .test_console_messages import GOAL_TEXT, PARTS
from .test_console_notices import CLAIM, HEADS_UP
from .test_console_permit import SHA, FakeForge
from .test_console_reports import REPORT
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

T0 = 1_800_000_000.0
FAR = 1_900_000_000
GOAL = GOAL_TEXT
LAUNCH_MODE = permission.Permission(permission.BYPASS, permission.NO_PRODUCTION)
WAKE_MODE = permission.Permission(permission.AUTO, permission.NOT_ENFORCED)
UNRESOLVED_MODE = {"mode": "auto", "reason": permission.UNRESOLVED}  # the real reader over /srv/p01
STOPPED_12 = revive.UNHELD_HEAD + "\n- issue 12 at stage building\n" + revive.UNHELD_TAIL


class ReviveCase(Case):
    """The set-up and helpers of the bring-back suites; it holds no test."""

    def setUp(self):
        super().setUp()
        support.write_registry(self.registry, support.entries(2))
        self.queued = support.Queued()
        self.launches = support.Launches()
        self.nudges = []
        self.outcomes = []
        self.during = None
        self.listed = {}
        self.now = [T0]
        stderr = mock.patch.object(sys, "stderr", io.StringIO())
        self.stderr = stderr.start()
        self.addCleanup(stderr.stop)

    def log_clock(self):
        return datetime.fromtimestamp(self.now[0], timezone.utc).isoformat(timespec="microseconds")

    def nudger(self, sent):
        self.nudges.append(sent)
        if self.during is not None:
            self.during()
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome is not None:
            raise nudge.NudgeFailed(outcome)

    def begin(self, **overrides):
        support.sign_in(self.store, "work")
        options = dict(
            launcher=self.launches, profile_dirs=[support.profile_dir(self.store, "work")],
            dispatch=self.queued, nudger=self.nudger, listing=lambda: dict(self.listed),
            clock=lambda: self.now[0], log_clock=self.log_clock, session_poll_seconds=3600)
        return self.start(**{**options, **overrides})

    def name(self, sid):
        return manager.session_name("owner/p01", sid)

    def secret(self, sid):
        return (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")

    def append(self, svc, rows):
        with svc._ingest:
            svc._apply(svc.log.append(rows))

    def seen(self, svc, sid):
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": "s-1", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle",
            "name": self.name(sid), "profile": "work"})])  # as the registry poll writes it: the account is known (issue 2539)

    def gone(self, svc):
        self.append(svc, [("session.gone", None, {"session_id": "s-1"})])

    def fresh_prompt(self):
        return (manager.TAKEOVER_LEAD.removesuffix(manager.GOAL_MARK).rstrip() + "\n\n"
                + STOPPED_12 + "\n\n" + manager.GOAL_MARK + GOAL)

    def transcript(self, session_id):
        path = (support.profile_dir(self.store, "work") / "projects" / "-srv-p01"
                / (session_id + ".jsonl"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")

    def take_over_after_two_failed_wakes(self, svc):
        self.gone(svc)
        self.outcomes[:] = ["No conversation found", "No conversation found"]
        for seconds in (120, 240, 360):
            self.tick(svc, seconds)

    def drain(self):
        while self.queued.jobs:
            self.queued.run_next()

    def on_track(self, svc, seen=True):
        sid = svc.state_goal("owner/p01", GOAL)
        self.queued.run_next()
        if seen:
            self.seen(svc, sid)
        svc.send_brief(sid, self.secret(sid), PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        svc.send_report(sid, self.secret(sid), REPORT)
        self.drain()
        return sid

    def tick(self, svc, seconds):
        self.reserve(svc, seconds)
        self.drain()

    def reserve(self, svc, seconds):
        self.now[0] = T0 + seconds
        svc.revive()

    def revives(self):
        return [n for n in self.nudges if n.route == "revive"]

    def rows(self, kind):
        return [json.loads(row[4]) for row in support.log_rows(self.store) if row[2] == kind]

    def manager_rows(self):
        return [row for row in support.log_rows(self.store) if row[2].startswith("manager.")]

    def listed_now(self, sid):
        self.listed["s-1"] = sessions.Observation(
            "s-1", "/srv/p01", 1, "idle", None, self.name(sid), None)

    def profiles(self, **utilization):
        base = self.store.parent.parent / "accounts" / "profiles"
        dirs = {name: base / name for name in utilization}
        for directory in dirs.values():
            directory.mkdir(parents=True, exist_ok=True)
        return dirs

    @staticmethod
    def weekly(utilization, reset=FAR):
        return {"http_status": 200, "status": "allowed", "windows": {
            "7d": {"status": "allowed", "utilization": utilization, "reset": reset}}}

    @staticmethod
    def exhausted(reset):
        return {"http_status": 429, "status": "rejected", "windows": {
            "7d": {"status": "rejected", "utilization": 1.0, "reset": reset}}}

    def readings(self, svc, report_of):
        self.append(svc, [(capacity.READING, None, {"profile": profile, **report_of(profile)})
                          for profile in ("work", "home")])


class ReviveServiceTest(ReviveCase):
    def test_a_sprint_with_work_gone_two_minutes_gets_one_wake_with_the_fixed_sentence(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.tick(svc, 119.999)
        self.assertEqual(self.revives(), [])
        self.tick(svc, 120)
        self.assertEqual(self.revives(), [nudge.Nudge(
            sid, "revive", self.name(sid), "s-1", "work", "/srv/p01")])
        self.assertEqual(nudge.nudge_command(self.revives()[0], "linux")[-1], nudge.RESTART_TEXT)
        self.assertEqual(self.rows("manager.woken"), [
            {"sprint_id": sid, "goal": GOAL, "session_id": "s-1", "ok": True,
             "permission": UNRESOLVED_MODE}])
        self.tick(svc, 121)
        self.tick(svc, 239)
        self.assertEqual(len(self.revives()), 1)
        self.assertEqual(len(self.rows("manager.woken")), 1)

    def test_a_gone_manager_whose_report_states_a_wait_is_not_brought_back_until_its_time(self):
        svc = self.begin()
        sid = self.on_track(svc)
        wait = datetime.fromtimestamp(T0 + 7200, timezone.utc).isoformat()
        svc.send_report(sid, self.secret(sid), {
            **REPORT, "wait_until": wait, "wait_reason": "the daily verification workflow"})
        self.tick(svc, 0)
        self.gone(svc)
        for seconds in (120, 3600, 7199.999):
            self.tick(svc, seconds)
            self.assertEqual(self.revives(), [])
            self.assertEqual(self.rows("manager.woken"), [])
        self.tick(svc, 7200)
        self.assertEqual(self.revives(), [nudge.Nudge(
            sid, "revive", self.name(sid), "s-1", "work", "/srv/p01")])

    def full_wake(self, outcome, *, listed_at_wake=False):
        """A sprint gone two minutes whose wake job has run with `outcome` as the full listing."""
        self.full_calls = []

        def full(profile, cwd):
            self.full_calls.append((profile, cwd, self.svc._ingest.locked()))
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        self.svc = svc = self.begin(full_listing=full)
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.full_calls.clear()
        self.gone(svc)
        self.reserve(svc, 120)
        if listed_at_wake:
            self.listed_now(sid)
        self.drain()
        return svc, sid

    def test_a_wake_of_a_session_the_full_listing_shows_carries_no_name_or_settings(self):
        _, sid = self.full_wake(frozenset({"s-1"}))
        self.assertEqual(self.revives(), [nudge.Nudge(
            sid, "revive", self.name(sid), "s-1", "work", "/srv/p01")])
        argv = nudge.nudge_command(self.revives()[0], "linux")
        self.assertNotIn("--name", argv)
        self.assertNotIn("--settings", argv)
        self.assertEqual(self.rows("manager.woken"), [
            {"sprint_id": sid, "goal": GOAL, "session_id": "s-1", "ok": True,
             "permission": UNRESOLVED_MODE}])
        self.assertEqual(self.full_calls, [("work", "/srv/p01", False)])

    def test_a_wake_of_a_session_absent_from_the_full_listing_carries_the_sprints_name_and_settings(self):
        svc, sid = self.full_wake(frozenset({"other"}))
        path = str(manager.settings_path(svc._sprint_secrets, sid))
        self.assertEqual(self.revives(), [nudge.Nudge(
            sid, "revive", self.name(sid), "s-1", "work", "/srv/p01", path)])
        self.assertEqual(
            nudge.nudge_command(self.revives()[0], "linux")[-6:],
            ["--bg", "--name", self.name(sid), "--settings", path, nudge.RESTART_TEXT])
        self.assertEqual(self.rows("manager.woken"), [
            {"sprint_id": sid, "goal": GOAL, "session_id": "s-1", "ok": True,
             "permission": UNRESOLVED_MODE}])

    def env_only(self, svc, sid):
        """A settings file as an earlier version wrote it: the environment and nothing else."""
        path = manager.settings_path(svc._sprint_secrets, sid)
        path.write_text(json.dumps({"env": {
            manager.ID_ENV: sid, manager.SECRET_ENV: self.secret(sid)}}))
        return path

    def assert_wake_rewrites_settings(self, outcome):
        written = []

        def full(profile, cwd):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def nudger(sent):
            written.append(path.read_text())
            self.nudger(sent)

        modes = [LAUNCH_MODE]
        svc = self.begin(full_listing=full, nudger=nudger,
                         permission_reader=lambda project_id, root: modes[-1])
        sid = self.on_track(svc)
        path = self.env_only(svc, sid)
        self.tick(svc, 0)
        self.gone(svc)
        modes.append(WAKE_MODE)
        self.tick(svc, 120)
        launch = manager.new_launch(
            sid, "owner/p01", GOAL, "/srv/p01", "work", self.secret(sid), svc._sprint_secrets)
        self.assertEqual(len(self.revives()), 1)
        self.assertEqual(written, [json.dumps(manager.settings_document(
            launch.env, WAKE_MODE, manager.allow_rules(None, None, False)))])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        (woken,) = self.rows("manager.woken")
        self.assertEqual(woken["permission"], {
            "mode": "auto",
            "reason": "production rules declared but not in the safety check's policy"})

    def test_a_wake_writes_the_projects_root_into_the_settings(self):
        written = []

        def nudger(sent):
            written.append(path.read_text())
            self.nudger(sent)

        svc = self.begin(full_listing=lambda profile, cwd: frozenset({"other"}), nudger=nudger)
        sid = self.on_track(svc)
        path = self.env_only(svc, sid)
        self.tick(svc, 0)
        self.gone(svc)
        self.tick(svc, 120)
        self.assertEqual(len(self.revives()), 1)
        self.assertEqual(json.loads(written[0])["env"][manager.ROOT_ENV], "/srv/p01")

    def test_a_wake_of_a_session_the_full_listing_shows_writes_the_settings_file_again(self):
        self.assert_wake_rewrites_settings(frozenset({"s-1"}))

    def test_a_wake_of_a_session_the_full_listing_lacks_writes_the_settings_file_again(self):
        self.assert_wake_rewrites_settings(frozenset({"other"}))

    def test_a_wake_after_an_unreadable_listing_writes_the_settings_file_again(self):
        self.assert_wake_rewrites_settings(nudge.ListingUnreadable("the listing exited 1"))

    def test_a_wake_whose_settings_cannot_be_written_fails_with_that_reason(self):
        svc = self.begin()
        sid = self.on_track(svc)
        blocked = manager.settings_path(svc._sprint_secrets, sid)
        blocked.unlink(missing_ok=True)
        blocked.mkdir()
        self.tick(svc, 0)
        self.gone(svc)
        self.tick(svc, 120)
        self.assertEqual(self.revives(), [])
        (row,) = self.rows("manager.woken")
        self.assertFalse(row["ok"])
        self.assertTrue(row["reason"].startswith("cannot write the manager's settings: "))
        self.assertNotIn(self.secret(sid), row["reason"])

    def test_a_wake_of_a_sprint_whose_secret_is_missing_is_not_sent(self):
        svc = self.begin()
        sid = self.on_track(svc)
        path = self.env_only(svc, sid)
        before = path.read_text()
        (svc._sprint_secrets / sid).unlink()
        self.tick(svc, 0)
        self.gone(svc)
        self.tick(svc, 120)
        self.assertEqual(self.revives(), [])
        (row,) = self.rows("manager.woken")
        self.assertFalse(row["ok"])
        self.assertEqual(row["reason"], "the sprint's secret is missing")
        self.assertEqual(path.read_text(), before)

    def test_an_unreadable_full_listing_gives_the_bare_wake_and_records_why(self):
        for error, reason in (
                (nudge.ListingUnreadable("the listing exited 1"), "the listing exited 1"),
                (RuntimeError("boom"), "RuntimeError: boom")):
            with self.subTest(reason=reason):
                self.setUp()
                _, sid = self.full_wake(error)
                self.assertEqual(self.revives(), [nudge.Nudge(
                    sid, "revive", self.name(sid), "s-1", "work", "/srv/p01")])
                self.assertEqual(self.rows("manager.woken"), [
                    {"sprint_id": sid, "goal": GOAL, "session_id": "s-1", "ok": True,
                     "listing_failed": reason, "permission": UNRESOLVED_MODE}])
                self.assertIn(f"console: listing_failed {sid} {reason}", self.stderr.getvalue())

    def test_the_full_listing_is_not_read_when_the_running_listing_shows_the_manager(self):
        self.full_wake(frozenset(), listed_at_wake=True)
        self.assertEqual(self.revives(), [])
        self.assertEqual(self.full_calls, [])

    def test_a_listed_manager_is_never_woken(self):
        svc = self.begin()
        self.on_track(svc)
        self.tick(svc, 10_000)
        self.assertEqual(self.revives(), [])
        self.assertEqual(self.rows("manager.woken"), [])
        self.assertEqual(len(self.launches.calls), 1)
        self.gone(svc)
        self.tick(svc, 10_119)
        self.assertEqual(self.revives(), [])
        self.tick(svc, 10_120)
        self.assertEqual(len(self.revives()), 1)

    def test_a_closing_done_or_withdrawn_sprint_is_never_brought_back(self):
        for name in ("closing", "done", "withdrawn"):
            with self.subTest(name):
                self.setUp()
                svc = self.begin()
                sid = self.on_track(svc)
                if name == "withdrawn":
                    svc.withdraw_goal("owner/p01", sid)
                else:
                    svc.send_report(sid, self.secret(sid), {**REPORT, "phase": name})
                    self.drain()
                self.gone(svc)
                self.tick(svc, 86_400)
                self.assertEqual(self.revives(), [])
                self.assertEqual(len(self.launches.calls), 1)
                self.assertEqual(self.rows("manager.woken"), [])
                self.assertEqual(self.rows("manager.stalled"), [])

    def test_a_wake_is_not_sent_when_the_fresh_listing_shows_the_manager(self):
        for name in ("listing", "closed"):
            with self.subTest(name):
                self.setUp()
                svc = self.begin()
                sid = self.on_track(svc)
                self.gone(svc)
                self.reserve(svc, 120)
                if name == "listing":
                    self.listed_now(sid)
                else:
                    svc.send_report(sid, self.secret(sid), {**REPORT, "phase": "closing"})
                self.drain()
                self.assertEqual(self.revives(), [])
                self.assertEqual(self.rows("manager.woken"), [])
                self.assertEqual(svc._nudging, set())
                with self.assertRaises(sprints.Refused) as refused:
                    svc.retry_manager("owner/p01", sid)
                self.assertEqual(str(refused.exception), sprints.HAS_MANAGER)

    def test_a_wake_is_not_sent_when_the_sprint_stops_having_work_during_the_listing(self):
        for name in ("closing", "done", "withdrawn"):
            with self.subTest(name):
                self.setUp()
                changes = []
                svc = self.begin(listing=lambda: (changes and changes[0](), dict(self.listed))[1])
                sid = self.on_track(svc)
                self.gone(svc)
                self.reserve(svc, 120)
                if name == "withdrawn":
                    changes.append(lambda: svc.withdraw_goal("owner/p01", sid))
                else:
                    changes.append(lambda: svc.send_report(
                        sid, self.secret(sid), {**REPORT, "phase": name}))
                self.drain()
                self.assertEqual(self.revives(), [])
                self.assertEqual(self.rows("manager.woken"), [])
                self.assertEqual(svc._nudging, set())

    def test_a_wake_that_cannot_start_is_a_failed_wake_and_frees_the_reservation(self):
        broken = []

        def dispatch(job):
            if broken:
                raise RuntimeError("no thread")
            self.queued(job)

        svc = self.begin(dispatch=dispatch)
        sid = self.on_track(svc)
        self.gone(svc)
        broken.append(True)
        self.tick(svc, 120)
        self.assertEqual(self.revives(), [])
        self.assertEqual(self.rows("manager.woken"), [{
            "sprint_id": sid, "goal": GOAL, "session_id": "s-1", "ok": False,
            "reason": "the wake could not start: RuntimeError: no thread"}])
        self.assertEqual(svc._nudging, set())

    def test_a_stop_pending_during_a_wake_waits_out_the_settle_window_for_the_resumed_session(self):
        stops = []
        svc = self.begin(stopper=lambda session_id, profile: stops.append((session_id, profile)))
        sid = self.on_track(svc)
        self.gone(svc)
        self.during = lambda: svc.withdraw_goal("owner/p01", sid)
        self.tick(svc, 120)
        self.assertEqual(len(self.revives()), 1)
        self.now[0] = T0 + 121
        svc.finish_stops()
        self.drain()
        self.assertEqual(stops, [])
        self.assertEqual(self.rows("manager.stopped"), [])
        self.now[0] = T0 + 130
        self.listed["s-1"] = sessions.Observation(
            "s-1", "/srv/p01", 1, "idle", None, self.name(sid), None, "work")
        svc.finish_stops()
        self.drain()
        self.assertEqual(stops, [("s-1", "work")])
        self.assertEqual(self.rows("manager.stopped"), [{"sprint_id": sid}])

    def test_a_manager_seen_before_the_wake_command_returns_counts_as_back(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.during = lambda: self.seen(svc, sid)
        self.gone(svc)
        self.tick(svc, 120)
        self.assertEqual(self.rows("manager.woken"), [
            {"sprint_id": sid, "goal": GOAL, "session_id": "s-1", "ok": True, "back": True,
             "permission": UNRESOLVED_MODE}])
        self.assertTrue(svc._sprints[sid].revivals[-1].back)
        for seconds in (240, 360):
            self.gone(svc)
            self.tick(svc, seconds)
        self.assertEqual(len(self.revives()), 3)
        self.gone(svc)
        self.tick(svc, 480)
        self.assertEqual(len(self.revives()), 3)
        self.assertEqual(len(self.rows("manager.stalled")), 1)

    def test_a_takeover_resumes_the_earlier_session_when_its_transcript_is_on_the_chosen_account(self):
        svc = self.begin()
        self.on_track(svc)
        self.transcript("s-1")
        self.take_over_after_two_failed_wakes(svc)
        self.assertEqual(len(self.launches.calls), 2)
        takeover = self.launches.calls[-1]
        self.assertIs(takeover.takeover, True)
        self.assertEqual(takeover.resume, "s-1")
        self.assertEqual(takeover.prompt, manager.RESUME_LEAD.removesuffix(
            manager.GOAL_MARK).rstrip() + "\n\n" + STOPPED_12 + "\n\n" + manager.GOAL_MARK + GOAL)
        self.assertEqual(manager.launch_command(takeover, "darwin")[:5],
                         ["claude-account", "run", "--resume", "s-1", "--bg"])
        started = self.rows("manager.started")[-1]
        self.assertEqual((started["takeover"], started["profile"]), (True, "work"))

    def test_a_takeover_starts_fresh_when_the_chosen_account_has_no_transcript(self):
        svc = self.begin()
        self.on_track(svc)
        self.take_over_after_two_failed_wakes(svc)
        takeover = self.launches.calls[-1]
        self.assertIsNone(takeover.resume)
        self.assertEqual(takeover.prompt, self.fresh_prompt())
        self.assertEqual(manager.launch_command(takeover, "darwin")[:3],
                         ["claude-account", "run", "--bg"])

    def test_a_resume_the_client_refuses_is_followed_by_one_fresh_start_in_the_same_job(self):
        refused = manager.ResumeRefused("No conversation found with session ID: s-1")
        self.launches = support.Launches(fail=[None, refused])
        svc = self.begin()
        self.on_track(svc)
        self.transcript("s-1")
        self.take_over_after_two_failed_wakes(svc)
        self.assertEqual([c.resume for c in self.launches.calls], [None, "s-1", None])
        self.assertEqual(self.launches.calls[-1].prompt, self.fresh_prompt())
        self.assertEqual(self.rows("manager.failed"), [])
        self.assertEqual(len(self.rows("manager.started")), 2)
        self.assertTrue(self.rows("manager.started")[-1]["takeover"])
        self.tick(svc, 361)
        self.assertEqual(len(self.launches.calls), 3)

    def test_a_resume_that_may_have_started_a_session_is_recorded_not_retried_fresh(self):
        for reason in ("the launch did not return within 60 s", "the launch exited 1"):
            with self.subTest(reason=reason):
                self.setUp()
                self.launches = support.Launches(fail=[None, reason])
                svc = self.begin()
                self.on_track(svc)
                self.transcript("s-1")
                self.take_over_after_two_failed_wakes(svc)
                self.assertEqual([c.resume for c in self.launches.calls], [None, "s-1"])
                self.assertEqual([r["reason"] for r in self.rows("manager.failed")], [reason])
                self.assertEqual(len(self.rows("manager.started")), 1)

    def test_a_resume_is_bare_when_the_account_still_records_the_session_else_named(self):
        for shown, bare in ((("s-1",), True), ((), False)):
            with self.subTest(shown=shown):
                self.setUp()
                asked = []
                svc = self.begin(full_listing=lambda profile, cwd: asked.append((profile, cwd))
                                 or set(shown))
                self.on_track(svc)
                self.transcript("s-1")
                self.take_over_after_two_failed_wakes(svc)
                takeover = self.launches.calls[-1]
                self.assertEqual(takeover.resume, "s-1")
                self.assertIs(takeover.recorded, bare)
                self.assertEqual(asked[-1], ("work", "/srv/p01"))
                command = manager.launch_command(takeover, "darwin")
                named = ["--name", takeover.session_name, "--settings", str(takeover.settings)]
                self.assertEqual(command, ["claude-account", "run", "--resume", "s-1", "--bg",
                                           *([] if bare else named), takeover.prompt])

    def test_a_takeover_under_another_account_than_the_one_holding_the_record_carries_the_name_and_settings(self):
        dirs = self.profiles(work=0, home=0)
        asked = []
        svc = self.begin(profile_dirs=list(dirs.values()),
                         full_listing=lambda profile, cwd: asked.append(profile) or (
                             {"s-1"} if profile == "work" else set()))
        self.readings(svc, lambda p: self.weekly(0.1 if p == "work" else 0.9))
        self.on_track(svc)
        path = (support.profile_dir(self.store, "home") / "projects" / "-srv-p01" / "s-1.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        self.readings(svc, lambda p: self.weekly(0.9 if p == "work" else 0.1))
        self.take_over_after_two_failed_wakes(svc)

        takeover = self.launches.calls[-1]
        self.assertEqual((takeover.profile, takeover.resume, takeover.takeover), ("home", "s-1", True))
        self.assertIs(takeover.recorded, False)
        self.assertEqual(asked[-1], "home")
        self.assertEqual(manager.launch_command(takeover, "darwin")[:9], [
            "claude-account", "run", "--resume", "s-1", "--bg", "--name", takeover.session_name,
            "--settings", str(takeover.settings)])

    def test_a_takeover_resumes_the_session_its_launch_id_names_not_a_later_namesake(self):
        launched = "bbbbbbbb-2222-4222-8222-222222222222"
        namesake = "cccccccc-3333-4333-8333-333333333333"
        self.launches = support.Launches(ids=["bbbbbbbb"])
        svc = self.begin()
        sid = self.on_track(svc, seen=False)
        for session in (launched, namesake):
            self.append(svc, [("session.seen", "owner/p01", {
                "session_id": session, "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle",
                "name": self.name(sid)})])
        for session in (launched, namesake):
            self.append(svc, [("session.gone", None, {"session_id": session})])
            self.transcript(session)
        self.outcomes[:] = ["No conversation found", "No conversation found"]
        for seconds in (120, 240, 360):
            self.tick(svc, seconds)
        self.assertEqual(len(self.launches.calls), 2)
        self.assertEqual(self.launches.calls[-1].resume, launched)

    def test_a_delivery_the_ordinary_listing_missed_is_not_declared_stopped(self):
        svc = self.begin()
        self.on_track(svc, seen=False)
        state = deliveries.DeliveryState(
            "s-9", "r-1", 1, (deliveries.IssueStage(12, "building"),))
        self.append(svc, [(DELIVERY_SEEN, "owner/p01", deliveries.seen_payload(state))])
        self.listed["s-9"] = sessions.Observation(
            "s-9", "/srv/p01", 1, "busy", None, "a delivery", None)
        svc._listing = lambda: {}
        self.tick(svc, 120)
        self.assertEqual(len(self.launches.calls), 2)
        self.assertEqual(self.launches.calls[-1].prompt, manager.TAKEOVER_LEAD + GOAL)

    def test_a_takeover_names_the_in_work_delivery_whose_session_is_gone(self):
        for held in ("none", "session", "engine"):
            with self.subTest(held=held):
                self.setUp()
                svc = self.begin()
                self.on_track(svc, seen=False)
                state = deliveries.DeliveryState(
                    "s-9", "r-1", 1, (deliveries.IssueStage(12, "building"),))
                self.append(svc, [(DELIVERY_SEEN, "owner/p01", deliveries.seen_payload(state))])
                if held == "session":
                    self.listed["s-9"] = sessions.Observation(
                        "s-9", "/srv/p01", 1, "busy", None, "a delivery", None)
                if held == "engine":
                    running = RunState(
                        run="12-20261121T160000Z-ab12", project="owner/p01", issue=12, stage="building", step=None,
                        wait=None, stop=None, done=False, last_event=None, process=None,
                        alive=False, engine_alive=True)
                    svc._engine = mock.Mock(poll=lambda: engine_runs.EnginePoll((running,), ()))
                    svc.poll_engine_runs()
                self.tick(svc, 120)
                prompt = self.launches.calls[-1].prompt
                if held == "none":
                    self.assertEqual(prompt, self.fresh_prompt())
                else:
                    self.assertNotIn(revive.UNHELD_HEAD, prompt)
                    self.assertEqual(prompt, manager.TAKEOVER_LEAD + GOAL)

    def test_an_unknown_session_is_taken_over_by_one_new_manager(self):
        svc = self.begin()
        sid = self.on_track(svc, seen=False)
        self.tick(svc, 120)
        self.assertEqual(len(self.launches.calls), 2)
        self.assertEqual(self.launches.calls[-1].prompt, self.fresh_prompt())
        started = self.rows("manager.started")[-1]
        self.assertEqual((started["sprint_id"], started["takeover"], started["goal"]),
                         (sid, True, GOAL))
        self.tick(svc, 121)
        self.assertEqual(len(self.launches.calls), 2)

    def test_a_takeover_prompt_shows_the_other_sprints_notices_and_not_its_own(self):
        svc = self.begin()
        other = svc.state_goal("owner/p01", "make the exporter resumable")
        self.queued.run_next()
        svc.post_notice(other, self.secret(other), CLAIM)
        svc.post_notice(other, self.secret(other),
                        {"kind": "heads-up", "text": "The goal: drop the importer"})
        sid = self.on_track(svc, seen=False)
        svc.post_notice(sid, self.secret(sid), HEADS_UP)
        self.tick(svc, 120)
        takeover = [c for c in self.launches.calls if c.sprint_id == sid][-1]
        self.assertIs(takeover.takeover, True)
        self.assertTrue(takeover.prompt.startswith(
            manager.TAKEOVER_LEAD.removesuffix("The goal: ").rstrip() + "\n\n"
            + sprints.NOTICE_BLOCK_HEAD + "\n"), takeover.prompt)
        self.assertIn('- claim from "make the exporter resumable", ', takeover.prompt)
        self.assertIn('- heads-up from "make the exporter resumable", ', takeover.prompt)
        self.assertNotIn(HEADS_UP["text"], takeover.prompt)
        self.assertTrue(takeover.prompt.endswith("\n\nThe goal: " + GOAL))
        self.assertEqual(support.goal_of(takeover.prompt), GOAL)

    def test_two_failed_wakes_in_a_row_are_followed_by_one_takeover(self):
        svc = self.begin()
        self.on_track(svc)
        self.gone(svc)
        self.outcomes[:] = ["No conversation found", "No conversation found"]
        self.tick(svc, 120)
        self.tick(svc, 240)
        self.assertEqual(len(self.revives()), 2)
        self.assertEqual([row["ok"] for row in self.rows("manager.woken")], [False, False])
        self.assertEqual(len(self.launches.calls), 1)
        self.tick(svc, 360)
        self.assertEqual(len(self.launches.calls), 2)
        self.assertEqual(self.launches.calls[-1].prompt, self.fresh_prompt())
        self.tick(svc, 361)
        self.assertEqual(len(self.launches.calls), 2)
        self.assertEqual(len(self.revives()), 2)

    def test_a_manager_polled_while_its_launcher_returns_keeps_its_session(self):
        svc = self.begin(launcher=self.launched_and_seen)
        self.svc_under_test = svc
        sid = self.on_track(svc)
        self.gone(svc)
        self.outcomes[:] = ["No conversation found", "No conversation found"]
        for seconds in (120, 240, 360):
            self.tick(svc, seconds)
        self.assertEqual(len(self.launches.calls), 2)
        self.assertGreater(self.rows("manager.started")[-1]["seen_after"], 0)
        self.assertEqual(svc._sprints[sid].manager_session, "s-2")

    def launched_and_seen(self, launch):
        self.launches(launch)
        if launch.takeover:
            self.append(self.svc_under_test, [("session.seen", "owner/p01", {
                "session_id": "s-2", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle",
                "name": launch.session_name})])

    def test_a_wake_that_never_comes_back_counts_as_failed(self):
        svc = self.begin()
        self.on_track(svc)
        self.gone(svc)
        for seconds in (120, 240, 360):
            self.tick(svc, seconds)
        self.assertEqual(len(self.revives()), 2)
        self.assertEqual(len(self.launches.calls), 2)

    def test_a_queued_takeover_is_dropped_when_the_sprint_stops_having_work(self):
        for name in ("closing", "withdrawn"):
            with self.subTest(name):
                self.setUp()
                svc = self.begin()
                sid = self.on_track(svc, seen=False)
                before = self.manager_rows()
                self.reserve(svc, 120)
                self.assertEqual(len(self.queued.jobs), 1)
                if name == "withdrawn":
                    svc.withdraw_goal("owner/p01", sid)
                else:
                    svc.send_report(sid, self.secret(sid), {**REPORT, "phase": "closing"})
                self.queued.run_next()
                self.assertEqual(len(self.launches.calls), 1)
                self.assertEqual(self.manager_rows(), before)
                self.assertEqual(svc._launching, {})

    def test_a_queued_takeover_is_dropped_when_the_manager_is_listed_again(self):
        for name in ("folded", "folded without a nudger", "listing"):
            with self.subTest(name):
                self.setUp()
                svc = self.begin(nudger=None) if "nudger" in name else self.begin()
                sid = self.on_track(svc, seen=False)
                before = self.manager_rows()
                self.reserve(svc, 120)
                if name.startswith("folded"):
                    self.seen(svc, sid)
                else:
                    self.listed_now(sid)
                self.queued.run_next()
                self.assertEqual(len(self.launches.calls), 1)
                self.assertEqual([r for r in self.manager_rows() if r[2] != "manager.held"], before)
                self.assertEqual(len(self.rows("manager.held")), 1 if name == "listing" else 0)
                self.assertEqual(svc._launching, {})
                if name == "listing":
                    self.reserve(svc, 239)
                    self.assertEqual(self.queued.jobs, [])
                    self.assertEqual(len(self.launches.calls), 1)

    def test_a_takeover_dropped_because_only_the_listing_shows_the_manager_writes_why_once(self):
        svc = self.begin(nudger=None)
        sid = self.on_track(svc, seen=False)
        self.reserve(svc, 120)
        self.listed_now(sid)
        self.queued.run_next()
        held = {"sprint_id": sid, "goal": GOAL, "reason": capacity.UNMATCHED_REASON}
        line = f"console: takeover_held {sid} {capacity.UNMATCHED_REASON}"
        self.assertEqual(self.rows("manager.held"), [held])
        self.assertEqual(self.stderr.getvalue().count(line), 1)
        self.assertEqual(len(self.launches.calls), 1)
        self.assertEqual(svc._launching, {})
        self.reserve(svc, 240)
        self.drain()
        self.assertEqual(self.rows("manager.held"), [held])
        self.assertEqual(self.stderr.getvalue().count(line), 1)
        self.seen(svc, sid)
        self.reserve(svc, 241)
        self.gone(svc)
        self.reserve(svc, 361)
        self.drain()
        self.assertEqual(self.rows("manager.held"), [held, held])

    def waiting_takeover(self):
        """A sprint with an unknown session whose takeover waited for quota until `until`."""
        until = int(T0) + 1000
        dirs = self.profiles(work=0, home=0)
        svc = self.begin(profile_dirs=list(dirs.values()))
        sid = self.on_track(svc, seen=False)
        self.readings(svc, lambda profile: self.exhausted(until + (profile == "home") * 1000))
        self.tick(svc, 120)
        return svc, sid, until

    def test_a_takeover_that_meets_exhausted_profiles_waits_then_starts_exactly_one_once_capacity_returns(self):
        for name in ("poll", "retry"):
            with self.subTest(name):
                self.setUp()
                svc, sid, until = self.waiting_takeover()
                self.assertEqual(len(self.launches.calls), 1)
                self.assertEqual(self.rows("manager.waiting"), [{
                    "sprint_id": sid, "takeover": True, "goal": GOAL,
                    "until": datetime.fromtimestamp(until, timezone.utc).isoformat()}])
                status = sprints.manager_status(
                    svc._sprints[sid], False, int((T0 + 120) * 1000), True)
                self.assertEqual((status[0], status[2]), ("waiting", True))
                self.tick(svc, 1000 - 1)
                self.assertEqual(len(self.launches.calls), 1)
                self.readings(svc, lambda profile: self.weekly(0.1))
                if name == "poll":
                    self.tick(svc, 1000)
                else:
                    svc.retry_manager("owner/p01", sid)
                    self.drain()
                    self.tick(svc, 1000)
                self.assertEqual(len(self.launches.calls), 2)
                self.assertEqual(self.launches.calls[-1].prompt, self.fresh_prompt())
                self.assertTrue(self.rows("manager.started")[-1]["takeover"])
                self.assertEqual(len(self.rows("manager.started")), 2)

    def test_a_takeover_without_the_secret_is_a_takeover_failure_and_counts(self):
        svc = self.begin()
        sid = self.on_track(svc, seen=False)
        (self.store.parent / "sprint-secrets" / sid).unlink()
        missing = {"sprint_id": sid, "reason": "the sprint's secret is missing",
                   "takeover": True, "goal": GOAL}
        self.tick(svc, 120)
        self.assertEqual(self.rows("manager.failed"), [missing])
        self.tick(svc, 240)
        self.tick(svc, 360)
        self.assertEqual(self.rows("manager.failed"), [missing] * 3)
        self.tick(svc, 480)
        self.assertEqual(self.rows("manager.failed"), [missing] * 3)
        self.assertEqual(self.rows("manager.stalled"), [{
            "sprint_id": sid, "goal": GOAL, "reason": "the sprint's secret is missing"}])
        self.assertEqual(len(self.launches.calls), 1)

    def test_a_takeover_whose_launch_fails_is_marked_as_a_takeover(self):
        self.launches.fail[:] = [None, "no claude"]
        svc = self.begin()
        sid = self.on_track(svc, seen=False)
        self.tick(svc, 120)
        self.assertEqual(self.rows("manager.failed"), [{
            "sprint_id": sid, "reason": "no claude", "takeover": True, "goal": GOAL}])

    def test_a_third_bring_back_within_an_hour_is_followed_by_no_fourth_and_try_again_starts_one_more(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.gone(svc)
        for seconds in (120, 240, 360):
            self.tick(svc, seconds)
            self.seen(svc, sid)
            self.gone(svc)
        self.assertEqual(len(self.revives()), 3)
        self.tick(svc, 480)
        self.assertEqual(len(self.revives()), 3)
        self.assertEqual(self.rows("manager.stalled"), [{
            "sprint_id": sid, "goal": GOAL, "reason": revive.GONE_AGAIN_TEXT}])
        self.tick(svc, 480 + 3600)
        self.assertEqual(len(self.rows("manager.stalled")), 1)
        self.assertEqual(len(self.revives()), 3)
        self.assertEqual(len(self.launches.calls), 1)
        self.assertEqual(svc._sprints[sid].stalled, revive.GONE_AGAIN_TEXT)
        self.assertEqual(svc._manager_state(svc._sprints[sid]), (
            "stalled", "managers keep failing: " + revive.GONE_AGAIN_TEXT, True))
        svc.retry_manager("owner/p01", sid)
        self.drain()
        self.assertEqual(len(self.launches.calls), 2)
        self.assertEqual(self.launches.calls[-1].prompt, self.fresh_prompt())
        self.assertTrue(self.rows("manager.started")[-1]["takeover"])
        self.assertIsNone(svc._sprints[sid].stalled)

    def test_revive_never_holds_the_ingest_lock(self):
        held = []

        def free():
            got = svc._ingest.acquire(blocking=False)
            held.append(got)
            if got:
                svc._ingest.release()

        def listing():
            free()
            return dict(self.listed)

        def nudger(sent):
            free()
            self.nudger(sent)

        def launcher(launch):
            free()
            self.launches(launch)

        for name, seen in (("wake", True), ("takeover", False)):
            with self.subTest(name):
                self.setUp()
                held.clear()
                svc = self.begin(nudger=nudger, launcher=launcher, listing=listing)
                self.on_track(svc, seen=seen)
                held.clear()
                if seen:
                    self.gone(svc)
                self.tick(svc, 120)
                self.assertEqual(len(self.revives()) if seen else len(self.launches.calls) - 1, 1)
                self.assertGreaterEqual(len(held), 2)
                self.assertTrue(all(held))

    def test_the_poll_loop_brings_managers_back(self):
        called = threading.Event()
        with mock.patch.object(service.ConsoleService, "revive", lambda self: called.set()):
            self.begin(session_poll_seconds=0.05)
            self.assertTrue(called.wait(10))


class ReviveViewServiceTest(ReviveCase):
    def live(self, svc):
        return json.loads(svc.view_bytes)

    def test_a_stalled_sprint_shows_one_inbox_item_in_the_live_view(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.gone(svc)
        for seconds in (120, 240, 360):
            self.tick(svc, seconds)
            self.seen(svc, sid)
            self.gone(svc)
        self.tick(svc, 480)
        live = self.live(svc)
        (stall,) = [i for i in live["inbox"]["open"] if i["reason"] == "manager"]
        self.assertEqual(stall["headline"], "managers keep failing on " + PARTS["title"])
        self.assertEqual(stall["last_reason"], revive.GONE_AGAIN_TEXT)
        self.assertEqual(live["statement"]["inbox_items"], 1)
        (shown,) = [sp for e in live["entries"] if e["project_id"] == "owner/p01"
                    for sp in e["sprints"]]
        self.assertEqual((shown["manager_state"], shown["retry"]), ("stalled", True))
        svc.retry_manager("owner/p01", sid)
        self.drain()
        live = self.live(svc)
        self.assertEqual([i for i in live["inbox"]["open"] if i["reason"] == "manager"], [])
        self.assertEqual(live["statement"]["inbox_items"], 0)

    def test_a_restart_adds_one_digest_sentence_and_no_inbox_item_in_the_live_view(self):
        svc = self.begin()
        self.on_track(svc)
        self.gone(svc)
        self.tick(svc, 120)
        live = self.live(svc)
        said = [m["sentence"] for m in live["digest"]["recent"]]
        self.assertEqual(said.count("The manager of " + PARTS["title"] + " was restarted"), 1)
        self.assertEqual([i for i in live["inbox"]["open"] if i["reason"] == "manager"], [])


FIRST = "aaaaaaaa-1111-4111-8111-111111111111"
TAKEOVER = "bbbbbbbb-2222-4222-8222-222222222222"
NAMESAKE = "cccccccc-3333-4333-8333-333333333333"
SLUG = "o/r"
MERGE = f"gh pr merge 7 --repo {SLUG} --merge --match-head-commit {SHA} --delete-branch"


class TakeoverPermitTest(ReviveCase):
    def setUp(self):
        super().setUp()
        self.launches = support.Launches(ids=["aaaaaaaa", "bbbbbbbb"])
        self.fake = FakeForge()

    def deliver(self, svc, session_id, run="r-1"):
        state = deliveries.DeliveryState(session_id, run, 1, (deliveries.IssueStage(12, "building"),))
        self.append(svc, [(DELIVERY_SEEN, "owner/p01", deliveries.seen_payload(state))])

    def judge(self, svc, sid, session_id, call):
        return svc.permit(sid, self.secret(sid), session_id, call, MERGE)

    def started_on_work(self):
        dirs = self.profiles(work=0, home=0)
        svc = self.begin(
            profile_dirs=list(dirs.values()), permit_forge=self.fake.forge(),
            slug_of=lambda root: SLUG, merge_binding_of=lambda root: ("merge", True),
            branch_pattern_of=lambda root: "issue-<num>-<slug>")
        self.readings(svc, lambda p: self.weekly(0.1 if p == "work" else 0.9))
        sid = self.on_track(svc, seen=False)
        svc.send_report(sid, self.secret(sid),
                        {**REPORT, "issues": [{"issue": 12, "stage": "building"}], "inbox": []})
        return svc, sid

    def take_over(self, svc):
        self.readings(svc, lambda p: self.weekly(0.9 if p == "work" else 0.1))
        self.tick(svc, 120)
        first, takeover = self.rows("manager.started")
        self.assertEqual((first["profile"], takeover["profile"]), ("work", "home"))
        self.assertIs(takeover["takeover"], True)

    def test_a_takeover_the_console_launched_on_another_account_merges_its_own_pull_request(self):
        svc, sid = self.started_on_work()
        self.take_over(svc)
        self.deliver(svc, TAKEOVER)
        verdict = self.judge(svc, sid, TAKEOVER, "t-1")
        self.assertEqual((verdict.decision, verdict.verb, dict(verdict.target)),
                         ("allow", "merge", {"pr": 7, "head": SHA}))
        self.assertEqual(self.rows("manager.started")[-1]["short_id"], "bbbbbbbb")
        judged = self.rows("permit.judged")[-1]
        self.assertEqual((judged["session_id"], judged["decision"]), (TAKEOVER, "allow"))

    def test_a_session_carrying_the_sprints_name_is_refused_beside_the_launched_takeover(self):
        svc, sid = self.started_on_work()
        self.take_over(svc)
        self.deliver(svc, TAKEOVER)
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": NAMESAKE, "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle",
            "name": self.name(sid)})])
        self.deliver(svc, NAMESAKE, run="r-2")
        refused = self.judge(svc, sid, NAMESAKE, "t-2")
        self.assertEqual((refused.decision, refused.reason), ("deny", permit.NOT_MANAGER))
        self.assertEqual(self.judge(svc, sid, TAKEOVER, "t-3").decision, "allow")

    def test_the_previous_managers_session_is_refused_after_the_takeover(self):
        svc, sid = self.started_on_work()
        self.deliver(svc, FIRST)
        before = self.judge(svc, sid, FIRST, "t-0")
        self.assertEqual(before.decision, "allow")
        self.take_over(svc)
        after = self.judge(svc, sid, FIRST, "t-1")
        self.assertEqual((after.decision, after.reason), ("deny", permit.NOT_MANAGER))

    def test_the_started_row_records_only_a_valid_printed_short_id(self):
        for ids in (["aaaaaaaa"], [None], ["AAAAAAAA"], ["aaaaaaa"], ["aaaaaaaa-1111"]):
            with self.subTest(ids=ids):
                self.setUp()
                self.launches = support.Launches(ids=ids)
                svc = self.begin()
                svc.state_goal("owner/p01", GOAL)
                self.queued.run_next()
                row = self.rows("manager.started")[-1]
                if ids == ["aaaaaaaa"]:
                    self.assertEqual(row["short_id"], "aaaaaaaa")
                else:
                    self.assertNotIn("short_id", row)
        self.setUp()
        self.launches = support.Launches(fail=["boom"], ids=["aaaaaaaa"])
        svc = self.begin()
        svc.state_goal("owner/p01", GOAL)
        self.queued.run_next()
        self.assertNotIn("short_id", self.rows("manager.failed")[-1])
