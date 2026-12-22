"""A listed colleague adds and signs in his own account from the guest door (#1343, ADR-console-087).

Run: just agent-workflow-tests
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.console import (
    account_add, account_remove, folder_trust, guest, service, signin, signin_run, sprints)

from . import console_test_support as support
from .test_console_account_service import NOW, Listing
from .test_console_guest_actions import SECOND, GuestWriteCase
from .test_console_guest_service import COLLEAGUE, JSON, STRANGER, TAILNET
from .test_console_signin_run import (
    CODE, FAKE, LOOPBACK_LINK, MANUAL_LINK, stderr_text, until)
from .test_console_stream import next_frame
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

ADD = "/api/guest-account"
CODE_ROUTE = "/api/guest-signin-code"
CANCEL = "/api/guest-signin-cancel"
ROUTES = (ADD, CODE_ROUTE, CANCEL)
SIGNOUT = "/api/guest-account-signout"
REMOVE = "/api/guest-account-remove"
VALID = {ADD: {"consent": True}, CODE_ROUTE: {"attempt": 1, "code": CODE}, CANCEL: {"attempt": 1}}
PLANTED = "sk-ant-oat01-PLANTED-zq77"


class Unreadable:
    """The profile listing of a case, which fails while the case's `list_error` is set."""

    def __init__(self, case):
        self.case = case

    def __iter__(self):
        if self.case.list_error is not None:
            raise self.case.list_error
        return iter(Listing(self.case.profiles))


class Gate:
    """A lock whose entry waits for the test: `entered` is set at the door, `go` lets the entry on."""

    def __init__(self, lock):
        self.lock = lock
        self.entered = threading.Event()
        self.go = threading.Event()

    def __enter__(self):
        self.entered.set()
        self.go.wait(10)
        self.lock.acquire()

    def __exit__(self, *exc):
        self.lock.release()


class GuestAccountCase(GuestWriteCase):
    def setUp(self):
        super().setUp()
        self.profiles = self.store.parent.parent / "accounts" / "profiles"
        support.profile_dir(self.store, "work")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        script = bin_dir / "claude-account"
        script.write_text(FAKE % {"python": sys.executable})
        script.chmod(0o755)
        self.record = self.root / "record.jsonl"
        self.environ = {"HOME": str(self.root), "PATH": f"{bin_dir}:/usr/bin:/bin",
                        "FAKE_RECORD": str(self.record), "FAKE_MODE": "code",
                        "FAKE_LINK": LOOPBACK_LINK, "FAKE_MANUAL": MANUAL_LINK}
        self.now = [NOW]
        self.status_of = {}
        self.read_error = {}
        self.read_failure = None  # a failure of every status read while set (read_error is per profile)
        self.signed_out = []
        self.signout_error = None
        self.removed_calls = []
        self.added = []
        self.add_error = None
        self.after_add = None
        self.remove_fails = False
        self.grant_error = None
        self.list_error = None
        self.granted = []
        self.link_wait = 5
        self.end_gate = threading.Event()
        self.end_gate.set()
        self.responses = []
        # Every directory reads as one inode: a replacement that the filesystem gives the freed inode at once.
        same = os.stat_result((0o40700, 4242, 1, 2, 0, 0, 64, 0, 0, 0))
        patch = mock.patch.object(account_add, "_stat", lambda _: same)
        patch.start()
        self.addCleanup(patch.stop)

    def signer_out(self, one):
        self.signed_out.append(one.profile)
        if self.signout_error is not None:
            raise self.signout_error

    def read(self, one):
        if self.read_failure is not None:
            raise self.read_failure
        if one.profile in self.read_error:
            raise self.read_error[one.profile]
        return self.status_of.get(one.profile, signin.Status("signed_out", None))

    def adder(self, name):
        self.added.append(name)
        if self.add_error is not None:
            raise self.add_error
        (self.profiles / name).mkdir(mode=0o700)
        if self.after_add is not None:
            self.after_add(name)

    def remover(self, name):
        self.removed_calls.append(name)
        if self.remove_fails:
            raise account_remove.RemoveFailed("failed")
        shutil.rmtree(self.profiles / name)

    def granter(self, path, key):
        self.granted.append(Path(path).parent.name)
        if self.grant_error is not None:
            raise self.grant_error
        return folder_trust.grant(path, key)

    def gate(self, on_end):
        def ended(*args):
            self.end_gate.wait(10)
            return on_end(*args)
        return ended

    def begin(self):
        if not self.store.exists():
            self.seed(colleagues={COLLEAGUE: ["owner/p01"], SECOND: ["owner/p01"]})

        def factory(on_end):
            return signin_run.SignIns(on_end=self.gate(on_end), environ=self.environ,
                                      link_wait=self.link_wait, manual_grace=0.2,
                                      host="console-host")
        self.svc = self.start(
            profile_dirs=Unreadable(self), signin_reader=self.read, signin_runs=factory,
            account_adder=self.adder, signer_out=self.signer_out, account_remover=self.remover,
            trust_granter=self.granter,
            clock=lambda: self.now[0],
            log_clock=lambda: datetime.fromtimestamp(self.now[0], timezone.utc).isoformat(
                timespec="microseconds"),
            session_poll_seconds=3600, probe_tick_seconds=3600,
            probe_dispatch=lambda job: job())
        self.svc.poll_sessions()
        return self.svc

    def names(self):
        return {p.name for p in self.profiles.glob("*")}

    def lines(self):
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines()]

    def code_records(self):
        return [line["code"] for line in self.lines() if "code" in line]

    def clients(self):
        return [line for line in self.lines() if "argv" in line]

    def owner_view(self):
        return json.loads(self.svc.view_bytes)

    def guest_view(self, login=COLLEAGUE):
        return json.loads(self.svc.guest_view_bytes(login))

    def owner_of(self, profile):
        return next(entry["owner"] for entry in self.owner_view()["capacity"]["profiles"]
                    if entry["profile"] == profile)

    def own_state(self, login=COLLEAGUE):
        own = self.guest_view(login)["own_signin"]
        return None if own is None else own["state"]

    def start_seqs(self):
        return [row[0] for row in support.log_rows(self.store) if row[2] == "signin.acted"
                and json.loads(row[4])["action"] == "start"]

    def post(self, path, body, login=COLLEAGUE, **kwargs):
        status, answer = self.guest_post(self.svc, path, body, logins=(login,), **kwargs)
        self.responses.append((status, dict(self.last_headers), answer))
        return status, answer

    def get(self, path, login=COLLEAGUE):
        got = self.guest(self.svc, "GET", path, logins=(login,))
        self.responses.append(got)
        return got

    def add(self, login=COLLEAGUE):
        return self.post(ADD, {"consent": True}, login)

    def timed(self, call):
        box = []
        thread = threading.Thread(target=lambda: box.append(call()), daemon=True)
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive(), "the call did not return")
        return box[0]

    def shown_attempt(self, login=COLLEAGUE):
        return self.guest_view(login)["own_signin"]["attempt"]

    def sent_code(self, login=COLLEAGUE):
        attempt = self.shown_attempt(login)
        status, _ = self.timed(lambda: self.post(CODE_ROUTE, {"attempt": attempt, "code": CODE}, login))
        self.assertEqual(status, 204)
        self.assertEqual(self.timed(lambda: self.owner(self.svc, "GET", "/api/state"))[0], 200)

    def signed_in(self, profile, login=COLLEAGUE):
        self.status_of[profile] = signin.Status("signed_in", None, f"{profile}@corp-zq.invalid")
        self.sent_code(login)
        until(self, lambda: self.own_state(login) == "signed_in")

    def signed_in_account(self, login=COLLEAGUE):
        """Add an account of his and sign it in at an address of its own; its profile."""
        before = self.names()
        self.assertEqual(self.add(login)[0], 200)
        (profile,) = self.names() - before
        self.status_of[profile] = signin.Status("signed_in", None, f"{profile}@corp-zq.invalid")
        self.sent_code(login)
        until(self, lambda: self.own_state(login) == "signed_in")
        return profile

    def number(self, login=COLLEAGUE, label="yours"):
        """The number of the first row of his pool with `label`."""
        return next(row["number"] for row in self.guest_view(login)["pool"]["accounts"]
                    if row["label"] == label)

    def change_body(self, login=COLLEAGUE, label="yours"):
        """The body of a sign-out or a removal of the first account of his pool with `label`, as his page sends it."""
        row = next(row for row in self.guest_view(login)["pool"]["accounts"] if row["label"] == label)
        return {"account": row["number"], "ident": row["ident"]}

    def changes(self):
        """What a sign-out or a removal changes, copied now."""
        return (list(self.signed_out), list(self.removed_calls), sorted(self.names()),
                self.rows("account.removal"),
                [row for row in self.acted() if row["action"] == "signout"],
                self.rows("profile.exclusion"))

    def cancelled(self, login=COLLEAGUE):
        attempt = self.shown_attempt(login)
        status, _ = self.timed(lambda: self.post(CANCEL, {"attempt": attempt}, login))
        self.assertEqual(status, 204)
        self.assertEqual(self.timed(lambda: self.owner(self.svc, "GET", "/api/state"))[0], 200)
        until(self, lambda: self.own_state(login) == "cancelled")

    def acted(self):
        return self.rows("signin.acted")

    def added_rows(self):
        """The `account.added` payloads, each colleague's identity checked present and then left out."""
        rows = self.rows("account.added")
        for row in rows:
            if row["by"] != "owner":
                self.assertTrue(row.get("identity"), row)
        return [{key: value for key, value in row.items() if key != "identity"} for row in rows]

    def replace_dir(self, name):
        """The owner removes a profile with the CLI and makes another of the name, which every directory reads
        as the same inode of (see `setUp`), as a filesystem that reuses a freed inode gives it."""
        shutil.rmtree(self.profiles / name)
        (self.profiles / name).mkdir(mode=0o700)


class GuestAccountRefusalTest(GuestAccountCase):
    def nothing_started(self):
        self.assertEqual(self.added, [])
        self.assertEqual(self.added_rows(), [])
        self.assertEqual(self.acted(), [])
        self.assertEqual(self.clients(), [])

    def no_sign_in_started(self):
        self.assertEqual(self.acted(), [])
        self.assertEqual(self.clients(), [])

    def test_no_login_header_creates_and_starts_nothing(self):
        svc = self.begin()
        for route in ROUTES:
            with self.subTest(route=route):
                got = self.still(svc, lambda: self.guest_post(svc, route, VALID[route], logins=()))
                self.assertEqual(got, (403, guest.NOT_SHARED_TEXT.encode() + b"\n"))
        self.nothing_started()

    def test_an_unlisted_login_creates_and_starts_nothing(self):
        svc = self.begin()
        for route in ROUTES:
            with self.subTest(route=route):
                got = self.still(svc, lambda: self.guest_post(
                    svc, route, VALID[route], logins=(STRANGER,)))
                self.assertEqual(got[0], 403)
        self.nothing_started()

    def test_two_login_headers_create_and_start_nothing(self):
        svc = self.begin()
        for route in ROUTES:
            for logins in ((COLLEAGUE, COLLEAGUE), (COLLEAGUE, SECOND)):
                with self.subTest(route=route, logins=logins):
                    got = self.still(svc, lambda: self.guest_post(
                        svc, route, VALID[route], logins=logins))
                    self.assertEqual(got[0], 403)
        self.nothing_started()

    def own_signin_attempt(self):
        return self.guest_view()["own_signin"]["attempt"]

    def removed_and_made_again(self):
        svc = self.begin()
        self.assertEqual(self.add()[0], 200)
        self.cancelled()
        return svc

    def test_the_owners_port_takes_no_guest_account_write(self):
        svc = self.begin()
        page = {"Origin": f"http://127.0.0.1:{svc.address[1]}", **JSON}
        for route in ROUTES:
            payload = json.dumps(VALID[route]).encode()
            with self.subTest(route=route):
                got = self.unchanged(svc, lambda: support.post_page(
                    svc.address, route, {**page, "X-Console-Token": self.owner_token()}, payload))
                self.assertEqual((got[0], got[2]), (404, b"not found\n"))
                got = self.unchanged(svc, lambda: support.post_page(
                    svc.address, route, page, payload))
                self.assertEqual((got[0], got[2]), (403, b"token refused\n"))
        self.nothing_started()

    def test_the_owners_port_refuses_each_guest_account_write_before_reading_its_body(self):
        svc = self.begin()
        for route in ROUTES:
            with self.subTest(route=route), socket.create_connection(svc.address, timeout=5) as sock:
                sock.sendall((
                    f"POST {route} HTTP/1.1\r\nHost: 127.0.0.1:{svc.address[1]}\r\n"
                    f"Origin: http://127.0.0.1:{svc.address[1]}\r\n"
                    f"X-Console-Token: {self.owner_token()}\r\n"
                    "Content-Type: application/json\r\nContent-Length: 64\r\n\r\n").encode())
                answer = b""
                while b"not found\n" not in answer:
                    got = sock.recv(4096)
                    if not got:
                        break
                    answer += got
                self.assertTrue(answer.startswith((b"HTTP/1.0 404", b"HTTP/1.1 404")), answer)
                self.assertTrue(answer.endswith(b"not found\n"), answer)
        self.nothing_started()

class GuestAccountTextTest(unittest.TestCase):
    def test_only_the_guest_texts_pass_through(self):
        for text in (guest.CONSENT_TEXT, guest.NO_OWN_SIGNIN_TEXT, guest.ACCOUNT_BUSY_TEXT,
                     guest.ACCOUNT_UNAVAILABLE_TEXT, guest.NOT_SHARED_TEXT, guest.REVOKED_TEXT):
            with self.subTest(text=text):
                self.assertEqual(guest.account_text(text), text)
        self.assertEqual(guest.account_text("no sign-in is running for work"),
                         guest.ACCOUNT_BUSY_TEXT)
        self.assertEqual(guest.account_text(account_remove.removing("work")),
                         guest.ACCOUNT_BUSY_TEXT)


if __name__ == "__main__":
    unittest.main()
