"""The console's loopback service (#855): the log-backed state endpoint and the page.

Run: just agent-workflow-tests
"""
import ast
import contextlib
import dataclasses
import shutil
import http.client
import inspect
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
import warnings
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.console import console as console_module
from agent_tools.console import capacity, deliveries, digest, movement, probe, service, sessions, signin, sprints
from agent_tools.console import event_log, peer, register, signin_run, spend, spend_record, view
from agent_tools.console.event_log import EventLog
from agent_tools.console.write_guard import TokenError
from agent_tools.console.view import derive_view, encode_view, project_states
from agent_tools.hosts import model_pricing
from agent_tools.system.forge_api import ForgeError

from . import console_test_support as support
from .console_test_support import wait_rows, wait_until
from .test_console_briefs import PARTS
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

PAGE_FILE = Path(__file__).resolve().parents[1] / "python/agent_tools/console/page.html"
SPEND_PAGE_FILE = PAGE_FILE.with_name("spend.html")

ARMED = threading.Event()
HITS: list[tuple[str, str]] = []
WATCHER = "console-registry-watch"
AUDITED = {"open", "os.listdir", "os.scandir", "os.mkdir", "os.remove", "os.rename",
           "sqlite3.connect", "sqlite3.connect/handle", "subprocess.Popen", "os.system",
           "os.posix_spawn", "os.exec", "os.fork", "os.spawn"}


def _audit(event, args):
    if ARMED.is_set() and event in AUDITED:
        HITS.append((event, threading.current_thread().name))
        raise RuntimeError(f"audited event {event} while serving state")


sys.addaudithook(_audit)


@contextlib.contextmanager
def metadata_tripwires():
    """Record (never raise on) every filesystem metadata call made while ARMED off the watcher thread."""
    with contextlib.ExitStack() as stack:
        for name in ("stat", "lstat", "fstat", "access", "statvfs"):
            original = getattr(os, name)

            def wrapper(*args, _name=name, _original=original, **kwargs):
                if ARMED.is_set() and threading.current_thread().name != WATCHER:
                    HITS.append((f"os.{_name}", threading.current_thread().name))
                return _original(*args, **kwargs)

            stack.enter_context(mock.patch.object(os, name, wrapper))
        yield


class Tripwire:
    def __init__(self):
        self.touched = []

    def __getattr__(self, name):
        self.touched.append(name)
        raise AssertionError(f"the log was used: {name}")


def state_under_tripwires(svc, connection=None):
    log = svc.log
    tripwire = Tripwire()
    svc.log = tripwire
    mocks = {name: mock.Mock(side_effect=AssertionError)
             for name in ("read_fleet", "project_states", "derive_view", "encode_view")}
    try:
        with contextlib.ExitStack() as stack:
            for name, replacement in mocks.items():
                stack.enter_context(mock.patch.object(register if name == "read_fleet" else service, name, replacement))
            stack.enter_context(metadata_tripwires())
            ARMED.set()
            try:
                if connection is None:
                    status, _, body = support.request(svc.address, "GET", "/api/state")
                else:
                    connection.request("GET", "/api/state")
                    response = connection.getresponse()
                    status, body = response.status, response.read()
            finally:
                ARMED.clear()
    finally:
        svc.log = log
    return status, body, tripwire.touched, mocks


SID = support.hook_cases()[0][1]["session_id"]


def listed(svc):
    """The state of every session the served view lists, by session id."""
    view = json.loads(svc.view_bytes)
    lines = []
    for entry in view["entries"]:
        for project in entry.get("projects", [entry]):
            lines.append(project["outside_sprints"])
    lines.extend(entry["outside_sprints"] for entry in view["unmanaged"])
    return {s["session_id"]: s["state"] for line in lines for s in line["sessions"]}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root = root
        self.store = root / "state/console/events.sqlite3"
        self.registry = root / "state/fleet/registry.json"
        self.sessions = root / "sessions"

    def start(self, items=None, **kwargs):
        if items is not None:
            support.write_registry(self.registry, items)
        return support.service(
            self, self.store, self.registry, session_dirs=[self.sessions], **kwargs)


class StateTest(Case):
    def test_the_state_endpoint_returns_the_registered_projects(self):
        items = support.entries(3)
        svc = self.start(items, clock=lambda: 1_800_000_000.0, session_poll_seconds=3600)  # no poll round has returned: Home is not settled (issue 2837)
        status, headers, body = support.request(svc.address, "GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json")
        view = json.loads(body)
        self.assertEqual(
            sorted(e["project_id"] for e in view["entries"] if e["type"] == "project"),
            sorted(e["project_id"] for e in items))
        self.assertEqual(
            body, encode_view(derive_view(
                project_states(svc.log.events()).values(),
                managers=False, host=signin_run.default_host(), spend_state="reading", settled=False,
                digest=digest.digest([], None, datetime.fromtimestamp(1_800_000_000.0, timezone.utc)))))
        rows = support.log_rows(self.store)
        self.assertEqual([row[2] for row in rows], ["project.registered"] * 3)


class RestartTest(Case):
    def test_the_view_is_rebuilt_from_the_log_alone(self):
        items = support.entries(2)
        first = self.start(items)
        _, _, before = support.request(first.address, "GET", "/api/state")
        first.close()
        rows = support.log_rows(self.store)
        self.registry.unlink()
        second = support.service(self, self.store, self.registry)
        _, _, after = support.request(second.address, "GET", "/api/state")
        self.assertEqual(after, before)
        self.assertEqual(
            sorted(e["project_id"] for e in json.loads(after)["entries"]),
            sorted(e["project_id"] for e in items))
        self.assertEqual(support.log_rows(self.store), rows)

    def test_a_restart_over_an_unchanged_registry_appends_nothing(self):
        items = support.entries(2)
        self.start(items).close()
        rows = support.log_rows(self.store)
        self.start().close()
        self.assertEqual(support.log_rows(self.store), rows)


    def test_a_restart_keeps_sessions_until_two_polls_miss_them(self):
        first = self.start([{"project_id": "owner/p00", "root": "/srv/p00"}])
        status, _, _ = support.post_hook(first.address, support.hook_body("session start"))
        self.assertEqual(status, 204)
        wait_rows(self.store, "session.hook", 1)
        first.close()
        second = support.service(
            self, self.store, self.registry, session_dirs=[self.sessions],
            session_poll_seconds=3600)
        self.assertEqual(listed(second), {SID: "idle"})
        appended = second.poll_sessions()
        self.assertEqual([e.kind for e in appended], ["session.gone"])
        self.assertEqual(listed(second), {})


class UnregisteredRowTest(Case):
    def test_an_unregistered_row_names_the_root_it_removed(self):
        items = support.entries(2)
        svc = self.start(items)
        support.write_registry(self.registry, items[:1])
        svc.refresh()
        rows = [row for row in support.log_rows(self.store) if row[2] == "project.unregistered"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][3], items[1]["project_id"])
        self.assertEqual(json.loads(rows[0][4]), {"root": items[1]["root"]})


class AppendOnlyTest(Case):
    def test_every_operation_keeps_earlier_rows(self):
        previous = []

        def check():
            nonlocal previous
            rows = support.log_rows(self.store)
            self.assertEqual(rows[:len(previous)], previous)
            self.assertGreaterEqual(len(rows), len(previous))
            previous = rows
            return rows

        svc = self.start()
        check()
        items = support.entries(3)
        support.write_registry(self.registry, items[:2])
        svc.refresh()
        check()
        support.write_registry(self.registry, items)
        svc.refresh()
        check()
        items[0] = {**items[0], "root": "/srv/moved"}
        support.write_registry(self.registry, items)
        svc.refresh()
        check()
        del items[1]
        support.write_registry(self.registry, items)
        svc.refresh()
        check()
        self.registry.write_bytes(b"{not json")
        with contextlib.redirect_stderr(io.StringIO()):
            svc.refresh()
        check()
        self.registry.unlink()
        svc.refresh()
        check()
        for method, path in (("GET", "/"), ("GET", "/api/state"),
                             ("GET", "/missing"), ("POST", "/api/state")):
            support.request(svc.address, method, path)
        check()
        raw = sqlite3.connect(self.store)
        try:
            for statement in ("UPDATE events SET payload = '{}'", "DELETE FROM events"):
                with self.assertRaises(sqlite3.IntegrityError):
                    raw.execute(statement)
        finally:
            raw.close()
        check()
        svc.close()
        second = support.service(self, self.store, self.registry)
        check()
        support.write_registry(self.registry, [{"project_id": "owner/new", "root": "/srv/new"}])
        second.refresh()
        second.close()
        support.service(self, self.store, self.registry)
        rows = check()
        self.assertGreaterEqual(len(rows), 7)


class NoIoTest(Case):
    def setUp(self):
        super().setUp()
        self.svc = self.start(support.entries(2))
        support.request(self.svc.address, "GET", "/api/state")
        HITS.clear()

    def test_serving_state_touches_no_store_file_or_subprocess(self):
        expected = self.svc.view_bytes
        status, body, touched, mocks = state_under_tripwires(self.svc)
        self.assertEqual(status, 200)
        self.assertEqual(body, expected)
        self.assertEqual(HITS, [])
        self.assertEqual(touched, [])
        for replacement in mocks.values():
            replacement.assert_not_called()

    def test_a_handler_side_stat_fails_the_check(self):
        original = service.ConsoleService.__dict__["view_bytes"]
        stat_then_view = property(lambda self: (self.registry.exists(), original.fget(self))[1])
        with mock.patch.object(service.ConsoleService, "view_bytes", stat_then_view):
            status, _, _, _ = state_under_tripwires(self.svc)
        self.assertEqual(status, 200)
        names = [name for name, _ in HITS]
        self.assertIn("os.stat", names)
        self.assertNotEqual(
            [thread for name, thread in HITS if name == "os.stat"][0],
            threading.current_thread().name)


    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"),
                         "no platform peer reader")
    def test_an_admitted_connection_serves_state_with_no_io(self):
        svc = support.service(self, self.store, self.registry,
                              peer_reader=peer.reader_for(sys.platform))
        conn = http.client.HTTPConnection(*svc.address, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/state")
        conn.getresponse().read()
        HITS.clear()
        status, body, touched, mocks = state_under_tripwires(svc, conn)
        self.assertEqual(status, 200)
        self.assertEqual(body, svc.view_bytes)
        self.assertEqual(HITS, [])
        self.assertEqual(touched, [])
        for replacement in mocks.values():
            replacement.assert_not_called()


class LoopbackTest(Case):
    def test_the_service_binds_loopback_only(self):
        svc = self.start()
        self.assertEqual(svc.address[0], "127.0.0.1")
        self.assertGreater(svc.address[1], 0)
        self.assertNotIn("host", inspect.signature(service.ConsoleService).parameters)

    def test_a_foreign_host_header_is_refused(self):
        svc = self.start()
        status, headers, body = support.request(
            svc.address, "GET", "/api/state", host="attacker.example")
        self.assertEqual(status, 403)
        self.assertEqual(headers["Content-Type"], "text/plain")
        self.assertEqual(body, b"loopback only\n")
        status, _, _ = support.request(
            svc.address, "GET", "/api/state", host=f"localhost:{svc.address[1]}")
        self.assertEqual(status, 200)


class PageRouteTest(Case):
    def test_the_page_is_served_from_memory_with_its_policy(self):
        svc = self.start()
        status, headers, body = support.request(svc.address, "GET", service.WORK_PAGE_PATH)
        self.assertEqual(status, 200)
        self.assertEqual(
            body, PAGE_FILE.read_bytes().replace(b"__CONSOLE_TOKEN__", svc.page_token.encode()))
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertEqual(headers["Content-Security-Policy"], service.CSP)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertEqual(support.request(svc.address, "GET", "/missing")[0], 404)

    def test_the_spend_page_is_served_from_memory_with_its_policy(self):
        svc = self.start()
        for path in ("/spend", "/spend?span=7"):
            with self.subTest(path=path):
                status, headers, body = support.request(svc.address, "GET", path)
                self.assertEqual(status, 200)
                self.assertEqual(body, SPEND_PAGE_FILE.read_bytes())
                self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
                self.assertEqual(headers["Content-Security-Policy"], service.CSP)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(int(headers["Content-Length"]), len(body))
                self.assertNotIn(b"__CONSOLE_TOKEN__", body)
                self.assertNotIn(svc.page_token.encode(), body)

    def test_the_spend_page_is_loopback_only(self):
        svc = self.start()
        status, _, body = support.request(
            svc.address, "GET", "/spend", host="attacker.example")
        self.assertEqual(status, 403)
        self.assertEqual(body, b"loopback only\n")

    def test_the_policy_admits_object_url_images_and_nothing_else_new(self):
        svc = self.start()
        _, headers, _ = support.request(svc.address, "GET", "/")
        policy = {}
        for part in headers["Content-Security-Policy"].split(";"):
            name, _, value = part.strip().partition(" ")
            policy[name] = value
        self.assertEqual(
            set(policy),
            {"default-src", "script-src", "style-src", "connect-src", "img-src",
             "base-uri", "form-action", "frame-ancestors"})
        self.assertEqual(policy["img-src"], "data: blob:")
        self.assertEqual(policy["connect-src"], "'self'")
        self.assertEqual(policy["default-src"], "'none'")
        self.assertEqual(policy["frame-ancestors"], "'none'")


class PageAddressTest(Case):
    def test_todays_page_is_served_whole_at_the_work_address_and_home_at_the_root(self):
        svc = self.start()
        token = svc.page_token.encode()
        desk = b'<meta name="console-layout" id="console-layout" content="desk">'
        home = desk.replace(b"desk", b"home")
        filled = PAGE_FILE.read_bytes().replace(b"__CONSOLE_TOKEN__", token)
        self.assertEqual(filled.count(desk), 1)
        self.assertEqual(service.WORK_PAGE_PATH, "/work")
        self.assertEqual(support.request(svc.address, "GET", service.WORK_PAGE_PATH)[2], filled)
        for path, expected in (("/work", filled), ("/", filled.replace(desk, home))):
            with self.subTest(path):
                status, headers, body = support.request(svc.address, "GET", path)
                self.assertEqual((status, body), (200, expected))
                self.assertEqual(headers["Content-Security-Policy"], service.CSP)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(int(headers["Content-Length"]), len(body))
                # A page that is not the console's own (a foreign Host) is refused, and it carries the token only in its slot.
                status, _, refused = support.request(svc.address, "GET", path, host="attacker.example")
                self.assertEqual((status, refused), (403, b"loopback only\n"))
                self.assertNotIn(token, refused)
        self.assertEqual(service.HOME_PAGE.count(home), 1)
        self.assertNotIn(desk, service.HOME_PAGE)
        self.assertEqual(service.GUEST_PAGE, service.PAGE.replace(service.DOOR_OWNER, service.DOOR_GUEST))
        self.assertIn(desk, service.GUEST_PAGE)  # the guest door keeps today's layout
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            status, headers, _ = support.request(svc.address, method, "/work")
            self.assertEqual((method, status, headers["Allow"]), (method, 405, "GET"))

    def test_a_projects_view_is_homes_file_at_its_own_addresses_with_the_loopback_check_and_no_write(self):
        svc = self.start()
        home = service.HOME_PAGE.replace(b"__CONSOLE_TOKEN__", svc.page_token.encode())
        for path in ("/projects", "/project/acme%2Fapp", "/project/acme%2Fapp?sprint=s1"):
            with self.subTest(path):
                status, headers, body = support.request(svc.address, "GET", path)
                self.assertEqual((status, body), (200, home))
                self.assertEqual(headers["Content-Security-Policy"], service.CSP)
                status, _, refused = support.request(svc.address, "GET", path, host="attacker.example")
                self.assertEqual((status, refused), (403, b"loopback only\n"))
                for method in ("POST", "PUT", "DELETE"):
                    status, headers, _ = support.request(svc.address, method, path)
                    self.assertEqual((method, status, headers["Allow"]), (method, 405, "GET"))
        self.assertEqual(support.request(svc.address, "GET", "/projectsx")[0], 404)

    def test_every_test_that_starts_the_service_opens_todays_page_at_work_through_the_desk_check(self):
        tests = Path(__file__).resolve().parent
        loaders = ("console_screenshots", "console_screenshot_desk_moments", "console_screenshot_not_up_to_date",
                   "console_screenshot_account_out", "test_console_action_command_lines", "test_console_page_phone_lanes",
                   "test_console_issue_link_touch", "test_console_controls", "test_console_screenshots_desk_rows",
                   "test_console_screenshots_desk_lanes", "test_console_goal_box", "test_console_page_refused_refresh",
                   "test_console_trust_start")
        left = []
        for source in sorted(tests.glob("*.py")):
            if source.name.startswith(("test_console_home", "console_home")):
                continue  # Home's own tests open its address
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if name not in ("goto", "get_page") or not node.args:
                    continue
                url = node.args[-1]  # goto(url), get_page(address, path)
                last = url.values[-1] if isinstance(url, ast.JoinedStr) and url.values else (
                    url.right if isinstance(url, ast.BinOp) else url)
                text = last.value if isinstance(last, ast.Constant) and isinstance(last.value, str) else ""
                if text == "/" or (isinstance(url, ast.JoinedStr) and text.endswith("/") and text != "http://console.test/"):
                    left.append(f"{source.name}:{node.lineno}")
        self.assertEqual(left, [], "these load a started service's root, which is Home: open today's page at /work")
        for name in loaders:
            text = (tests / f"{name}.py").read_text(encoding="utf-8")
            with self.subTest(name):
                self.assertTrue("open_todays_page" in text or "WORK_PAGE_PATH" in text)

        class Page:
            def __init__(self, layout, drawn=True):
                self.opened, self.reading = [], {"layout": layout, "drawn": drawn}

            def goto(self, url):
                self.opened.append(url)

            def evaluate(self, script):
                return self.reading

        desk = Page("desk")
        support.open_todays_page(desk, "http://127.0.0.1:8080")
        self.assertEqual(desk.opened, ["http://127.0.0.1:8080/work"])
        for layout, drawn in (("home", True), ("home", False), ("desk", False), (None, False)):
            with self.subTest(layout=layout, drawn=drawn):
                with self.assertRaisesRegex(RuntimeError, "not today's page"):
                    support.open_todays_page(Page(layout, drawn), "http://127.0.0.1:8080")


class MethodTest(Case):
    def test_the_spend_page_takes_no_write(self):
        svc = self.start(support.entries(1))
        rows = support.log_rows(self.store)
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            status, headers, _ = support.request(svc.address, method, "/spend")
            self.assertEqual((method, status), (method, 405))
            self.assertEqual(headers["Allow"], "GET")
        self.assertEqual(support.log_rows(self.store), rows)

    def test_only_the_hook_route_takes_a_write(self):
        svc = self.start(support.entries(1))
        rows = support.log_rows(self.store)
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            for path in ("/api/state", "/"):
                status, headers, _ = support.request(svc.address, method, path)
                self.assertEqual((method, path, status), (method, path, 405))
                self.assertEqual(headers["Allow"], "GET")
        for path in ("/api/hooks", "/api/looked"):
            for method in ("GET", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
                status, headers, _ = support.request(svc.address, method, path)
                self.assertEqual((method, path, status), (method, path, 405))
                self.assertEqual(headers["Allow"], "POST")
        self.assertEqual(support.log_rows(self.store), rows)


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


class HookTest(Case):
    ITEMS = [{"project_id": "owner/p00", "root": "/srv/p00"}]

    def test_each_hook_is_answered_204_with_no_body_and_recorded(self):
        svc = self.start(self.ITEMS)
        for name, payload, _ in support.hook_cases():
            status, headers, body = support.post_hook(svc.address, json.dumps(payload).encode())
            self.assertEqual((name, status, body), (name, 204, b""))
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        rows = wait_rows(self.store, "session.hook", 12)
        self.assertEqual({row[3] for row in rows}, {"owner/p00"})

    def test_the_answer_does_not_wait_for_the_log(self):
        svc = self.start(self.ITEMS)
        gate = threading.Event()
        real = svc.log.append

        def append(entries):
            gate.wait(5)
            return real(entries)

        with mock.patch.object(svc.log, "append", side_effect=append):
            t0 = time.monotonic()
            status, _, body = support.post_hook(svc.address, support.hook_body("finished turn"))
            elapsed = time.monotonic() - t0
            self.assertEqual((status, body), (204, b""))
            self.assertLess(elapsed, 1.0)
            gate.set()
            wait_rows(self.store, "session.hook", 1)

    def test_unknown_events_and_fields_are_accepted_and_ignored(self):
        svc = self.start(self.ITEMS)
        common = support.hook_cases()[0][1]
        status, _, _ = support.post_hook(
            svc.address, json.dumps({**common, "hook_event_name": "PreCompact"}).encode())
        self.assertEqual(status, 204)
        buffer = io.StringIO()
        with mock.patch.object(service.sys, "stderr", buffer):
            status, _, _ = support.post_hook(svc.address, b"{not json")
            self.assertEqual(status, 204)
            deadline = time.monotonic() + 1
            while "console: hook_unreadable" not in buffer.getvalue() \
                    and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertTrue(buffer.getvalue().startswith("console: hook_unreadable"),
                        buffer.getvalue())
        body = json.loads(support.hook_body("finished turn"))
        body["future_field"] = {"a": 1}
        status, _, _ = support.post_hook(svc.address, json.dumps(body).encode())
        self.assertEqual(status, 204)
        wait_rows(self.store, "session.hook", 1)
        time.sleep(0.2)
        rows = [row for row in support.log_rows(self.store) if row[2] == "session.hook"]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("future_field", json.loads(rows[0][4]))

    def test_a_browser_request_is_refused(self):
        svc = self.start(self.ITEMS)
        body = support.hook_body("finished turn")
        status, _, _ = support.post_hook(
            svc.address, body,
            {"Content-Type": "application/json", "Origin": "http://example.test"})
        self.assertEqual(status, 403)
        status, _, _ = support.post_hook(svc.address, body, {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, _, _ = support.post_hook(svc.address, body, host="evil.test")
        self.assertEqual(status, 403)
        status, _, _ = support.post_hook(
            svc.address, body, {"Content-Type": "Application/JSON; charset=utf-8"})
        self.assertEqual(status, 204)
        connection = http.client.HTTPConnection(*svc.address, timeout=5)
        try:
            connection.putrequest("POST", "/api/hooks")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(service.MAX_HOOK_BYTES + 1))
            connection.endheaders(b"x")
            self.assertEqual(connection.getresponse().status, 413)
        finally:
            connection.close()
        connection = http.client.HTTPConnection(*svc.address, timeout=5)
        try:
            connection.putrequest("POST", "/api/hooks")
            connection.putheader("Content-Type", "application/json")
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 411)
        finally:
            connection.close()
        wait_rows(self.store, "session.hook", 1)
        time.sleep(0.2)
        kinds = [row[2] for row in support.log_rows(self.store)]
        self.assertEqual(kinds.count("session.hook"), 1)
        self.assertEqual(kinds.count("project.registered"), 1)

    def test_a_worktree_session_is_listed_under_the_main_checkout(self):
        main, wt = self.root / "main", self.root / "wt"
        git("init", "-q", "-b", "main", str(main))
        git("-C", str(main), "-c", "user.name=t", "-c", "user.email=t@t",
            "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x")
        git("-C", str(main), "worktree", "add", "-q", str(wt), "-b", "wt")
        (wt / "sub").mkdir()
        svc = self.start([{"project_id": "owner/main", "root": os.path.realpath(main)}],
                         repo_of=sessions.main_checkout)
        status, _, _ = support.post_hook(
            svc.address, support.hook_body("session start", cwd=str(wt / "sub")))
        self.assertEqual(status, 204)
        deadline = time.monotonic() + 2
        seen, view, found = -1, None, []
        while not found and time.monotonic() < deadline:
            change = svc.wait_for_change(seen, 0.2)
            if change is not None:
                seen, raw = change
                view = json.loads(raw)
                found = [s for e in view["entries"] if e["project_id"] == "owner/main"
                         for s in e["outside_sprints"]["sessions"]]
        self.assertEqual([(s["cwd"], s["state"]) for s in found], [(str(wt / "sub"), "idle")])
        self.assertEqual(view["unmanaged"], [])

    def test_a_session_outside_any_repository_is_not_listed(self):
        plain = self.root / "plain"
        plain.mkdir()
        svc = self.start(self.ITEMS, repo_of=sessions.main_checkout)
        with support.hold_the_publish(svc, "session.hook"):
            status, _, _ = support.post_hook(
                svc.address, support.hook_body("session start", cwd=str(plain)))
            self.assertEqual(status, 204)
            row = wait_rows(self.store, "session.hook", 1)[0]
            with svc._ingest:
                self.assertEqual(listed(svc), {})
                self.assertEqual(json.loads(svc.view_bytes)["unmanaged"], [])
        self.assertIsNone(json.loads(row[4])["repo"])
        self.assertIsNone(row[3])

    def test_a_hook_read_waits_for_the_views_republish(self):
        svc = self.stale_busy_session()
        with support.hold_the_publish(svc, "session.hook"):
            svc, hook = self.permission_hook(svc)
        self.assertIsInstance(hook, int)

    def test_a_hook_moves_the_projects_activity(self):
        svc = self.start(self.ITEMS)
        with support.hold_the_publish(svc, "session.hook"):
            support.post_hook(svc.address, support.hook_body("finished turn"))
            row = wait_rows(self.store, "session.hook", 1)[0]
            with svc._ingest:
                entry = json.loads(svc.view_bytes)["entries"][0]
        self.assertEqual(entry["last_activity"], row[1])
        self.assertFalse(entry["quiet"])

    def test_the_default_session_directories_cover_every_profile(self):
        with tempfile.TemporaryDirectory() as raw:
            home, accounts = Path(raw) / "home", Path(raw) / "accounts"
            (accounts / "profiles/b/sessions").mkdir(parents=True)
            (accounts / "profiles/a/sessions").mkdir(parents=True)
            with mock.patch.dict(os.environ, {"HOME": str(home),
                                              "CLAUDE_ACCOUNTS_DIR": str(accounts)}):
                self.assertEqual(
                    service.default_session_dirs(),
                    [home / ".claude/sessions", accounts / "profiles/a/sessions",
                     accounts / "profiles/b/sessions"])
            fallback = home / ".claude-accounts"
            (fallback / "profiles/c/sessions").mkdir(parents=True)
            environment = {k: v for k, v in os.environ.items() if k != "CLAUDE_ACCOUNTS_DIR"}
            environment["HOME"] = str(home)
            with mock.patch.dict(os.environ, environment, clear=True):
                self.assertEqual(
                    service.default_session_dirs(),
                    [home / ".claude/sessions", fallback / "profiles/c/sessions"])

    def test_an_unchanged_registry_appends_nothing(self):
        support.write_session(self.sessions, pid=os.getpid(), session_id="s1",
                              cwd="/srv/p00", status="busy")
        svc = self.start(self.ITEMS)
        self.assertEqual(svc.poll_sessions(), [])
        rows = [row for row in support.log_rows(self.store) if row[2] == "session.seen"]
        self.assertEqual(len(rows), 1)

    def interleave(self, svc, hook):
        """Run one poll whose reading is followed, before its application, by a hook."""
        real = sessions.read_session_registry
        state = {}

        def reading(directories, *args, **kwargs):
            result = real(directories, *args, **kwargs)
            thread = threading.Thread(
                target=svc.ingest_hook, args=(support.hook_body(hook),))
            thread.start()
            thread.join(0.3)
            state["blocked"] = thread.is_alive()
            state["thread"] = thread
            return result

        with mock.patch.object(service.sessions, "read_session_registry", reading):
            svc.poll_sessions()
        state["thread"].join(2)
        self.assertFalse(state["thread"].is_alive())
        return state["blocked"]

    def stale_busy_session(self, **kwargs):
        support.write_session(
            self.sessions, pid=os.getpid(), session_id=SID, cwd="/srv/p00", status="busy",
            updated_at=int(time.time() * 1000) - 10000)
        svc = self.start(self.ITEMS, session_poll_seconds=3600, **kwargs)
        self.assertEqual(listed(svc), {SID: "working"})
        return svc

    def test_a_poll_reading_from_before_a_hook_does_not_overwrite_it(self):
        svc = self.stale_busy_session()
        self.assertTrue(self.interleave(svc, "permission prompt"))
        self.assertEqual(listed(svc), {SID: "waiting_permission"})
        self.assertEqual(len(wait_rows(self.store, "session.seen", 1)), 1)
        self.assertEqual(svc.poll_sessions(), [])
        self.assertEqual(listed(svc), {SID: "waiting_permission"})

    def test_a_reading_made_after_the_answer_is_newer_than_the_hook_it_followed(self):
        svc = self.start(self.ITEMS, clock=lambda: time.time() - 5)
        received = int((time.time() - 5) * 1000)
        gate = threading.Event()
        real = svc.log.append

        def append(entries):
            gate.wait(5)
            return real(entries)

        with mock.patch.object(svc.log, "append", side_effect=append):
            status, _, _ = support.post_hook(svc.address, support.hook_body("finished turn"))
            self.assertEqual(status, 204)
            support.write_session(
                self.sessions, pid=os.getpid(), session_id=SID, cwd="/srv/p00",
                status="busy", updated_at=received + 2000)
            gate.set()
            wait_rows(self.store, "session.hook", 1)
        with svc._ingest:
            self.assertEqual(listed(svc), {SID: "idle"})
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "working"})

    def test_an_unrelated_notification_does_not_hide_a_newer_reading(self):
        support.write_session(
            self.sessions, pid=os.getpid(), session_id=SID, cwd="/srv/p00", status="idle",
            updated_at=int(time.time() * 1000) - 10000)
        svc = self.start(self.ITEMS, session_poll_seconds=3600)
        support.write_session(self.sessions, pid=os.getpid(), session_id=SID, cwd="/srv/p00",
                              status="busy", updated_at=int(time.time() * 1000) - 5000)
        svc.ingest_hook(support.hook_body("other notification"))
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "working"})

    def test_a_registry_record_with_a_nul_in_its_directory_does_not_stop_the_service(self):
        support.write_session(self.sessions, pid=os.getpid(), session_id="bad",
                              cwd="/srv/p00\u0000x", status="busy")
        support.write_session(self.sessions, pid=os.getppid(), session_id="ok",
                              cwd="/srv/p00", status="idle")
        svc = self.start(self.ITEMS)
        svc.poll_sessions()
        self.assertEqual(listed(svc), {"ok": "idle"})

    def test_a_poll_reading_from_before_a_session_end_does_not_bring_it_back(self):
        svc = self.stale_busy_session()
        self.assertTrue(self.interleave(svc, "session end"))
        self.assertEqual(listed(svc), {})
        self.assertEqual(svc.poll_sessions(), [])
        self.assertEqual(listed(svc), {})
        (self.sessions / f"{os.getpid()}.json").unlink()
        svc.poll_sessions()
        svc.poll_sessions()
        gone = [row for row in support.log_rows(self.store) if row[2] == "session.gone"]
        self.assertEqual(len(gone), 1)

    def projects(self):
        return self.root / "projects" / "-srv-p00"

    def record(self, kind, ms):
        stamp = datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")
        return json.dumps({"type": kind, "timestamp": stamp}) + "\n"

    def waiting_on_a_permission(self, **kwargs):
        """A stale busy session that a permission hook has just put in `waiting_permission`."""
        return self.permission_hook(self.stale_busy_session(**kwargs))

    def permission_hook(self, svc):
        status, _, _ = support.post_hook(svc.address, support.hook_body("permission prompt"))
        self.assertEqual(status, 204)
        wait_rows(self.store, "session.hook", 1)
        with svc._ingest:  # the hook appends its row and republishes the view under this lock
            self.assertEqual(listed(svc), {SID: "waiting_permission"})
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "waiting_permission"})
        return svc, svc._sessions[SID].hook_ms

    def turn_rows(self):
        payloads = [json.loads(row[4]) for row in support.log_rows(self.store)
                    if row[2] == "session.seen"]
        return [payload for payload in payloads if "turn_ms" in payload]

    def test_a_permission_wait_the_session_moved_past_clears_at_the_next_poll(self):
        svc, hook = self.waiting_on_a_permission()
        self.projects().mkdir(parents=True)
        (self.projects() / f"{SID}.jsonl").write_text(
            self.record("assistant", hook - 1000) + self.record("user", hook + 1000))
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "working"})
        self.assertEqual(self.turn_rows(), [
            {"session_id": SID, "cwd": "/srv/p00", "repo": "/srv/p00", "state": "working",
             "turn_ms": hook + 1000}])

    def test_a_turn_between_the_registrys_wait_and_the_first_poll_clears_the_wait(self):
        # R3: the registry said waiting two minutes ago, the transcript turn is a minute old and the
        # first poll is now: the wait is older than the turn, whatever the poll row's own time.
        now = int(time.time() * 1000)
        self.projects().mkdir(parents=True)
        (self.projects() / f"{SID}.jsonl").write_text(self.record("user", now - 60000))
        support.write_session(
            self.sessions, pid=os.getpid(), session_id=SID, cwd="/srv/p00", status="waiting",
            waiting_for="permission prompt", updated_at=now - 120000)
        svc = self.start(self.ITEMS, session_poll_seconds=3600)
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "working"})
        self.assertEqual([row["turn_ms"] for row in self.turn_rows()], [now - 60000])
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "working"})

    def test_a_workflow_agents_wait_clears_from_the_agents_transcript(self):
        svc, hook = self.waiting_on_a_permission()
        agents = self.projects() / SID / "subagents"
        agents.mkdir(parents=True)
        (self.projects() / f"{SID}.jsonl").write_text(self.record("assistant", hook - 1000))
        (agents / "agent-x.jsonl").write_text(self.record("user", hook + 1000))
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "working"})

    def test_a_wait_with_nothing_after_it_in_the_transcripts_stays(self):
        svc, hook = self.waiting_on_a_permission()
        agents = self.projects() / SID / "subagents"
        agents.mkdir(parents=True)
        (self.projects() / f"{SID}.jsonl").write_text(self.record("assistant", hook - 1000))
        (agents / "agent-x.jsonl").write_text(self.record("user", hook - 500))
        before = len(support.log_rows(self.store))
        for _ in range(2):
            svc.poll_sessions()
            self.assertEqual(listed(svc), {SID: "waiting_permission"})
        self.assertEqual(len(support.log_rows(self.store)), before)

    def test_an_unchanged_waiting_registry_does_not_undo_the_clear(self):
        svc, hook = self.waiting_on_a_permission(clock=lambda: time.time() - 5)
        self.projects().mkdir(parents=True)
        (self.projects() / f"{SID}.jsonl").write_text(self.record("user", hook + 2000))

        def registry(updated):
            support.write_session(
                self.sessions, pid=os.getpid(), session_id=SID, cwd="/srv/p00", status="waiting",
                waiting_for="permission prompt", updated_at=updated)

        registry(hook + 1000)
        for _ in range(2):
            svc.poll_sessions()
            self.assertEqual(listed(svc), {SID: "working"})
        self.assertEqual(len(self.turn_rows()), 1)
        registry(hook + 3000)
        svc.poll_sessions()
        self.assertEqual(listed(svc), {SID: "waiting_permission"})

    def test_the_transcript_read_holds_no_lock_and_a_newer_row_wins(self):
        svc, hook = self.waiting_on_a_permission()
        self.projects().mkdir(parents=True)
        (self.projects() / f"{SID}.jsonl").write_text(self.record("user", hook + 1000))
        real = movement.transcript_turn_ms
        outcome = {}

        def read(*args, **kwargs):
            def other():
                outcome["acquired"] = svc._ingest.acquire(timeout=1)
                if outcome["acquired"]:
                    svc._ingest.release()
                support.post_hook(svc.address, support.hook_body("finished turn"))
                wait_rows(self.store, "session.hook", 2)

            thread = threading.Thread(target=other)
            thread.start()
            thread.join(5)
            return real(*args, **kwargs)

        with mock.patch.object(service.movement, "transcript_turn_ms", read):
            svc.poll_sessions()
        self.assertTrue(outcome["acquired"])
        self.assertEqual(listed(svc), {SID: "idle"})
        self.assertEqual(self.turn_rows(), [])


CREDENTIAL_NAMES = {".credentials.json", ".claude.json"}
CREDENTIAL_ARMED = threading.Event()
CREDENTIAL_HITS: list[tuple[str, str]] = []


def _credential_audit(event, args):
    if not CREDENTIAL_ARMED.is_set():
        return
    if event == "subprocess.Popen":
        CREDENTIAL_HITS.append((event, ""))
    elif event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        name = os.path.basename(os.fsdecode(args[0]))
        if name in CREDENTIAL_NAMES:
            CREDENTIAL_HITS.append((event, name))


sys.addaudithook(_credential_audit)

NOW = 1794000000
RESET = 1794816000
ALLOWED = {"http_status": 200, "status": "allowed", "reset": RESET, "binding": "7d",
           "claim": "seven_day",
           "windows": {"7d": {"status": "allowed", "utilization": 0.42, "reset": RESET}}}
REFUSED = {"http_status": 429, "status": "rejected", "reset": RESET, "binding": "7d",
           "claim": "seven_day",
           "windows": {"7d": {"status": "rejected", "utilization": 1.0, "reset": RESET},
                       "5h": {"status": "allowed", "utilization": 0.0, "reset": 1794430800}}}


def reading_body(report, account="acc-1", session_id="ses-1"):
    return json.dumps({**report, "account": account, "session_id": session_id}).encode()


class ReadingsRouteTest(Case):
    """`POST /api/readings` takes the proxy's limit readings and attributes them to a profile (#860)."""

    def setUp(self):
        super().setUp()
        self.accounts = self.root / "accounts"
        self.work = self.accounts / "profiles/work"
        self.spare = self.accounts / "profiles/spare"
        self.now = [NOW]

    def arrange(self, *, spare=False):
        support.write_session(self.work / "sessions", pid=os.getpid(), session_id="ses-1",
                              cwd=str(self.root), status="busy")
        for name in CREDENTIAL_NAMES:
            (self.work / name).write_text("cred-secret")
        if spare:
            self.spare.mkdir(parents=True)
            (self.spare / ".credentials.json").write_text("cred-secret")

    def begin(self, profiles=None):
        profiles = [self.work] if profiles is None else profiles
        return support.service(
            self, self.store, self.registry, session_dirs=[self.work / "sessions"],
            profile_dirs=profiles, clock=lambda: self.now[0], session_poll_seconds=3600)

    def capacity(self, svc):
        return support.published_view(svc)["capacity"]

    def entry(self, svc, name):
        return next(e for e in self.capacity(svc)["profiles"] if e["profile"] == name)

    def test_an_account_maps_to_its_profile_through_a_session_without_a_credential_read(self):
        self.arrange()
        CREDENTIAL_HITS.clear()
        CREDENTIAL_ARMED.set()
        self.addCleanup(CREDENTIAL_ARMED.clear)
        svc = self.begin()
        self.assertEqual(support.post_reading(svc.address, reading_body(ALLOWED))[0], 204)
        wait_rows(self.store, "capacity.reading", 1)
        status, _, _ = support.post_reading(
            svc.address, reading_body(ALLOWED, session_id="ses-unknown"))
        self.assertEqual(status, 204)
        rows = wait_rows(self.store, "capacity.reading", 2)
        self.assertEqual([json.loads(row[4])["profile"] for row in rows], ["work", "work"])
        support.post_reading(svc.address, reading_body(ALLOWED, "acc-9", "ses-unknown"))
        support.post_reading(svc.address, reading_body(ALLOWED))
        rows = wait_rows(self.store, "capacity.reading", 3)
        time.sleep(0.2)
        self.assertEqual(len(wait_rows(self.store, "capacity.reading", 3)), 3)
        self.assertEqual(self.entry(svc, "work")["week_left"], 58)
        CREDENTIAL_ARMED.clear()
        self.assertEqual(CREDENTIAL_HITS, [])

    def test_a_reading_survives_a_restart_and_reads_reset_after_its_reset(self):
        self.arrange()
        svc = self.begin()
        report = {**ALLOWED, "reset": NOW + 3600,
                  "windows": {"7d": {"status": "allowed", "utilization": 0.4,
                                     "reset": NOW + 3600}}}
        support.post_reading(svc.address, reading_body(report))
        wait_rows(self.store, "capacity.reading", 1)
        svc.close()
        self.now[0] = NOW + 10
        svc = self.begin()
        work = self.entry(svc, "work")
        self.assertEqual((work["state"], work["week_left"]), ("ok", 60))
        rows = support.log_rows(self.store)
        self.now[0] = NOW + 3601
        svc.poll_sessions()
        svc.poll_due()
        work = self.entry(svc, "work")
        self.assertEqual((work["state"], work["week_left"]), ("reset", 100))
        self.assertEqual(support.log_rows(self.store), rows)
        svc.close()
        svc = self.begin()
        work = self.entry(svc, "work")
        self.assertEqual((work["state"], work["week_left"]), ("reset", 100))

    def test_an_unused_profile_is_unknown_and_blocks_all_out(self):
        self.arrange(spare=True)
        CREDENTIAL_HITS.clear()
        CREDENTIAL_ARMED.set()
        self.addCleanup(CREDENTIAL_ARMED.clear)
        svc = self.begin([self.spare, self.work])
        support.post_reading(svc.address, reading_body(REFUSED))
        self.assertTrue(wait_until(lambda: self.entry(svc, "work")["state"] == "out"))  # the row lands before the fold
        capacity = self.capacity(svc)
        self.assertEqual({e["profile"]: e["state"] for e in capacity["profiles"]},
                         {"spare": "unknown", "work": "out"})
        self.assertIs(capacity["all_out"], False)
        self.assertNotEqual(json.loads(svc.view_bytes)["statement"]["sentence"],
                            view.ALL_OUT_SENTENCE)
        CREDENTIAL_ARMED.clear()
        self.assertEqual(CREDENTIAL_HITS, [])
        svc.close()
        svc = self.begin([self.work])
        self.assertIs(self.capacity(svc)["all_out"], True)

    def test_a_removed_profile_stops_counting_toward_capacity(self):
        self.arrange(spare=True)
        support.write_session(self.spare / "sessions", pid=os.getpid(), session_id="ses-2",
                              cwd=str(self.root), status="busy")
        svc = support.service(
            self, self.store, self.registry,
            session_dirs=[self.work / "sessions", self.spare / "sessions"],
            profile_dirs=[self.spare, self.work], clock=lambda: self.now[0],
            session_poll_seconds=3600)
        support.post_reading(svc.address, reading_body(REFUSED))
        support.post_reading(svc.address, reading_body(ALLOWED, "acc-2", "ses-2"))
        wait_rows(self.store, "capacity.reading", 2)
        self.assertEqual({e["profile"]: e["state"] for e in self.capacity(svc)["profiles"]},
                         {"spare": "ok", "work": "out"})
        self.assertIs(self.capacity(svc)["all_out"], False)
        shutil.rmtree(self.spare)
        svc.poll_sessions()
        capacity = self.capacity(svc)
        self.assertEqual([e["profile"] for e in capacity["profiles"]], ["work"])
        self.assertIs(capacity["all_out"], True)
        self.assertEqual(capacity["resumes_at"], datetime.fromtimestamp(
            RESET, timezone.utc).isoformat())

    def test_the_default_profile_dirs_are_every_profile_and_not_the_base(self):
        with tempfile.TemporaryDirectory() as raw:
            home, accounts = Path(raw) / "home", Path(raw) / "accounts"
            (home / ".claude").mkdir(parents=True)
            (accounts / "profiles/b").mkdir(parents=True)
            (accounts / "profiles/a/sessions").mkdir(parents=True)
            (accounts / "profiles/notes.txt").write_text("x")
            with mock.patch.dict(os.environ, {"HOME": str(home),
                                              "CLAUDE_ACCOUNTS_DIR": str(accounts)}):
                self.assertEqual(
                    service.default_profile_dirs(),
                    [accounts / "profiles/a", accounts / "profiles/b"])
            fallback = home / ".claude-accounts"
            (fallback / "profiles/c").mkdir(parents=True)
            environment = {k: v for k, v in os.environ.items() if k != "CLAUDE_ACCOUNTS_DIR"}
            environment["HOME"] = str(home)
            with mock.patch.dict(os.environ, environment, clear=True):
                self.assertEqual(service.default_profile_dirs(), [fallback / "profiles/c"])

    def test_a_refused_reading_appends_a_limit_stop(self):
        self.arrange()
        svc = self.begin()
        support.post_reading(svc.address, reading_body(REFUSED))
        [row] = wait_rows(self.store, "capacity.stop", 1)
        self.assertEqual(json.loads(row[4]), {"profile": "work", "window": "7d", "reset": RESET})
        self.assertEqual(self.entry(svc, "work")["state"], "out")

    def test_the_readings_route_refuses_what_the_hook_route_refuses(self):
        self.arrange()
        svc = self.begin()
        rows = support.log_rows(self.store)
        body = reading_body(ALLOWED)
        json_type = {"Content-Type": "application/json"}
        self.assertEqual(support.post_reading(
            svc.address, body, {**json_type, "Origin": "http://example.test"})[0], 403)
        self.assertEqual(support.post_reading(
            svc.address, body, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(support.post_reading(svc.address, body, host="evil.test")[0], 403)
        for headers, expected in (
                ({"Content-Length": str(service.MAX_READING_BYTES + 1)}, 413), ({}, 411)):
            connection = http.client.HTTPConnection(*svc.address, timeout=5)
            try:
                connection.putrequest("POST", service.READINGS_PATH)
                connection.putheader("Content-Type", "application/json")
                for name, value in headers.items():
                    connection.putheader(name, value)
                connection.endheaders(b"x" if headers else None)
                self.assertEqual(connection.getresponse().status, expected)
            finally:
                connection.close()
        status, response, _ = support.request(svc.address, "GET", service.READINGS_PATH)
        self.assertEqual((status, response["Allow"]), (405, "POST"))
        time.sleep(0.2)
        self.assertEqual(support.log_rows(self.store), rows)


class ProbeServiceTest(Case):
    """The service probes every listed profile and credits the reading to the profile it probed (#1009)."""

    def setUp(self):
        super().setUp()
        self.accounts = self.root / "accounts"
        self.work = self.accounts / "profiles/work"
        self.spare = self.accounts / "profiles/spare"
        self.work.mkdir(parents=True)
        self.spare.mkdir(parents=True)
        (self.spare / "sessions").mkdir()
        for directory in (self.work, self.spare):
            for name in CREDENTIAL_NAMES:
                (directory / name).write_text("cred-secret")
        self.proj = self.root / "proj"
        self.proj.mkdir()
        self.now = [NOW]
        support.write_registry(self.registry, [{"project_id": "owner/p00",
                                                "root": str(self.proj)}])
        support.write_session(self.work / "sessions", pid=os.getpid(), session_id="ses-1",
                              cwd=str(self.proj), status="busy")

    def begin(self, prober, dispatch=None, **kwargs):
        return support.service(
            self, self.store, self.registry,
            session_dirs=[self.work / "sessions", self.spare / "sessions"],
            profile_dirs=kwargs.pop("profile_dirs", [self.spare, self.work]),
            clock=lambda: self.now[0], session_poll_seconds=3600, prober=prober,
            probe_dispatch=(lambda job: job()) if dispatch is None else dispatch,
            probe_tick_seconds=kwargs.pop("probe_tick_seconds", 3600), **kwargs)

    def entry(self, svc, name):
        view = json.loads(svc.view_bytes)["capacity"]
        return next(e for e in view["profiles"] if e["profile"] == name)

    def recorder(self):
        seen = []
        return seen, lambda p: seen.append(p.profile)

    def test_a_probe_reading_of_a_profile_with_no_session_is_its_reading(self):
        def prober(p):
            if p.profile == "spare":
                svc.ingest_reading(reading_body(ALLOWED, "acc-5", p.session_id))

        svc = self.begin(prober)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            appended = svc.ingest_reading(reading_body(ALLOWED, "acc-5", str(uuid.uuid4())))
        self.assertEqual(appended, [])
        self.assertEqual(err.getvalue(), "console: reading_unattributed\n")
        self.assertEqual(self.entry(svc, "spare")["state"], "unknown")
        svc.ingest_reading(reading_body(ALLOWED, "acc-5", "ses-1"))
        paired = [json.loads(row[4]) for row in support.log_rows(self.store)
                  if row[2] == "capacity.reading"]
        self.assertEqual(paired[-1]["profile"], "work")
        self.now[0] = NOW + 30
        probes = svc.probe_round()
        self.assertEqual([p.profile for p in probes], ["spare", "work"])
        ids = [str(uuid.UUID(p.session_id)) for p in probes]
        self.assertEqual(len(set(ids)), 2)
        last = [json.loads(row[4]) for row in support.log_rows(self.store)
                if row[2] == "capacity.reading"][-1]
        self.assertEqual((last["profile"], last["session_id"]), ("spare", probes[0].session_id))
        spare = self.entry(svc, "spare")
        self.assertEqual((spare["state"], spare["week_left"]), ("ok", 58))

    def test_a_refused_probe_leaves_the_profile_out_with_its_reset(self):
        def prober(p):
            if p.profile == "spare":
                svc.ingest_reading(reading_body(REFUSED, "acc-6", p.session_id))
                raise probe.ProbeFailed("exited")

        svc = self.begin(prober)
        self.now[0] = NOW + 30
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc.probe_round()
        spare = self.entry(svc, "spare")
        self.assertEqual(spare["state"], "out")
        self.assertEqual(spare["out_until"], iso(RESET))
        stops = [json.loads(row[4]) for row in support.log_rows(self.store)
                 if row[2] == "capacity.stop"]
        self.assertEqual(stops, [{"profile": "spare", "window": "7d", "reset": RESET}])
        self.assertIn("console: probe_failed spare exited", err.getvalue().splitlines())

    def test_a_failed_probe_is_the_published_read_outcome_of_a_profile_with_no_reading(self):
        probes = []

        def prober(p):
            probes.append(p)
            raise probe.ProbeFailed("timed_out")

        held = []
        svc = self.begin(prober, dispatch=held.append, profile_dirs=[self.spare])
        self.assertEqual(self.entry(svc, "spare")["read"],
                         {"state": "not_run", "kind": None, "next_at": iso(NOW + 30)})
        self.now[0] = NOW + 30
        (started,) = svc.probe_round()
        self.assertEqual(self.entry(svc, "spare")["read"],
                         {"state": "running", "kind": None, "next_at": None})
        self.now[0] = NOW + 45
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            held[0]()
        self.assertEqual(err.getvalue().splitlines(), ["console: probe_failed spare timed_out"])
        self.assertEqual(self.entry(svc, "spare")["read"],
                         {"state": "failed", "kind": "timed_out", "next_at": iso(NOW + 30 + 600)})
        svc.ingest_reading(reading_body(ALLOWED, "acc-5", started.session_id))
        self.assertEqual(self.entry(svc, "spare")["state"], "ok")
        self.assertIsNone(self.entry(svc, "spare")["read"])

    def test_a_probe_that_returned_without_a_reading_is_not_a_read_yet_to_run(self):
        """Catches a completed probe published as "not_run", the state of an account whose first probe has yet to start (#2466)."""
        svc = self.begin(lambda p: None, profile_dirs=[self.spare])
        self.assertEqual(self.entry(svc, "spare")["read"]["state"], "not_run")
        self.now[0] = NOW + 30
        svc.probe_round()
        self.assertEqual(self.entry(svc, "spare")["state"], "unknown")
        self.assertIsNone(self.entry(svc, "spare")["read"])

    def test_a_dispatch_that_fails_leaves_no_probe_running_on_the_page(self):
        """Catches a failed dispatch that frees the marks without publishing: the page keeps saying "being read now" (#2466)."""
        def refuse(job):
            raise RuntimeError("can't start new thread")

        svc = self.begin(lambda p: None, dispatch=refuse, profile_dirs=[self.spare])
        self.now[0] = NOW + 30
        with self.assertRaises(RuntimeError):
            svc.probe_round()
        self.assertEqual(self.entry(svc, "spare")["read"]["state"], "not_run")

    def test_a_publish_that_fails_as_probes_start_leaves_no_profile_marked_in_flight(self):
        """Catches the running publish raising before dispatch and cleanup: the profile stays in flight and is never probed again (#2466)."""
        seen, prober = self.recorder()
        svc = self.begin(prober, profile_dirs=[self.spare])
        publish = svc._publish
        failing = [True]

        def flaky(**kwargs):
            if failing.pop(0) if failing else False:
                raise RuntimeError("publish failed")
            publish(**kwargs)

        svc._publish = flaky
        self.now[0] = NOW + 30
        with self.assertRaises(RuntimeError):
            svc.probe_round()
        self.now[0] = NOW + 630
        self.assertEqual([p.profile for p in svc.probe_round()], ["spare"])
        self.assertEqual(seen, ["spare"])

    def test_a_profile_recreated_under_a_removed_name_does_not_inherit_its_failed_read(self):
        """Catches a failure outliving its profile when the CLI removes it and recreates the name: the new account shows the old one's timeout (#2466)."""
        def prober(p):
            raise probe.ProbeFailed("timed_out")

        svc = self.begin(prober, profile_dirs=[self.spare])
        self.now[0] = NOW + 30
        with contextlib.redirect_stderr(io.StringIO()):
            svc.probe_round()
        self.assertEqual(self.entry(svc, "spare")["read"]["state"], "failed")
        shutil.rmtree(self.spare)
        svc.poll_sessions()
        self.spare.mkdir()
        for name in CREDENTIAL_NAMES:
            (self.spare / name).write_text("cred-secret")
        svc.poll_sessions()
        self.assertEqual(self.entry(svc, "spare")["read"]["state"], "not_run")

    def test_a_probe_is_never_a_session_on_the_page(self):
        ids = []

        def prober(p):
            if p.profile != "spare":
                return
            ids.append(p.session_id)
            for name in ("session start", "finished turn", "session end"):
                svc.ingest_hook(support.hook_body(
                    name, session_id=p.session_id, cwd=str(self.proj)))
            support.write_session(self.spare / "sessions", pid=os.getpid(),
                                  session_id=p.session_id, cwd=str(self.proj), status="busy")
            svc.ingest_reading(reading_body(ALLOWED, "acc-5", p.session_id))

        svc = self.begin(prober)
        CREDENTIAL_HITS.clear()
        CREDENTIAL_ARMED.set()
        self.addCleanup(CREDENTIAL_ARMED.clear)
        self.now[0] = NOW + 30
        svc.probe_round()
        svc.poll_sessions()
        CREDENTIAL_ARMED.clear()
        rows = support.log_rows(self.store)
        about = [row for row in rows if row[2].startswith("session.")
                 and json.loads(row[4]).get("session_id") == ids[0]]
        self.assertEqual(about, [])
        self.assertNotIn(ids[0], svc.view_bytes.decode())
        self.assertTrue([row for row in rows if row[2] == "session.seen"
                         and json.loads(row[4]).get("session_id") == "ses-1"])
        self.assertEqual(self.entry(svc, "spare")["state"], "ok")
        self.assertEqual(CREDENTIAL_HITS, [])

    def test_probes_run_every_ten_minutes_after_a_first_probe_soon_after_start(self):
        seen, prober = self.recorder()
        svc = self.begin(prober)
        rounds = []
        for offset in (29, 30, 629, 630):
            self.now[0] = NOW + offset
            rounds.append([p.profile for p in svc.probe_round()])
        self.assertEqual(rounds, [[], ["spare", "work"], [], ["spare", "work"]])
        self.assertEqual(len(seen), 4)

    def test_at_most_one_probe_per_profile_is_in_flight(self):
        queue = support.Queued()
        _, prober = self.recorder()
        svc = self.begin(prober, dispatch=queue)
        self.now[0] = NOW + 30
        self.assertEqual(len(svc.probe_round()), 2)
        self.assertEqual(len(queue.jobs), 2)
        self.now[0] = NOW + 700
        self.assertEqual(svc.probe_round(), [])
        self.assertEqual(len(queue.jobs), 2)
        queue.run_next()
        queue.run_next()
        self.assertEqual(len(svc.probe_round()), 2)

    def test_a_failing_probe_keeps_the_last_reading(self):
        def prober(p):
            if p.profile == "work":
                raise probe.ProbeFailed("timed_out")
            raise RuntimeError("leak-me")

        svc = self.begin(prober)
        svc.ingest_reading(reading_body(ALLOWED))
        before = self.entry(svc, "work")
        rows = support.log_rows(self.store)
        self.now[0] = NOW + 30
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc.probe_round()
        self.assertEqual(support.log_rows(self.store), rows)
        self.assertEqual(self.entry(svc, "work"), before)
        self.assertEqual(before["week_left"], 58)
        self.assertEqual(err.getvalue().splitlines(),
                         ["console: probe_failed spare RuntimeError",
                          "console: probe_failed work timed_out"])
        self.assertNotIn("leak-me", err.getvalue())
        self.now[0] = NOW + 630
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual([p.profile for p in svc.probe_round()], ["spare", "work"])

    def test_a_dispatch_that_fails_frees_every_undispatched_probe(self):
        calls = []

        def dispatch(job):
            calls.append(job)
            if len(calls) == 1:
                raise RuntimeError("can't start new thread")
            job()

        seen, prober = self.recorder()
        svc = self.begin(prober, dispatch=dispatch)
        self.now[0] = NOW + 30
        with self.assertRaises(RuntimeError):
            svc.probe_round()
        self.assertEqual((len(calls), seen), (1, []))
        self.now[0] = NOW + 630
        self.assertEqual([p.profile for p in svc.probe_round()], ["spare", "work"])
        self.assertEqual(seen, ["spare", "work"])

    def test_a_probe_session_is_remembered_for_the_last_256_probes(self):
        ids = []
        svc = self.begin(lambda p: ids.append(p.session_id), profile_dirs=[self.spare])
        for i in range(257):
            self.now[0] = NOW + 30 + 600 * i
            svc.probe_round()
        self.assertEqual(len(ids), 257)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            old = svc.ingest_reading(reading_body(ALLOWED, "acc-old", ids[0]))
        self.assertEqual(old, [])
        self.assertEqual(err.getvalue(), "console: reading_unattributed\n")
        new = svc.ingest_reading(reading_body(ALLOWED, "acc-new", ids[-1]))
        self.assertEqual(len(new), 1)
        last = [json.loads(row[4]) for row in support.log_rows(self.store)
                if row[2] == "capacity.reading"][-1]
        self.assertEqual(last["profile"], "spare")

    def test_a_batch_of_more_than_256_probes_is_attributed_while_it_runs(self):
        dirs = []
        for i in range(257):
            directory = self.accounts / f"profiles/p{i:03d}"
            directory.mkdir(parents=True)
            dirs.append(directory)
        queue = support.Queued()
        svc = self.begin(lambda p: svc.ingest_reading(
            reading_body(ALLOWED, f"acc-{p.profile}", p.session_id)),
            dispatch=queue, profile_dirs=dirs)
        self.now[0] = NOW + 30
        probes = svc.probe_round()
        self.assertEqual(len(probes), 257)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            while queue.jobs:
                queue.run_next()
        self.assertEqual(err.getvalue(), "")
        readings = [json.loads(row[4]) for row in support.log_rows(self.store)
                    if row[2] == "capacity.reading"]
        self.assertEqual(sorted(r["profile"] for r in readings), sorted(p.profile for p in probes))

    def test_closing_the_service_ends_a_probe_that_is_still_running(self):
        started = threading.Event()
        ended = threading.Event()

        def prober(p):
            started.set()
            p.stop.wait(30)
            ended.set()

        svc = support.service(
            self, self.store, self.registry, session_dirs=[self.work / "sessions"],
            profile_dirs=[self.work], clock=lambda: self.now[0], session_poll_seconds=3600,
            prober=prober, probe_tick_seconds=0.05)
        self.now[0] = NOW + 30
        self.assertTrue(started.wait(5))
        svc.close()
        self.assertTrue(ended.is_set())
        self.assertNotIn(service.PROBE_THREAD, [t.name for t in threading.enumerate()])

    def test_the_probe_loop_runs_rounds_on_its_thread(self):
        event = threading.Event()
        svc = self.begin(lambda p: event.set(), probe_tick_seconds=0.05)
        self.now[0] = NOW + 30
        self.assertTrue(event.wait(5))
        self.assertIn(service.PROBE_LOOP_THREAD, [t.name for t in threading.enumerate()])
        self.assertIsNotNone(svc)

    def test_without_a_prober_nothing_is_probed(self):
        svc = self.begin(None)
        self.now[0] = NOW + 30
        self.assertEqual(svc.probe_round(), [])
        self.assertNotIn(service.PROBE_LOOP_THREAD, [t.name for t in threading.enumerate()])


class SigninServiceTest(Case):
    """The service reads every listed profile's sign-in on the probe schedule (#1010)."""

    def setUp(self):
        super().setUp()
        self.accounts = self.root / "accounts"
        self.work = self.accounts / "profiles/work"
        self.spare = self.accounts / "profiles/spare"
        self.work.mkdir(parents=True)
        self.spare.mkdir(parents=True)
        (self.spare / "sessions").mkdir()
        self.proj = self.root / "proj"
        self.proj.mkdir()
        self.now = [NOW]
        self.answers = {}
        support.write_registry(self.registry, [{"project_id": "owner/p00",
                                                "root": str(self.proj)}])
        support.write_session(self.work / "sessions", pid=os.getpid(), session_id="ses-1",
                              cwd=str(self.proj), status="busy")

    def begin(self, reader, prober=None, dispatch=None, **kwargs):
        return support.service(
            self, self.store, self.registry,
            session_dirs=[self.work / "sessions", self.spare / "sessions"],
            profile_dirs=[self.spare, self.work],
            clock=lambda: self.now[0], session_poll_seconds=3600, signin_reader=reader,
            prober=prober, probe_dispatch=(lambda job: job()) if dispatch is None else dispatch,
            probe_tick_seconds=kwargs.pop("probe_tick_seconds", 3600), **kwargs)

    def read(self, one):
        answer = self.answers[one.profile]
        if isinstance(answer, Exception):
            raise answer
        return answer

    @staticmethod
    def ends(days):
        return iso(NOW + days * 86400)

    def rows(self):
        return [json.loads(r[4]) for r in support.log_rows(self.store)
                if r[2] == signin.READING]

    def view(self, svc):
        return json.loads(svc.view_bytes)

    def entry(self, svc, name):
        return next(e for e in self.view(svc)["capacity"]["profiles"] if e["profile"] == name)

    def asks(self, svc):
        return [i["key"] for i in self.view(svc)["inbox"]["open"] if i["reason"] == "signin"]

    def test_the_unprofiled_directory_is_not_an_account_though_it_has_readings(self):
        home = self.root / "home/.claude"
        support.write_session(home / "sessions", pid=os.getpid(), session_id="ses-home",
                              cwd=str(self.proj), status="busy")
        self.store.parent.mkdir(parents=True, exist_ok=True)
        log = EventLog(self.store)
        log.append(capacity.report_entries(
            capacity.parse_report(json.loads(reading_body(ALLOWED, "acc-0", "ses-0"))),
            "default"))
        log.append([signin.entry("default", signin.Status("signed_out", None))])
        log.close()
        svc = support.service(
            self, self.store, self.registry,
            session_dirs=[home / "sessions", self.work / "sessions"],
            profile_dirs=[home, self.spare, self.work],
            clock=lambda: self.now[0], session_poll_seconds=3600)
        svc.poll_sessions()
        view = json.loads(svc.view_bytes)
        self.assertEqual([e["profile"] for e in view["capacity"]["profiles"]],
                         ["spare", "work"])
        self.assertEqual(svc.profiles, frozenset({"spare", "work"}))
        self.assertEqual(self.asks(svc), [])
        self.assertIn("ses-home", listed(svc))
        rows = support.log_rows(self.store)
        self.assertEqual(
            [json.loads(r[4])["profile"] for r in rows if r[2] == "capacity.reading"],
            ["default"])
        self.assertEqual(
            [json.loads(r[4])["profile"] for r in rows if r[2] == signin.READING],
            ["default"])

    def test_no_probe_or_sign_in_reading_runs_under_the_unprofiled_directory(self):
        home = self.root / "home/.claude"
        home.mkdir(parents=True)
        read, probed = [], []
        svc = support.service(
            self, self.store, self.registry, session_dirs=[self.work / "sessions"],
            profile_dirs=[home, self.spare, self.work],
            clock=lambda: self.now[0], session_poll_seconds=3600,
            signin_reader=lambda one: (read.append(one.profile),
                                       signin.Status("signed_in", None))[1],
            prober=lambda one: probed.append(one.profile),
            probe_dispatch=lambda job: job(), probe_tick_seconds=3600)
        svc.poll_sessions()
        self.now[0] = NOW + 30
        probes = svc.probe_round()
        self.assertEqual([p.profile for p in probes], ["spare", "work"])
        self.assertEqual(read, ["spare", "work"])
        self.assertEqual(probed, ["spare", "work"])
        self.assertNotIn("default", [row["profile"] for row in self.rows()])

    def test_each_round_reads_every_profiles_sign_in_and_logs_only_changes(self):
        self.answers = {"spare": signin.Status("signed_out", None),
                        "work": signin.Status("signed_in", self.ends(10))}
        svc = self.begin(self.read)
        self.now[0] = NOW + 30
        svc.probe_round()
        self.assertEqual(self.rows(), [
            {"profile": "spare", "state": "signed_out", "ends_at": None,
             "account": None, "account_seq": 0},
            {"profile": "work", "state": "signed_in", "ends_at": self.ends(10),
             "account": None, "account_seq": 0}])
        self.assertEqual(self.entry(svc, "work")["signin"]["days_left"], 9)
        self.now[0] = NOW + 630
        svc.probe_round()
        self.assertEqual(len(self.rows()), 2)
        svc.close()
        again = self.begin(self.read)
        self.assertEqual([self.entry(again, n)["signin"]["state"] for n in ("spare", "work")],
                         ["signed_out", "signed_in"])

    def test_a_signed_out_profile_or_one_ending_within_three_days_is_one_inbox_item(self):
        self.answers = {"spare": signin.Status("signed_out", None),
                        "work": signin.Status("signed_in", self.ends(2))}
        svc = self.begin(self.read)
        self.now[0] = NOW + 30
        svc.probe_round()
        self.assertEqual(self.asks(svc), ["signin/spare", "signin/work"])
        self.assertEqual(self.view(svc)["statement"]["inbox_items"], 2)
        self.answers = {"spare": signin.Status("signed_in", self.ends(30)),
                        "work": signin.Status("signed_in", self.ends(30))}
        self.now[0] = NOW + 630
        svc.probe_round()
        self.assertEqual(self.asks(svc), [])
        self.assertEqual(self.view(svc)["statement"]["inbox_items"], 0)

    def test_a_sign_in_unchanged_past_the_retention_window_is_still_known(self):
        log_clock = clocks(self.now)["log_clock"]
        self.answers = {"spare": signin.Status("signed_out", None),
                        "work": signin.Status("signed_in", self.ends(200))}
        svc = self.begin(self.read, log_clock=log_clock)
        self.now[0] = NOW + 30
        svc.probe_round()
        self.now[0] = NOW + 91 * 86400
        svc.probe_round()
        self.assertEqual(len(self.rows()), 2)
        self.assertGreaterEqual(svc.retain(), 0)
        self.assertEqual([self.entry(svc, n)["signin"]["state"] for n in ("spare", "work")],
                         ["signed_out", "signed_in"])
        self.assertEqual(self.asks(svc), ["signin/spare"])
        svc.close()
        again = self.begin(self.read, log_clock=log_clock)
        self.assertEqual([self.entry(again, n)["signin"]["state"] for n in ("spare", "work")],
                         ["signed_out", "signed_in"])
        self.assertEqual(self.asks(again), ["signin/spare"])

    def test_a_failing_or_unreadable_status_is_unknown_and_asks_nothing(self):
        self.answers = {"spare": signin.Status("signed_out", None),
                        "work": signin.Status("signed_in", self.ends(30))}
        svc = self.begin(self.read)
        self.now[0] = NOW + 30
        svc.probe_round()
        self.assertEqual(self.asks(svc), ["signin/spare"])
        self.answers = {"spare": signin.StatusFailed("unreadable"),
                        "work": signin.StatusFailed("exited")}
        self.now[0] = NOW + 630
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc.probe_round()
        self.assertEqual([self.entry(svc, n)["signin"]["state"] for n in ("spare", "work")],
                         ["unknown", "unknown"])
        self.assertEqual(self.asks(svc), [])
        self.assertIn("console: signin_unknown spare unreadable", err.getvalue().splitlines())
        self.assertIn("console: signin_unknown work exited", err.getvalue().splitlines())
        self.answers["work"] = RuntimeError("leak-me")
        self.now[0] = NOW + 1230
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc.probe_round()
        self.assertIn("console: signin_unknown work RuntimeError", err.getvalue().splitlines())
        self.assertNotIn("leak-me", err.getvalue())

    def test_sign_in_is_read_on_the_probe_schedule_before_the_probe(self):
        calls = []
        self.answers = {"spare": signin.Status("signed_out", None),
                        "work": signin.Status("signed_out", None)}

        def reader(one):
            calls.append(("signin", one.profile))
            return self.read(one)

        svc = self.begin(reader, prober=lambda one: calls.append(("probe", one.profile)))
        rounds = []
        for offset in (29, 30, 629, 630):
            self.now[0] = NOW + offset
            rounds.append([p.profile for p in svc.probe_round()])
        self.assertEqual(rounds, [[], ["spare", "work"], [], ["spare", "work"]])
        once = [("signin", "spare"), ("probe", "spare"), ("signin", "work"), ("probe", "work")]
        self.assertEqual(calls, once + once)

    def test_a_probe_worker_is_listed_only_once_started_and_none_starts_after_the_stop(self):
        listed_unstarted = []
        start = threading.Thread.start

        def checked(thread):
            if thread.name == service.PROBE_THREAD:
                listed_unstarted.append(thread in svc._probe_workers)
            return start(thread)

        svc = self.begin(None, dispatch=None)
        done, ran = threading.Event(), []
        with mock.patch.object(threading.Thread, "start", checked):
            svc._on_probe_thread(done.set)
            self.assertTrue(done.wait(5))
            self.assertEqual(listed_unstarted, [False])
            self.assertEqual(len(svc._probe_workers), 1)
            svc._probe_workers[0].join()
            svc._stop.set()
            svc._on_probe_thread(lambda: ran.append(1))
        # Still one start, one listed worker: the job after the stop ran in the caller.
        self.assertEqual((ran, len(svc._probe_workers), listed_unstarted), ([1], 1, [False]))

    def test_a_reader_without_a_prober_still_has_rounds(self):
        self.answers = {"spare": signin.Status("signed_out", None),
                        "work": signin.Status("signed_out", None)}
        svc = self.begin(self.read)
        self.now[0] = NOW + 30
        self.assertEqual([p.profile for p in svc.probe_round()], ["spare", "work"])

    def signin_world(self, dispatch=None, prober=True):
        """A service whose sign-in runner is a stub: `end_run(profile, end, code)` ends `profile`'s run."""
        runs = []
        calls = []
        self.reads = reads = []

        def factory(on_end):
            def start(profile):
                runs.append(profile)
                return types.SimpleNamespace(fresh=True, run=len(runs))
            self.end_run = lambda profile, end="exited", code=0: on_end(
                profile, len(runs), end, code)
            return types.SimpleNamespace(running=lambda: frozenset(), start=start,
                                         wait_link=lambda profile: None, close=lambda: None,
                                         expire=lambda: [])

        def reader(one):
            reads.append(one.profile)
            return self.read(one)

        self.answers = {"spare": signin.Status("signed_out", None),
                        "work": signin.Status("signed_out", None)}
        if prober is True:
            prober = lambda one: calls.append(one.profile)
        svc = self.begin(reader, prober=prober or None, dispatch=dispatch, signin_runs=factory)
        self.now[0] = NOW + 30
        svc.probe_round()
        calls.clear()
        reads.clear()
        return svc, calls

    def test_a_sign_in_that_ends_signed_in_takes_the_allowance_at_once_and_restarts_its_round(self):
        svc, calls = self.signin_world()
        self.now[0] = NOW + 100
        svc.start_signin("work")
        self.now[0] = NOW + 400
        self.answers["work"] = signin.Status("signed_in", None)
        self.end_run("work")
        self.assertEqual(calls, ["work"])
        # The round is counted from the end of the sign-in, at +400, not from its start at +100.
        self.now[0] = NOW + 400 + 599
        self.assertEqual([p.profile for p in svc.probe_round()], ["spare"])
        self.now[0] = NOW + 400 + 600
        self.assertEqual([p.profile for p in svc.probe_round()], ["work"])

    def test_the_allowance_probe_after_a_sign_in_does_not_read_the_status_again(self):
        svc, calls = self.signin_world()
        self.now[0] = NOW + 100
        svc.start_signin("work")
        self.answers["work"] = signin.Status("signed_in", None)
        self.end_run("work")
        self.assertEqual(calls, ["work"])
        self.assertEqual(self.reads, ["work"])

    def test_a_sign_in_that_ends_signed_in_without_a_prober_starts_no_probe(self):
        """Guard, not a fix: a host with no prober starts no allowance probe when a sign-in ends signed in (issue 2465, second acceptance criterion)."""
        queue = support.Queued()
        svc, _ = self.signin_world(dispatch=queue, prober=False)
        while queue.jobs:
            queue.run_next()
        svc.start_signin("work")
        self.answers["work"] = signin.Status("signed_in", None)
        self.end_run("work")
        self.assertEqual(queue.jobs, [])

    def test_the_probe_after_a_sign_in_is_reserved_with_the_end_row(self):
        """Catches a probe reserved in a later lock hold than the end row, or never (issue 2465): the base reserves none, so the hold that appends the end row releases with the profile not in flight."""
        queue = support.Queued()
        svc, _ = self.signin_world(dispatch=queue)
        while queue.jobs:
            queue.run_next()
        svc.start_signin("work")
        ended = []
        released = []
        append, lock = svc.log.append, svc._ingest

        class Watched:
            def __enter__(self):
                return lock.__enter__()

            def __exit__(self, *exc):
                if ended:
                    released.append("work" in svc._probing)
                return lock.__exit__(*exc)

        svc._ingest = Watched()
        svc.log.append = lambda rows: (
            ended.extend(r for r in rows if r[0] == "signin.ended"), append(rows))[1]
        self.answers["work"] = signin.Status("signed_in", None)
        self.end_run("work")
        # The lock hold that appends the end row is the first one released after it: the profile
        # is already marked in flight then, so no other thread sees the end without the probe.
        self.assertEqual(released[:1], [True])

    def test_a_sign_in_that_does_not_end_signed_in_takes_no_allowance(self):
        """Guard, not a fix: a sign-in that ends failed, timed out or cancelled must trigger no extra allowance probe (issue 2465, second acceptance criterion)."""
        svc, calls = self.signin_world()
        self.now[0] = NOW + 100
        for end, code, state in (("exited", 1, "signed_in"), ("exited", 0, "signed_out"),
                                 ("timed_out", None, "signed_in"), ("cancelled", None, "signed_in")):
            with self.subTest(end=end, code=code, state=state):
                svc.start_signin("work")
                self.answers["work"] = signin.Status(state, None)
                self.end_run("work", end, code)
                self.assertEqual(calls, [])

    def test_a_sign_in_that_ends_while_its_profile_is_probed_does_not_double_the_probe(self):
        """Guard, not a fix: a sign-in that ends signed in while its profile's probe is in flight must not start a second probe (issue 2465, second acceptance criterion)."""
        queue = support.Queued()
        svc, calls = self.signin_world(dispatch=queue)
        while queue.jobs:
            queue.run_next()
        calls.clear()
        self.now[0] = NOW + 700
        self.assertEqual([p.profile for p in svc.probe_round()], ["spare", "work"])
        self.assertEqual(len(queue.jobs), 2)
        svc.start_signin("work")
        self.answers["work"] = signin.Status("signed_in", None)
        self.end_run("work")
        self.assertEqual(len(queue.jobs), 2)
        queue.run_next()
        queue.run_next()
        self.assertEqual(sorted(calls), ["spare", "work"])

    def test_a_probe_failing_after_a_sign_in_names_no_colleague_profile(self):
        """Catches a probe_failed line naming a colleague's profile, after a sign-in or in a round (#1343, #2465)."""
        def failing(one):
            if one.profile == "work":
                raise probe.ProbeFailed("exited")
            raise RuntimeError("boom")

        svc, _ = self.signin_world(prober=failing)
        svc.start_signin("work")
        svc._account_owners = {"work": "guest"}
        self.answers["work"] = signin.Status("signed_in", None)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.end_run("work")
            self.now[0] = NOW + 700
            svc.probe_round()
        self.assertEqual(sorted(err.getvalue().splitlines()),
                         ["console: probe_failed exited", "console: probe_failed exited",
                          "console: probe_failed spare RuntimeError"])

    def test_a_failed_dispatch_after_a_sign_in_wakes_the_removal_that_waits_for_the_probe(self):
        """Catches a reserved post-sign-in probe freed without waking `_idle`: a removal would wait out its drain (#2465)."""
        waiting, waiters, armed, reached = threading.Event(), [], [], []

        def predicate():
            if "work" in svc._probing:
                waiting.set()
                return False
            return True

        def waiter():
            with svc._ingest:
                svc._idle.wait_for(predicate)

        def refuse(job):
            if not armed:
                return job()
            waiters.append(threading.Thread(target=waiter, daemon=True))
            waiters[0].start()
            reached.append(waiting.wait(5))
            raise OSError("no thread")

        svc, _ = self.signin_world(dispatch=refuse)
        svc.start_signin("work")
        self.answers["work"] = signin.Status("signed_in", None)
        armed.append(1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.end_run("work")
        # The waiter has no timeout of its own: only a notification ends its wait, and the join's
        # limit only detects a hang.
        waiters[0].join(10)
        stuck = waiters[0].is_alive()
        if stuck:
            with svc._ingest:
                svc._idle.notify_all()
            waiters[0].join(5)
        # Asserted here, not in the dispatcher: the service would take an assertion raised there for a dispatch failure.
        self.assertEqual(reached, [True])
        self.assertFalse(stuck)

    def test_a_probe_dispatch_failing_after_a_sign_in_escapes_no_thread_name(self):
        """Catches a failed post-sign-in dispatch escaping the watcher thread: the default thread excepthook prints its name, `console-signin-<profile>`, naming a colleague's profile (#2465)."""
        def refuse(job):
            if armed:
                raise OSError("no thread")
            return job()

        armed = []
        svc, _ = self.signin_world(dispatch=refuse)
        svc.start_signin("work")
        svc._account_owners = {"work": "guest"}
        self.answers["work"] = signin.Status("signed_in", None)
        armed.append(1)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.end_run("work")
        self.assertEqual(err.getvalue().splitlines(), ["console: probe_failed OSError"])
        self.assertNotIn("work", svc._probing)

    def test_a_failed_dispatch_after_a_sign_in_names_no_profile_a_removal_has_since_cleared(self):
        """Catches the failure line asking, after the dispatch freed its mark, whether the profile is a colleague's: a removal that finishes in between has cleared that, and the line would name the profile (#2465)."""
        def refuse(job):
            if armed:
                raise OSError("no thread")
            return job()

        armed = []
        svc, _ = self.signin_world(dispatch=refuse)
        svc.start_signin("work")
        svc._account_owners = {"work": "guest"}
        retire = svc._retire_probe

        def retired_then_removed(one):
            retire(one)
            svc._account_owners.pop(one.profile, None)

        svc._retire_probe = retired_then_removed
        self.answers["work"] = signin.Status("signed_in", None)
        armed.append(1)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.end_run("work")
        self.assertEqual(err.getvalue().splitlines(), ["console: probe_failed OSError"])

    def test_close_waits_for_a_probe_worker_it_started_before_the_worker_is_listed(self):
        """Guard, not a fix: `close` already joined every probe worker it started, even one not yet listed; this pins that for the sign-in probe (issue 2465)."""
        gate, at_lock, joined, closers = threading.Event(), threading.Event(), threading.Event(), []
        start = threading.Thread.start

        class Counted:
            """The service's lock, noting the closer going for it, before it can hold it."""
            def __init__(self, lock):
                self.lock = lock

            def __enter__(self):
                if closers and threading.current_thread() is closers[0]:
                    at_lock.set()
                return self.lock.__enter__()

            def __exit__(self, *exc):
                return self.lock.__exit__(*exc)

        def checked(thread):
            start(thread)
            if thread.name == service.PROBE_THREAD:
                join = thread.join

                def spied(*args, **kwargs):
                    joined.set()
                    return join(*args, **kwargs)

                thread.join = spied
                closer = threading.Thread(target=svc.close)
                closers.append(closer)
                start(closer)
                # Held until the closer is at the lock this call holds: its read of the worker list
                # comes after, so the worker must be listed by the time it is read.
                self.assertTrue(at_lock.wait(5))

        svc = self.begin(None, dispatch=None)
        svc._ingest = Counted(svc._ingest)
        self.addCleanup(gate.set)
        with mock.patch.object(threading.Thread, "start", checked):
            svc._on_probe_thread(gate.wait)
        self.assertTrue(joined.wait(5))
        self.assertTrue(closers[0].is_alive())
        gate.set()
        closers[0].join(5)
        self.assertFalse(closers[0].is_alive())

    def test_without_a_reader_or_a_prober_nothing_is_read(self):
        svc = self.begin(None)
        self.now[0] = NOW + 30
        self.assertEqual(svc.probe_round(), [])
        self.assertEqual(self.rows(), [])

    def test_the_console_gives_the_service_the_linux_sign_in_reader(self):
        kwargs = {}

        def fake(*args, **given):
            kwargs.update(given)
            raise TokenError("x")

        with mock.patch.object(console_module.service, "ConsoleService", fake), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(console_module.main([]), 1)
        self.assertIs(kwargs["signin_reader"], signin.reader_for(sys.platform))

    def test_the_console_gives_the_service_the_linux_sign_in_runs(self):
        kwargs = {}

        def fake(*args, **given):
            kwargs.update(given)
            raise TokenError("x")

        with mock.patch.object(console_module.service, "ConsoleService", fake), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(console_module.main([]), 1)
        self.assertIs(kwargs["signin_runs"], signin_run.runs_for(sys.platform))

    def test_a_reader_without_a_prober_reads_on_the_loop_thread(self):
        event = threading.Event()

        def reader(one):
            event.set()
            return signin.Status("signed_out", None)

        svc = self.begin(reader, probe_tick_seconds=0.05)
        self.now[0] = NOW + 30
        self.assertTrue(event.wait(5))
        deadline = time.time() + 5
        while not self.rows() and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.rows())
        self.assertIsNotNone(svc)


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


class ReadFleetTest(Case):
    def read(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return register.read_fleet(self.registry), err.getvalue()

    def test_only_a_valid_registry_is_a_reading(self):
        self.assertEqual(self.read(), (None, ""))
        self.registry.parent.mkdir(parents=True)
        self.registry.write_bytes(b"{not json")
        entries, err = self.read()
        self.assertIsNone(entries)
        self.assertTrue(err.startswith("console: registry_unreadable"), err)
        self.registry.write_text(
            json.dumps({"schema_version": 1, "projects": [{"project_id": "x"}]}))
        entries, err = self.read()
        self.assertIsNone(entries)
        self.assertTrue(err.startswith("console: registry_unreadable"), err)
        support.write_registry(self.registry, [])
        self.assertEqual(self.read(), ([], ""))
        items = support.entries(2)
        support.write_registry(self.registry, items)
        self.assertEqual(self.read(), (items, ""))


T0 = 1_767_225_600.0
LONG_AGO = "2026-01-01T00:00:00.000000+00:00"


def clocks(now):
    """The service clock and the log clock, both reading the one-element list `now`."""
    return {"clock": lambda: now[0],
            "log_clock": lambda: datetime.fromtimestamp(now[0], timezone.utc).isoformat(
                timespec="microseconds")}


def look(svc):
    return support.post_page(svc.address, "/api/looked", {
        "Origin": f"http://127.0.0.1:{svc.address[1]}", "X-Console-Token": svc.page_token})


def digest_of(svc):
    return json.loads(svc.view_bytes)["digest"]


def append_old(store, kind):
    log = EventLog(store, clock=lambda: LONG_AGO)
    try:
        log.append([(kind, None, {})])
    finally:
        log.close()


class LastLookedTest(Case):
    def test_the_last_look_is_returned_to_a_second_client(self):
        svc = self.start(support.entries(1))
        self.assertEqual(look(svc)[0], 204)
        at = [row[1] for row in support.log_rows(self.store) if row[2] == "page.looked"][0]
        _, _, body = support.request(svc.address, "GET", "/api/state")
        self.assertEqual(json.loads(body)["digest"]["since"], at)
        self.assertIs(json.loads(body)["digest"]["first_visit"], False)
        svc.close()
        second = support.service(self, self.store, self.registry)
        self.assertEqual(digest_of(second)["since"], at)

    def test_a_first_visit_shows_an_empty_eight_hour_digest(self):
        svc = self.start(support.entries(1))
        _, _, body = support.request(svc.address, "GET", "/api/state")
        self.assertEqual(json.loads(body)["digest"], {
            "since": None, "first_visit": True, "recent": [], "earlier": [], "omitted": 0})

    def test_a_limit_stop_after_the_look_is_in_the_digest(self):
        svc = self.start(support.entries(1), repo_of=lambda cwd: "/srv/p00")
        self.assertEqual(look(svc)[0], 204)
        svc.ingest_hook(support.hook_body("failed turn on a usage limit"))
        recent = digest_of(svc)["recent"]
        self.assertEqual([m["kind"] for m in recent], ["limit_stop"])
        self.assertEqual(recent[0]["sentence"], "A session in owner/p00 stopped on a usage limit.")

    def test_the_clock_alone_keeps_the_view_bytes(self):
        now = [T0]
        svc = self.start(support.entries(1), digest_seconds=3600, **clocks(now))
        view, version = svc.view_bytes, svc.version
        now[0] = T0 + 3600
        svc._publish()
        self.assertEqual((svc.view_bytes, svc.version), (view, version))
        svc.expire_digest()
        self.assertEqual((svc.view_bytes, svc.version), (view, version))


class DigestExpiryTest(Case):
    def start_at(self, now, **kwargs):
        return self.start(support.entries(1), repo_of=lambda cwd: "/srv/p00",
                          **clocks(now), **kwargs)

    def test_a_first_visit_moment_leaves_after_eight_hours_without_events(self):
        now = [T0]
        svc = self.start_at(now, digest_seconds=3600)
        svc.ingest_hook(support.hook_body("failed turn on a usage limit"))
        self.assertEqual([m["kind"] for m in digest_of(svc)["recent"]], ["limit_stop"])
        version = svc.version
        now[0] = T0 + 8 * 3600 + 1
        svc.expire_digest()
        self.assertEqual(digest_of(svc)["recent"], [])
        self.assertIs(digest_of(svc)["first_visit"], True)
        self.assertEqual(svc.version, version + 1)
        _, _, body = support.request(svc.address, "GET", "/api/state")
        self.assertEqual(body, svc.view_bytes)

    def test_the_digest_thread_expires_moments(self):
        now = [T0]
        svc = self.start_at(now, digest_seconds=0.05)
        svc.ingest_hook(support.hook_body("failed turn on a usage limit"))
        self.assertEqual(len(digest_of(svc)["recent"]), 1)
        now[0] = T0 + 8 * 3600 + 1

        def emptied():
            _, _, body = support.request(svc.address, "GET", "/api/state")
            return json.loads(body)["digest"]["recent"] == []

        self.assertTrue(wait_until(emptied))


class RegistrationFoldServiceTest(Case):
    """The page's registration folds back when its project is unregistered (#1334)."""

    def registration(self, svc):
        _, _, body = support.request(svc.address, "GET", "/api/state")
        return json.loads(body)["registration"]

    def seed(self, rows, clock=None):
        log = event_log.EventLog(self.store, **({} if clock is None else {"clock": clock}))
        try:
            log.append(rows)
        finally:
            log.close()

    def rows(self):
        y_srv = register.dismissed(register.failed("/srv/y", "failed"))
        r_srv = {**register.failed("/srv/p00", "failed"), "project_id": "owner/p00",
                 "result": "registered", "note": None}
        return register.ended(y_srv), register.ended(r_srv)

    def test_an_unregistered_project_gives_the_page_back_its_previous_registration(self):
        self.seed(list(self.rows()))
        svc = self.start(support.entries(1))
        self.assertIsNone(self.registration(svc))
        support.write_registry(self.registry, [])
        svc.refresh()
        shown = self.registration(svc)
        self.assertEqual(shown["root"], "/srv/y")
        self.assertEqual(shown["note"], register.LATER_NOTE)
        svc.close()
        svc = self.start()
        again = self.registration(svc)
        self.assertEqual(again["root"], shown["root"])
        self.assertEqual(again["at"], shown["at"])

    def test_a_retention_pass_rebuilds_the_chain(self):
        def iso(t):
            return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="microseconds")

        y_row, r_row = self.rows()
        self.seed([y_row], lambda: iso(T0))
        self.seed([r_row], lambda: iso(T0 + 60 * 86400))
        now = [T0 + 60 * 86400]
        svc = self.start(support.entries(1), retention_seconds=86400, **clocks(now))
        now[0] = T0 + 95 * 86400
        removed = svc.retain()
        support.write_registry(self.registry, [])
        svc.refresh()
        running = self.registration(svc)
        svc.close()
        second = support.service(self, self.store, self.registry, **clocks(now))
        restarted = self.registration(second)
        self.assertGreaterEqual(removed, 1)
        self.assertIsNone(running)
        self.assertIsNone(restarted)


class RetentionServiceTest(Case):
    def probes(self):
        return [row for row in support.log_rows(self.store) if row[2] == "probe"]

    def test_construction_removes_events_older_than_90_days(self):
        append_old(self.store, "probe")
        self.start()
        self.assertEqual(self.probes(), [])

    def test_the_retention_thread_runs_every_period(self):
        self.start(retention_seconds=0.05)
        append_old(self.store, "probe")
        self.assertTrue(wait_until(lambda: not self.probes()))

    def test_a_pass_that_removes_the_last_look_matches_a_restart(self):
        now = [T0]
        svc = self.start(support.entries(1), retention_seconds=86400, **clocks(now))
        self.assertEqual(look(svc)[0], 204)
        self.assertEqual(digest_of(svc)["since"], LONG_AGO)
        now[0] = T0 + 91 * 86400
        removed = svc.retain()
        running = digest_of(svc)
        svc.close()
        second = support.service(self, self.store, self.registry, **clocks(now))
        restarted = digest_of(second)
        self.assertGreaterEqual(removed, 1)
        self.assertEqual(running, restarted)
        self.assertIsNone(running["since"])
        self.assertIs(running["first_visit"], True)

    def test_a_pass_that_removes_an_unanswered_item_matches_a_restart_once_it_is_answered(self):
        now = [T0]
        unanswered = {"key": "octo/p00#7/1", "project_id": "owner/p00", "repo": "octo/p00",
                      "issue": 7, "comment_id": 1, "url": "https://example.test/7",
                      "reason": "conflict", "question": "Which base?", "questions": [],
                      "items": [], "answered": False, "held_work": 1}
        current = [unanswered]
        svc = self.start(support.entries(1), retention_seconds=86400,
                         tracker=lambda project_id, slug, *, cancelled: [current[0]],
                         slug_of=lambda root: "octo/p00", activity=lambda root: now[0],
                         **clocks(now))
        svc.poll_tracker()
        self.assertEqual([m["kind"] for m in digest_of(svc)["recent"]], ["inbox_appeared"])
        now[0] = T0 + 91 * 86400
        self.assertGreaterEqual(svc.retain(), 1)
        svc.poll_tracker()
        current[0] = {**unanswered, "answered": True}
        svc.poll_tracker()
        running = digest_of(svc)
        svc.close()
        second = support.service(self, self.store, self.registry, **clocks(now))
        self.assertEqual(running, digest_of(second))
        self.assertEqual([m["kind"] for m in running["recent"]],
                         ["inbox_answered", "inbox_appeared"])

    def test_close_joins_the_background_threads(self):
        svc = self.start()
        names = {t.name for t in threading.enumerate()}
        self.assertLessEqual({service.RETENTION_THREAD, service.DIGEST_THREAD}, names)
        svc.close()
        names = {t.name for t in threading.enumerate()}
        self.assertNotIn(service.RETENTION_THREAD, names)
        self.assertNotIn(service.DIGEST_THREAD, names)


class WaitClockTest(Case):
    def test_a_fast_host_clock_does_not_end_a_wait(self):
        now = [datetime(2030, 1, 1, tzinfo=timezone.utc).timestamp()]
        waiting = {"key": "octo/p00#7/wait/1/0", "project_id": "owner/p00", "repo": "octo/p00",
                   "issue": 7, "comment_id": 1, "url": "https://example.test/7", "reason": "verify-wait",
                   "kind": "waiting", "question": "Read the hourly rows.", "questions": [], "items": [],
                   "answers": [], "answered": False, "held_work": 1,
                   "wait": {"reason": "not_before", "until": "2026-11-18T10:00:00+00:00",
                            "what": "Read the hourly rows."}}
        current = [waiting]
        svc = self.start(support.entries(1),
                         tracker=lambda project_id, slug, *, cancelled: [current[0]],
                         slug_of=lambda root: "octo/p00", activity=lambda root: now[0], **clocks(now))
        svc.poll_tracker()
        shown = json.loads(svc.view_bytes)
        self.assertEqual(shown["statement"]["inbox_items"], 0)
        self.assertEqual(shown["inbox"]["open"], [])
        wait = shown["entries"][0]["waits"][0]
        self.assertEqual((wait["until"], wait["text"]), ("2026-11-18T10:00:00+00:00", "Read the hourly rows."))
        current[0] = {**waiting, "wait": {"reason": "due", "until": None, "what": "Read the hourly rows."}}
        svc.poll_tracker()
        shown = json.loads(svc.view_bytes)
        self.assertEqual(shown["entries"][0]["waits"][0]["text"], "Due now: the next check that it works in real use asks you here")
        self.assertEqual(shown["statement"]["inbox_items"], 0)
        svc.close()

    def test_a_wait_survives_retention_and_its_project_is_still_polled_once_idle(self):
        now = [T0]
        last = [T0]
        item = {"key": "octo/p00#7/wait/1/0", "project_id": "owner/p00", "repo": "octo/p00",
                "issue": 7, "comment_id": 1, "url": "https://example.test/7", "reason": "verify-wait",
                "kind": "waiting", "question": "Read the hourly rows.", "questions": [], "items": [],
                "answers": [], "answered": False, "held_work": 1, "blocking": [],
                "wait": {"reason": "not_before", "until": "2030-01-01T00:00:00+00:00",
                         "what": "Read the hourly rows."}}
        calls = []
        current = [item]

        def tracker(project_id, slug, *, cancelled):
            calls.append(project_id)
            return [current[0]]

        svc = self.start(support.entries(1), retention_seconds=86400, tracker=tracker,
                         slug_of=lambda root: "octo/p00", activity=lambda root: last[0], **clocks(now))
        svc.poll_tracker()
        now[0] = T0 + 91 * 86400
        svc.retain()
        before = len(calls)
        svc.poll_tracker()
        self.assertEqual(len(calls), before + 1)
        self.assertEqual(json.loads(svc.view_bytes)["entries"][0]["waits"][0]["text"], "Read the hourly rows.")
        current[0] = {k: v for k, v in item.items() if k != "wait"}
        svc.poll_tracker()
        now[0] = T0 + 183 * 86400
        svc.retain()
        before = len(calls)
        svc.poll_tracker()
        self.assertEqual(len(calls), before)
        svc.close()

    def test_a_not_due_check_does_not_park_its_sprint_as_waiting_on_the_owner(self):
        now = [datetime(2026, 11, 16, tzinfo=timezone.utc).timestamp()]
        item = {"key": "octo/p00#7/wait/1/0", "project_id": "owner/p00", "repo": "octo/p00",
                "issue": 7, "comment_id": 1, "url": "https://example.test/7", "reason": "verify-wait",
                "kind": "waiting", "question": "Read the hourly rows.", "questions": [], "items": [],
                "answers": [], "answered": False, "held_work": 1,
                "wait": {"reason": "not_before", "until": "2026-11-18T10:00:00+00:00",
                         "what": "Read the hourly rows."}}
        current = [item]
        svc = self.start(support.entries(1),
                         tracker=lambda project_id, slug, *, cancelled: [current[0]],
                         slug_of=lambda root: "octo/p00", activity=lambda root: now[0], **clocks(now))
        sid = svc.state_goal("owner/p00", "make the importer resumable")
        secret = sprints.read_secret(self.store.with_name(sprints.SECRETS_DIR), sid)
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p00", sid, 1)
        svc.send_report(sid, secret, {
            "status": "one slice is queued", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/milestone/3",
            "issues": [{"issue": 7, "stage": "queued"}], "inbox": [], "next": "start the slice"})
        svc.poll_tracker()
        with svc._ingest:
            sprint = svc._sprints[sid]
            self.assertEqual(svc._waiting(sprint), 0)
        current[0] = {k: v for k, v in item.items() if k != "wait"}
        svc.poll_tracker()
        with svc._ingest:
            self.assertEqual(svc._waiting(svc._sprints[sid]), 1)
        svc.close()


class TrackerReadStampTest(Case):
    def test_a_read_carries_the_time_it_began_before_it_fetched_and_the_time_it_ended(self):
        inside = []

        def tracker(project_id, slug, *, cancelled):
            inside.append(datetime.now(timezone.utc))
            return []

        svc = self.start(support.entries(1), tracker=tracker, slug_of=lambda root: "octo/p00",
                         activity=lambda root: time.time(), tracker_seconds=3600)
        self.assertTrue(wait_until(lambda: json.loads(svc.view_bytes)["entries"][0]["tracker_read"]))
        read = json.loads(svc.view_bytes)["entries"][0]["tracker_read"]
        svc.close()
        self.assertEqual(1, len(inside))
        began, ended = (datetime.fromisoformat(read[k]) for k in ("began_at", "read_at"))
        self.assertEqual(True, read["ok"])
        self.assertLessEqual(began, inside[0])
        self.assertLessEqual(inside[0], ended)


class BindTest(Case):
    def test_a_taken_port_raises_before_the_log_opens(self):
        with socket.socket() as held:
            held.bind(("127.0.0.1", 0))
            held.listen()
            with self.assertRaises(OSError):
                service.ConsoleService(self.store, self.registry, port=held.getsockname()[1])
        self.assertFalse(self.store.exists())


def sprint_entry(svc):
    view = json.loads(svc.view_bytes)
    for entry in view["entries"]:
        for project in entry.get("projects", [entry]):
            if project["project_id"] == "owner/p00":
                (shown,) = project["sprints"]
                return shown
    raise AssertionError("sprint not listed")


class DeliveryTest(Case):
    SINGLE = Path(__file__).parent / "fixtures/console/journals/single.jsonl"

    def setUp(self):
        super().setUp()
        self.now = 1_800_000_000.0
        self.lines = self.SINGLE.read_text().splitlines(keepends=True)
        self.svc = self.start([{"project_id": "owner/p00", "root": "/srv/p00"}],
                              session_poll_seconds=3600, clock=lambda: self.now)
        body = support.hook_body("session start", cwd="/srv/p00")
        self.sid = json.loads(body)["session_id"]
        self.svc.ingest_hook(body)
        self.J = (self.root / "projects/-srv-p00" / self.sid
                  / "subagents/workflows/wf_t1/journal.jsonl")

    def write(self, n, start=0, mode="w"):
        self.J.parent.mkdir(parents=True, exist_ok=True)
        with open(self.J, mode) as handle:
            handle.write("".join(self.lines[start:n]))
        self.touch()

    def touch(self, path=None):
        os.utime(path or self.J, ns=(int(self.now * 1e9),) * 2)

    def runs(self, svc=None):
        view = json.loads((svc or self.svc).view_bytes)
        for entry in view["entries"]:
            for project in entry.get("projects", [entry]):
                if project["project_id"] == "owner/p00":
                    for s in project["outside_sprints"]["sessions"]:
                        if s["session_id"] == self.sid:
                            return s["deliveries"]
        raise AssertionError("session not listed")

    def rows(self, kind):
        return [row for row in support.log_rows(self.store) if row[2] == kind]

    def test_a_run_with_a_final_record_leaves_the_in_flight_list(self):
        self.write(10)
        self.svc.poll_deliveries()
        self.assertEqual(self.runs(), [{
            "run_id": "wf_t1", "quiet": False, "moved_text": "moved just now",
            "wait_text": None,
            "summary": "1 issue in delivery: 1 building, moved just now",
            "moved_at": "2027-01-15T08:00:00+00:00",
            "journal_at": "2027-01-15T08:00:00+00:00",
            "reading_at": "2027-01-15T08:00:00+00:00",
            "issues": [{"issue": 858, "stage": "building",
                        "stage_text": "building task 1 of 3"}]}])
        seen = self.rows("delivery.seen")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][3], "owner/p00")
        record = self.root / "projects/-srv-p00" / self.sid / "workflows/wf_t1.json"
        record.parent.mkdir(parents=True)
        record.write_text("{}")
        self.svc.poll_deliveries()
        self.assertEqual(self.runs(), [])
        gone = self.rows("delivery.gone")
        self.assertEqual(len(gone), 1)
        self.assertEqual(set(json.loads(gone[0][4])), {"run_id", "session_id", "project", "issues"})

    def sprint_of(self, svc):
        return sprint_entry(svc)

    def test_a_sprint_keeps_its_runs_last_stage_after_the_run_leaves(self):
        sid = self.svc.state_goal("owner/p00", "make the importer resumable")
        secret = sprints.read_secret(self.store.with_name(sprints.SECRETS_DIR), sid)
        self.svc.send_brief(sid, secret, PARTS)
        self.svc.approve_brief("owner/p00", sid, 1)
        self.svc.send_report(sid, secret, {
            "status": "one slice is queued", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/milestone/3",
            "issues": [{"issue": 858, "stage": "queued"}], "inbox": [],
            "next": "start the resume slice"})
        report_at = support.log_rows(self.store)[-1][1]
        report_ms = datetime.fromisoformat(report_at).timestamp() * 1000
        self.now = report_ms / 1000 + 14 * 60
        self.write(10)
        self.svc.poll_deliveries()
        self.assertEqual(self.sprint_of(self.svc)["issues"], [
            {"issue": 858, "stage": "building", "stage_text": "building task 1 of 3"}])
        record = self.root / "projects/-srv-p00" / self.sid / "workflows/wf_t1.json"
        record.parent.mkdir(parents=True)
        record.write_text("{}")
        self.now += 60
        self.svc.poll_deliveries()
        self.assertEqual(len(self.rows("delivery.gone")), 1)
        kept = self.sprint_of(self.svc)
        self.assertEqual(kept["issues"], [
            {"issue": 858, "stage": "building", "stage_text": "building task 1 of 3"}])
        self.assertEqual(kept["progress"],
                         {"landed": 0, "in_delivery": 1, "queued": 0, "held": 0, "total": 1})
        self.assertEqual((kept["state"], kept["state_text"]), ("on_track", "on track"))
        self.svc.close()
        second = self.start(session_poll_seconds=3600, clock=lambda: self.now)
        self.assertEqual(self.sprint_of(second), kept)
        self.now += 15 * 60
        second.poll_deliveries()
        second.poll_due()
        shown = self.sprint_of(second)
        self.assertEqual((shown["state"], shown["state_text"]),
                         ("on_track", "quiet for 16 min"))

    def test_a_working_manager_with_an_old_report_never_reads_stuck(self):
        sid = self.svc.state_goal("owner/p00", "make the importer resumable")
        secret = sprints.read_secret(self.store.with_name(sprints.SECRETS_DIR), sid)
        self.svc.send_brief(sid, secret, PARTS)
        self.svc.approve_brief("owner/p00", sid, 1)
        self.svc.send_report(sid, secret, {
            "status": "one slice is queued", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/milestone/3",
            "issues": [{"issue": 858, "stage": "queued"}], "inbox": [],
            "next": "start the resume slice"})
        report_ms = datetime.fromisoformat(support.log_rows(self.store)[-1][1]).timestamp() * 1000
        name = f"owner/p00 sprint {sid}"
        support.write_session(self.sessions, pid=os.getpid(), session_id="mgr-1", cwd="/srv/p00",
                              status="busy", name=name)
        self.svc.poll_sessions()
        self.now = report_ms / 1000 + 20 * 60
        self.svc.poll_deliveries()
        shown = self.sprint_of(self.svc)
        self.assertEqual(shown["state"], "on_track")
        self.assertEqual((shown["ball"], shown["ball_text"]), ("manager", "manager working"))
        self.assertNotIn("may be stuck", json.dumps(shown))
        support.write_session(self.sessions, pid=os.getpid(), session_id="mgr-1", cwd="/srv/p00",
                              status="idle", name=name)
        self.svc.poll_sessions()
        self.svc.poll_deliveries()
        shown = self.sprint_of(self.svc)
        self.assertEqual((shown["state"], shown["state_text"]),
                         ("on_track", "quiet for 20 min"))
        self.assertEqual(shown["ball"], "nobody")

    def test_a_run_that_completes_between_polls_leaves_its_close_out_on_the_sprint(self):
        sid = self.svc.state_goal("owner/p00", "make the importer resumable")
        secret = sprints.read_secret(self.store.with_name(sprints.SECRETS_DIR), sid)
        self.svc.send_brief(sid, secret, PARTS)
        self.svc.approve_brief("owner/p00", sid, 1)
        self.svc.send_report(sid, secret, {
            "status": "one slice is queued", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/milestone/3",
            "issues": [{"issue": 858, "stage": "queued"}], "inbox": [],
            "next": "start the resume slice"})
        self.write(10)
        self.svc.poll_deliveries()
        self.assertEqual(self.sprint_of(self.svc)["issues"][0]["stage"], "building")
        self.now += 60
        self.write(len(self.lines), 10, "a")
        record = self.root / "projects/-srv-p00" / self.sid / "workflows/wf_t1.json"
        record.parent.mkdir(parents=True)
        record.write_text("{}")
        self.svc.poll_deliveries()
        self.assertEqual(len(self.rows("delivery.gone")), 1)
        shown = self.sprint_of(self.svc)
        self.assertEqual(shown["issues"], [
            {"issue": 858, "stage": "closed out", "stage_text": "closed out"}])
        self.svc.close()
        second = self.start(session_poll_seconds=3600, clock=lambda: self.now)
        self.assertEqual(self.sprint_of(second), shown)

    def test_a_run_that_completes_while_the_console_is_down_leaves_its_close_out_on_the_sprint(self):
        sid = self.svc.state_goal("owner/p00", "make the importer resumable")
        secret = sprints.read_secret(self.store.with_name(sprints.SECRETS_DIR), sid)
        self.svc.send_brief(sid, secret, PARTS)
        self.svc.approve_brief("owner/p00", sid, 1)
        self.svc.send_report(sid, secret, {
            "status": "one slice is queued", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/milestone/3",
            "issues": [{"issue": 858, "stage": "queued"}], "inbox": [],
            "next": "start the resume slice"})
        self.write(10)
        self.svc.poll_deliveries()
        self.assertEqual(self.sprint_of(self.svc)["issues"][0]["stage"], "building")
        self.svc.close()
        self.now += 60
        self.write(len(self.lines), 10, "a")
        record = self.root / "projects/-srv-p00" / self.sid / "workflows/wf_t1.json"
        record.parent.mkdir(parents=True)
        record.write_text("{}")
        second = self.start(session_poll_seconds=3600, clock=lambda: self.now)
        second.poll_deliveries()
        self.assertEqual(len(self.rows("delivery.gone")), 1)
        self.assertEqual(self.sprint_of(second)["issues"], [
            {"issue": 858, "stage": "closed out", "stage_text": "closed out"}])

    def test_an_unchanged_journal_appends_nothing(self):
        self.write(10)
        for _ in range(3):
            self.svc.poll_deliveries()
        self.assertEqual(len(self.rows("delivery.seen")), 1)
        self.write(14, 10, "a")
        self.svc.poll_deliveries()
        self.assertEqual(len(self.rows("delivery.seen")), 2)
        self.assertEqual(self.runs()[0]["issues"][0]["stage_text"], "building task 2 of 3")

    def test_a_quiet_run_reads_quiet_as_the_clock_moves(self):
        self.write(10)
        self.svc.poll_deliveries()
        self.now += 16 * 60
        self.svc.poll_deliveries()
        self.svc.poll_due()
        self.assertIs(self.runs()[0]["quiet"], True)
        self.assertEqual(self.runs()[0]["moved_text"], "quiet for 16 min")
        self.assertEqual(len(self.rows("delivery.seen")), 1)

    def test_a_run_naming_no_issue_is_not_listed(self):
        self.write(2)
        self.svc.poll_deliveries()
        self.assertEqual(self.runs(), [])
        self.assertEqual(self.rows("delivery.seen"), [])

    def test_a_restart_over_an_unchanged_journal_appends_nothing(self):
        self.write(10)
        self.svc.poll_deliveries()
        self.svc.close()
        second = self.start(session_poll_seconds=3600, clock=lambda: self.now)
        self.assertEqual(self.runs(second)[0]["issues"][0]["stage_text"], "building task 1 of 3")
        self.assertEqual(len(self.rows("delivery.seen")), 1)

    def test_a_failing_delivery_poll_does_not_stop_the_session_poll(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            svc = self.start(session_poll_seconds=0.05)
            with mock.patch.object(svc, "poll_deliveries", side_effect=RuntimeError("boom")):
                deadline = time.monotonic() + 2
                line = "console: delivery_poll_failed RuntimeError: boom"
                while time.monotonic() < deadline and errors.getvalue().count(line) < 2:
                    time.sleep(0.02)
        self.assertGreaterEqual(errors.getvalue().count(line), 2)

    def test_a_truncated_journal_is_folded_again_from_its_start(self):
        self.write(14)
        self.svc.poll_deliveries()
        self.assertEqual(self.runs()[0]["issues"][0]["stage_text"], "building task 2 of 3")
        self.write(3)
        self.svc.poll_deliveries()
        self.assertEqual(self.runs()[0]["issues"],
                         [{"issue": 858, "stage": "planning", "stage_text": "planning"}])

    def test_a_replaced_journal_is_folded_again_from_its_start(self):
        self.write(14)
        self.svc.poll_deliveries()
        sibling = self.J.with_name("journal.next")
        sibling.write_text("".join(self.lines[:3]) + self.lines[0] * 200)
        self.assertGreater(sibling.stat().st_size, self.J.stat().st_size)
        os.replace(sibling, self.J)
        self.touch()
        self.svc.poll_deliveries()
        self.assertEqual(self.runs()[0]["issues"][0]["stage_text"], "planning")

    def test_an_unreadable_journal_keeps_its_run_until_it_reads_again(self):
        self.write(10)
        self.svc.poll_deliveries()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), mock.patch.object(
                self.svc._reader, "read",
                return_value=deliveries.Unreadable("PermissionError: denied")):
            self.svc.poll_deliveries()
            self.svc.poll_deliveries()
        self.assertEqual(self.runs()[0]["issues"][0]["stage_text"], "building task 1 of 3")
        self.assertEqual(self.rows("delivery.gone"), [])
        lines = [l for l in errors.getvalue().splitlines()
                 if l.startswith("console: journal_unreadable")]
        self.assertEqual(len(lines), 1)
        self.assertIn(str(self.J), lines[0])
        self.assertIn("PermissionError: denied", lines[0])
        self.write(14, 10, "a")
        self.svc.poll_deliveries()
        self.assertEqual(self.runs()[0]["issues"][0]["stage_text"], "building task 2 of 3")
        self.assertEqual(self.rows("delivery.gone"), [])

    def test_an_unreadable_listing_keeps_the_sessions_runs(self):
        self.write(10)
        self.svc.poll_deliveries()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), mock.patch(
                "agent_tools.console.deliveries.run_journals",
                return_value=deliveries.Unreadable("PermissionError: denied")):
            self.svc.poll_deliveries()
        self.assertEqual(self.runs()[0]["issues"][0]["stage_text"], "building task 1 of 3")
        self.assertEqual(self.rows("delivery.gone"), [])
        lines = [l for l in errors.getvalue().splitlines()
                 if l.startswith("console: journals_unreadable")]
        self.assertEqual(len(lines), 1)

    def test_a_session_id_with_a_nul_neither_blocks_the_polls_nor_the_start(self):
        self.write(10)
        bad = json.loads(support.hook_body("session start", cwd="/srv/p00"))
        bad["session_id"] = "a\x00b"
        self.svc.ingest_hook(json.dumps(bad).encode())
        self.assertIn("a\x00b", {s.session_id for s in self.svc._sessions.values()})
        self.svc.poll_deliveries()
        self.write(14, 10, "a")
        self.svc.poll_deliveries()
        self.assertEqual(self.runs()[0]["issues"][0]["stage_text"], "building task 2 of 3")
        self.assertEqual(len(self.rows("delivery.seen")), 2)
        self.svc.close()
        second = self.start(session_poll_seconds=3600, clock=lambda: self.now)
        self.assertEqual(self.runs(second)[0]["issues"][0]["stage_text"], "building task 2 of 3")

    def test_the_branch_pattern_of_a_session_repo_names_its_issues(self):
        patterns = {"/srv/p00": None}
        self.svc.close()
        svc = self.start(session_poll_seconds=3600, clock=lambda: self.now,
                         branch_pattern_of=lambda repo: patterns[repo])
        self.write(10)
        svc.poll_deliveries()
        self.assertEqual(self.runs(svc), [])
        patterns["/srv/p00"] = "issue-<num>-<slug>"
        svc.poll_deliveries()
        self.assertEqual(self.runs(svc)[0]["issues"][0]["stage_text"], "building task 1 of 3")


class Script:
    """A pull reader returning or raising its steps in order and repeating the last one."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = []

    def __call__(self, slug, pattern, *, cancelled):
        self.calls.append((slug, pattern))
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, Exception):
            raise step
        return step


RUNNING = (movement.PullRequest(40, frozenset({858}), True, None),)
NO_LOCAL = movement.LocalReading((), False)


class MovementTest(Case):
    def setUp(self):
        super().setUp()
        self.now = 1_800_000_000.0

    def open(self, reader, local_reader=lambda root, pattern: NO_LOCAL, **kwargs):
        support.write_registry(self.registry, [{"project_id": "owner/p00", "root": "/srv/p00"}])
        svc = service.ConsoleService(
            self.store, self.registry, port=0, session_dirs=lambda: [self.sessions],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd,
            branch_pattern_of=lambda repo: "issue-<num>-<slug>", dispatch=lambda job: job(),
            clock=lambda: self.now, slug_of=lambda root: "owner/p00", pull_reader=reader,
            local_reader=local_reader, write_sleep=lambda seconds: None,
            monotonic=lambda: 0.0, **support.SYNC_REBUILD, **kwargs)
        self.addCleanup(svc.close)
        support.settle_writes(svc)
        return svc

    def running_sprint(self, svc):
        sid = svc.state_goal("owner/p00", "make the importer resumable")
        secret = sprints.read_secret(self.store.with_name(sprints.SECRETS_DIR), sid)
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p00", sid, 1)
        svc.send_report(sid, secret, {
            "status": "one slice is queued", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/milestone/3",
            "issues": [{"issue": 858, "stage": "queued"}], "inbox": [],
            "next": "start the resume slice"})
        return datetime.fromisoformat(support.log_rows(self.store)[-1][1]).timestamp()

    def poll(self, svc):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            svc.poll_movement()
            svc.poll_due()
        return errors.getvalue()

    def test_a_failed_forge_read_keeps_the_last_reading_for_the_quiet_window(self):
        self.now = 1_800_000_000.0
        reader = Script(RUNNING, *[ForgeError("gh_timeout", "deadline passed")] * 6,
                        RuntimeError("boom"))
        svc = self.open(reader)
        t = self.running_sprint(svc)
        self.now = t + 10 * 60
        self.poll(svc)
        self.assertEqual(len(reader.calls), 1)
        self.now = t + 20 * 60
        errors = self.poll(svc)
        self.assertEqual(len(reader.calls), 1 + 6)
        self.assertIn("console: movement_read_failed owner/p00 ForgeError: gh_timeout", errors)
        shown = sprint_entry(svc)
        self.assertEqual((shown["state"], shown["ball"], shown["now_text"]),
                         ("on_track", "manager", "waiting for GitHub's automatic checks on the proposed change"))
        self.assertNotIn("may be stuck", json.dumps(shown))
        self.now = t + 22 * 60
        self.poll(svc)
        self.assertEqual(len(reader.calls), 1 + 6 + 1)
        self.assertEqual(sprint_entry(svc)["ball"], "manager")
        self.now = t + 26 * 60
        self.poll(svc)
        shown = sprint_entry(svc)
        self.assertEqual((shown["state"], shown["state_text"]),
                         ("on_track", "quiet for 16 min"))
        self.assertEqual(shown["ball"], "nobody")

    def lock_step_run(self, svc, last="pr"):
        """A live run whose issue 858 sits in a lock step: its journal ends in a `pr` step."""
        body = support.hook_body("session start", cwd="/srv/p00")
        svc.ingest_hook(body)
        sid = json.loads(body)["session_id"]
        journal = self.root / "projects/-srv-p00" / sid / "subagents/workflows/wf_l1/journal.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "started", "agentId": "a1", "label": "setup", "phase": "Setup"},
                {"type": "result", "agentId": "a1", "result": {"branch": "issue-858-resume"}},
                {"type": "started", "agentId": "a2", "label": last, "phase": "Ship"}]
        journal.write_text("".join(json.dumps(row) + "\n" for row in rows))
        os.utime(journal, ns=(int(self.now * 1e9),) * 2)
        svc.poll_deliveries()
        return sid

    def test_a_delivery_in_the_land_lock_step_for_twenty_minutes_reads_waiting_its_turn_to_merge(self):
        self.now = 1_800_000_000.0
        svc = self.open(Script((movement.PullRequest(41, frozenset({999}), False, None, True),)))
        t = self.running_sprint(svc)
        self.now = t + 60
        self.lock_step_run(svc)
        self.now = t + 20 * 60
        self.poll(svc)
        shown = sprint_entry(svc)
        self.assertEqual((shown["state"], shown["ball"], shown["now_text"]),
                         ("on_track", "manager", "waiting its turn to merge"))
        self.assertNotIn("stuck", json.dumps(shown))

    def test_a_lock_step_moves_nothing_once_its_session_ended_or_nobody_holds_the_lock(self):
        self.now = 1_800_000_000.0
        held = (movement.PullRequest(41, frozenset({999}), False, None, True),)
        free = (movement.PullRequest(41, frozenset({999}), False, None, False),)
        for name, step, ended in (("nobody holds the lock", free, False),
                                  ("the session ended", held, True)):
            with self.subTest(name):
                self.store = self.root / f"{ended}/console/events.sqlite3"
                svc = self.open(Script(step))
                t = self.running_sprint(svc)
                self.now = t + 60
                sid = self.lock_step_run(svc)
                if ended:
                    svc.ingest_hook(support.hook_body("session end", session_id=sid, cwd="/srv/p00"))
                self.now = t + 20 * 60
                self.poll(svc)
                shown = sprint_entry(svc)
                self.assertEqual((shown["state"], shown["state_text"]), ("on_track", "quiet for 19 min"))

    def test_a_run_that_died_holding_the_lock_ages_out_to_may_be_stuck(self):
        self.now = 1_800_000_000.0
        held = (movement.PullRequest(41, frozenset({858}), False, None, True),)
        for name, ended in (("a live run holds it", False), ("its session ended", True)):
            with self.subTest(name):
                self.store = self.root / f"{ended}/console/events.sqlite3"
                svc = self.open(Script(held))
                t = self.running_sprint(svc)
                self.now = t + 60
                sid = self.lock_step_run(svc, last="merge")
                if ended:
                    svc.ingest_hook(support.hook_body("session end", session_id=sid, cwd="/srv/p00"))
                for minutes in range(20, 181, 2):
                    self.now = t + minutes * 60
                    self.poll(svc)
                shown = sprint_entry(svc)
                if ended:
                    self.assertEqual((shown["state"], shown["ball"]), ("quiet", "nobody"))
                    self.assertNotEqual(shown["now_text"], "waiting its turn to merge")
                else:
                    self.assertEqual(shown["now_text"], "waiting its turn to merge")

    def test_a_delivery_queued_behind_a_release_pull_request_reads_waiting_its_turn_to_merge(self):
        self.now = 1_800_000_000.0
        release = {"number": 77, "headRefName": "dev", "baseRefName": "main",
                   "headRefOid": "77" * 20, "isCrossRepository": False, "body": "Release",
                   "commits": {"nodes": []}}
        lock = [{"ref": "refs/agent-locks/land/dev", "node_id": "REF_x",
                 "url": "https://api.github.com/x",
                 "object": {"sha": "77" * 20, "type": "commit", "url": "https://api.github.com/x"}}]

        def call(argv):
            if argv == movement.pulls_argv("owner/p00"):
                return {"data": {"repository": {"pullRequests": {"nodes": [release]}}}}
            if argv == movement.locks_argv("owner/p00"):
                return lock
            raise AssertionError(argv)

        svc = self.open(lambda slug, pattern, *, cancelled: movement.read_pulls(
            slug, pattern, call=call, cancelled=cancelled))
        t = self.running_sprint(svc)
        self.now = t + 60
        self.lock_step_run(svc)
        self.now = t + 20 * 60
        self.poll(svc)
        shown = sprint_entry(svc)
        self.assertEqual((shown["state"], shown["ball"], shown["now_text"]),
                         ("on_track", "manager", "waiting its turn to merge"))

    def test_failed_forge_reads_let_a_lock_wait_age_out(self):
        self.now = 1_800_000_000.0
        reader = Script((movement.PullRequest(41, frozenset({999}), False, None, True),),
                        ForgeError("payload_invalid", "x"))
        svc = self.open(reader)
        t = self.running_sprint(svc)
        self.now = t + 60
        self.lock_step_run(svc)
        self.now = t + 17 * 60
        self.poll(svc)
        self.now = t + 20 * 60
        self.poll(svc)
        self.assertEqual(sprint_entry(svc)["now_text"], "waiting its turn to merge")
        self.now = t + 33 * 60
        self.poll(svc)
        shown = sprint_entry(svc)
        self.assertEqual((shown["state"], shown["ball"]), ("on_track", "nobody"))
        self.assertEqual(shown["state_text"], "quiet for 16 min")

    def test_a_short_network_drop_inside_a_read_is_ridden_out(self):
        self.now = 1_800_000_000.0
        reader = Script(ForgeError("gh_failed", "HTTP 502", transient=True), RUNNING)
        svc = self.open(reader)
        t = self.running_sprint(svc)
        self.now = t + 20 * 60
        errors = self.poll(svc)
        self.assertEqual(len(reader.calls), 2)
        self.assertNotIn("movement_read_failed", errors)
        self.assertEqual(sprint_entry(svc)["now_text"], "waiting for GitHub's automatic checks on the proposed change")

    def test_only_a_project_with_a_running_sprint_is_read(self):
        reader = Script(())
        svc = self.open(reader)
        self.poll(svc)
        self.assertEqual(reader.calls, [])
        sid = svc.state_goal("owner/p00", "make the importer resumable")
        self.poll(svc)
        self.assertEqual(reader.calls, [("owner/p00", "issue-<num>-<slug>")])
        svc.withdraw_goal("owner/p00", sid)
        self.poll(svc)
        self.assertEqual(len(reader.calls), 1)

    def test_the_movement_thread_reads_at_once_and_close_joins_it(self):
        read = threading.Event()

        def reader(slug, pattern, *, cancelled):
            read.set()
            while not cancelled():
                time.sleep(0.01)
            time.sleep(1.5)
            return RUNNING

        svc = self.open(reader, movement_seconds=3600)
        self.running_sprint(svc)
        svc.start()
        self.assertTrue(read.wait(5))
        svc.close()
        self.assertFalse([t for t in threading.enumerate() if t.name == service.MOVEMENT_THREAD])
        other = self.open(None)
        other.start()
        self.assertFalse([t for t in threading.enumerate() if t.name == service.MOVEMENT_THREAD])

    def test_a_local_read_that_fails_still_reads_the_forge(self):
        self.now = 1_800_000_000.0

        def broken(root, pattern):
            raise OSError("gone")

        svc = self.open(Script(RUNNING), local_reader=broken)
        t = self.running_sprint(svc)
        self.now = t + 20 * 60
        errors = self.poll(svc)
        self.assertIn("console: movement_local_failed owner/p00 OSError: gone", errors)
        self.assertEqual(sprint_entry(svc)["now_text"], "waiting for GitHub's automatic checks on the proposed change")

    def test_an_invalid_release_reading_is_reported_once_and_moves_nothing(self):
        self.now = 1_800_000_000.0
        invalid = movement.LocalReading((), False, ("rel_01890a5d-ac96-7abc-8def-0123456789ab",))
        readings = [invalid, invalid, NO_LOCAL, invalid]
        svc = self.open(Script(()), local_reader=lambda root, pattern: readings.pop(0))
        t = self.running_sprint(svc)
        self.now = t + 20 * 60
        line = "console: movement_release_invalid owner/p00 rel_01890a5d-ac96-7abc-8def-0123456789ab"
        errors = ""
        for _ in range(4):
            errors += self.poll(svc)
            shown = sprint_entry(svc)
            self.assertEqual((shown["ball"], shown["state"]), ("nobody", "on_track"))
        self.assertEqual(errors.count(line), 2)

    def session_reader(self, step=()):
        """A session reader recording (projects_dirs, targets); `step` is a reading tuple or an
        exception, and `advance` seconds pass on the test clock during the call."""
        test = self

        class Reader:
            def __init__(self):
                self.calls = []
                self.advance = 0
                self.step = step

            def __call__(self, projects_dirs, targets):
                self.calls.append((list(projects_dirs), tuple(targets)))
                test.now += self.advance
                if isinstance(self.step, Exception):
                    raise self.step
                return self.step

        return Reader()

    def test_a_sprint_sessions_transcript_moves_it_through_the_poll(self):
        reader = self.session_reader()
        reader.advance = 30
        svc = self.open(Script(()), session_reader=reader)
        t = self.running_sprint(svc)
        sid = next(iter(svc._sprints))
        support.write_session(self.sessions, pid=os.getpid(), session_id="mgr-1", cwd="/srv/p00",
                              status="idle", name=f"owner/p00 sprint {sid}")
        svc.poll_sessions()
        self.now = t + 20 * 60
        written = int((t + 15 * 60) * 1000)
        reader.step = (movement.SessionReading("mgr-1", frozenset({sid}), written, None),)
        self.poll(svc)
        self.assertEqual(reader.calls, [([self.sessions.parent / "projects"], (
            movement.SessionTarget("mgr-1", os.getpid(), frozenset({sid})),))])
        self.assertEqual(svc._movement["owner/p00"].sessions, (
            movement.SessionMovement("mgr-1", sid, written, None, None,
                                     int((t + 20 * 60) * 1000)),))
        shown = sprint_entry(svc)
        self.assertEqual((shown["state"], shown["ball"]), ("on_track", "manager"))
        self.assertNotIn("may be stuck", json.dumps(shown))

    def test_a_nudged_managers_target_carries_the_nudge_for_the_fold(self):
        reader = self.session_reader()
        svc = self.open(Script(()), session_reader=reader)
        t = self.running_sprint(svc)
        sid = next(iter(svc._sprints))
        stamp = datetime.fromtimestamp(t + 60, timezone.utc).isoformat()
        svc._sprints[sid] = dataclasses.replace(svc._sprints[sid], idle_nudged_at=stamp)
        support.write_session(self.sessions, pid=os.getpid(), session_id="mgr-1", cwd="/srv/p00",
                              status="idle", name=f"owner/p00 sprint {sid}")
        svc.poll_sessions()
        self.now = t + 20 * 60
        self.poll(svc)
        self.assertEqual(reader.calls[0][1], (movement.SessionTarget(
            "mgr-1", os.getpid(), frozenset({sid}), ((sid, int((t + 60) * 1000)),)),))

    def test_a_session_read_that_fails_is_reported_and_moves_nothing(self):
        reader = self.session_reader(OSError("gone"))
        svc = self.open(Script(()), session_reader=reader)
        t = self.running_sprint(svc)
        sid = next(iter(svc._sprints))
        support.write_session(self.sessions, pid=os.getpid(), session_id="mgr-1", cwd="/srv/p00",
                              status="idle", name=f"owner/p00 sprint {sid}")
        svc.poll_sessions()
        self.now = t + 20 * 60
        errors = self.poll(svc)
        self.assertIn("console: movement_sessions_failed owner/p00 OSError: gone", errors)
        shown = sprint_entry(svc)
        self.assertEqual((shown["ball"], shown["state"]), ("nobody", "on_track"))

    def test_a_sprint_with_no_session_of_its_own_reads_no_sessions(self):
        reader = self.session_reader()
        svc = self.open(Script(()), session_reader=reader)
        t = self.running_sprint(svc)
        self.now = t + 20 * 60
        self.poll(svc)
        self.assertEqual(reader.calls, [])

    def test_an_absent_manager_whose_transcript_ends_held_makes_the_sprint_deaf(self):
        # a console restart: the sprint's known manager session is in no registry file (#1229)
        svc = self.open(Script(()))
        t = self.running_sprint(svc)
        sid = next(iter(svc._sprints))
        svc._sprints[sid] = dataclasses.replace(svc._sprints[sid], manager_session="mgr-gone")
        held = {"type": "system", "content": "Held peer message \u2014 from uds:/x.sock; preview: "
                "\u00abhi\u00bb \u2014 not delivered to Claude (1 held). Review it below."}
        path = self.sessions.parent / "projects" / "-srv-p00" / "mgr-gone.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(held) + "\n", encoding="utf-8")
        self.now = t + 20 * 60
        self.poll(svc)
        self.assertEqual([(m.session_id, m.held, m.output_ms) for m in svc._movement["owner/p00"].sessions],
                         [("mgr-gone", True, None)])
        shown = sprint_entry(svc)
        self.assertEqual((shown["ball"], shown["now_text"]),
                         ("owner", "the manager cannot hear the console: bring it back or drop the sprint"))

    def test_an_absent_manager_target_reads_only_its_flag(self):
        reader = self.session_reader()
        svc = self.open(Script(()), session_reader=reader)
        t = self.running_sprint(svc)
        sid = next(iter(svc._sprints))
        svc._sprints[sid] = dataclasses.replace(svc._sprints[sid], manager_session="mgr-gone")
        self.now = t + 20 * 60
        self.poll(svc)
        self.assertEqual(reader.calls[0][1], (movement.SessionTarget(
            "mgr-gone", None, frozenset({sid}), (), True),))

    def test_a_delivery_session_on_a_reported_issue_is_read(self):
        reader = self.session_reader()
        svc = self.open(Script(()), session_reader=reader)
        t = self.running_sprint(svc)
        sid = next(iter(svc._sprints))
        support.write_session(self.sessions, pid=os.getpid(), session_id="dlv-1", cwd="/srv/p00",
                              status="idle")
        svc.poll_sessions()
        journal = self.sessions.parent / "projects/-srv-p00/dlv-1/subagents/workflows/wf_t1/journal.jsonl"
        journal.parent.mkdir(parents=True)
        journal.write_text(DeliveryTest.SINGLE.read_text())
        os.utime(journal, ns=(int(self.now * 1e9),) * 2)
        svc.poll_deliveries()
        self.now = t + 20 * 60
        self.poll(svc)
        self.assertIn(movement.SessionTarget("dlv-1", os.getpid(), frozenset({sid})),
                      reader.calls[0][1])


class SpendServiceTest(Case):
    NOW = 1_800_000_000.0
    SID = "00000000-0000-4000-8000-0000000000aa"

    def setUp(self):
        super().setUp()
        self.today = datetime.fromtimestamp(self.NOW, timezone.utc).date().isoformat()

    @property
    def projects(self):
        return self.sessions.parent / "projects"

    def write_transcript(self, projects=None):
        path = (projects or self.projects) / "-srv-p00" / f"{self.SID}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        line = {"type": "assistant", "sessionId": self.SID, "cwd": "/srv/p00",
                "timestamp": f"{self.today}T10:00:00.000Z",
                "message": {"id": "msg_1", "model": "claude-sonnet-4-6",
                            "usage": {"input_tokens": 42}}}
        path.write_text(json.dumps(line) + "\n")
        os.utime(path, (self.NOW, self.NOW))
        return path

    def begin(self, **kwargs):
        self.write_transcript()
        kwargs.setdefault("clock", lambda: self.NOW)
        kwargs.setdefault("session_poll_seconds", 3600)
        return self.start(**kwargs)

    @staticmethod
    def spend_of(svc):
        return json.loads(svc.view_bytes)["spend"]

    def test_view_spend_is_null_until_the_first_poll(self):
        svc = self.begin()
        self.assertIsNone(self.spend_of(svc))

    def test_the_view_says_reading_then_read_and_unreadable_when_the_roots_cannot_be_listed(self):
        svc = self.begin()
        shown = json.loads(svc.view_bytes)
        self.assertEqual(shown["spend_state"], "reading")
        self.assertIsNone(shown["spend"])
        svc.poll_spend()
        shown = json.loads(svc.view_bytes)
        self.assertEqual(shown["spend_state"], "read")
        self.assertEqual(len(shown["spend"]["days"]), 30)

        def denied(directory):
            raise PermissionError(13, "denied")

        fresh = self.begin()
        fresh._spend = spend.SpendReader(scandir=denied)
        with self.assertRaises(OSError):
            fresh.poll_spend()
        shown = json.loads(fresh.view_bytes)
        self.assertEqual(shown["spend_state"], "unreadable")
        self.assertIsNone(shown["spend"])

        warm = self.begin()
        warm.poll_spend()
        warm._spend = spend.SpendReader(scandir=denied)
        warm.poll_spend()
        shown = json.loads(warm.view_bytes)
        self.assertEqual(shown["spend_state"], "read")
        self.assertIsNotNone(shown["spend"])

    def test_poll_spend_publishes_todays_spend(self):
        svc = self.begin()
        before = svc.version
        svc.poll_spend()
        days = self.spend_of(svc)["days"]
        self.assertEqual(len(days), 30)
        self.assertEqual(days[-1]["total"]["input"], 42)
        self.assertGreater(svc.version, before)

    def test_profiles_sharing_one_tree_count_once(self):
        real = self.root / "real-projects"
        self.write_transcript(real)
        for name in ("a", "b"):
            (self.root / name).mkdir()
            (self.root / name / "projects").symlink_to(real)
        svc = support.service(
            self, self.store, self.registry,
            session_dirs=[self.root / "a" / "sessions", self.root / "b" / "sessions"],
            clock=lambda: self.NOW, session_poll_seconds=3600)
        svc.poll_spend()
        self.assertEqual(self.spend_of(svc)["days"][-1]["total"]["input"], 42)

    def test_project_comes_from_the_registry(self):
        support.write_registry(self.registry, [{"project_id": "p00", "root": "/srv/p00"}])
        self.write_transcript()
        svc = self.start(clock=lambda: self.NOW, session_poll_seconds=3600,
                         repo_of=lambda cwd: "/srv/p00")
        svc.poll_spend()
        self.assertIn("p00", self.spend_of(svc)["days"][-1]["project"])

    def test_a_question_row_in_the_log_marks_its_session_after_a_restart(self):
        support.write_registry(self.registry, [{"project_id": "p00", "root": "/srv/p00"}])
        self.write_transcript()
        log = EventLog(self.store)
        log.append([("project_question.asked", "p00", {
            "question_id": "a" * 16, "question": "why?", "profile": "p1",
            "session_id": self.SID})])
        log.close()
        svc = self.start(clock=lambda: self.NOW, session_poll_seconds=3600,
                         repo_of=lambda cwd: "/srv/p00")
        svc.poll_spend()
        day = self.spend_of(svc)["days"][-1]
        self.assertEqual(set(day["aspect"]), {"questions"})
        self.assertEqual(day["aspect"]["questions"]["input"], 42)
        self.assertEqual(set(day["account"]), {"p1"})
        self.assertEqual(day["project"]["p00"]["input"], 42)

    def test_account_survives_gone_and_restart(self):
        log = EventLog(self.store)
        log.append([("session.seen", None, {"session_id": self.SID, "profile": "p1"}),
                    ("session.gone", None, {"session_id": self.SID})])
        log.close()
        svc = self.begin()
        svc.poll_spend()
        account = self.spend_of(svc)["days"][-1]["account"]
        self.assertEqual(set(account), {"p1"})
        self.assertEqual(account["p1"]["input"], 42)

    def test_account_seen_and_gone_between_spend_polls(self):
        self.sessions = self.root / "profiles/p1/sessions"
        svc = self.begin()
        support.write_session(self.sessions, pid=os.getpid(), session_id=self.SID,
                              cwd="/srv/p00", status="busy")
        svc.poll_sessions()
        (self.sessions / f"{os.getpid()}.json").unlink()
        svc.poll_sessions()
        svc.poll_sessions()
        kinds = [row[2] for row in support.log_rows(self.store)]
        self.assertIn("session.gone", kinds)
        seen = [json.loads(row[4]) for row in support.log_rows(self.store)
                if row[2] == "session.seen"]
        self.assertEqual(len(seen), 1)
        svc.poll_spend()
        account = self.spend_of(svc)["days"][-1]["account"]
        self.assertEqual(set(account), {seen[0]["profile"]})
        self.assertNotIn(spend.UNATTRIBUTED, account)

    def test_poll_spend_appends_nothing_to_the_log(self):
        svc = self.begin()
        before = len(support.log_rows(self.store))
        svc.poll_spend()
        self.assertEqual(len(support.log_rows(self.store)), before)

    def test_the_spend_thread_publishes_without_a_direct_poll(self):
        svc = self.begin(spend_seconds=0.05)
        self.assertTrue(wait_until(lambda: self.spend_of(svc) is not None))
        self.assertEqual(self.spend_of(svc)["days"][-1]["total"]["input"], 42)

    def test_the_first_spend_read_starts_at_the_start(self):
        entered, release = threading.Event(), threading.Event()

        def held(reader, *args, **kwargs):
            entered.set()
            release.wait(30)

        self.write_transcript()
        with mock.patch.object(spend.SpendReader, "read", autospec=True, side_effect=held):
            svc = service.ConsoleService(  # the constructor's own default for spend_first_seconds
                self.store, self.registry, port=0, session_dirs=lambda: [self.sessions],
                repo_of=lambda cwd: cwd, peer_reader=support.OWNER_PEER,
                guest_socket=support.guest_socket_path(self), ping_log=lambda: None,
                clock=lambda: self.NOW, session_poll_seconds=3600)
            self.addCleanup(svc.close)
            self.addCleanup(release.set)
            svc.start()
            self.assertTrue(entered.wait(5), "the first spend read waited instead of starting")

    def test_a_failed_iteration_is_followed_by_a_successful_one(self):
        original = spend.SpendReader.read
        calls = []

        def flaky(reader, *args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("boom")
            return original(reader, *args, **kwargs)

        captured = io.StringIO()
        with mock.patch.object(spend.SpendReader, "read", autospec=True, side_effect=flaky):
            with contextlib.redirect_stderr(captured):
                svc = self.begin(spend_seconds=0.05)
                self.assertTrue(wait_until(lambda: self.spend_of(svc) is not None))
        self.assertEqual(captured.getvalue().count("console: spend_poll_failed OSError: boom\n"), 1)

    def held_service(self):
        """A started service whose spend thread reads at once; the caller fixes the reader before `start`."""
        svc = service.ConsoleService(
            self.store, self.registry, port=0, session_dirs=lambda: [self.sessions],
            repo_of=lambda cwd: cwd, peer_reader=support.OWNER_PEER,
            guest_socket=support.guest_socket_path(self), ping_log=lambda: None,
            clock=lambda: self.NOW, session_poll_seconds=3600)
        self.addCleanup(svc.close)
        return svc

    def test_close_is_bounded_and_a_held_read_stops_between_files(self):
        # First case: the real reader is held inside its first file; the stop reaches it before the second.
        first = self.write_transcript()
        second = first.with_name("00000000-0000-4000-8000-0000000000bb.jsonl")
        second.write_bytes(first.read_bytes())
        entered, opened = threading.Event(), []
        svc = self.held_service()

        def opener(path):
            opened.append(path)
            entered.set()
            svc._stop.wait(30)
            return open(path, "rb")

        svc._spend = spend.SpendReader(opener=opener, repo_of=lambda cwd: cwd)
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            svc.start()
            self.assertTrue(entered.wait(5))
            svc.close()
        self.assertEqual(len(opened), 1)
        self.assertTrue(svc._spend.stopped)
        self.assertIsNone(svc._spend_view)
        self.assertNotIn("spend_read_unstopped", captured.getvalue())
        self.assertNotIn(service.SPEND_THREAD, {t.name for t in threading.enumerate()})

        # Second case: a read that never sees the stop; close gives up at its bound and says so once.
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def stuck(reader, *args, **kwargs):
            entered.set()
            release.wait(30)

        with mock.patch.object(service, "SPEND_CLOSE_SECONDS", 0.2), \
                mock.patch.object(spend.SpendReader, "read", autospec=True, side_effect=stuck):
            svc = self.held_service()
            captured = io.StringIO()
            with contextlib.redirect_stderr(captured):
                svc.start()
                self.assertTrue(entered.wait(5))
                began = time.monotonic()
                svc.close()
                took = time.monotonic() - began
        self.assertLess(took, 0.2 + 3.0)
        self.assertEqual(captured.getvalue().count("console: spend_read_unstopped 0.2\n"), 1)
        release.set()
        svc._spend_thread.join(5)


    def test_a_start_over_a_damaged_spend_record_rebuilds_it_as_a_cold_read_and_the_next_start_resumes_from_it(self):
        transcript = self.write_transcript()
        record = self.store.with_name("spend-record.sqlite3")
        record.parent.mkdir(parents=True, exist_ok=True)
        planted = b"not a database " * 400
        record.write_bytes(planted)
        release = threading.Event()
        self.addCleanup(release.set)

        def serve(store, hold=None):
            """A service whose reader counts the files it opens, each held until `hold` is set; its first spend
            read is asked for by the test (the wrapper is in place before any read)."""
            svc = support.service(self, store, self.registry, session_dirs=[self.sessions],
                                  clock=lambda: self.NOW, session_poll_seconds=3600)
            opened, entered, real = [], threading.Event(), svc._spend._lines._opener

            def opener(path):
                opened.append(Path(path))
                entered.set()
                if hold is not None:
                    hold.wait(30)
                return real(path)

            svc._spend._lines._opener = opener
            return svc, opened, entered

        reference, _, _ = serve(self.root / "reference/events.sqlite3")
        reference.poll_spend()
        expected = self.spend_of(reference)
        self.assertEqual(expected["days"][-1]["total"]["input"], 42)

        first, _, entered = serve(self.store, release)
        reading = threading.Thread(target=first.poll_spend)
        reading.start()
        self.assertTrue(entered.wait(5), "the first spend read did not start")
        shown = json.loads(first.view_bytes)
        self.assertEqual(shown["spend_state"], "reading")
        self.assertIsNone(shown["spend"])
        release.set()
        reading.join(10)
        self.assertEqual(self.spend_of(first), expected)
        self.assertEqual(json.loads(first.view_bytes)["spend_state"], "read")
        first.close()

        self.assertFalse(record.read_bytes().startswith(planted[:15]), "the planted bytes stayed")
        stored = spend_record.SpendRecord(record, model_pricing.table_stamp())
        self.addCleanup(stored.close)
        self.assertIs(stored.fresh, False)
        self.assertIn(str(transcript.resolve()), stored.files())
        stored.close()

        second, opened, _ = serve(self.store)
        second.poll_spend()
        self.assertEqual(self.spend_of(second), expected)
        self.assertEqual(opened, [])

    def test_a_read_that_finds_the_record_damaged_midway_publishes_nothing_and_the_next_read_is_cold(self):
        self.write_transcript()
        svc = support.service(self, self.store, self.registry, session_dirs=[self.sessions],
                              clock=lambda: self.NOW, session_poll_seconds=3600)
        svc.poll_spend()
        expected, shown = self.spend_of(svc), svc._spend_view
        self.assertEqual(expected["days"][-1]["total"]["input"], 42)

        damaged = sqlite3.DatabaseError("database disk image is malformed")
        damaged.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        with mock.patch.object(spend.SpendReader, "_read", autospec=True, side_effect=damaged):
            svc.poll_spend()
        self.assertTrue(svc._spend.rebuilding)
        self.assertIs(svc._spend_view, shown)  # not the reset reader's empty totals
        self.assertEqual(self.spend_of(svc), expected)
        self.assertEqual(json.loads(svc.view_bytes)["spend_state"], "read")

        svc.poll_spend()
        self.assertFalse(svc._spend.rebuilding)
        self.assertEqual(self.spend_of(svc), expected)

    def test_a_held_first_spend_read_holds_no_view_and_hides_no_stored_write(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def held(reader, *args, **kwargs):
            entered.set()
            release.wait(30)

        items = support.entries(3)
        support.write_registry(self.registry, items[:1])
        with mock.patch.object(spend.SpendReader, "read", autospec=True, side_effect=held):
            svc = self.held_service()
            svc.start()
            self.assertTrue(entered.wait(5), "the first spend read did not start")
            errors = io.StringIO()
            listed = lambda shown: sorted(e["project_id"] for e in shown["entries"] if e["type"] == "project")  # noqa: E731
            with contextlib.redirect_stderr(errors):
                began = time.monotonic()
                status, _, body = support.get_page(svc.address, "/api/state")
                self.assertEqual(status, 200)
                self.assertLess(time.monotonic() - began, service.STATE_WAIT_SECONDS)
                shown = [json.loads(body)]
                self.assertEqual(len(listed(shown[0])), 1)
                support.write_registry(self.registry, items)
                svc.refresh()
                for _ in range(3):
                    began = time.monotonic()
                    status, _, body = support.get_page(svc.address, "/api/state")
                    self.assertEqual(status, 200)
                    self.assertLess(time.monotonic() - began, service.STATE_WAIT_SECONDS)
                    shown.append(json.loads(body))
                    self.assertEqual(len(listed(shown[-1])), 3)
                connection = http.client.HTTPConnection(*svc.address, timeout=service.VIEW_WAIT_SECONDS)
                self.addCleanup(connection.close)
                began = time.monotonic()
                connection.request("GET", "/api/stream")
                response = connection.getresponse()
                self.assertTrue(response.fp.readline().startswith(b"event: view"))
                frame = json.loads(response.fp.readline().decode().removeprefix("data: "))
                self.assertLess(time.monotonic() - began, service.VIEW_WAIT_SECONDS)
                response.close()
            self.assertFalse(release.is_set())  # every read above came while the first spend read was still held
            shown.append(frame)
            self.assertEqual([one["spend_state"] for one in shown], ["reading"] * 5)
            self.assertEqual(len(listed(frame)), 3)
            self.assertNotIn("view_wait_expired", errors.getvalue())
            release.set()


class ConsoleServiceTest(Case):
    """The service passes what the log's session rows recorded to the derived view (#2399)."""

    SESSION = "ab12cd34-0000-4000-8000-000000000001"

    def seed(self, now_s):
        """A running sprint on owner/p00 reporting issue 21, whose engine run stopped with no card; its manager
        session is read working from five to three hours ago and idle after."""
        from .console_screenshot_desk_rows import write_lane_runs

        at = [""]
        log = EventLog(self.store, clock=lambda: at[0])

        def put(hours, kind, payload, project="owner/p00"):
            at[0] = datetime.fromtimestamp(now_s - hours * 3600, timezone.utc).isoformat(timespec="microseconds")
            return log.append([(kind, project, payload)])[0]

        base = {"sprint_id": "c" * 16, "goal": "Make the importer resumable."}
        put(11, "project.registered", {"root": "/srv/p00"})
        put(11, "goal.stated", base)
        put(10.9, "manager.started", {"sprint_id": base["sprint_id"], "profile": "work-main", "short_id": self.SESSION[:8],
                                      "session_name": f"owner/p00 sprint {base['sprint_id']}"})
        put(10.8, "brief.sent", {**base, "version": 1, "brief": {
            "title": "Importer resumes", "done": "resumes, merged.", "slices": ["one", "two"], "excluded": [],
            "risks": ["a partial write"], "asks": []}})
        approved = put(10.7, "brief.approved", {**base, "version": 1})
        put(10.6, "sprint.read", {"sprint_id": base["sprint_id"], "through": approved.seq})
        put(10, "sprint.reported", {**base, "report": {
            "status": "the first slice is building", "phase": "running", "milestone": "Importer resumes",
            "tracker_url": "https://github.com/owner/p00/issues", "issues": [{"issue": 21, "stage": "building"}],
            "inbox": [], "next": "merge it"}})
        for hours, state in ((5, "working"), (4, "working"), (3, "idle")):
            put(hours, "session.seen", {"session_id": self.SESSION, "cwd": "/srv/p00", "repo": "/srv/p00", "state": state})
        log.close()
        self.runs = self.root / "engine-runs"
        write_lane_runs(self.runs, "owner/p00", now_s, {21: [
            (9, {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
            (8, {"event": "stop_reached", "need": "retry", "step": "build", "stop": "claim-lost"})]}, 3600.0)

    def lane(self, svc, now_s):
        svc.poll_engine_runs()
        (sprint,) = [s for entry in json.loads(svc.view_bytes)["entries"] for project in entry.get("projects", [entry])
                     for s in project.get("sprints", ())]
        return [(s["bucket"], datetime.fromisoformat(s["from"]).timestamp() - now_s,
                 0.0 if s["open"] else datetime.fromisoformat(s["to"]).timestamp() - now_s) for s in sprint["lane"]["stretches"]]

    def test_a_manager_sessions_working_readings_reach_the_sprint_lane_as_working_time(self):
        now_s = float(int(time.time()))  # the engine ledger's stamps are whole seconds, so a fractional clock would offset them
        support.write_registry(self.registry, [{"project_id": "owner/p00", "root": "/srv/p00"}])
        self.seed(now_s)
        expected = [("working-build", -9 * 3600, -8 * 3600), ("idle", -8 * 3600, -5 * 3600),
                    ("working-build", -5 * 3600, -3 * 3600), ("idle", -3 * 3600, 0)]
        for round_ in range(2):  # the second service is rebuilt from the same log
            svc = self.start(session_poll_seconds=3600, clock=lambda: now_s, engine_runs_root=self.runs)
            got = self.lane(svc, now_s)
            self.assertEqual([(b, round(a), round(z)) for b, a, z in got], expected)
            svc.close()


if __name__ == "__main__":
    unittest.main()
