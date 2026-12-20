"""The guest writes of the console (#1263): a colleague starts and steers their own sprints.

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import os
import socket
import threading
import time
import unittest
from unittest import mock

from agent_tools.console import guest, inbox, release_card, service, sprints

from agent_tools.console.event_log import (
    MANAGER_NO_PROGRESS, MANAGER_STALLED, MANAGER_STOPPED, QUESTIONS_ASKED, SHARING_OWNER)
from agent_tools.system.forge_api import ForgeError

from . import console_test_support as support
from .console_test_support import PIXEL, WIDE
from .test_console_guest_page import GUEST, named, page_of
from .test_console_guest_service import (
    COLLEAGUE, GOAL, JSON, OTHER_HOST, OWNER_LOGIN, PARTS, ROOT, STRANGER, TAILNET, GuestCase)
from .test_console_inbox import HUMAN, ac_body, approve, comment_node, held_issue, issue_node
from .test_console_page import PAGE, START, full, has_class, nodes
from .test_forge_owner_action import box_body
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

SECOND = "second@example.invalid"
ACTOR = guest.GuestActor(COLLEAGUE, TAILNET)
THEIRS = guest.GuestActor(SECOND, TAILNET)
UNSET = object()
BAD = {"/api/goal": "bad goal", "/api/approve": "bad approve", "/api/reply": "bad reply",
       "/api/round-answer": "bad round answer", "/api/message": "bad message",
       "/api/look-retry": "bad look retry", "/api/answer": "bad answer",
       "/api/check-answer": "bad answer", "/api/check-accept-all": "bad answer",
       "/api/permission-answer": "bad permission answer",
       "/api/retry-manager": "bad retry", "/api/continue": "bad continue"}
# These answer an item that exists apart from any sprint (a tracker item, a held prompt): the
# Starter tests (StarterTrackerTest, GuestPermissionTest) answer them.
TRACKER_WRITES = frozenset({"/api/answer", "/api/check-answer", "/api/check-accept-all",
                            "/api/permission-answer"})
# The project question is no sprint's write: it names only a project, and the guest door's own test
# (GuestQuestionTest) answers it.
QUESTION_WRITES = frozenset({"/api/project-question"})
QUESTION = {"question": "Which store keeps the checkpoints?", "blocks": "the resume slice",
            "options": ["sqlite", "files"], "recommended": "files"}
CLOSED = object()  # the connection was closed under the client (broken pipe or reset)


def read_answer(sock):
    """The refusal a client reads: CLOSED, b"" at EOF, else a status line that keeps its first byte."""
    try:
        got = sock.recv(1)
    except (BrokenPipeError, ConnectionResetError):
        return CLOSED
    if got == b"":
        return got
    try:
        while not got.endswith(b"\r\n") and len(got) < 64:
            more = sock.recv(1)
            if more == b"":
                break
            got += more
    except ConnectionResetError:
        pass
    return got


def door_refused(got):
    return got is CLOSED or got == b"" or got.startswith((b"HTTP/1.1 403 ", b"HTTP/1.0 403 "))


def walk(node):
    """Every mapping inside a decoded view."""
    if isinstance(node, dict):
        yield node
        for member in node.values():
            yield from walk(member)
    elif isinstance(node, list):
        for member in node:
            yield from walk(member)


def sprint_entry(view, sprint_id):
    return next(node for node in walk(view)
                if node.get("type") == "sprint" and node.get("sprint_id") == sprint_id)


def inbox_item(view, key):
    return next(c for item in view["inbox"]["open"] for c in item.get("checks", [item]) if c["key"] == key)


class GuestWriteCase(GuestCase):
    def setUp(self):
        super().setUp()
        self.rounds = {}

    def start(self, **kwargs):
        """The service with its clock held: a colleague's wait runs to the moment the view is read (#2458)."""
        held = time.time()
        kwargs.setdefault("clock", lambda: held)
        return super().start(**kwargs)

    def guest_post(self, svc, path, body, *, token=UNSET, origin=UNSET, logins=(COLLEAGUE,),
                   host="localhost", forwarded_host=TAILNET, extra=None, send_body=True,
                   method="POST"):
        token = self.guest_token() if token is UNSET else token
        origin = "https://" + TAILNET if origin is UNSET else origin
        headers = {**JSON, **(extra or {})}
        if token is not None:
            headers["X-Console-Token"] = token
        if origin is not None:
            headers["Origin"] = origin
        raw = json.dumps(body).encode() if isinstance(body, dict) else body
        connection = support.UnixHTTPConnection(svc.guest_socket)
        try:
            connection.putrequest(method, path, skip_host=True)
            if host is not None:
                connection.putheader("Host", host)
            for name in ([] if forwarded_host is None else [forwarded_host]
                         if isinstance(forwarded_host, str) else forwarded_host):
                connection.putheader("X-Forwarded-Host", name)
            for login in logins:
                connection.putheader("Tailscale-User-Login", login)
            for name, value in headers.items():
                for member in value if isinstance(value, list) else [value]:
                    connection.putheader(name, member)
            connection.putheader("Content-Length", str(len(raw)) if send_body else "100")
            try:
                connection.endheaders(raw if send_body else b"")
            except (BrokenPipeError, ConnectionResetError):
                pass  # refused before the body was read: the answer is already written
            response = connection.getresponse()
            self.last_headers = dict(response.getheaders())
            got = response.status, response.read()
        finally:
            connection.close()
        svc.settle_guest_readings()
        return got

    def still(self, svc, action):
        before = {login: svc.guest_view_bytes(login) for login in (COLLEAGUE, SECOND)}
        result = self.unchanged(svc, action)
        for login, view in before.items():
            self.assertEqual(svc.guest_view_bytes(login), view)
        return result

    def rows(self, kind):
        return [json.loads(row[4]) for row in support.log_rows(self.store) if row[2] == kind]

    def brief(self, svc, sid, version):
        body = json.dumps({"sprint_id": sid, "secret": self.secret(sid), "brief": PARTS}).encode()
        status, _, answer = support.post_page(svc.address, "/api/brief", JSON, body)
        self.assertEqual((status, json.loads(answer)), (200, {"version": version}))

    def picture(self, svc, sid, data):
        status, _, answer = support.post_page(
            svc.address, "/api/picture",
            {"Content-Type": "image/png", "X-Console-Sprint": sid,
             "X-Console-Secret": self.secret(sid)}, data)
        self.assertEqual(status, 200, answer)
        return json.loads(answer)["picture"]

    def ask(self, svc, sid, pictures=(), owner_only=False, text=None):
        question = dict(QUESTION)
        if text is not None:
            question["question"] = text
        if owner_only:
            question["owner_only"] = True
        if pictures:
            question["pictures"] = [
                {"picture": self.picture(svc, sid, data), "line": f"the card {pair}", "pair": pair}
                for data, pair in pictures]
        body = json.dumps({"sprint_id": sid, "secret": self.secret(sid),
                           "round": {"questions": [question]}}).encode()
        status, _, answer = support.post_page(svc.address, "/api/ask", JSON, body)
        self.assertEqual(status, 200, answer)
        self.rounds[sid] = json.loads(answer)["round"]

    def waiting(self, svc, project_id, by):
        sid = svc.state_goal(project_id, GOAL, by=by)
        self.brief(svc, sid, 1)
        return sid

    def asking(self, svc, project_id, by, pictures=(), owner_only=False):
        sid = self.waiting(svc, project_id, by)
        svc.approve_brief(project_id, sid, 1)
        self.ask(svc, sid, pictures, owner_only)
        support.read_whole(svc, sid, self.secret(sid))
        return sid

    def bodies(self, brief_sid, q_sid, project_id="owner/p01"):
        """One valid body per guest write, against the given sprints."""
        mine = {"project_id": project_id, "sprint_id": brief_sid}
        return {
            "/api/goal": {"project_id": project_id, "goal": GOAL},
            "/api/approve": {**mine, "version": 1},
            "/api/reply": {**mine, "version": 1, "reply": "split it"},
            "/api/round-answer": {"project_id": project_id, "sprint_id": q_sid,
                                  "round": self.rounds.get(q_sid, 1), "question": 0, "choice": 0},
            "/api/message": {**mine, "text": "keep the reader"},
            "/api/look-retry": {"project_id": project_id, "sprint_id": q_sid,
                                "round": self.rounds.get(q_sid, 1), "question": 0},
            "/api/answer": {"project_id": project_id, "key": "octo/p01#7", "choices": [0]},
            "/api/check-answer": {"project_id": project_id, "key": "octo/p01#7/ac1",
                                  "answer": "passed", "version": "v1"},
            "/api/check-accept-all": {"project_id": project_id, "card": "held-checks/owner/p01/2026-11-12",
                                      "members": "sha256:none"},
            "/api/permission-answer": {"prompt": 1, "answer": "allow"},
            "/api/retry-manager": mine,
            "/api/continue": mine,
        }


class GuestActionsTest(GuestWriteCase):
    def test_a_colleague_starts_and_steers_their_sprint_on_the_guest_port(self):
        self.seed()
        svc = self.start()
        status, body = self.guest_post(svc, "/api/goal", {"project_id": "owner/p01",
                                                          "goal": GOAL})
        self.assertEqual((status, body), (204, b""))
        (stated,) = self.rows("goal.stated")
        sid = stated["sprint_id"]
        self.brief(svc, sid, 1)
        mine = {"project_id": "owner/p01", "sprint_id": sid}
        status, _ = self.guest_post(svc, "/api/reply", {**mine, "version": 1,
                                                        "reply": "split it"})
        self.assertEqual(status, 204)
        self.brief(svc, sid, 2)
        status, _ = self.guest_post(svc, "/api/approve", {**mine, "version": 2})
        self.assertEqual(status, 204)
        self.ask(svc, sid)
        status, _ = self.guest_post(svc, "/api/round-answer", {
            **mine, "round": self.rounds[sid], "question": 0, "choice": 0})
        self.assertEqual(status, 204)
        status, _ = self.guest_post(svc, "/api/message", {**mine, "text": "keep the reader"})
        self.assertEqual(status, 204)
        for kind in ("goal.stated", "brief.replied", "brief.approved", "question.answered",
                     "sprint.messaged"):
            with self.subTest(kind):
                (row,) = [row for row in self.rows(kind) if row["sprint_id"] == sid]
                self.assertEqual(row["by"], COLLEAGUE)
        self.assertEqual(sprint_entry(json.loads(svc.view_bytes), sid)["started_by"], COLLEAGUE)

    def test_the_owner_s_rows_carry_no_actor(self):
        self.seed()
        svc = self.start()
        owner = {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                 "X-Console-Token": self.owner_token(), **JSON}
        status, _, answer = support.post_page(
            svc.address, "/api/goal", owner,
            json.dumps({"project_id": "owner/p01", "goal": GOAL}).encode())
        self.assertEqual(status, 204, answer)
        (stated,) = self.rows("goal.stated")
        sid = stated["sprint_id"]
        status, _, answer = support.post_page(
            svc.address, "/api/message", owner, json.dumps({
                "project_id": "owner/p01", "sprint_id": sid, "text": "hello"}).encode())
        self.assertEqual(status, 204, answer)
        (messaged,) = self.rows("sprint.messaged")
        self.assertEqual(set(stated), {"sprint_id", "goal"})
        self.assertEqual(set(messaged), {"sprint_id", "goal", "text"})
        (entry,) = svc.read_inbox(sid, self.secret(sid), confirms=True)
        self.assertNotIn("by", entry)

    def test_the_guest_view_marks_what_the_colleague_may_steer(self):
        self.seed()
        svc = self.start()
        mine = self.waiting(svc, "owner/p01", ACTOR)
        own = self.waiting(svc, "owner/p01", None)
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        self.assertIs(sprint_entry(view, mine)["steer"], True)
        self.assertIs(sprint_entry(view, own)["steer"], False)
        self.assertIs(inbox_item(view, f"brief/{mine}")["steer"], True)
        self.assertIs(inbox_item(view, f"brief/{own}")["steer"], False)
        self.assertNotIn('"steer"', svc.view_bytes.decode())

    def test_a_guest_answer_reaches_the_manager_and_answers_a_look_of_their_sprint(self):
        self.seed()
        svc = self.start()
        plain = self.asking(svc, "owner/p01", ACTOR)
        look = self.asking(svc, "owner/p01", ACTOR,
                           pictures=[(PIXEL, "before"), (WIDE, "after")])
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        self.assertIs(inbox_item(view, f"question/{plain}/{self.rounds[plain]}/0")["steer"],
                      True)
        self.assertIs(inbox_item(view, f"question/{look}/{self.rounds[look]}/0")["steer"],
                      True)
        bodies = self.bodies(plain, plain)
        status, body = self.guest_post(svc, "/api/round-answer", bodies["/api/round-answer"])
        self.assertEqual(status, 204, body)
        (entry,) = svc.read_inbox(plain, self.secret(plain), confirms=True)
        self.assertEqual((entry["kind"], entry["by"]), ("answer", COLLEAGUE))
        bodies = self.bodies(look, look)
        status, body = self.guest_post(svc, "/api/round-answer", bodies["/api/round-answer"])
        self.assertEqual((status, body), (204, b""))
        (entry,) = svc.read_inbox(look, self.secret(look), confirms=True)
        self.assertEqual((entry["kind"], entry["by"]), ("answer", COLLEAGUE))

    def test_an_owner_only_question_is_the_starter_s_to_answer_and_the_owner_s(self):
        self.seed()
        svc = self.start()
        sid = self.asking(svc, "owner/p01", ACTOR, owner_only=True)
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        self.assertIs(inbox_item(view, f"question/{sid}/{self.rounds[sid]}/0")["steer"], True)
        body = self.bodies(sid, sid)["/api/round-answer"]
        self.assertEqual(self.guest_post(svc, "/api/round-answer", body), (204, b""))
        (row,) = self.rows("question.answered")
        self.assertEqual(row["by"], COLLEAGUE)
        other = self.asking(svc, "owner/p01", None, owner_only=True)
        svc.answer_question("owner/p01", other, self.rounds[other], 0, 0, None)
        (row,) = [r for r in self.rows("question.answered") if r["sprint_id"] == other]
        self.assertNotIn("by", row)

    def test_a_stopped_sprint_s_brief_is_no_card_on_the_guest_page(self):
        self.seed()
        svc = self.start()
        sid = self.waiting(svc, "owner/p01", ACTOR)
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        self.assertEqual([i["key"] for i in view["inbox"]["open"]], [f"brief/{sid}"])
        svc.stop_sprint("owner/p01", sid)
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        self.assertEqual(view["inbox"]["open"], [])
        self.assertEqual(json.loads(svc.view_bytes)["inbox"]["open"], [])


class StarterCardsTest(GuestWriteCase):
    HEAD = "a" * 40

    def looking(self, svc, by):
        """A sprint with a look card: a before-and-after pair and a `look`."""
        sid = self.waiting(svc, "owner/p01", by)
        svc.approve_brief("owner/p01", sid, 1)
        pictures = [{"picture": self.picture(svc, sid, data), "line": f"the card {pair}",
                     "pair": pair} for data, pair in ((PIXEL, "before"), (WIDE, "after"))]
        with svc._ingest:
            appended = svc.log.append([(QUESTIONS_ASKED, "owner/p01", {
                "sprint_id": sid, "goal": GOAL, "blocker": False, "look_repo": "owner/p01",
                "questions": [{**QUESTION, "pictures": pictures,
                               "look": {"issue": 7, "pr": 8, "head": self.HEAD,
                                        "approve": "files"}}]})])
            svc._apply(appended)
        self.rounds[sid] = appended[-1].seq
        return sid

    def card(self, svc, kind, by):
        """`(sprint, inbox key, route, body)` of one card of `kind` on a sprint `by` started."""
        if kind == "brief":
            sid = self.waiting(svc, "owner/p01", by)
            return (sid, f"brief/{sid}", "/api/approve",
                    {"project_id": "owner/p01", "sprint_id": sid, "version": 1})
        if kind == "look":
            sid = self.looking(svc, by)
        else:
            sid = self.asking(svc, "owner/p01", by, owner_only=kind == "owner_only")
        body = self.bodies(sid, sid)["/api/round-answer"]
        return (sid, f"question/{sid}/{self.rounds[sid]}/0", "/api/round-answer",
                {**body, "choice": 1} if kind == "look" else body)

    def test_the_starter_steers_and_answers_every_question_of_their_sprint(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        posted = []
        svc = self.start(look_reader=lambda slug, pr: ("open", self.HEAD),
                         look_recorder=lambda *args: posted.append(args) or 1)
        for kind in ("brief", "question", "look", "owner_only"):
            with self.subTest(kind=kind, whose="the starter's"):
                sid, key, route, body = self.card(svc, kind, ACTOR)
                view = json.loads(svc.guest_view_bytes(COLLEAGUE))
                self.assertIs(inbox_item(view, key)["steer"], True)
                status, text = self.guest_post(svc, route, body)
                self.assertEqual((status, text), (204, b""))
                answered = "brief.approved" if kind == "brief" else "question.answered"
                (row,) = [r for r in self.rows(answered) if r["sprint_id"] == sid]
                self.assertEqual(row["by"], COLLEAGUE)
            for name, by in (("the owner's", None), ("another colleague's", THEIRS)):
                with self.subTest(kind=kind, whose=name):
                    sid, key, route, body = self.card(svc, kind, by)
                    view = json.loads(svc.guest_view_bytes(COLLEAGUE))
                    self.assertIs(inbox_item(view, key)["steer"], False)
                    status, text = self.still(
                        svc, lambda: self.guest_post(svc, route, body))
                    self.assertEqual(
                        (status, text), (409, guest.NOT_YOUR_SPRINT_TEXT.encode() + b"\n"))
                    self.assertEqual(
                        [r for r in self.rows(answered) if r["sprint_id"] == sid], [])
        self.assertEqual(len(posted), 1)
        recorded = [r for r in self.rows("look.recorded") if r["outcome"] == sprints.LOOK_POSTED]
        self.assertEqual([r["by"] for r in recorded], [COLLEAGUE])

    def test_the_starter_retries_a_failed_look_post_and_no_other_colleague_does(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        posted, failing = [], [True]

        def recorder(*args):
            if failing[0]:
                raise ForgeError("gh_failed", "gh: Server Error (HTTP 502)", transient=False)
            posted.append(args)
            return 1

        svc = self.start(look_reader=lambda slug, pr: ("open", self.HEAD), look_recorder=recorder,
                         write_sleep=lambda seconds: False)
        mine, theirs = self.looking(svc, ACTOR), self.looking(svc, THEIRS)
        with contextlib.redirect_stderr(io.StringIO()):
            svc.answer_question("owner/p01", mine, self.rounds[mine], 0, 1, None, by=ACTOR)
            svc.answer_question("owner/p01", theirs, self.rounds[theirs], 0, 1, None, by=THEIRS)
        failing[0] = False

        def retry(sid):
            return self.guest_post(svc, "/api/look-retry", {
                "project_id": "owner/p01", "sprint_id": sid, "round": self.rounds[sid],
                "question": 0})

        self.assertEqual(self.still(svc, lambda: retry(theirs)),
                         (409, guest.NOT_YOUR_SPRINT_TEXT.encode() + b"\n"))
        self.assertEqual(posted, [])
        self.assertEqual(retry(mine), (204, b""))
        self.assertEqual(len(posted), 1)
        (row,) = [r for r in self.rows("look.recorded")
                  if r["sprint_id"] == mine and r["outcome"] == sprints.LOOK_POSTED]
        self.assertEqual(row["by"], COLLEAGUE)


class StarterTrackerTest(GuestWriteCase):
    SLUG = "octo/p01"
    REPORT = {"status": "the slices are building", "phase": "running", "milestone": "Importer",
              "tracker_url": "https://github.com/owner/p01/milestone/3", "next": "go on"}
    # The issues the colleague's sprint names; the tracker item of each is one of the four kinds.
    HELD, RELEASE, PAID, HOLD = 21, 22, 23, 7
    OTHERS = {"unnamed": 30, "the owner's newer sprint": 31, "another colleague's newer sprint": 32}
    # Approvals, which `/api/check-answer` takes, of an issue no sprint names and of one the owner's sprint names.
    APPROVALS = {"unnamed": 33, "the owner's newer sprint": 34}

    def item(self, number):
        """The tracker item of issue `number`, read as the tracker reader reads it."""
        node = {self.HELD: held_issue(number, ac_body("- [x] [code] A", HUMAN)),
                self.RELEASE: issue_node(number, [comment_node(7000 + number, approve())]),
                **{n: issue_node(n, [comment_node(7000 + n, approve())]) for n in self.APPROVALS.values()},
                self.PAID: issue_node(number, [comment_node(7000 + number, approve("paid"))])
                }.get(number) or issue_node(number, [comment_node(7000 + number, box_body())])
        (found,) = inbox.items_from_node("owner/p01", self.SLUG, node)
        return {**found, "steps_missing": False}

    def report(self, svc, sid, issues):
        body = json.dumps({"sprint_id": sid, "secret": self.secret(sid), "report": {
            **self.REPORT, "issues": [{"issue": n, "stage": "building"} for n in issues],
            "inbox": issues}}).encode()
        status, _, answer = support.post_page(svc.address, "/api/report", JSON, body)
        self.assertEqual(status, 200, answer)

    def reporting(self, svc, by, issues):
        sid = self.waiting(svc, "owner/p01", by)
        svc.approve_brief("owner/p01", sid, 1)
        self.report(svc, sid, issues)
        return sid

    def write(self, item):
        base = {"project_id": "owner/p01", "key": item["key"]}
        if item["reason"] == "decision":
            return "/api/answer", {**base, "choices": [1, 0]}
        if item["reason"] == "held-review":
            return "/api/check-answer", {**base, "answer": "passed", "version": item["version"]}
        return "/api/check-answer", {**base, "answer": "approve", "version": item["version"],
                                     "confirm": item["confirm"]}

    def world(self, items):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        self.sent, self.items = [], list(items)

        def forge(kind):
            return lambda *args, **kwargs: self.sent.append((kind, args[:3]))

        return self.start(
            tracker=lambda project_id, slug, *, cancelled: (
                self.items if project_id == "owner/p01" else []),
            slug_of=lambda root: self.SLUG, activity=lambda root: time.time(),
            tick=forge("tick"), owner_path=forge("owner"), criterion_path=forge("criterion"))

    def test_the_starter_answers_each_tracker_item_of_their_sprint_and_no_other(self):
        mine = [self.item(n) for n in (self.HELD, self.RELEASE, self.PAID, self.HOLD)]
        others = {name: self.item(n) for name, n in self.OTHERS.items()}
        svc = self.world([*mine, *others.values()])
        self.reporting(svc, ACTOR, [self.HELD, self.RELEASE, self.PAID, self.HOLD, 31, 32])
        self.reporting(svc, None, [31])
        self.reporting(svc, THEIRS, [32])
        svc.poll_tracker()
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        self.assertEqual([item["reason"] for item in mine],
                         ["held-review", "verify-approve", "verify-approve", "decision"])
        for item in mine:
            with self.subTest(reason=item["reason"], paid=item.get("paid"), whose="the starter's"):
                self.assertIs(inbox_item(view, item["key"])["steer"], True)
                route, body = self.write(item)
                before = len(self.sent)
                self.assertEqual(self.guest_post(svc, route, body), (204, b""))
                self.assertEqual(len(self.sent), before + 1)
                (row,) = [r for r in self.rows("inbox.changed")
                          if r["key"] == item["key"] and r["answered"] is True]
                self.assertEqual(row["answered_by"], COLLEAGUE)
        sent = list(self.sent)
        for name, item in others.items():
            with self.subTest(whose=name):
                self.assertIs(inbox_item(view, item["key"])["steer"], False)
                route, body = self.write(item)
                self.assertEqual(
                    self.still(svc, lambda: self.guest_post(svc, route, body)),
                    (409, guest.NOT_YOUR_SPRINT_TEXT.encode() + b"\n"))
                self.assertEqual(self.sent, sent)
        self.assertEqual([r for r in self.rows("inbox.changed")
                          if r["key"] in {i["key"] for i in others.values()}
                          and r.get("answered") is True], [])

    def test_the_starter_is_refused_an_approval_no_sprint_of_theirs_names_with_nothing_sent(self):
        approvals = {name: self.item(n) for name, n in self.APPROVALS.items()}
        svc = self.world(list(approvals.values()))
        self.reporting(svc, ACTOR, [self.RELEASE])
        self.reporting(svc, None, [self.APPROVALS["the owner's newer sprint"]])
        svc.poll_tracker()
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        for name, item in approvals.items():
            with self.subTest(whose=name):
                self.assertEqual(item["reason"], "verify-approve")
                self.assertIs(inbox_item(view, item["key"])["steer"], False)
                route, body = self.write(item)
                self.assertEqual(route, "/api/check-answer")
                self.assertEqual(
                    self.still(svc, lambda: self.guest_post(svc, route, body)),
                    (409, guest.NOT_YOUR_SPRINT_TEXT.encode() + b"\n"))
                self.assertEqual(self.sent, [])
        self.assertEqual([r for r in self.rows("inbox.changed") if r.get("answered") is True], [])

    def test_a_later_tracker_read_carries_who_answered_while_the_prompt_stays_answered(self):
        item = self.item(self.HOLD)
        svc = self.world([item])
        self.reporting(svc, ACTOR, [self.HOLD])
        svc.poll_tracker()
        route, body = self.write(item)
        self.assertEqual(self.guest_post(svc, route, body), (204, b""))
        self.items = [{**item, "answered": True}]
        svc.poll_tracker()
        record = svc._inbox[("owner/p01", item["key"])]
        self.assertEqual((record.item["answered"], record.item["answered_by"]), (True, COLLEAGUE))
        self.items = []
        svc.poll_tracker()
        self.assertNotIn(("owner/p01", item["key"]), svc._inbox)


class StarterStallTest(GuestWriteCase):
    """The starter of a sprint retries and continues it; stopping and withdrawing stay the owner's."""

    def world(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        self.queue, self.launches = support.Queued(), support.Launches()
        support.sign_in(self.store, "work")
        return self.start(launcher=self.launches, dispatch=self.queue, session_poll_seconds=3600,
                          profile_dirs=[support.profile_dir(self.store, "work")])

    def sprint(self, svc, by, *, fail=False):
        """A sprint `by` started whose launch already ran, failed when `fail`."""
        if fail:
            self.launches.fail.append("the launcher failed")
        sid = svc.state_goal("owner/p01", GOAL, by=by)
        with contextlib.redirect_stderr(io.StringIO()):
            self.queue.run_next()
        return sid

    def append(self, svc, kind, sid, **payload):
        with svc._ingest:
            svc._apply(svc.log.append([(kind, "owner/p01", {
                "sprint_id": sid, "goal": GOAL, **payload})]))

    def stalled(self, svc, by):
        sid = self.sprint(svc, by)
        self.append(svc, MANAGER_STALLED, sid, reason="the manager keeps failing")
        return sid

    def stuck(self, svc, by):
        sid = self.sprint(svc, by)
        self.append(svc, MANAGER_NO_PROGRESS, sid, status=None)
        return sid

    def write(self, svc, route, sid):
        return self.still(svc, lambda: self.guest_post(
            svc, route, {"project_id": "owner/p01", "sprint_id": sid}))

    def test_the_starter_retries_and_continues_their_sprint_and_never_stops_it(self):
        svc = self.world()
        refused = (409, guest.NOT_YOUR_SPRINT_TEXT.encode() + b"\n")
        cards = {"manager": {}, "failed_start": {}, "progress": {}}
        for whose, by in (("mine", ACTOR), ("theirs", THEIRS), ("the owner's", None)):
            cards["manager"][whose] = self.stalled(svc, by)
            cards["failed_start"][whose] = self.sprint(svc, by, fail=True)
            cards["progress"][whose] = self.stuck(svc, by)
        view = json.loads(svc.guest_view_bytes(COLLEAGUE))
        slug = {"manager": "manager", "failed_start": "failed-start", "progress": "progress"}
        for reason, by_whose in cards.items():
            for whose, sid in by_whose.items():
                with self.subTest(card=reason, whose=whose):
                    self.assertIs(inbox_item(view, f"{slug[reason]}/{sid}")["steer"],
                                  whose == "mine")
        launched = len(self.launches.calls)
        for reason in ("manager", "failed_start"):
            for whose in ("theirs", "the owner's"):
                with self.subTest(retry=reason, whose=whose):
                    self.assertEqual(self.write(svc, "/api/retry-manager", cards[reason][whose]),
                                     refused)
                    self.assertEqual((self.queue.jobs, len(self.launches.calls)), ([], launched))
        for whose in ("theirs", "the owner's"):
            with self.subTest(continue_=whose):
                self.assertEqual(self.write(svc, "/api/continue", cards["progress"][whose]), refused)
        self.assertEqual(self.rows("sprint.continued"), [])
        for reason in ("manager", "failed_start"):
            with self.subTest(retry=reason, whose="mine"):
                sid = cards[reason]["mine"]
                self.assertEqual(self.guest_post(svc, "/api/retry-manager", {
                    "project_id": "owner/p01", "sprint_id": sid}), (204, b""))
                self.assertEqual(len(self.queue.jobs), 1)
                self.queue.run_next()
                self.assertEqual(len(self.launches.calls), launched + 1)
                launched += 1
                (row,) = [r for r in self.rows("manager.started")
                          if r["sprint_id"] == sid and r.get("by")]
                self.assertEqual(row["by"], COLLEAGUE)
        sid = cards["progress"]["mine"]
        self.assertEqual(self.guest_post(svc, "/api/continue", {
            "project_id": "owner/p01", "sprint_id": sid}), (204, b""))
        (row,) = self.rows("sprint.continued")
        self.assertEqual((row["sprint_id"], row["by"]), (sid, COLLEAGUE))
        for route in ("/api/stop", "/api/withdraw"):
            with self.subTest(route=route):
                self.assertEqual(self.write(svc, route, sid),
                                 (403, guest.OWNER_ONLY_TEXT.encode() + b"\n"))


class GuestWriteTableTest(GuestWriteCase):
    def test_the_guest_writes_are_exactly_thirteen(self):
        self.assertEqual(service.GUEST_WRITES, {
            "/api/goal", "/api/approve", "/api/reply", "/api/round-answer", "/api/message",
            "/api/look-retry", "/api/answer", "/api/check-answer", "/api/check-accept-all",
            "/api/permission-answer", "/api/retry-manager", "/api/continue", "/api/project-question"})
        self.assertLessEqual(service.GUEST_WRITES, service.PAGE_WRITES)
        self.assertFalse(service.GUEST_WRITES & service.OWNER_ONLY)

    def test_the_guest_account_writes_are_exactly_five(self):
        self.assertEqual(service.GUEST_ACCOUNT_WRITES, {
            "/api/guest-account", "/api/guest-signin-code", "/api/guest-signin-cancel",
            "/api/guest-account-signout", "/api/guest-account-remove"})
        self.assertLessEqual(service.GUEST_ACCOUNT_WRITES, service.PAGE_WRITES)
        self.assertFalse(service.GUEST_ACCOUNT_WRITES & service.GUEST_WRITES)
        self.assertFalse(service.GUEST_ACCOUNT_WRITES & service.OWNER_ONLY)

    def test_a_view_with_a_colleagues_wait_is_read_at_one_moment_across_a_refused_write(self):
        """The lane of a sprint a colleague started ends at the moment the view is read (#2458), so
        `still` compares two reads of the same moment only when the service's clock is held."""
        self.seed(colleagues={COLLEAGUE: ["owner/p01"]})
        svc = self.start()
        self.waiting(svc, "owner/p01", ACTOR)
        status, _ = self.still(svc, lambda: (time.sleep(0.05), self.guest_post(
            svc, "/api/goal", {"project_id": "owner/p01", "goal": GOAL}, token=None))[1])
        self.assertEqual(status, 403)

    def world(self, svc):
        """Sprints of every owner and project, each with a waiting brief or an open question."""
        made = {}
        for name, project, by in (("mine", "owner/p01", ACTOR), ("own", "owner/p01", None),
                                  ("theirs", "owner/p01", THEIRS), ("other", "owner/p00", None)):
            made[name] = (self.waiting(svc, project, by), self.asking(svc, project, by))
        return made

    def merit_rows(self, made):
        """`(name, route, body, status, text)` for each refusal on its merits."""
        rows = [("goal on another project", "/api/goal",
                 self.bodies(*made["mine"], "owner/p00")["/api/goal"], 409,
                 guest.NOT_YOUR_PROJECT_TEXT)]
        for name, text, project in (("other", guest.NOT_YOUR_PROJECT_TEXT, "owner/p00"),
                                    ("own", guest.NOT_YOUR_SPRINT_TEXT, "owner/p01"),
                                    ("theirs", guest.NOT_YOUR_SPRINT_TEXT, "owner/p01")):
            bodies = self.bodies(*made[name], project)
            rows += [(f"{route} {name}", route, bodies[route], 409, text)
                     for route in sorted(service.GUEST_WRITES - {"/api/goal"} - TRACKER_WRITES - QUESTION_WRITES)]
        bodies = self.bodies(*made["other"], "owner/p01")
        rows += [(f"{route} other in p01", route, bodies[route], 409, sprints.NOT_OPEN)
                 for route in sorted(service.GUEST_WRITES - {"/api/goal"} - TRACKER_WRITES - QUESTION_WRITES)]
        bodies = self.bodies(*made["mine"])
        rows += [(f"{route} extra member", route, {**bodies[route], "by": "owner"}, 400,
                  BAD[route]) for route in sorted(service.GUEST_WRITES - QUESTION_WRITES)]
        rows.append(("/api/project-question extra member", "/api/project-question",  # a guest's author is the door's, never the body's
                     {"project_id": "owner/p01", "question": "why did it fail?", "by": "owner"}, 400, "bad question"))
        return rows

    def test_every_page_write_refuses_the_guest_with_nothing_appended(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        svc = self.start()
        made = self.world(svc)
        for route in sorted(service.PAGE_WRITES - service.GUEST_WRITES
                             - service.GUEST_ACCOUNT_WRITES):
            with self.subTest(route=route):
                status, body = self.still(svc, lambda: self.guest_post(
                    svc, route, b"", send_body=False))
                self.assertEqual((status, body), (403, guest.OWNER_ONLY_TEXT.encode() + b"\n"))
        origin = "https://" + TAILNET
        guards = (
            ("no token", {"token": None}, 403, "token refused"),
            ("wrong token", {"token": "x" * 43}, 403, "token refused"),
            ("owner token", {"token": self.owner_token()}, 403, "token refused"),
            ("no origin", {"origin": None}, 403, "origin refused"),
            ("http origin", {"origin": "http://" + TAILNET}, 403, "origin refused"),
            ("other origin", {"origin": "https://other.invented-tailnet.ts.net"}, 403,
             "origin refused"),
            ("two origins", {"origin": [origin, origin]}, 403, "origin refused"),
            ("no login", {"logins": ()}, 403, guest.NOT_SHARED_TEXT),
            ("two logins", {"logins": (COLLEAGUE, SECOND)}, 403, guest.NOT_SHARED_TEXT),
            ("forged login", {"logins": (STRANGER,)}, 403, guest.NOT_SHARED_TEXT),
            ("tailnet name as Host", {"host": TAILNET}, 403, guest.HOST_TEXT),
            ("other forwarded host", {"forwarded_host": OTHER_HOST}, 403, guest.HOST_TEXT),
            ("no Host", {"host": None}, 403, guest.HOST_TEXT),
            ("Host with a port", {"host": "localhost:80"}, 403, guest.HOST_TEXT),
            ("no forwarded host", {"forwarded_host": None}, 403, guest.HOST_TEXT),
            ("forwarded host with port", {"forwarded_host": TAILNET + ":443"}, 403,
             guest.HOST_TEXT),
            ("two forwarded hosts", {"forwarded_host": [TAILNET, TAILNET]}, 403, guest.HOST_TEXT),
            ("localhost origin", {"origin": "https://localhost"}, 403, "origin refused"),
            ("origin with port", {"origin": "https://" + TAILNET + ":443"}, 403,
             "origin refused"))
        for route in sorted(service.GUEST_WRITES):
            for name, kwargs, status, text in guards:
                with self.subTest(route=route, case=name):
                    got = self.still(svc, lambda: self.guest_post(
                        svc, route, b"", send_body=False, **kwargs))
                    self.assertEqual(got, (status, text.encode() + b"\n"))
            with self.subTest(route=route, case="a GET"):
                got = self.still(svc, lambda: self.guest_post(
                    svc, route, b"", send_body=False, method="GET"))
                self.assertEqual(got, (405, b"method not allowed\n"))
                self.assertEqual(self.last_headers["Allow"], "POST")
        for name, route, body, status, text in self.merit_rows(made):
            with self.subTest(case=name):
                got = self.still(svc, lambda: self.guest_post(svc, route, body))
                self.assertEqual(got, (status, text.encode() + b"\n"))
        with self.subTest(case="forged login on the owner's port"):
            got = self.still(svc, lambda: support.post_page(
                svc.address, "/api/goal",
                {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                 "X-Console-Token": self.owner_token(), "Tailscale-User-Login": COLLEAGUE,
                 **JSON}, json.dumps({"project_id": "owner/p01", "goal": GOAL}).encode()))
            self.assertEqual((got[0], got[2]), (403, guest.OWNER_PORT_TEXT.encode() + b"\n"))
        control = self.bodies(self.waiting(svc, "owner/p01", ACTOR),
                              self.asking(svc, "owner/p01", ACTOR))
        for route, body in control.items():
            if route in ("/api/look-retry", "/api/retry-manager", "/api/continue") or route in TRACKER_WRITES:
                continue  # a retry needs a failed post or launch, a tracker item needs a tracker: the Starter tests
            with self.subTest(case="control", route=route):
                if route == "/api/reply":
                    body = {**body, "sprint_id": self.waiting(svc, "owner/p01", ACTOR)}
                self.assertEqual(self.guest_post(svc, route, body), (204, b""))

    def write_calls(self, svc):
        brief_sid = self.waiting(svc, "owner/p01", ACTOR)
        q_sid = self.asking(svc, "owner/p01", ACTOR)
        return (
            lambda: svc.state_goal("owner/p01", GOAL, by=ACTOR),
            lambda: svc.approve_brief("owner/p01", brief_sid, 1, by=ACTOR),
            lambda: svc.reply_brief("owner/p01", brief_sid, 1, "split it", by=ACTOR),
            lambda: svc.answer_question("owner/p01", q_sid, self.rounds[q_sid], 0, 0, None,
                                        by=ACTOR),
            lambda: svc.send_message("owner/p01", brief_sid, "hello", by=ACTOR),
            lambda: svc.retry_look("owner/p01", q_sid, self.rounds[q_sid], 0, by=ACTOR),
            lambda: svc.answer("owner/p01", "octo/p01#7", [0], by=ACTOR),
            lambda: svc.answer_check("owner/p01", "octo/p01#7/ac1", "passed", "v1", by=ACTOR),
            lambda: svc.retry_manager("owner/p01", brief_sid, by=ACTOR),
            lambda: svc.continue_sprint("owner/p01", brief_sid, by=ACTOR))

    def refused(self, svc, calls, text):
        for call in calls:
            with self.subTest(text=text, call=call.__code__.co_firstlineno):
                def attempt(call=call):
                    with self.assertRaises(sprints.Refused) as raised:
                        call()
                    self.assertEqual(str(raised.exception), text)
                self.still(svc, attempt)

    def test_the_access_list_is_checked_again_at_write_time(self):
        self.seed()
        svc = self.start()
        calls = self.write_calls(svc)
        reading = self.status
        self.status = {"Self": {"DNSName": OTHER_HOST + ".",
                                "TailscaleIPs": reading["Self"]["TailscaleIPs"]}}
        svc.poll_serve()
        self.refused(svc, calls, guest.HOST_TEXT)
        self.status = None
        svc.poll_serve()
        self.refused(svc, calls, guest.NAME_UNREAD_TEXT)
        self.status = reading
        svc.poll_serve()
        svc.set_sharing(False)
        self.refused(svc, calls, guest.SHARING_OFF_TEXT)
        svc.set_sharing(True)
        svc.set_colleague(COLLEAGUE, ("owner/p00",))
        self.refused(svc, calls, guest.NOT_YOUR_PROJECT_TEXT)

    def test_a_removed_colleague_is_refused_at_write_time(self):
        self.seed()
        svc = self.start()
        calls = self.write_calls(svc)
        svc.remove_colleague(COLLEAGUE)
        self.refused(svc, calls, guest.NOT_SHARED_TEXT)

    def test_a_project_unregistered_since_the_page_loaded_is_refused_at_write_time(self):
        self.seed()
        svc = self.start()
        calls = self.write_calls(svc)
        support.write_registry(self.registry, support.entries(2)[:1])
        svc.refresh()
        self.refused(svc, calls, sprints.UNREGISTERED)

    def test_a_brief_of_a_stopping_or_stopped_sprint_takes_no_decision(self):
        self.seed()
        svc = self.start()
        sid = self.waiting(svc, "owner/p01", ACTOR)
        attempts = (lambda: svc.approve_brief("owner/p01", sid, 1, by=ACTOR),
                    lambda: svc.reply_brief("owner/p01", sid, 1, "split it", by=ACTOR))
        svc.stop_sprint("owner/p01", sid)
        self.refused(svc, attempts, sprints.ALREADY_STOPPING)
        with svc._ingest:
            svc._apply(svc.log.append([(MANAGER_STOPPED, "owner/p01", {"sprint_id": sid})]))
        self.refused(svc, attempts, sprints.ENDED)
        self.assertEqual(self.rows("brief.approved"), [])
        self.assertEqual(self.rows("brief.replied"), [])

    def test_a_late_brief_of_a_stopped_sprint_is_refused_when_sent(self):
        self.seed()
        svc = self.start()
        sid = self.waiting(svc, "owner/p01", ACTOR)
        svc.stop_sprint("owner/p01", sid)
        with svc._ingest:
            svc._apply(svc.log.append([(MANAGER_STOPPED, "owner/p01", {"sprint_id": sid})]))
        with self.assertRaises(sprints.Refused) as raised:
            svc.send_brief(sid, self.secret(sid), PARTS)
        self.assertEqual(str(raised.exception), sprints.ENDED)
        self.assertEqual(len(self.rows("brief.sent")), 1)

    def test_a_brief_sent_or_checked_while_a_sprint_is_stopping_is_refused(self):
        self.seed()
        svc = self.start()
        sid = self.waiting(svc, "owner/p01", ACTOR)
        svc.stop_sprint("owner/p01", sid)
        for name, call in (("send", svc.send_brief), ("check", svc.check_brief)):
            with self.subTest(call=name):
                with self.assertRaises(sprints.Refused) as raised:
                    call(sid, self.secret(sid), PARTS)
                self.assertEqual(str(raised.exception), sprints.ALREADY_STOPPING)
        self.assertEqual(len(self.rows("brief.sent")), 1)

    def test_a_single_marked_picture_is_no_look_and_the_colleague_answers_it(self):
        self.seed()
        svc = self.start()
        for pair in ("before", "after"):
            with self.subTest(pair=pair):
                sid = self.asking(svc, "owner/p01", ACTOR, pictures=[(PIXEL, pair)])
                view = json.loads(svc.guest_view_bytes(COLLEAGUE))
                self.assertIs(
                    inbox_item(view, f"question/{sid}/{self.rounds[sid]}/0")["steer"], True)
                status, body = self.guest_post(
                    svc, "/api/round-answer", self.bodies(sid, sid)["/api/round-answer"])
                self.assertEqual((status, body), (204, b""))

    def test_no_refusal_or_stderr_line_names_the_login(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        svc = self.start()
        made = self.world(svc)
        errors = io.StringIO()
        seen = []
        with contextlib.redirect_stderr(errors):
            for name, route, body, status, text in self.merit_rows(made):
                got = self.guest_post(svc, route, body)
                self.assertEqual(got[0], status, name)
                seen.append(got[1].decode())
        for text in (errors.getvalue(), *seen):
            self.assertNotIn("colleague@", text)
            self.assertNotIn("second@", text)
        self.assertIn("console: ", errors.getvalue())


class GuestDoorWriteTest(GuestWriteCase):
    def test_a_guest_answers_a_look_card_of_their_sprint_whichever_option(self):
        head = "a" * 40
        self.seed()
        posted, reads = [], []
        svc = self.start(look_reader=lambda slug, pr: reads.append((slug, pr)) or ("open", head),
                         look_recorder=lambda *args: posted.append(args) or 1)
        for choice in (0, 1):
            with self.subTest(choice=choice):
                sid = self.waiting(svc, "owner/p01", ACTOR)
                svc.approve_brief("owner/p01", sid, 1)
                with svc._ingest:
                    appended = svc.log.append([(QUESTIONS_ASKED, "owner/p01", {
                        "sprint_id": sid, "goal": GOAL, "blocker": False,
                        "look_repo": "owner/p01",
                        "questions": [{**QUESTION, "look": {"issue": 7, "pr": 8, "head": head,
                                                            "approve": "files"}}]})])
                    svc._apply(appended)
                round_id = appended[-1].seq
                asked = next(q for q in svc._sprints[sid].questions if q.round_id == round_id)
                self.assertEqual(asked.look,
                                 sprints.QuestionLook(7, 8, head, "files", repo="owner/p01"))
                got = self.guest_post(svc, "/api/round-answer", {
                    "project_id": "owner/p01", "sprint_id": sid, "round": round_id,
                    "question": 0, "choice": choice})
                self.assertEqual(got, (204, b""))
                (row,) = [r for r in self.rows("question.answered") if r["sprint_id"] == sid]
                self.assertEqual(row["by"], COLLEAGUE)
        self.assertEqual(len(posted), 1)
        self.assertEqual(len(reads), 2)

    def test_a_change_between_admission_and_the_write_refuses_it(self):
        def rename(svc):
            self.status = {"Self": {**self.status["Self"], "DNSName": OTHER_HOST + "."}}
            svc.poll_serve()

        def unread(svc):
            self.status = None
            svc.poll_serve()

        def renamed_back(svc):
            reading = self.status
            rename(svc)
            self.status = reading
            svc.poll_serve()

        def off_and_on(svc):
            svc.set_sharing(False)
            svc.set_sharing(True)

        def removed_and_added(svc):
            svc.remove_colleague(COLLEAGUE)
            svc.set_colleague(COLLEAGUE, ("owner/p01",))

        def narrowed_and_widened(svc):
            svc.set_colleague(COLLEAGUE, ("owner/p00",))
            svc.set_colleague(COLLEAGUE, ("owner/p01",))

        rows = (("rename", rename, guest.HOST_TEXT),
                ("unread", unread, guest.NAME_UNREAD_TEXT),
                ("off", lambda svc: svc.set_sharing(False), guest.SHARING_OFF_TEXT),
                ("removed", lambda svc: svc.remove_colleague(COLLEAGUE), guest.NOT_SHARED_TEXT),
                ("renamed and back", renamed_back, guest.REVOKED_TEXT),
                ("off and on", off_and_on, guest.REVOKED_TEXT),
                ("removed and added", removed_and_added, guest.REVOKED_TEXT),
                ("narrowed and widened", narrowed_and_widened, guest.REVOKED_TEXT))
        for name, change, text in rows:
            with self.subTest(change=name):
                self.setUp()
                self.seed()
                svc = self.start()
                snapshot = []

                def wrapped(svc=svc, change=change):
                    change(svc)
                    snapshot.append(support.log_rows(self.store))

                self.in_flight(svc, wrapped)
                got = self.guest_post(svc, "/api/goal",
                                      {"project_id": "owner/p01", "goal": GOAL})
                self.assertEqual(got, (409, text.encode() + b"\n"))
                self.assertEqual(len(snapshot), 1)
                self.assertEqual(support.log_rows(self.store), snapshot[0])

    def test_name_unread_refuses_every_guest_write_at_the_door(self):
        self.seed()
        self.status = None
        svc = self.start()
        for route in sorted(service.GUEST_WRITES):
            with self.subTest(route=route):
                got = self.still(svc, lambda: self.guest_post(
                    svc, route, b"", send_body=False))
                self.assertEqual(got, (403, guest.NAME_UNREAD_TEXT.encode() + b"\n"))

    def test_sharing_off_refuses_every_guest_write_at_the_door(self):
        self.seed(shared=False)
        svc = self.start()
        for route in sorted(service.GUEST_WRITES):
            with self.subTest(route=route):
                got = self.still(svc, lambda: self.guest_post(
                    svc, route, b"", send_body=False))
                self.assertEqual(got, (403, guest.SHARING_OFF_TEXT.encode() + b"\n"))

    def test_a_peer_neither_root_nor_the_owner_writes_nothing(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        captured = io.StringIO()
        hold = {"event": None}
        waited = []

        def reader(sock):
            if hold["event"] is not None:
                waited.append(hold["event"].wait(5))
            return os.geteuid() + 1

        closed = threading.Event()
        original = service.GuestServer.close_request

        def closing(server, request):
            original(server, request)
            closed.set()

        with contextlib.redirect_stderr(captured):
            svc = self.start(guest_peer_reader=reader)
            rows = support.log_rows(self.store)
            for login in (COLLEAGUE, SECOND):
                self.assertIsNotNone(svc.guest_view_bytes(login))
            body = json.dumps({"project_id": "owner/p01", "goal": GOAL}).encode()
            head = ["POST /api/goal HTTP/1.1", "Host: localhost", f"X-Forwarded-Host: {TAILNET}",
                    f"Tailscale-User-Login: {COLLEAGUE}", "Content-Type: application/json",
                    f"X-Console-Token: {self.guest_token()}", f"Origin: https://{TAILNET}",
                    f"Content-Length: {len(body)}"]
            request = "\r\n".join(head).encode() + b"\r\n\r\n" + body
            with mock.patch.object(service.GuestServer, "close_request", autospec=True,
                                   side_effect=closing):
                for ordering in ("send first", "door closes first"):
                    with self.subTest(ordering=ordering):
                        closed.clear()
                        support.wait_drawn(svc)  # the snapshot is of the drawn view (#2594)
                        owner = svc.view_bytes
                        guests = {login: svc.guest_view_bytes(login) for login in (COLLEAGUE, SECOND)}
                        sent = threading.Event()
                        hold["event"] = sent if ordering == "send first" else None
                        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                            sock.settimeout(5)
                            sock.connect(svc.guest_socket)
                            if ordering == "send first":
                                sock.sendall(request)
                                sent.set()
                                got = read_answer(sock)
                                self.assertTrue(closed.wait(5))
                                hold["event"] = None
                            else:
                                self.assertTrue(closed.wait(5))
                                try:
                                    sock.sendall(request)
                                    got = read_answer(sock)
                                except (BrokenPipeError, ConnectionResetError):
                                    got = CLOSED
                        svc.settle_guest_readings()
                        self.assertTrue(door_refused(got), got)
                        self.assertEqual(support.log_rows(self.store), rows)
                        support.wait_drawn(svc)  # the compare is against the drawn view (#2594)
                        self.assertEqual(svc.view_bytes, owner)
                        for login, view in guests.items():
                            self.assertEqual(svc.guest_view_bytes(login), view)
        self.assertEqual(waited, [True])
        self.assertEqual(captured.getvalue().splitlines(), ["console: guest_refused not_permitted"] * 2)


class RefusedAnswerTest(unittest.TestCase):
    def test_only_a_closed_door_eof_or_a_403_status_line_counts_as_refused(self):
        for got, refused in ((CLOSED, True), (b"", True), (b"HTTP/1.1 403 Forbidden\r\n", True),
                             (b"HTTP/1.0 403 Forbidden\r\n", True), (b"H", False),
                             (b"HTTP/1.1 200 OK\r\n", False), (b"HTTP/1.1 409 Conflict\r\n", False),
                             (b"HTTP/1.1 4030 \r\n", False)):
            with self.subTest(got=got):
                self.assertIs(door_refused(got), refused)

    def test_the_answer_keeps_its_first_byte_and_reads_a_whole_status_line(self):
        def pair():
            a, b = socket.socketpair()
            self.addCleanup(a.close)
            self.addCleanup(b.close)
            b.settimeout(5)
            return a, b

        a, b = pair()
        a.sendall(b"HTTP/1.1 403 Forbidden\r\nrest")
        self.assertEqual(read_answer(b), b"HTTP/1.1 403 Forbidden\r\n")
        a, b = pair()
        a.close()
        self.assertEqual(read_answer(b), b"")
        a, b = pair()
        a.sendall(b"HTTP/1.1 403")
        a.close()
        self.assertEqual(read_answer(b), b"HTTP/1.1 403")


class BothPagesTest(GuestWriteCase):
    def owner_post(self, svc, path, body):
        headers = {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                   "X-Console-Token": self.owner_token(), **JSON}
        status, _, answer = support.post_page(svc.address, path, headers, json.dumps(body).encode())
        self.assertEqual(status, 204, answer)

    def test_both_pages_show_who_started_who_answered_and_who_wrote(self):
        self.seed()
        svc = self.start()
        mine = {"project_id": "owner/p01"}
        status, _ = self.guest_post(svc, "/api/goal", {**mine, "goal": GOAL})
        self.assertEqual(status, 204)
        (stated,) = self.rows("goal.stated")
        sid = stated["sprint_id"]
        self.brief(svc, sid, 1)
        mine["sprint_id"] = sid
        self.assertEqual(self.guest_post(svc, "/api/approve", {**mine, "version": 1})[0], 204)
        self.ask(svc, sid)
        self.assertEqual(self.guest_post(svc, "/api/round-answer", {
            **mine, "round": self.rounds[sid], "question": 0, "choice": 0})[0], 204)
        self.assertEqual(self.guest_post(svc, "/api/message", {**mine, "text": "keep the reader"})[0],
                         204)
        other = "Tidy the settings page"
        self.owner_post(svc, "/api/goal", {"project_id": "owner/p01", "goal": other})
        owner_sid = [row["sprint_id"] for row in self.rows("goal.stated")
                     if row["sprint_id"] != sid][0]
        self.owner_post(svc, "/api/message", {
            "project_id": "owner/p01", "sprint_id": owner_sid, "text": "owner note"})
        owner_frame = json.loads(svc.view_bytes)
        guest_frame = json.loads(svc.guest_view_bytes(COLLEAGUE))
        for name, page, frame, noted in (("owner", PAGE.read_bytes(), owner_frame, "You: owner note"),
                                         ("guest", GUEST, guest_frame, "The owner: owner note")):
            with self.subTest(name):
                snap = page_of(page, [START, {"frame": frame}, {"open": "thread:" + sid}, {"open": "earlier:" + sid}])
                (first,) = [n for n in nodes(snap["projects"]) if n["tag"] == "li"
                            and has_class(n, "sprint") and PARTS["title"] in full(n)]
                (second,) = [n for n in nodes(snap["projects"]) if n["tag"] == "li"
                             and has_class(n, "sprint") and other in full(n)]
                self.assertIn("started by " + COLLEAGUE, full(first))
                self.assertNotIn("started by", full(second))
                lines = [full(n) for n in named(snap["projects"], "message-text")]
                self.assertIn(f"Answered by {COLLEAGUE}: {QUESTION['question']} "
                              f"Answer: {QUESTION['options'][0]}", lines)
                self.assertIn(f"{COLLEAGUE}: keep the reader", lines)
                self.assertIn(noted, lines)

    def test_two_questions_with_the_same_answer_read_differently_in_the_history(self):
        self.seed()
        svc = self.start()
        mine = {"project_id": "owner/p01"}
        self.assertEqual(self.guest_post(svc, "/api/goal", {**mine, "goal": GOAL})[0], 204)
        (stated,) = self.rows("goal.stated")
        sid = stated["sprint_id"]
        self.brief(svc, sid, 1)
        mine["sprint_id"] = sid
        self.assertEqual(self.guest_post(svc, "/api/approve", {**mine, "version": 1})[0], 204)
        asks = ("May the reader change?", "May the writer change?")
        for text in asks:
            self.ask(svc, sid, text=text)
            self.assertEqual(self.guest_post(svc, "/api/round-answer", {
                **mine, "round": self.rounds[sid], "question": 0, "choice": 0})[0], 204)
        owner_frame = json.loads(svc.view_bytes)
        guest_frame = json.loads(svc.guest_view_bytes(COLLEAGUE))
        for name, page, frame in (("owner", PAGE.read_bytes(), owner_frame), ("guest", GUEST, guest_frame)):
            with self.subTest(name):
                snap = page_of(page, [START, {"frame": frame}, {"open": "thread:" + sid}, {"open": "earlier:" + sid}])
                lines = [full(n) for n in named(snap["projects"], "message-text")]
                for text in asks:
                    self.assertIn(f"Answered by {COLLEAGUE}: {text} Answer: {QUESTION['options'][0]}", lines)


if __name__ == "__main__":
    unittest.main()


class GuestWriteDocsTest(unittest.TestCase):
    def text(self, path):
        return " ".join((ROOT / path).read_text().split())

    def test_the_contract_says_a_colleagues_sprint_asks_its_starter_once_on_one_card(self):
        contract = self.text("python/agent_tools/console/manager-contract.md")
        for sentence in (
                "On a sprint a listed colleague started, every card (the brief, questions, looks, "
                "`owner_only` go-aheads, action cards and held checks) goes to the starter. "
                "The owner sees it too and the first answer wins. Ask each thing once, on one card, "
                "and never ask the starter a separate question to copy onto another card.",
                "An entry with `by` is the starter's answer, a look's included: "
                "give it back under this step exactly as the owner's.",
                "`owner_only` marks a go-ahead, which the starter of the sprint may give."):
            with self.subTest(sentence=sentence[:40]):
                self.assertIn(sentence, contract)
        for gone in ("which never answers a look", "Reserve `pair`", "Only the owner approves a look",
                     "a colleague who started the sprint cannot answer it",
                     "is an owner's look and a colleague"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, contract)
        adr = ROOT / "docs/areas/console/adr"
        # A decision record is prose: this test names the records the contract rests on and
        # leaves their wording unpinned (standard:P14).
        for pattern in ("107-the-colleague-who-starts-a-sprint-answers-every-card-of-it.md",
                        "074-*.md", "100-*.md"):
            with self.subTest(record=pattern):
                self.assertEqual(len(list(adr.glob(pattern))), 1)


class OwnerAwayWriteTest(GuestWriteCase):
    """The owner's own login steers the owner's sprints through the guest socket (issue 2903)."""

    def test_the_owner_login_answers_a_question_and_approves_a_brief_as_the_owner(self):
        self.seed()
        self.append([(SHARING_OWNER, None, {"login": OWNER_LOGIN})])
        svc = self.start()
        asked = self.asking(svc, "owner/p01", None)
        waiting = self.waiting(svc, "owner/p01", None)
        bodies = self.bodies(waiting, asked)
        got = self.guest_post(svc, "/api/round-answer", bodies["/api/round-answer"], logins=(OWNER_LOGIN,))
        self.assertEqual(got, (204, b""))
        got = self.guest_post(svc, "/api/approve", bodies["/api/approve"], logins=(OWNER_LOGIN,))
        self.assertEqual(got, (204, b""))
        (answered,) = [r for r in self.rows("question.answered") if r["sprint_id"] == asked]
        (approved,) = [r for r in self.rows("brief.approved") if r["sprint_id"] == waiting]
        self.assertNotIn("by", answered)
        self.assertNotIn("by", approved)
        (entry,) = svc.read_inbox(asked, self.secret(asked), confirms=True)
        self.assertEqual(entry["kind"], "answer")
        self.assertNotIn("by", entry)
        # the owner login cleared between admission and the write: refused, and nothing is appended
        again = self.waiting(svc, "owner/p01", None)
        snapshot = []

        def cleared():
            svc.set_owner_login(None)
            snapshot.append(support.log_rows(self.store))

        self.in_flight(svc, cleared)
        body = {"project_id": "owner/p01", "sprint_id": again, "version": 1}
        got = self.guest_post(svc, "/api/approve", body, logins=(OWNER_LOGIN,))
        self.assertEqual(got, (409, guest.REVOKED_TEXT.encode() + b"\n"))
        self.assertEqual(len(snapshot), 1)
        self.assertEqual(support.log_rows(self.store), snapshot[0])

    def test_a_plan_answer_and_a_release_answer_are_refused_under_their_own_lock_once_the_login_is_gone(self):
        self.seed()
        self.append([(SHARING_OWNER, None, {"login": OWNER_LOGIN})])
        svc = self.start(adopter=object(), forge=object())
        card = svc.post_release_card("a" * 40, "v1.2.0")[0]
        writes = (lambda: svc.answer_release_card(card, "approve"),
                  lambda: svc.answer_plan("plan-1", "q1", "subject", "value"))
        held = guest.GuestActor(OWNER_LOGIN, TAILNET, svc._guest_epoch)
        with svc.away_actor(held):  # the actor holds: the write reaches its own checks, not the away refusal
            with self.assertRaises(sprints.Refused) as stale:
                writes[1]()
        self.assertNotEqual(str(stale.exception), guest.REVOKED_TEXT)
        svc.set_owner_login(None)  # the login cleared after the dispatcher admitted the write
        before = support.log_rows(self.store)
        for write, refused in zip(writes, (release_card.Refused, sprints.Refused)):
            with self.subTest(refused=refused.__module__):
                with svc.away_actor(held), self.assertRaises(refused) as caught:
                    write()
                self.assertEqual(str(caught.exception), guest.REVOKED_TEXT)
        self.assertEqual(support.log_rows(self.store), before)

    def test_the_mac_only_and_unlisted_writes_are_refused_through_the_guest_socket_for_every_login(self):
        self.assertEqual(service.MAC_ONLY_WRITES, {
            "/api/share-tailnet", "/api/share-colleague", "/api/share-remove", "/api/share-owner",
            "/api/signin", "/api/signin-code", "/api/signin-cancel", "/api/signin-link",
            "/api/account-add", "/api/account-remove", "/api/account-signout",
            "/api/guest-account", "/api/guest-signin-code", "/api/guest-signin-cancel",
            "/api/guest-account-signout", "/api/guest-account-remove"})
        self.assertLessEqual(service.MAC_ONLY_WRITES, service.PAGE_WRITES)
        self.assertFalse(service.MAC_ONLY_WRITES & service.OWNER_AWAY_WRITES)
        unlisted = service.PAGE_WRITES - service.OWNER_AWAY_WRITES - service.MAC_ONLY_WRITES
        self.assertLessEqual({"/api/stop", "/api/withdraw", "/api/register-project", "/api/plan-defer", "/api/pin",
                              "/api/plan-approve"}, unlisted)
        self.assertNotEqual(guest.MAC_ONLY_TEXT, guest.OWNER_ONLY_TEXT)
        self.assertEqual(guest.MAC_ONLY_TEXT, "That is done on the console's own Mac.")
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], OWNER_LOGIN: ["owner/p01"]})
        self.append([(SHARING_OWNER, None, {"login": OWNER_LOGIN})])
        svc = self.start()
        started = []
        svc.start_signin = lambda *args: started.append(args)
        svc.signin_link = lambda *args: started.append(args)
        for route in sorted(service.MAC_ONLY_WRITES):
            with self.subTest(route=route, login="owner"):
                got = self.still(svc, lambda: self.guest_post(
                    svc, route, b"", send_body=False, logins=(OWNER_LOGIN,)))
                self.assertEqual(got, (403, guest.MAC_ONLY_TEXT.encode() + b"\n"))
            with self.subTest(route=route, login="colleague"):
                if route in service.GUEST_ACCOUNT_WRITES:  # the colleague's own account routes keep today's guard
                    got = self.still(svc, lambda: self.guest_post(
                        svc, route, b"", send_body=False, token=None))
                    self.assertEqual(got, (403, b"token refused\n"))
                else:
                    got = self.still(svc, lambda: self.guest_post(svc, route, b"", send_body=False))
                    self.assertEqual(got, (403, guest.OWNER_ONLY_TEXT.encode() + b"\n"))
        for route in sorted(unlisted):
            for login in (OWNER_LOGIN, COLLEAGUE):
                with self.subTest(route=route, login=login):
                    got = self.still(svc, lambda: self.guest_post(
                        svc, route, b"", send_body=False, logins=(login,)))
                    self.assertEqual(got, (403, guest.OWNER_ONLY_TEXT.encode() + b"\n"))
        self.assertEqual(started, [])
