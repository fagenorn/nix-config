"""The console's release card routes (#1401): the lead's post, the owner's approval, the restart fold.

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_tools.console import event_log, guest, manager, release_card, service, sessions

from . import console_test_support as support
from .test_console_messages import GOAL_TEXT, PARTS
from .test_console_reports import CLOSING, REPORT
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

COMMIT = "a" * 40
OTHER = "b" * 40
JSON_TYPE = {"Content-Type": "application/json"}


def body(**fields) -> bytes:
    return json.dumps(fields).encode()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = root / "state/console/events.sqlite3"
        self.registry = root / "state/fleet/registry.json"

    def start(self):
        return support.service(self, self.store, self.registry)

    def token(self):
        return (self.store.parent / "page-token").read_text().strip()

    def own(self, svc):
        return {"Origin": f"http://127.0.0.1:{svc.address[1]}", "X-Console-Token": self.token(),
                **JSON_TYPE}

    def lead_post(self, svc, commit=COMMIT, version="v1.2.0", headers=JSON_TYPE):
        return support.post_page(svc.address, release_card.PATH, headers,
                                 body(commit=commit, version=version))

    def answer(self, svc, card, answer, headers=None):
        return support.post_page(svc.address, release_card.ANSWER_PATH,
                                 self.own(svc) if headers is None else headers,
                                 body(card=card, answer=answer))

    def posted_rows(self):
        return [row for row in support.log_rows(self.store)
                if row[2] == "release_card.posted"]

    def state(self, svc):
        status, _, text = support.request(svc.address, "GET", "/api/state")
        self.assertEqual(status, 200)
        return json.loads(text)

    def release_items(self, svc):
        return [item for item in self.state(svc)["inbox"]["open"] if item["reason"] == "release"]


class ReleaseCardRouteTest(Case):
    def test_the_lead_posts_a_card_and_the_owner_approves_it_on_the_page(self):
        svc = self.start()
        status, _, text = self.lead_post(svc)
        self.assertEqual(status, 200)
        answered = json.loads(text)
        card = answered["card"]
        self.assertEqual(answered, {"card": card, "state": "open"})
        (item,) = self.release_items(svc)
        self.assertEqual((item["card"], item["commit"], item["version"]), (card, COMMIT, "v1.2.0"))
        self.assertEqual(self.answer(svc, card, "approve")[0], 204)
        self.assertEqual(self.release_items(svc), [])
        cards = release_card.store_cards(self.store)
        self.assertTrue(release_card.approved(cards, COMMIT, "v1.2.0"))
        self.assertFalse(release_card.approved(cards, COMMIT, "v1.2.1"))

    def test_a_post_naming_a_sprint_records_it_and_a_wrong_secret_or_unknown_sprint_appends_nothing(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start()
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")

        def named(sprint_id, sprint_secret):
            return support.post_page(svc.address, release_card.PATH, JSON_TYPE,
                                     body(commit=COMMIT, version="v1.2.0", sprint_id=sprint_id,
                                          secret=sprint_secret))

        rows = support.log_rows(self.store)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            wrong = named(sid, "not-the-secret")
            unknown = named("f" * 16, secret)
        self.assertEqual((wrong[0], wrong[2]), (403, b"secret refused\n"))
        self.assertEqual(unknown[0], 409)
        self.assertEqual(support.log_rows(self.store), rows)
        self.assertIn(f"console: release_card_refused {sid} secret refused", err.getvalue())
        self.assertIn("console: release_card_refused " + "f" * 16, err.getvalue())
        self.assertNotIn(secret, err.getvalue())
        self.assertNotIn("not-the-secret", err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as err:
            status, _, text = named(sid, secret)
        self.assertEqual(status, 200)
        self.assertEqual(err.getvalue(), "")
        card = json.loads(text)
        self.assertEqual(card["state"], "open")
        (row,) = self.posted_rows()
        self.assertEqual(json.loads(row[4]),
                         {"commit": COMMIT, "version": "v1.2.0", "sprint_id": sid})
        again = self.lead_post(svc)
        self.assertEqual(json.loads(again[2]), card)
        (row,) = self.posted_rows()
        self.assertEqual(json.loads(row[4])["sprint_id"], sid)
        self.assertEqual(release_card.store_cards(self.store)[card["card"]].sprint_id, sid)

    def test_posting_the_same_candidate_again_returns_the_standing_card(self):
        svc = self.start()
        first = json.loads(self.lead_post(svc)[2])
        second = json.loads(self.lead_post(svc)[2])
        self.assertEqual(second, first)
        self.assertEqual(len(self.posted_rows()), 1)
        self.assertEqual(self.answer(svc, first["card"], "approve")[0], 204)
        self.assertEqual(json.loads(self.lead_post(svc)[2]),
                         {"card": first["card"], "state": "approved"})
        declined = json.loads(self.lead_post(svc, OTHER, "v1.3.0")[2])
        self.assertEqual(self.answer(svc, declined["card"], "decline")[0], 204)
        again = json.loads(self.lead_post(svc, OTHER, "v1.3.0")[2])
        self.assertEqual(again["state"], "open")
        self.assertGreater(again["card"], declined["card"])

    def test_a_post_with_an_origin_or_a_bad_body_is_refused_and_appends_nothing(self):
        svc = self.start()
        rows = support.log_rows(self.store)
        origin = {**JSON_TYPE, "Origin": f"http://127.0.0.1:{svc.address[1]}"}
        refused = [
            (self.lead_post(svc, headers=origin), 403, b"origin refused\n"),
            (support.post_page(svc.address, release_card.PATH, {"Content-Type": "text/plain"},
                               body(commit=COMMIT, version="v1.2.0")), 415, b"json only\n"),
            (self.lead_post(svc, commit="A" * 40), 400, b"bad release card\n"),
            (support.post_page(svc.address, release_card.PATH, JSON_TYPE, b" " * 1025),
             413, b"too large\n"),
            (support.post_page(svc.address, release_card.PATH,
                               {**JSON_TYPE, "Transfer-Encoding": "chunked"}, b""),
             411, b"length required\n"),
        ]
        for (status, _, text), want_status, want_text in refused:
            with self.subTest(want=want_status):
                self.assertEqual((status, text), (want_status, want_text))
        self.assertEqual(support.log_rows(self.store), rows)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            forged = support.post_page(
                svc.address, release_card.PATH, JSON_TYPE,
                body(commit=COMMIT, version="v1.2.0", sprint_id="0123456789abcde\nconsole: forged",
                     secret="s"))
        self.assertEqual((forged[0], forged[2]), (400, b"bad release card\n"))
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(support.log_rows(self.store), rows)

    def test_an_answer_without_the_page_guard_or_to_a_closed_card_approves_nothing(self):
        svc = self.start()
        card = json.loads(self.lead_post(svc)[2])["card"]
        origin = f"http://127.0.0.1:{svc.address[1]}"
        rows = support.log_rows(self.store)
        no_token = self.answer(svc, card, "approve", {"Origin": origin, **JSON_TYPE})
        self.assertEqual((no_token[0], no_token[2]), (403, b"token refused\n"))
        no_origin = self.answer(svc, card, "approve",
                                {"X-Console-Token": self.token(), **JSON_TYPE})
        self.assertEqual(no_origin[0], 403)
        missing = self.answer(svc, 99, "approve")
        self.assertEqual((missing[0], missing[2]),
                         (409, release_card.NOT_OPEN.encode() + b"\n"))
        self.assertEqual(support.log_rows(self.store), rows)
        self.assertEqual(self.answer(svc, card, "decline")[0], 204)
        closed = self.answer(svc, card, "approve")
        self.assertEqual((closed[0], closed[2]), (409, release_card.NOT_OPEN.encode() + b"\n"))
        self.assertFalse(release_card.approved(release_card.store_cards(self.store),
                                               COMMIT, "v1.2.0"))

    def test_a_bad_answer_body_is_refused_and_appends_nothing(self):
        svc = self.start()
        self.lead_post(svc)
        rows = support.log_rows(self.store)
        bad = support.post_page(svc.address, release_card.ANSWER_PATH, self.own(svc),
                                body(card=1, answer="maybe"))
        self.assertEqual((bad[0], bad[2]), (400, b"bad release answer\n"))
        text = support.post_page(svc.address, release_card.ANSWER_PATH,
                                 {**self.own(svc), "Content-Type": "text/plain"}, b"{}")
        self.assertEqual((text[0], text[2]), (415, b"json only\n"))
        self.assertEqual(support.log_rows(self.store), rows)

    def test_both_routes_are_owner_only_and_a_guest_view_carries_no_release_card(self):
        for path in (service.RELEASE_CARD_PATH, service.RELEASE_ANSWER_PATH):
            self.assertIn(path, service.OWNER_ONLY)
            self.assertIn(path, service.ROUTES)
        self.assertEqual(service.RELEASE_CARD_PATH, release_card.PATH)
        self.assertEqual(service.RELEASE_ANSWER_PATH, release_card.ANSWER_PATH)
        self.assertIn(service.RELEASE_ANSWER_PATH, service.PAGE_WRITES)
        self.assertNotIn(service.RELEASE_CARD_PATH, service.PAGE_WRITES)
        self.assertNotIn(service.RELEASE_ANSWER_PATH, service.GUEST_WRITES)
        self.assertEqual(guest.OWNER_ONLY_INPUTS["release_items"], ())
        svc = self.start()
        for path in (service.RELEASE_CARD_PATH, service.RELEASE_ANSWER_PATH):
            status, headers, _ = support.request(svc.address, "GET", path)
            self.assertEqual((status, headers["Allow"]), (405, "POST"))

    def test_a_card_past_the_retention_window_takes_no_answer_and_a_post_gets_a_fresh_card(self):
        now = [time.time()]
        stamp = lambda: datetime.fromtimestamp(now[0], timezone.utc).isoformat(timespec="microseconds")
        svc = support.service(self, self.store, self.registry, clock=lambda: now[0],
                              log_clock=stamp)
        approved = json.loads(self.lead_post(svc)[2])["card"]
        self.assertEqual(self.answer(svc, approved, "approve")[0], 204)
        open_card = json.loads(self.lead_post(svc, OTHER, "v1.3.0")[2])["card"]
        self.assertEqual(len(self.release_items(svc)), 1)
        now[0] += (event_log.RETENTION + timedelta(days=1)).total_seconds()
        late = self.answer(svc, open_card, "approve")
        self.assertEqual((late[0], late[2]), (409, release_card.NOT_OPEN.encode() + b"\n"))
        fresh = json.loads(self.lead_post(svc)[2])
        self.assertEqual(fresh["state"], "open")
        self.assertGreater(fresh["card"], open_card)
        again = json.loads(self.lead_post(svc, OTHER, "v1.3.0")[2])
        self.assertEqual(again, {"card": again["card"], "state": "open"})
        self.assertGreater(again["card"], fresh["card"])
        self.assertEqual(len(self.posted_rows()), 4)
        self.assertEqual(self.answer(svc, fresh["card"], "approve")[0], 204)
        self.assertEqual([item["card"] for item in self.release_items(svc)], [again["card"]])

    def test_a_restarted_console_shows_the_same_cards(self):
        first = self.start()
        kept = json.loads(self.lead_post(first)[2])["card"]
        done = json.loads(self.lead_post(first, OTHER, "v1.3.0")[2])["card"]
        self.assertEqual(self.answer(first, done, "approve")[0], 204)
        first.close()
        second = self.start()
        (item,) = self.release_items(second)
        self.assertEqual(item["card"], kept)
        self.assertEqual(json.loads(self.lead_post(second, OTHER, "v1.3.0")[2]),
                         {"card": done, "state": "approved"})


class ReleaseCardWakeTest(Case):
    """An answer to a card a sprint posted messages that sprint's manager and wakes it (#2901)."""

    T0 = 1_800_000_000.0

    def setUp(self):
        super().setUp()
        support.write_registry(self.registry, support.entries(2))
        self.queued = support.Queued()
        self.nudges = []
        self.listed = {}

    def begin(self):
        support.sign_in(self.store, "work")
        svc = support.service(
            self, self.store, self.registry, launcher=support.Launches(), profile_dirs=[support.profile_dir(self.store, "work")],
            dispatch=self.queued, nudger=self.nudges.append, listing=lambda: dict(self.listed),
            clock=lambda: self.T0, session_poll_seconds=3600,
            log_clock=lambda: datetime.fromtimestamp(self.T0, timezone.utc).isoformat(
                timespec="microseconds"))
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        self.queued.run_next()
        name = manager.session_name("owner/p01", sid)
        self.listed["s-1"] = sessions.Observation("s-1", "/srv/p01", 1, "idle", None, name, None)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        self.queued.run_next()
        return svc, sid, secret

    def rows(self, kind):
        return [(row[0], json.loads(row[4])) for row in support.log_rows(self.store)
                if row[2] == kind]

    def test_an_answer_to_a_card_a_sprint_posted_messages_and_nudges_its_manager(self):
        svc, sid, secret = self.begin()
        before, nudged_before = len(self.rows("sprint.messaged")), len(self.nudges)
        card = svc.post_release_card(COMMIT, "v1.2.0", sid, secret)[0]
        later = svc.post_release_card(OTHER, "v1.2.1", sid, secret)[0]
        self.assertEqual(self.queued.jobs, [])
        for card_id, commit, version, word in ((card, COMMIT, "v1.2.0", "approve"),
                                               (later, OTHER, "v1.2.1", "decline")):
            self.assertEqual(self.answer(svc, card_id, word)[0], 204)
            (answered,) = [seq for seq, payload in self.rows("release_card.answered")
                           if payload["card"] == card_id]
            seq, message = self.rows("sprint.messaged")[-1]
            self.assertGreater(seq, answered)
            self.assertEqual(message["sprint_id"], sid)
            for part in (version, commit[:12], word + "d"):
                self.assertIn(part, message["text"])
            self.queued.run_next()
            (_, nudged) = self.rows("sprint.nudged")[-1]
            self.assertEqual((nudged["ok"], nudged["through"]), (True, seq))
        self.assertEqual(len(self.rows("sprint.messaged")), before + 2)
        self.assertEqual(len(self.nudges), nudged_before + 2)

    def test_an_answer_to_a_card_naming_no_sprint_or_an_ended_one_messages_nobody(self):
        svc, sid, secret = self.begin()
        plain = json.loads(self.lead_post(svc)[2])["card"]
        named = svc.post_release_card(OTHER, "v1.2.1", sid, secret)[0]
        settled = (len(self.rows("sprint.messaged")), len(self.rows("sprint.nudged")),
                   len(self.nudges))
        self.assertEqual(self.answer(svc, plain, "approve")[0], 204)
        self.assertEqual(self.queued.jobs, [])
        svc.send_report(sid, secret, REPORT)
        svc.send_closing(sid, secret, CLOSING)
        self.queued.jobs.clear()
        answered = len(self.rows("release_card.answered"))
        self.assertEqual(self.answer(svc, named, "approve")[0], 204)
        self.assertEqual(len(self.rows("release_card.answered")), answered + 1)
        self.assertEqual((len(self.rows("sprint.messaged")), len(self.rows("sprint.nudged")),
                          len(self.nudges), self.queued.jobs), (*settled, []))


if __name__ == "__main__":
    unittest.main()
