"""The guest door's policy (#1237): the access list, admission, the owner-port rule and the probe.

Run: just agent-workflow-tests
"""

import copy
import dataclasses
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import MappingProxyType

from agent_tools.console import account_remove, guest, movement, signin, sprints, view
from agent_tools.console import capacity as capacity_module
from agent_tools.console.event_log import (
    GOAL_STATED, INBOX_SEEN, SHARING_COLLEAGUE, SHARING_OWNER, SHARING_REMOVED, SHARING_TAILNET,
    Event, EventLog)
from agent_tools.console.guest import Access, GuestActor
from agent_tools.console.capacity import CapacityState
from agent_tools.console.sessions import SessionState
from agent_tools.console.signin import SignIn
from agent_tools.console.spend import Tokens
from agent_tools.console import project_question
from agent_tools.console.sprints import FAILED, STARTED, Manager, Notice
from agent_tools.console.suite_time import SuiteTime
from agent_tools.console.view import REGISTERED, InboxRecord, derive_view, encode_view
from . import test_console_view as cv
from . import test_console_view_coming_up as coming
from .test_console_view import message_at, message_rows, messaged_row, nudged_row, state as project_state
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_capacity import T, iso, reading_of, report, window
from .test_console_signin import SIGNED_IN

TAILNET = "desk.invented-tailnet.ts.net"
OTHER_HOST = "other.invented-tailnet.ts.net"
SELF = {"Self": {"DNSName": "DESK.invented-tailnet.ts.net."}}
COLLEAGUE = "colleague@example.invalid"
SECOND = "second@example.invalid"
STRANGER = "stranger@example.invalid"
OWNER_LOGIN = "owner@example.invalid"
FORGED = "forged-probe@example.invalid"
SELF_V4 = "100.64.0.10"
SELF_V6 = "fd7a:115c:a1e0::a"
OTHER_DEVICE_ADDRESS = "100.64.0.20"
OWN = {"Self": {"DNSName": TAILNET + ".", "TailscaleIPs": [SELF_V4, SELF_V6]}}

NOW = "2026-11-11T00:00:00.000000+00:00"
LONG_AGO = "2026-05-01T00:00:00.000000+00:00"


def access_rows():
    return [
        (SHARING_TAILNET, None, {"tailnet": TAILNET}),
        (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": ["owner/p01"]}),
        (SHARING_COLLEAGUE, None, {"login": SECOND, "projects": ["owner/p00", "owner/p01"]}),
        (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": ["owner/p00"]}),
        (SHARING_REMOVED, None, {"login": SECOND}),
    ]


class LogCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = NOW

    def open(self):
        log = EventLog(Path(self.tmp.name) / "console" / "events.sqlite3",
                       clock=lambda: self.now)
        self.addCleanup(log.close)
        return log


class AccessFoldTest(LogCase):
    def test_the_fold_reads_the_tailnet_and_colleagues(self):
        log = self.open()
        log.append(access_rows())
        events = log.events()
        whole = guest.access_list(events)
        halves = guest.access_list(events[3:], guest.access_list(events[:3]))
        for access in (whole, halves):
            self.assertIs(access.shared, True)
            self.assertEqual(dict(access.colleagues), {COLLEAGUE: frozenset({"owner/p00"})})

    def test_a_malformed_row_fails_closed(self):
        log = self.open()
        log.append([
            (SHARING_TAILNET, None, {"tailnet": TAILNET}),
            (SHARING_TAILNET, None, {"tailnet": "Not A Name"}),
            (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": ["owner/p01"]}),
            (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": []}),
            (SHARING_COLLEAGUE, None, {"login": "Colleague@Example.invalid",
                                       "projects": ["owner/p01"]}),
        ])
        access = guest.access_list(log.events())
        self.assertIs(access.shared, False)
        self.assertNotIn(COLLEAGUE, access.colleagues)
        self.assertNotIn("Colleague@Example.invalid", access.colleagues)


    def test_a_stored_name_only_turns_sharing_on(self):
        rows = [({"tailnet": OTHER_HOST}, True), ({"tailnet": None}, False),
                ({"shared": True}, True), ({"shared": False}, False),
                ({"shared": False, "tailnet": TAILNET}, False), ({"shared": 1}, False),
                ({"shared": "yes"}, False), ({"tailnet": "Not A Name"}, False), ([], False)]
        for payload, expected in rows:
            with self.subTest(payload=payload):
                access = guest.access_list([Event(1, NOW, SHARING_TAILNET, None, payload)])
                self.assertIs(access.shared, expected)
                self.assertFalse(hasattr(access, "tailnet"))


class SelfNameTest(unittest.TestCase):
    def test_the_self_name_table(self):
        rows = [(SELF, TAILNET), ({"Self": {"DNSName": TAILNET}}, TAILNET),
                (None, None), ([], None), ({}, None), ({"Self": None}, None),
                ({"Self": {}}, None), ({"Self": {"DNSName": ""}}, None),
                ({"Self": {"DNSName": 3}}, None),
                ({"Self": {"DNSName": "desk.example.com."}}, None),
                ({"Self": {"DNSName": "invented-tailnet.ts.net."}}, None),
                ({"Self": {"DNSName": TAILNET + ".."}}, None),
                ({"Self": {"DNSName": "a.b." + TAILNET + "."}}, None),
                ({"Self": {"DNSName": "extra." + TAILNET}}, None),
                ({"Self": {"DNSName": "DES\u212a.invented-tailnet.ts.net."}}, None),
                ({"Peer": {"x": {"DNSName": TAILNET + "."}}}, None)]
        for status, expected in rows:
            with self.subTest(status=status):
                self.assertEqual(guest.self_name(status), expected)

    def test_the_status_reader_runs_the_status_command(self):
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, stdout='{"Self": {}}', stderr="")

        self.assertEqual(guest.status_reader("/x/bin/tailscale", run=run)(), {"Self": {}})
        args, kwargs = calls[0]
        self.assertEqual(args, ["/x/bin/tailscale", "status", "--json"])
        self.assertEqual(kwargs["timeout"], 15.0)
        self.assertNotIn("shell", kwargs)

        def failing(error):
            def run(args, **kwargs):
                raise error
            return run

        rows = (
            ("a nonzero exit", lambda args, **kw: subprocess.CompletedProcess(
                args, 1, stdout='{"Self": {}}', stderr="")),
            ("unparsable output", lambda args, **kw: subprocess.CompletedProcess(
                args, 0, stdout="not json", stderr="")),
            ("an OSError", failing(OSError("no such file"))),
            ("a timeout", failing(subprocess.TimeoutExpired("x", 15))),
        )
        for name, row in rows:
            with self.subTest(row=name):
                self.assertIsNone(guest.status_reader("/x/bin/tailscale", run=row)())


class AdmissionTest(unittest.TestCase):
    def test_the_admission_table(self):
        access = guest.Access(True, MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})}))
        local = "localhost"
        rows = [
            (access, TAILNET, [local], [TAILNET], [COLLEAGUE], (COLLEAGUE, None)),
            (access, TAILNET, ["LOCALHOST"], [TAILNET.upper()], [COLLEAGUE], (COLLEAGUE, None)),
            (access, TAILNET, [local], [TAILNET], [COLLEAGUE.upper()], (COLLEAGUE, None)),
            (guest.NO_ACCESS, TAILNET, [local], [TAILNET], [COLLEAGUE],
             (None, guest.SHARING_OFF_TEXT)),
            (guest.NO_ACCESS, None, [local], [TAILNET], [COLLEAGUE],
             (None, guest.SHARING_OFF_TEXT)),
            (access, None, [local], [TAILNET], [COLLEAGUE], (None, guest.NAME_UNREAD_TEXT)),
            (access, TAILNET, [local], [OTHER_HOST], [COLLEAGUE], (None, guest.HOST_TEXT)),
            (access, OTHER_HOST, [local], [TAILNET], [COLLEAGUE], (None, guest.HOST_TEXT)),
        ]
        for hosts in ([TAILNET], ["localhost:80"], ["127.0.0.1"], [], [local, local]):
            rows.append((access, TAILNET, hosts, [TAILNET], [COLLEAGUE], (None, guest.HOST_TEXT)))
        for forwarded in ([], [TAILNET, TAILNET], [TAILNET + ":443"], [OTHER_HOST],
                          [TAILNET + ", " + OTHER_HOST]):
            rows.append((access, TAILNET, [local], forwarded, [COLLEAGUE],
                         (None, guest.HOST_TEXT)))
        for logins in ([], [COLLEAGUE, COLLEAGUE], [STRANGER], ["colleague@exämple.invalid"],
                       ["colleague@example.invalid x"]):
            rows.append((access, TAILNET, [local], [TAILNET], logins,
                         (None, guest.NOT_SHARED_TEXT)))
        for row_access, name, hosts, forwarded, logins, expected in rows:
            with self.subTest(name=name, hosts=hosts, forwarded=forwarded, logins=logins):
                self.assertEqual(guest.admit(row_access, name, hosts, forwarded, logins), expected)
        self.assertEqual(guest.REASON_CODES[guest.NAME_UNREAD_TEXT], "name_unread")
        for text in (guest.SHARING_OFF_TEXT, guest.NAME_UNREAD_TEXT, guest.HOST_TEXT,
                     guest.NOT_SHARED_TEXT):
            for secret in ("owner/p0", COLLEAGUE, STRANGER, TAILNET):
                self.assertNotIn(secret, text)


class OwnerLoginTest(unittest.TestCase):
    def test_only_the_exact_owner_login_is_the_owner(self):
        access = Access(True, MappingProxyType({}), OWNER_LOGIN)
        local = "localhost"
        table = [
            ([OWNER_LOGIN], True),
            ([OWNER_LOGIN.upper()], False),
            (["Owner@Example.invalid"], False),
            ([OWNER_LOGIN + "."], False),
            ([" " + OWNER_LOGIN + " "], False),
            (["owner@" + "exampl\u0435.invalid"], False),  # a Cyrillic e, split so the docs-tree login scan reads whole logins
            (["owner\uff20example.invalid"], False),  # a fullwidth @
            ([OWNER_LOGIN, OWNER_LOGIN], False),
            ([OWNER_LOGIN, STRANGER], False),
            ([], False),
        ]
        for logins, expected in table:
            with self.subTest(logins=logins):
                self.assertIs(guest.owner_of(access, logins), expected)
                self.assertEqual(
                    guest.admit(access, TAILNET, [local], [TAILNET], logins),
                    (guest.OWNER_ROLE, None) if expected else (None, guest.NOT_SHARED_TEXT))
                self.assertIs(guest.reading(access, TAILNET, [local], [TAILNET], logins, [], [])["admitted"],
                              expected)
        kelvin = Access(True, MappingProxyType({}), "k@example.invalid")  # a Kelvin sign for the letter k
        self.assertIs(guest.owner_of(kelvin, ["\u212a@example.invalid"]), False)
        self.assertEqual(guest.admit(kelvin, TAILNET, [local], [TAILNET], ["\u212a@example.invalid"]),
                         (None, guest.NOT_SHARED_TEXT))
        self.assertIs(guest.owner_of(kelvin, ["k@example.invalid"]), True)
        for none in (guest.NO_ACCESS, Access(True, MappingProxyType({})), Access(True, MappingProxyType({}), None)):
            self.assertIs(guest.owner_of(none, [OWNER_LOGIN]), False)
            self.assertIs(guest.owner_of(none, [""]), False)
        # the host checks come first, and a listed owner is still the owner
        self.assertEqual(guest.admit(access, TAILNET, [local], [OTHER_HOST], [OWNER_LOGIN]),
                         (None, guest.HOST_TEXT))
        self.assertEqual(guest.admit(access, None, [local], [TAILNET], [OWNER_LOGIN]),
                         (None, guest.NAME_UNREAD_TEXT))
        self.assertEqual(guest.admit(Access(False, MappingProxyType({}), OWNER_LOGIN), TAILNET, [local],
                                     [TAILNET], [OWNER_LOGIN]), (None, guest.SHARING_OFF_TEXT))
        listed = Access(True, MappingProxyType({OWNER_LOGIN: frozenset({"owner/p01"})}), OWNER_LOGIN)
        self.assertEqual(guest.admit(listed, TAILNET, [local], [TAILNET], [OWNER_LOGIN]),
                         (guest.OWNER_ROLE, None))
        # a changed or cleared owner login is a revocation; a first or an unchanged one is not
        for before, after, expected in [
                (OWNER_LOGIN, None, True), (OWNER_LOGIN, "other@example.invalid", True),
                (OWNER_LOGIN, OWNER_LOGIN, False), (None, OWNER_LOGIN, False), (None, None, False)]:
            with self.subTest(before=before, after=after):
                self.assertIs(guest.revokes(Access(True, MappingProxyType({}), before),
                                            Access(True, MappingProxyType({}), after)), expected)

    def test_the_owner_rows_fold_into_the_access_list(self):
        def fold(*payloads):
            return guest.access_list([Event(n, NOW, SHARING_OWNER, None, payload)
                                      for n, payload in enumerate(payloads, 1)]).owner

        self.assertIsNone(guest.NO_ACCESS.owner)
        self.assertEqual(fold({"login": OWNER_LOGIN}), OWNER_LOGIN)
        self.assertEqual(fold({"login": OWNER_LOGIN}, {"login": "other@example.invalid"}), "other@example.invalid")
        self.assertIsNone(fold({"login": OWNER_LOGIN}, {"login": None}))
        for malformed in ({"login": "Owner@Example.invalid"}, {"login": 3}, {"login": [OWNER_LOGIN]}, {},
                          {"login": " " + OWNER_LOGIN}, [], None, "owner"):
            with self.subTest(malformed=malformed):
                self.assertIsNone(fold({"login": OWNER_LOGIN}, malformed))
        halves = guest.access_list([Event(2, NOW, SHARING_OWNER, None, {"login": None})],
                                   guest.access_list([Event(1, NOW, SHARING_OWNER, None, {"login": OWNER_LOGIN})]))
        self.assertIsNone(halves.owner)

    def test_the_owner_body_is_strict(self):
        self.assertEqual(guest.parse_owner(json.dumps({"login": OWNER_LOGIN}).encode()), OWNER_LOGIN)
        self.assertEqual(guest.parse_owner(b'{"login": "Owner@Example.invalid"}'), OWNER_LOGIN)
        self.assertIsNone(guest.parse_owner(b'{"login": null}'))
        for body in (b'{"login": 3}', b'{"login": "not a login"}', b'{}', b'[]', b'{"login": null, "x": 1}',
                     b'{"login": "a@example.invalid", "login": "b@example.invalid"}', b"nope"):
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    guest.parse_owner(body)


class OwnerPortTest(unittest.TestCase):
    def test_identity_and_forwarding_headers_are_refused(self):
        for names, expected in [
            (["Host", "Origin"], None),
            (["Host", "Tailscale-User-Login"], guest.OWNER_PORT_TEXT),
            (["tailscale-user-name"], guest.OWNER_PORT_TEXT),
            (["TAILSCALE-USER-PROFILE-PIC"], guest.OWNER_PORT_TEXT),
            (["Tailscale-Headers-Info"], guest.OWNER_PORT_TEXT),
            (["X-Forwarded-For"], guest.OWNER_PORT_TEXT),
            (["x-forwarded-for"], guest.OWNER_PORT_TEXT),
            (["X-Forwarded-Host"], None),
        ]:
            with self.subTest(names=names):
                self.assertEqual(guest.owner_port_refusal(names), expected)


    def test_the_refusal_names_the_guest_socket(self):
        self.assertIn("guest socket", guest.OWNER_PORT_TEXT)
        self.assertNotIn("guest port", guest.OWNER_PORT_TEXT)


class ProbeTest(unittest.TestCase):
    def test_whoami_counts_without_echoing_logins(self):
        forged = FORGED
        result = guest.whoami(["localhost"], [TAILNET], [COLLEAGUE, forged], ["100.64.0.1"],
                              [forged])
        self.assertEqual(result, {"host": "localhost", "hosts": 1, "forwarded_host": TAILNET,
                                  "forwarded_hosts": 1, "login_headers": 2,
                                  "forwarded_for": True, "probe_login_arrived": True})
        self.assertNotIn(COLLEAGUE, json.dumps(result))
        self.assertEqual(guest.whoami([], [], [], [], []),
                         {"host": None, "hosts": 0, "forwarded_host": None, "forwarded_hosts": 0,
                          "login_headers": 0, "forwarded_for": False,
                          "probe_login_arrived": False})
        twice = guest.whoami(["localhost"], [TAILNET], ["a@example.invalid"], [],
                             ["a@example.invalid", "a@example.invalid"])
        self.assertFalse(twice["probe_login_arrived"])


class ReadingTest(unittest.TestCase):
    def test_the_reading_table(self):
        access = Access(True, MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})}))
        other_probe = "other-probe@example.invalid"
        loc = ["localhost"]
        rows = [
            (access, TAILNET, loc, [TAILNET], [COLLEAGUE], ["100.64.0.1"], [],
             {"admitted": True, "forwarded_for": True, "forwarded_host": TAILNET,
              "forwarded_host_form": "exact", "forwarded_hosts": 1, "host": "localhost",
              "host_local": True, "hosts": 1, "login_headers": 1, "login_valid": True,
              "probe": False, "probe_login_arrived": False, "reason": None, "client": "unknown"}),
            (access, TAILNET, loc, [TAILNET + ":443"], [COLLEAGUE], [], [],
             {"admitted": False, "reason": "host", "forwarded_host_form": "with_port",
              "forwarded_host": TAILNET + ":443"}),
            (access, TAILNET, loc, [TAILNET.upper()], [COLLEAGUE], [], [],
             {"admitted": True, "forwarded_host_form": "exact", "forwarded_host": TAILNET.upper()}),
            (access, TAILNET, loc, [OTHER_HOST], [COLLEAGUE], [], [],
             {"forwarded_host_form": "other", "reason": "host", "forwarded_host": None}),
            (access, TAILNET, loc, [], [COLLEAGUE], [], [],
             {"forwarded_hosts": 0, "forwarded_host": None, "forwarded_host_form": "none",
              "reason": "host"}),
            (access, TAILNET, loc, [TAILNET, TAILNET], [COLLEAGUE], [], [],
             {"forwarded_hosts": 2, "forwarded_host": None, "forwarded_host_form": "none",
              "reason": "host"}),
            (access, TAILNET, [TAILNET], [TAILNET], [COLLEAGUE], [], [],
             {"host_local": False, "reason": "host", "host": TAILNET, "admitted": False}),
            (access, TAILNET, ["localhost", "localhost"], [TAILNET], [COLLEAGUE], [], [],
             {"host_local": False, "hosts": 2, "host": None, "reason": "host"}),
            (access, TAILNET, ["LOCALHOST"], [TAILNET], [COLLEAGUE], [], [],
             {"host_local": True, "host": "LOCALHOST", "admitted": True}),
            (access, TAILNET, loc, [TAILNET], [STRANGER], [], [],
             {"admitted": False, "reason": "not_shared", "login_headers": 1}),
            (access, TAILNET, loc, [TAILNET], [COLLEAGUE, COLLEAGUE], [], [],
             {"login_headers": 2, "reason": "not_shared"}),
            (access, TAILNET, loc, [TAILNET], [], [], [], {"login_headers": 0, "reason": "not_shared"}),
            (guest.NO_ACCESS, None, loc, [TAILNET], [COLLEAGUE], [], [],
             {"reason": "sharing_off", "forwarded_host_form": "other"}),
            (access, None, loc, [TAILNET], [COLLEAGUE], [], [],
             {"admitted": False, "reason": "name_unread", "forwarded_host_form": "other"}),
            (access, TAILNET, loc, [STRANGER], [COLLEAGUE], [], [],
             {"forwarded_host": None, "forwarded_host_form": "other"}),
            (access, TAILNET, loc, ["a" * 300], [COLLEAGUE], [], [], {"forwarded_host": None}),
            (access, TAILNET, loc, [TAILNET], [FORGED], [], [FORGED],
             {"probe": True, "probe_login_arrived": True, "reason": "not_shared"}),
            (access, TAILNET, loc, [TAILNET], [COLLEAGUE], ["100.64.0.1"], [FORGED],
             {"probe": True, "probe_login_arrived": False, "admitted": True}),
            (access, TAILNET, loc, [TAILNET], [FORGED], ["100.64.0.1"], [other_probe],
             {"probe": False, "probe_login_arrived": True}),
            (access, TAILNET, loc, [TAILNET], [COLLEAGUE], [], [other_probe],
             {"probe": False, "probe_login_arrived": False}),
            (access, TAILNET, loc, [TAILNET], [FORGED.upper()], [], [FORGED.upper()],
             {"probe": True, "probe_login_arrived": True}),
            (access, TAILNET, loc, [TAILNET], [COLLEAGUE], [], [FORGED, FORGED], {"probe": False}),
            (access, TAILNET, loc, [TAILNET], [FORGED + ", " + COLLEAGUE], ["100.64.0.1"], [FORGED],
             {"login_headers": 1, "login_valid": False, "probe": True,
              "probe_login_arrived": False, "reason": "not_shared"}),
            (access, TAILNET, loc, [TAILNET], [COLLEAGUE, COLLEAGUE], [], [], {"login_valid": True}),
            (access, TAILNET, loc, [TAILNET], [COLLEAGUE, "not a login"], [], [], {"login_valid": False}),
            (access, TAILNET, loc, [TAILNET], [], [], [], {"login_valid": False}),
        ]
        self.assertEqual(guest.PROBE_LOGIN, FORGED)
        for a, name, hosts, forwarded_hosts, logins, forwarded, probes, expected in rows:
            with self.subTest(name=name, hosts=hosts, forwarded_hosts=forwarded_hosts, logins=logins,
                              forwarded=forwarded, probes=probes):
                result = guest.reading(a, name, hosts, forwarded_hosts, logins, forwarded, probes)
                self.assertEqual(set(result), set(guest.READING_MEMBERS))
                if len(expected) == len(guest.READING_MEMBERS):
                    self.assertEqual(result, expected)
                for name, value in expected.items():
                    self.assertEqual(result[name], value, name)
                text = json.dumps(result).lower()
                for secret in (COLLEAGUE, STRANGER, FORGED, "other-probe"):
                    self.assertNotIn(secret, text)


class ClientTest(unittest.TestCase):
    def test_the_own_addresses_table(self):
        rows = [
            (OWN, {SELF_V4, SELF_V6}),
            ({"Self": {"TailscaleIPs": ["::ffff:100.64.0.10"]}}, {SELF_V4}),
            (None, set()),
            ({}, set()),
            ({"Self": None}, set()),
            ({"Self": {}}, set()),
            ({"Self": {"TailscaleIPs": []}}, set()),
            ({"Self": {"TailscaleIPs": SELF_V4}}, set()),
            ({"Self": {"TailscaleIPs": [SELF_V4, 7]}}, set()),
            ({"Self": {"TailscaleIPs": [SELF_V4, "not-an-address"]}}, set()),
            ({"Self": {"TailscaleIPs": ["100.064.0.10"]}}, set()),
            ({"Self": {"TailscaleIPs": [SELF_V4, "fd7a:115c:a1e0::a%eth0"]}}, set()),
        ]
        for status, expected in rows:
            with self.subTest(status=status):
                self.assertEqual({str(a) for a in guest.own_addresses(status)}, expected)

    def test_the_client_table(self):
        own = guest.own_addresses(OWN)
        rows = [
            ([SELF_V4], own, "this_host"),
            ([" 100.64.0.10 "], own, "this_host"),
            (["\t100.64.0.10\t"], own, "this_host"),
            (["\u00a0100.64.0.20\u00a0"], own, "unknown"),
            (["\u00a0100.64.0.10"], own, "unknown"),
            (["100.64.0.20\u2003"], own, "unknown"),
            (["100.64.0.20\n"], own, "unknown"),
            (["FD7A:115C:A1E0:0:0:0:0:A"], own, "this_host"),
            (["::ffff:100.64.0.10"], own, "this_host"),
            ([OTHER_DEVICE_ADDRESS], own, "other_device"),
            (["fd7a:115c:a1e0::14"], own, "other_device"),
            ([], own, "unknown"),
            ([SELF_V4, OTHER_DEVICE_ADDRESS], own, "unknown"),
            (["100.64.0.20, 100.64.0.10"], own, "unknown"),
            (["not-an-address"], own, "unknown"),
            ([""], own, "unknown"),
            (["fd7a:115c:a1e0::a%eth0"], own, "unknown"),
            (["::ffff:100.64.0.10%1"], own, "unknown"),
            ([OTHER_DEVICE_ADDRESS], frozenset(), "unknown"),
            ([SELF_V4], frozenset(), "unknown"),
        ]
        self.assertEqual(guest.CLIENT_FORMS, ("this_host", "other_device", "unknown"))
        for forwarded, addresses, expected in rows:
            with self.subTest(forwarded=forwarded, own=bool(addresses)):
                self.assertEqual(guest.client_of(forwarded, addresses), expected)

    def test_the_reading_never_keeps_an_address_as_a_host(self):
        access = Access(True, MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})}))
        for value in (OTHER_DEVICE_ADDRESS, OTHER_DEVICE_ADDRESS + ":443", SELF_V4 + ":8", "0100.064.0.5",
                      "1684300805", "0x64000005", "0x64.0.0.5:443", OTHER_DEVICE_ADDRESS + ".",
                      OTHER_DEVICE_ADDRESS + ".:443", "1684300805.", "0x64000005.:8", "100.64.0.5.."):
            with self.subTest(value=value):
                r = guest.reading(access, TAILNET, [value], [value], [COLLEAGUE], [], [])
                self.assertEqual((r["host"], r["forwarded_host"]), (None, None))
                self.assertEqual(r["host_local"], False)
                text = json.dumps(r)
                for part in ("100.64", "1684300805", "0x64"):
                    self.assertNotIn(part, text)
        for host, forwarded in (("localhost", TAILNET), ("LocalHost", TAILNET.upper()),
                                (TAILNET, TAILNET + ":443"), (TAILNET + ":443", "localhost")):
            with self.subTest(host=host, forwarded=forwarded):
                r = guest.reading(access, TAILNET, [host], [forwarded], [COLLEAGUE], [], [])
                self.assertEqual((r["host"], r["forwarded_host"]), (host, forwarded))
        for value in (OTHER_HOST, OTHER_HOST + ":443", "v4.example", "a1.b2.example:8", TAILNET + ":8"):
            with self.subTest(value=value):
                r = guest.reading(access, TAILNET, [value], [value], [COLLEAGUE], [], [])
                self.assertEqual((r["host"], r["forwarded_host"]), (None, None))

    def test_a_host_carrying_the_clients_address_is_not_kept(self):
        access = Access(True, MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})}))
        own = guest.own_addresses(OWN)
        for address, forwarded in ((OTHER_DEVICE_ADDRESS, [OTHER_DEVICE_ADDRESS]),
                                   (OTHER_DEVICE_ADDRESS, [" " + OTHER_DEVICE_ADDRESS + "\t"]),
                                   (OTHER_DEVICE_ADDRESS, ["::ffff:" + OTHER_DEVICE_ADDRESS]),
                                   (OTHER_DEVICE_ADDRESS, [SELF_V4 + ", " + OTHER_DEVICE_ADDRESS]),
                                   (SELF_V4, [SELF_V4])):
            for value in (address + ".example.invalid", "A." + address + ".example",
                          address + ".example.invalid:443"):
                with self.subTest(forwarded=forwarded, value=value):
                    r = guest.reading(access, TAILNET, [value], [value], [COLLEAGUE], forwarded, [],
                                      own=own)
                    self.assertEqual((r["host"], r["forwarded_host"]), (None, None))
                    text = json.dumps(r)
                    for part in ("100.64", "example.invalid"):
                        self.assertNotIn(part, text)
        r = guest.reading(access, TAILNET, ["localhost"], [TAILNET], [COLLEAGUE],
                          [OTHER_DEVICE_ADDRESS], [], own=own)
        self.assertEqual((r["host"], r["forwarded_host"]), ("localhost", TAILNET))

    def test_a_host_spelling_the_clients_address_in_any_encoding_is_not_kept(self):
        access = Access(True, MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})}))
        own = guest.own_addresses(OWN)
        client = OTHER_DEVICE_ADDRESS  # 100.64.0.20
        for value in ("app-64400014.example.invalid", "magic-c0a80101.nip.io",
                      "100-064-000-020.example.invalid", "app.1681915924.example.invalid",
                      "fd7a-115c-a1e0-0-0-0-0-a.example.invalid", "100-64-0-20.example.invalid",
                      "0x64400014.example.invalid", "x.0144.0100.0.0024.example.invalid"):
            for host, forwarded in ((value, value), ("localhost", value), (value, TAILNET)):
                with self.subTest(value=value, host=host, forwarded=forwarded):
                    r = guest.reading(access, TAILNET, [host], [forwarded], [COLLEAGUE], [client], [],
                                      own=own)
                    self.assertEqual(r["host"], "localhost" if host == "localhost" else None)
                    self.assertEqual(r["forwarded_host"], TAILNET if forwarded == TAILNET else None)
                    self.assertNotIn(value, json.dumps(r))

    def test_the_reading_keeps_only_the_comparison(self):
        access = Access(True, MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})}))
        own = guest.own_addresses(OWN)
        for forwarded, expected in (([SELF_V4], "this_host"), ([OTHER_DEVICE_ADDRESS], "other_device"),
                                    ([], "unknown")):
            with self.subTest(forwarded=forwarded):
                r = guest.reading(access, TAILNET, ["localhost"], [TAILNET], [COLLEAGUE],
                                  forwarded, [], own=own)
                self.assertEqual(r["client"], expected)
                self.assertEqual(set(r), set(guest.READING_MEMBERS))
                self.assertIn("client", guest.READING_MEMBERS)
                self.assertEqual(guest.READING_MEMBERS, tuple(sorted(guest.READING_MEMBERS)))
                text = json.dumps(r)
                for value in (SELF_V4, SELF_V6, OTHER_DEVICE_ADDRESS, "100.64"):
                    self.assertNotIn(value, text)


class ParseTest(unittest.TestCase):
    def test_the_write_bodies_parse(self):
        self.assertIs(guest.parse_sharing(b'{"shared": true}'), True)
        self.assertIs(guest.parse_sharing(b'{"shared": false}'), False)
        self.assertEqual(
            guest.parse_colleague(json.dumps(
                {"login": "Colleague@Example.invalid",
                 "projects": ["owner/p01", "owner/p00"]}).encode()),
            (COLLEAGUE, ("owner/p00", "owner/p01")))
        self.assertEqual(guest.parse_removal(json.dumps({"login": COLLEAGUE}).encode()), COLLEAGUE)

    def test_a_malformed_body_is_refused(self):
        def colleague(**changes):
            return json.dumps({"login": COLLEAGUE, "projects": ["owner/p01"], **changes}).encode()

        sharing = [b'{"tailnet": "desk.invented-tailnet.ts.net"}', b'{"tailnet": null}',
                   b'{"shared": true, "tailnet": "desk.invented-tailnet.ts.net"}',
                   b'{"shared": 1}', b'{"shared": "true"}', b'{"shared": null}',
                   b'{"shared": true, "shared": false}', b"[]", b"not json"]
        for body in sharing:
            with self.subTest(parser="sharing", body=body):
                with self.assertRaises(ValueError):
                    guest.parse_sharing(body)
        for body in [colleague(projects=[]), colleague(projects=["owner/p01", "owner/p01"]),
                     colleague(projects=[""]),
                     colleague(projects=[f"owner/p{n:02d}" for n in range(51)]),
                     colleague(login="colleague.example.invalid"),
                     colleague(login="colleague @example.invalid"),
                     colleague(extra=1)]:
            with self.subTest(parser="colleague", body=body):
                with self.assertRaises(ValueError):
                    guest.parse_colleague(body)
        for body in [b"not json", b'{"login": "colleague.example.invalid"}',
                     json.dumps({"login": COLLEAGUE, "extra": 1}).encode()]:
            with self.subTest(parser="removal", body=body):
                with self.assertRaises(ValueError):
                    guest.parse_removal(body)


class RetentionTest(LogCase):
    def test_retention_keeps_the_access_list_in_force(self):
        log = self.open()
        self.now = LONG_AGO
        log.append([
            (SHARING_TAILNET, None, {"tailnet": OTHER_HOST}),
            (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": ["owner/p01"]}),
            (SHARING_COLLEAGUE, None, {"login": SECOND, "projects": ["owner/p01"]}),
            (SHARING_TAILNET, None, {"tailnet": TAILNET}),
            (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": ["owner/p00"]}),
            (SHARING_REMOVED, None, {"login": SECOND}),
        ])
        before = guest.access_list(log.events())
        self.now = NOW
        log.retain()
        after = guest.access_list(log.events())
        self.assertEqual(after, before)
        self.assertIs(after.shared, True)
        self.assertEqual(
            [(event.kind, event.payload) for event in log.events()
             if event.kind in (SHARING_TAILNET, SHARING_COLLEAGUE, SHARING_REMOVED)],
            [(SHARING_TAILNET, {"tailnet": TAILNET}),
             (SHARING_COLLEAGUE, {"login": COLLEAGUE, "projects": ["owner/p00"]})])

    def test_retention_keeps_the_newest_owner_row(self):
        log = self.open()
        self.now = LONG_AGO
        log.append([
            (SHARING_OWNER, None, {"login": OWNER_LOGIN}),
            (SHARING_OWNER, None, {"login": None}),
            (SHARING_OWNER, None, {"login": "other@example.invalid"}),
        ])
        before = guest.access_list(log.events())
        self.now = NOW
        log.retain()
        self.assertEqual(guest.access_list(log.events()), before)
        self.assertEqual(before.owner, "other@example.invalid")
        self.assertEqual([event.payload for event in log.events() if event.kind == SHARING_OWNER],
                         [{"login": "other@example.invalid"}])


def at(n):
    return f"2026-11-11T00:00:{n:02d}.000000+00:00"


def guest_inputs():
    events = [
        Event(1, at(1), REGISTERED, "owner/p00", {"root": "/srv/p00"}),
        Event(2, at(2), REGISTERED, "owner/p01", {"root": "/srv/p01"}),
        Event(3, at(3), GOAL_STATED, "owner/p00", {"sprint_id": "s-p00", "goal": "other-goal-zq7"}),
        Event(4, at(4), GOAL_STATED, "owner/p01", {"sprint_id": "s-p01", "goal": "own-goal-zq8"}),
        Event(5, at(5), INBOX_SEEN, "owner/p00", inbox_item("owner/p00", "k-p00")),
        Event(6, at(6), INBOX_SEEN, "owner/p01", inbox_item("owner/p01", "k-p01")),
    ]
    return {
        "states": view.project_states(events).values(),
        "sprints": sprints.sprint_states(events),
        "records": view.inbox_records(events),
        "sessions": [SessionState("sid-p00", "/srv/p00", "/srv/p00", "idle", None, 7, at(7), None),
                     SessionState("sid-p01", "/srv/p01", "/srv/p01", "idle", None, 8, at(8), None),
                     SessionState("sid-x", "/srv/unregistered-zq9", "/srv/unregistered-zq9",
                                  "idle", None, 9, at(9), None)],
        "owner_notices": {"owner/p00": (Notice(1, at(10), "heads-up", "other-notice-zq6"),)},
        "suite_time": {"owner/p00": SuiteTime((111,), "other-suite-zq5"), "owner/p01": SuiteTime((222,), "own-suite-zq4")},
        "now_ms": 1_000,
    }


def inbox_item(project_id, key):
    return {"key": key, "project_id": project_id, "repo": project_id, "issue": 7,
            "comment_id": 11, "url": f"https://example.test/{key}",
            "reason": "question", "question": "Which one?", "questions": [],
            "items": [], "answered": False, "held_work": 1}


class ScopeTest(unittest.TestCase):
    def test_scoped_inputs_keep_only_the_guest_projects(self):
        inputs = guest_inputs()
        everything = encode_view(derive_view(**inputs))
        for marker in (b"owner/p00", b"/srv/p00", b"other-goal-zq7", b"other-notice-zq6",
                       b"unregistered-zq9", b"other-suite-zq5"):
            self.assertIn(marker, everything)
        kept = guest.scoped(inputs, frozenset({"owner/p01"}))
        self.assertEqual([session.session_id for session in kept["sessions"]], ["sid-p01"])
        self.assertEqual([state.project_id for state in kept["states"]], ["owner/p01"])
        self.assertEqual(kept["owner_notices"], {})
        self.assertEqual(list(kept["suite_time"]), ["owner/p01"])
        scoped = encode_view(guest.scrub(derive_view(**kept)))
        for marker in (b"owner/p00", b"/srv/p00", b"other-goal-zq7", b"other-notice-zq6",
                       b"unregistered-zq9", b"other-suite-zq5"):
            self.assertNotIn(marker, scoped)
        for marker in (b"own-goal-zq8", b"owner/p01", b"own-suite-zq4"):
            self.assertIn(marker, scoped)

    def test_owner_only_inputs_are_reset(self):
        result = guest.scoped({name: () if name == "prompt_items" else object()
                               for name in guest.OWNER_ONLY_INPUTS},
                              frozenset())
        for name, reset in guest.OWNER_ONLY_INPUTS.items():
            with self.subTest(name=name):
                self.assertEqual(result[name], reset)

    def test_a_guest_scope_takes_the_console_faults_the_owner_view_is_given_and_shows_none(self):
        result = guest.scoped({"console_faults": [{"kind": "listing_unreadable", "account": "work", "root": "/x"}]},
                              frozenset())
        self.assertEqual(result["console_faults"], ())

    def test_a_guest_view_carries_no_prompt_item(self):
        self.assertEqual(guest.OWNER_ONLY_INPUTS["prompt_items"], ())
        result = guest.scoped({"prompt_items": [{"sprint_id": "x"}]}, frozenset())
        self.assertEqual(result["prompt_items"], ())

    def test_a_guest_view_carries_the_prompt_items_of_the_sprints_the_login_started(self):
        mine, theirs, elsewhere = (
            {"sprint_id": "a", "project_id": "p1"}, {"sprint_id": "b", "project_id": "p1"},
            {"sprint_id": "a", "project_id": "p2"})
        items = [mine, theirs, elsewhere]
        self.assertEqual(guest.scoped({"prompt_items": items}, frozenset({"p1"}),
                                      frozenset({"a"}))["prompt_items"], (mine,))
        self.assertEqual(guest.scoped({"prompt_items": items}, frozenset({"p1"}))["prompt_items"], ())
        marked = guest.mark_steer(
            {"projects": [], "inbox": {"open": [{"reason": "permission", "sprint_id": "a",
                                                 "key": "permission/1", "project_id": "p1"},
                                                {"reason": "permission", "sprint_id": "b",
                                                 "key": "permission/2", "project_id": "p1"}],
                                       "answered": []}},
            COLLEAGUE, frozenset({"a"}))
        self.assertEqual([i["steer"] for i in marked["inbox"]["open"]], [True, False])

    def test_a_guest_view_keeps_the_gone_managers_of_the_sprints_it_keeps(self):
        inputs = guest_inputs()
        inputs["gone_sprints"] = frozenset({"s-p00", "s-p01", "unknown"})
        self.assertEqual(guest.scoped(inputs, frozenset({"owner/p01"}))["gone_sprints"], frozenset({"s-p01"}))
        self.assertEqual(guest.scoped(inputs, frozenset())["gone_sprints"], frozenset())
        self.assertNotIn("gone_sprints", guest.scoped({"now_ms": 1}, frozenset()))

    def test_a_guest_view_keeps_the_open_steps_of_the_sprints_it_keeps(self):
        inputs = guest_inputs()
        step = movement.OpenStep("Bash", "wait", 1)
        inputs["steps"] = {"s-p00": step, "s-p01": step, "unknown": step}
        self.assertEqual(guest.scoped(inputs, frozenset({"owner/p01"}))["steps"], {"s-p01": step})
        self.assertEqual(guest.scoped(inputs, frozenset())["steps"], {})

    def test_an_unclassified_input_is_refused(self):
        with self.assertRaisesRegex(ValueError, "new_member"):
            guest.scoped({"now_ms": 1, "new_member": 2}, frozenset())

    def test_a_guests_home_holds_only_his_project_his_cards_and_his_conversations(self):
        now = cv.T0_MS + 10 * cv.DAY
        ids = {"owner/p00": ("0" * 16, "1" * 16), "owner/p01": ("2" * 16, "3" * 16)}
        sprint_states, records, questions, gaps = {}, {}, {}, {}
        for pid, (mine_id, done_id) in ids.items():
            tag = pid[-3:]
            # a sprint the login started, waiting on him with a brief card; a sprint finished three days ago
            sprint_states[mine_id] = dataclasses.replace(
                cv.briefed(cv.sprint(mine_id, pid), at=cv.iso(now - cv.DAY)), started_by=COLLEAGUE)
            finished = cv.closed(cv.reported(cv.started(done_id), now - 4 * cv.DAY), now - 3 * cv.DAY,
                                 ((12, "landed"),))
            sprint_states[done_id] = dataclasses.replace(finished, project_id=pid)
            records[(pid, f"k-{tag}")] = InboxRecord(inbox_item(pid, f"k-{tag}"), "t1", "u1")  # the owner's card
            questions[pid] = [
                project_question.AskedQuestion(f"q-own-{tag}", f"Own thread {tag}-zq2?", message_at(1), 1, by=COLLEAGUE),
                project_question.AskedQuestion(f"q-owner-{tag}", f"Owner thread {tag}-zq3?", message_at(2), 2)]
            gaps[pid] = {"reason": f"no read command {tag}-zq4", "since": message_at(3)}
        inputs = {"states": [cv.state(pid, n) for n, pid in enumerate(ids, 1)], "sprints": sprint_states, "records": records,
                  "health": {pid: view.ReadState(True, "r1") for pid in ids},
                  "project_questions": questions, "production_gaps": gaps, "now_ms": now}
        own = frozenset({ids["owner/p01"][0]})
        kept = guest.scoped(inputs, frozenset({"owner/p01"}), own, COLLEAGUE)
        shown = guest.mark_steer(guest.scrub(derive_view(**kept)), COLLEAGUE, own)
        home = shown["home"]
        self.assertEqual([row["project_id"] for row in home["projects"]["all"]], ["owner/p01"])
        self.assertEqual(home["projects"]["all"][0]["text"], "1 waiting for you")
        # his own brief card, and the owner's card of his project (read-only: `steer` false), never the other project's
        self.assertEqual(home["decisions"]["order"], ["brief/" + ids["owner/p01"][0], "k-p01"])
        self.assertEqual({item["key"]: item["steer"] for item in shown["inbox"]["open"]},
                         {"brief/" + ids["owner/p01"][0]: True, "k-p01": False})
        self.assertEqual({pid: [c["subject"] for c in found] for pid, found in home["conversations"].items()},
                         {"owner/p01": ["Own thread p01-zq2?"]})
        self.assertEqual({pid: [o["text"] for o in found] for pid, found in home["outcomes"].items()},
                         {"owner/p01": ["Ship the importer"]})
        self.assertEqual(home["production_gaps"], {"owner/p01": {"reason": "no read command p01-zq4", "since": message_at(3)}})
        encoded = json.dumps(home, sort_keys=True)
        for marker in ("owner/p00", "p00-zq", ids["owner/p00"][0], ids["owner/p00"][1], "k-p00"):
            self.assertNotIn(marker, encoded)
        self.assertIn("p01-zq4", encoded)
        # a colleague view with no reader still has no home, and the owner's view reads the owner's cards
        self.assertNotIn("home", derive_view(**{**kept, "viewer": None}))
        self.assertEqual(sorted(derive_view(**inputs)["home"]["decisions"]["order"]), ["k-p00", "k-p01"])

    def test_scrub_removes_the_owner_members(self):
        access = Access(True, MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})}))
        owner_view = derive_view([], sharing=guest.sharing_entry(access, TAILNET, "serving"))
        owner_view["spend"] = {"x": 1}
        owner_view["unmanaged"] = [{"root": "/srv/x"}]
        owner_view["profile_sessions"] = {"work": 1}
        owner_view["console_faults"] = [{"kind": "listing_unreadable",
                                         "text": f"The sessions of {COLLEAGUE} could not be read"}]
        result = guest.scrub(owner_view)
        self.assertNotIn("sharing", result)
        resets = {"unmanaged": [], "profile_sessions": {}, "signin_runs": {}, "console_faults": [],
                  "accounts_added": [], "pin": None, "pin_launches": [], "registration": None,
                  "digest": None, "activation": None, "spend": None,
                  "capacity": dict(capacity_module.EMPTY), "pool": guest.EMPTY_POOL}
        for name, reset in resets.items():
            with self.subTest(name=name):
                self.assertEqual(result[name], reset)
        encoded = encode_view(result)
        for secret in (COLLEAGUE.encode(), TAILNET.encode()):
            self.assertNotIn(secret, encoded)

    def test_scrub_says_the_manager_is_in_a_step_without_naming_it(self):
        rows = message_rows(messaged_row(3, "leave the schema alone"), nudged_row(4, 3, True))
        folded = sprints.sprint_states(rows)
        (sprint_id,) = folded
        now = int(datetime.fromisoformat(message_at(4)).timestamp() * 1000) + 60_000
        began = now - 90_000
        secret = "Wait for zq-distinct-nightly build"

        def sprint_of(steps):
            view_ = derive_view([project_state("p00", 1)], sprints=folded, now_ms=now, nudges=True, steps=steps)
            return view_, sprint_nodes(view_)[0]

        owner, own = sprint_of({sprint_id: movement.OpenStep("Bash", secret, began)})
        self.assertIn(secret, own["tell_text"])
        scrubbed = guest.scrub(owner)
        (shown,) = sprint_nodes(scrubbed)
        self.assertEqual(shown["tell_text"], guest.TELL_STEP_GUEST_TEXT)
        self.assertEqual(shown["tell_since"], own["tell_since"])
        self.assertIsInstance(shown["tell_since"], str)
        self.assertEqual({m["state_text"] for m in shown["messages"]}, {"sent, " + sprints.PICKUP_STEP_TEXT})
        self.assertNotIn(secret.encode(), encode_view(scrubbed))
        plain, _ = sprint_of(None)
        (kept,) = sprint_nodes(guest.scrub(plain))
        self.assertEqual((kept["tell_text"], kept["tell_since"]), (sprints.TELL_MINUTE_TEXT, None))

    def test_scrub_says_the_unread_line_of_a_manager_in_a_step_without_naming_the_step(self):
        rows = message_rows(messaged_row(3, "leave the schema alone"), nudged_row(4, 3, True))
        folded = sprints.sprint_states(rows)
        (sprint_id,) = folded
        now = int(datetime.fromisoformat(message_at(4)).timestamp() * 1000) + sprints.CONFIRMED_UNREAD_AFTER_MS + 1000
        began = now - 90_000
        secret = "Wait for zq-distinct-nightly build"

        def sprint_of(steps):
            view_ = derive_view([project_state("p00", 1)], sprints=folded, now_ms=now, nudges=True, steps=steps)
            return view_, sprint_nodes(view_)[0]

        owner, own = sprint_of({sprint_id: movement.OpenStep("Bash", secret, began)})
        self.assertEqual(own["unread_text"], sprints.UNREAD_STEP_TEXT.format(step=secret))
        self.assertIsInstance(own["unread_since"], str)
        scrubbed = guest.scrub(owner)
        (shown,) = sprint_nodes(scrubbed)
        self.assertEqual(shown["unread_text"], guest.UNREAD_STEP_GUEST_TEXT)
        self.assertEqual((shown["unread_since"], shown["tell_since"]), (own["unread_since"], own["tell_since"]))
        self.assertNotIn(secret.encode(), encode_view(scrubbed))
        plain, kept_own = sprint_of(None)
        self.assertEqual(kept_own["unread_text"], sprints.UNREAD_DELIVERED_TEXT)
        (kept,) = sprint_nodes(guest.scrub(plain))
        self.assertEqual(kept["unread_text"], sprints.UNREAD_DELIVERED_TEXT)

    def test_scrub_hides_the_repository_that_blocks_a_coming_up_card_and_keeps_it_blocked(self):
        reason = {"text": "Not ready yet; secret/repo#7 comes first.", "issues": [],
                  "elsewhere": ["secret/repo#7", "other/hidden#9"]}
        mixed = {"text": "Not ready yet; #41 comes first.", "issues": [41], "elsewhere": ["secret/repo#7"]}
        view = {"inbox": {"open": [], "answered": [],
                          "coming_up": [{"key": "a", "not_ready": reason}, {"key": "b", "not_ready": mixed}]}}
        result = guest.scrub(view)
        first, second = (entry["not_ready"] for entry in result["inbox"]["coming_up"])
        self.assertEqual(first["text"], guest.NOT_READY_ELSEWHERE_GUEST_TEXT)
        self.assertEqual(second["text"], "Not ready yet; #41 comes first.")
        self.assertEqual(second["issues"], [41])
        self.assertEqual([len(first["elsewhere"]), len(second["elsewhere"])], [2, 1])
        encoded = encode_view(result)
        for secret in (b"secret/repo", b"other/hidden"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(view["inbox"]["coming_up"][0]["not_ready"], reason)

    def test_scrub_hides_the_repository_in_the_blocked_elsewhere_of_an_entry_the_view_derives(self):
        record = coming.blocked_item("later", 22, [], blocked_elsewhere=["secret/private#7", "other/hidden#9"])
        view = derive_view([coming.state("p00", 1)], {("p00", "later"): record},
                           sprints={coming.A: coming.dotnet()}, now_ms=coming.R + coming.MIN)
        result = guest.scrub(view)
        (entry,) = result["inbox"]["coming_up"]
        self.assertEqual(entry["blocked_elsewhere"], [guest.ELSEWHERE_HIDDEN] * 2)
        encoded = encode_view(result)
        for secret in (b"secret/private", b"other/hidden"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(view["inbox"]["coming_up"][0]["blocked_elsewhere"], ["secret/private#7", "other/hidden#9"])

    def test_picture_ids_walk_every_pictures_list(self):
        walked = {"inbox": {"open": [{"pictures": [{"id": "a"}, {"id": "b"}]}]},
                  "entries": [{"sprints": [{"pictures": [{"id": "c"}]}]}],
                  "other": [{"id": "not-a-picture"}]}
        self.assertEqual(guest.picture_ids(walked), frozenset({"a", "b", "c"}))


NAMES = ["home-zq1", "spare-zq3", "work-zq2", "zalias-zq4"]
HOME_AT = "home-zq1@corp-zq.invalid"
WORK_AT = "work-zq2@corp-zq.invalid"
ORG = "org-zq9"


def signed_in(address):
    document = json.loads(SIGNED_IN)
    document["email"] = address
    document["orgName"] = ORG
    document["orgId"] = "org-id-zq9"
    status = signin.parse_status(0, json.dumps(document).encode())
    return SignIn("signed_in", None, "t1", True, status.account)


def pool_readings():
    return {
        "home-zq1": reading_of(report(account="acct-zq5", reset=T + 3600, windows={
            "7d": window("allowed", 0.38, T + 86400), "5h": window("allowed", 0.2, T + 3600)}),
            "home-zq1", 1, "t1"),
        "work-zq2": reading_of(report(
            http_status=429, status="rejected", reset=T + 7200, binding="7d", account="acct-zq6",
            windows={"7d": window("rejected", 1.0, T + 7200),
                     "5h": window("allowed", 0.1, T + 1800)}), "work-zq2", 2, "t2"),
        "spare-zq3": reading_of(report(reset=T + 3600, windows={
            "7d": window("allowed", 0.1, T + 3600)}), "spare-zq3", 3, "t3")}


POOL_SIGNINS = {"home-zq1": signed_in(HOME_AT), "zalias-zq4": signed_in(HOME_AT),
                "work-zq2": signed_in(WORK_AT), "spare-zq3": SignIn("signed_out", None, "t1", True)}
OWNER = capacity_module.capacity_view(
    NAMES, CapacityState(pool_readings(), {}), T, POOL_SIGNINS)


def owner_numbers():
    return guest.account_numbers(OWNER, {})


SPEND = {"approximate": False, "days": [{
    "day": "2026-11-19", "total": Tokens(input=10, output=5, dollars=9876.5432).wire(),
    "project": {"owner/p00": Tokens(dollars=9876.5432).wire(),
                "owner/p01": Tokens(dollars=1.25).wire()}}]}


def sprint_nodes(node):
    found = []
    if isinstance(node, dict):
        if node.get("type") == "sprint":
            found.append(node)
        for member in node.values():
            found.extend(sprint_nodes(member))
    elif isinstance(node, list):
        for member in node:
            found.extend(sprint_nodes(member))
    return found


def running_inputs():
    inputs = guest_inputs()
    base = inputs["sprints"]
    inputs["sprints"] = {
        "s-p00": dataclasses.replace(base["s-p00"], manager=Manager(STARTED, at(5), "work-zq2", "m-1")),
        "s-p01": dataclasses.replace(base["s-p01"], manager=Manager(STARTED, at(5), "zalias-zq4", "m-2"))}
    return inputs


class PoolTest(unittest.TestCase):
    def test_the_pool_matches_the_owner_capacity_for_the_same_readings(self):
        pool = guest.pool_view(OWNER, owner_numbers())
        self.assertEqual(
            owner_numbers(), {"home-zq1": 1, "spare-zq3": 2, "work-zq2": 3, "zalias-zq4": 1})
        self.assertEqual([row["label"] for row in pool["accounts"]],
                         ["Account 1", "Account 2", "Account 3"])
        for key in ("tight", "all_out", "resumes_at", "no_reading"):
            with self.subTest(key=key):
                self.assertEqual(pool[key], OWNER[key])
        self.assertEqual(pool["state"], "tight")
        rows = {row["label"]: row for row in pool["accounts"]}
        for entry in OWNER["profiles"]:
            if entry["duplicate_of"] is not None:
                continue
            row = rows[f"Account {owner_numbers()[entry['profile']]}"]
            for key in ("state", "week_left", "five_hour_left", "week_reset", "five_hour_reset",
                        "next_reset", "out_until"):
                with self.subTest(profile=entry["profile"], key=key):
                    self.assertEqual(row[key], entry[key])
        keys = ("week_left", "five_hour_left", "week_reset", "five_hour_reset")
        self.assertEqual(tuple(rows["Account 1"][k] for k in keys),
                         (62, 80, iso(T + 86400), iso(T + 3600)))
        keys = ("state", "week_left", "five_hour_left", "week_reset", "five_hour_reset",
                "out_until")
        self.assertEqual(tuple(rows["Account 3"][k] for k in keys),
                         ("out", 0, 90, iso(T + 7200), iso(T + 1800), iso(T + 7200)))
        self.assertEqual([row["in_use"] for row in pool["accounts"]], [True, False, True])
        published = json.loads(encode_view(guest.scrub(derive_view(**guest.scoped(
            {**guest_inputs(), "capacity": OWNER}, frozenset({"owner/p01"}))), pool, {})))
        self.assertEqual(published["pool"], pool)

    def test_the_pool_line_follows_the_owner_rule(self):
        def open_one(name, seq):
            return reading_of(report(reset=T + 3600, windows={
                "7d": window("allowed", 0.1, T + 3600)}), name, seq, "t")

        def refused(name, seq, reset=T + 7200):
            return reading_of(report(http_status=429, status="rejected", reset=reset, windows={
                "7d": window("rejected", 1.0, reset)}), name, seq, "t")

        table = [
            ("two open", ["a", "b"], {"a": open_one("a", 1), "b": open_one("b", 2)}, (),
             "fine", None, None),
            ("one refused", ["a", "b"], {"a": open_one("a", 1), "b": refused("b", 2)}, (),
             "tight", None, None),
            ("two refused", ["a", "b"],
             {"a": refused("a", 1), "b": refused("b", 2, T + 5000)}, (),
             "out", iso(T + 5000), None),
            ("no reading", ["a"], {}, (), None, None, "1 with no reading yet"),
            ("refused and unread", ["a", "b"], {"a": refused("a", 1)}, (),
             "fine", None, "1 with no reading yet"),
            ("all excluded", ["a", "b"], {"a": open_one("a", 1), "b": open_one("b", 2)},
             ("a", "b"), None, None, None),
        ]
        for label, names, readings, excluded, state, resumes_at, no_reading in table:
            with self.subTest(label):
                view_ = capacity_module.capacity_view(
                    names, CapacityState(readings, {}), T, excluded=excluded)
                pool = guest.pool_view(view_, guest.account_numbers(view_, {}))
                self.assertEqual((pool["state"], pool["resumes_at"], pool["no_reading"]),
                                 (state, resumes_at, no_reading))
                if label == "all excluded":
                    self.assertEqual((pool["tight"], pool["all_out"]), (False, False))
        self.assertEqual(guest.pool_view(capacity_module.EMPTY, {}), guest.EMPTY_POOL)
        self.assertEqual(guest.EMPTY_POOL["accounts"], [])

    def test_a_label_stays_with_its_account_across_alias_pin_and_removal(self):
        readings = {
            "home": reading_of(report(reset=T + 3600, windows={
                "7d": window("allowed", 0.38, T + 86400)}), "home", 1, "t1"),
            "work": reading_of(report(reset=T + 3600, windows={
                "7d": window("allowed", 0.5, T + 86400)}), "work", 2, "t2")}

        def cv(names, signins, **extra):
            return capacity_module.capacity_view(
                names, CapacityState(readings, {}), T, signins, **extra)

        def by_name(capacity):
            return {entry["profile"]: entry for entry in capacity["profiles"]}

        def mine(profile, address):
            return SignIn("signed_in", None, "t", True, address)

        S = {"aalias": mine("aalias", HOME_AT), "home": mine("home", HOME_AT),
             "zalias": mine("zalias", HOME_AT), "work": mine("work", WORK_AT)}
        n0 = guest.account_numbers(cv(["home", "spare", "work"], S), {})
        self.assertEqual(n0, {"home": 1, "spare": 2, "work": 3})
        v1 = cv(["aalias", "home", "spare", "work"], S)
        self.assertEqual(by_name(v1)["home"]["duplicate_of"], "aalias")
        n1 = guest.account_numbers(v1, n0)
        self.assertEqual(n1, {"aalias": 1, "home": 1, "spare": 2, "work": 3})
        rows = guest.pool_view(v1, n1)["accounts"]
        self.assertEqual([row["label"] for row in rows], ["Account 1", "Account 2", "Account 3"])
        self.assertEqual(rows[0]["week_left"], 62)
        running = {
            name: dataclasses.replace(guest_inputs()["sprints"]["s-p00"],
                                      manager=Manager(STARTED, at(5), profile, "m"))
            for name, profile in (("on-home", "home"), ("on-alias", "aalias"))}
        self.assertEqual(guest.sprint_labels(running, guest.profile_labels(n1)),
                         {"on-home": "Account 1", "on-alias": "Account 1"})
        v2 = cv(["aalias", "home", "spare", "work"], S, pinned="home")
        self.assertIsNone(by_name(v2)["home"]["duplicate_of"])
        self.assertEqual(guest.account_numbers(v2, n1), n1)
        n3 = guest.account_numbers(cv(["aalias", "spare", "work"], S), n1)
        self.assertEqual(n3, {"aalias": 1, "spare": 2, "work": 3})
        v4 = cv(["aalias", "work"], S)
        n4 = guest.account_numbers(v4, n3)
        self.assertEqual(n4, {"aalias": 1, "work": 3})
        self.assertEqual(len(n3), 3)
        self.assertEqual([row["label"] for row in guest.pool_view(v4, n4)["accounts"]],
                         ["Account 1", "Account 3"])
        n5 = guest.account_numbers(cv(["aalias", "bbb", "work"], S), n4)
        self.assertEqual(n5["bbb"], 2)
        self.assertEqual(
            guest.account_numbers(cv(["aalias", "bbb", "ccc", "work"], S), n5)["ccc"], 4)
        signed_out = {**S, "home": SignIn("signed_out", None, "t", True)}
        self.assertEqual(
            guest.account_numbers(cv(["home", "work", "zalias"], signed_out),
                                  {"home": 1, "work": 3, "zalias": 1}),
            {"home": 2, "work": 3, "zalias": 1})

    def test_an_account_that_signs_in_as_an_established_one_keeps_the_established_number(self):
        readings = {
            "newcomer": reading_of(report(reset=T + 3600, windows={
                "7d": window("allowed", 0.1, T + 86400)}), "newcomer", 1, "t1"),
            "work": reading_of(report(reset=T + 3600, windows={
                "7d": window("allowed", 0.5, T + 86400)}), "work", 2, "t2")}

        def cv(signins):
            return capacity_module.capacity_view(
                ["newcomer", "work"], CapacityState(readings, {}), T, signins)

        def mine(address):
            return SignIn("signed_in", None, "t", True, address)

        before = {"work": mine(WORK_AT)}
        numbers = guest.account_numbers(cv(before), {"work": 2})
        self.assertEqual(numbers, {"newcomer": 1, "work": 2})
        after = {**before, "newcomer": mine(WORK_AT)}
        merged = guest.account_numbers(cv(after), numbers, {"work"})
        self.assertEqual(merged, {"newcomer": 2, "work": 2})
        running = {"s": dataclasses.replace(guest_inputs()["sprints"]["s-p00"],
                                            manager=Manager(STARTED, at(5), "work", "m"))}
        self.assertEqual(guest.sprint_labels(running, guest.profile_labels(merged)),
                         {"s": "Account 2"})

    def test_an_alias_that_moves_between_two_accounts_that_stay_keeps_both_labels(self):
        readings = {name: reading_of(report(reset=T + 3600, windows={
            "7d": window("allowed", 0.3, T + 86400)}), name, seq, "t")
            for seq, name in enumerate(("awork", "home", "zalias"), 1)}

        def cv(zalias_at):
            def mine(address):
                return SignIn("signed_in", None, "t", True, address)
            return capacity_module.capacity_view(
                ["awork", "home", "zalias"], CapacityState(readings, {}), T,
                {"awork": mine(WORK_AT), "home": mine(HOME_AT), "zalias": mine(zalias_at)})

        previous = {"home": 1, "zalias": 1, "awork": 2}
        moved = cv(WORK_AT)
        for established in ({"home", "zalias", "awork"},
                            {"home": HOME_AT, "zalias": HOME_AT, "awork": WORK_AT}):
            with self.subTest(established=type(established).__name__):
                self.assertEqual(guest.account_numbers(moved, previous, established),
                                 {"home": 1, "awork": 2, "zalias": 2})

    def test_a_profile_that_leaves_a_shared_account_for_a_new_address_does_not_take_its_label(self):
        readings = {name: reading_of(report(reset=T + 3600, windows={
            "7d": window("allowed", 0.3, T + 86400)}), name, seq, "t")
            for seq, name in enumerate(("a", "z"), 1)}

        def cv(a_at):
            def mine(address):
                return SignIn("signed_in", None, "t", True, address)
            return capacity_module.capacity_view(
                ["a", "z"], CapacityState(readings, {}), T,
                {"a": mine(a_at), "z": mine(HOME_AT)})

        self.assertEqual(guest.account_numbers(cv(HOME_AT), {}), {"a": 1, "z": 1})
        left = guest.account_numbers(
            cv(WORK_AT), {"a": 1, "z": 1}, {"a": HOME_AT, "z": HOME_AT})
        self.assertEqual(left, {"a": 2, "z": 1})

    def test_a_recorded_stall_reason_never_reaches_a_guest(self):
        reason = "zalias-zq4 is being removed"
        inputs = running_inputs()
        inputs["sprints"] = {**inputs["sprints"], "s-p01": dataclasses.replace(
            inputs["sprints"]["s-p01"], stalled=reason, stalled_at=at(7))}
        derived = derive_view(**guest.scoped(inputs, frozenset({"owner/p01"})))
        self.assertIn(reason, json.dumps(derived))
        encoded = encode_view(guest.scrub(derived))
        self.assertNotIn(b"zalias-zq4", encoded)
        self.assertNotIn(b"being removed", encoded)
        seen = json.loads(encoded)
        self.assertEqual({node["manager_text"] for node in sprint_nodes(seen)}, {guest.STALLED_TEXT})
        cards = [item for item in seen["inbox"]["open"] if item["reason"] == "manager"]
        self.assertEqual([card["last_reason"] for card in cards], [guest.MANAGER_REASON_TEXT])

    def test_a_stop_failure_reason_never_reaches_a_guest(self):
        inputs = running_inputs()
        reason = "zalias-zq4 is being removed"
        inputs["sprints"] = {**inputs["sprints"], "s-p01": dataclasses.replace(
            inputs["sprints"]["s-p01"], stop_at=at(6), stop_failed_at=at(7), stop_reason=reason)}
        derived = derive_view(**guest.scoped(inputs, frozenset({"owner/p01"})))
        self.assertEqual({node["stop_text"] for node in sprint_nodes(derived)},
                         {sprints.STOP_FAILED_TEXT.format(reason=reason)})
        encoded = encode_view(guest.scrub(derived))
        self.assertNotIn(b"zalias-zq4", encoded)
        self.assertNotIn(b"being removed", encoded)
        self.assertEqual({node["stop_text"] for node in sprint_nodes(json.loads(encoded))},
                         {guest.STOP_FAILED_TEXT})

    def test_a_dropped_sprints_unstopped_reason_never_reaches_a_guest(self):
        inputs = running_inputs()
        reason = "zalias-zq4 is being removed"
        inputs["pending"] = {"s-p01": sprints.PendingStop(
            "s-p01", "owner/p01", "own-goal-zq8", at(6), reason, at(7))}
        derived = derive_view(**guest.scoped(inputs, frozenset({"owner/p01"})))
        self.assertEqual([item["text"] for item in derived["unstopped"]],
                         [sprints.UNSTOPPED_TEXT.format(reason=reason)])
        encoded = encode_view(guest.scrub(derived))
        self.assertNotIn(b"zalias-zq4", encoded)
        self.assertNotIn(b"being removed", encoded)
        self.assertEqual([item["text"] for item in json.loads(encoded)["unstopped"]],
                         [guest.UNSTOPPED_TEXT])

    def test_every_profile_of_one_account_reads_its_accounts_label(self):
        self.assertEqual(guest.profile_labels(owner_numbers()),
                         {"home-zq1": "Account 1", "spare-zq3": "Account 2",
                          "work-zq2": "Account 3", "zalias-zq4": "Account 1"})

    def test_only_a_running_sprint_carries_its_account_label(self):
        base = guest_inputs()["sprints"]["s-p00"]
        running = dataclasses.replace(base, manager=Manager(STARTED, at(5), "home-zq1", "m-1"))
        sprint_map = {
            "run-id": running,
            "failed-id": dataclasses.replace(
                base, manager=Manager(FAILED, at(5), "home-zq1", "m-2")),
            "stopped-id": dataclasses.replace(running, stopped_at=at(6)),
            "stranger-id": dataclasses.replace(
                base, manager=Manager(STARTED, at(5), "gone-zq9", "m-3")),
            "idle-id": dataclasses.replace(base, manager=None)}
        self.assertEqual(guest.sprint_labels(sprint_map, {"home-zq1": "Account 1"}),
                         {"run-id": "Account 1"})

    def test_a_listed_sprint_carries_its_account_label_and_an_unlisted_one_is_absent(self):
        inputs = running_inputs()
        running = guest.sprint_labels(inputs["sprints"], guest.profile_labels(owner_numbers()))
        derived = derive_view(**guest.scoped(inputs, frozenset({"owner/p01"})))
        scrubbed = guest.scrub(derived, guest.pool_view(OWNER, owner_numbers()), running)
        self.assertEqual(running, {"s-p00": "Account 3", "s-p01": "Account 1"})
        self.assertEqual(
            [(node["sprint_id"], node["account_label"])
             for entry in scrubbed["entries"] for node in entry["sprints"]],
            [("s-p01", "Account 1")])
        encoded = encode_view(scrubbed)
        for marker in (b"s-p00", b"other-goal-zq7"):
            self.assertNotIn(marker, encoded)
        for node in sprint_nodes(derived):
            self.assertNotIn("account_label", node)

    def test_no_owner_string_reaches_the_serialized_guest_view(self):
        inputs = {**running_inputs(), "capacity": OWNER, "spend": SPEND}
        running = guest.sprint_labels(inputs["sprints"], guest.profile_labels(owner_numbers()))
        owner_bytes = encode_view(derive_view(**inputs))
        guest_bytes = encode_view(guest.scrub(
            derive_view(**guest.scoped(inputs, frozenset({"owner/p01"}))),
            guest.pool_view(OWNER, owner_numbers()), running))
        leaks = NAMES + [HOME_AT, WORK_AT]
        for secret in leaks + ["9876.5432"]:
            with self.subTest(present=secret):
                self.assertIn(secret.encode(), owner_bytes)
        for secret in (ORG, "org-id-zq9"):
            self.assertNotIn(secret.encode(), owner_bytes)
        for secret in leaks + [ORG, "org-id-zq9", "acct-zq5", "acct-zq6", "9876.5432", "dollars"]:
            with self.subTest(absent=secret):
                self.assertNotIn(secret.encode(), guest_bytes)
        published = json.loads(guest_bytes)
        self.assertIsNone(published["spend"])
        self.assertEqual(published["capacity"], capacity_module.EMPTY)
        for row in published["pool"]["accounts"]:
            self.assertEqual(set(row), set(guest.ACCOUNT_MEMBERS))
        self.assertEqual(set(published["pool"]), set(guest.POOL_MEMBERS))

    def test_the_numbers_file_round_trips_and_a_bad_one_reads_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            path = d / guest.NUMBERS_FILE
            self.assertEqual(guest.read_numbers(path), {})
            guest.write_numbers(path, {"b": 3, "a": 1})
            self.assertEqual(guest.read_numbers(path), {"a": 1, "b": 3})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(os.listdir(d), [guest.NUMBERS_FILE])
            for text in ("not json", "[1]", '{"a": 0}', '{"a": true}', '{"a": "1"}',
                         '{"a": 1, "a": 2}'):
                with self.subTest(text=text):
                    path.write_text(text)
                    self.assertEqual(guest.read_numbers(path), {})
            path.unlink()
            path.mkdir()
            self.assertEqual(guest.read_numbers(path), {})

    def test_the_numbers_file_keeps_the_label_a_running_sprint_holds_and_a_bad_one_reads_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / guest.NUMBERS_FILE
            self.assertEqual(guest.read_retired(path), {})
            guest.write_numbers(path, {"a": 1}, {"s-1": (1, "h@corp.invalid", "b")})
            self.assertEqual(guest.read_numbers(path), {"a": 1})
            self.assertEqual(guest.read_retired(path), {"s-1": (1, "h@corp.invalid", "b")})
            for retired in ('{"s": [0, "x", "b"]}', '{"s": [1]}', '{"s": [1, "x"]}',
                            '{"s": [1, 2, "b"]}', '{"s": [1, "x", 2]}', '{"s": 1}',
                            '{"s": [true, "x", "b"]}', '[]'):
                with self.subTest(retired=retired):
                    path.write_text('{"numbers": {"a": 1}, "retired": %s}' % retired)
                    self.assertEqual((guest.read_numbers(path), guest.read_retired(path)), ({}, {}))

    def test_a_retired_label_outranks_the_label_of_a_profile_that_took_the_name_since(self):
        sprint = dataclasses.replace(guest_inputs()["sprints"]["s-p00"],
                                     manager=Manager(STARTED, at(5), "b", "m"))
        other = dataclasses.replace(sprint, manager=Manager(STARTED, at(6), "b", "m2"))
        labels = guest.profile_labels({"b": 2})
        self.assertEqual(guest.sprint_labels({"old": sprint, "new": other}, labels,
                                             {"old": "Account 1"}),
                         {"old": "Account 1", "new": "Account 2"})
        self.assertEqual(guest.sprint_labels({"old": sprint}, {}, {"old": "Account 1"}),
                         {"old": "Account 1"})

    def test_a_detached_sprint_has_no_label_even_when_its_profile_name_is_numbered_again(self):
        sprint = dataclasses.replace(guest_inputs()["sprints"]["s-p00"],
                                     manager=Manager(STARTED, at(5), "b", "m"))
        self.assertEqual(guest.sprint_labels({"old": sprint}, guest.profile_labels({"b": 2}),
                                             {"old": None}), {})

    def test_the_numbers_file_keeps_a_detached_sprint(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / guest.NUMBERS_FILE
            guest.write_numbers(
                path, {"a": 1}, {"s-1": (None, "h@corp.invalid", "b"), "s-2": (None, "", "c")})
            self.assertEqual(guest.read_retired(path),
                             {"s-1": (None, "h@corp.invalid", "b"), "s-2": (None, "", "c")})


class OwnAccountTest(unittest.TestCase):
    A = "a@example.invalid"
    B = "b@example.invalid"

    def cap(self, names, addresses, owners=()):
        signins = {name: SignIn("signed_in", None, "t", True, address)
                   for name, address in addresses.items()}
        return capacity_module.capacity_view(
            names, CapacityState({}, {}), NOW, signins=signins, owners=dict(owners))

    def test_two_colleagues_see_yours_and_account_n_and_the_owner_sees_the_login(self):
        cap = self.cap(["colleague-1", "colleague-2", "work"],
                       {"colleague-1": "a-zq1@corp-zq.invalid", "colleague-2": "b-zq2@corp-zq.invalid",
                        "work": "w-zq3@corp-zq.invalid"},
                       {"colleague-1": self.A, "colleague-2": self.B})
        numbers = guest.account_numbers(cap, {})
        pool_a = guest.pool_view(cap, numbers, {"colleague-1"})
        pool_b = guest.pool_view(cap, numbers, {"colleague-2"})
        self.assertEqual([row["label"] for row in pool_a["accounts"]],
                         ["yours", "Account 2", "Account 3"])
        self.assertEqual([row["label"] for row in pool_b["accounts"]],
                         ["Account 1", "yours", "Account 3"])
        self.assertEqual({e["profile"]: e["owner"] for e in cap["profiles"]},
                         {"colleague-1": self.A, "colleague-2": self.B, "work": None})
        encoded = encode_view(guest.scrub(derive_view(**guest.scoped(
            guest_inputs(), frozenset({"owner/p01"}))), pool_b))
        for secret in (self.A.encode(), b"colleague-1", b"colleague-2", b"corp-zq.invalid"):
            self.assertNotIn(secret, encoded)

    def test_a_profile_signed_in_to_his_account_reads_yours(self):
        cap = self.cap(["colleague-1", "work"],
                       {"colleague-1": "same-zq@corp-zq.invalid", "work": "same-zq@corp-zq.invalid"},
                       {"colleague-1": self.A})
        numbers = guest.account_numbers(cap, {})
        mine = guest.pool_view(cap, numbers, {"colleague-1"})
        other = guest.pool_view(cap, numbers, ())
        self.assertEqual([row["label"] for row in mine["accounts"]], ["yours"])
        self.assertEqual([row["label"] for row in other["accounts"]], ["Account 1"])
        self.assertEqual(set(mine["accounts"][0]), set(guest.ACCOUNT_MEMBERS))

    def test_each_pool_row_carries_its_accounts_number(self):
        cap = self.cap(["colleague-1", "home", "work"],
                       {"colleague-1": "same-zq@corp-zq.invalid", "work": "same-zq@corp-zq.invalid",
                        "home": "home-zq@corp-zq.invalid"},
                       {"colleague-1": self.A})
        numbers = guest.account_numbers(cap, {})
        mine = guest.pool_view(cap, numbers, {"colleague-1"})
        other = guest.pool_view(cap, numbers, ())
        self.assertIn("number", guest.ACCOUNT_MEMBERS)
        for row in other["accounts"]:
            self.assertEqual(row["label"], f"Account {row['number']}")
        yours = [row for row in mine["accounts"] if row["label"] == "yours"]
        self.assertEqual([row["number"] for row in yours], [numbers["colleague-1"]])
        for row in mine["accounts"]:
            self.assertEqual(set(row), set(guest.ACCOUNT_MEMBERS))
            if row["label"] != "yours":
                self.assertEqual(row["label"], f"Account {row['number']}")

    def test_a_pool_row_carries_its_accounts_read_attempt_and_no_profile_name(self):
        address = "read-zq@corp-zq.invalid"
        signins = {"secret-profile-zq": SignIn("signed_in", None, "t", True, address)}
        reads = {"secret-profile-zq": capacity_module.ReadAttempt(False, True, "timed_out", T + 600)}
        cap = capacity_module.capacity_view(
            ["secret-profile-zq"], CapacityState({}, {}), T, signins=signins, reads=reads)
        pool = guest.pool_view(cap, guest.account_numbers(cap, {}))
        self.assertIn("read", guest.ACCOUNT_MEMBERS)
        (row,) = pool["accounts"]
        self.assertEqual(set(row), set(guest.ACCOUNT_MEMBERS))
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["read"], {"state": "failed", "kind": "timed_out",
                                       "next_at": cap["profiles"][0]["read"]["next_at"]})
        self.assertIsNotNone(row["read"]["next_at"])
        self.assertEqual(row["label"], "Account 1")
        encoded = json.dumps(pool)
        for secret in ("secret-profile-zq", address, "corp-zq.invalid"):
            self.assertNotIn(secret, encoded)
        plain = guest.pool_view(capacity_module.capacity_view(
            ["secret-profile-zq"], CapacityState({}, {}), T, signins=signins),
            {"secret-profile-zq": 1})
        self.assertIsNone(plain["accounts"][0]["read"])

    def test_only_his_own_rows_carry_a_token_that_follows_his_directories(self):
        cap = self.cap(["colleague-1", "home", "work"],
                       {"colleague-1": "same-zq@corp-zq.invalid", "work": "same-zq@corp-zq.invalid",
                        "home": "home-zq@corp-zq.invalid"},
                       {"colleague-1": self.A})
        numbers = guest.account_numbers(cap, {})
        tokens = guest.own_tokens(numbers, {"colleague-1": "ino:1:aaa", "work": "ino:2:bbb"},
                                  {"colleague-1"})
        self.assertEqual(set(tokens), {numbers["colleague-1"]})
        mine = guest.pool_view(cap, numbers, {"colleague-1"}, tokens)
        other = guest.pool_view(cap, numbers, (), {})
        self.assertEqual([row["ident"] for row in mine["accounts"] if row["label"] == "yours"],
                         [tokens[numbers["colleague-1"]]])
        self.assertEqual([row["ident"] for row in mine["accounts"] if row["label"] != "yours"], [None])
        self.assertEqual([row["ident"] for row in other["accounts"]], [None, None])
        again = guest.own_tokens(numbers, {"colleague-1": "ino:1:ccc"}, {"colleague-1"})
        self.assertNotEqual(again, tokens)
        self.assertNotIn("ino", json.dumps(mine))
        self.assertEqual(guest.own_tokens(numbers, {}, {"colleague-1"}), {})

    def test_the_token_of_an_account_ignores_the_order_of_its_directories(self):
        self.assertEqual(guest.account_token(["a", "b"]), guest.account_token(["b", "a"]))
        self.assertNotEqual(guest.account_token(["a", "b"]), guest.account_token(["a"]))

    def test_the_change_texts_pass_to_a_guest_and_name_their_reason(self):
        for text in (guest.NOT_YOUR_ACCOUNT_TEXT, guest.CHANGE_UNAVAILABLE_TEXT):
            self.assertEqual(guest.account_text(text), text)
        self.assertEqual(guest.account_reason(guest.NOT_YOUR_ACCOUNT_TEXT), "not_yours")
        self.assertEqual(guest.account_reason(guest.CHANGE_UNAVAILABLE_TEXT), "unavailable")
        self.assertEqual(guest.account_text(account_remove.running("colleague-1")),
                         guest.ACCOUNT_BUSY_TEXT)

    def test_a_running_sprint_on_his_account_is_labelled_yours(self):
        base = guest_inputs()["sprints"]["s-p00"]
        running = {name: dataclasses.replace(base, manager=Manager(STARTED, at(5), profile, "m"))
                   for name, profile in (("s-a", "colleague-1"), ("s-w", "work"))}
        numbers = {"colleague-1": 1, "work": 2}
        self.assertEqual(
            guest.sprint_labels(running, guest.profile_labels(numbers, {"colleague-1"})),
            {"s-a": "yours", "s-w": "Account 2"})
        self.assertEqual(guest.sprint_labels(running, guest.profile_labels(numbers)),
                         {"s-a": "Account 1", "s-w": "Account 2"})

    def test_a_retired_sprint_label_reads_yours_for_his_account(self):
        retired = {"s-a": (1, "x", "gone-1"), "s-b": (2, "y", "gone-2"), "s-c": (None, "", "gone-3")}
        numbers = {"colleague-1": 1, "work": 2}
        self.assertEqual(guest.retired_labels(retired, numbers, {"colleague-1"}),
                         {"s-a": "yours", "s-b": "Account 2", "s-c": None})
        self.assertEqual(guest.retired_labels(retired, numbers),
                         {"s-a": "Account 1", "s-b": "Account 2", "s-c": None})

    def test_own_signin_is_his_latest_run_and_names_no_profile(self):
        runs = {"colleague-1": {"state": "failed", "at": "t1", "attempt": 3},
                "colleague-3": {"state": "running", "at": None, "attempt": 9},
                "work": {"state": "running", "at": None, "attempt": 12}}
        owners = {"colleague-1": self.A, "colleague-3": self.A}
        own = guest.own_signin(runs, owners, self.A)
        self.assertEqual(own, {"state": "running", "at": None, "attempt": 9})
        self.assertIsNot(own, runs["colleague-3"])
        self.assertIsNone(guest.own_signin(runs, owners, self.B))
        self.assertNotIn(b"colleague", json.dumps(own).encode())
        ended_later = {**runs, "colleague-1": {"state": "failed", "at": "t2", "attempt": 10}}
        self.assertEqual(guest.own_signin(ended_later, owners, self.A),
                         {"state": "running", "at": None, "attempt": 9})
        shown = derive_view(**guest.scoped(guest_inputs(), frozenset({"owner/p01"})))
        self.assertEqual(guest.scrub(shown, own_signin=own)["own_signin"], own)
        self.assertIsNone(guest.scrub(shown)["own_signin"])


class DoorTest(unittest.TestCase):
    def test_the_door_refusal_table(self):
        def st(mode, uid):
            return os.stat_result((mode, 1, 1, 1, uid, 0, 0, 0, 0, 0))

        D, S = stat.S_IFDIR, stat.S_IFSOCK
        good_folder, good_sock = st(D | 0o700, 501), st(S | 0o600, 501)
        rows = [
            (good_folder, good_sock, None),
            (st(D | 0o500, 501), st(S | 0o400, 501), None),
            (st(D | 0o750, 501), good_sock, guest.DOOR_WIDER),
            (st(D | 0o701, 501), good_sock, guest.DOOR_WIDER),
            (st(D | 0o1700, 501), good_sock, guest.DOOR_WIDER),
            (st(D | 0o700, 502), good_sock, guest.DOOR_WIDER),
            (st(stat.S_IFLNK | 0o700, 501), good_sock, guest.DOOR_WIDER),
            (good_folder, st(S | 0o660, 501), guest.DOOR_WIDER),
            (good_folder, st(S | 0o602, 501), guest.DOOR_WIDER),
            (good_folder, st(S | 0o700, 501), guest.DOOR_WIDER),
            (good_folder, st(S | 0o4600, 501), guest.DOOR_WIDER),
            (good_folder, st(S | 0o600, 502), guest.DOOR_WIDER),
            (good_folder, st(stat.S_IFREG | 0o600, 501), guest.DOOR_WIDER),
            (None, good_sock, guest.DOOR_WIDER),
            (good_folder, None, guest.DOOR_WIDER),
        ]
        for folder, sock, expected in rows:
            with self.subTest(folder=folder, sock=sock):
                self.assertEqual(guest.door_refusal(folder, sock, 501), expected)
        self.assertEqual((guest.FOLDER_MODE, guest.SOCKET_MODE), (0o700, 0o600))
        self.assertEqual(guest.DOOR_WIDER, "door_wider")


class AclTest(unittest.TestCase):
    """macOS keeps an ACL beside the mode bits, so a 0700 folder can still grant another account."""

    def test_the_acl_reader_exists_only_where_an_acl_outranks_the_mode(self):
        self.assertIs(guest.acl_reader_for("darwin"), guest.acl_grants)
        self.assertIsNone(guest.acl_reader_for("linux"))
        self.assertIsNone(guest.acl_reader_for("freebsd13"))

    @unittest.skipUnless(sys.platform == "darwin", "ACLs outside the mode bits are macOS's")
    def test_acl_grants_reads_an_allow_entry_not_a_deny_one(self):
        root = Path(tempfile.mkdtemp(prefix="acl-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, root, True)
        rows = [(None, False), ("everyone deny delete", False),
                ("everyone allow list,search", True)]
        for number, (entry, grants) in enumerate(rows):
            with self.subTest(entry=entry):
                target = root / f"d{number}"
                target.mkdir(mode=0o700)
                if entry is not None:
                    subprocess.run(["/bin/chmod", "+a", entry, str(target)], check=True)
                    self.addCleanup(subprocess.run, ["/bin/chmod", "-N", str(target)])
                self.assertIs(guest.acl_grants(str(target)), grants)


class SharingTest(unittest.TestCase):
    def test_serve_state_table(self):
        SOCK = "/s/guest/guest.sock"

        def serving(key=f"{TAILNET}:443", proxy=f"unix:{SOCK}"):
            return {"Web": {key: {"Handlers": {"/": {"Proxy": proxy}}}}}

        rows = [
            (True, None, None, SOCK, "unreadable"),
            (True, None, serving(), SOCK, "unreadable"),
            (False, TAILNET, serving(), SOCK, "off"),
            (False, None, None, SOCK, "off"),
            (True, TAILNET, None, SOCK, "unchecked"),
            (True, TAILNET, {}, SOCK, "not_proxying"),
            (True, TAILNET, serving(), SOCK, "serving"),
            (True, TAILNET, serving(proxy="unix:/s/other.sock"), SOCK, "not_proxying"),
            (True, TAILNET, serving(proxy=f"unix:{SOCK}/"), SOCK, "not_proxying"),
            (True, TAILNET, serving(proxy="http://127.0.0.1:27185"), SOCK, "not_proxying"),
            (True, TAILNET, serving(proxy="http://localhost:27185"), SOCK, "not_proxying"),
            (True, TAILNET, serving(key=f"{TAILNET}:8443"), SOCK, "not_proxying"),
            (True, TAILNET, serving(key=f"{OTHER_HOST}:443"), SOCK, "not_proxying"),
            (True, TAILNET, {"Web": []}, SOCK, "not_proxying"),
            (True, TAILNET, serving(), None, "not_proxying"),
            (True, TAILNET, serving(proxy="unix:"), "", "not_proxying"),
        ]
        for shared, name, status, sock, expected in rows:
            with self.subTest(shared=shared, name=name, status=status, sock=sock):
                self.assertEqual(guest.serve_state(shared, name, status, sock), expected)

    def test_the_view_carries_the_sharing_entry(self):
        self.assertEqual(derive_view([])["sharing"], view.SHARING_OFF)
        self.assertEqual(guest.sharing_entry(guest.NO_ACCESS, None, "off"), view.SHARING_OFF)
        access = Access(True, MappingProxyType({
            SECOND: frozenset({"owner/p01", "owner/p00"}), COLLEAGUE: frozenset({"owner/p01"})}))
        entry = guest.sharing_entry(access, TAILNET, "serving", socket="/s/g.sock")
        self.assertEqual(entry, {"shared": True, "tailnet": TAILNET, "colleagues": [
            {"login": COLLEAGUE, "projects": ["owner/p01"]},
            {"login": SECOND, "projects": ["owner/p00", "owner/p01"]}], "owner": None, "state": "serving",
            "last_request": None, "socket": "/s/g.sock", "other_device_seen": False})
        self.assertIs(guest.sharing_entry(
            access, TAILNET, "serving", other_device_seen=True)["other_device_seen"], True)
        self.assertIs(view.SHARING_OFF["other_device_seen"], False)
        self.assertIsNone(view.SHARING_OFF["socket"])
        self.assertEqual(derive_view([], sharing=entry)["sharing"], entry)
        r = guest.reading(access, TAILNET, ["localhost"], [TAILNET], [COLLEAGUE], [], [])
        entry = guest.sharing_entry(access, TAILNET, "serving", r)
        self.assertEqual(entry["last_request"], r)
        self.assertEqual(derive_view([], sharing=entry)["sharing"]["last_request"], r)
        derive_view([], sharing=entry)["sharing"]["last_request"]["host"] = "x"
        self.assertEqual(r["host"], "localhost")
        self.assertIsNone(view.SHARING_OFF["last_request"])
        derive_view([])["sharing"]["colleagues"].append("x")
        self.assertEqual(view.SHARING_OFF["colleagues"], [])


class GuestWriteRuleTest(unittest.TestCase):
    def test_the_write_refusal_checks_sharing_then_the_name_then_the_login_then_the_project(self):
        colleagues = MappingProxyType({COLLEAGUE: frozenset({"owner/p01"})})
        on = guest.Policy(Access(True, colleagues), TAILNET)
        off = guest.Policy(Access(False, colleagues), TAILNET)
        unread = guest.Policy(Access(True, colleagues), None)
        renamed = guest.Policy(Access(True, colleagues), OTHER_HOST)
        c = GuestActor(COLLEAGUE, TAILNET)
        s = GuestActor(STRANGER, TAILNET)
        rows = [
            (off, c, "owner/p01", guest.SHARING_OFF_TEXT),
            (unread, c, "owner/p01", guest.NAME_UNREAD_TEXT),
            (renamed, c, "owner/p01", guest.HOST_TEXT),
            (on, s, "owner/p01", guest.NOT_SHARED_TEXT),
            (on, c, "owner/p00", guest.NOT_YOUR_PROJECT_TEXT),
            (on, c, "owner/p01", None),
            (off, s, "owner/p00", guest.SHARING_OFF_TEXT),
            (unread, s, "owner/p00", guest.NAME_UNREAD_TEXT),
            (renamed, s, "owner/p00", guest.HOST_TEXT),
        ]
        for policy, actor, project, expected in rows:
            with self.subTest(shared=policy.access.shared, name=policy.name, login=actor.login,
                              project=project):
                self.assertEqual(guest.write_refusal(policy, actor, project), expected)
        for text in (guest.NOT_YOUR_PROJECT_TEXT, guest.NOT_YOUR_SPRINT_TEXT,
                     guest.SHARING_OFF_TEXT, guest.NAME_UNREAD_TEXT,
                     guest.HOST_TEXT, guest.NOT_SHARED_TEXT, guest.OWNER_ONLY_TEXT):
            with self.subTest(text=text):
                self.assertNotIn("@", text)
                self.assertNotIn("owner/", text)

    def test_only_the_sprint_s_starter_steers_it(self):
        self.assertIsNone(guest.steer_refusal(COLLEAGUE, COLLEAGUE))
        self.assertEqual(guest.steer_refusal(COLLEAGUE, None), guest.NOT_YOUR_SPRINT_TEXT)
        self.assertEqual(guest.steer_refusal(COLLEAGUE, SECOND), guest.NOT_YOUR_SPRINT_TEXT)

    def test_a_tracker_item_belongs_to_the_newest_sprint_of_its_project_whose_report_names_it(self):
        def sprint(sid, project, seq, issues, inbox=(), by=None):
            report = sprints.Report("t", "s", "running", "m", "u", tuple((n, "building") for n in issues),
                                    tuple(inbox), "n")
            return sprints.SprintState(sid, project, "g", seq, "t", started_by=by,
                                       report=report if issues or inbox else None)

        states = [sprint("old", "p1", 1, [7], by=COLLEAGUE), sprint("new", "p1", 5, [], [7], by=SECOND),
                  sprint("silent", "p1", 9, []), sprint("else", "p2", 8, [7]),
                  sprint("mine", "p1", 3, [8, 9], by=COLLEAGUE)]
        found = lambda project, issue: getattr(guest.tracker_sprint(states, project, issue), "sprint_id", None)  # noqa: E731
        self.assertEqual([found("p1", 7), found("p1", 8), found("p1", 9), found("p1", 10), found("p2", 7),
                          found("p3", 7), found("p1", None)],
                         ["new", "mine", "mine", None, "else", None, None])

    def test_mark_steer_marks_the_tracker_items_the_login_may_answer(self):
        item = lambda reason, key, project="p1": {"reason": reason, "key": key, "project_id": project}  # noqa: E731
        view_in = {"projects": [], "inbox": {
            "open": [item("held-review", "a"), item("decision", "b"), item("verify-approve", "c"),
                     item("decision", "a", "p2")],
            "answered": [item("verify-approve", "a")]}}
        result = guest.mark_steer(view_in, COLLEAGUE, frozenset(), frozenset({("p1", "a"), ("p1", "c")}))
        self.assertEqual([i["steer"] for i in result["inbox"]["open"]], [True, False, True, False])
        self.assertEqual([i["steer"] for i in result["inbox"]["answered"]], [True])
        none = guest.mark_steer(view_in, COLLEAGUE, frozenset())
        self.assertEqual([i["steer"] for i in none["inbox"]["open"]], [False] * 4)

    def test_mark_steer_marks_the_stall_failed_start_progress_and_held_cards_of_the_login_s_sprints(self):
        reasons = ("manager", "failed_start", "progress", "held_sprint")
        view_in = {"projects": [], "inbox": {"open": [
            {"reason": reason, "sprint_id": sid, "key": f"{reason}/{sid}", "project_id": "p1"}
            for reason in reasons for sid in ("a", "b")], "answered": []}}
        result = guest.mark_steer(view_in, COLLEAGUE, frozenset({"a"}))
        self.assertEqual([item["steer"] for item in result["inbox"]["open"]],
                         [True, False] * len(reasons))

    def test_mark_steer_marks_the_login_s_sprints_and_every_question_of_them(self):
        c = COLLEAGUE
        sprint = lambda sid, by: {"type": "sprint", "sprint_id": sid, "started_by": by}  # noqa: E731
        question = lambda **more: {"reason": "question", "sprint_id": "a", **more}  # noqa: E731
        view_in = {
            "projects": [
                {"type": "project", "sprints": [sprint("a", c), sprint("b", None)]},
                {"type": "quiet", "projects": [{"type": "project", "sprints": [sprint("q", c)]}]}],
            "inbox": {"open": [
                {"reason": "brief", "sprint_id": "a", "started_by": c},
                question(sprint_id="b", started_by=SECOND),
                question(pictures=[{"id": "p1", "line": "one", "pair": None}]),
                question(pictures=[{"id": "p1", "pair": "before"},
                                   {"id": "p2", "pair": "after"}]),
                question(owner_only=True),
                question(look={"issue": 7, "pr": 8, "head": "a" * 40,
                               "state": "open", "line": "x", "approve_index": 1}),
                question(look=None),
                question(sprint_id=None),
                {"reason": "verify-approve", "kind": "approval", "confirm": "owner/p01#12",
                 "started_by": c},
                {"reason": "verify-approve", "kind": "paid-approval", "paid": True}],
                "answered": []}}
        before = copy.deepcopy(view_in)
        result = guest.mark_steer(view_in, c, frozenset({"a", "q"}))
        found = {}

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "sprint":
                    found[node["sprint_id"]] = node["steer"]
                for member in node.values():
                    walk(member)
            elif isinstance(node, list):
                for member in node:
                    walk(member)

        walk(result["projects"])
        self.assertEqual(found, {"a": True, "b": False, "q": True})
        self.assertEqual([item["steer"] for item in result["inbox"]["open"]],
                         [True, False, True, True, True, True, True, False, False, False])
        self.assertEqual(result["inbox"]["answered"], [])
        self.assertFalse(guest.is_look([None, None]))
        self.assertFalse(guest.is_look([None, "after"]))
        self.assertFalse(guest.is_look(["before"]))
        self.assertTrue(guest.is_look(["after", None, "before"]))
        self.assertEqual(view_in, before)
        self.assertEqual(json.dumps(result).count(c), json.dumps(view_in).count(c))

    def test_mark_steer_offers_a_colleague_no_drop_on_an_unpicked_message(self):
        nudge = "Tell the manager again, or drop the sprint."
        turn = "It waits for the manager's next turn; drop the sprint if none comes."
        sprint = lambda sid, by, action: {  # noqa: E731
            "type": "sprint", "sprint_id": sid, "started_by": by,
            "messages": [{"id": 1, "state": "not_picked_up", "action_text": action}]}
        view_in = {"projects": [{"type": "project", "sprints": [
            sprint("a", COLLEAGUE, nudge), sprint("b", None, nudge), sprint("c", COLLEAGUE, turn),
            sprint("d", COLLEAGUE, None)]}], "inbox": {"open": [], "answered": []}}
        before = copy.deepcopy(view_in)
        result = guest.mark_steer(view_in, COLLEAGUE, frozenset())
        actions = [s["messages"][0]["action_text"] for s in result["projects"][0]["sprints"]]
        self.assertEqual(actions, ["Tell the manager again.", "Tell the manager again.", turn, None])
        self.assertEqual(view_in, before)


if __name__ == "__main__":
    unittest.main()
