"""A manager the clients' full listing does not show is gone, whatever its registry file says (#2445).

Run: just agent-workflow-tests
"""
import dataclasses
import json
import io
import os
import sys
import threading
import time
from datetime import datetime, timezone
from unittest import mock

from agent_tools.console import capacity, engine_runs, manager, nudge, presence, service, sprints
from agent_tools.delivery.engine_ledger import RunState

from . import console_test_support as support
from .test_console_idle_service import IdleCase
from .test_console_messages import PARTS
from .test_console_questions import ROUND
from .test_console_reports import REPORT
from .test_console_revive_service import GOAL, ReviveCase, T0
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"


class GoneManagerServiceTest(ReviveCase):
    def shown(self, svc):
        (line,) = [sprint for entry in json.loads(svc.view_bytes)["entries"]
                   if entry["project_id"] == "owner/p01" for sprint in entry["sprints"]]
        return line

    def test_a_manager_absent_from_every_full_listing_twice_is_gone_despite_a_live_registry_file(self):
        asked = []

        def full_listing(profile, cwd):
            asked.append((profile, cwd))
            return []

        profiles = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(profiles.values()), listing=None, full_listing=full_listing,
                         session_dirs=[profiles["work"] / "sessions"])
        sid = self.on_track(svc, seen=False)
        support.write_session(profiles["work"] / "sessions", pid=os.getpid(), session_id="s-1",
                              cwd="/srv/p01", status="idle", name=self.name(sid),
                              updated_at=int((T0 - 600) * 1000))
        svc.poll_sessions()
        self.assertEqual([s["state"] for s in self.shown(svc)["sessions"]], ["idle"])
        self.assertEqual(self.shown(svc)["manager_state"], "started")

        self.now[0] = T0 + presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        self.assertEqual(self.rows("session.unlisted"), [])
        self.assertEqual(self.shown(svc)["manager_state"], "started")

        self.now[0] = T0 + 2 * presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        svc.poll_sessions()
        self.assertEqual(self.rows("session.unlisted"), [{"session_id": "s-1"}])
        self.assertEqual(sorted(asked), [("home", "/srv/p01"), ("home", "/srv/p01"),
                                         ("work", "/srv/p01"), ("work", "/srv/p01")])
        line = self.shown(svc)
        self.assertEqual((line["manager_state"], line["retry"], line["sessions"]), ("gone", True, []))
        self.assertTrue((profiles["work"] / "sessions" / f"{os.getpid()}.json").exists())

        self.now[0] = T0 + 3 * presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        self.assertEqual(len(self.rows("session.unlisted")), 1)


    def presence_world(self, full_listing):
        """A started manager `s-1` of the profile `work`, listed idle by the registry, and the scanned profiles `work` and `home`."""
        profiles = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(profiles.values()), listing=None, full_listing=full_listing,
                         session_dirs=[profiles["work"] / "sessions"])
        sid = self.on_track(svc, seen=False)
        support.write_session(profiles["work"] / "sessions", pid=os.getpid(), session_id="s-1",
                              cwd="/srv/p01", status="idle", name=self.name(sid),
                              updated_at=int((T0 - 600) * 1000))
        svc.poll_sessions()
        self.assertEqual(svc._sprints[sid].manager.profile, "work")
        return svc, sid

    def faults(self):
        return [line for line in self.stderr.getvalue().splitlines() if "listing_unreadable" in line]

    def two_readings(self, svc):
        for passes in (1, 2):
            self.now[0] = T0 + passes * presence.PRESENCE_EVERY_MS / 1000
            svc.read_presence()

    def test_a_profile_whose_listing_cannot_be_read_is_one_fault_line_and_hides_no_manager_of_a_readable_profile(self):
        def full_listing(profile, cwd):
            if profile == "home":
                raise nudge.ListingUnreadable("not signed in")
            return []

        svc, _ = self.presence_world(full_listing)
        self.two_readings(svc)

        self.assertEqual(self.rows("session.unlisted"), [{"session_id": "s-1"}])
        self.assertEqual(self.faults(), ["console: listing_unreadable home /srv/p01 not signed in"])

    def test_an_unreadable_listing_is_a_console_fault_naming_the_account_until_it_reads_again(self):
        unreadable = [True]

        def full_listing(profile, cwd):
            if profile == "home" and unreadable[0]:
                raise nudge.ListingUnreadable("not signed in")
            return ["s-1"] if profile == "work" else []  # the manager stays listed, so every pass reads again

        svc, _ = self.presence_world(full_listing)

        def texts():
            return [fault["text"] for fault in json.loads(svc.view_bytes)["console_faults"]]

        self.now[0] = T0 + presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        (line,) = texts()
        self.assertIn("home", line)
        self.assertIn("managers on it that stopped may not be noticed", line)
        self.now[0] = T0 + 2 * presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()  # still unreadable: the same set, so nothing new is published
        self.assertEqual(texts(), [line])
        self.assertEqual(len(self.faults()), 1)  # the stderr line is unchanged: once

        unreadable[0] = False
        self.now[0] = T0 + 3 * presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        self.assertEqual(texts(), [])

        unreadable[0] = True  # a colleague's account is named as the accounts list names it: its profile and its login
        svc._account_owners = {"home": "colleague-login"}
        self.now[0] = T0 + 4 * presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        (line,) = texts()
        self.assertIn("home (colleague-login)", line)
        self.assertNotIn("a colleague's account", line)

        with svc._ingest:  # a profile that leaves the scanned profiles drops its faults
            svc._profiles = svc._profiles - {"home"}
        self.now[0] = T0 + 5 * presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        self.assertEqual(texts(), [])

    def test_a_listing_fault_clears_when_no_manager_is_left_to_watch_that_root(self):
        def full_listing(profile, cwd):
            if profile == "home":
                raise nudge.ListingUnreadable("not signed in")
            return ["s-1"]

        svc, _ = self.presence_world(full_listing)

        def texts():
            return [fault["text"] for fault in json.loads(svc.view_bytes)["console_faults"]]

        self.now[0] = T0 + presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        self.assertEqual(len(texts()), 1)

        with svc._ingest:  # the manager is working: no pass asks for that listing any more
            svc._sessions["s-1"] = dataclasses.replace(svc._sessions["s-1"], state="working")
        self.now[0] = T0 + 2 * presence.PRESENCE_EVERY_MS / 1000
        svc.read_presence()
        self.assertEqual(texts(), [])

    def test_a_manager_whose_own_profile_cannot_be_listed_is_not_read_as_gone(self):
        def full_listing(profile, cwd):
            if profile == "work":
                raise RuntimeError("boom")
            return []

        svc, _ = self.presence_world(full_listing)
        self.two_readings(svc)

        self.assertEqual(self.rows("session.unlisted"), [])
        self.assertEqual(self.faults(), ["console: listing_unreadable work /srv/p01 RuntimeError: boom"])

    def test_a_session_shown_under_one_profile_only_is_not_read_as_gone_and_is_woken_under_that_profile(self):
        def full_listing(profile, cwd):
            return ["s-1"] if profile == "home" else []

        svc, sid = self.presence_world(full_listing)
        self.two_readings(svc)
        self.assertEqual(self.rows("session.unlisted"), [])

        os.remove(next((svc._session_dirs()[0]).glob("*.json")))  # the registry file ends: only the full listing shows the session now
        self.gone(svc)
        self.tick(svc, 400)
        self.assertEqual(self.revives(), [nudge.Nudge(sid, "revive", self.name(sid), "s-1", "home", "/srv/p01")])

    def test_a_manager_listed_only_under_another_profile_is_not_read_as_gone_while_that_listing_cannot_be_read(self):
        for how in ("raises", "runs over the bound"):
            with self.subTest(how=how):
                self.setUp()
                release, healthy = threading.Event(), [True]
                self.addCleanup(release.set)

                def full_listing(profile, cwd):
                    if profile == "work":
                        return []
                    if healthy[0]:
                        return ["s-1"]
                    if how == "raises":
                        raise nudge.ListingUnreadable("not signed in")
                    release.wait(10)
                    return ["s-1"]

                svc, _ = self.presence_world(full_listing)
                self.now[0] = T0 + presence.PRESENCE_EVERY_MS / 1000
                svc.read_presence()  # `home` shows the session: it is the profile that last showed it
                healthy[0] = False
                with mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 0.2):
                    for passes in (2, 3):
                        self.now[0] = T0 + passes * presence.PRESENCE_EVERY_MS / 1000
                        svc.read_presence()
                self.tick(svc, 400)
                release.set()

                self.assertEqual(self.rows("session.unlisted"), [])
                self.assertEqual(self.revives(), [])
                self.assertEqual(self.rows("manager.woken"), [])

    def test_the_listings_of_a_pass_are_read_in_parallel_within_a_bound_and_a_late_one_is_a_fault_that_hides_nothing(self):
        both = threading.Barrier(2, timeout=10)
        release = threading.Event()
        self.addCleanup(release.set)

        def full_listing(profile, cwd):
            if self.now[0] > T0 + 90:  # the second pass: `home` does not come back in time
                if profile == "home":
                    release.wait(10)
                return []
            both.wait()  # the first pass: returns only when both profiles are being read at once
            return []

        svc, _ = self.presence_world(full_listing)
        with mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 0.2):
            self.two_readings(svc)
        release.set()

        self.assertEqual(self.rows("session.unlisted"), [{"session_id": "s-1"}])  # the manager's own profile was read
        self.assertEqual(self.faults(), [
            "console: listing_unreadable home /srv/p01 the listing did not return within 0.2 s"])

    def test_a_listing_slower_than_the_bound_on_every_pass_still_gives_a_reading_and_reads_a_dropped_session_as_gone(self):
        calls, gate = [], threading.Lock()
        released = {}  # the call number -> the event that lets that call return

        def full_listing(profile, cwd):
            with gate:
                calls.append(profile)
                number = len(calls)
                released[number] = event = threading.Event()
            self.addCleanup(event.set)
            event.wait(10)  # returns only after its pass has given up
            return ["s-1"] if number <= 2 else []  # the first pass of each profile shows s-1, every later one drops it

        def finish_pass(passes):
            """Let every read of the pass return, and wait until their threads have ended."""
            for event in list(released.values()):
                event.set()
            for _ in range(500):
                with svc._ingest:
                    if not svc._presence_reading:
                        return
                threading.Event().wait(0.01)
            self.fail(f"the reads of pass {passes} did not end")

        svc, _ = self.presence_world(full_listing)
        with mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 0.05):
            self.now[0] = T0 + presence.PRESENCE_EVERY_MS / 1000
            svc.read_presence()  # the first pass: nothing is back in time and there is no late result yet
            self.assertEqual(len(self.faults()), 2)
            finish_pass(1)
            before = len(self.stderr.getvalue())

            self.now[0] = T0 + 2 * presence.PRESENCE_EVERY_MS / 1000
            svc.read_presence()  # the second pass: the first pass's late result is its reading
            self.assertEqual(self.rows("session.unlisted"), [])
            self.assertEqual(svc._shown_under.get("s-1", (None,))[0], "home")  # a reading that shows s-1
            self.assertNotIn("listing_unreadable", self.stderr.getvalue()[before:])
            finish_pass(2)

            self.now[0] = T0 + 3 * presence.PRESENCE_EVERY_MS / 1000
            svc.read_presence()  # the third pass reads what the second pass's reads dropped: one reading
            self.assertEqual(self.rows("session.unlisted"), [])
            self.assertEqual(svc._absences["s-1"].count, 1)
            finish_pass(3)

            self.now[0] = T0 + 4 * presence.PRESENCE_EVERY_MS / 1000
            svc.read_presence()  # the fourth: the second reading of the drop
            finish_pass(4)

        self.assertEqual(self.rows("session.unlisted"), [{"session_id": "s-1"}])
        self.assertNotIn("listing_unreadable", self.stderr.getvalue()[before:])

    def test_a_late_listing_places_a_session_at_the_time_it_was_read_so_a_newer_registry_row_still_wins(self):
        """`home`'s first listing shows `s-1` but returns after its pass gave up; a registry row then says `work`; the next pass takes the
        late listing as its reading. It was read before the row, so `work` stays the account (issue 2568)."""
        calls, first, never = [], threading.Event(), threading.Event()
        self.addCleanup(never.set)

        def full_listing(profile, cwd):
            if profile != "home":
                return []
            calls.append(profile)
            (first if len(calls) == 1 else never).wait(10)
            return ["s-1"] if len(calls) == 1 else []

        svc, sid = self.presence_world(full_listing)
        with mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 0.05):
            self.now[0] = T0 + presence.PRESENCE_EVERY_MS / 1000
            svc.read_presence()  # `home` is not back in time
            first.set()
            for _ in range(500):
                with svc._ingest:
                    if not svc._presence_reading:
                        break
                threading.Event().wait(0.01)
            self.assertEqual(len(calls), 1)
            self.now[0] = T0 + 90
            self.seen(svc, sid)  # the registry says `work`, after the listing was read
            self.now[0] = T0 + 2 * presence.PRESENCE_EVERY_MS / 1000
            svc.read_presence()  # the late listing is this pass's reading
        with svc._ingest:
            self.assertEqual(svc._shown_under["s-1"][0], "home")  # the listing was taken as a reading
            self.assertEqual(svc._manager_profile(svc._sprints[sid]), "work")

    def test_a_listing_whose_submit_raised_or_was_cancelled_leaves_no_key_reading_and_is_read_next_pass(self):
        asked = []

        def full_listing(profile, cwd):
            asked.append(profile)
            return []

        svc, _ = self.presence_world(full_listing)
        keys = [("home", "/srv/p01"), ("work", "/srv/p01")]
        real_submit = service.concurrent.futures.ThreadPoolExecutor.submit
        now = int(T0 * 1000)

        def refusing(pool, fn, *args):
            if args[0] == "home":
                raise RuntimeError("cannot start a new thread")
            return real_submit(pool, fn, *args)

        with mock.patch.object(service.concurrent.futures.ThreadPoolExecutor, "submit", refusing):
            found = svc._presence_listings(keys, now)  # home's submit raises, so work, after it, is never submitted
        self.assertEqual(found, {key: (None, "RuntimeError: cannot start a new thread") for key in keys})
        self.assertEqual((svc._presence_reading, asked), (set(), []))
        svc._presence_listings(keys, now)
        self.assertEqual(sorted(asked), ["home", "work"])  # the next pass reads both again

        for notified in (False, True):  # a cancelled future that is pending, and one among `done`
            asked.clear()

            def cancelled(pool, fn, *args):
                future = service.concurrent.futures.Future()
                future.cancel()
                if notified:
                    future.set_running_or_notify_cancel()
                return future

            later = now + 10 * service.PRESENCE_CACHE_MS * (1 + notified)
            with (mock.patch.object(service.concurrent.futures.ThreadPoolExecutor, "submit", cancelled),
                  mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 0.05)):
                found = svc._presence_listings(keys, later)
            self.assertEqual(sorted(found), keys)
            self.assertTrue(all(listing is None and why for listing, why in found.values()), found)
            self.assertEqual(svc._presence_reading, set())
            svc._presence_listings(keys, later)
            self.assertEqual(sorted(asked), ["home", "work"])

    def test_the_wake_check_reads_every_profile_within_one_bound(self):
        both = threading.Barrier(2, timeout=3)
        release = threading.Event()
        self.addCleanup(release.set)
        late = [False]

        def full_listing(profile, cwd):
            if late[0]:  # the second half: `work` does not come back in time
                if profile == "work":
                    release.wait(10)
                return []
            both.wait()  # returns only when both profiles are being read at once
            return ["s-1"] if profile == "home" else []

        svc, sid = self.presence_world(full_listing)
        with mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 5.0):
            found = svc._wake_found(sid, "s-1", "work", "/srv/p01")
        self.assertEqual(found, (None, None, "home"))  # bare, under the other profile that shows the session
        self.assertEqual(svc._shown_under.get("s-1", (None,))[0], "home")
        self.assertNotIn("listing_failed", self.stderr.getvalue())

        late[0] = True
        with mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 0.2):
            settings, why, profile = svc._wake_found(sid, "s-1", "work", "/srv/p01")
        release.set()
        self.assertEqual((settings, profile), (None, "work"))  # a listing not back in time is unreadable: bare under the row's profile
        self.assertIn("did not return within", why)

    def test_the_wake_check_does_not_wait_on_other_profiles_once_the_row_profile_shows_the_session(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def full_listing(profile, cwd):
            if profile == "home":
                release.wait(10)  # another profile whose listing hangs
            return ["s-1"] if profile == "work" else []

        svc, sid = self.presence_world(full_listing)
        started = time.monotonic()
        with mock.patch.object(service, "PRESENCE_BOUND_SECONDS", 5.0):
            found = svc._wake_found(sid, "s-1", "work", "/srv/p01")
        release.set()
        self.assertEqual(found, (None, None, "work"))
        self.assertLess(time.monotonic() - started, 2.0)

    def test_a_listing_read_a_moment_ago_is_not_read_again(self):
        asked = []

        def full_listing(profile, cwd):
            asked.append(profile)
            return []

        svc, _ = self.presence_world(full_listing)
        keys = [("home", "/srv/p01"), ("work", "/srv/p01")]
        now = int(T0 * 1000)
        first = svc._presence_listings(keys, now)
        again = svc._presence_listings(keys, now + service.PRESENCE_CACHE_MS - 1)
        self.assertEqual((sorted(asked), again), (["home", "work"], first))
        svc._presence_listings(keys, now + service.PRESENCE_CACHE_MS)
        self.assertEqual(sorted(asked), ["home", "home", "work", "work"])

    def test_a_presence_pass_that_blocks_does_not_stop_the_poll_rounds(self):
        rounds, blocked, release = [], threading.Event(), threading.Event()

        def read_presence(svc):
            blocked.set()
            release.wait(10)

        with (mock.patch.object(service.ConsoleService, "read_presence", read_presence),
              mock.patch.object(service.ConsoleService, "poll_due", lambda svc: rounds.append(1))):
            self.begin(session_poll_seconds=0.02, full_listing=lambda profile, cwd: [])
            self.addCleanup(release.set)  # after the service's own close, so it runs first and the blocked pass ends
            self.assertTrue(blocked.wait(10))
            for _ in range(100):  # 2 s: the blocked pass holds for 10 s
                if len(rounds) >= 3:
                    break
                threading.Event().wait(0.02)
            self.assertGreaterEqual(len(rounds), 3)

    def test_a_gone_manager_of_a_sprint_waiting_on_the_owner_is_woken_for_an_unread_message(self):
        svc = self.begin()
        sid = self.on_track(svc)
        svc.ask_questions(sid, self.secret(sid), ROUND)
        self.tick(svc, 0)
        self.gone(svc)
        self.now[0] = T0 + 300  # no poll runs: only the message can bring the manager back now
        self.nudges.clear()

        svc.send_message("owner/p01", sid, "please go on")
        self.drain()
        self.assertEqual(self.nudges, [nudge.Nudge(
            sid, "revive", self.name(sid), "s-1", "work", "/srv/p01")])
        (woken,) = self.rows("manager.woken")
        self.assertEqual((woken["sprint_id"], woken["goal"], woken["ok"]), (sid, GOAL, True))
        self.assertEqual(self.rows("manager.nudged"), [])

    def test_two_managers_of_one_project_are_read_with_one_full_listing_per_profile(self):
        asked = []

        def full_listing(profile, cwd):
            asked.append((profile, cwd))
            return ["s-1", "s-2"]

        profiles = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(profiles.values()), listing=None, full_listing=full_listing,
                         session_dirs=[profiles["work"] / "sessions"])
        sid = self.on_track(svc, seen=False)
        support.write_session(profiles["work"] / "sessions", pid=os.getpid(), session_id="s-1",
                              cwd="/srv/p01", status="idle", name=self.name(sid),
                              updated_at=int((T0 - 600) * 1000))
        svc.poll_sessions()
        self.second_sprint(svc, unlisted=False)
        self.now[0] = T0 + presence.PRESENCE_EVERY_MS / 1000
        asked.clear()
        svc.read_presence()
        self.assertEqual(sorted(asked), [("home", "/srv/p01"), ("work", "/srv/p01")])

    def test_a_message_to_a_gone_manager_the_bring_back_declines_says_so_and_reserves_no_nudge(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.gone(svc)
        for seconds in (120, 240, 360, 480):  # three bring-backs within the hour, then the stall
            self.tick(svc, seconds)
            self.seen(svc, sid)
            self.gone(svc)
        self.assertEqual(len(self.rows("manager.stalled")), 1)
        self.now[0] = T0 + 500
        self.nudges.clear()

        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr:
            svc.send_message("owner/p01", sid, "please go on")
            self.drain()
        self.assertEqual(self.nudges, [])
        self.assertEqual(stderr.getvalue().splitlines(), [f"console: nudge_held {sid} its manager is gone"])

    def test_a_message_the_bring_back_takes_over_for_says_no_held_line(self):
        svc = self.begin()
        sid = self.on_track(svc)
        svc.ask_questions(sid, self.secret(sid), ROUND)
        self.tick(svc, 0)
        self.gone(svc)
        self.outcomes[:] = ["No conversation found", "No conversation found"]
        for seconds in (120, 240):  # two failed wakes: the next bring-back is a takeover
            self.tick(svc, seconds)
            self.seen(svc, sid)
            self.gone(svc)
        launched = len(self.launches.calls)
        self.now[0] = T0 + 400
        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr:
            svc.send_message("owner/p01", sid, "please go on")
            self.drain()
        self.assertEqual(len(self.launches.calls), launched + 1)
        self.assertEqual(stderr.getvalue(), "")

    def test_a_concurrent_double_revive_reserves_and_sends_one_wake(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.now[0] = T0 + 300
        launched = len(self.launches.calls)  # the sprint's own first manager
        start, results, pressed = threading.Barrier(4, timeout=10), [], []

        def revive_one():
            start.wait()
            results.append(svc._revive_one(sid))

        def poll():
            start.wait()
            svc.revive()

        def retry():
            start.wait()
            try:
                svc.retry_manager("owner/p01", sid)
                pressed.append(None)
            except sprints.Refused as refused:
                pressed.append(str(refused))

        threads = [threading.Thread(target=job) for job in (revive_one, revive_one, poll, retry)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.drain()

        self.assertEqual(len(self.revives()), 1)
        self.assertEqual(len(self.rows("manager.woken")), 1)
        self.assertLessEqual(sorted(results), [False, True])
        self.assertEqual(len(pressed), 1)
        self.assertIn(pressed[0], (None, sprints.LAUNCHING, sprints.WAKING))
        self.assertEqual(len(self.launches.calls), launched)

    def copy_wake(self, stopper):
        self.nudger_error = nudge.CopyStarted("ffff9999")

        def nudger(sent):
            self.nudges.append(sent)
            if sent.route == "revive":
                raise self.nudger_error

        svc = self.svc = self.begin(nudger=nudger, stopper=stopper, full_listing=lambda profile, cwd: ["s-1"])
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.stderr.truncate(0)
        self.stderr.seek(0)
        self.tick(svc, 120)
        (woken,) = self.rows("manager.woken")
        return sid, woken

    def test_a_wake_that_started_a_copy_stops_the_copy_and_reports_a_fault(self):
        stops = []
        sid, woken = self.copy_wake(lambda session_id, profile: stops.append((session_id, profile)))

        self.assertEqual(stops, [("ffff9999", "work")])
        self.assertEqual((woken["ok"], woken["reason"]), (
            False, "the wake started a copy of the session (ffff9999) and was stopped"))
        self.assertEqual(self.stderr.getvalue().splitlines(), [
            f"console: wake_copy_started {sid} ffff9999 stopped",
            f"console: wake_failed {sid} {woken['reason']}"])

    def test_a_copy_that_cannot_be_stopped_is_a_fault_that_says_so(self):
        def stopper(session_id, profile):
            raise manager.StopFailed("No job matching 'ffff9999'")

        sid, woken = self.copy_wake(stopper)

        self.assertEqual(woken["reason"], "the wake started a copy of the session (ffff9999) and was "
                                          "not stopped: No job matching 'ffff9999'")
        self.assertIn(f"console: wake_copy_started {sid} ffff9999 not stopped: No job matching 'ffff9999'",
                      self.stderr.getvalue().splitlines())

    def test_a_copy_that_cannot_be_stopped_is_tried_twice_and_is_a_console_fault_naming_the_sprint(self):
        stops, failing = [], [2]  # how many more calls fail

        def stopper(session_id, profile):
            stops.append((session_id, profile))
            if failing[0]:
                failing[0] -= 1
                raise manager.StopFailed("No job matching 'ffff9999'")

        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            sid, woken = self.copy_wake(stopper)
            self.assertEqual(stops, [("ffff9999", "work")] * 2)  # tried twice
            self.assertIn("not stopped: No job matching 'ffff9999'", woken["reason"])
            (fault,) = json.loads(self.svc.view_bytes)["console_faults"]
            self.assertEqual(fault["kind"], "copy_standing")
            self.assertIn(GOAL, fault["text"])
            self.assertIn("second manager", fault["text"])
            self.assertNotIn("ffff9999", fault["text"])
            self.assertNotIn("Retry", fault["text"])
            self.assertEqual(fault["sprint_id"], sid)

            del stops[:]  # a later wake whose copy fails once and is then stopped: stopped, and no fault
            failing[0] = 1
            self.tick(self.svc, 600)
            self.assertEqual(len(stops), 2)
            self.assertEqual(self.rows("manager.woken")[-1]["reason"],
                             "the wake started a copy of the session (ffff9999) and was stopped")
            self.assertEqual(json.loads(self.svc.view_bytes)["console_faults"], [])

    def standing_copy(self):
        """A wake's copy `ffff9999` that two stops could not stop: the sprint id, and the list of stops made since."""
        stops, failing = [], [2]
        self.stop_reason = "No job matching 'ffff9999'"  # what a failing stop says; a test may change it

        def stopper(session_id, profile):
            stops.append((session_id, profile))
            if failing[0]:
                failing[0] -= 1
                raise manager.StopFailed(self.stop_reason)

        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            sid, _ = self.copy_wake(stopper)
        del stops[:]
        return sid, stops, failing

    def test_the_owner_stops_the_standing_copy_and_the_fault_goes(self):
        sid, stops, _ = self.standing_copy()
        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            self.svc.stop_copy(sid)
        self.assertEqual(stops, [("ffff9999", "work")])
        self.assertEqual(json.loads(self.svc.view_bytes)["console_faults"], [])

    def test_a_copy_the_owner_cannot_stop_is_tried_twice_stays_a_fault_and_says_why(self):
        sid, stops, failing = self.standing_copy()
        failing[0] = 2
        self.stop_reason = "the stop exited 1"  # a stop that failed for real; "No job matching" is a copy already gone
        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            with self.assertRaises(manager.StopFailed):
                self.svc.stop_copy(sid)
        self.assertEqual(stops, [("ffff9999", "work")] * 2)
        (fault,) = json.loads(self.svc.view_bytes)["console_faults"]
        self.assertEqual(fault["sprint_id"], sid)

    def test_a_copy_the_stop_says_is_gone_is_stopped_and_the_press_is_answered_done(self):
        sid, stops, failing = self.standing_copy()
        failing[0] = 2  # both stops answer "No job matching 'ffff9999'": the session no longer exists
        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            self.svc.stop_copy(sid)  # no raise: the press is done
        self.assertEqual(json.loads(self.svc.view_bytes)["console_faults"], [])

    def test_a_fault_a_wake_records_for_another_copy_during_the_owners_stop_stays(self):
        owner = [False]  # true while the owner's stop runs

        def stopper(session_id, profile):
            if session_id == "eeee8888" or not owner[0]:
                raise manager.StopFailed("the stop exited 1")  # the wake's own copies cannot be stopped
            owner[0] = False  # the owner's stop of ffff9999 is under way: a wake starts a second copy meanwhile
            with self.assertRaises(nudge.NudgeFailed):
                self.svc._stop_copy(self.nudges[-1], nudge.CopyStarted("eeee8888"))

        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            sid, _ = self.copy_wake(stopper)
            owner[0] = True
            self.svc.stop_copy(sid)  # ffff9999 stops
        (fault,) = json.loads(self.svc.view_bytes)["console_faults"]
        self.assertEqual((fault["kind"], fault["sprint_id"]), ("copy_standing", sid))
        self.assertEqual(self.svc._copy_faults[sid]["short_id"], "eeee8888")

    def test_a_stop_of_a_copy_nothing_stands_for_is_refused(self):
        sid, stops, _ = self.standing_copy()
        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            self.svc.stop_copy(sid)
            del stops[:]
            with self.assertRaises(sprints.Refused):
                self.svc.stop_copy(sid)
        self.assertEqual(stops, [])

    def test_the_stop_copy_route_is_an_owner_page_write_that_answers_204_and_409(self):
        sid, stops, _ = self.standing_copy()
        self.assertIn(service.STOP_COPY_PATH, service.PAGE_WRITES)
        self.assertIn(service.STOP_COPY_PATH, service.OWNER_ONLY)
        self.assertEqual(service.STOP_COPY_PATH, "/api/stop-copy")
        headers = {"Origin": f"http://127.0.0.1:{self.svc.address[1]}", "X-Console-Token": self.token(),
                   "Content-Type": "application/json"}

        def post(body):
            return support.post_page(self.svc.address, service.STOP_COPY_PATH, headers, body)

        self.assertEqual(post(b'{"sprint_id": 3}')[0], 400)
        with mock.patch.object(service, "COPY_STOP_RETRY_SECONDS", 0):
            self.assertEqual(post(json.dumps({"sprint_id": sid}).encode())[0], 204)
            self.assertEqual(stops, [("ffff9999", "work")])
            self.assertEqual(post(json.dumps({"sprint_id": sid}).encode())[0], 409)
        self.assertEqual(json.loads(self.svc.view_bytes)["console_faults"], [])

    def second_sprint(self, svc, unlisted=True):
        """A second sprint on track whose manager session s-2 the full listing has dropped (unless `unlisted` is false), with a wait stated an hour ahead."""
        sid = svc.state_goal("owner/p01", "Keep the second sprint going")
        self.queued.run_next()
        wait = datetime.fromtimestamp(T0 + 3600, timezone.utc).isoformat()
        self.append(svc, [("session.seen", "owner/p01", {
            "session_id": "s-2", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle", "name": self.name(sid)})])
        svc.send_brief(sid, self.secret(sid), PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        svc.send_report(sid, self.secret(sid), {**REPORT, "wait_until": wait, "wait_reason": "the daily workflow"})
        self.drain()
        if unlisted:
            self.append(svc, [("session.unlisted", "owner/p01", {"session_id": "s-2"})])
        return sid

    def test_continue_and_retry_on_a_sprint_whose_manager_is_gone_bring_it_back(self):
        svc = self.begin()
        first = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.now[0] = T0 + 300  # no poll runs: only the owner's ask can bring a manager back now
        second = self.second_sprint(svc)
        self.nudges.clear()
        self.assertIsNone(svc._sprints[first].no_progress_at)
        self.assertEqual(svc._manager_state(svc._sprints[second])[0], "gone")

        svc.continue_sprint("owner/p01", first)
        self.drain()
        svc.retry_manager("owner/p01", second)
        self.drain()
        self.assertEqual(self.nudges, [
            nudge.Nudge(first, "revive", self.name(first), "s-1", "work", "/srv/p01"),
            nudge.Nudge(second, "revive", self.name(second), "s-2", "work", "/srv/p01")])
        self.assertEqual([r["sprint_id"] for r in self.rows("sprint.continued")], [first])
        self.assertEqual(sorted(r["sprint_id"] for r in self.rows("manager.woken")), sorted([first, second]))

    def test_an_open_owner_card_revives_a_gone_manager_once_and_later_rounds_with_nothing_new_do_not(self):
        svc = self.begin()
        sid = self.on_track(svc)
        read = svc.read_inbox(sid, self.secret(sid), confirms=True)  # the manager has read the approved brief: only the card is open
        svc.confirm_read(sid, self.secret(sid), read[-1]["id"])
        svc.ask_questions(sid, self.secret(sid), ROUND)
        launched = len(self.launches.calls)  # the sprint's own first manager
        self.tick(svc, 0)
        self.gone(svc)
        for round_ in range(1, 21):  # 20 rounds ten minutes apart: the manager goes away again after each, the card stays open
            self.tick(svc, round_ * 600)
            self.seen(svc, sid)
            self.tick(svc, round_ * 600 + 60)
            self.gone(svc)
        self.tick(svc, 21 * 600)

        self.assertEqual(len(self.revives()), 1)
        self.assertEqual(len(self.rows("manager.woken")), 1)
        self.assertEqual(self.rows("manager.stalled"), [])
        self.assertEqual(len(self.launches.calls), launched)

        self.now[0] = T0 + 21 * 600 + 300
        svc.send_message("owner/p01", sid, "please go on")
        self.drain()
        self.assertEqual(len(self.revives()), 2)
        self.assertEqual(len(self.rows("manager.woken")), 2)
        self.assertEqual(len(self.launches.calls), launched)

    def test_a_retry_or_continue_after_a_wake_before_the_session_is_listed_starts_nothing_and_says_a_wake_is_under_way(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.now[0] = T0 + 300
        svc.retry_manager("owner/p01", sid)
        self.drain()
        self.assertEqual((len(self.revives()), len(self.rows("manager.woken"))), (1, 1))
        launched = len(self.launches.calls)
        self.assertEqual(svc._manager_state(svc._sprints[sid])[0::2], ("gone", True))  # not listed yet: the page still offers both

        self.now[0] = T0 + 301
        for ask in (svc.retry_manager, svc.continue_sprint):
            with self.subTest(ask.__name__), self.assertRaises(sprints.Refused) as caught:
                ask("owner/p01", sid)
            self.assertEqual(str(caught.exception), sprints.WAKING)
        self.drain()

        self.assertEqual(len(self.revives()), 1)
        self.assertEqual(len(self.rows("manager.woken")), 1)
        self.assertEqual(self.rows("sprint.continued"), [])
        self.assertEqual(len(self.launches.calls), launched)

    def test_a_retry_after_the_wake_of_a_manager_that_reads_missing_starts_no_second_manager(self):
        svc = self.begin()
        sid = svc.state_goal("owner/p01", GOAL)
        self.queued.run_next()
        self.seen(svc, sid)  # no brief yet: an overdue manager reads missing, not gone
        self.tick(svc, 0)
        self.gone(svc)
        self.tick(svc, 300)
        self.assertEqual((len(self.revives()), len(self.rows("manager.woken"))), (1, 1))
        launched = len(self.launches.calls)
        self.assertEqual(svc._manager_state(svc._sprints[sid])[0], sprints.MISSING)

        self.now[0] = T0 + 301
        with self.assertRaises(sprints.Refused) as caught:
            svc.retry_manager("owner/p01", sid)
        self.assertEqual(str(caught.exception), sprints.WAKING)
        self.drain()
        self.assertEqual((len(self.revives()), len(self.launches.calls)), (1, launched))

    def test_a_retry_or_continue_after_a_message_woke_the_session_before_it_is_listed_resumes_nothing_more(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.now[0] = T0 + 110  # a message just before the two minutes: the console wakes the session for it
        svc.send_message("owner/p01", sid, "please go on")
        self.drain()
        self.assertEqual([n.route for n in self.nudges if n.sprint_id == sid][-1], nudge.WAKE)
        sent = len(self.nudges)
        launched = len(self.launches.calls)

        self.now[0] = T0 + 125  # the two minutes have passed, the session is still not listed
        for ask in (svc.retry_manager, svc.continue_sprint):
            with self.subTest(ask.__name__), self.assertRaises(sprints.Refused) as caught:
                ask("owner/p01", sid)
            self.assertEqual(str(caught.exception), sprints.WAKING)
        self.drain()
        self.assertEqual((len(self.nudges), len(self.launches.calls)), (sent, launched))

    def test_with_no_account_with_room_continue_and_retry_on_a_gone_manager_are_refused_for_room(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.now[0] = T0 + 300
        self.append(svc, [(capacity.READING, None, {
            "profile": "work", "http_status": 429, "status": "rejected", "windows": {
                "7d": {"status": "rejected", "utilization": 1.0, "reset": int(T0) + 3600}}})])
        self.drain()
        self.nudges.clear()
        for ask in (svc.continue_sprint, svc.retry_manager):
            with self.subTest(ask.__name__), self.assertRaises(sprints.Refused) as caught:
                ask("owner/p01", sid)
            self.assertEqual(str(caught.exception), capacity.NO_ROOM_REFUSAL)
        self.drain()
        self.assertEqual((self.nudges, self.rows("sprint.continued")), ([], []))


    def test_a_gone_manager_with_no_account_with_room_publishes_one_wait_card_and_its_unread_message_waits(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.tick(svc, 0)
        self.gone(svc)
        self.now[0] = T0 + 300
        svc.send_message("owner/p01", sid, "please go on")
        self.drain()
        reset = int(T0) + 3600
        self.append(svc, [(capacity.READING, None, {
            "profile": "work", "http_status": 429, "status": "rejected", "windows": {
                "7d": {"status": "rejected", "utilization": 1.0, "reset": reset}}})])
        self.drain()
        self.nudges.clear()

        svc.revive()

        (card,) = [i for i in json.loads(svc.view_bytes)["inbox"]["open"] if i["reason"] == "account_out"]
        self.assertEqual((card["action"], card["sprint_id"]), ("wait", sid))
        self.assertEqual(card["until"], datetime.fromtimestamp(reset, timezone.utc).isoformat())
        (message,) = [m for m in self.shown(svc)["messages"] if m["text"] == "please go on"]
        self.assertEqual(message["state"], "waiting")
        self.assertIn("no account has room", message["state_text"])
        self.assertEqual(self.nudges, [])

    def test_a_manager_in_its_closing_report_phase_is_not_read_as_gone_so_no_retry_is_offered_it_would_refuse(self):
        svc = self.begin()
        sid = self.on_track(svc)
        svc.send_report(sid, self.secret(sid), {**REPORT, "phase": "closing"})
        self.drain()
        self.gone(svc)
        self.tick(svc, 300)

        state, _, retry = svc._manager_state(svc._sprints[sid])
        self.assertEqual((state, retry), ("started", False))
        self.assertEqual(self.shown(svc)["retry"], False)

    def test_the_replacement_of_a_taken_over_manager_is_not_read_as_gone_while_it_is_not_yet_listed(self):
        svc = self.begin()
        sid = self.on_track(svc)
        self.append(svc, [("session.unlisted", "owner/p01", {"session_id": "s-1"})])
        self.assertEqual(svc._manager_state(svc._sprints[sid])[0], "gone")

        self.now[0] = T0 + 60
        self.append(svc, [("manager.started", "owner/p01", {
            "sprint_id": sid, "goal": GOAL, "profile": "work", "session_name": self.name(sid), "takeover": True})])

        self.assertIsNone(svc._sprints[sid].manager_session)
        self.assertEqual(svc._manager_state(svc._sprints[sid])[::2], ("started", False))

    def test_a_run_that_ends_while_the_manager_is_gone_brings_it_back_through_its_stated_wait(self):
        svc = self.begin()
        sid = self.on_track(svc)
        wait = datetime.fromtimestamp(T0 + 3600, timezone.utc).isoformat()
        svc.send_report(sid, self.secret(sid), {**REPORT, "wait_until": wait, "wait_reason": "the daily workflow"})
        self.tick(svc, 0)
        self.gone(svc)
        self.tick(svc, 300)  # gone over two minutes, the stated wait stands: nothing is sent
        self.assertEqual((self.revives(), self.rows("manager.woken")), ([], []))
        self.nudges.clear()

        ended = RunState(
            run="12-20270115T075000Z-ab12", project="owner/p01", issue=12, stage="landed", step=None, wait=None,
            stop=None, done=True, last_event=datetime.fromtimestamp(T0 + 290, timezone.utc).isoformat(),
            process=None, alive=False, engine_alive=False)
        svc._engine = mock.Mock(poll=lambda: engine_runs.EnginePoll((ended,), ()))
        self.now[0] = T0 + 301
        svc.poll_engine_runs()  # the one call that appends the row; no revive() poll runs
        self.drain()
        self.assertEqual([row["issue"] for row in self.rows("engine_run.ended")], [12])
        self.assertEqual(self.revives(), [nudge.Nudge(
            sid, "revive", self.name(sid), "s-1", "work", "/srv/p01")])
        self.assertEqual(len(self.rows("manager.woken")), 1)


class LimitStopServiceTest(IdleCase):
    def test_a_manager_stopped_on_a_weekly_limit_is_moved_to_an_account_with_room_while_the_sprint_waits_on_the_owner(self):
        svc, sid = self.listed_out()
        svc.ask_questions(sid, self.secret(sid), ROUND)
        self.now[0] = T0 + 60
        svc.ingest_hook(json.dumps({"hook_event_name": "StopFailure", "session_id": "s-1",
                                    "cwd": "/srv/p01", "error": "rate_limit"}).encode("utf-8"))
        self.assertEqual(svc._sessions["s-1"].state, "limit")

        self.poll(svc, 300)
        self.assertEqual([call.profile for call in self.launches.calls], ["work", "home"])
        self.assertIs(self.launches.calls[-1].takeover, True)
        started = self.rows("manager.started")[-1]
        self.assertEqual((started["profile"], started["moved"]), ("home", True))
        self.assertEqual(self.rows("sprint.continued"), [])
        self.assertEqual(self.continues(), [])
