"""A manager the clients' full listing does not show is gone, whatever its registry file says (#2445).

Run: just agent-workflow-tests
"""
import json
import os

from agent_tools.console import presence

from . import console_test_support as support
from .test_console_revive_service import ReviveCase, T0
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
