"""What a session worked and a delivery moved, folded from the event log (#2399).

Run: just agent-workflow-tests
"""
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.console import activity, deliveries
from agent_tools.console.event_log import Event

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

EPOCH = datetime(2026, 12, 1, tzinfo=timezone.utc)
MIN = 60_000


def ms(minutes: float) -> int:
    """The epoch milliseconds `minutes` after the base time."""
    return int(EPOCH.timestamp() * 1000) + int(minutes * MIN)


def row(kind: str, minutes: float, payload: dict, project: str | None = None) -> Event:
    at = (EPOCH + timedelta(minutes=minutes)).isoformat()
    return Event(0, at, kind, project, payload)


def seen(minutes: float, state: str, session_id: str = "s-1") -> Event:
    return row("session.seen", minutes, {"session_id": session_id, "cwd": "/r", "repo": "/r", "state": state})


def hook(minutes: float, event: str, session_id: str = "s-1", **members) -> Event:
    return row("session.hook", minutes, {"event": event, "session_id": session_id, "cwd": "/r", "repo": "/r", **members})


def gone(minutes: float, session_id: str = "s-1") -> Event:
    return row("session.gone", minutes, {"session_id": session_id})


def delivery(minutes: float, moved: float, session_id: str = "s-1", run_id: str = "r-1") -> Event:
    return row("delivery.seen", minutes, {"session_id": session_id, "run_id": run_id, "moved_ms": ms(moved), "issues": []})


class ActivityFoldTest(unittest.TestCase):
    def test_a_working_reading_opens_an_interval_the_next_idle_hook_closes_and_delivery_moves_merge(self):
        closed = activity.fold([seen(0, "working"), hook(10, "Stop")])
        self.assertEqual(closed.working, {"s-1": ((ms(0), ms(10)),)})
        still = activity.fold([seen(0, "working"), seen(3, "working")])
        self.assertEqual(still.working, {"s-1": ((ms(0), None),)}, "a session still working is open, and a repeat reading adds none")
        merged = activity.fold([delivery(1, 1), delivery(6, 6)])
        self.assertEqual(merged.delivery, {"s-1": ((ms(1), ms(6) + deliveries.QUIET_AFTER_MS),)})
        apart = activity.fold([delivery(0, 0), delivery(60, 60)])
        self.assertEqual(apart.delivery["s-1"], ((ms(0), ms(0) + deliveries.QUIET_AFTER_MS),
                                                 (ms(60), ms(60) + deliveries.QUIET_AFTER_MS)))

        log = [seen(0, "working"), seen(20, "idle"), seen(30, "working"), delivery(31, 31), hook(40, "SessionEnd"),
               seen(50, "working", "s-2"), gone(55, "s-2"), seen(60, "working"), delivery(62, 62),
               seen(70, "waiting_permission"), seen(80, "working", "s-3")]
        whole = activity.fold(log)
        self.assertEqual(whole.working, {"s-1": ((ms(0), ms(20)), (ms(30), ms(40)), (ms(60), ms(70))),
                                         "s-2": ((ms(50), ms(55)),), "s-3": ((ms(80), None),)})
        for cut in range(len(log) + 1):
            with self.subTest(cut=cut):
                self.assertEqual(activity.fold(log[cut:], activity.fold(log[:cut])), whole)

        kept = activity.fold([seen(0, "working"), hook(5, "Notification", notification_type="other")])
        self.assertEqual(kept.working, {"s-1": ((ms(0), None),)})
        for closing in (hook(5, "PermissionRequest", tool_name="Bash"), hook(5, "StopFailure", error="rate_limit"),
                        hook(5, "Notification", notification_type="idle_prompt"), seen(5, "limit"),
                        seen(5, "waiting_answer")):
            with self.subTest(closing.payload):
                self.assertEqual(activity.fold([seen(0, "working"), closing]).working, {"s-1": ((ms(0), ms(5)),)})
        none = activity.fold([seen(0, "idle"), hook(1, "SessionStart"), gone(2)])
        self.assertEqual((none.working, none.delivery), ({}, {}))
        received = hook(9, "Stop", received_ms=ms(4))
        self.assertEqual(activity.fold([seen(0, "working"), received]).working, {"s-1": ((ms(0), ms(4)),)},
                         "a hook is dated by its received_ms")

        odd = [row("session.seen", 1, {"session_id": "s-1", "cwd": "/r", "repo": "/r", "state": "bogus"}),
               row("session.seen", 1, {"state": "working"}), row("session.seen", 1, "text"),
               row("delivery.seen", 1, {"session_id": "s-1", "moved_ms": True}),
               row("delivery.seen", 1, {"session_id": 4, "moved_ms": ms(1)}),
               row("delivery.gone", 1, {"session_id": "s-1", "run_id": "r-1"}),
               row("session.gone", 1, {"session_id": None})]
        empty = activity.fold(odd)
        self.assertEqual((empty.working, empty.delivery), ({}, {}))
        prior = activity.fold([seen(0, "working"), delivery(1, 1)])
        before = (dict(prior.working), dict(prior.delivery))
        activity.fold([hook(5, "Stop"), delivery(9, 9)], prior)
        self.assertEqual((dict(prior.working), dict(prior.delivery)), before)

        log = [seen(0, "working"), seen(10, "idle"), seen(20, "working"), seen(30, "idle"), seen(40, "working"),
               delivery(1, 1), delivery(200, 200), seen(5, "working", "s-2"), seen(6, "idle", "s-2")]
        pruned = activity.prune(activity.fold(log), ms(20))
        self.assertEqual(pruned.working, {"s-1": ((ms(20), ms(30)), (ms(40), None))})
        self.assertEqual(pruned.delivery, {"s-1": ((ms(200), ms(200) + deliveries.QUIET_AFTER_MS),)})
        self.assertEqual(activity.fold([seen(50, "idle")], pruned).working, {"s-1": ((ms(20), ms(30)), (ms(40), ms(50)))})

    def test_a_deliverys_movement_is_kept_by_the_issues_it_names_and_a_managers_name_by_its_session(self):
        sprint = "ab12" * 4
        name = f"owner/p00 sprint {sprint}"

        def worker(minutes, issues, project="owner/p00", session_id="w-1"):
            return row("delivery.seen", minutes, {"session_id": session_id, "run_id": "r-1", "moved_ms": ms(minutes),
                                                  "issues": [{"issue": i} for i in issues]}, project)

        def named(minutes, state="working", session_id="m-1", given=name, project="owner/p00"):
            return row("session.seen", minutes, {"session_id": session_id, "cwd": "/r", "repo": "/r", "state": state,
                                                 "name": given}, project)

        quiet = deliveries.QUIET_AFTER_MS
        log = [worker(1, [12, 13]), worker(2, [12], session_id="w-2"), worker(90, [12]), worker(5, [14], project=None),
               named(0), named(10, "idle"), named(20, session_id="m-2"), named(30, session_id="m-3", given="no sprint name here"),
               named(31, session_id="m-4", project="owner/other"), named(32, session_id="m-5", given="owner/p00 sprint short")]
        whole = activity.fold(log)
        self.assertEqual(whole.issues, {("owner/p00", 12): ((ms(1), ms(2) + quiet), (ms(90), ms(90) + quiet)),
                                        ("owner/p00", 13): ((ms(1), ms(1) + quiet),),
                                        (None, 14): ((ms(5), ms(5) + quiet),)},
                         "each issue a delivery names, by project, whichever session runs it")
        self.assertEqual(whole.managed, {"m-1": ("owner/p00", sprint), "m-2": ("owner/p00", sprint)},
                         "only a session whose name is a sprint's, in its own project")
        for cut in range(len(log) + 1):
            with self.subTest(cut=cut):
                self.assertEqual(activity.fold(log[cut:], activity.fold(log[:cut])), whole)
        bad = [row("delivery.seen", 1, {"session_id": "w-1", "run_id": "r", "moved_ms": ms(1), "issues": "12"}),
               row("delivery.seen", 1, {"session_id": "w-1", "run_id": "r", "moved_ms": ms(1), "issues": [4, {"issue": True}, {}]})]
        self.assertEqual(activity.fold(bad).issues, {})
        pruned = activity.prune(whole, ms(60))
        self.assertEqual(pruned.issues, {("owner/p00", 12): ((ms(90), ms(90) + quiet),)})
        self.assertEqual(pruned.managed, {"m-2": ("owner/p00", sprint)}, "m-1's intervals ended, m-2's is open")


if __name__ == "__main__":
    unittest.main()
