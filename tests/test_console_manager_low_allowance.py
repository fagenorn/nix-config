"""The console warns a manager whose account has 15 percent or less of its weekly allowance left (issue 2488); the
fixtures are those of `test_console_idle_service`.

Run: just agent-workflow-tests
"""
from dataclasses import replace
from datetime import datetime, timezone
from unittest import mock

from .test_console_idle_service import IdleCase
from agent_tools.console import capacity, engine_runs, revive, signin
from agent_tools.delivery.engine_ledger import RunState

from .test_console_reports import REPORT
from .test_console_messages import PARTS
from .test_console_revive_service import FAR, GOAL, T0
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log
WEEK = 7 * 86400


class LowAllowanceTest(IdleCase):
    def read(self, svc, work, home, reset=FAR):
        """The newest readings: `work` at utilization `work` with its week reset at `reset`, `home` at `home`."""
        self.readings(svc, lambda p: self.weekly(work, reset) if p == "work" else (
            self.exhausted(FAR) if home is None else self.weekly(home)))

    def warnings(self):
        return [row for row in self.rows("sprint.messaged") if "low_allowance" in row]

    def relays(self):
        return [n for n in self.nudges if n.route == "relay"]

    def started(self, home, **overrides):
        """A service on `work` and `home` with a listed manager on `work` and no warning yet."""
        dirs = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(dirs.values()), **overrides)
        self.svc = svc
        sid = self.arrive(svc)
        self.listed_now(sid)
        self.read(svc, 0.5, home)
        svc.poll_sessions()
        return svc, sid

    def restarted(self, **overrides):
        """A second service over the same store and registry, as after a restart of the console."""
        dirs = self.profiles(work=None, home=None)
        self.svc = svc = self.begin(profile_dirs=list(dirs.values()), **overrides)
        return svc

    def engine(self, svc, **members):
        """The one engine run the manager `s-1` started, as the next engine poll reads it (`members` replace the moving run's)."""
        run = RunState(**{"run": "12-20261121T160000Z-ab12", "project": "owner/p01", "issue": 12, "stage": "building",
                          "step": None, "wait": None, "stop": None, "done": False, "last_event": self.log_clock(), "process": None,
                          "alive": False, "engine_alive": True, "starter": "s-1", **members})
        svc._engine = mock.Mock(poll=lambda: engine_runs.EnginePoll((run,), ()))
        svc.poll_engine_runs()

    def test_a_manager_at_14_percent_is_warned_once_per_reset_period(self):
        svc, sid = self.started(home=0.40)
        for seconds in (10, 20, 30):
            self.poll(svc, seconds)
        self.assertEqual(self.warnings(), [])
        self.read(svc, 0.86, 0.40)
        for seconds in (40, 50, 60, 70):
            self.poll(svc, seconds)
        (row,) = self.warnings()
        self.assertEqual(row["sprint_id"], sid)
        self.assertTrue(row["text"].startswith("Low-allowance warning:"))
        for needle in ("sprint report", "weekly allowance", "end your turn", "start no new delivery", "until this session is moved",
                       "no promise of a move when no other account has room"):
            self.assertIn(needle, row["text"])
        reset = datetime.fromtimestamp(FAR, timezone.utc).isoformat()
        self.assertTrue(row["low_allowance"].endswith("@" + reset), row["low_allowance"])
        self.assertEqual(len(self.relays()), 1)
        self.assertEqual(self.relays()[0].session_id, "s-1")
        # a new week reset at 14 percent is a new period: a second row
        self.read(svc, 0.86, 0.40, reset=FAR + WEEK)
        self.poll(svc, 80)
        self.poll(svc, 90)
        rows = self.warnings()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["low_allowance"], rows[1]["low_allowance"])
        self.assertEqual(rows[1]["text"], rows[0]["text"])
        # 16 percent left in a further period: none
        self.read(svc, 0.84, 0.40, reset=FAR + 2 * WEEK)
        self.poll(svc, 100)
        self.assertEqual(len(self.warnings()), 2)
        # with the other account out as well, the one warning is still appended
        self.setUp()
        svc, sid = self.started(home=None)
        self.read(svc, 0.86, None)
        for seconds in (10, 20, 30):
            self.poll(svc, seconds)
        self.assertEqual(len(self.warnings()), 1)
        self.assertEqual(len(self.relays()), 1)

    def stoppable(self, home, read=True, **overrides):
        """`started` with a stopper and the manager listed idle on `work`, warned at 10 seconds and, with `read`, having read it."""
        svc, sid = self.started(home, stopper=self.stopper, **overrides)
        self.listed["s-1"] = self.observed(sid=sid)
        self.read(svc, 0.86, home)
        self.poll(svc, 10)
        self.assertEqual(len(self.warnings()), 1)
        if not read:
            return svc, sid
        self.append(svc, [("sprint.read", "owner/p01", {  # the manager reads it, so no unread wake stops it
            "sprint_id": sid, "through": svc._sprints[sid].messages[-1].message_id})])
        return svc, sid

    def assert_moved(self, svc):
        self.assertEqual(self.stops, [("s-1", "work", 1)])
        self.assertEqual([c.profile for c in self.launches.calls], ["work", "home"])
        started = self.rows("manager.started")[-1]
        self.assertEqual((started["profile"], started["takeover"], started["moved"]), ("home", True, True))
        view = capacity.capacity_view(svc._profiles, svc._capacity, svc._clock(), svc._signins)
        (work,) = [e for e in view["profiles"] if e["profile"] == "work"]
        self.assertEqual(work["week_left"], 14)

    def report(self, svc, sid, seconds):
        self.now[0] = T0 + seconds
        svc.send_report(sid, self.secret(sid), {**REPORT, "status": f"reported at {seconds}"})

    def test_a_warned_manager_moves_after_its_report_or_ten_minutes_and_only_to_an_account_with_room(self):
        with self.subTest("the report"):
            svc, sid = self.stoppable(0.40)
            self.poll(svc, 300)
            self.assertEqual(self.stops, [])
            self.report(svc, sid, 310)
            self.assertEqual(self.stops, [])
            self.poll(svc, 320)
            self.assert_moved(svc)
        with self.subTest("ten minutes"):
            self.setUp()
            svc, sid = self.stoppable(0.40)
            self.poll(svc, 10 + 540)
            self.assertEqual(self.stops, [])
            self.assertEqual([c.profile for c in self.launches.calls], ["work"])
            self.poll(svc, 10 + 600)
            self.assert_moved(svc)
        with self.subTest("a working session waits for an idle reading"):
            self.setUp()
            svc, sid = self.stoppable(0.40)
            self.report(svc, sid, 310)
            self.seen_row(svc, sid, state="working")
            self.poll(svc, 320)
            self.assertEqual(self.stops, [])
            self.assertEqual([c.profile for c in self.launches.calls], ["work"])
            self.seen_row(svc, sid, state="idle")
            self.poll(svc, 330)
            self.assert_moved(svc)
        for name, home in (("another account at 10 left", 0.90), ("another account out", None)):
            with self.subTest(name):
                self.setUp()
                svc, sid = self.stoppable(home)
                self.report(svc, sid, 310)
                for seconds in (320, 600, 10 + 1200):
                    self.poll(svc, seconds)
                self.assertEqual(len(self.warnings()), 1)
                self.assertEqual(self.stops, [])
                self.assertEqual([c.profile for c in self.launches.calls], ["work"])

    def test_a_reading_with_no_week_reset_is_warned_once(self):
        svc, sid = self.started(home=0.40)
        self.read(svc, 0.86, 0.40, reset=None)
        for seconds in (10, 20, 30):
            self.poll(svc, seconds)
        (row,) = self.warnings()
        self.assertEqual(row["sprint_id"], sid)

    def test_a_sign_in_email_learned_after_the_warning_sends_no_second_one(self):
        svc, sid = self.started(home=0.40)
        self.read(svc, 0.86, 0.40)
        self.poll(svc, 10)
        self.assertEqual(len(self.warnings()), 1)
        self.append(svc, [(signin.READING, None, {"profile": "work", "state": "signed_in", "ends_at": None,
                                                  "account": "a@example.invalid", "account_seq": 0})])
        for seconds in (20, 30):
            self.poll(svc, seconds)
        self.assertEqual(len(self.warnings()), 1)

    def test_a_repeated_report_after_the_warning_makes_the_move_due(self):
        svc, sid = self.started(home=0.40, stopper=self.stopper)
        self.listed["s-1"] = self.observed(sid=sid)
        self.now[0] = T0 + 5
        svc.send_report(sid, self.secret(sid), REPORT)
        self.read(svc, 0.86, 0.40)
        self.poll(svc, 10)
        self.assertEqual(len(self.warnings()), 1)
        self.append(svc, [("sprint.read", "owner/p01", {
            "sprint_id": sid, "through": svc._sprints[sid].messages[-1].message_id})])
        self.now[0] = T0 + 20
        svc.send_report(sid, self.secret(sid), REPORT)  # the same report, within five minutes of the one before the warning
        self.poll(svc, 30)
        self.assert_moved(svc)

    def test_a_warned_manager_whose_starter_owns_its_low_account_moves_to_the_account_with_room(self):
        svc, sid = self.stoppable(0.60)
        with svc._ingest:
            svc._account_owners = {"work": "colleague"}
            svc._sprints[sid] = replace(svc._sprints[sid], started_by="colleague")
        self.poll(svc, 10 + 600)
        self.assert_moved(svc)

    def test_a_warned_manager_with_its_warning_unread_moves_at_ten_minutes_and_is_not_woken_in_place(self):
        svc, sid = self.stoppable(0.40, read=False)
        self.poll(svc, 310)  # the second relay of the unread warning
        for seconds in (610, 620):  # the wake of an unread message is due at 610 too, with the move
            self.poll(svc, seconds)
        self.assert_moved(svc)

    def test_a_warned_manager_with_its_warning_unread_and_no_account_to_move_to_is_still_woken_in_place(self):
        for name, home in (("another account at 10 left", 0.90), ("another account out", None)):
            with self.subTest(name):
                self.setUp()
                svc, sid = self.stoppable(home, read=False)
                for seconds in (310, 610, 620):
                    self.poll(svc, seconds)
                self.assertEqual([n.route for n in self.nudges if n.route == "wake"], ["wake"])
                self.assertEqual([c.profile for c in self.launches.calls], ["work"])

    def test_a_warned_manager_with_its_warning_unread_at_the_revival_limit_is_woken_in_place(self):
        svc, sid = self.stoppable(0.40, read=False)
        self.append(svc, [("manager.woken", "owner/p01", {
            "sprint_id": sid, "goal": GOAL, "session_id": "s-1", "ok": True, "back": True})] * revive.LIMIT)
        for seconds in (310, 610, 620, 1500):
            self.poll(svc, seconds)
        self.assertEqual([n.route for n in self.nudges if n.route == "wake"], ["wake"])  # the wake's own stop, then no move
        self.assertEqual([c.profile for c in self.launches.calls], ["work"])

    def test_a_warned_manager_whose_engine_run_is_moving_or_waiting_is_moved_once_the_run_ends(self):
        for name, members in (("moving", {}), ("waiting", {"wait": {"wait": "host-slot", "until": None, "since": "2027-01-15T07:59:00Z"}})):
            with self.subTest(name):
                self.setUp()
                svc, sid = self.stoppable(0.40)
                self.engine(svc, **members)
                for seconds in (310, 10 + 600, 1500):
                    self.poll(svc, seconds)
                self.assertEqual(self.stops, [])
                self.assertEqual([c.profile for c in self.launches.calls], ["work"])
                self.engine(svc, done=True)
                self.poll(svc, 1510)
                self.assert_moved(svc)

    def test_a_warned_manager_whose_sprint_is_paused_or_waits_is_not_moved_until_it_is_not(self):
        until = (datetime.fromtimestamp(T0 + 5000, timezone.utc)).isoformat()
        for name, stated in (("paused", {"paused": "freeing an account"}),
                             ("a stated wait", {"wait_until": until, "wait_reason": "the reset"})):
            with self.subTest(name):
                self.setUp()
                svc, sid = self.stoppable(0.40)
                self.report(svc, sid, 20)
                self.now[0] = T0 + 30
                svc.send_report(sid, self.secret(sid), {**REPORT, "status": "holding", **stated})
                for seconds in (40, 10 + 600, 1500):
                    self.poll(svc, seconds)
                self.assertEqual(self.stops, [])
                self.assertEqual([c.profile for c in self.launches.calls], ["work"])
                self.now[0] = T0 + 1600
                svc.send_report(sid, self.secret(sid), {**REPORT, "status": "released"})
                self.poll(svc, 1610)
                self.assert_moved(svc)

    def test_an_early_move_is_no_revival_of_the_three_an_hour(self):
        svc, sid = self.stoppable(0.40)
        self.poll(svc, 10 + 600)
        self.assert_moved(svc)
        state = svc._sprints[sid]
        self.assertEqual([r.early for r in state.revivals], [True])
        self.assertEqual(revive.counted(state, int((T0 + 700) * 1000)), 0)

    def test_a_called_off_early_move_is_not_tried_again_and_stays_called_off_after_a_restart(self):
        svc, sid = self.stoppable(0.40, listing=self.hooked_listing())
        self.sid = sid
        self.on_listing = lambda: svc.set_exclusion("home", True)  # the only target loses its room before the stop
        self.poll(svc, 10 + 600)
        self.assertEqual(self.stops, [])
        (held,) = [r for r in self.rows("manager.held") if "low_allowance" in r]
        self.assertEqual(svc._sprints[sid].low_cancelled, (held["low_allowance"],))
        svc.set_exclusion("home", False)
        self.poll(svc, 10 + 700)
        self.assertEqual(self.stops, [])
        again = self.restarted(stopper=self.stopper, listing=lambda: dict(self.listed))
        self.assertEqual(again._sprints[sid].low_cancelled, (held["low_allowance"],))
        self.read(again, 0.86, 0.40)
        self.poll(again, 10 + 800)
        self.assertEqual(self.stops, [])
        self.assertEqual([c.profile for c in self.launches.calls], ["work"])

    def test_a_restart_sends_no_second_warning(self):
        svc, sid = self.started(home=0.40)
        self.read(svc, 0.86, 0.40)
        self.poll(svc, 10)
        self.assertEqual(len(self.warnings()), 1)
        self.nudges.clear()
        again = self.restarted()
        self.read(again, 0.86, 0.40)
        for seconds in (20, 30):
            self.poll(again, seconds)
        self.assertEqual(len(self.warnings()), 1)
        self.assertEqual(self.relays(), [])

    def test_a_warning_under_an_unknown_week_reset_does_not_silence_the_warning_of_a_known_one(self):
        svc, sid = self.started(home=0.40)
        self.read(svc, 0.86, 0.40, reset=None)
        self.poll(svc, 10)
        self.assertTrue(self.warnings()[0]["low_allowance"].endswith("@unknown"))
        self.read(svc, 0.86, 0.40, reset=FAR + WEEK)
        self.poll(svc, 20)
        rows = self.warnings()
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[1]["low_allowance"].endswith("@" + datetime.fromtimestamp(FAR + WEEK, timezone.utc).isoformat()))

    def test_an_account_with_no_week_reset_is_warned_once_per_drop_and_is_never_moved_early(self):
        """14 percent with no reset time: one warning, however many polls and however long after it (no early move: the
        account's reset time is unknown, so only its being out moves the manager); a reading above 15 percent and then
        14 again is a second drop, a second warning, and again no early move."""
        day = 86400
        svc, sid = self.started(home=0.40, stopper=self.stopper)
        self.listed["s-1"] = self.observed(sid=sid)
        self.read(svc, 0.86, 0.40, reset=None)
        for seconds in (10, 20, 30):
            self.poll(svc, seconds)
        self.assertEqual(len(self.warnings()), 1)
        self.append(svc, [("sprint.read", "owner/p01", {  # the manager read W1, so no unread wake stops it
            "sprint_id": sid, "through": svc._sprints[sid].messages[-1].message_id})])
        self.report(svc, sid, 40)
        for seconds in (50, 10 + 600, 2 * 600):
            self.poll(svc, seconds)
        self.assertEqual(self.stops, [])
        self.assertEqual([c.profile for c in self.launches.calls], ["work"])
        self.read(svc, 0.0, 0.40, reset=None)
        self.poll(svc, day)
        self.read(svc, 0.86, 0.40, reset=None)
        for seconds in (day + 10, day + 20, 2 * day):
            self.poll(svc, seconds)
        self.assertEqual(len(self.warnings()), 2)
        self.append(svc, [("sprint.read", "owner/p01", {"sprint_id": sid, "through": svc._sprints[sid].messages[-1].message_id})])
        self.report(svc, sid, 2 * day + 10)
        self.poll(svc, 2 * day + 700)
        self.assertEqual(self.stops, [])
        self.assertEqual([c.profile for c in self.launches.calls], ["work"])
        self.assertEqual([r for r in self.rows("manager.held") if "low_allowance" in r], [])
        self.assertEqual(svc._sprints[sid].low_cancelled, ())

    def test_another_profile_reading_the_same_account_above_15_percent_does_not_end_the_manager_period_with_no_reset_time(self):
        """work (the manager's) reads 14 percent of account acct-1 with no reset time while home reads acct-1 at 60 percent
        left on every other poll: one warning, not one per poll."""
        svc, sid = self.started(home=0.40)

        def readings(home_utilization):
            self.append(svc, [(capacity.READING, None, {"profile": "work", "account": "acct-1", **self.weekly(0.86, None)}),
                              (capacity.READING, None, {"profile": "home", "account": "acct-1", **self.weekly(home_utilization, None)})])
        for seconds in (10, 20, 30, 40, 50, 60):
            readings(0.4 if seconds % 20 == 0 else 0.86)
            self.poll(svc, seconds)
        self.assertEqual(len(self.warnings()), 1)
        self.assertEqual(len(self.relays()), 1)

    def test_a_profile_signed_into_the_managers_account_reading_above_15_percent_on_alternate_polls_does_not_repeat_the_warning(self):
        """work (the manager's) reads 14 percent with no reset time on every poll, and home, signed into the same account,
        reads 60 percent on every other poll: the capacity view shows the account's newest reading, so its entry for work
        alternates 14 and 60, but work's own reading never rises: exactly one warning over six polls and no early move."""
        svc, sid = self.started(home=0.40, stopper=self.stopper)
        self.listed["s-1"] = self.observed(sid=sid)
        self.append(svc, [(signin.READING, None, {"profile": name, "state": "signed_in", "ends_at": None,
                                                  "account": "acct-1", "account_seq": 0}) for name in ("work", "home")])
        for number, seconds in enumerate((10, 20, 30, 40, 50, 60)):
            rows = [(capacity.READING, None, {"profile": "work", "account": "acct-1", **self.weekly(0.86, None)})]
            if number % 2:
                rows.append((capacity.READING, None, {"profile": "home", "account": "acct-1", **self.weekly(0.4, None)}))
            self.append(svc, rows)
            self.poll(svc, seconds)
        self.assertEqual(len(self.warnings()), 1)
        self.assertEqual(self.stops, [])
        self.assertEqual([r for r in self.rows("manager.held") if "low_ended" in r], [])

    def test_a_reading_with_a_reset_time_after_one_without_is_its_own_warning_and_its_early_move_waits_for_it(self):
        svc, sid = self.started(home=0.40, stopper=self.stopper)
        self.listed["s-1"] = self.observed(sid=sid)
        self.read(svc, 0.86, 0.40, reset=None)
        self.poll(svc, 10)
        self.append(svc, [("sprint.read", "owner/p01", {"sprint_id": sid, "through": svc._sprints[sid].messages[-1].message_id})])
        self.poll(svc, 10 + 600)
        self.assertEqual(self.stops, [])
        self.read(svc, 0.86, 0.40)
        self.poll(svc, 800)
        self.assertEqual(len(self.warnings()), 2)
        self.assertEqual(self.stops, [])
        self.append(svc, [("sprint.read", "owner/p01", {"sprint_id": sid, "through": svc._sprints[sid].messages[-1].message_id})])
        self.poll(svc, 800 + 540)
        self.assertEqual(self.stops, [])
        self.poll(svc, 800 + 600)
        self.assert_moved(svc)

    def test_a_called_off_early_move_of_an_unknown_week_reset_is_forgotten_by_the_next_weeks_warning(self):
        svc, sid = self.started(home=0.40)
        key = "work@unknown"
        self.append(svc, [("sprint.messaged", "owner/p01", {
            "sprint_id": sid, "goal": GOAL, "text": "warning", "low_allowance": key}),
            ("manager.held", "owner/p01", {"sprint_id": sid, "goal": GOAL, "low_allowance": key})])
        self.assertEqual(svc._sprints[sid].low_cancelled, (key,))
        self.append(svc, [("sprint.messaged", "owner/p01", {
            "sprint_id": sid, "goal": GOAL, "text": "warning", "low_allowance": key})])
        self.assertEqual(svc._sprints[sid].low_cancelled, ())

    def test_several_managers_on_one_low_account_are_each_warned_once_and_each_moves_to_the_account_with_most_room(self):
        dirs = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(dirs.values()), stopper=self.stopper)
        self.svc = svc
        first = self.arrive(svc)
        second = svc.state_goal("owner/p01", "make the exporter resumable")
        self.queued.run_next()
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": "s-2", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle", "name": self.name(second),
            "profile": "work"})])
        svc.send_brief(second, self.secret(second), PARTS)
        svc.approve_brief("owner/p01", second, 1)
        svc.send_report(second, self.secret(second), REPORT)
        self.drain()
        self.listed["s-1"] = self.observed(sid=first)
        self.listed["s-2"] = self.observed("s-2", sid=second)
        self.read(svc, 0.86, 0.40)
        svc.poll_sessions()
        self.poll(svc, 10)
        self.assertEqual(sorted(row["sprint_id"] for row in self.warnings()), sorted((first, second)))
        for sprint_id in (first, second):
            self.append(svc, [("sprint.read", "owner/p01", {
                "sprint_id": sprint_id, "through": svc._sprints[sprint_id].messages[-1].message_id})])
        self.poll(svc, 10 + 600)
        self.assertEqual(sorted((session, profile) for session, profile, _ in self.stops), [("s-1", "work"), ("s-2", "work")])
        self.assertEqual([c.profile for c in self.launches.calls][-2:], ["home", "home"])
        self.assertEqual(len(self.warnings()), 2)
