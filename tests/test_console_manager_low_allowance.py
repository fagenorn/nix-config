"""The console warns a manager whose account has 15 percent or less of its weekly allowance left (issue 2488); the
fixtures are those of `test_console_idle_service`.

Run: just agent-workflow-tests
"""
from dataclasses import replace
from datetime import datetime, timezone

from .test_console_idle_service import IdleCase
from agent_tools.console import capacity, signin

from .test_console_reports import REPORT
from .test_console_revive_service import FAR, T0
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
        for needle in ("sprint report", "another account", "weekly allowance"):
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

    def stoppable(self, home, read=True):
        """`started` with a stopper and the manager listed idle on `work`, warned at 10 seconds and, with `read`, having read it."""
        svc, sid = self.started(home, stopper=self.stopper)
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
