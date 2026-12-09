"""Who answered a card of a colleague's sprint, the starter or the owner, in either order (#2157)."""

from __future__ import annotations

import contextlib
import io
import json
import time
import unittest

from agent_tools.console import answer as tracker_answer
from agent_tools.console import prompt_card, sprints
from agent_tools.console import view as consoleview
from agent_tools.console.event_log import QUESTIONS_ASKED
from agent_tools.system.forge_api import ForgeError

from . import test_console_guest_actions as actions
from . import test_console_prompt_card_service as prompts_service
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .console_test_support import PIXEL, WIDE
from .test_console_guest_service import COLLEAGUE, GOAL

TIER = "integration"  # it runs a console service with its HTTP server and event log

ACTOR, SECOND = actions.ACTOR, actions.SECOND
REFUSALS = (sprints.ANSWERED_ALREADY, sprints.NOT_OPEN, tracker_answer.NOT_OPEN,
            prompt_card.NOT_OPEN)
HEAD = "a" * 40


def card(view, key):
    """The open or answered inbox card `key` of a decoded view."""
    found = [item for part in ("open", "answered") for item in view["inbox"][part]
             if item["key"] == key]
    assert len(found) == 1, (key, found)
    return found[0]


class WhoAnsweredTest(actions.GuestWriteCase):
    # The tracker and the held prompt are the ones StarterTrackerTest and GuestPermissionTest build.
    SLUG, REPORT, HELD, RELEASE, PAID, HOLD, APPROVALS = (
        getattr(actions.StarterTrackerTest, name)
        for name in ("SLUG", "REPORT", "HELD", "RELEASE", "PAID", "HOLD", "APPROVALS"))
    item, report, reporting, write = (
        getattr(actions.StarterTrackerTest, name)
        for name in ("item", "report", "reporting", "write"))
    hook, held = (getattr(prompts_service.GuestPermissionTest, name) for name in ("hook", "held"))

    def setUp(self):
        super().setUp()
        self.failing = True
        self.posted = []

    def recorder(self, *args):
        if self.failing:
            raise ForgeError("gh_failed", "gh: Server Error (HTTP 502)", transient=False)
        self.posted.append(args)
        return 1

    def service(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        self.sent, self.items = [], [self.item(n) for n in (self.RELEASE, self.PAID)]
        return self.start(
            tracker=lambda project_id, slug, *, cancelled: (
                self.items if project_id == "owner/p01" else []),
            slug_of=lambda root: self.SLUG, activity=lambda root: time.time(),
            branch_pattern_of=lambda root: "issue-<num>-<slug>",
            tick=lambda *a, **k: self.ticked(*a),
            owner_path=lambda *a, **k: self.sent.append(a[:3]),
            criterion_path=lambda *a, **k: self.sent.append(a[:3]),
            look_reader=lambda slug, pr: ("open", HEAD), look_recorder=self.recorder,
            write_sleep=lambda seconds: False)

    def ticked(self, *args):
        """The tracker write the service is given; a test replaces it to play a race."""
        self.sent.append(args[:3])

    def views(self, svc):
        return json.loads(svc.view_bytes), json.loads(svc.guest_view_bytes(COLLEAGUE))

    def looking(self, svc, by):
        sid = self.waiting(svc, "owner/p01", by)
        svc.approve_brief("owner/p01", sid, 1)
        pictures = [{"picture": self.picture(svc, sid, data), "line": f"the card {pair}",
                     "pair": pair} for data, pair in ((PIXEL, "before"), (WIDE, "after"))]
        with svc._ingest:
            appended = svc.log.append([(QUESTIONS_ASKED, "owner/p01", {
                "sprint_id": sid, "goal": GOAL, "blocker": False, "look_repo": "owner/p01",
                "questions": [{**actions.QUESTION, "pictures": pictures,
                               "look": {"issue": 7, "pr": 8, "head": HEAD, "approve": "files"}}]})])
            svc._apply(appended)
        self.rounds[sid] = appended[-1].seq
        return sid

    def refused(self, call):
        """The refusal text of `call`, which must raise one of the already-answered refusals."""
        with self.assertRaises((sprints.Refused, tracker_answer.Refused, prompt_card.Refused)) as raised:
            call()
        self.assertIn(str(raised.exception), REFUSALS)

    def guest_refused(self, svc, route, body):
        status, text = self.still(svc, lambda: self.guest_post(svc, route, body))
        self.assertEqual(status, 409)
        self.assertIn(text.decode().strip(), REFUSALS)

    def test_the_owner_or_the_starter_answers_first_and_the_card_names_who(self):
        svc = self.service()
        for first in ("starter", "owner"):
            by = COLLEAGUE if first == "starter" else None
            with self.subTest(card="question", first=first):
                sid = self.asking(svc, "owner/p01", ACTOR)
                body = self.bodies(sid, sid)["/api/round-answer"]
                answer = lambda: svc.answer_question(  # noqa: E731
                    "owner/p01", sid, self.rounds[sid], 0, 0, None)
                if first == "starter":
                    self.assertEqual(self.guest_post(svc, "/api/round-answer", body), (204, b""))
                    self.refused(answer)
                else:
                    answer()
                    self.guest_refused(svc, "/api/round-answer", body)
                self.assertEqual([r.get("by") for r in self.rows("question.answered")
                                  if r["sprint_id"] == sid], [by])
                (asked,) = svc._sprints[sid].questions
                self.assertEqual(asked.answered_by, by)
                self.assertEqual(consoleview._question_entry(svc._sprints[sid], asked)["answered_by"], by)
            with self.subTest(card="look", first=first):
                sid = self.looking(svc, ACTOR)
                body = {**self.bodies(sid, sid)["/api/round-answer"], "choice": 1}
                answer = lambda: svc.answer_question(  # noqa: E731
                    "owner/p01", sid, self.rounds[sid], 0, 1, None)
                with contextlib.redirect_stderr(io.StringIO()):
                    if first == "starter":
                        self.guest_post(svc, "/api/round-answer", body)
                        self.refused(answer)
                    else:
                        with contextlib.suppress(ForgeError):
                            answer()
                        self.guest_refused(svc, "/api/round-answer", body)
                self.assertEqual([r.get("by") for r in self.rows("question.answered")
                                  if r["sprint_id"] == sid], [by])
                key = f"question/{sid}/{self.rounds[sid]}/0"
                for view in self.views(svc):
                    self.assertEqual(card(view, key)["answered_by"], by)
            with self.subTest(card="tracker", first=first):
                item = self.item(self.RELEASE if first == "starter" else self.PAID)
                self.reporting(svc, ACTOR, [self.RELEASE, self.PAID])
                svc.poll_tracker()
                route, body = self.write(item)
                answer = lambda: svc.answer_check(  # noqa: E731
                    "owner/p01", item["key"], "approve", item["version"], None, item["confirm"])
                sent = len(self.sent)
                if first == "starter":
                    self.assertEqual(self.guest_post(svc, route, body), (204, b""))
                    self.refused(answer)
                else:
                    answer()
                    self.guest_refused(svc, route, body)
                self.assertEqual(len(self.sent), sent + 1)
                for view in self.views(svc):
                    self.assertEqual(card(view, item["key"])["answered_by"], by)
            with self.subTest(card="permission", first=first):
                n = 1 if first == "starter" else 2
                sid, prompt = self.held(svc, ACTOR, f"s-{n}")
                body = {"prompt": prompt, "answer": "allow"}
                answer = lambda: svc.answer_prompt(prompt, "allow")  # noqa: E731
                if first == "starter":
                    self.assertEqual(self.guest_post(svc, "/api/permission-answer", body),
                                     (204, b""))
                    self.refused(answer)
                else:
                    answer()
                    self.guest_refused(svc, "/api/permission-answer", body)
                self.assertEqual([r.get("by") for r in self.rows("prompt.answered")
                                  if r["prompt"] == prompt], [by])
                folded = svc._prompts[prompt]
                self.assertEqual((folded.state, folded.by), (prompt_card.ALLOWED, by))
                for view in self.views(svc):
                    self.assertEqual([i["key"] for i in view["inbox"]["open"]
                                      if i["reason"] == "permission"], [])
                    self.assertEqual(card(view, f"permission/{prompt}")["answered_by"], by)

    def test_the_view_partitions_a_generator_of_permission_cards_in_one_pass(self):
        svc = self.service()
        _, answered = self.held(svc, ACTOR, "s-1")
        _, waiting = self.held(svc, ACTOR, "s-2")
        svc.answer_prompt(answered, "allow", by=None)
        shown = prompt_card.inbox_entries(
            [svc._prompts[answered], svc._prompts[waiting]], svc._sprints,
            {p: s.root for p, s in svc._states.items()})
        view = consoleview.derive_view(
            states=svc._states.values(), sprints=svc._sprints, records=svc._inbox, sessions=[],
            owner_notices={}, now_ms=1_000, prompt_items=(entry for entry in shown))
        self.assertEqual([i["key"] for i in view["inbox"]["open"] if i["reason"] == "permission"],
                         [f"permission/{waiting}"])
        self.assertEqual([i["key"] for i in view["inbox"]["answered"] if i["reason"] == "permission"],
                         [f"permission/{answered}"])

    def decision(self, svc):
        """A decision item of the starter's sprint, polled in; its slot, route and body."""
        item = self.item(self.HOLD)
        self.items = [item]
        self.reporting(svc, ACTOR, [self.HOLD])
        svc.poll_tracker()
        return item, *self.write(item)

    def test_a_poll_that_reads_the_forge_answer_before_the_writer_returns_keeps_the_starter(self):
        svc = self.service()
        item, route, body = self.decision(svc)
        read = {**item, "answered": True, "questions": [
            {**q, "chosen": q["options"][c]} for q, c in zip(item["questions"], body["choices"])]}

        def ticked(*args):
            self.items = [read]
            svc.poll_tracker()
            self.assertIsNone(svc._inbox[("owner/p01", item["key"])].item.get("answered_by"))

        self.ticked = ticked
        self.assertEqual(self.guest_post(svc, route, body), (204, b""))
        for view in self.views(svc):
            self.assertEqual(card(view, item["key"])["answered_by"], COLLEAGUE)

    def test_the_owner_who_already_ticked_the_same_choices_is_not_credited_to_the_starter(self):
        svc = self.service()
        item, route, body = self.decision(svc)
        self.ticked = lambda *args: False  # the tracker's helper: the comment already read these choices
        self.assertEqual(self.guest_post(svc, route, body), (204, b""))
        for view in self.views(svc):
            self.assertIsNone(card(view, item["key"])["answered_by"])


if __name__ == "__main__":
    unittest.main()
