"""Accept all answers the viewer's members of the shown daily card with one bounded page write (#2276).

Run: just agent-workflow-tests
"""
import json
import tempfile
import time
import unittest
from pathlib import Path

from agent_tools.console import answer, guest, inbox, service
from agent_tools.verification import verify_answer

from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_answer import C, P, SLUG, dropped, items, review_item, FakeClock
from .test_console_guest_actions import ACTOR, SECOND, GuestWriteCase, inbox_item
from .test_console_guest_service import COLLEAGUE, JSON
from .test_console_inbox import ask, comment_node, issue_node
from .test_console_tracker import Scripted

TIER = "integration"  # in-process HTTP services over a sqlite log

PATH = "/api/check-accept-all"


def check(number):
    """The ready `manual-check` tracker item of issue `number`, read as the tracker reader reads it."""
    return items(number, C + number, ask())[0]


def view_of(svc):
    return json.loads(svc.view_bytes)


def held_card(view):
    (card,) = [i for i in view["inbox"]["open"] if i.get("reason") == "held_checks"]
    return card


def body(card, **over):
    return json.dumps({"project_id": P, "card": card["key"], "members": card["accept_all"]["members"],
                       **over}).encode()


class AcceptAllTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name) / "state/console/events.sqlite3"
        self.registry = Path(tmp.name) / "fleet" / "registry.json"
        self.calls = []
        self.criterion_calls = []
        self.raise_ = None
        self.inside = None
        self.now = time.time()

    def recorder(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.inside is not None:
            self.inside(len(self.calls))
        if callable(self.raise_):
            error = self.raise_(len(self.calls))
            if error is not None:
                raise error

    def criterion(self, *args, **kwargs):
        self.criterion_calls.append((args, kwargs))

    def serve(self, tracked, **kwargs):
        support.write_registry(self.registry, support.entries(1))
        svc = service.ConsoleService(
            self.store, self.registry, port=0, tracker=Scripted(tracked), tracker_seconds=3600,
            owner_path=self.recorder, criterion_path=self.criterion, slug_of=lambda root: SLUG,
            activity=lambda root: time.time(), session_dirs=lambda: [], profile_dirs=lambda: [],
            repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            clock=lambda: self.now, **support.SYNC_REBUILD, **kwargs)
        self.addCleanup(svc.close)
        support.settle_writes(svc)
        svc.poll_tracker()
        svc.start()
        self.headers = {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                        "X-Console-Token": (self.store.parent / "page-token").read_text().strip(),
                        "Content-Type": "application/json"}
        return svc

    def post(self, svc, payload):
        status, _, text = support.post_page(svc.address, PATH, self.headers, payload)
        return status, text

    def answered(self, svc, key):
        return svc._inbox[(P, key)].item["answered"]

    def block(self, svc, member, tracked):
        """The service reads a tracker answer in which `member` (a key) has an open blocker."""
        svc._tracker = Scripted([{**c, "blocked_by": [40]} if c["key"] == member else c for c in tracked])
        svc.poll_tracker()

    def test_a_51_check_card_is_answered_whole_over_http(self):
        tracked = [check(n) for n in range(100, 151)]
        svc = self.serve(tracked)
        card = held_card(view_of(svc))
        self.assertEqual(card["accept_all"]["count"], 51)
        by_key = {c["key"]: c for c in tracked}
        payload = body(card)
        self.assertLessEqual(len(payload), service.MAX_ANSWER_BYTES)
        self.assertEqual(self.post(svc, payload), (204, b""))
        self.assertEqual(self.calls, [
            ((SLUG, by_key[m["key"]]["issue"], by_key[m["key"]]["comment_id"], "passed"),
             {"version": m["version"], "note": None, "paid": False}) for m in card["checks"]])
        self.assertEqual(len(self.calls), 51)
        self.assertTrue(all(self.answered(svc, c["key"]) for c in tracked))

    def test_a_member_blocked_after_display_refuses_the_whole_write(self):
        tracked = [check(n) for n in (101, 102, 103)]
        svc = self.serve(tracked)
        card = held_card(view_of(svc))
        self.block(svc, tracked[1]["key"], tracked)
        self.assertEqual(self.post(svc, body(card)), (409, answer.CARD_CHANGED.encode() + b"\n"))
        self.assertEqual(self.calls, [])

    def test_a_member_blocked_during_the_first_write_keeps_the_first_answer_and_stays_open(self):
        tracked = [check(n) for n in (101, 102, 103)]
        svc = self.serve(tracked)
        card = held_card(view_of(svc))
        first, second, third = [c["key"] for c in card["checks"]]

        def lands(number):
            if number == 1:
                self.inside = None
                self.block(svc, second, tracked)

        self.inside = lands
        self.assertEqual(self.post(svc, body(card)), (409, answer.CARD_CHANGED.encode() + b"\n"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([self.answered(svc, key) for key in (first, second, third)], [True, False, False])

    def test_a_refusal_on_the_second_member_keeps_the_first_and_leaves_the_third(self):
        tracked = [check(n) for n in (101, 102, 103)]
        svc = self.serve(tracked)
        card = held_card(view_of(svc))
        self.raise_ = lambda number: verify_answer.Refused("the check moved") if number == 2 else None
        self.assertEqual(self.post(svc, body(card)), (409, b"the check moved\n"))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual([self.answered(svc, c["key"]) for c in card["checks"]], [True, False, False])

    def test_a_tracker_failure_answers_502(self):
        tracked = [check(n) for n in (101, 102)]
        clock = FakeClock()
        svc = self.serve(tracked, monotonic=clock, write_sleep=clock.sleep)
        card = held_card(view_of(svc))
        self.raise_ = lambda number: dropped()
        status, text = self.post(svc, body(card))
        self.assertEqual((status, text), (502, answer.NETWORK_DOWN.encode() + b"\n"))
        self.assertFalse(any(self.answered(svc, c["key"]) for c in card["checks"]))

    def test_a_review_member_is_answered_through_the_criterion_path(self):
        review = review_item()
        svc = self.serve([review])
        card = held_card(view_of(svc))
        self.assertEqual([c["key"] for c in card["checks"]], [review["key"]])
        self.assertEqual(self.post(svc, body(card)), (204, b""))
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.criterion_calls), 1)
        args, kwargs = self.criterion_calls[0]
        self.assertEqual(args[2:], (review["criterion"], "passed"))
        self.assertEqual(kwargs["version"], review["version"])

    def test_the_body_is_exactly_keyed(self):
        exact = {"project_id": P, "card": "held-checks/owner/p00/2026-11-12", "members": "sha256:abc"}
        self.assertEqual(answer.parse_accept_all_request(json.dumps(exact).encode()),
                         (P, exact["card"], "sha256:abc"))
        refused = {"an extra member": {**exact, "key": "k"},
                   "a missing member": {k: v for k, v in exact.items() if k != "members"},
                   "a non-string": {**exact, "members": 3},
                   "an empty string": {**exact, "card": ""}}
        for name, value in refused.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    answer.parse_accept_all_request(json.dumps(value).encode())
        svc = self.serve([check(101)])
        self.assertEqual(self.post(svc, json.dumps({**exact, "key": "k"}).encode()), (400, b"bad answer\n"))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
