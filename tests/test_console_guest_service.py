"""The guest door of the console service (#1237): the guest port, its route table, scoped reads.

Run: just agent-workflow-tests
"""
import ast
import contextlib
import errno
import fcntl
import http.client
import inspect
import io
import json
import os
import queue
import shutil
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.console import (
    account_add, account_remove, capacity, console, guest, home, peer, pin, project_question, serve_probe_check,
    question_records, service, signin, sprints, write_guard)
from agent_tools.console.activation import Activation
from agent_tools.console.spend import Tokens
from agent_tools.console.transcript_digest import PhaseFigures, RunDigest
from agent_tools.console.event_log import (
    GOAL_STATED, MANAGER_STARTED, SHARING_COLLEAGUE, SHARING_OWNER, SHARING_TAILNET, EventLog)

from . import console_test_support as support
from .console_test_support import PIXEL, WIDE
from .test_console_signin import SIGNED_IN
from .test_console_stream import next_frame
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

ROOT = Path(__file__).resolve().parents[1]
TAILNET = "desk.invented-tailnet.ts.net"
OTHER_HOST = "other.invented-tailnet.ts.net"
COLLEAGUE = "colleague@example.invalid"
SECOND = "second@example.invalid"
STRANGER = "stranger@example.invalid"
OWNER_LOGIN = "owner@example.invalid"
FORGED = "forged-probe@example.invalid"
READ_AT = int(time.time())
PROXY_ID = "proxy-acct-zq77"
SPEND_TOKENS = 987654321


def reading_rows(profile, week, session, week_in, session_in, account=None):
    return capacity.report_entries(capacity.parse_report({
        "http_status": 200, "status": "allowed", "reset": READ_AT + week_in, "binding": None,
        "claim": None, "account": account, "session_id": None,
        "windows": {"7d": {"status": "allowed", "utilization": week, "reset": READ_AT + week_in},
                    "5h": {"status": "allowed", "utilization": session,
                           "reset": READ_AT + session_in}}}), profile)


def signed_in_row(profile, address):
    document = {**json.loads(SIGNED_IN), "email": address, "orgName": "org-zq9"}
    return signin.entry(profile, signin.parse_status(0, json.dumps(document).encode()))
SELF_V4 = "100.64.0.10"
SELF_V6 = "fd7a:115c:a1e0::a"
OTHER_DEVICE_ADDRESS = "100.64.0.20"
JSON = {"Content-Type": "application/json"}
GOAL = "make the importer resumable"
PARTS = {"title": "Importer resumes after a crash",
         "done": "the importer resumes after a crash", "excluded": ["no new formats"],
         "slices": ["checkpoint", "resume"], "risks": ["partial writes"],
         "asks": ["which store?"]}

TABLE = {
    "/api/looked": "owner", "/api/answer": "guest-write", "/api/check-answer": "guest-write",
    "/api/check-accept-all": "guest-write", "/api/goal": "guest-write",
    "/api/withdraw": "owner", "/api/approve": "guest-write", "/api/reply": "guest-write",
    "/api/retry-manager": "guest-write", "/api/message": "guest-write", "/api/stop": "owner", "/api/stop-copy": "owner",
    "/api/round-answer": "guest-write", "/api/continue": "guest-write", "/api/exclusion": "owner", "/api/pin": "owner",
    "/api/signin": "owner", "/api/signin-code": "owner", "/api/signin-cancel": "owner",
    "/api/signin-link": "owner", "/api/account-add": "owner", "/api/account-remove": "owner",
    "/api/account-signout": "owner", "/api/register-project": "owner", "/api/plan-answer": "owner",
    "/api/plan-approve": "owner", "/api/adoption-register": "owner", "/api/adoption-merge": "owner",
    "/api/plan-defer": "owner", "/api/register-confirm": "owner", "/api/trust-check": "owner",
    "/api/register-cancel": "owner", "/api/owner-notice": "owner", "/api/owner-notice-withdraw": "owner",
    "/api/live-fault-withdraw": "owner", "/api/project-question": "guest-write",
    "/api/project-question-delete": "owner", "/api/activate": "owner", "/api/share-tailnet": "owner",
    "/api/share-colleague": "owner", "/api/share-remove": "owner", "/api/share-owner": "owner",
    "/api/host-alerts-save": "owner",
    "/api/host-alerts-switch": "owner", "/api/host-alerts-chats": "owner", "/api/host-alerts-test": "owner",
    "/api/look-retry": "guest-write", "/api/brief": "owner", "/api/report": "owner", "/api/close": "owner",
    "/api/inbox": "owner", "/api/inbox-confirm": "owner", "/api/message-reply": "owner", "/api/recap": "owner", "/api/ask": "owner",
    "/api/withdraw-question": "owner", "/api/notice": "owner", "/api/notices": "owner",
    "/api/withdraw-notice": "owner", "/api/live-fault": "owner", "/api/problem": "owner", "/api/problems": "owner",
    "/api/picture": "owner", "/api/permit": "owner",
    "/api/hooks": "owner", "/api/readings": "owner", "/api/release-card": "owner",
    "/api/release-answer": "owner", "/spend": "owner", "/work": "owner", "/api/permission-prompt": "owner",
    "/api/permission-answer": "guest-write", "/api/sprint-status": "owner", "/api/profile": "owner",
    "/api/excluded": "owner", "/projects": "guest-home", "/project/": "guest-home", "/": "guest", "/api/state": "guest", "/api/stream": "guest",
    "/api/whoami": "guest", "/api/picture/": "guest", "/api/guest-account": "guest-account",
    "/api/guest-signin-code": "guest-account", "/api/guest-signin-cancel": "guest-account",
    "/api/guest-account-signout": "guest-account", "/api/guest-account-remove": "guest-account",
}


# The member names of a guest's project and sprint entries as the view code at the start of issue 2844 built them over this test's fixture.
GUEST_PROJECT_KEYS = frozenset({
    'engine_runs', 'finished_sprints', 'last_activity', 'notice_post', 'notices', 'open_work', 'outside_sprints',
    'overlaps', 'project_id', 'questions', 'quiet', 'root', 'sprints', 'tracker_read', 'type', 'waits'})
GUEST_SPRINT_KEYS = frozenset({
    'account_label', 'age_text', 'approval', 'ball', 'ball_text', 'checks', 'closing', 'done_text', 'ended_at',
    'faults_text', 'finished_text', 'goal', 'goal_pictures', 'held_since', 'helper', 'issues', 'lane', 'legend',
    'live_faults', 'manager_state', 'manager_text', 'manager_until', 'messages', 'milestone', 'move', 'movement',
    'next', 'next_text', 'now_reason', 'now_text', 'now_titled', 'now_until', 'permission_text', 'pictures',
    'progress', 'progress_text', 'reach_text', 'report_groups', 'retry', 'room', 'sessions', 'sign', 'sprint_id',
    'started_by', 'state', 'state_text', 'state_until', 'stated_at', 'stated_until', 'status', 'status_at', 'steer',
    'stop_text', 'stoppable', 'tell_since', 'tell_text', 'title', 'tracker_url', 'turn', 'turn_text', 'turn_to',
    'turn_until', 'type', 'unread_since', 'unread_text', 'waiting', 'waits', 'work_text'})


def dispatch_violations(source: str, names: Mapping[str, object],
                        routes: frozenset[str]) -> tuple[int, list[str]]:
    """The route comparisons of the handler classes in `source`, and those not registered."""
    violations: list[str] = []
    checked = 0

    def registered(value: object) -> bool:
        if isinstance(value, str):
            return value in routes
        if isinstance(value, (frozenset, set, tuple, dict)):
            return all(member in routes for member in value)
        return False

    def check(operand: ast.expr) -> None:
        if isinstance(operand, (ast.Tuple, ast.Set)):
            for member in operand.elts:
                check(member)
        elif isinstance(operand, ast.Constant):
            if isinstance(operand.value, str) and operand.value.startswith("/"):
                violations.append(f"literal {operand.value} at line {operand.lineno}")
        elif isinstance(operand, ast.Name):
            if operand.id not in names or not registered(names[operand.id]):
                violations.append(f"unregistered {operand.id} at line {operand.lineno}")
        else:
            violations.append(f"unchecked operand at line {operand.lineno}")

    def is_route(node: ast.expr) -> bool:
        return isinstance(node, ast.Name) and node.id == "route"

    for tree_class in ast.walk(ast.parse(source)):
        if not (isinstance(tree_class, ast.ClassDef)
                and tree_class.name in ("ConsoleHandler", "GuestHandler")):
            continue
        for node in ast.walk(tree_class):
            if isinstance(node, ast.Compare):
                operands = [node.left, *node.comparators]
                if any(is_route(operand) for operand in operands):
                    checked += 1
                    for operand in operands:
                        if not is_route(operand):
                            check(operand)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "startswith" and is_route(node.func.value)):
                checked += 1
                argument = node.args[0] if node.args else None
                if not (isinstance(argument, ast.Name) and argument.id in ("PICTURE_PREFIX", "PROJECT_PREFIX")):
                    violations.append(f"startswith without a registered prefix at line {node.lineno}")
    return checked, violations


class GuestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "state/console/events.sqlite3"
        self.registry = self.root / "state/fleet/registry.json"
        self.guest_socket = support.guest_socket_path(self)
        self.status = {"Self": {"DNSName": TAILNET + ".", "TailscaleIPs": [SELF_V4, SELF_V6]}}

    def seed(self, shared=True, row=None, colleagues=None):
        colleagues = {COLLEAGUE: ["owner/p01"]} if colleagues is None else colleagues
        self.store.parent.mkdir(parents=True, exist_ok=True)
        log = EventLog(self.store)
        try:
            rows = [row] if row is not None else (
                [(SHARING_TAILNET, None, {"shared": True})] if shared else [])
            rows += [(SHARING_COLLEAGUE, None, {"login": login, "projects": projects})
                     for login, projects in colleagues.items()]
            log.append(rows)
        finally:
            log.close()

    def append(self, rows):
        log = EventLog(self.store)
        try:
            log.append(rows)
        finally:
            log.close()

    def start(self, **kwargs):
        support.write_registry(self.registry, support.entries(2))
        kwargs.setdefault("status_reader", lambda: self.status)
        kwargs.setdefault("serve_seconds", 3600)
        svc = support.service(
            self, self.store, self.registry, guest_socket=self.guest_socket, **kwargs)
        svc.poll_serve()
        return svc

    def request(self, address, method, path, host, logins, headers, length, forwarded_host=None):
        connection = (support.UnixHTTPConnection(address) if isinstance(address, str)
                      else http.client.HTTPConnection(*address, timeout=5))
        try:
            connection.putrequest(method, path, skip_host=True)
            if host is not None:
                connection.putheader("Host", host)
            for name in ([] if forwarded_host is None else [forwarded_host]
                         if isinstance(forwarded_host, str) else forwarded_host):
                connection.putheader("X-Forwarded-Host", name)
            for login in logins:
                connection.putheader("Tailscale-User-Login", login)
            for name, value in (headers or {}).items():
                for member in (value if isinstance(value, list) else [value]):
                    connection.putheader(name, member)
            if length is not None:
                connection.putheader("Content-Length", str(length))
            connection.endheaders()
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def guest(self, svc, method, path, host="localhost", forwarded_host=TAILNET,
              logins=(COLLEAGUE,), headers=None, length=None):
        got = self.request(svc.guest_socket, method, path, host, logins, headers, length,
                           forwarded_host)
        svc.settle_guest_readings()
        return got

    def owner(self, svc, method, path, headers=None, length=None):
        return self.request(svc.address, method, path, f"{svc.address[0]}:{svc.address[1]}",
                            (), headers, length)

    def without_reading(self, raw):
        """The owner's view with the guest-port reading removed."""
        state = json.loads(raw)
        del state["sharing"]["last_request"]
        del state["sharing"]["other_device_seen"]
        return state

    def unchanged(self, svc, action):
        rows, view = support.log_rows(self.store), self.without_reading(svc.view_bytes)
        result = action()
        self.assertEqual(support.log_rows(self.store), rows)
        self.assertEqual(self.without_reading(svc.view_bytes), view)
        return result

    def silent(self, svc):
        """What a raw client that sends nothing reads from the guest door: b"" when it is refused."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(svc.guest_socket)
            return sock.recv(1)

    def in_flight(self, svc, change):
        """Run `change` once, after the next guest request is parsed and before it is answered."""
        original = svc.record_guest_request
        done = []

        def hook(reading, *judged):
            if not done:
                done.append(True)
                change()
            return original(reading, *judged)

        svc.record_guest_request = hook

    def last_request(self, svc):
        return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["last_request"]

    def open_stream(self, svc):
        connection = support.UnixHTTPConnection(svc.guest_socket)
        self.addCleanup(connection.close)
        connection.putrequest("GET", "/api/stream", skip_host=True)
        connection.putheader("Host", "localhost")
        connection.putheader("X-Forwarded-Host", TAILNET)
        connection.putheader("Tailscale-User-Login", COLLEAGUE)
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        return response

    def owner_token(self):
        return (self.store.parent / "page-token").read_text().strip()

    def guest_token(self):
        return (self.store.parent / "guest-token").read_text().strip()

    def secret(self, sid):
        return (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")

    def brief_with_picture(self, svc, project_id, goal, data):
        """A sprint of `project_id` whose brief carries one stored picture; its id."""
        sid = svc.state_goal(project_id, goal)
        status, _, answer = support.post_page(
            svc.address, "/api/picture",
            {"Content-Type": "image/png", "X-Console-Sprint": sid,
             "X-Console-Secret": self.secret(sid)}, data)
        self.assertEqual(status, 200, answer)
        picture_id = json.loads(answer)["picture"]
        body = json.dumps({"sprint_id": sid, "secret": self.secret(sid), "brief": {
            **PARTS, "pictures": [{"picture": picture_id, "line": "the shot"}]}}).encode()
        status, _, answer = support.post_page(svc.address, "/api/brief", JSON, body)
        self.assertEqual(status, 200, answer)
        return picture_id


class GuestQuestionTest(GuestCase):
    """A listed colleague asks a project question through the guest door (#2625, ADR-console-136)."""

    def post(self, svc, route, body):
        raw = json.dumps(body).encode()
        connection = support.UnixHTTPConnection(svc.guest_socket)
        try:
            connection.putrequest("POST", route, skip_host=True)
            for name, value in (
                    ("Host", "localhost"), ("X-Forwarded-Host", TAILNET),
                    ("Tailscale-User-Login", COLLEAGUE), ("Content-Type", "application/json"),
                    ("X-Console-Token", self.guest_token()), ("Origin", "https://" + TAILNET),
                    ("Content-Length", str(len(raw)))):
                connection.putheader(name, value)
            try:
                connection.endheaders(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass  # a door that refuses before it reads the body may close while it is sent; its answer is still read
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_an_owner_only_refusal_is_read_though_the_door_closed_before_the_body_was_sent(self):
        self.seed()
        svc = self.start()
        status, body = self.post(svc, "/api/project-question-delete",
                                 {"project_id": "owner/p01", "thread_id": "x" * 8_000_000})
        self.assertEqual((status, body), (403, guest.OWNER_ONLY_TEXT.encode() + b"\n"))

    def test_a_guest_question_body_naming_an_author_is_refused_with_no_row_and_no_session(self):
        self.seed()
        asked = []
        svc = self.start(
            project_asker=lambda ask, cancel: asked.append(ask),
            project_reach=lambda root: project_question.Reach((), None),
            project_question_dispatch=lambda job: job())
        svc._spend_view = {"approximate": False, "days": []}
        rows = lambda: [row for row in support.log_rows(self.store) if row[2].startswith("project_question.")]  # noqa: E731
        before = rows()
        for forged in ({"by": "owner"}, {"by": COLLEAGUE}, {"by": None}):
            with self.subTest(forged=forged):
                status, _ = self.post(svc, "/api/project-question",
                                      {"project_id": "owner/p01", "question": "why?", **forged})
                self.assertEqual(status, 400)
                self.assertEqual((rows(), asked), (before, []))

    def test_a_guests_question_runs_on_their_own_account_even_when_the_owner_pinned_another(self):
        self.seed()
        self.append([
            account_add.added("colleague-1", by=COLLEAGUE),
            signed_in_row("colleague-1", "c1-zq@corp-zq.invalid"),
            signed_in_row("work-zq5", "work-zq5@corp-zq.invalid"),
            *reading_rows("colleague-1", 0.6, 0.5, 3 * 86400, 7200),
            *reading_rows("work-zq5", 0.9, 0.9, 3 * 86400, 7200)])
        asked = []
        profiles = [self.root / "accounts/profiles" / name for name in ("colleague-1", "work-zq5")]
        for path in profiles:
            path.mkdir(parents=True)
        svc = self.start(
            profile_dirs=profiles, project_asker=lambda ask, cancel: asked.append(ask), clock=lambda: READ_AT,
            project_reach=lambda root: project_question.Reach((), None),
            project_question_dispatch=lambda job: job())
        svc._spend_view = {"approximate": False, "days": [
            {"day": "2026-01-01", "session": {}, "project": {}, "project_items": {}}]}
        svc.set_pin("work-zq5", True)  # the owner's own account, with the most room
        svc.ask_project_question("owner/p01", "the owner asks?")
        status, _ = self.post(svc, "/api/project-question", {"project_id": "owner/p01", "question": "the guest asks?"})
        self.assertEqual(status, 204)
        self.assertEqual([ask.profile for ask in asked], ["work-zq5", "colleague-1"])

    def test_a_guest_asks_only_about_listed_projects_and_the_records_hold_no_spend_or_account_name(self):
        self.seed()
        self.append([
            account_add.added("colleague-1", by=COLLEAGUE),
            signed_in_row("colleague-1", "c1-zq@corp-zq.invalid"),
            signed_in_row("work-zq5", "work-zq5@corp-zq.invalid"),
            *reading_rows("colleague-1", 0.6, 0.5, 3 * 86400, 7200),  # less room than the owner's, still his first
            *reading_rows("work-zq5", 0.1, 0.1, 3 * 86400, 7200)])
        asked = []

        def asker(ask, cancel):
            asked.append(ask)
            return project_question.Outcome("answered", answer="Answer: it builds.")

        profiles = [self.root / "accounts/profiles" / name for name in ("colleague-1", "work-zq5")]
        for path in profiles:
            path.mkdir(parents=True)
        svc = self.start(
            profile_dirs=profiles, project_asker=asker, clock=lambda: READ_AT,
            project_reach=lambda root: project_question.Reach((), None),
            project_question_dispatch=lambda job: job())
        svc._spend_view = {"approximate": False, "days": [
            {"day": "2026-01-01", "session": {}, "project": {}, "project_items": {}}]}
        svc.ask_project_question("owner/p01", "what does it build?")  # the owner's records hold spend
        self.assertIsNotNone(json.loads(asked[0].records)["spend"])
        asked.clear()
        rows = lambda: [row for row in support.log_rows(self.store) if row[2].startswith("project_question.")]  # noqa: E731
        before = len(rows())
        status, body = self.post(svc, "/api/project-question",
                                 {"project_id": "owner/p01", "question": "why did it fail?"})
        self.assertEqual((status, body), (204, b""))
        (ask,) = asked
        self.assertEqual(ask.profile, "colleague-1")
        self.assertEqual(ask.roots, ("/srv/p01",))
        records = json.loads(ask.records)
        self.assertIsNone(records["spend"])
        for name in ("colleague-1", "work-zq5", "corp-zq.invalid"):
            self.assertNotIn(name, ask.records)
        (asked_row, answered_row) = rows()[before:]
        self.assertEqual(asked_row[2], "project_question.asked")
        self.assertEqual(json.loads(asked_row[4])["by"], COLLEAGUE)
        self.assertEqual(json.loads(answered_row[4])["outcome"], "answered")
        status, _, state = self.guest(svc, "GET", "/api/state")
        shown = json.loads(state)
        self.assertEqual(
            sorted(project["project_id"] for entry in shown["entries"]
                   for project in (entry["projects"] if entry["type"] == "quiet_group" else [entry])),
            ["owner/p01"])
        asked.clear()
        before = support.log_rows(self.store)
        status, body = self.post(svc, "/api/project-question",
                                 {"project_id": "owner/p00", "question": "why did it fail?"})
        self.assertEqual((status, body), (409, guest.NOT_YOUR_PROJECT_TEXT.encode() + b"\n"))
        self.assertEqual((support.log_rows(self.store), asked), (before, []))
        thread = json.loads(asked_row[4])["question_id"]
        status, body = self.post(svc, "/api/project-question-delete",
                                 {"project_id": "owner/p01", "thread_id": thread})
        self.assertEqual((status, body), (403, guest.OWNER_ONLY_TEXT.encode() + b"\n"))
        self.assertEqual(support.log_rows(self.store), before)

    def test_a_guests_all_projects_records_hold_only_their_listed_projects_and_no_spend_or_account(self):
        svc, asked = self.question_service(project_question_dispatch=lambda job: job())
        svc._spend_view = {"approximate": False, "days": [
            {"day": "2026-01-01", "session": {}, "project": {}, "project_items": {}}]}
        svc._owner_notices = {
            "owner/p01": (sprints.Notice(1, "2026-11-17T08:00:03+00:00", "heads-up", "p01 is paused"),),
            "owner/p00": (sprints.Notice(2, "2026-11-17T08:00:04+00:00", "heads-up", "p00 note"),)}
        svc._publish()
        svc.ask_project_question(project_question.ALL_PROJECTS, "the owners private whole question?")
        asked.clear()
        status, body = self.post(
            svc, "/api/project-question", {"project_id": project_question.ALL_PROJECTS, "question": "what runs?"})
        self.assertEqual((status, body), (204, b""))
        (ask,) = asked
        self.assertEqual((ask.console, ask.project_id, ask.roots, ask.profile),
                         (True, "*", (), "colleague-1"))
        self.assertEqual(sorted(ask.unlisted), ["/srv/p00", "/srv/p01"])
        records = json.loads(ask.records)
        self.assertEqual(set(records), {"written_at", "view_at", *question_records.CONSOLE_SECTIONS})
        self.assertEqual({e["project_id"] for e in records["notices"]}, {"owner/p01"})
        self.assertEqual({e["text"] for e in records["notices"]}, {"p01 is paused"})
        for name in question_records.CONSOLE_SECTIONS:
            with self.subTest(name):
                self.assertEqual({e["project_id"] for e in records[name]} - {"owner/p01"}, set())
        for absent in ("owner/p00", "p00 note", "spend", "dollars", "colleague-1", "work-zq5", "corp-zq.invalid"):
            self.assertNotIn(absent, ask.records)
        _, _, state = self.guest(svc, "GET", "/api/state")
        shown = json.loads(state)["console_questions"]
        self.assertEqual([q["question"] for t in shown["threads"] for q in t["questions"]], ["what runs?"])
        self.assertNotIn(b"owners private", state)
        status, body = self.post(svc, "/api/project-question", {"project_id": "owner/p00", "question": "why?"})
        self.assertEqual((status, body), (409, guest.NOT_YOUR_PROJECT_TEXT.encode() + b"\n"))
        self.assertTrue(svc._guest_still_allowed(project_question.ALL_PROJECTS, guest.GuestActor(
            COLLEAGUE, TAILNET, svc._guest_epoch)))
        svc.set_sharing(False)
        self.assertFalse(svc._guest_still_allowed(project_question.ALL_PROJECTS, guest.GuestActor(
            COLLEAGUE, TAILNET, svc._guest_epoch)))

    def test_an_all_projects_thread_covering_a_project_no_longer_listed_is_hidden_and_not_continued(self):
        svc, asked = self.question_service(project_question_dispatch=lambda job: job())
        actor = guest.GuestActor(COLLEAGUE, TAILNET, None)
        svc.set_colleague(COLLEAGUE, ("owner/p00", "owner/p01"))
        status, _ = self.post(
            svc, "/api/project-question", {"project_id": project_question.ALL_PROJECTS, "question": "what runs?"})
        self.assertEqual(status, 204)
        thread = svc._project_questions[project_question.ALL_PROJECTS][0].question_id
        _, _, state = self.guest(svc, "GET", "/api/state")
        self.assertEqual(len(json.loads(state)["console_questions"]["threads"]), 1)
        svc.set_colleague(COLLEAGUE, ("owner/p01",))  # access narrows: the answer may hold p00's records
        _, _, state = self.guest(svc, "GET", "/api/state")
        self.assertIsNone(json.loads(state)["console_questions"])
        asked.clear()
        with self.assertRaises(project_question.Refused) as refused:
            svc.ask_project_question(
                project_question.ALL_PROJECTS, "and then?", thread_id=thread, by=actor)
        self.assertEqual(str(refused.exception), project_question.THREAD_UNKNOWN)
        self.assertEqual(asked, [])
        svc.set_colleague(COLLEAGUE, ("owner/p00", "owner/p01"))  # listed again: the thread is theirs again
        _, _, state = self.guest(svc, "GET", "/api/state")
        self.assertEqual(len(json.loads(state)["console_questions"]["threads"]), 1)

    def test_a_guests_all_projects_records_name_the_time_of_their_own_view_not_a_later_owner_only_publish(self):
        now, jobs = [READ_AT], []
        svc, asked = self.question_service(project_question_dispatch=jobs.append, clock=lambda: now[0])
        svc.ask_project_question(project_question.ALL_PROJECTS, "what waits?", by=guest.GuestActor(
            COLLEAGUE, TAILNET, svc._guest_epoch))
        first = datetime.fromtimestamp(svc._guest_view_at, timezone.utc).isoformat(timespec="seconds")
        now[0] = READ_AT + 600
        svc._publish(guests=False, cause="due")  # the owner's view is built again; the guest's cached view stands
        self.assertEqual(svc._view_at, READ_AT + 600)
        jobs.pop()()
        self.assertEqual(json.loads(asked[-1].records)["view_at"], first)
        self.assertNotEqual(first, datetime.fromtimestamp(READ_AT + 600, timezone.utc).isoformat(timespec="seconds"))

    def test_a_held_checks_card_waits_on_the_people_its_checks_are_addressed_to(self):
        def view(*addressed):
            return json.dumps({"inbox": {"open": [{
                "project_id": "owner/p01", "reason": "held_checks", "headline": "2 checks", "waiting_since": "t",
                "answered": False, "checks": [{"to": to} for to in addressed]}]}, "entries": []}).encode()

        def waits(*addressed):
            cards, _ = service._view_cards_and_notices(view(*addressed), {"owner/p01"})
            return cards["owner/p01"][0]["waits_on"]

        self.assertEqual(waits(COLLEAGUE, COLLEAGUE), COLLEAGUE)  # a guest's card holds only their own checks
        self.assertEqual(waits(None), "owner")
        self.assertEqual(waits(COLLEAGUE, None), f"{COLLEAGUE} and owner")

    def question_service(self, **kwargs):
        self.seed()
        self.append([account_add.added("colleague-1", by=COLLEAGUE),
                     signed_in_row("colleague-1", "c1-zq@corp-zq.invalid"),
                     *reading_rows("colleague-1", 0.6, 0.5, 3 * 86400, 7200)])
        profile = self.root / "accounts/profiles" / "colleague-1"
        profile.mkdir(parents=True)
        asked = []

        def asker(ask, cancel):
            asked.append(ask)
            return project_question.Outcome("answered", answer="Answer: it builds.")

        kwargs.setdefault("clock", lambda: READ_AT)
        svc = self.start(
            profile_dirs=[profile], project_asker=asker,
            project_reach=lambda root: project_question.Reach((), None), **kwargs)
        return svc, asked

    def test_a_guests_failed_question_names_no_account_where_the_owners_page_reads_the_reason(self):
        svc, _ = self.question_service(project_question_dispatch=lambda job: job())
        svc._spend_view = {"approximate": False, "days": []}

        def failing(ask, cancel):
            raise RuntimeError("the account colleague-1 refused the sign-in")

        svc._project_asker = failing
        status, _ = self.post(svc, "/api/project-question", {"project_id": "owner/p01", "question": "why?"})
        self.assertEqual(status, 204)
        _, _, guest_state = self.guest(svc, "GET", "/api/state")
        self.assertIn(b'"state_text":"Could not answer"', guest_state)  # the thread is there, with its state and no reason
        self.assertNotIn(b"colleague-1", guest_state)
        self.assertNotIn(b"refused the sign-in", guest_state)
        _, _, owner_state = self.owner(svc, "GET", "/api/state")
        self.assertIn(b"refused the sign-in", owner_state)

    def test_a_guests_session_roots_hold_no_engine_run_directory_where_the_owners_do(self):
        svc, _ = self.question_service(project_question_dispatch=lambda job: job())
        svc._engine = types.SimpleNamespace(root=Path("/srv/engine-runs"))
        svc._engine_states = [types.SimpleNamespace(run="run-1", project="owner/p01")]
        self.assertIn("/srv/engine-runs/run-1", svc._question_roots(None))
        self.assertEqual(svc._question_roots(COLLEAGUE), ("/srv/p01",))

    def test_a_guests_session_names_the_unlisted_checkouts_and_the_owners_names_none(self):
        svc, _ = self.question_service(project_question_dispatch=lambda job: job())
        inner = types.SimpleNamespace(root="/srv/p01/vendor/inner")
        with mock.patch.dict(svc._states, {"owner/inner": inner}):
            self.assertEqual(
                svc._question_unlisted(COLLEAGUE), ("/srv/p00", "/srv/p01/vendor/inner"))
            self.assertEqual(svc._question_unlisted(None), ())
        self.assertEqual(svc._question_unlisted(COLLEAGUE), ("/srv/p00",))

    def test_a_guest_revoked_while_their_question_waits_starts_no_session(self):
        jobs = []
        svc, asked = self.question_service(project_question_dispatch=jobs.append)
        svc.ask_project_question(
            "owner/p01", "why did it fail?", by=guest.GuestActor(COLLEAGUE, TAILNET, svc._guest_epoch))
        (job,) = jobs
        svc.set_sharing(False)  # the owner revokes before the queued session starts
        job()
        self.assertEqual(asked, [])
        answered = [json.loads(row[4]) for row in support.log_rows(self.store)
                    if row[2] == "project_question.answered"]
        self.assertEqual([(one["outcome"], one["reason"]) for one in answered],
                         [("failed", guest.REVOKED_TEXT)])

    def test_a_follow_up_never_crosses_between_the_owners_thread_and_a_guests(self):
        self.seed()
        self.append([account_add.added("colleague-1", by=COLLEAGUE),
                     signed_in_row("colleague-1", "c1-zq@corp-zq.invalid"),
                     signed_in_row("work-zq5", "work-zq5@corp-zq.invalid"),
                     *reading_rows("colleague-1", 0.6, 0.5, 3 * 86400, 7200),
                     *reading_rows("work-zq5", 0.1, 0.1, 3 * 86400, 7200)])
        asked = []

        def asker(ask, cancel):
            asked.append(ask)
            return project_question.Outcome("answered", answer="Answer: it builds.")

        profiles = [self.root / "accounts/profiles" / name for name in ("colleague-1", "work-zq5")]
        for path in profiles:
            path.mkdir(parents=True)
        svc = self.start(
            profile_dirs=profiles, project_asker=asker, clock=lambda: READ_AT,
            project_reach=lambda root: project_question.Reach((), None),
            project_question_dispatch=lambda job: job())
        svc._spend_view = {"approximate": False, "days": []}  # the first spend read has landed
        owners = svc.ask_project_question("owner/p01", "what does it build?")
        status, _ = self.post(svc, "/api/project-question", {"project_id": "owner/p01", "question": "why?"})
        self.assertEqual(status, 204)
        theirs = next(item.question_id for item in svc._project_questions["owner/p01"] if item.by == COLLEAGUE)
        asked.clear()
        before = support.log_rows(self.store)
        status, body = self.post(svc, "/api/project-question", {
            "project_id": "owner/p01", "question": "and then?", "thread_id": owners})
        self.assertEqual((status, body), (409, project_question.THREAD_NOT_YOURS.encode() + b"\n"))
        with self.assertRaises(project_question.Refused) as caught:
            svc.ask_project_question("owner/p01", "and then?", thread_id=theirs)
        self.assertEqual(str(caught.exception), project_question.THREAD_NOT_YOURS)
        self.assertEqual((support.log_rows(self.store), asked), (before, []))
        status, _ = self.post(svc, "/api/project-question", {
            "project_id": "owner/p01", "question": "and then?", "thread_id": theirs})
        self.assertEqual(status, 204)  # a guest still continues their own thread
        (ask,) = asked
        self.assertEqual(ask.roots, ("/srv/p01",))

    def test_a_guests_dig_deeper_records_hold_no_dollars_from_the_transcripts(self):
        self.seed()
        self.append([account_add.added("colleague-1", by=COLLEAGUE),
                     signed_in_row("colleague-1", "c1-zq@corp-zq.invalid")])
        asked = []

        def asker(ask, cancel):
            asked.append(ask)
            return project_question.Outcome("answered", answer="Answer: it builds.")

        profile = self.root / "accounts/profiles" / "colleague-1"
        profile.mkdir(parents=True)
        run = RunDigest((7,), "deliver-standard", "2026-11-17T08:00:00+00:00", "2026-11-17T09:00:00+00:00", 900, {
            "plan": PhaseFigures(1, 2, 3, 120, Tokens(input=40, dollars=0.4))})
        svc = self.start(
            profile_dirs=[profile], project_asker=asker, clock=lambda: READ_AT,
            project_reach=lambda root: project_question.Reach((), None),
            project_question_dispatch=lambda job: job())
        with mock.patch.object(service.transcript_digest, "project_runs", return_value=[run]):
            status, body = self.post(svc, "/api/project-question",
                                     {"project_id": "owner/p01", "question": "why so slow?", "deep": True})
        self.assertEqual((status, body), (204, b""))
        (ask,) = asked
        self.assertTrue(ask.deep)
        transcripts = json.loads(ask.records)["transcripts"]
        self.assertEqual(transcripts["scripts"][0]["tokens"], 40)  # the part is there, without its dollars
        self.assertNotIn("dollars", ask.records)


class GuestProjectViewTest(GuestCase):
    """The guest door serves Home's file at the guest's own project addresses and refuses every other (issue 2894, ADR-console-152, amending ADR-console-147)."""

    def test_a_guest_is_served_home_at_his_own_project_addresses_and_refused_any_other(self):
        self.seed()
        svc = self.start()
        self.state_goal_pair(svc)
        home = service.GUEST_HOME_PAGE.replace(write_guard.TOKEN_SLOT, svc.guest_token.encode())
        for route in ("/projects", "/project/owner%2Fp01", "/project/owner%2fp01", "/project/owner%2Fp01?sprint=s1"):
            with self.subTest(route=route):
                status, headers, body = self.guest(svc, "GET", route)
                self.assertEqual(status, 200)
                self.assertEqual(body, home)
                self.assertIn(service.DOOR_GUEST, body)
                self.assertNotIn(svc.page_token.encode(), body)
                self.assertEqual(headers["Content-Security-Policy"], service.CSP)
        for route in ("/projects", "/project/owner%2Fp01", "/project/owner%2Fp01?sprint=s1"):
            with self.subTest(route=route, method="POST"):
                status, headers, body = self.unchanged(
                    svc, lambda: self.guest(svc, "POST", route, headers=JSON, length=100))
                self.assertEqual(status, 403)
                self.assertEqual(body, guest.OWNER_ONLY_TEXT.encode() + b"\n")
                self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        for route in ("/project/acme%2Fapp", "/project/acme%2Fapp?sprint=s1", "/project/owner/p01", "/project/owner%2Fp01%2Fx",
                      "/project/", "/project/owner%252Fp01"):
            for method in ("GET", "POST"):
                with self.subTest(route=route, method=method):
                    status, headers, body = self.unchanged(
                        svc, lambda: self.guest(svc, method, route, headers=JSON, length=100))
                    self.assertEqual(status, 403)
                    self.assertEqual(body, guest.OWNER_ONLY_TEXT.encode() + b"\n")
                    self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        status, _, body = self.guest(svc, "GET", "/api/state")
        self.assertEqual(status, 200)
        seen = json.loads(body)
        self.assertEqual([row["project_id"] for row in seen["home"]["projects"]["all"]], ["owner/p01"])
        self.assertNotIn("owner/p00", json.dumps(seen["home"]))
        projects = [p for entry in seen["entries"] for p in entry.get("projects", [entry])]
        self.assertEqual({p["project_id"] for p in projects}, {"owner/p01"})
        for one in projects:
            self.assertEqual(set(one), GUEST_PROJECT_KEYS)
            self.assertEqual(len(one["sprints"]), 2)
            for sprint in one["sprints"]:
                self.assertEqual(set(sprint), GUEST_SPRINT_KEYS)
        for route in ("/projects", "/project/acme%2Fapp"):
            with self.subTest(owner=route):
                status, headers, body = self.owner(svc, "GET", route)
                self.assertEqual(status, 200)
                self.assertEqual(body, service.HOME_PAGE.replace(write_guard.TOKEN_SLOT, svc.page_token.encode()))
                self.assertEqual(headers["Content-Security-Policy"], service.CSP)
                self.assertEqual(self.owner(svc, "POST", route, headers=JSON, length=0)[0], 405)

    def state_goal_pair(self, svc):
        """Two sprints of the colleague's project, one with a brief, so the entry holds work in two states."""
        svc.state_goal("owner/p01", "first goal zq1")
        self.brief_with_picture(svc, "owner/p01", "second goal zq2", PIXEL)


class OwnerAwayReadTest(GuestCase):
    """The owner's own login is served the owner's view through the guest socket (issue 2903)."""

    def open_owner_stream(self, svc, login=OWNER_LOGIN):
        connection = support.UnixHTTPConnection(svc.guest_socket)
        self.addCleanup(connection.close)
        connection.putrequest("GET", "/api/stream", skip_host=True)
        connection.putheader("Host", "localhost")
        connection.putheader("X-Forwarded-Host", TAILNET)
        connection.putheader("Tailscale-User-Login", login)
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        return response

    def test_the_owner_login_reads_the_owners_view_through_the_guest_socket(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], OWNER_LOGIN: ["owner/p01"]})
        self.append([(SHARING_OWNER, None, {"login": OWNER_LOGIN})])
        svc = self.start()
        sid = svc.state_goal("owner/p01", "away-goal-zq4")
        body = json.dumps({"sprint_id": sid, "secret": self.secret(sid), "brief": PARTS}).encode()
        self.assertEqual(support.post_page(svc.address, "/api/brief", JSON, body)[0], 200)
        elsewhere = self.brief_with_picture(svc, "owner/p00", "unlisted-goal-zq5", PIXEL)
        self.guest(svc, "GET", "/api/state", logins=(OWNER_LOGIN,))  # its own reading is drawn before the bytes are compared
        status, headers, away = self.guest(svc, "GET", "/api/state", logins=(OWNER_LOGIN,))
        self.assertEqual((status, headers["Content-Type"]), (200, "application/json"))
        self.assertEqual(away, self.owner(svc, "GET", "/api/state")[2])
        seen = json.loads(away)
        key = f"brief/{sid}"
        self.assertEqual(seen["home"]["decisions"]["asked"][sid], key)
        self.assertIn(key, seen["home"]["decisions"]["order"])
        card = next(item for item in seen["inbox"]["open"] if item["key"] == key)
        self.assertNotIn("steer", card)
        self.assertNotIn("waits_on_you", card)
        sprint = next(one for entry in seen["entries"] for project in entry.get("projects", [entry])
                      for one in project["sprints"] if one["sprint_id"] == sid)
        self.assertNotIn("steer", sprint)
        self.assertEqual(home.STATE_WORDS[home.sprint_state(sprint)], "waiting for you")
        self.assertIn("owner/p00", away.decode())  # a project the owner's login is not listed for
        self.assertIn("sharing", seen)
        # the page: Home's file with the away reach and the guest token, never the owner's
        page = service.AWAY_HOME_PAGE.replace(write_guard.TOKEN_SLOT, svc.guest_token.encode())
        self.assertIn(b'content="away"', page)
        for route in ("/", "/projects", "/project/owner%2Fp01", "/project/owner%2Fp00"):
            with self.subTest(route=route):
                status, headers, body = self.guest(svc, "GET", route, logins=(OWNER_LOGIN,))
                self.assertEqual((status, body), (200, page))
                self.assertEqual(headers["Content-Security-Policy"], service.CSP)
                self.assertIn(service.DOOR_OWNER, body)
                self.assertIn(svc.guest_token.encode(), body)
                self.assertNotIn(svc.page_token.encode(), body)
        # the stream: the owner's frames, ended when the owner login is cleared
        response = self.open_owner_stream(svc)
        frame = next_frame(response)
        self.assertEqual(frame, b"event: view\ndata: " + svc.view_bytes + b"\n\n")
        # a picture the owner's view carries, whatever the colleague list says
        headers = {"X-Console-Token": self.guest_token(), "Origin": "https://" + TAILNET}
        self.assertEqual(self.guest(svc, "GET", "/api/picture/" + elsewhere, logins=(OWNER_LOGIN,),
                                    headers=headers)[::2], (200, PIXEL))
        self.assertEqual(self.guest(svc, "GET", "/api/picture/" + "0" * 64, logins=(OWNER_LOGIN,),
                                    headers=headers)[::2], (404, b"this picture is not known\n"))
        # the owner's reads stay the owner's port's
        for route in ("/work", "/spend", "/api/sprint-status", "/api/profile", "/api/excluded"):
            with self.subTest(route=route):
                status, _, body = self.guest(svc, "GET", route, logins=(OWNER_LOGIN,))
                self.assertEqual((status, body), (403, guest.OWNER_ONLY_TEXT.encode() + b"\n"))
        # another case of the login, and a listed colleague, are guests still
        scoped = service.GUEST_HOME_PAGE.replace(write_guard.TOKEN_SLOT, svc.guest_token.encode())
        for login in (OWNER_LOGIN.upper(), COLLEAGUE):
            with self.subTest(login=login):
                self.assertEqual(self.guest(svc, "GET", "/", logins=(login,))[2], scoped)
                status, _, body = self.guest(svc, "GET", "/api/state", logins=(login,))
                self.assertEqual(status, 200)
                theirs = json.loads(body)
                self.assertNotIn("sharing", theirs)
                self.assertNotIn("owner/p00", body.decode())
                self.assertIs(next(item for item in theirs["inbox"]["open"] if item["key"] == key)["steer"], False)
                self.assertEqual(self.guest(svc, "GET", "/api/picture/" + elsewhere, logins=(login,),
                                            headers=headers)[::2], (404, b"this picture is not known\n"))
        # clearing the owner login ends the owner's stream, and the login is then a colleague
        svc.set_owner_login(None)
        self.assertEqual(response.read(), b"")
        self.assertEqual(self.guest(svc, "GET", "/", logins=(OWNER_LOGIN,))[2], scoped)


class RouteTableTest(GuestCase):
    def test_the_table_names_every_route_of_the_service(self):
        self.assertEqual(set(TABLE), service.ROUTES)
        self.assertEqual({route for route, side in TABLE.items() if side == "owner"},
                         service.OWNER_ONLY)
        self.assertEqual({route for route, side in TABLE.items() if side == "guest-home"},
                         service.GUEST_HOMES)
        self.assertEqual({route for route, side in TABLE.items() if side == "guest-write"},
                         service.GUEST_WRITES)
        self.assertEqual({route for route, side in TABLE.items() if side == "guest-account"},
                         service.GUEST_ACCOUNT_WRITES)
        self.assertLessEqual(service.OWNER_AWAY_WRITES, service.PAGE_WRITES)  # the owner's own login's writes (issue 2903)
        self.assertLessEqual(service.MAC_ONLY_WRITES, service.OWNER_ONLY | service.GUEST_ACCOUNT_WRITES)
        self.assertFalse(service.MAC_ONLY_WRITES & service.OWNER_AWAY_WRITES)
        for name, value in vars(service).items():
            if (name.endswith(("_PATH", "_PREFIX")) and isinstance(value, str)
                    and value.startswith("/")):
                with self.subTest(name=name):
                    self.assertIn(value, TABLE)

    def test_no_handler_dispatches_on_an_unregistered_route(self):
        checked, violations = dispatch_violations(
            inspect.getsource(service), vars(service), service.ROUTES)
        self.assertEqual(violations, [])
        self.assertGreaterEqual(checked, 40)
        source = ("class GuestHandler:\n    def do_GET(self):\n        route = self.path\n"
                  "        if route == '/api/new':\n            pass\n"
                  "        elif route == NEW_PATH:\n            pass\n")
        _, found = dispatch_violations(source, {"NEW_PATH": "/api/other"}, service.ROUTES)
        self.assertEqual(len(found), 2)

    def test_every_owner_only_route_is_403_before_its_body_on_the_guest_port(self):
        self.seed()
        svc = self.start()
        for route in sorted(service.OWNER_ONLY):
            for method in ("GET", "POST"):
                with self.subTest(route=route, method=method):
                    status, headers, body = self.unchanged(
                        svc, lambda: self.guest(svc, method, route, headers=JSON, length=100))
                    self.assertEqual(status, 403)
                    self.assertEqual(body, guest.OWNER_ONLY_TEXT.encode() + b"\n")
                    self.assertTrue(headers["Content-Type"].startswith("text/plain"))

    def test_an_unsupported_method_is_refused_like_a_supported_one(self):
        self.seed()
        svc = self.start()
        for route in sorted(service.OWNER_ONLY):
            for method in ("TRACE", "CONNECT", "PROPFIND"):
                with self.subTest(route=route, method=method):
                    status, headers, body = self.unchanged(
                        svc, lambda: self.guest(svc, method, route, headers=JSON, length=100))
                    self.assertEqual(status, 403)
                    self.assertEqual(body, guest.OWNER_ONLY_TEXT.encode() + b"\n")
                    self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        status, _, body = self.guest(svc, "TRACE", "/api/state", logins=(STRANGER,))
        self.assertEqual((status, body), (403, guest.NOT_SHARED_TEXT.encode() + b"\n"))
        status, headers, _ = self.guest(svc, "TRACE", "/api/state")
        self.assertEqual((status, headers["Allow"]), (405, "GET"))
        self.assertEqual(self.guest(svc, "TRACE", "/nowhere")[0], 404)

    def test_the_guest_reads_answer(self):
        self.seed()
        svc = self.start()
        status, headers, body = self.guest(svc, "GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, service.GUEST_HOME_PAGE.replace(
            write_guard.TOKEN_SLOT, svc.guest_token.encode()))
        self.assertIn(service.DOOR_GUEST, body)
        self.assertEqual(service.PAGE.count(service.DOOR_OWNER), 1)
        self.assertEqual(service.GUEST_PAGE.count(service.DOOR_GUEST), 1)
        _, _, owned = self.owner(svc, "GET", "/")
        self.assertIn(service.DOOR_OWNER, owned)
        self.assertNotIn(service.DOOR_GUEST, owned)
        self.assertNotIn(svc.page_token.encode(), body)
        self.assertEqual(headers["Content-Security-Policy"], service.CSP)
        status, headers, body = self.guest(svc, "GET", "/api/state")
        self.assertEqual((status, headers["Content-Type"]), (200, "application/json"))
        self.assertNotIn("sharing", json.loads(body))
        response = self.open_stream(svc)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "text/event-stream; charset=utf-8")
        self.assertTrue(next_frame(response).startswith(b"event: view\ndata: "))
        self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
        status, _, body = self.guest(
            svc, "GET", "/api/picture/" + "0" * 64,
            headers={"X-Console-Token": svc.guest_token})
        self.assertEqual((status, body), (404, b"this picture is not known\n"))
        status, headers, _ = self.guest(svc, "PUT", "/api/state")
        self.assertEqual((status, headers["Allow"]), (405, "GET"))
        self.assertEqual(self.guest(svc, "GET", "/nowhere")[0], 404)


class AdmissionTest(GuestCase):
    def test_an_unadmitted_request_is_refused_in_plain_words(self):
        rows = (
            (False, TAILNET, [COLLEAGUE], guest.SHARING_OFF_TEXT),
            (True, OTHER_HOST, [COLLEAGUE], guest.HOST_TEXT),
            (True, TAILNET + ":443", [COLLEAGUE], guest.HOST_TEXT),
            (True, None, [COLLEAGUE], guest.HOST_TEXT),
            (True, TAILNET, [], guest.NOT_SHARED_TEXT),
            (True, TAILNET, [COLLEAGUE, COLLEAGUE], guest.NOT_SHARED_TEXT),
            (True, TAILNET, [STRANGER], guest.NOT_SHARED_TEXT),
        )
        for seeded, host, logins, text in rows:
            with self.subTest(seeded=seeded, host=host, logins=logins):
                with tempfile.TemporaryDirectory() as tmp:
                    self.store = Path(tmp) / "state/console/events.sqlite3"
                    self.registry = Path(tmp) / "state/fleet/registry.json"
                    if seeded:
                        self.seed()
                    svc = self.start()
                    for route in sorted(service.ROUTES - {service.WHOAMI_PATH}):
                        status, _, body = self.unchanged(
                            svc, lambda: self.guest(
                                svc, "GET", route, forwarded_host=host, logins=logins))
                        self.assertEqual((route, status, body), (route, 403, text.encode() + b"\n"))
                        for marker in (b"owner/p0", b"/srv/p0", COLLEAGUE.encode(),
                                       STRANGER.encode()):
                            self.assertNotIn(marker, body)
                    svc.close()

    def test_the_tailnet_name_is_read_from_one_forwarded_host(self):
        self.seed()
        svc = self.start()
        self.assertEqual(self.guest(svc, "GET", "/api/state")[0], 200)
        rows = (
            {"host": TAILNET},
            {"host": "localhost:80"},
            {"forwarded_host": None},
            {"forwarded_host": [TAILNET, TAILNET]},
            {"forwarded_host": TAILNET + ":443"},
            {"forwarded_host": OTHER_HOST},
        )
        for change in rows:
            with self.subTest(change=change):
                status, _, body = self.unchanged(
                    svc, lambda: self.guest(svc, "GET", "/api/state", **change))
                self.assertEqual((status, body), (403, guest.HOST_TEXT.encode() + b"\n"))
        svc.close()

    def test_whoami_answers_any_request(self):
        svc = self.start()
        status, _, body = self.guest(svc, "GET", "/api/whoami", forwarded_host=OTHER_HOST,
                                     logins=())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {
            "forwarded_for": False, "forwarded_host": OTHER_HOST, "forwarded_hosts": 1,
            "host": "localhost", "hosts": 1, "login_headers": 0, "probe_login_arrived": False})
        svc.close()
        self.seed()
        svc = self.start()
        status, _, body = self.guest(
            svc, "GET", "/api/whoami", logins=[FORGED],
            headers={"X-Console-Probe": FORGED, "X-Forwarded-For": "100.64.0.1"})
        self.assertEqual(status, 200)
        answer = json.loads(body)
        self.assertEqual(
            (answer["login_headers"], answer["forwarded_for"], answer["probe_login_arrived"]),
            (1, True, True))
        self.assertNotIn(FORGED.encode(), body)


class OwnerPortTest(GuestCase):
    def test_the_owner_port_refuses_identity_and_forwarded_headers(self):
        self.seed()
        svc = self.start()
        extra = ({"Tailscale-User-Login": COLLEAGUE}, {"Tailscale-User-Name": "Colleague"},
                 {"X-Forwarded-For": "100.64.0.1"})
        for route in sorted(service.ROUTES):
            for method in ("GET", "POST", "TRACE", "CONNECT", "PROPFIND"):
                for headers in extra:
                    with self.subTest(route=route, method=method, headers=headers):
                        status, _, body = self.unchanged(
                            svc, lambda: self.owner(svc, method, route, headers=headers))
                        self.assertEqual(
                            (status, body), (403, guest.OWNER_PORT_TEXT.encode() + b"\n"))
        status, _, body = self.owner(svc, "GET", service.WORK_PAGE_PATH)
        self.assertEqual(status, 200)
        self.assertEqual(body, service.PAGE.replace(
            write_guard.TOKEN_SLOT, svc.page_token.encode()))
        self.assertEqual(self.owner(svc, "GET", "/api/whoami")[0], 404)

    def test_each_token_is_refused_on_the_other_port(self):
        self.seed()
        svc = self.start()
        picture_id = self.brief_with_picture(svc, "owner/p01", GOAL, PIXEL)
        origin = f"http://127.0.0.1:{svc.address[1]}"
        status, _, body = support.post_page(
            svc.address, "/api/looked",
            {"Origin": origin, "X-Console-Token": self.guest_token(), **JSON}, b"{}")
        self.assertEqual((status, body), (403, b"token refused\n"))
        status, _, body = support.get_page(
            svc.address, "/api/picture/" + picture_id,
            {"X-Console-Token": self.guest_token()})
        self.assertEqual((status, body), (403, b"token refused\n"))
        path = "/api/picture/" + picture_id
        status, _, body = self.guest(svc, "GET", path,
                                     headers={"X-Console-Token": self.owner_token()})
        self.assertEqual((status, body), (403, b"token refused\n"))
        status, _, body = self.guest(svc, "GET", path, headers={
            "X-Console-Token": self.guest_token(), "Origin": "http://" + TAILNET})
        self.assertEqual((status, body), (403, b"origin refused\n"))
        status, headers, body = self.guest(svc, "GET", path, headers={
            "X-Console-Token": self.guest_token(), "Origin": "https://" + TAILNET})
        self.assertEqual((status, body), (200, PIXEL))
        self.assertEqual(headers["Content-Type"], "image/png")


class ScopedReadTest(GuestCase):
    def test_a_guest_reads_only_their_projects(self):
        self.seed()
        support.sign_in(self.store, "work-zq5")
        profile = self.root / "accounts" / "profiles" / "work-zq5"
        profile.mkdir(parents=True)
        reading = Activation("/srv/p00", ("python/agent_tools/console/view.py",), "a" * 40)
        svc = self.start(profile_dirs=[profile], activation_reader=lambda roots: reading,
                         activation_seconds=3600)
        svc.poll_activation()
        svc.poll_sessions()
        p0 = self.brief_with_picture(svc, "owner/p00", "other-goal-zq7", PIXEL)
        status, _, answer = support.post_page(
            svc.address, "/api/owner-notice",
            {"Origin": f"http://127.0.0.1:{svc.address[1]}",
             "X-Console-Token": self.owner_token(), **JSON},
            json.dumps({"project_id": "owner/p00", "text": "other-notice-zq6"}).encode())
        self.assertEqual(status, 204, answer)
        p1 = self.brief_with_picture(svc, "owner/p01", "own-goal-zq8", WIDE)
        self.assertNotEqual(p0, p1)
        status, _, state = self.guest(svc, "GET", "/api/state")
        self.assertEqual(status, 200)
        frame = next_frame(self.open_stream(svc))
        for name, text in (("state", state), ("frame", frame)):
            for marker in ("owner/p00", "/srv/p00", "other-goal-zq7", "other-notice-zq6", p0,
                           "work-zq5", COLLEAGUE, TAILNET, '"sharing"'):
                with self.subTest(read=name, marker=marker):
                    self.assertNotIn(marker.encode(), text)
            for marker in ("own-goal-zq8", p1):
                with self.subTest(read=name, marker=marker):
                    self.assertIn(marker.encode(), text)
        seen = json.loads(state)
        for member in ("activation", "spend", "digest", "registration"):
            self.assertIsNone(seen[member])
        self.assertEqual(seen["capacity"]["profiles"], [])
        mine = json.loads(self.owner(svc, "GET", "/api/state")[2])
        self.assertIsNotNone(mine["activation"])
        self.assertIn(b"work-zq5", json.dumps(mine).encode())
        headers = {"X-Console-Token": self.guest_token(), "Origin": "https://" + TAILNET}
        status, _, body = self.guest(svc, "GET", "/api/picture/" + p1, headers=headers)
        self.assertEqual((status, body), (200, WIDE))
        status, _, body = self.guest(svc, "GET", "/api/picture/" + p0, headers=headers)
        self.assertEqual((status, body), (404, b"this picture is not known\n"))

    def test_every_view_input_of_a_shared_service_is_classified_for_a_guest(self):
        self.seed()
        svc = self.start()
        with svc._ingest:
            inputs = svc._view_inputs()
        kept = guest.scoped(inputs, frozenset({"owner/p01"}))
        self.assertLessEqual(set(inputs), set(kept))
        self.assertEqual(kept["settled"], inputs["settled"])  # a guest's Home holds back a stuck reading while the console is unsettled, as the owner's does
        self.assertEqual(self.guest(svc, "GET", "/api/state")[0], 200)

    def test_a_guest_reads_the_pictures_of_their_projects_goals_and_no_other_projects(self):
        self.seed()
        svc = self.start()
        other = svc.state_goal("owner/p00", "other-goal-zq9", [PIXEL])
        own = svc.state_goal("owner/p01", "own-goal-zqa", [WIDE])
        self.assertNotEqual(other, own)
        ids = {sid: svc._sprints[sid].goal_pictures[0] for sid in (other, own)}
        headers = {"X-Console-Token": self.guest_token(), "Origin": "https://" + TAILNET}
        status, _, body = self.guest(svc, "GET", "/api/picture/" + ids[own], headers=headers)
        self.assertEqual((status, body), (200, WIDE))
        status, _, body = self.guest(svc, "GET", "/api/picture/" + ids[other], headers=headers)
        self.assertEqual((status, body), (404, b"this picture is not known\n"))

    def test_a_guest_reads_the_pictures_of_a_card_they_may_not_answer(self):
        self.seed()
        svc = self.start()
        mine = {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                "X-Console-Token": self.owner_token(), **JSON}
        sid = svc.state_goal("owner/p01", GOAL)
        status, _, answer = support.post_page(svc.address, "/api/brief", JSON, json.dumps(
            {"sprint_id": sid, "secret": self.secret(sid), "brief": PARTS}).encode())
        self.assertEqual(status, 200, answer)
        status, _, answer = support.post_page(svc.address, "/api/approve", mine, json.dumps(
            {"project_id": "owner/p01", "sprint_id": sid, "version": 1}).encode())
        self.assertEqual(status, 204, answer)
        before = svc.store_picture(sid, self.secret(sid), PIXEL)
        after = svc.store_picture(sid, self.secret(sid), WIDE)
        question = {"question": "Does the settings page look right?",
                    "blocks": "the merge of the settings change",
                    "options": ["Approve this version", "Ask for changes"],
                    "recommended": "Approve this version", "pictures": [
                        {"picture": before, "line": "The settings page before", "pair": "before"},
                        {"picture": after, "line": "The settings page now", "pair": "after"}]}
        status, _, answer = support.post_page(svc.address, "/api/ask", JSON, json.dumps(
            {"sprint_id": sid, "secret": self.secret(sid), "round": {"questions": [question]}}
        ).encode())
        self.assertEqual(status, 200, answer)
        # A picture is kept under its bytes' digest: p00's own bytes must differ from the look's.
        elsewhere = self.brief_with_picture(svc, "owner/p00", "other-goal-zq7", PIXEL + b"zq9")
        self.assertNotIn(elsewhere, (before, after))
        status, _, state = self.guest(svc, "GET", "/api/state")
        self.assertEqual(status, 200)
        items = [item for item in json.loads(state)["inbox"]["open"]
                 if any(picture["id"] in (before, after) for picture in item.get("pictures", []))]
        self.assertEqual([item["steer"] for item in items], [False])
        headers = {"X-Console-Token": self.guest_token(), "Origin": "https://" + TAILNET}
        for picture_id, data in ((before, PIXEL), (after, WIDE)):
            with self.subTest(picture=picture_id):
                status, _, body = self.guest(
                    svc, "GET", "/api/picture/" + picture_id, headers=headers)
                self.assertEqual((status, body), (200, data))
        status, _, body = self.guest(svc, "GET", "/api/picture/" + elsewhere, headers=headers)
        self.assertEqual((status, body), (404, b"this picture is not known\n"))

    def labels(self, svc):
        status, _, body = self.guest(svc, "GET", "/api/state")
        self.assertEqual(status, 200)
        seen = json.loads(body)
        return ([row["label"] for row in seen["pool"]["accounts"]],
                {node["sprint_id"]: node["account_label"]
                 for entry in seen["entries"] for node in entry["sprints"]})

    def test_a_guest_sees_the_pool_and_the_account_of_their_running_sprint(self):
        self.seed()
        self.append([
            (GOAL_STATED, "owner/p00", {"sprint_id": "s-p00", "goal": "other-goal-zq7"}),
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p00",
             {"sprint_id": "s-p00", "profile": "work-zq5", "session_name": "m-p00"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "work-zq5", "session_name": "m-p01"}),
            signed_in_row("work-zq5", "work-zq5@corp-zq.invalid"),
            *reading_rows("work-zq5", 0.4, 0.25, 3 * 86400, 7200, account=PROXY_ID)])
        profile = self.root / "accounts/profiles/work-zq5"
        profile.mkdir(parents=True)
        sessions = self.root / "sessions"
        svc = self.start(profile_dirs=[profile], session_dirs=[sessions])
        svc.poll_sessions()
        transcript = sessions.parent / "projects" / "-srv-p01" / "spend-zq.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({
            "type": "assistant", "sessionId": "spend-zq", "cwd": "/srv/p01",
            "timestamp": time.strftime("%Y-%m-%dT10:00:00.000Z", time.gmtime()),
            "message": {"id": "msg_zq", "model": "claude-sonnet-4-6",
                        "usage": {"input_tokens": SPEND_TOKENS}}}) + "\n")
        svc.poll_spend()
        status, _, body = self.guest(svc, "GET", "/api/state")
        mine = json.loads(self.owner(svc, "GET", "/api/state")[2])
        spent = mine["spend"]["days"][-1]["total"]
        self.assertEqual(spent["input"], SPEND_TOKENS)
        self.assertGreater(spent["dollars"], 0)
        self.assertEqual(status, 200)
        seen = json.loads(body)
        self.assertEqual([row["label"] for row in seen["pool"]["accounts"]], ["Account 1"])
        self.assertEqual(seen["pool"]["state"], "fine")
        row = seen["pool"]["accounts"][0]
        theirs = mine["capacity"]["profiles"][0]
        for member in ("state", "week_left", "five_hour_left", "week_reset", "five_hour_reset",
                       "next_reset", "out_until"):
            with self.subTest(member=member):
                self.assertEqual(row[member], theirs[member])
        self.assertEqual((row["week_left"], row["five_hour_left"]), (60, 75))
        self.assertIsNotNone(row["week_reset"])
        self.assertIsNotNone(row["five_hour_reset"])
        self.assertEqual(
            [(node["sprint_id"], node["account_label"])
             for entry in seen["entries"] for node in entry["sprints"]], [("s-p01", "Account 1")])
        for marker in (b"s-p00", b"other-goal-zq7", b"work-zq5", b"corp-zq.invalid", b"org-zq9",
                       b"m-p01", PROXY_ID.encode(), str(SPEND_TOKENS).encode(),
                       str(spent["dollars"]).encode()):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, body)
        self.assertIsNone(seen["spend"])
        self.assertNotIn("pool", mine)
        self.assertFalse([node for entry in mine["entries"] for node in entry["sprints"]
                          if "account_label" in node])

    def test_a_label_survives_another_account_leaving_and_a_restart(self):
        self.seed()
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "c-zq3", "session_name": "m-p01"})])
        folder = self.root / "accounts/profiles"
        a, b, c = (folder / name for name in ("a-zq1", "b-zq2", "c-zq3"))
        for path in (a, b, c):
            path.mkdir(parents=True)
            support.sign_in(self.store, path.name)
        dirs = [a, b, c]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc),
                         (["Account 1", "Account 2", "Account 3"], {"s-p01": "Account 3"}))
        dirs.remove(b)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1", "Account 3"], {"s-p01": "Account 3"}))
        self.assertTrue(self.store.with_name(guest.NUMBERS_FILE).exists())
        svc.close()
        again = self.start(profile_dirs=[a, c])
        again.poll_sessions()
        self.assertEqual(self.labels(again), (["Account 1", "Account 3"], {"s-p01": "Account 3"}))

    def test_a_numbers_file_that_cannot_be_written_still_serves_the_pool(self):
        self.seed()
        path = self.store.with_name(guest.NUMBERS_FILE)
        path.mkdir(parents=True)
        a = self.root / "accounts/profiles/a-zq1"
        a.mkdir(parents=True)
        support.sign_in(self.store, "a-zq1")
        svc = self.start(profile_dirs=[a])
        svc.poll_sessions()
        self.assertEqual(self.labels(svc)[0], ["Account 1"])
        self.assertTrue(path.is_dir())


    def test_numbers_that_could_not_be_written_are_written_once_storage_recovers(self):
        self.seed()
        path = self.store.with_name(guest.NUMBERS_FILE)
        path.mkdir(parents=True)
        a = self.root / "accounts/profiles/a-zq1"
        a.mkdir(parents=True)
        support.sign_in(self.store, "a-zq1")
        now = [time.time()]
        svc = self.start(profile_dirs=[a], clock=lambda: now[0], session_poll_seconds=3600)
        svc.poll_sessions()
        self.assertTrue(path.is_dir())
        path.rmdir()
        svc.poll_sessions()
        now[0] += 3600  # a numbers write that did not land is tried again one poll period on
        svc.poll_due()
        support.wait_drawn(svc)  # the pass that writes the numbers may run on another thread (ADR-console-125)
        self.assertEqual(guest.read_numbers(path), {"a-zq1": 1})

    def test_a_running_sprint_keeps_its_label_when_its_profile_goes_and_its_account_stays(self):
        self.seed()
        address = "shared-zq@corp-zq.invalid"
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", address), signed_in_row("b-zq2", address)])
        a, b = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2"))
        for path in (a, b):
            path.mkdir(parents=True)
        dirs = [a, b]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": "Account 1"}))
        dirs.remove(b)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": "Account 1"}))
        dirs.clear()
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), ([], {"s-p01": None}))

    def test_a_removed_accounts_number_given_to_a_new_account_does_not_label_its_sprint(self):
        self.seed()
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", "h-zq@corp-zq.invalid"),
            signed_in_row("b-zq2", "w-zq@corp-zq.invalid")])
        a, b, c = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2", "c-zq3"))
        for path in (a, b, c):
            path.mkdir(parents=True)
        dirs = [a, b]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc),
                         (["Account 1", "Account 2"], {"s-p01": "Account 2"}))
        dirs[:] = [a, c]
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1", "Account 2"], {"s-p01": None}))

    def test_a_removed_only_profile_recreated_on_another_address_does_not_label_its_sprint(self):
        self.seed()
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", "h-zq@corp-zq.invalid"),
            signed_in_row("b-zq2", "w-zq@corp-zq.invalid")])
        a, b = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2"))
        for path in (a, b):
            path.mkdir(parents=True)
        dirs = [a, b]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1", "Account 2"], {"s-p01": "Account 2"}))
        dirs.remove(b)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": None}))
        svc._fold(svc.log.append([signed_in_row("b-zq2", "other-zq@corp-zq.invalid")]))
        dirs.append(b)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1", "Account 2"], {"s-p01": None}))
        svc.close()
        again = self.start(profile_dirs=[a, b])
        again.poll_sessions()
        self.assertEqual(self.labels(again), (["Account 1", "Account 2"], {"s-p01": None}))

    def removed_manager_then_takeover(self, siblings):
        """Sprint s-p01's manager is on b-zq2, which is removed; a takeover then starts it on a-zq1."""
        self.seed()
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", "h-zq@corp-zq.invalid"),
            signed_in_row("b-zq2", "w-zq@corp-zq.invalid"),
            signed_in_row("c-zq3", "w-zq@corp-zq.invalid")])
        a, b, c = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2", "c-zq3"))
        for path in (a, b, c):
            path.mkdir(parents=True)
        dirs = [a, b, c] if siblings else [a, b]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        dirs.remove(b)
        svc.poll_sessions()
        svc._fold(svc.log.append([
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "a-zq1", "session_name": "m2-p01",
              "takeover": True})]))
        svc.poll_sessions()
        return svc, [a, c] if siblings else [a]

    def test_a_removed_only_profiles_sprint_is_labelled_by_the_profile_a_takeover_moves_it_to(self):
        svc, dirs = self.removed_manager_then_takeover(siblings=False)
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": "Account 1"}))
        svc.close()
        again = self.start(profile_dirs=dirs)
        again.poll_sessions()
        self.assertEqual(self.labels(again), (["Account 1"], {"s-p01": "Account 1"}))

    def test_a_removed_profiles_sprint_with_a_sibling_is_labelled_by_the_profile_a_takeover_moves_it_to(self):
        svc, dirs = self.removed_manager_then_takeover(siblings=True)
        self.assertEqual(self.labels(svc), (["Account 1", "Account 2"], {"s-p01": "Account 1"}))
        svc.close()
        again = self.start(profile_dirs=dirs)
        again.poll_sessions()
        self.assertEqual(self.labels(again),
                         (["Account 1", "Account 2"], {"s-p01": "Account 1"}))

    def test_a_removal_whose_listing_fails_is_not_recorded_and_leaves_the_numbering(self):
        self.seed()
        a, b = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2"))
        for path in (a, b):
            path.mkdir(parents=True)
            support.sign_in(self.store, path.name)

        class Listing:
            failing = False

            def __iter__(self):
                if self.failing:
                    raise PermissionError("profiles")
                return iter([a, b])

        listing = Listing()

        def remover(name):
            listing.failing = True

        svc = self.start(profile_dirs=listing, signin_reader=lambda one: signin.Status(
            "signed_in", None), signer_out=lambda one: None, account_remover=remover)
        svc.poll_sessions()
        numbers = self.store.with_name(guest.NUMBERS_FILE)
        self.assertEqual(guest.read_numbers(numbers), {"a-zq1": 1, "b-zq2": 2})
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(account_remove.RemoveFailed):
                svc.remove_account("b-zq2", "b-zq2")
        self.assertEqual(guest.read_numbers(numbers), {"a-zq1": 1, "b-zq2": 2})
        listing.failing = False
        svc.poll_sessions()
        self.assertEqual(self.labels(svc)[0], ["Account 1", "Account 2"])

    def test_a_removed_profiles_label_ends_when_the_profile_holding_its_account_leaves_it(self):
        self.seed()
        address = "shared-zq@corp-zq.invalid"
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", address), signed_in_row("b-zq2", address)])
        a, b = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2"))
        for path in (a, b):
            path.mkdir(parents=True)
        dirs = [a, b]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        dirs.remove(b)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": "Account 1"}))
        svc._fold(svc.log.append([signed_in_row("a-zq1", "elsewhere-zq@corp-zq.invalid")]))
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": None}))

    def test_a_profiles_directory_that_cannot_be_read_does_not_end_the_numbering(self):
        self.seed()
        a, c = (self.root / "accounts/profiles" / name for name in ("a-zq1", "c-zq3"))
        for path in (a, c):
            path.mkdir(parents=True)
            support.sign_in(self.store, path.name)

        class Listing(list):
            readable = True

            def __iter__(self):
                if not self.readable:
                    raise PermissionError(errno.EACCES, "denied")
                return super().__iter__()

        dirs = Listing([a, c])
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        numbers = self.store.with_name(guest.NUMBERS_FILE)
        self.assertEqual(guest.read_numbers(numbers), {"a-zq1": 1, "c-zq3": 2})
        dirs.readable = False
        svc.poll_sessions()
        self.assertEqual(guest.read_numbers(numbers), {"a-zq1": 1, "c-zq3": 2})
        dirs.readable = True
        svc.poll_sessions()
        self.assertEqual(self.labels(svc)[0], ["Account 1", "Account 2"])

    def unreadable_listing(self, *paths):
        class Listing(list):
            readable = True

            def __iter__(self):
                if not self.readable:
                    raise PermissionError(errno.EACCES, "denied")
                return super().__iter__()

        return Listing(paths)

    def test_a_profiles_directory_that_cannot_be_read_is_named_once_until_it_reads_again(self):
        self.seed()
        a = self.root / "accounts/profiles/a-zq1"
        a.mkdir(parents=True)
        support.sign_in(self.store, "a-zq1")
        dirs = self.unreadable_listing(a)
        svc = self.start(profile_dirs=dirs)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc.poll_sessions()
            dirs.readable = False
            svc.poll_sessions()
            svc.poll_sessions()
            dirs.readable = True
            svc.poll_sessions()
            dirs.readable = False
            svc.poll_sessions()
        self.assertEqual(
            err.getvalue().splitlines(),
            ["console: profiles_unlistable PermissionError: [Errno 13] denied"] * 2)

    def test_a_pin_is_refused_for_a_removed_profile_while_the_directory_cannot_be_read(self):
        self.seed()
        a, c = (self.root / "accounts/profiles" / name for name in ("a-zq1", "c-zq3"))
        for path in (a, c):
            path.mkdir(parents=True)
            support.sign_in(self.store, path.name)
        dirs = self.unreadable_listing(a, c)
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        dirs.remove(c)
        dirs.readable = False
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(pin.Refused):
                svc.set_pin("c-zq3", True)

    def test_numbers_that_cannot_be_written_are_named_once_until_they_are_written(self):
        self.seed()
        path = self.store.with_name(guest.NUMBERS_FILE)
        path.mkdir(parents=True)
        a, c = (self.root / "accounts/profiles" / name for name in ("a-zq1", "c-zq3"))
        for folder in (a, c):
            folder.mkdir(parents=True)
            support.sign_in(self.store, folder.name)
        dirs = [a]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc = self.start(profile_dirs=dirs)
            svc.poll_sessions()
            svc.poll_sessions()
            path.rmdir()
            dirs.append(c)
            svc.poll_sessions()
            self.assertEqual(guest.read_numbers(path), {"a-zq1": 1, "c-zq3": 2})
            path.unlink()
            path.mkdir()
            dirs.remove(c)
            svc.poll_sessions()
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertRegex(line, r"^console: numbers_unwritten \w+Error: ")

    def test_a_running_sprints_label_survives_its_profile_leaving_and_a_restart(self):
        self.seed()
        address = "shared-zq@corp-zq.invalid"
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", address), signed_in_row("b-zq2", address)])
        a, b = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2"))
        for path in (a, b):
            path.mkdir(parents=True)
        dirs = [a, b]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        dirs.remove(b)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": "Account 1"}))
        svc.close()
        again = self.start(profile_dirs=[a])
        again.poll_sessions()
        self.assertEqual(self.labels(again), (["Account 1"], {"s-p01": "Account 1"}))

    def test_a_profile_name_given_to_another_account_does_not_move_a_running_sprints_label(self):
        self.seed()
        address = "shared-zq@corp-zq.invalid"
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", address), signed_in_row("b-zq2", address)])
        a, b = (self.root / "accounts/profiles" / name for name in ("a-zq1", "b-zq2"))
        for path in (a, b):
            path.mkdir(parents=True)
        dirs = [a, b]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        dirs.remove(b)
        svc.poll_sessions()
        svc._fold(svc.log.append([signed_in_row("b-zq2", "other-zq@corp-zq.invalid")]))
        dirs.append(b)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc),
                         (["Account 1", "Account 2"], {"s-p01": "Account 1"}))

    def test_a_profiles_directory_that_cannot_be_listed_is_not_an_empty_one(self):
        accounts = self.root / "accounts"
        with mock.patch.dict(os.environ, {"CLAUDE_ACCOUNTS_DIR": str(accounts)}):
            self.assertEqual(service.default_profile_dirs(), [])
            (accounts / "profiles/a-zq1").mkdir(parents=True)
            self.assertEqual(service.default_profile_dirs(), [accounts / "profiles/a-zq1"])
            with mock.patch("os.scandir", side_effect=PermissionError(errno.EACCES, "denied")):
                with self.assertRaises(OSError):
                    service.default_profile_dirs()

    def test_removing_the_last_profile_ends_its_numbering(self):
        self.seed()
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "a-zq1", "session_name": "m-p01"})])
        a = self.root / "accounts/profiles/a-zq1"
        a.mkdir(parents=True)
        support.sign_in(self.store, "a-zq1")
        dirs = [a]
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), (["Account 1"], {"s-p01": "Account 1"}))
        dirs.clear()
        svc.poll_sessions()
        self.assertEqual(self.labels(svc), ([], {"s-p01": None}))
        self.assertEqual(guest.read_numbers(self.store.with_name(guest.NUMBERS_FILE)), {})


class OwnAccountServiceTest(GuestCase):
    def numbers(self):
        return guest.read_numbers(self.store.with_name(guest.NUMBERS_FILE))

    def pool(self, svc, login):
        status, _, body = self.guest(svc, "GET", "/api/state", logins=(login,))
        self.assertEqual(status, 200)
        return body, json.loads(body)

    def listing(self, *names):
        paths = [self.root / "accounts/profiles" / name for name in names]
        for path in paths:
            path.mkdir(parents=True)
        return paths

    def two_colleagues(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        self.append([
            account_add.added("colleague-1", by=COLLEAGUE),
            signed_in_row("colleague-1", "c1-zq@corp-zq.invalid"),
            signed_in_row("work-zq5", "work-zq5@corp-zq.invalid"),
            *reading_rows("colleague-1", 0.3, 0.2, 3 * 86400, 7200),
            *reading_rows("work-zq5", 0.4, 0.25, 3 * 86400, 7200)])
        return self.listing("colleague-1", "work-zq5")

    def test_two_colleagues_and_the_owner_see_whose_account_it_is(self):
        svc = self.start(profile_dirs=self.two_colleagues())
        svc.poll_sessions()
        numbers = self.numbers()
        mine, other = f"Account {numbers['work-zq5']}", f"Account {numbers['colleague-1']}"
        first, first_view = self.pool(svc, COLLEAGUE)
        second, second_view = self.pool(svc, SECOND)
        labels = [row["label"] for row in first_view["pool"]["accounts"]]
        self.assertEqual(sorted(labels), sorted(["yours", mine]))
        self.assertEqual(labels.index("yours"), numbers["colleague-1"] - 1)
        self.assertEqual([row["label"] for row in second_view["pool"]["accounts"]],
                         [f"Account {n}" for n in sorted(numbers.values())])
        self.assertIn(other, [row["label"] for row in second_view["pool"]["accounts"]])
        self.assertNotIn(b"yours", second)
        for marker in (COLLEAGUE, "colleague-1", "corp-zq.invalid"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker.encode(), second)
        self.assertNotIn(b"colleague-1", first)
        self.assertIsNone(first_view["own_signin"])
        self.assertIsNone(second_view["own_signin"])
        owned = {entry["profile"]: entry["owner"] for entry in json.loads(
            self.owner(svc, "GET", "/api/state")[2])["capacity"]["profiles"]}
        self.assertEqual(owned, {"colleague-1": COLLEAGUE, "work-zq5": None})
        svc.close()
        again = self.start(profile_dirs=[self.root / "accounts/profiles/colleague-1",
                                         self.root / "accounts/profiles/work-zq5"])
        again.poll_sessions()
        owned = {entry["profile"]: entry["owner"] for entry in json.loads(
            self.owner(again, "GET", "/api/state")[2])["capacity"]["profiles"]}
        self.assertEqual(owned, {"colleague-1": COLLEAGUE, "work-zq5": None})
        again._fold(again.log.append([account_add.added("work-zq5", by=SECOND)]))
        again.poll_sessions()
        owned = {entry["profile"]: entry["owner"] for entry in json.loads(
            self.owner(again, "GET", "/api/state")[2])["capacity"]["profiles"]}
        self.assertEqual(owned, {"colleague-1": COLLEAGUE, "work-zq5": SECOND})

    def retired_case(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        address = "shared-zq@corp-zq.invalid"
        self.append([
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "b-zq2", "session_name": "m-p01"}),
            signed_in_row("a-zq1", address), signed_in_row("b-zq2", address),
            account_add.added("a-zq1", by=COLLEAGUE)])
        a, b = self.listing("a-zq1", "b-zq2")
        return [a, b], b

    def test_a_retired_sprint_reads_yours_for_the_colleague_holding_its_account(self):
        dirs, b = self.retired_case()
        svc = self.start(profile_dirs=dirs)
        svc.poll_sessions()
        dirs.remove(b)
        svc.poll_sessions()

        def seen(login):
            _, view = self.pool(svc, login)
            return ([row["label"] for row in view["pool"]["accounts"]],
                    {node["sprint_id"]: node["account_label"]
                     for entry in view["entries"] for node in entry["sprints"]})

        self.assertEqual(seen(COLLEAGUE), (["yours"], {"s-p01": "yours"}))
        self.assertEqual(seen(SECOND), (["Account 1"], {"s-p01": "Account 1"}))

    def test_a_colleagues_running_sprint_reads_yours_on_his_page_only(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})
        self.append([
            account_add.added("colleague-1", by=COLLEAGUE),
            (GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
            (MANAGER_STARTED, "owner/p01",
             {"sprint_id": "s-p01", "profile": "colleague-1", "session_name": "m-p01"}),
            signed_in_row("colleague-1", "c1-zq@corp-zq.invalid"),
            signed_in_row("work-zq5", "work-zq5@corp-zq.invalid")])
        svc = self.start(profile_dirs=self.listing("colleague-1", "work-zq5"))
        svc.poll_sessions()
        number = self.numbers()["colleague-1"]

        def label(login):
            _, view = self.pool(svc, login)
            return [node["account_label"] for entry in view["entries"]
                    for node in entry["sprints"]]

        self.assertEqual(label(COLLEAGUE), ["yours"])
        self.assertEqual(label(SECOND), [f"Account {number}"])


class DoorTest(GuestCase):
    def test_the_guest_door_is_a_socket_in_a_private_folder(self):
        self.seed()
        binds = []
        real = socketserver.TCPServer.server_bind

        def spy(server):
            binds.append(server.address_family)
            return real(server)

        with mock.patch.object(socketserver.TCPServer, "server_bind", spy):
            svc = self.start()
        self.assertEqual(binds, [socket.AF_INET, socket.AF_UNIX])
        self.assertEqual(svc.guest_socket, str(self.guest_socket))
        made = os.lstat(self.guest_socket)
        self.assertTrue(stat.S_ISSOCK(made.st_mode))
        self.assertEqual(made.st_uid, os.geteuid())
        self.assertEqual(stat.S_IMODE(made.st_mode), 0o600)
        folder = os.lstat(self.guest_socket.parent)
        self.assertTrue(stat.S_ISDIR(folder.st_mode))
        self.assertEqual(folder.st_uid, os.geteuid())
        self.assertEqual(stat.S_IMODE(folder.st_mode), 0o700)
        mine = json.loads(self.owner(svc, "GET", "/api/state")[2])
        self.assertEqual(mine["sharing"]["socket"], str(self.guest_socket))
        self.assertNotIn("guest_port", inspect.signature(service.ConsoleService).parameters)
        self.assertFalse(hasattr(service, "DEFAULT_GUEST_PORT"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            console.build_parser().parse_args(["--guest-port", "0"])
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
        svc.close()
        self.assertFalse(os.path.lexists(self.guest_socket))

    def test_a_first_start_makes_the_console_state_folder_private(self):
        root = Path(tempfile.mkdtemp(prefix="cg-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, root, True)
        store = root / "state/console/events.sqlite3"
        sock = store.with_name("guest") / "guest.sock"
        support.write_registry(root / "state/fleet/registry.json", support.entries(2))
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        support.service(self, store, root / "state/fleet/registry.json", guest_socket=sock)
        self.assertEqual(stat.S_IMODE(os.lstat(root / "state/console").st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(sock.parent).st_mode), 0o700)

    def test_an_existing_folder_is_tightened_and_a_stale_socket_replaced(self):
        folder = self.guest_socket.parent
        folder.mkdir(mode=0o755)
        os.chmod(folder, 0o755)
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(self.guest_socket))
        stale.close()
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.guest_socket).st_mode))
        self.seed()
        svc = self.start()
        self.assertEqual(stat.S_IMODE(os.lstat(folder).st_mode), 0o700)
        self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)

    def test_a_folder_or_file_that_is_not_the_door_is_a_start_error(self):
        support.write_registry(self.registry, support.entries(2))

        def symlinked_folder(path):
            real = path.parent.with_name("real")
            real.mkdir(mode=0o700)
            os.symlink(real, path.parent)

        def file_folder(path):
            path.parent.write_text("not a folder")

        def file_socket(path):
            path.parent.mkdir(mode=0o700)
            path.write_text("not a socket")

        for name, make in (("a symlinked folder", symlinked_folder),
                           ("a file for a folder", file_folder),
                           ("a file for the socket", file_socket)):
            with self.subTest(row=name):
                path = support.guest_socket_path(self)
                make(path)
                with self.assertRaises(service.GuestSocketError) as raised:
                    service.ConsoleService(
                        self.store, self.registry, port=0, guest_socket=path,
                        peer_reader=support.OWNER_PEER)
                self.assertEqual(raised.exception.path, str(path))
                if name == "a file for the socket":
                    self.assertEqual(raised.exception.errno, errno.EEXIST)
                    self.assertTrue(path.is_file())

    def test_a_second_console_leaves_the_running_door_alone(self):
        self.seed()
        svc = self.start()
        ino = os.lstat(self.guest_socket).st_ino
        with self.assertRaises(service.GuestSocketError) as raised:
            service.ConsoleService(
                self.root / "second/console/events.sqlite3", self.registry, port=0,
                guest_socket=self.guest_socket, peer_reader=support.OWNER_PEER)
        self.assertEqual(raised.exception.errno, errno.EADDRINUSE)
        self.assertEqual(raised.exception.path, str(self.guest_socket))
        made = os.lstat(self.guest_socket)
        self.assertTrue(stat.S_ISSOCK(made.st_mode))
        self.assertEqual(made.st_ino, ino)
        self.assertIsNone(self.last_request(svc))
        self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)

    def test_a_failure_after_bind_leaves_no_socket_file(self):
        self.seed()
        real = os.chmod

        def chmod(path, mode, *args, **kwargs):
            if os.fspath(path) == str(self.guest_socket):
                raise PermissionError(errno.EPERM, "chmod refused")
            return real(path, mode, *args, **kwargs)

        with mock.patch.object(os, "chmod", chmod), self.assertRaises(service.GuestSocketError):
            self.start()
        self.assertFalse(os.path.lexists(self.guest_socket))

    def test_close_removes_only_the_socket_it_bound(self):
        self.seed()
        svc = self.start()
        other = self.guest_socket.with_name("other.sock")
        replacement = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        replacement.bind(str(other))
        replacement.close()
        os.replace(other, self.guest_socket)
        ino = os.lstat(self.guest_socket).st_ino
        svc.close()
        self.assertEqual(os.lstat(self.guest_socket).st_ino, ino)

    def test_close_removes_its_socket_only_while_holding_the_path_lock(self):
        self.seed()
        svc = self.start()
        lock = os.open(str(self.guest_socket) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        closer = threading.Thread(target=svc.close)
        closer.start()
        closer.join(0.5)
        try:
            self.assertTrue(closer.is_alive())
            self.assertTrue(os.path.lexists(self.guest_socket))
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            closer.join(10)
        self.assertFalse(closer.is_alive())
        self.assertFalse(os.path.lexists(self.guest_socket))

    def test_a_replaced_socket_path_refuses_the_listener_it_no_longer_names(self):
        self.seed()
        svc = self.start()
        alias = self.guest_socket.with_name("alias.sock")
        os.rename(self.guest_socket, alias)
        decoy = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(decoy.close)
        decoy.bind(str(self.guest_socket))
        os.chmod(self.guest_socket, 0o600)
        with contextlib.redirect_stderr(io.StringIO()) as captured:
            with self.assertRaises((http.client.RemoteDisconnected, ConnectionError)):
                self.request(str(alias), "GET", "/api/whoami", "localhost", (COLLEAGUE,), None,
                             None, TAILNET)
        self.assertEqual(captured.getvalue(), "console: guest_refused door_wider\n")
        self.assertIsNone(self.last_request(svc))

    def test_a_second_console_waits_for_the_first_to_listen_before_judging_the_file(self):
        self.seed()
        support.write_registry(self.registry, support.entries(2))
        bound, release = threading.Event(), threading.Event()
        real, calls = service.GuestServer.server_activate, []

        def slow_activate(server):
            calls.append(server)
            if len(calls) == 1:
                bound.set()
                release.wait(10)
            return real(server)

        outcome = {}

        def second():
            try:
                outcome["svc"] = service.ConsoleService(
                    self.root / "second/console/events.sqlite3", self.registry, port=0,
                    guest_socket=self.guest_socket, peer_reader=support.OWNER_PEER)
            except OSError as error:
                outcome["error"] = error

        def first():
            outcome["first"] = service.ConsoleService(
                self.store, self.registry, port=0, guest_socket=self.guest_socket,
                peer_reader=support.OWNER_PEER, status_reader=lambda: self.status)

        with mock.patch.object(service.GuestServer, "server_activate", slow_activate):
            opener = threading.Thread(target=first)
            opener.start()
            self.assertTrue(bound.wait(10))
            ino = os.lstat(self.guest_socket).st_ino
            rival = threading.Thread(target=second)
            rival.start()
            rival.join(0.5)
            release.set()
            opener.join(10)
            rival.join(10)
        self.addCleanup(outcome["first"].close)
        outcome["first"].start()
        outcome["first"].poll_serve()
        self.assertIsInstance(outcome.get("error"), service.GuestSocketError)
        self.assertEqual(outcome["error"].errno, errno.EADDRINUSE)
        self.assertEqual(os.lstat(self.guest_socket).st_ino, ino)
        self.assertEqual(self.guest(outcome["first"], "GET", "/api/whoami")[0], 200)

    def test_an_acl_grant_on_the_folder_or_the_socket_is_not_a_private_door(self):
        self.seed()
        granted, broken = set(), []

        def reader(path):
            if broken:
                raise OSError(errno.EACCES, "unreadable")
            return path in granted

        svc = self.start(guest_acl_reader=reader)
        self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            for target in (self.guest_socket.parent, self.guest_socket):
                granted.add(str(target))
                self.assertEqual(self.silent(svc), b"")
                granted.clear()
                self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
            broken.append(True)
            self.assertEqual(self.silent(svc), b"")
        self.assertEqual(captured.getvalue().splitlines(), ["console: guest_refused door_wider"] * 3)

    def test_a_folder_that_grants_by_acl_is_a_start_error(self):
        support.write_registry(self.registry, support.entries(2))
        with self.assertRaises(service.GuestSocketError) as raised:
            service.ConsoleService(
                self.store, self.registry, port=0, guest_socket=self.guest_socket,
                peer_reader=support.OWNER_PEER, guest_acl_reader=lambda path: True)
        self.assertEqual(raised.exception.errno, errno.EPERM)
        self.assertFalse(os.path.lexists(self.guest_socket))

    def test_a_relative_socket_path_touches_nothing(self):
        support.write_registry(self.registry, support.entries(2))
        work = self.root / "cwd"
        work.mkdir(mode=0o755)
        os.chmod(work, 0o755)
        before = os.getcwd()
        os.chdir(work)
        self.addCleanup(os.chdir, before)
        for relative in (Path("guest.sock"), Path("sub/guest.sock")):
            with self.subTest(path=str(relative)):
                with self.assertRaises(service.GuestSocketError) as raised:
                    service.ConsoleService(
                        self.store, self.registry, port=0, guest_socket=relative,
                        peer_reader=support.OWNER_PEER)
                self.assertEqual(raised.exception.errno, errno.EINVAL)
                self.assertEqual(raised.exception.path, str(relative))
                self.assertEqual(stat.S_IMODE(os.lstat(work).st_mode), 0o755)
                self.assertEqual(os.listdir(work), [])
        self.assertFalse(self.store.parent.exists())

    def test_without_a_guest_socket_there_is_no_door(self):
        support.write_registry(self.registry, support.entries(2))
        svc = support.service(self, self.store, self.registry)
        self.assertIsNone(svc.guest_socket)
        self.assertIsNone(svc.guest_token)
        self.assertFalse((self.store.parent / "guest-token").exists())
        self.assertIsNone(json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["socket"])

    def test_the_console_takes_a_guest_socket(self):
        parser = console.build_parser()
        self.assertIsNone(parser.parse_args([]).guest_socket)
        self.assertEqual(parser.parse_args(["--guest-socket", "/tmp/x/g.sock"]).guest_socket,
                         Path("/tmp/x/g.sock"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            parser.parse_args(["--guest-socket", "g.sock"])
        self.assertEqual(raised.exception.code, 2)
        path = support.guest_socket_path(self)
        path.parent.parent.mkdir(exist_ok=True)
        path.parent.write_text("not a folder")
        captured = io.StringIO()
        with mock.patch.object(service, "default_store", return_value=self.store), \
                mock.patch.object(service, "default_registry", return_value=self.registry), \
                contextlib.redirect_stderr(captured):
            code = console.main(["--port", "0", "--guest-socket", str(path)])
        self.assertEqual(code, 1)
        lines = captured.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("console: cannot listen on unix:"))
        self.assertIn(str(path), lines[0])


class GuestPeerTest(GuestCase):
    """Every guest connection is judged by its peer's uid before a byte is read (ADR-console-077)."""

    def refused(self, reader, code, counted=True):
        self.seed()
        calls = []

        def recording(sock):
            calls.append(sock)
            return reader(sock)

        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            svc = self.start(guest_peer_reader=None if reader is None else recording)
            rows = support.log_rows(self.store)
            self.assertIsNone(self.last_request(svc))
            self.assertEqual(self.silent(svc), b"")
        self.assertEqual(captured.getvalue().splitlines(), [f"console: guest_refused {code}"])
        if counted:
            self.assertEqual(len(calls), 1)
        self.assertEqual(support.log_rows(self.store), rows)
        self.assertIsNone(self.last_request(svc))

    def test_a_peer_neither_root_nor_the_owner_is_refused_before_a_byte_is_read(self):
        self.refused(lambda sock: os.geteuid() + 1, "not_permitted")

    def test_an_unreadable_peer_is_refused(self):
        def boom(sock):
            raise RuntimeError("boom")

        rows = ((lambda sock: None, True), (boom, True), (None, False))
        for index, (reader, counted) in enumerate(rows):
            with self.subTest(row=index):
                self.setUp()
                self.refused(reader, "unreadable", counted)

    def test_root_and_the_owner_are_admitted(self):
        self.seed()
        chosen = [lambda sock: 0]
        svc = self.start(guest_peer_reader=lambda sock: chosen[0](sock))
        for reader in (lambda sock: 0, lambda sock: os.geteuid()):
            chosen[0] = reader
            self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"),
                         "no Unix peer reader on this platform")
    def test_the_real_reader_admits_this_process(self):
        self.seed()
        svc = self.start()
        self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
        self.assertIs(
            inspect.signature(service.ConsoleService).parameters["guest_peer_reader"].default,
            peer.unix_reader_for(sys.platform))


class GuestDoorModeTest(GuestCase):
    def test_a_wider_folder_or_socket_refuses_every_guest_connection(self):
        self.seed()
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            svc = self.start()
            rows = support.log_rows(self.store)
            folder = self.guest_socket.parent
            self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
            refusals = 0
            for target, wide in ((folder, 0o750), (self.guest_socket, 0o660),
                                 (self.guest_socket, 0o700)):
                os.chmod(target, wide)
                self.assertEqual(self.silent(svc), b"")
                refusals += 1
                self.assertEqual(captured.getvalue().splitlines(),
                                 ["console: guest_refused door_wider"] * refusals)
                if target == folder:
                    os.chmod(folder, 0o700)
                    self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
            os.chmod(self.guest_socket, 0o600)
            self.assertEqual(self.guest(svc, "GET", "/api/whoami")[0], 200)
        self.assertEqual(support.log_rows(self.store), rows)


class AccessWriteTest(GuestCase):
    """The owner's three page writes that keep the guest access list (#1237)."""

    def write(self, svc, route, body, headers=None):
        headers = {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                   "X-Console-Token": self.owner_token(), **JSON} if headers is None else headers
        return support.post_page(svc.address, route, headers, json.dumps(body).encode())

    def kinds(self):
        return [(kind, json.loads(payload))
                for _, _, kind, _, payload in support.log_rows(self.store)
                if kind.startswith("sharing.")]

    def guest_state(self, svc):
        return self.guest(svc, "GET", "/api/state")

    def test_add_replace_and_remove_a_colleague_then_their_next_request(self):
        svc = self.start()
        status, _, body = self.write(svc, "/api/share-tailnet", {"shared": True})
        self.assertEqual((status, body), (204, b""))
        status, _, body = self.guest_state(svc)
        self.assertEqual((status, body), (403, guest.NOT_SHARED_TEXT.encode() + b"\n"))
        status, _, body = self.write(
            svc, "/api/share-colleague", {"login": COLLEAGUE, "projects": ["owner/p01"]})
        self.assertEqual((status, body), (204, b""))
        status, _, state = self.guest_state(svc)
        self.assertEqual(status, 200)
        self.assertIn(b"owner/p01", state)
        self.assertNotIn(b"owner/p00", state)
        mine = json.loads(self.owner(svc, "GET", "/api/state")[2])
        self.assertEqual(mine["sharing"], {
            "shared": True, "tailnet": TAILNET, "colleagues": [{"login": COLLEAGUE, "projects": ["owner/p01"]}],
            "owner": None, "state": "unchecked", "socket": str(self.guest_socket), "last_request": {
                "admitted": True, "forwarded_for": False, "forwarded_host": TAILNET,
                "forwarded_host_form": "exact", "forwarded_hosts": 1, "host": "localhost",
                "host_local": True, "hosts": 1, "login_headers": 1, "login_valid": True,
                "probe": False, "probe_login_arrived": False, "reason": None,
                "client": "unknown"}, "other_device_seen": False})
        status, _, body = self.write(
            svc, "/api/share-colleague", {"login": COLLEAGUE, "projects": ["owner/p00"]})
        self.assertEqual((status, body), (204, b""))
        status, _, state = self.guest_state(svc)
        self.assertEqual(status, 200)
        self.assertIn(b"owner/p00", state)
        self.assertNotIn(b"owner/p01", state)
        status, _, body = self.write(svc, "/api/share-remove", {"login": COLLEAGUE})
        self.assertEqual((status, body), (204, b""))
        status, _, body = self.guest_state(svc)
        self.assertEqual((status, body), (403, guest.NOT_SHARED_TEXT.encode() + b"\n"))
        self.assertEqual(self.kinds(), [
            ("sharing.tailnet", {"shared": True}),
            ("sharing.colleague", {"login": COLLEAGUE, "projects": ["owner/p01"]}),
            ("sharing.colleague", {"login": COLLEAGUE, "projects": ["owner/p00"]}),
            ("sharing.removed", {"login": COLLEAGUE})])

    def test_a_revocation_refuses_the_colleague_at_once_while_the_rebuild_has_not_run(self):
        """The rebuild runs after the write answers (ADR-console-125); admission must not wait for it (#2537)."""
        rows = (("removed", lambda svc: svc.remove_colleague(COLLEAGUE), guest.NOT_SHARED_TEXT),
                ("sharing off", lambda svc: svc.set_sharing(False), guest.SHARING_OFF_TEXT),
                ("narrowed", lambda svc: svc.set_colleague(COLLEAGUE, ("owner/p00",)), guest.NOT_SHARED_TEXT))
        for name, action, text in rows:
            with self.subTest(change=name), tempfile.TemporaryDirectory() as tmp:
                self.store = Path(tmp) / "state/console/events.sqlite3"
                self.registry = Path(tmp) / "state/fleet/registry.json"
                self.seed()
                svc = self.start(state_wait=0.05)  # a narrowed read waits for a pass that never runs: a short bound
                self.assertEqual(self.guest_state(svc)[0], 200)
                before = svc.guest_snapshot.revoked
                svc._rebuild_dispatch = lambda job: None  # the pass is handed out and has not run
                action(svc)
                status, _, body = self.guest_state(svc)
                self.assertEqual((status, body), (403, text.encode() + b"\n"))
                self.assertEqual(svc.guest_snapshot.revoked, before + (name == "sharing off"))
                svc.close()  # the next row listens on the same socket

    def test_a_state_read_refused_at_admission_after_a_revocation_asks_for_no_pass(self):
        """A read not yet admitted when the name is revoked is refused before it waits for any pass (#2553); one admitted keeps its policy (ReadNameTest)."""
        self.seed()
        svc = self.start(standing_reader=False, rebuild_dispatch=lambda job: job())
        self.assertEqual(self.guest_state(svc)[0], 200)  # the read asks for the pass the start's name read marked
        svc.set_sharing(False)
        with mock.patch.object(svc, "need_view", side_effect=AssertionError("a refused read asked for a pass")):
            status, _, body = self.guest_state(svc)
        self.assertEqual((status, body), (403, guest.SHARING_OFF_TEXT.encode() + b"\n"))

    def test_with_no_reader_a_guest_state_read_and_a_guest_stream_ask_for_the_pass_a_write_needs(self):
        self.seed()
        svc = self.start(standing_reader=False, rebuild_dispatch=lambda job: job())
        svc.state_goal("owner/p01", "own-goal-zq8")
        self.assertLess(svc._drawn, svc._marked)  # nobody is connected and nobody asked: no pass ran
        status, _, body = self.guest_state(svc)
        self.assertEqual(status, 200)
        self.assertIn(b"own-goal-zq8", body)
        self.assertEqual(svc._drawn, svc._marked)
        svc.state_goal("owner/p01", "second-goal-zq9")
        self.assertLess(svc._drawn, svc._marked)
        response = self.open_stream(svc)
        self.assertIn(b"second-goal-zq9", next_frame(response))  # the first frame is drawn from every stored change
        self.assertEqual(svc._drawn, svc._marked)

    def test_a_guest_state_read_whose_pass_does_not_come_answers_at_its_bound_and_says_so(self):
        self.seed()
        held = []
        svc = self.start(standing_reader=False, rebuild_dispatch=lambda job: job(), state_wait=0.05)
        self.assertEqual(self.guest_state(svc)[0], 200)
        svc._rebuild_dispatch = held.append  # from here a pass is handed out and never runs
        svc.state_goal("owner/p01", "own-goal-zq8")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            status, _, body = self.guest_state(svc)  # the pass is handed out and never runs
        self.assertEqual(status, 200)
        self.assertNotIn(b"own-goal-zq8", body)
        self.assertEqual(len(held), 1)
        self.assertIn("console: view_wait_expired 0.05", errors.getvalue())

    def test_a_stream_waits_for_the_view_a_narrowed_snapshot_has_not_drawn_yet(self):
        """A write that keeps the colleague admitted narrows the snapshot to no view until the pass draws it; the stream waits (#2537)."""
        access = guest.Access(True, {COLLEAGUE: frozenset({"owner/p01"})})
        admitted = guest.Snapshot(guest.Policy(access, "name-zq"), {COLLEAGUE: b"first"}, {}, 0)
        narrowed = guest.Snapshot(guest.Policy(access, "name-zq"), {}, {}, 0)
        drawn = guest.Snapshot(guest.Policy(access, "name-zq"), {COLLEAGUE: b"second"}, {}, 0)
        changes = iter([(1, narrowed), (2, drawn)])
        console = types.SimpleNamespace(wait_for_guest_change=lambda seen, remaining: next(changes))
        handler = types.SimpleNamespace(server=types.SimpleNamespace(console=console))
        wait = service.GuestHandler._readmitting(
            handler, admitted, COLLEAGUE, ["localhost"], ["name-zq"], [COLLEAGUE])
        self.assertEqual(wait(0), (2, b"second"))

    def test_a_pass_planned_before_a_revocation_does_not_reopen_the_door_when_it_publishes(self):
        self.seed()
        svc = self.start(rebuild_dispatch=None, rebuild_interval=0)
        support.wait_drawn(svc, 5)
        self.assertEqual(self.guest_state(svc)[0], 200)
        entered, release = queue.Queue(), queue.Queue()
        real_derive = service.derive_view
        calls = []

        def seam(**kwargs):
            calls.append(None)
            if len(calls) in (1, 3):  # the owner's view of each pass; the first pass also derives the colleague's
                entered.put(None)
                release.get(timeout=5)
            return real_derive(**kwargs)

        with mock.patch.object(service, "derive_view", seam):
            svc.set_sharing(True)  # a write: one pass is planned under the colleague's access
            entered.get(timeout=5)
            svc.remove_colleague(COLLEAGUE)  # the revocation lands while that pass derives
            release.put(None)
            entered.get(timeout=5)  # the first pass has published; the second derives
            status, _, body = self.guest_state(svc)
            self.assertEqual((status, body), (403, guest.NOT_SHARED_TEXT.encode() + b"\n"))
            release.put(None)
            support.wait_drawn(svc, 5)
        self.assertEqual(self.guest_state(svc)[0], 403)

    def test_an_open_guest_stream_is_readmitted_on_every_change(self):
        rows = (("removed", lambda svc: svc.remove_colleague(COLLEAGUE)),
                ("sharing off", lambda svc: svc.set_sharing(False)))
        for name, action in rows:
            with self.subTest(change=name), tempfile.TemporaryDirectory() as tmp:
                self.store = Path(tmp) / "state/console/events.sqlite3"
                self.registry = Path(tmp) / "state/fleet/registry.json"
                self.seed()
                svc = self.start()
                response = self.open_stream(svc)
                self.assertTrue(next_frame(response).startswith(b"event: view\ndata: "))
                action(svc)
                lines = []
                while True:
                    line = response.readline()
                    if line == b"":
                        break
                    lines.append(line)
                self.assertEqual([line for line in lines if line.startswith(b"event: view")], [])
                svc.close()
        self.store = self.root / "state/console/events.sqlite3"
        self.registry = self.root / "state/fleet/registry.json"
        self.seed()
        svc = self.start()
        response = self.open_stream(svc)
        self.assertTrue(next_frame(response).startswith(b"event: view\ndata: "))
        svc.set_colleague(COLLEAGUE, ("owner/p00",))
        frame = next_frame(response)
        self.assertIn(b"owner/p00", frame)
        self.assertNotIn(b"owner/p01", frame)
        svc.set_colleague(COLLEAGUE, ("owner/p01",))
        frame = next_frame(response)
        self.assertIn(b"owner/p01", frame)
        self.assertNotIn(b"owner/p00", frame)

    def test_bad_bodies_and_refusals_append_nothing(self):
        self.seed()
        svc = self.start()
        rows = (
            ("/api/share-tailnet", {"tailnet": TAILNET}, 400, "bad sharing"),
            ("/api/share-tailnet", {"tailnet": None}, 400, "bad sharing"),
            ("/api/share-tailnet", {"shared": True, "tailnet": TAILNET}, 400, "bad sharing"),
            ("/api/share-tailnet", {"shared": "on"}, 400, "bad sharing"),
            ("/api/share-colleague", {"login": "no-at-sign", "projects": ["owner/p01"]},
             400, "bad colleague"),
            ("/api/share-colleague", {"login": COLLEAGUE, "projects": ["owner/p99"]},
             409, "that project is not registered"),
            ("/api/share-remove", {"login": STRANGER}, 409, "that colleague is not listed"),
            ("/api/share-remove", {}, 400, "bad removal"))
        for route, body, status, text in rows:
            with self.subTest(route=route, body=body):
                got = self.unchanged(svc, lambda: self.write(svc, route, body))
                self.assertEqual((got[0], got[2]), (status, text.encode() + b"\n"))
        valid = {"/api/share-tailnet": {"shared": True},
                 "/api/share-colleague": {"login": COLLEAGUE, "projects": ["owner/p01"]},
                 "/api/share-remove": {"login": COLLEAGUE}}
        origin = {"Origin": f"http://127.0.0.1:{svc.address[1]}", **JSON}
        for route, body in valid.items():
            for label, headers in (
                    ("no token", origin),
                    ("guest token", {**origin, "X-Console-Token": self.guest_token()})):
                with self.subTest(route=route, token=label):
                    got = self.unchanged(svc, lambda: self.write(svc, route, body, headers))
                    self.assertEqual((got[0], got[2]), (403, b"token refused\n"))

    def test_the_switch_turns_sharing_on_and_off_without_a_name(self):
        self.seed()
        svc = self.start()
        self.assertEqual(self.guest_state(svc)[0], 200)
        status, _, body = self.write(svc, "/api/share-tailnet", {"shared": False})
        self.assertEqual((status, body), (204, b""))
        status, _, body = self.guest_state(svc)
        self.assertEqual((status, body), (403, guest.SHARING_OFF_TEXT.encode() + b"\n"))
        sharing = json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]
        self.assertIs(sharing["shared"], False)
        self.assertEqual(sharing["state"], "off")
        self.assertEqual(sharing["tailnet"], TAILNET)
        self.assertEqual(sharing["colleagues"], [{"login": COLLEAGUE, "projects": ["owner/p01"]}])
        status, _, body = self.write(svc, "/api/share-tailnet", {"shared": True})
        self.assertEqual((status, body), (204, b""))
        self.assertEqual(self.guest_state(svc)[0], 200)
        self.assertEqual([payload for kind, payload in self.kinds() if kind == "sharing.tailnet"],
                         [{"shared": True}, {"shared": False}, {"shared": True}])


class OwnerLoginServiceTest(GuestCase):
    """The owner's own login at the guest door is set by one owner-port page write (issue 2903)."""

    def write(self, svc, body):
        headers = {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                   "X-Console-Token": self.owner_token(), **JSON}
        return support.post_page(svc.address, "/api/share-owner", headers, json.dumps(body).encode())

    def owners(self):
        return [json.loads(payload) for _, _, kind, _, payload in support.log_rows(self.store)
                if kind == "sharing.owner"]

    def shown(self, svc):
        return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["owner"]

    def test_the_owner_login_is_set_on_the_owners_port_and_refused_through_the_guest_socket(self):
        self.seed()
        svc = self.start()
        self.assertIsNone(self.shown(svc))
        status, _, body = self.write(svc, {"login": OWNER_LOGIN})
        self.assertEqual((status, body), (204, b""))
        self.assertEqual(self.owners(), [{"login": OWNER_LOGIN}])
        self.assertEqual(self.shown(svc), OWNER_LOGIN)
        self.assertEqual(self.write(svc, {"login": OWNER_LOGIN.upper()})[0], 204)
        self.assertEqual(self.owners(), [{"login": OWNER_LOGIN}] * 2)
        for body in ({"login": 3}, {"login": "no-at-sign"}, {}, {"login": None, "x": 1}, []):
            with self.subTest(body=body):
                got = self.unchanged(svc, lambda: self.write(svc, body))
                self.assertEqual((got[0], got[2]), (400, b"bad owner\n"))
        origin = "https://" + TAILNET
        headers = {"Origin": origin, "X-Console-Token": self.guest_token(), **JSON}
        for logins, text in (((COLLEAGUE,), guest.OWNER_ONLY_TEXT), ((OWNER_LOGIN,), guest.MAC_ONLY_TEXT)):
            with self.subTest(logins=logins):
                got = self.unchanged(svc, lambda: self.guest(
                    svc, "POST", "/api/share-owner", logins=logins, headers=headers, length=100))
                self.assertEqual((got[0], got[2]), (403, text.encode() + b"\n"))
        self.assertEqual(len(self.owners()), 2)
        status, _, body = self.write(svc, {"login": None})
        self.assertEqual((status, body), (204, b""))
        self.assertEqual(self.owners()[-1], {"login": None})
        self.assertIsNone(self.shown(svc))


class ReadingServiceTest(GuestCase):
    """The owner's `sharing.last_request`: the last guest-port request's reading (#1237)."""

    def reading(self, svc):
        return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["last_request"]

    def test_the_owner_state_keeps_the_last_guest_request(self):
        self.seed()
        svc = self.start()
        rows = support.log_rows(self.store)
        self.assertIsNone(self.reading(svc))
        status, _, body = self.guest(svc, "GET", "/api/state", logins=[STRANGER],
                                     headers={"X-Forwarded-For": "100.64.0.1"})
        self.assertEqual((status, body), (403, guest.NOT_SHARED_TEXT.encode() + b"\n"))
        self.assertEqual(self.reading(svc), {
            "admitted": False, "forwarded_for": True, "forwarded_host": TAILNET,
            "forwarded_host_form": "exact", "forwarded_hosts": 1, "host": "localhost",
            "host_local": True, "hosts": 1, "login_headers": 1, "login_valid": True,
            "probe": False, "probe_login_arrived": False, "reason": "not_shared",
            "client": "other_device"})
        self.assertNotIn(STRANGER.encode(), svc.view_bytes.lower())
        status, _, _ = self.guest(svc, "GET", "/api/whoami", headers={"X-Console-Probe": FORGED})
        self.assertEqual(status, 200)
        got = self.reading(svc)
        self.assertTrue(got["admitted"] and got["probe"])
        self.assertIsNone(got["reason"])
        self.assertFalse(got["probe_login_arrived"])
        status, _, body = self.guest(svc, "GET", "/", forwarded_host=TAILNET + ":443")
        self.assertEqual((status, body), (403, guest.HOST_TEXT.encode() + b"\n"))
        got = self.reading(svc)
        self.assertEqual((got["forwarded_host_form"], got["reason"], got["forwarded_host"]),
                         ("with_port", "host", TAILNET + ":443"))
        version = svc.version
        self.guest(svc, "GET", "/", forwarded_host=TAILNET + ":443")
        self.assertEqual(svc.version, version)
        body = self.guest(svc, "GET", "/api/state")[2]
        frame = next_frame(self.open_stream(svc))
        for seen in (body, frame):
            for member in (b"last_request", b"forwarded_host_form", b'"sharing"'):
                self.assertNotIn(member, seen)
        self.assertEqual(support.log_rows(self.store), rows)

    def test_the_reading_tells_this_host_from_another_device(self):
        self.seed()
        svc = self.start()
        rows = support.log_rows(self.store)
        table = [
            ({"X-Forwarded-For": SELF_V4}, "this_host"),
            ({"X-Forwarded-For": "FD7A:115C:A1E0::A"}, "this_host"),
            ({"X-Forwarded-For": OTHER_DEVICE_ADDRESS}, "other_device"),
            ({}, "unknown"),
            ({"X-Forwarded-For": [SELF_V4, OTHER_DEVICE_ADDRESS]}, "unknown"),
            ({"X-Forwarded-For": "100.64.0.20, 100.64.0.10"}, "unknown"),
            ({"X-Forwarded-For": "not-an-address"}, "unknown"),
            ({"X-Forwarded-For": "fd7a:115c:a1e0::a%eth0"}, "unknown"),
        ]
        for headers, expected in table:
            with self.subTest(headers=headers):
                self.guest(svc, "GET", "/api/whoami", headers=headers)
                self.assertEqual(self.reading(svc)["client"], expected)
                owner = svc.view_bytes.lower()
                for value in (SELF_V4, SELF_V6, OTHER_DEVICE_ADDRESS, "100.64.0", "fd7a:", "%eth0"):
                    self.assertNotIn(value.encode(), owner)
        self.assertEqual(support.log_rows(self.store), rows)

    def test_the_owner_view_never_shows_an_address_sent_as_a_host(self):
        self.seed()
        svc = self.start()
        for value in (OTHER_DEVICE_ADDRESS + ":443", OTHER_DEVICE_ADDRESS, SELF_V4 + ":443",
                      OTHER_DEVICE_ADDRESS + ".", OTHER_DEVICE_ADDRESS + ".:443", "1684300805."):
            with self.subTest(value=value):
                self.guest(svc, "GET", "/api/whoami", host=value, forwarded_host=value,
                           headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
                last = self.reading(svc)
                self.assertEqual((last["host"], last["forwarded_host"]), (None, None))
                owner = svc.view_bytes.lower()
                for part in (b"100.64.0", b"fd7a:"):
                    self.assertNotIn(part, owner)

    def test_the_owner_view_never_shows_a_host_name_built_on_an_address(self):
        self.seed()
        svc = self.start()
        for value in ("100-64-0-20.example.invalid", "100.64.0.20.example.invalid",
                      "app-64400014.example.invalid", "magic-c0a80101.nip.io",
                      "100-064-000-020.example.invalid", "app.1681915924.example.invalid",
                      "fd7a-115c-a1e0-0-0-0-0-a.example.invalid",
                      "ip-100-64-0-20.sslip.invalid", "fd7a-115c-a1e0--a.example.invalid",
                      "fd7a-115c-a1e0-0000-0000-0000-0000-000a.example.invalid",
                      "100-64-0-10.example.invalid"):
            with self.subTest(value=value):
                self.guest(svc, "GET", "/api/whoami", host=value, forwarded_host=value,
                           headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
                last = self.reading(svc)
                self.assertEqual((last["host"], last["forwarded_host"]), (None, None))
                owner = svc.view_bytes.lower()
                for part in (b"100-64-0", b"100.64.0", b"fd7a-", b"fd7a:", b"64400014", b"c0a80101",
                             b"100-064", b"1681915924"):
                    self.assertNotIn(part, owner)

    def test_the_owner_view_says_whether_another_device_came(self):
        self.seed()
        svc = self.start()

        def sharing():
            return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]

        def came(address):
            self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": address})

        self.assertIs(sharing()["other_device_seen"], False)
        came(SELF_V4)
        self.assertIs(sharing()["other_device_seen"], False)
        self.assertEqual(sharing()["last_request"]["client"], "this_host")
        came("fd7a:115c:a1e0::a%eth0")
        self.assertIs(sharing()["other_device_seen"], False)
        self.assertEqual(sharing()["last_request"]["client"], "unknown")
        came(OTHER_DEVICE_ADDRESS)
        self.assertIs(sharing()["other_device_seen"], True)
        came(SELF_V4)
        self.assertIs(sharing()["other_device_seen"], True)
        self.assertEqual(sharing()["last_request"]["client"], "this_host")
        svc.set_sharing(False)
        self.assertIs(sharing()["other_device_seen"], True)
        svc.set_sharing(True)
        body = self.guest(svc, "GET", "/api/state")[2]
        frame = next_frame(self.open_stream(svc))
        for seen in (body, frame):
            for member in (b"other_device_seen", b"client"):
                self.assertNotIn(member, seen)
        svc.close()
        again = self.start()
        self.assertIs(json.loads(self.owner(again, "GET", "/api/state")[2])[
            "sharing"]["other_device_seen"], False)

    def test_unreadable_own_addresses_read_every_request_unknown(self):
        self.seed()
        self.status = {"Self": {"DNSName": TAILNET + "."}}
        svc = self.start()
        self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        self.assertEqual(self.reading(svc)["client"], "unknown")
        state = json.loads(self.owner(svc, "GET", "/api/state")[2])
        self.assertIs(state["sharing"]["other_device_seen"], False)

    def test_a_change_of_own_addresses_alone_revokes_nothing(self):
        self.seed()
        svc = self.start()
        before = svc.guest_snapshot.revoked
        self.status = {"Self": {"DNSName": TAILNET + ".", "TailscaleIPs": [OTHER_DEVICE_ADDRESS]}}
        svc.poll_serve()
        self.assertEqual(svc.guest_snapshot.revoked, before)
        self.assertEqual({str(a) for a in svc.guest_snapshot.policy.addresses},
                         {OTHER_DEVICE_ADDRESS})

    def test_a_change_of_own_addresses_drops_the_readings_taken_under_the_old_ones(self):
        self.seed()
        svc = self.start()

        def sharing():
            return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]

        self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        self.assertIs(sharing()["other_device_seen"], True)
        svc.poll_serve()  # the same addresses keep the reading
        self.assertIs(sharing()["other_device_seen"], True)
        self.assertEqual(sharing()["last_request"]["client"], "other_device")
        # the host moves to OTHER_DEVICE_ADDRESS and probes itself before the next poll
        self.status = {"Self": {"DNSName": TAILNET + ".", "TailscaleIPs": [OTHER_DEVICE_ADDRESS]}}
        self.guest(svc, "GET", "/api/whoami", logins=(),
                   headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        # the request confirms the addresses first, so the self-probe is never kept as another device
        self.assertIsNone(sharing()["last_request"])
        self.assertIs(sharing()["other_device_seen"], False)
        svc.poll_serve()
        self.assertIsNone(sharing()["last_request"])
        self.assertIs(sharing()["other_device_seen"], False)
        self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        self.assertEqual(sharing()["last_request"]["client"], "this_host")
        self.assertIs(sharing()["other_device_seen"], False)

    def test_a_guest_request_of_another_device_never_waits_on_the_status_read(self):
        self.seed()
        gate = threading.Event()
        reads = []

        def slow():
            reads.append(True)
            gate.wait(10)
            return self.status

        svc = self.start()
        svc._status_reader = slow
        self.addCleanup(gate.set)
        headers = {"X-Forwarded-For": OTHER_DEVICE_ADDRESS}
        started = time.monotonic()
        for _ in range(4):
            self.request(svc.guest_socket, "GET", "/api/whoami", "localhost", (COLLEAGUE,), headers,
                         None, TAILNET)
        self.assertLess(time.monotonic() - started, 5)
        gate.set()
        svc.settle_guest_readings()
        self.assertLess(len(reads), 4)  # a burst waits on one read at a time, the latest reading alone
        sharing = json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]
        self.assertIs(sharing["other_device_seen"], True)
        self.assertEqual(sharing["last_request"]["client"], "other_device")
        # a reading that changes nothing is never confirmed again
        before = len(reads)
        self.request(svc.guest_socket, "GET", "/api/whoami", "localhost", (COLLEAGUE,), headers,
                     None, TAILNET)
        svc.settle_guest_readings()
        self.assertEqual(len(reads), before)

    def test_a_failed_status_read_moves_no_address_and_forgets_no_visit(self):
        self.seed()
        svc = self.start()

        def sharing():
            return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]

        self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        self.assertIs(sharing()["other_device_seen"], True)
        good = self.status
        for failed in (None, {"Self": {"DNSName": TAILNET + "."}}):
            self.status = failed
            svc.poll_serve()
            self.status = good
            svc.poll_serve()
            self.assertIs(sharing()["other_device_seen"], True)
            self.assertEqual(sharing()["last_request"]["client"], "other_device")

    def test_a_request_of_another_device_that_the_status_read_cannot_confirm_is_unknown(self):
        self.seed()
        svc = self.start()
        self.status = None
        self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        state = json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]
        self.assertIs(state["other_device_seen"], False)
        self.assertEqual(state["last_request"]["client"], "unknown")

    def test_a_reading_judged_under_a_name_that_has_gone_is_dropped(self):
        self.seed()
        svc = self.start()
        renamed = OTHER_HOST

        def sharing():
            return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]

        # a probe at the new name arrives before the poll reads it: refused, form other
        self.guest(svc, "GET", "/api/whoami", forwarded_host=renamed,
                   headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        self.assertEqual(sharing()["last_request"]["forwarded_host_form"], "other")
        self.status = {"Self": {**self.status["Self"], "DNSName": renamed + "."}}
        svc.poll_serve()
        self.assertIsNone(sharing()["last_request"])
        self.assertIs(sharing()["other_device_seen"], True)
        svc.poll_serve()
        self.assertIsNone(sharing()["last_request"])

    def test_a_reading_judged_under_addresses_that_moved_in_flight_is_dropped(self):
        self.seed()
        svc = self.start()

        def sharing():
            return json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]

        def move():
            self.status = {"Self": {"DNSName": TAILNET + ".",
                                    "TailscaleIPs": [OTHER_DEVICE_ADDRESS]}}
            svc.poll_serve()

        self.in_flight(svc, move)
        self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        self.assertIsNone(sharing()["last_request"])
        self.assertIs(sharing()["other_device_seen"], False)
        svc.poll_serve()
        self.assertIsNone(sharing()["last_request"])
        self.assertIs(sharing()["other_device_seen"], False)
        self.guest(svc, "GET", "/api/whoami", headers={"X-Forwarded-For": OTHER_DEVICE_ADDRESS})
        self.assertEqual(sharing()["last_request"]["client"], "this_host")
        self.assertIs(sharing()["other_device_seen"], False)

    def test_a_new_reading_sends_no_guest_stream_frame(self):
        self.seed()
        svc = self.start()
        returned = queue.Queue()
        original = svc.wait_for_guest_change

        def spy(*args):
            result = original(*args)
            returned.put(result)
            return result

        svc.wait_for_guest_change = spy
        response = self.open_stream(svc)
        next_frame(response)
        self.assertIsNotNone(returned.get(timeout=5))
        kept = svc.guest_view_bytes(COLLEAGUE)
        version = svc.version
        self.assertEqual(self.guest(svc, "GET", "/api/state", logins=[STRANGER])[0], 403)
        woke = returned.get(timeout=5)
        self.assertIsNotNone(woke)
        self.assertGreater(woke[0], version)
        self.assertEqual(woke[1].views.get(COLLEAGUE), kept)
        svc.set_colleague(COLLEAGUE, ("owner/p00",))
        frame = next_frame(response)
        self.assertIn(b"owner/p00", frame)
        self.assertNotIn(b"owner/p01", frame)

    def test_a_reading_keeps_the_guest_views(self):
        now = [time.time()]
        self.seed()
        svc = self.start(clock=lambda: now[0])
        svc.state_goal("owner/p01", "own-goal-zq8")
        before = svc.guest_view_bytes(COLLEAGUE)
        self.assertIn(b"own-goal-zq8", before)
        now[0] += 3 * 86400
        self.assertEqual(self.guest(svc, "GET", "/api/state", logins=[STRANGER])[0], 403)
        self.assertEqual(self.reading(svc)["reason"], "not_shared")
        self.assertEqual(svc.guest_view_bytes(COLLEAGUE), before)
        svc.set_colleague(COLLEAGUE, ("owner/p01",))
        self.assertNotEqual(svc.guest_view_bytes(COLLEAGUE), before)

    def test_every_parsed_request_is_read(self):
        self.seed()
        svc = self.start()
        rows = support.log_rows(self.store)
        table = [
            (("TRACE", "/api/state", {"logins": [STRANGER, STRANGER]}), 403, guest.NOT_SHARED_TEXT,
             {"login_headers": 2, "reason": "not_shared", "admitted": False}),
            (("POST", "/api/looked", {"forwarded_host": OTHER_HOST}), 403, guest.HOST_TEXT,
             {"forwarded_host_form": "other", "forwarded_host": None}),
            (("GET", "/api/whoami", {"logins": []}), 200, None,
             {"login_headers": 0, "reason": "not_shared"}),
            (("DELETE", "/api/state", {}), 405, None, {"admitted": True, "reason": None}),
            (("PROPFIND", "/api/state", {"logins": [STRANGER]}), 403, guest.NOT_SHARED_TEXT,
             {"login_headers": 1}),
        ]
        for (method, path, kwargs), status, text, expected in table:
            with self.subTest(method=method, path=path):
                got, headers, body = self.guest(svc, method, path, **kwargs)
                self.assertEqual(got, status)
                if text is not None:
                    self.assertEqual(body, text.encode() + b"\n")
                self.assertEqual(headers.get("Connection"), "close")
                reading = self.reading(svc)
                for name, value in expected.items():
                    self.assertEqual(reading[name], value, name)
                self.assertEqual(support.log_rows(self.store), rows)


class ConnectionTest(GuestCase):
    def exchange(self, svc, data):
        received = b""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(svc.guest_socket)
            sock.sendall(data)
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    return received
                received += chunk

    def test_a_second_request_on_one_connection_is_never_answered(self):
        self.seed()
        svc = self.start()
        inner = (b"GET /api/state HTTP/1.1\r\nHost: localhost\r\nX-Forwarded-Host: "
                 + TAILNET.encode() + b"\r\nTailscale-User-Login: " + COLLEAGUE.encode()
                 + b"\r\n\r\n")

        def head(path, login=True, body=b""):
            lines = [f"GET {path} HTTP/1.1", "Host: localhost", f"X-Forwarded-Host: {TAILNET}"]
            if login:
                lines.append(f"Tailscale-User-Login: {COLLEAGUE}")
            if body:
                lines.append(f"Content-Length: {len(body)}")
            return "\r\n".join(lines).encode() + b"\r\n\r\n" + body

        rows = (
            ("a", head("/api/whoami", login=False, body=inner), 200),
            ("b", head("/api/state", body=inner), 200),
            ("c", head("/nowhere", body=inner), 404),
            ("d", head("/api/whoami", login=False) + inner, 200),
        )
        for name, data, status in rows:
            with self.subTest(row=name):
                received = self.exchange(svc, data)
                self.assertEqual(received.count(b"HTTP/1.1 "), 1)
                self.assertTrue(received.startswith(f"HTTP/1.1 {status} ".encode()))
                response_head = received.split(b"\r\n\r\n", 1)[0]
                self.assertEqual(response_head.count(b"Connection: close"), 1)
                if name != "b":
                    self.assertNotIn(b"owner/p01", received)


class ServeStatusTest(GuestCase):
    def test_the_sharing_state_follows_the_serve_status(self):
        self.seed()
        self.reading = None
        svc = self.start(serve_reader=lambda: self.reading, serve_seconds=3600)

        def proxy(target):
            return {"Web": {f"{TAILNET}:443": {"Handlers": {"/": {"Proxy": target}}}}}

        rows = ((None, "unchecked"), ({}, "not_proxying"),
                (proxy(f"unix:{svc.guest_socket}"), "serving"),
                (proxy(f"http://127.0.0.1:{svc.address[1]}"), "not_proxying"),
                (proxy("unix:/tmp/elsewhere.sock"), "not_proxying"))
        for reading, state in rows:
            with self.subTest(state=state, reading=reading):
                self.reading = reading
                svc.poll_serve()
                self.assertEqual(
                    json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["state"], state)
                self.assertNotIn(
                    "sharing", json.loads(self.guest(svc, "GET", "/api/state")[2]))
        self.reading = proxy(f"unix:{svc.guest_socket}")
        svc.poll_serve()
        svc.set_sharing(False)
        self.assertEqual(
            json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["state"], "off")
        svc.set_sharing(True)
        self.status = None
        svc.poll_serve()
        self.assertEqual(
            json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["state"], "unreadable")

    def test_a_failing_reader_reads_unchecked(self):
        self.seed()

        def reader():
            raise RuntimeError("boom")

        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            svc = self.start(serve_reader=reader, serve_seconds=3600)
            svc.poll_serve()
        lines = captured.getvalue().splitlines()
        self.assertTrue(lines)
        self.assertEqual(set(lines), {"console: serve_status_failed RuntimeError: boom"})
        self.assertEqual(
            json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]["state"], "unchecked")

    def test_the_serve_reader_runs_the_status_command(self):
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, stdout='{"Web": {}}', stderr="")

        self.assertEqual(guest.serve_reader("/x/bin/tailscale", run=run)(), {"Web": {}})
        args, kwargs = calls[0]
        self.assertEqual(args, ["/x/bin/tailscale", "serve", "status", "--json"])
        self.assertEqual(kwargs["timeout"], 15.0)
        self.assertEqual(guest.SERVE_TIMEOUT_SECONDS, 15.0)
        self.assertNotIn("shell", kwargs)

        def failing(error):
            def run(args, **kwargs):
                raise error
            return run

        rows = (
            ("a nonzero exit", lambda args, **kw: subprocess.CompletedProcess(
                args, 1, stdout='{"Web": {}}', stderr="")),
            ("unparsable output", lambda args, **kw: subprocess.CompletedProcess(
                args, 0, stdout="not json", stderr="")),
            ("an OSError", failing(OSError("no such file"))),
            ("a timeout", failing(subprocess.TimeoutExpired("x", 15))),
        )
        for name, row in rows:
            with self.subTest(row=name):
                self.assertIsNone(guest.serve_reader("/x/bin/tailscale", run=row)())

    def test_the_serve_thread_starts_for_either_reader(self):
        self.seed()
        self.start(serve_reader=None, status_reader=lambda: self.status, serve_seconds=3600)
        self.assertTrue(
            any(thread.name == service.SERVE_THREAD for thread in threading.enumerate()))

    def test_the_console_takes_a_tailscale_path(self):
        parser = console.build_parser()
        self.assertIsNone(parser.parse_args([]).tailscale)
        self.assertEqual(
            parser.parse_args(["--tailscale", "/x/bin/tailscale"]).tailscale, "/x/bin/tailscale")
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))
        for argv, wanted in ((["--tailscale", "/x/bin/tailscale"], True), ([], False)):
            with self.subTest(argv=argv), \
                    mock.patch.object(service, "default_store", return_value=self.store), \
                    mock.patch.object(service, "default_registry", return_value=self.registry), \
                    mock.patch.object(service, "ConsoleService") as made, \
                    contextlib.redirect_stdout(io.StringIO()):
                made.return_value.start.side_effect = lambda: os.kill(os.getpid(), signal.SIGTERM)
                self.assertEqual(console.main(argv), 0)
                kwargs = made.call_args.kwargs
                self.assertIsNone(kwargs["guest_socket"])
                for reader in ("serve_reader", "status_reader"):
                    if wanted:
                        self.assertTrue(callable(kwargs[reader]))
                    else:
                        self.assertIsNone(kwargs[reader])


class ReadNameTest(GuestCase):
    """The door admits the name read from this host's Tailscale, never a stored one (#1305)."""

    def probe(self, svc):
        return self.guest(svc, "GET", "/api/whoami",
                          headers={"X-Forwarded-For": "100.64.0.1", "X-Console-Probe": FORGED})

    def test_the_door_admits_the_read_name_not_the_stored_one(self):
        self.seed(row=(SHARING_TAILNET, None, {"tailnet": OTHER_HOST}))
        self.status = {"Self": {"DNSName": TAILNET.upper() + "."}}
        svc = self.start()
        self.assertEqual(self.guest(svc, "GET", "/api/state")[0], 200)
        got = self.guest(svc, "GET", "/api/state", forwarded_host=OTHER_HOST)
        self.assertEqual((got[0], got[2]), (403, guest.HOST_TEXT.encode() + b"\n"))
        sharing = json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]
        self.assertIs(sharing["shared"], True)
        self.assertEqual(sharing["tailnet"], TAILNET)
        self.assertNotIn(TAILNET, json.dumps(support.log_rows(self.store)))

    def move_and_widen(self, svc):
        self.status = {"Self": {"DNSName": OTHER_HOST + "."}}
        svc.poll_serve()
        svc.set_colleague(COLLEAGUE, ("owner/p01", "owner/p00"))

    def test_an_in_flight_state_read_keeps_the_policy_that_admitted_it(self):
        self.seed()
        svc = self.start()
        svc.state_goal("owner/p00", "other-goal-zq7")
        svc.state_goal("owner/p01", "own-goal-zq8")
        self.in_flight(svc, lambda: self.move_and_widen(svc))
        status, _, body = self.guest(svc, "GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertIn(b"own-goal-zq8", body)
        self.assertNotIn(b"other-goal-zq7", body)
        self.assertIn(b"other-goal-zq7", svc.guest_view_bytes(COLLEAGUE))

    def test_an_in_flight_state_read_keeps_the_access_that_admitted_it_when_only_access_widens(self):
        self.seed()
        svc = self.start()
        svc.state_goal("owner/p00", "other-goal-zq7")
        svc.state_goal("owner/p01", "own-goal-zq8")
        self.in_flight(svc, lambda: svc.set_colleague(COLLEAGUE, ("owner/p01", "owner/p00")))
        status, _, body = self.guest(svc, "GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertIn(b"own-goal-zq8", body)
        self.assertNotIn(b"other-goal-zq7", body)
        self.assertIn(b"other-goal-zq7", svc.guest_view_bytes(COLLEAGUE))

    def test_an_in_flight_picture_read_keeps_the_policy_that_admitted_it(self):
        self.seed()
        svc = self.start()
        p0 = self.brief_with_picture(svc, "owner/p00", "other-goal-zq7", PIXEL)
        headers = {"X-Console-Token": self.guest_token(), "Origin": "https://" + TAILNET}
        self.in_flight(svc, lambda: self.move_and_widen(svc))
        status, _, body = self.guest(svc, "GET", "/api/picture/" + p0, headers=headers)
        self.assertEqual((status, body), (404, b"this picture is not known\n"))
        self.assertIn(p0, svc.guest_snapshot.pictures[COLLEAGUE])

    def test_a_stream_ends_when_the_name_goes_and_returns_while_it_is_blocked(self):
        self.seed()
        svc = self.start()
        gate = threading.Event()
        original = svc.wait_for_guest_change
        calls = []

        def spy(seen, timeout):
            calls.append(seen)
            if len(calls) == 2:
                self.assertTrue(gate.wait(5))
            return original(seen, timeout)

        svc.wait_for_guest_change = spy
        response = self.open_stream(svc)
        self.assertTrue(next_frame(response).startswith(b"event: view\ndata: "))
        good = self.status
        self.status = {"Self": {}}
        svc.poll_serve()
        self.status = good
        svc.poll_serve()
        gate.set()
        svc.set_colleague(COLLEAGUE, ("owner/p00",))
        frames = []
        while True:
            line = response.readline()
            if line == b"":
                break
            frames.append(line)
        self.assertEqual([line for line in frames if line.startswith(b"event: view")], [])

    def test_an_unreadable_name_refuses_every_guest_request(self):
        def raising():
            raise RuntimeError(TAILNET)

        readers = (("none", lambda: None), ("raising", raising),
                   ("no self", lambda: {"Self": {}}), ("peers only", lambda: {"Peer": {}}),
                   ("not ts.net", lambda: {"Self": {"DNSName": "desk.example.com."}}))
        for label, reader in readers:
            with self.subTest(reader=label), tempfile.TemporaryDirectory() as tmp:
                self.store = Path(tmp) / "state/console/events.sqlite3"
                self.registry = Path(tmp) / "state/fleet/registry.json"
                self.seed()
                captured = io.StringIO()
                with contextlib.redirect_stderr(captured):
                    svc = self.start(status_reader=reader)
                    for method, path in (("GET", "/"), ("GET", "/api/state"),
                                         ("GET", "/api/stream")):
                        got = self.guest(svc, method, path)
                        self.assertEqual(
                            (got[0], got[2]), (403, guest.NAME_UNREAD_TEXT.encode() + b"\n"), path)
                    got = self.probe(svc)
                    self.assertEqual(
                        (got[0], got[2]), (403, guest.NAME_UNREAD_TEXT.encode() + b"\n"), "whoami")
                sharing = json.loads(self.owner(svc, "GET", "/api/state")[2])["sharing"]
                self.assertEqual(sharing["state"], "unreadable")
                self.assertIsNone(sharing["tailnet"])
                self.assertEqual(sharing["last_request"]["reason"], "name_unread")
                lines = captured.getvalue().splitlines()
                if label == "raising":
                    # the serve thread's first poll and the start helper's each print one
                    self.assertTrue(lines)
                    self.assertEqual(set(lines), {"console: tailnet_status_failed RuntimeError"})
                else:
                    self.assertEqual([line for line in lines if "tailnet_status_failed" in line], [])
                self.assertNotIn(TAILNET, captured.getvalue())
                svc.close()

    def test_the_probe_is_answered_while_sharing_is_off(self):
        self.seed(shared=False)
        svc = self.start(status_reader=lambda: None)
        status, _, body = self.probe(svc)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["hosts"], 1)
        svc.set_sharing(True)
        got = self.probe(svc)
        self.assertEqual((got[0], got[2]), (403, guest.NAME_UNREAD_TEXT.encode() + b"\n"))

    def test_one_policy_judges_a_request(self):
        def switch(svc):
            svc.set_sharing(False)

        def name(svc):
            self.status = {"Self": {"DNSName": OTHER_HOST + "."}}
            svc.poll_serve()

        for label, change, text, kept in (("switch", switch, guest.SHARING_OFF_TEXT, True),
                                          ("name", name, guest.HOST_TEXT, False)):
            with self.subTest(change=label), tempfile.TemporaryDirectory() as tmp:
                self.store = Path(tmp) / "state/console/events.sqlite3"
                self.registry = Path(tmp) / "state/fleet/registry.json"
                self.status = {"Self": {"DNSName": TAILNET + "."}}
                self.seed()
                svc = self.start()
                original = svc.record_guest_request
                first = []

                def spy(reading, *judged):
                    if not first:
                        first.append(reading)
                        change(svc)
                    return original(reading, *judged)

                svc.record_guest_request = spy
                got = self.guest(svc, "GET", "/")
                self.assertEqual(got[0], 200)
                # a reading judged under a name that has gone is dropped, not shown
                if kept:
                    self.assertIs(self.last_request(svc)["admitted"], True)
                else:
                    self.assertIsNone(self.last_request(svc))
                got = self.guest(svc, "GET", "/")
                self.assertEqual((got[0], got[2]), (403, text.encode() + b"\n"))
                self.assertIs(self.last_request(svc)["admitted"], False)
                svc.close()

    def test_a_name_that_moves_or_goes_ends_an_open_stream(self):
        rows = (("moved", {"Self": {"DNSName": OTHER_HOST + "."}}, guest.HOST_TEXT),
                ("gone", None, guest.NAME_UNREAD_TEXT))
        for label, status, text in rows:
            with self.subTest(change=label), tempfile.TemporaryDirectory() as tmp:
                self.store = Path(tmp) / "state/console/events.sqlite3"
                self.registry = Path(tmp) / "state/fleet/registry.json"
                self.status = {"Self": {"DNSName": TAILNET + "."}}
                self.seed()
                svc = self.start()
                response = self.open_stream(svc)
                self.assertTrue(next_frame(response).startswith(b"event: view\ndata: "))
                self.status = status
                svc.poll_serve()
                lines = []
                while True:
                    line = response.readline()
                    if line == b"":
                        break
                    lines.append(line)
                self.assertEqual([line for line in lines if line.startswith(b"event: view")], [])
                got = self.guest(svc, "GET", "/api/state")
                self.assertEqual((got[0], got[2]), (403, text.encode() + b"\n"))
                svc.close()


class HeldCheckServiceTest(GuestCase):
    def check(self, svc):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = serve_probe_check.main(["--port", str(svc.address[1])])
        self.assertNotIn("@", out.getvalue())
        return code, json.loads(out.getvalue())["status"]

    def probe(self, svc):
        self.guest(svc, "GET", "/api/whoami",
                   headers={"X-Forwarded-For": "100.64.0.1", "X-Console-Probe": FORGED})

    def test_a_probe_sent_before_a_rename_is_read_waits_instead_of_failing(self):
        self.seed()
        svc = self.start()
        self.guest(svc, "GET", "/api/whoami", forwarded_host=OTHER_HOST, logins=[COLLEAGUE],
                   headers={"X-Forwarded-For": "100.64.0.1", "X-Console-Probe": FORGED})
        self.status = {"Self": {**self.status["Self"], "DNSName": OTHER_HOST + "."}}
        svc.poll_serve()
        self.assertEqual(self.check(svc), (75, "no_request"))

    def test_the_held_check_reads_the_running_service(self):
        self.seed()
        svc = self.start()
        check = lambda: self.check(svc)  # noqa: E731

        self.assertEqual(check(), (75, "no_request"))
        self.probe(svc)
        self.assertEqual(check(), (0, "met"))
        self.status = {"Self": {"DNSName": OTHER_HOST + ".", "TailscaleIPs": [SELF_V4, SELF_V6]}}
        svc.poll_serve()
        self.assertEqual(check(), (75, "no_request"))
        self.guest(svc, "GET", "/api/whoami", forwarded_host=OTHER_HOST, logins=[FORGED],
                   headers={"X-Forwarded-For": "100.64.0.1",
                            "X-Console-Probe": "other-probe@example.invalid"})
        self.assertEqual(check(), (1, "not_met"))
        self.status = {"Self": {"DNSName": TAILNET + ".", "TailscaleIPs": [SELF_V4, SELF_V6]}}
        svc.poll_serve()
        self.guest(svc, "GET", "/api/whoami", host=TAILNET,
                   headers={"X-Forwarded-For": "100.64.0.1", "X-Console-Probe": FORGED})
        self.assertEqual(check(), (1, "not_met"))
        self.status = None
        svc.poll_serve()
        self.assertEqual(check(), (75, "name_unread"))
        self.status = {"Self": {"DNSName": TAILNET + ".", "TailscaleIPs": [SELF_V4, SELF_V6]}}
        svc.poll_serve()
        svc.set_sharing(False)
        self.assertEqual(check(), (75, "sharing_off"))

    def test_a_probe_taken_while_sharing_was_off_is_stale(self):
        self.seed()
        svc = self.start()
        svc.set_sharing(False)
        self.probe(svc)
        svc.set_sharing(True)
        self.assertEqual(self.check(svc), (75, "stale"))
        self.probe(svc)
        self.assertEqual(self.check(svc), (0, "met"))

    def test_a_self_probe_does_not_meet_the_check(self):
        self.seed()
        svc = self.start()
        self.guest(svc, "GET", "/api/whoami",
                   headers={"X-Forwarded-For": SELF_V4, "X-Console-Probe": FORGED})
        self.assertEqual(self.check(svc), (75, "from_this_host"))
        self.probe(svc)
        self.assertEqual(self.check(svc), (0, "met"))


if __name__ == "__main__":
    unittest.main()
