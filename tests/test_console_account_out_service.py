"""The service clears the no-progress mark at the reset of its manager's account (issue 2400, ADR-console-117); the
fixtures are those of `test_console_idle_service`.

Run: just agent-workflow-tests
"""
import sqlite3
from unittest import mock

from agent_tools.console import nudge, service, signin, sprints
from . import console_test_support as support
from .test_console_idle_service import RESET, IdleCase
from .test_console_questions import ROUND
from .test_console_revive_service import GOAL, T0
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log


class AccountOutServiceTest(IdleCase):
    def arrived(self, listed=True):
        """A service on two profiles with an on-track sprint; its manager runs on `work`."""
        dirs = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(dirs.values()))
        sid = self.arrive(svc)
        if listed:
            self.listed_now(sid)
        return svc, sid, list(dirs.values())

    def mark(self, svc, sid, seconds):
        self.now[0] += seconds
        self.append(svc, [("manager.no_progress", "owner/p01", {"sprint_id": sid, "goal": GOAL, "status": None})])

    def report(self, svc, seconds, work):
        """A reading of each profile `seconds` on: `work` for the manager's profile, room for the other."""
        self.now[0] += seconds
        self.readings(svc, lambda p: work if p == "work" else self.weekly(0.1))

    def continued(self):
        return self.rows("sprint.continued")

    def test_the_reset_records_a_marked_sprint_continued_even_across_a_restart(self):
        with self.subTest("out after the mark, then room"):
            svc, sid, _ = self.arrived()
            self.mark(svc, sid, 100)
            self.report(svc, 100, self.exhausted(RESET))
            self.poll(svc, 300)
            self.poll(svc, 900)
            self.assertEqual(self.continued(), [])
            self.report(svc, 0, self.weekly(0.1))
            self.poll(svc, 1000)
            self.assertEqual(self.continued(), [{"sprint_id": sid, "goal": GOAL}])
            self.assertIsNone(svc._sprints[sid].no_progress_at)
            self.poll(svc, 1100)
            self.assertEqual(len(self.continued()), 1)
        with self.subTest("a reading with no known reset stays out until a reading that is not out"):
            self.setUp()
            svc, sid, _ = self.arrived()
            self.mark(svc, sid, 100)
            self.report(svc, 100, self.exhausted(None))
            self.poll(svc, 5000)
            self.assertEqual(self.continued(), [])
            self.report(svc, 0, self.weekly(0.1))
            self.poll(svc, 5100)
            self.assertEqual(len(self.continued()), 1)
        with self.subTest("a restart after the reset and before any poll"):
            self.setUp()
            svc, sid, dirs = self.arrived()
            self.mark(svc, sid, 100)
            self.report(svc, 100, self.exhausted(RESET))
            self.assertEqual(self.continued(), [])
            svc.close()
            self.now[0] = T0 + 4200
            second = self.begin(profile_dirs=dirs)
            self.assertEqual(self.continued(), [])
            self.poll(second, 4200)
            self.assertEqual(self.continued(), [{"sprint_id": sid, "goal": GOAL}])
            self.assertIsNone(second._sprints[sid].no_progress_at)
            self.poll(second, 4300)
            self.assertEqual(len(self.continued()), 1)
        with self.subTest("out only before the mark"):
            self.setUp()
            svc, sid, _ = self.arrived()
            self.report(svc, 50, self.exhausted(RESET - 3500))
            self.mark(svc, sid, 150)
            self.report(svc, 100, self.weekly(0.1))
            self.poll(svc, 400)
            self.poll(svc, 4000)
            self.assertEqual(self.continued(), [])
            self.assertIsNotNone(svc._sprints[sid].no_progress_at)
        with self.subTest("a mark set with room and no out reading after it"):
            self.setUp()
            svc, sid, _ = self.arrived()
            self.report(svc, 50, self.weekly(0.1))
            self.mark(svc, sid, 50)
            self.poll(svc, 400)
            self.assertEqual(self.continued(), [])
            self.assertIsNotNone(svc._sprints[sid].no_progress_at)

    def test_a_mark_set_after_a_room_reading_is_not_cleared_by_an_earlier_out_readings_reset(self):
        svc, sid, _ = self.arrived()
        self.report(svc, 50, self.exhausted(RESET))
        self.report(svc, 50, self.weekly(0.1))
        self.mark(svc, sid, 100)
        for seconds in (400, 900, 1500):
            self.poll(svc, seconds)
        self.assertEqual(self.continued(), [])
        self.assertIsNotNone(svc._sprints[sid].no_progress_at)

    def test_the_reset_of_an_account_read_out_through_another_profile_clears_the_mark(self):
        svc, sid, _ = self.arrived()
        self.append(svc, [signin.entry(name, signin.Status("signed_in", None, "acct-1"))
                          for name in ("work", "home")])
        self.report(svc, 50, self.weekly(0.1))
        self.mark(svc, sid, 50)
        self.now[0] += 50
        self.append(svc, [("capacity.reading", None, {"profile": "home", **self.exhausted(RESET)})])
        self.poll(svc, 300)
        self.assertEqual(self.continued(), [])
        self.assertIn("no allowance left", self.entry(svc, sid)["now_text"])
        self.poll(svc, 4000)
        self.assertEqual(self.continued(), [{"sprint_id": sid, "goal": GOAL}])
        self.assertIsNone(svc._sprints[sid].no_progress_at)

    def test_the_reset_of_an_account_read_out_through_one_profile_and_room_through_another_clears_the_mark(self):
        svc, sid, _ = self.arrived()
        self.append(svc, [signin.entry(name, signin.Status("signed_in", None, "acct-1"))
                          for name in ("work", "home")])
        self.report(svc, 50, self.weekly(0.1))
        self.mark(svc, sid, 50)
        self.now[0] += 50
        self.append(svc, [("capacity.reading", None, {"profile": "home", **self.exhausted(RESET)})])
        self.poll(svc, 300)
        self.assertEqual(self.continued(), [])
        self.now[0] += 100
        self.append(svc, [("capacity.reading", None, {"profile": "work", **self.weekly(0.1)})])
        self.poll(svc, 400)
        self.assertEqual(self.continued(), [{"sprint_id": sid, "goal": GOAL}])
        self.assertIsNone(svc._sprints[sid].no_progress_at)

    def test_a_mark_set_after_an_alias_read_room_is_not_cleared_by_that_alias_reading_room_again(self):
        svc, sid, _ = self.arrived()
        self.append(svc, [signin.entry(name, signin.Status("signed_in", None, "acct-1"))
                          for name in ("work", "home")])
        self.now[0] += 50
        self.append(svc, [("capacity.reading", None, {"profile": "work", **self.exhausted(None)})])
        self.now[0] += 50
        self.append(svc, [("capacity.reading", None, {"profile": "home", **self.weekly(0.1)})])
        self.mark(svc, sid, 50)
        self.now[0] += 50
        self.append(svc, [("capacity.reading", None, {"profile": "home", **self.weekly(0.1)})])
        for seconds in (400, 900):
            self.poll(svc, seconds)
        self.assertEqual(self.continued(), [])
        self.assertIsNotNone(svc._sprints[sid].no_progress_at)

    def test_an_ended_sprint_is_not_recorded_continued_at_the_reset(self):
        svc, sid, _ = self.arrived()
        self.mark(svc, sid, 100)
        self.report(svc, 100, self.exhausted(RESET))
        self.append(svc, [("sprint.stop_requested", "owner/p01", {"sprint_id": sid}),
                          ("manager.stopped", "owner/p01", {"sprint_id": sid})])
        self.assertIsNotNone(sprints.ended_at(svc._sprints[sid]))
        self.report(svc, 0, self.weekly(0.1))
        self.poll(svc, 4200)
        self.assertEqual(self.continued(), [])

    def test_a_manager_whose_profile_is_gone_is_not_recorded_continued_without_a_reading_of_room(self):
        svc, sid, dirs = self.arrived()
        self.mark(svc, sid, 100)
        self.report(svc, 100, self.exhausted(RESET))
        svc.close()
        self.now[0] = T0 + 4200
        second = self.begin(profile_dirs=[d for d in dirs if d.name != "work"])
        self.poll(second, 4200)
        self.poll(second, 4300)
        self.assertEqual(self.continued(), [])
        self.assertIsNotNone(second._sprints[sid].no_progress_at)

    def test_a_sprint_with_a_stop_requested_is_not_one_another_account_has_room_for(self):
        svc, sid, _ = self.arrived()
        self.report(svc, 100, self.exhausted(RESET))
        self.poll(svc, 300)
        self.assertIs(self.entry(svc, sid)["room"], True)
        self.append(svc, [("sprint.stop_requested", "owner/p01", {"sprint_id": sid})])
        self.assertIsNone(sprints.ended_at(svc._sprints[sid]))
        self.poll(svc, 400)
        self.assertIs(self.entry(svc, sid)["room"], False)

    def test_a_marked_sprint_out_of_allowance_is_moved_to_the_account_with_room_and_recorded_continued(self):
        svc, sid = self.listed_out()
        self.append(svc, [("manager.no_progress", "owner/p01", {"sprint_id": sid, "goal": GOAL, "status": None})])
        self.assertIsNotNone(svc._sprints[sid].no_progress_at)
        self.assertEqual((self.stops, [c.profile for c in self.launches.calls]), ([], ["work"]))
        self.poll(svc, 300)
        self.assertEqual(len(self.stops), 1)
        self.assertEqual([c.profile for c in self.launches.calls], ["work", "home"])
        kinds = [row[2] for row in support.log_rows(self.store) if row[2] in ("sprint.continued", "manager.started")]
        self.assertEqual(kinds, ["manager.started", "sprint.continued", "manager.started"])
        self.assertEqual(self.continued(), [{"sprint_id": sid, "goal": GOAL}])
        started = self.rows("manager.started")[-1]
        self.assertEqual((started["profile"], started["moved"], started["continued"]), ("home", True, True))
        self.assertIsNone(svc._sprints[sid].no_progress_at)

    def test_a_takeover_whose_start_row_cannot_be_written_records_no_continued_row_and_keeps_the_mark(self):
        svc, sid = self.listed_out()
        self.append(svc, [("manager.no_progress", "owner/p01", {"sprint_id": sid, "goal": GOAL, "status": None})])
        svc.log._connection.execute(
            "CREATE TRIGGER no_start BEFORE INSERT ON events WHEN NEW.kind = 'manager.started' "
            "BEGIN SELECT RAISE(ABORT, 'injected'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected"):
            self.poll(svc, 300)
        self.assertEqual([c.profile for c in self.launches.calls], ["work", "home"])
        self.assertEqual((self.continued(), len(self.rows("manager.started"))), ([], 1))
        self.assertIsNotNone(svc._sprints[sid].no_progress_at)

    def cards(self, svc):
        return [i["action"] for i in self.live(svc)["inbox"]["open"] if i["reason"] == "account_out"]

    def test_a_listed_manager_the_console_has_no_stopper_to_move_gets_no_card_promising_a_move(self):
        for label, marked in (("marked", True), ("unmarked", False)):
            with self.subTest(label):
                self.setUp()
                svc, sid, _ = self.arrived()
                if marked:
                    self.mark(svc, sid, 100)
                self.report(svc, 100, self.exhausted(RESET))
                self.poll(svc, 300)
                self.assertIs(self.entry(svc, sid)["room"], True)
                self.assertEqual(self.cards(svc), [])
        with self.subTest("with a stopper, a manager that still works is not moved and the row reads the reset, no card"):
            self.setUp()
            svc, sid = self.listed_out()
            self.append(svc, [("manager.no_progress", "owner/p01", {"sprint_id": sid, "goal": GOAL, "status": None})])
            self.seen_row(svc, sid, state="working")
            self.poll(svc, 200)
            self.assertEqual(self.stops, [])
            self.assertEqual(self.cards(svc), [])
            self.assertNotIn("moving", self.entry(svc, sid)["now_text"])
            self.assertIn("allowance", self.entry(svc, sid)["now_text"])  # the reset text while it works (issue 2539)

    def test_a_working_listed_manager_on_an_out_account_gets_no_move_offer_reservation_or_moving_row(self):
        reserved = []

        class Counted(service._ListedMoveReservation):
            def __init__(self, *args, **kwargs):
                reserved.append(args)
                super().__init__(*args, **kwargs)

        svc, sid = self.listed_out()
        self.seen_row(svc, sid, state="working")
        with svc._ingest:
            svc._move_cancelled.add(sid)  # an earlier move was called off: a note would offer the Move
        with mock.patch.object(service, "_ListedMoveReservation", Counted):
            for seconds in (200, 300, 400):
                self.poll(svc, seconds)
                self.assertEqual(self.stops, [])
                self.assertNotIn(sid, svc._move_notes)
                with self.assertRaises(sprints.Refused):
                    svc.retry_manager("owner/p01", sid)
                self.assertEqual(self.cards(svc), [])
                self.assertNotIn("moving", self.entry(svc, sid)["now_text"])
            self.assertEqual((reserved, self.stops), ([], []))
            with svc._ingest:
                svc._move_cancelled.discard(sid)
            self.seen_row(svc, sid, state="idle")  # a later idle reading moves it as today
            self.poll(svc, 500)
        self.assertEqual(len(self.stops), 1)
        self.assertEqual(len(reserved), 1)

    def test_a_manager_name_carried_by_an_idle_and_a_working_session_is_not_moved_nor_offered_a_move(self):
        reserved = []

        class Counted(service._ListedMoveReservation):
            def __init__(self, *args, **kwargs):
                reserved.append(args)
                super().__init__(*args, **kwargs)

        svc, sid = self.listed_out()
        self.seen_row(svc, sid, state="idle")  # the lowest id is idle ...
        self.seen_row(svc, sid, session_id="s-2", state="working")  # ... another of the name works (issue 2539)
        with svc._ingest:
            svc._move_cancelled.add(sid)
        with mock.patch.object(service, "_ListedMoveReservation", Counted):
            for seconds in (200, 300, 400):
                self.poll(svc, seconds)
                with svc._ingest:
                    self.assertFalse(svc._listed_move_due(svc._sprints[sid], seconds * 1000, cancelled=True))
                self.assertNotIn(sid, svc._move_notes)
                with self.assertRaises(sprints.Refused):
                    svc.retry_manager("owner/p01", sid)
                self.assertEqual(self.cards(svc), [])
                self.assertNotIn("moving", self.entry(svc, sid)["now_text"])
        self.assertEqual((reserved, self.stops), ([], []))

    def test_a_listed_idle_manager_waiting_on_the_owner_is_not_moved_when_its_account_runs_out_until_a_message_arrives(self):
        svc, sid = self.listed_out()
        read = svc.read_inbox(sid, self.secret(sid), confirms=True)  # the manager has read the approved brief: only the card is open
        svc.confirm_read(sid, self.secret(sid), read[-1]["id"])
        svc.ask_questions(sid, self.secret(sid), ROUND)
        for seconds in (200, 300, 400, 500):
            self.poll(svc, seconds)
            self.assertEqual((self.stops, [c.profile for c in self.launches.calls]), ([], ["work"]))
        self.now[0] = T0 + 550
        svc.send_message("owner/p01", sid, "please go on")
        self.poll(svc, 600)
        self.assertEqual(len(self.stops), 1)
        self.assertEqual([c.profile for c in self.launches.calls], ["work", "home"])
        started = self.rows("manager.started")[-1]
        self.assertEqual((started["profile"], started["moved"]), ("home", True))

    def test_a_run_that_ends_between_two_polls_moves_a_listed_idle_manager_waiting_on_the_owner(self):
        svc, sid = self.listed_out()
        read = svc.read_inbox(sid, self.secret(sid), confirms=True)
        svc.confirm_read(sid, self.secret(sid), read[-1]["id"])
        svc.ask_questions(sid, self.secret(sid), ROUND)
        self.poll(svc, 200)
        self.poll(svc, 300)
        self.assertEqual((self.stops, [c.profile for c in self.launches.calls]), ([], ["work"]))
        self.now[0] = T0 + 350
        self.append(svc, [("delivery.gone", "owner/p01", {
            "session_id": "s-9", "run_id": "wf_1", "project": "owner/p01", "issues": [{"issue": 12, "stage": "landed"}]})])
        self.poll(svc, 400)
        self.assertEqual(len(self.stops), 1)
        self.assertEqual([c.profile for c in self.launches.calls], ["work", "home"])

    def test_an_idle_manager_listed_under_an_account_with_room_is_not_moved_and_shows_no_account_wait(self):
        reserved = []

        class Counted(service._ListedMoveReservation):
            def __init__(self, *args, **kwargs):
                reserved.append(args)
                super().__init__(*args, **kwargs)

        svc, sid = self.listed_out()  # the record says `work`, which is out
        self.listed["s-1"] = self.observed(sid=sid, profile="home")  # the listed session runs under `home`, which has room
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": "s-1", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle", "name": self.name(sid),
            "profile": "home"})])
        with mock.patch.object(service, "_ListedMoveReservation", Counted):
            for seconds in (200, 300, 400, 500):
                self.poll(svc, seconds)
                self.assertEqual((self.stops, [c.profile for c in self.launches.calls]), ([], ["work"]))
                self.assertEqual(self.cards(svc), [])
                shown = self.entry(svc, sid)
                self.assertIsNot(shown["room"], True)
                self.assertNotIn("allowance", " ".join(shown[k] or "" for k in ("manager_text", "now_text", "state_text")))
                self.assertNotIn("moving", shown["now_text"])
                self.assertNotIn(sid, svc._move_notes)
                self.assertNotIn(sid, svc._move_cancelled)
        self.assertEqual(reserved, [])

    def registry_row(self, svc, sid, session_id, state, profile):
        """The `session.seen` row the registry poll writes for `session_id`, with the profile it gives it."""
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": session_id, "cwd": "/srv/p01", "repo": "/srv/p01", "state": state,
            "name": self.name(sid), "profile": profile})])

    def turn_end(self, svc, session_id, event, **fields):
        """A Stop or StopFailure hook of `session_id`, received now."""
        self.append(svc, [("session.hook", "owner/p01", {
            "event": event, "session_id": session_id, "cwd": "/srv/p01", "repo": "/srv/p01",
            "received_ms": int(self.now[0] * 1000), **fields})])

    def test_the_real_nodocom_case_a_working_session_on_an_account_with_room_beside_a_stopped_and_a_failed_one_is_never_moved_revived_or_carded(self):
        """The record's manager runs on `work`, which is out. The working `s-2` is on `home`, which has room; `s-1` (`work`)
        is stopped and `s-3` (`home`) failed beside it. Built from helpers older than #2539, so a source without it fails here
        on the assertions: it reads the record's `work` and moves the idle lowest id."""
        svc, sid = self.listed_out()  # the record says `work`, which is out; `home` has room
        self.registry_row(svc, sid, "s-1", "working", "work")
        self.turn_end(svc, "s-1", "Stop")
        self.registry_row(svc, sid, "s-3", "working", "home")
        self.turn_end(svc, "s-3", "StopFailure", error="rate_limit")
        self.registry_row(svc, sid, "s-2", "working", "home")
        self.listed.clear()
        self.listed["s-1"] = self.observed("s-1", sid, profile="work")
        self.listed["s-2"] = self.observed("s-2", sid, status="working", profile="home")
        self.listed["s-3"] = self.observed("s-3", sid, profile="home")
        self.assertEqual({k: (v.state, v.profile) for k, v in svc._sessions.items()},
                         {"s-1": ("idle", "work"), "s-2": ("working", "home"), "s-3": ("limit", "home")})
        for seconds in (200, 300, 400, 900, 1500, 3000):
            self.poll(svc, seconds)
            self.assertEqual((self.stops, self.sprint_profiles()), ([], ["work"]), seconds)
            self.assertEqual(len(self.rows("manager.started")), 1, seconds)
            self.assertEqual(self.rows("manager.woken"), [], seconds)
            self.assertNotIn(sid, svc._move_notes, seconds)
            self.assertNotIn(sid, svc._launching, seconds)
            with self.assertRaises(sprints.Refused):
                svc.retry_manager("owner/p01", sid)
            self.assertEqual(self.cards(svc), [], seconds)
            shown = self.entry(svc, sid)
            self.assertNotIn("allowance", " ".join(shown[k] or "" for k in ("manager_text", "now_text", "state_text")), seconds)
            self.assertNotIn("moving", shown["now_text"], seconds)

    def unprofiled(self, svc, sid):
        """`s-1` folded with no profile row, as a session only a hook has reported is."""
        self.gone(svc)
        self.seen_row(svc, sid, profile=None)
        self.assertIsNone(svc._sessions["s-1"].profile)

    def ended(self, svc, session_id):
        """The SessionEnd hook of `session_id`, received now."""
        self.append(svc, [("session.hook", "owner/p01", {
            "event": "SessionEnd", "session_id": session_id, "cwd": "/srv/p01", "repo": "/srv/p01",
            "received_ms": int(self.now[0] * 1000)})])

    def live_out(self, session_hook=False, **overrides):
        """The record says `work` (room) and names `s-1`, but the live session `s-2` runs under `home`, which is out (issue 2539).

        With `session_hook` the stopper ends the session as its SessionEnd hook does, after the stop."""
        def stopper(session_id, profile):
            self.stopper(session_id, profile)
            if session_hook:
                self.ended(self.svc, session_id)

        svc, sid = self.listed_out(stopper=stopper, readings=False, **overrides)
        self.readings(svc, lambda p: self.exhausted(RESET) if p == "home" else self.weekly(0.1))
        self.seen_row(svc, sid, "s-2", profile="home")
        self.seen_row(svc, sid)  # the latest row naming the manager is `s-1`'s: the record's session, ended below
        self.ended(svc, "s-1")
        self.listed.clear()
        self.listed["s-2"] = self.observed("s-2", sid, profile="home")
        return svc, sid

    def test_a_move_off_the_live_account_runs_to_its_end_when_the_session_ends_after_the_stop_and_resumes_the_live_session(self):
        reserved = []

        class Counted(service._ListedMoveReservation):
            def __init__(self, *args, **kwargs):
                reserved.append(args)
                super().__init__(*args, **kwargs)

        svc, sid = self.live_out(session_hook=True)
        self.transcript("s-1")
        self.transcript("s-2")
        self.assertEqual(svc._manager_profile(svc._sprints[sid]), "home")
        with mock.patch.object(service, "_ListedMoveReservation", Counted):
            self.poll(svc, 300)
        self.assertEqual(len(reserved), 1)
        self.assertEqual([(s, p) for s, p, _ in self.stops], [("s-2", "home")])
        self.assertEqual(self.sprint_profiles(), ["work", "work"])
        self.assertEqual(len(self.rows("manager.started")), 2)
        self.assertEqual(self.launches.calls[-1].resume, "s-2")  # the session that was live, not the record's `s-1`
        self.assertNotIn(sid, svc._move_cancelled)
        self.assertNotIn(sid, svc._launching)

    def sprint_profiles(self):
        return [c.profile for c in self.launches.calls]

    def test_a_move_cancelled_after_its_stop_wakes_the_pinned_session_under_the_pinned_account(self):
        """The record is `work`/`s-1`; the live `s-2` is on `home`, which is out. The stopper ends `s-2`, then `work` (the target)
        reads out, so the move is cancelled after its stop. Once both accounts read room the wake resumes `s-2` under `home`."""
        svc, sid = self.live_out(session_hook=True)
        self.transcript("s-1")
        self.transcript("s-2")
        stopped = self.stopper

        def stopper_then_target_out(session_id, profile):
            stopped(session_id, profile)
            self.readings(svc, lambda p: self.exhausted(RESET))  # the target reads out: the move cannot stand

        with mock.patch.object(self, "stopper", stopper_then_target_out):
            self.poll(svc, 300)
        self.assertEqual([(s, p) for s, p, _ in self.stops], [("s-2", "home")])
        self.assertIn(sid, svc._move_cancelled)  # cancelled after the stop
        self.assertEqual(len(self.rows("manager.started")), 1)
        self.readings(svc, lambda p: self.weekly(0.1))
        self.poll(svc, 4000)  # the first wake: the pair is used once
        self.assertEqual(self.revives(), [nudge.Nudge(sid, "revive", self.name(sid), "s-2", "home", "/srv/p01")])
        self.assertEqual([r["session_id"] for r in self.rows("manager.woken")], ["s-2"])
        self.assertEqual(len(self.rows("manager.started")), 1)  # woken in place, not moved
        self.assertEqual(self.sprint_profiles(), ["work"])
        self.assertNotIn(sid, svc._pinned_wake)  # dropped by the wake that sent it

    def cancelled_after_the_stop(self):
        """The record is `work`/`s-1`, the live `s-2` is on `home` (out): its move is stopped, then cancelled (`work` reads out)."""
        svc, sid = self.live_out(session_hook=True)
        self.transcript("s-1")
        self.transcript("s-2")
        stopped = self.stopper

        def stopper_then_target_out(session_id, profile):
            stopped(session_id, profile)
            self.readings(svc, lambda p: self.exhausted(RESET))

        with mock.patch.object(self, "stopper", stopper_then_target_out):
            self.poll(svc, 300)
        self.assertEqual([(s, p) for s, p, _ in self.stops], [("s-2", "home")])
        return svc, sid

    def test_a_pinned_wake_waits_on_the_pinned_account_not_the_records_when_the_accounts_reset_at_different_times(self):
        """After the cancel both sessions have ended and the record names `work`. The pinned account is `home`: `work` having room
        does not wake `s-2` into `home`'s exhausted allowance, and `home` having room wakes it though `work` is still out."""
        with self.subTest("the record's account has room, the pinned one is out"):
            svc, sid = self.cancelled_after_the_stop()
            self.readings(svc, lambda p: self.exhausted(RESET + 7200) if p == "home" else self.weekly(0.1))  # `home` resets after the poll
            self.poll(svc, 4000)
            self.assertEqual(self.revives(), [])
            self.assertEqual(self.rows("manager.woken"), [])
            with svc._ingest:
                self.assertIsNotNone(svc._quota_wait(svc._sprints[sid]))
                self.assertEqual(svc._manager_profile(svc._sprints[sid]), "home")
        with self.subTest("the pinned account has room, the record's is out"):
            self.setUp()
            svc, sid = self.cancelled_after_the_stop()
            self.readings(svc, lambda p: self.exhausted(RESET + 7200) if p == "work" else self.weekly(0.1))
            self.poll(svc, 4000)
            self.assertEqual(self.revives(), [nudge.Nudge(sid, "revive", self.name(sid), "s-2", "home", "/srv/p01")])
            self.assertEqual([r["session_id"] for r in self.rows("manager.woken")], ["s-2"])

    def test_an_older_idle_session_on_one_account_beside_a_newer_one_on_another_is_not_moved_nor_offered_a_move(self):
        """`s-1` (older, idle) runs on `work`, which has room; `s-2` (newer, idle) on `home`, which is out: the account is unknown."""
        svc, sid = self.listed_out(readings=False)
        self.readings(svc, lambda p: self.exhausted(RESET) if p == "home" else self.weekly(0.1))
        self.seen_row(svc, sid, "s-1", profile="work")
        self.now[0] += 5
        self.seen_row(svc, sid, "s-2", profile="home")
        self.listed.clear()
        self.listed["s-1"] = self.observed("s-1", sid, profile="work")
        self.listed["s-2"] = self.observed("s-2", sid, profile="home")
        for seconds in (200, 300, 400, 900):
            self.poll(svc, seconds)
            self.assertEqual((self.stops, self.sprint_profiles()), ([], ["work"]), seconds)
            self.assertNotIn(sid, svc._move_notes, seconds)
            self.assertNotIn(sid, svc._launching, seconds)
            with self.assertRaises(sprints.Refused):
                svc.retry_manager("owner/p01", sid)
            self.assertEqual(self.cards(svc), [], seconds)

    def test_a_listed_session_with_no_known_account_is_not_moved_nor_offered_a_move_and_draws_no_wait(self):
        svc, sid = self.listed_out()  # the record says `work`, which is out
        self.unprofiled(svc, sid)
        with svc._ingest:
            svc._move_cancelled.add(sid)
        for seconds in (200, 300, 400):
            self.poll(svc, seconds)
            self.assertEqual((self.stops, self.sprint_profiles()), ([], ["work"]))
            self.assertNotIn(sid, svc._move_notes)
            with self.assertRaises(sprints.Refused):
                svc.retry_manager("owner/p01", sid)
            self.assertEqual(self.cards(svc), [])
            self.assertNotIn("allowance", " ".join(self.entry(svc, sid)[k] or "" for k in ("now_text", "state_text", "manager_text")))
        with svc._ingest:
            svc._shown_under["s-1"] = ("work", 0)  # the presence reading shows it under `work`: the account is known
            svc._move_cancelled.discard(sid)
        self.poll(svc, 500)
        self.assertEqual(len(self.stops), 1)

    def test_an_account_the_presence_reading_shows_a_session_under_is_the_account_of_a_session_with_no_profile_row(self):
        svc, sid = self.listed_out()
        self.unprofiled(svc, sid)
        with svc._ingest:
            sprint = svc._sprints[sid]
            self.assertIsNone(svc._manager_profile(sprint))
            svc._shown_under["s-1"] = ("home", 0)
            self.assertEqual(svc._manager_profile(sprint), "home")
            svc._shown_under["s-1"] = ("work", 0)
            self.assertEqual(svc._manager_profile(sprint), "work")
        with svc._ingest:  # the view reads the same account
            (listed,) = [x for x in svc._view_inputs()["sessions"] if x.session_id == "s-1"]
        self.assertEqual(listed.profile, "work")

    def test_a_session_resumed_under_another_account_reads_the_listings_newer_account_at_once(self):
        """`s-1` is folded `work` by a registry row; a later wake-check listing shows it under `home`: the listing is newer, so
        `home` is its account until a still later registry row says `work` again."""
        shows = {"profile": "work"}  # the profile whose full listing shows `s-1`
        svc, sid = self.listed_out(
            full_listing=lambda profile, cwd: frozenset({"s-1"}) if profile == shows["profile"] else frozenset())
        self.seen_row(svc, sid)
        self.assertEqual(svc._sessions["s-1"].profile, "work")

        def read():
            with svc._ingest:
                (shown,) = [x for x in svc._view_inputs()["sessions"] if x.session_id == "s-1"]
                return svc._manager_profile(svc._sprints[sid]), shown.profile

        self.assertEqual(read(), ("work", "work"))
        self.now[0] += 10
        shows["profile"] = "home"
        self.assertEqual(svc._wake_found(sid, "s-1", "work", "/srv/p01"), (None, None, "home"))
        self.assertEqual(read(), ("home", "home"))
        self.now[0] += 10
        self.seen_row(svc, sid, profile="work")
        self.assertEqual(read(), ("work", "work"))
        self.now[0] += 10  # a listing newer than that row shows it under `home` again: the newest reading is the account
        self.assertEqual(svc._wake_found(sid, "s-1", "work", "/srv/p01"), (None, None, "home"))
        self.assertEqual(read(), ("home", "home"))

    def test_the_view_says_another_account_has_room_for_a_marked_manager_out_of_allowance(self):
        svc, sid, _ = self.arrived()
        self.mark(svc, sid, 100)
        self.report(svc, 100, self.exhausted(RESET))
        self.poll(svc, 300)
        self.assertIs(self.entry(svc, sid)["room"], True)
        self.readings(svc, lambda p: self.exhausted(RESET))
        self.poll(svc, 400)
        self.assertIs(self.entry(svc, sid)["room"], False)
        with self.subTest("only the same account remains"):
            self.setUp()
            dirs = self.profiles(work=None)
            svc = self.begin(profile_dirs=list(dirs.values()))
            sid = self.arrive(svc)
            self.listed_now(sid)
            self.mark(svc, sid, 100)
            self.append(svc, [("capacity.reading", None, {"profile": "work", **self.exhausted(RESET)})])
            self.poll(svc, 300)
            self.assertIs(self.entry(svc, sid)["room"], False)
