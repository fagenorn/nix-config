"""A manager the clients' full listing does not show is gone, whatever its registry file says (#2445).

Run: just agent-workflow-tests
"""
import json
import os

from agent_tools.console import nudge, presence

from . import console_test_support as support
from .test_console_idle_service import IdleCase
from .test_console_questions import ROUND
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
