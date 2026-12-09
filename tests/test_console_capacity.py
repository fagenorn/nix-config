"""The console's capacity fold (#860): parsing the proxy's report, the reset-aware reading, the view."""

import dataclasses
import json
import math
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.console import capacity, manager
from agent_tools.console.capacity import (
    READING,
    STOP,
    CapacityState,
    Reading,
    capacity_state,
    capacity_view,
    parse_report,
    profile_capacity,
    report_entries,
)
from agent_tools.console.event_log import Event
from agent_tools.console import signin
from agent_tools.console.signin import SignIn
from agent_tools.console.view import (
    ALL_OUT_HEADLINE,
    ALL_OUT_SENTENCE,
    InboxRecord,
    ProjectState,
    ReadState,
    derive_view,
    encode_view,
)
from agent_tools.hosts import rate_limits
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

T = 1794400000
FIXTURES = Path(__file__).parent / "fixtures" / "cache_proxy"


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def fixture_headers(name):
    return [tuple(pair) for pair in json.loads((FIXTURES / f"{name}.json").read_text())["headers"]]


def window(status="allowed", utilization=0.0, reset=None):
    return {"status": status, "utilization": utilization, "reset": reset}


def report(**members):
    document = {"http_status": 200, "status": "allowed", "reset": None, "binding": None,
                "claim": None, "account": None, "session_id": None, "windows": {}}
    document.update(members)
    return document


def reading_of(document, profile="work", seq=1, at="t1"):
    parsed = parse_report(document)
    return Reading(profile, parsed["account"], parsed["session_id"], parsed["http_status"],
                   parsed["status"], parsed["reset"], parsed["binding"], parsed["claim"],
                   parsed["windows"], seq, at)


def refused_report():
    headers = fixture_headers("limits-refused")
    return rate_limits.report_document(429, headers, b"{}")


def open_reading_of(profile):
    return reading_of(report(
        status="allowed", reset=T + 3600, binding="7d", claim="seven_day",
        windows={"7d": window("allowed", 0.4, T + 3600)}), profile)


def open_reading():
    return reading_of(report(
        status="allowed", reset=T + 3600, binding="7d", claim="seven_day",
        windows={"7d": window("allowed", 0.4, T + 3600), "5h": window("allowed", 0.9, T + 600)}))


def event(seq, kind, payload, project=None):
    return Event(seq, iso(T + seq), kind, project, payload)


def throughs(state):
    return {name: stretch.through for name, stretch in state.out_through.items()}


class ProfileCapacityTest(unittest.TestCase):
    def test_reset_aware_reading_table(self):
        table = [
            (T, "ok", 60, 10, iso(T + 600)),
            (T + 601, "ok", 60, 100, iso(T + 3600)),
            (T + 3601, "reset", 100, 100, None),
        ]
        for now, state, week, five, next_reset in table:
            with self.subTest(now=now):
                result = profile_capacity("work", open_reading(), now)
                self.assertEqual(
                    (result["state"], result["week_left"], result["five_hour_left"],
                     result["next_reset"], result["out_until"]),
                    (state, week, five, next_reset, None))
                self.assertEqual(result["profile"], "work")
                self.assertEqual(result["read_at"], "t1")

    def test_a_refusal_is_out_until_its_window_reset(self):
        refused = reading_of(refused_report())
        result = profile_capacity("work", refused, T)
        self.assertEqual(result["state"], "out")
        self.assertEqual(result["out_until"], iso(1794816000))
        self.assertEqual((result["week_left"], result["five_hour_left"]), (0, 100))
        after = profile_capacity("work", refused, 1794816000)
        self.assertEqual(after["state"], "reset")
        self.assertIsNone(after["out_until"])

    def test_the_latest_reset_among_out_windows_is_when_it_is_back(self):
        both = reading_of(report(
            http_status=429, status="rejected", reset=T + 50, binding="5h",
            windows={"5h": window("rejected", 1.0, T + 50), "7d": window("rejected", 1.0, T + 200)}))
        self.assertEqual(profile_capacity("work", both, T)["out_until"], iso(T + 200))

    def test_an_out_window_with_no_known_reset_leaves_the_return_unknown(self):
        both = reading_of(report(windows={
            "7d": window("rejected", 1.0, None), "5h": window("rejected", 1.0, T + 100)}))
        for now in (T, T + 100, T + 500):
            with self.subTest(now=now):
                result = profile_capacity("work", both, now)
                self.assertEqual(result["state"], "out")
                self.assertIsNone(result["out_until"])

    def test_a_refusal_whose_own_reset_is_unknown_leaves_the_return_unknown(self):
        refused = reading_of(report(
            http_status=429, status="rejected", reset=None, binding="5h",
            windows={"7d": window("rejected", 1.0, T + 100)}))
        for now in (T, T + 50):
            with self.subTest(now=now):
                result = profile_capacity("work", refused, now)
                self.assertEqual(result["state"], "out")
                self.assertIsNone(result["out_until"])

    def test_a_window_without_its_own_reset_uses_the_top_level_reset(self):
        refused = reading_of(report(
            http_status=429, status="rejected", binding="7d", claim="seven_day", reset=T + 100,
            windows={"7d": window("rejected", 1.0, None)}))
        out = profile_capacity("work", refused, T)
        self.assertEqual(out["state"], "out")
        self.assertEqual(out["out_until"], iso(T + 100))
        self.assertEqual(out["week_left"], 0)
        self.assertEqual(out["next_reset"], iso(T + 100))
        back = profile_capacity("work", refused, T + 100)
        self.assertEqual(back["state"], "reset")
        self.assertEqual(back["week_left"], 100)
        self.assertIsNone(back["out_until"])

    def test_a_refusal_without_a_top_level_reset_clears_at_the_binding_windows_reset(self):
        refused = reading_of(report(
            http_status=429, status="rejected", reset=None, binding="7d", claim="seven_day",
            windows={"7d": window("rejected", 1.0, T + 100), "5h": window("allowed", 0.2, T + 50)}))
        out = profile_capacity("work", refused, T)
        self.assertEqual((out["state"], out["out_until"]), ("out", iso(T + 100)))
        back = profile_capacity("work", refused, T + 100)
        self.assertEqual((back["state"], back["out_until"]), ("reset", None))
        self.assertEqual((back["week_left"], back["five_hour_left"]), (100, 100))

    def test_a_refusal_without_a_binding_uses_the_rejected_windows_reset(self):
        refused = reading_of(report(
            http_status=429, status="rejected", reset=None,
            windows={"5h": window("allowed", 0.2, T + 500), "7d": window("rejected", 1.0, T + 100)}))
        self.assertEqual(profile_capacity("work", refused, T)["out_until"], iso(T + 100))
        self.assertEqual(profile_capacity("work", refused, T + 100)["state"], "ok")

    def test_no_reading_is_unknown(self):
        self.assertEqual(profile_capacity("idle", None, T), {
            "profile": "idle", "state": "unknown", "week_left": None, "five_hour_left": None,
            "week_reset": None, "five_hour_reset": None,
            "next_reset": None, "out_until": None, "read_at": None})

    def test_each_window_reports_its_own_reset_while_ahead(self):
        r = open_reading()
        table = [
            (T, (iso(T + 3600), iso(T + 600))),
            (T + 600, (iso(T + 3600), None)),
            (T + 3600, (None, None)),
        ]
        for now, expected in table:
            with self.subTest(now=now):
                result = profile_capacity("work", r, now)
                self.assertEqual((result["week_reset"], result["five_hour_reset"]), expected)

    def test_a_window_without_its_own_reset_reports_the_readings_reset(self):
        r = reading_of(report(reset=T + 900, windows={"7d": window("allowed", 0.3, None)}))
        result = profile_capacity("work", r, T)
        self.assertEqual(result["week_reset"], iso(T + 900))
        self.assertIsNone(result["five_hour_reset"])

    def test_a_shared_account_entry_carries_the_newest_readings_resets(self):
        state = CapacityState({
            "p1": reading_of(report(reset=T + 3600, windows={"7d": window("allowed", 0.4, T + 3600)}),
                             "p1", 2, "t2"),
            "p2": reading_of(report(reset=T + 50, windows={"7d": window("allowed", 0.1, T + 50)}),
                             "p2", 1, "t1"),
        }, {})
        signins = {"p1": SignIn("signed_in", None, "t", True, "a@example.invalid"),
                   "p2": SignIn("signed_in", None, "t", True, "a@example.invalid")}
        view = capacity_view(["p1", "p2"], state, T, signins)
        for entry in view["profiles"]:
            with self.subTest(profile=entry["profile"]):
                self.assertEqual(entry["week_reset"], iso(T + 3600))


class ReportTest(unittest.TestCase):
    def test_only_whitelisted_members_are_kept(self):
        document = report(
            reset=T, windows={"7d": {**window("allowed", 0.5, T), "extra": 1}, "1m": {}})
        document["authorization"] = "Bearer t"
        parsed = parse_report(document)
        self.assertEqual(parsed, report(reset=T, windows={"7d": window("allowed", 0.5, T)}))
        self.assertNotIn("authorization", parsed)
        self.assertNotIn("extra", parsed["windows"]["7d"])
        self.assertNotIn("1m", parsed["windows"])

    def test_a_malformed_report_is_refused(self):
        def with_window(**members):
            return report(windows={"7d": {**window(), **members}})

        table = [
            ("not an object", ["status"]),
            ("status", report(status="Allowed!")),
            ("http_status", report(http_status="429")),
            ("utilization true", with_window(utilization=True)),
            ("utilization 10.5", with_window(utilization=10.5)),
            ("utilization inf", with_window(utilization=float("inf"))),
            ("reset -1", report(reset=-1)),
            ("reset 0", report(reset=0)),
            ("reset 10**11", report(reset=10**11)),
            ("session_id 65", report(session_id="a" * 65)),
        ]
        for name, document in table:
            with self.subTest(row=name):
                with self.assertRaises(ValueError):
                    parse_report(document)

    def test_every_document_the_proxy_produces_is_a_report(self):
        body = json.dumps({"metadata": {"user_id": json.dumps(
            {"account_uuid": "a" * 64, "session_id": "b" * 64})}}).encode()
        rows = [("-7d-reset", "0"), ("-7d-reset", "1"), ("-7d-reset", "99999999999"),
                ("-7d-reset", "100000000000"), ("-reset", "0"),
                ("-7d-utilization", "0"), ("-7d-utilization", "10"),
                ("-7d-utilization", "10.000001"), ("-7d-utilization", "9" * 400)]
        for suffix, value in rows:
            with self.subTest(header=suffix, value=value[:12]):
                name = f"anthropic-ratelimit-unified{suffix}"
                headers = [(k, v) for k, v in fixture_headers("limits-allowed") if k != name]
                headers.append((name, value))
                document = rate_limits.report_document(200, headers, body)
                self.assertEqual(parse_report(document), document)

    def test_a_refusal_gives_a_limit_stop_with_its_window_and_reset(self):
        refused = parse_report(refused_report())
        self.assertEqual(report_entries(refused, "work"), [
            (READING, None, {**refused, "profile": "work"}),
            (STOP, None, {"profile": "work", "window": "7d", "reset": 1794816000})])
        allowed = parse_report(report())
        self.assertEqual(report_entries(allowed, "work"),
                         [(READING, None, {**allowed, "profile": "work"})])
        five = parse_report(report(
            http_status=429, status="rejected", reset=T + 5, binding=None,
            windows={"5h": window("rejected", 1.0, T + 9), "7d": window("allowed", 0.1, T + 99)}))
        self.assertEqual(report_entries(five, "work")[1],
                         (STOP, None, {"profile": "work", "window": "5h", "reset": T + 9}))
        both = parse_report(report(
            http_status=429, status="rejected", reset=T + 5, binding=None,
            windows={"5h": window("rejected", 1.0, T + 9), "7d": window("rejected", 1.0, T + 99)}))
        self.assertEqual(report_entries(both, "work")[1],
                         (STOP, None, {"profile": "work", "window": "7d", "reset": T + 99}))


class CapacityStateTest(unittest.TestCase):
    def test_last_reading_per_profile_and_account_pairs_fold_incrementally(self):
        first = report(account="acct-1", reset=T + 1, windows={"7d": window("allowed", 0.1, T + 1)})
        second = report(account="acct-1", reset=T + 2)
        third = report(account="acct-2", reset=T + 3)
        events = [
            event(1, READING, {**first, "profile": "work"}),
            event(2, READING, {**second, "profile": "work"}),
            event(3, "session.seen", {"profile": "other"}),
            event(4, READING, {"profile": "bad", "status": "Nope"}),
            event(5, READING, {**third, "profile": "play"}),
            event(6, READING, {**report(), "profile": "bare"}),
            event(7, READING, {**report(http_status=429, status="rejected", binding="7d",
                                        windows={"7d": window("rejected", 1.0, T + 3600)}), "profile": "hit"}),
        ]
        whole = capacity_state(events)
        self.assertEqual(sorted(whole.readings), ["bare", "hit", "play", "work"])
        self.assertEqual(throughs(whole), {"hit": T + 3600})
        self.assertEqual(whole.readings["work"].reset, T + 2)
        self.assertEqual((whole.readings["work"].seq, whole.readings["work"].at), (2, iso(T + 2)))
        self.assertEqual(whole.accounts, {"acct-1": "work", "acct-2": "play"})
        step = capacity_state(events[:2])
        self.assertEqual(throughs(step), {})
        self.assertEqual(capacity_state(events[2:], step), whole)
        self.assertEqual(step.readings["work"].reset, T + 2)

    def test_a_reading_that_is_not_out_ends_an_out_stretch_that_had_a_reset_ahead(self):
        out = {**report(http_status=429, status="rejected", binding="7d",
                        windows={"7d": window("rejected", 1.0, T + 3600)}), "profile": "work"}
        room = {**report(windows={"7d": window("allowed", 0.1, T + 3600)}), "profile": "work"}
        table = [
            ("out, then room before its reset", [event(50, READING, out), event(100, READING, room)], T + 100),
            ("out, room, then out again", [event(50, READING, out), event(100, READING, room),
                                           event(150, READING, out)], T + 3600),
            ("out through a reset that has passed, then room", [event(50, READING, out),
                                                                 event(4000, READING, room)], T + 3600),
            ("out until later, then out again until an earlier reset", [
                event(50, READING, {**out, "windows": {"7d": window("rejected", 1.0, T + 7200)}}),
                event(100, READING, out)], T + 3600),
        ]
        for name, events, through in table:
            with self.subTest(name):
                self.assertEqual(throughs(capacity_state(events)), {"work": through})


class AccountOutThroughTest(unittest.TestCase):
    """`account_out_through` (issue 2400, ADR-console-117): the latest moment the readings show an account out."""
    OUT = report(http_status=429, status="rejected", binding="7d", windows={"7d": window("rejected", 1.0, None)})
    ROOM = report(windows={"7d": window("allowed", 0.1, T + 9999)})

    def through(self, readings, signins, profile="b"):
        events = [event(seq, READING, {**document, "profile": name}) for seq, name, document in readings]
        state = capacity_state(events)
        view = capacity_view(sorted(signins), state, T + 1000, signins)
        return capacity.account_out_through(view, state, signins, profile)

    def test_a_room_reading_closes_an_alias_out_stretch_at_its_first_time_not_its_latest(self):
        signins = {"a": S("acct"), "b": S("acct")}
        readings = [(50, "a", self.OUT), (100, "b", self.ROOM), (200, "b", self.ROOM)]
        self.assertEqual(self.through(readings, signins), T + 100)
        self.assertEqual(self.through(readings[:2], signins), T + 100)
        self.assertEqual(self.through(readings[:1], signins), math.inf)

    def test_a_room_reading_taken_before_the_profile_joined_the_account_does_not_hide_its_later_one(self):
        """b read room on another account (seq 60), joined `acct` (account_seq 70) and read room again (seq 100):
        the reading at 100 is the first that belongs to `acct`, so it closes a's stretch."""
        joined = SignIn("signed_in", None, "t", True, "acct", 70, "other", None)
        signins = {"a": S("acct"), "b": joined}
        readings = [(50, "a", self.OUT), (60, "b", self.ROOM), (100, "b", self.ROOM), (200, "b", self.ROOM)]
        self.assertEqual(self.through(readings, signins), T + 100)

    def test_an_out_reading_of_the_account_a_profile_left_still_counts_for_that_account(self):
        left = SignIn("signed_in", None, "t", True, "acct-new", 50, "acct", None)
        signins = {"a": left, "b": S("acct")}
        with self.subTest("no reading of the account since"):
            self.assertEqual(self.through([(50, "a", self.OUT)], signins), math.inf)
        with self.subTest("a reading with room closes it"):
            self.assertEqual(self.through([(50, "a", self.OUT), (100, "b", self.ROOM)], signins), T + 100)
        with self.subTest("an out reading before the profile joined its account is not that account's"):
            joined = SignIn("signed_in", None, "t", True, "acct", 60, "acct-old", None)
            self.assertIsNone(self.through([(50, "a", self.OUT), (100, "b", self.ROOM)],
                                           {"a": joined, "b": S("acct")}))


class CapacityViewTest(unittest.TestCase):
    def state_of(self, kinds, now=T):
        readings = {}
        for index, kind in enumerate(kinds):
            name = f"p{index}"
            if kind == "ok":
                readings[name] = reading_of(report(
                    reset=T + 1000, windows={"7d": window("allowed", 0.1, T + 1000)}), name)
            elif kind == "out":
                readings[name] = reading_of(report(
                    http_status=429, status="rejected", reset=T + 1000, binding="7d",
                    windows={"7d": window("rejected", 1.0, T + 1000)}), name)
            elif kind == "reset":
                readings[name] = reading_of(report(
                    reset=T - 10, windows={"7d": window("allowed", 0.1, T - 10)}), name)
        names = [f"p{index}" for index in range(len(kinds))]
        return capacity_view(names, CapacityState(readings, {}), now)

    def test_a_profile_without_a_configured_directory_is_not_current_capacity(self):
        refused = reading_of(report(
            http_status=429, status="rejected", reset=T + 100, binding="7d",
            windows={"7d": window("rejected", 1.0, T + 100)}))
        gone = reading_of(report(reset=T + 1000, windows={"7d": window("allowed", 0.1, T + 1000)}),
                          "gone")
        state = CapacityState({"work": refused, "gone": gone}, {})
        current = capacity_view(["work"], state, T)
        self.assertEqual([e["profile"] for e in current["profiles"]], ["work"])
        self.assertIs(current["all_out"], True)
        self.assertEqual(current["resumes_at"], iso(T + 100))
        self.assertIs(current["tight"], False)

    def test_a_reset_that_has_passed_is_no_next_reset_whenever_the_view_is_built(self):
        read = reading_of(report(
            reset=T + 600, windows={"7d": window("allowed", 0.35, T + 600),
                                    "5h": window("allowed", 0.6, T + 600)}), "p1")
        state = CapacityState({"p1": read}, {})
        before = capacity_view(["p1"], state, T + 599)["profiles"][0]
        after = capacity_view(["p1"], state, T + 600)["profiles"][0]
        self.assertEqual((before["state"], before["week_left"], before["next_reset"]),
                         ("ok", 65, iso(T + 600)))
        self.assertEqual((after["state"], after["week_left"], after["five_hour_left"],
                          after["next_reset"]), ("reset", 100, 100, None))

    def test_tight_needs_every_other_profile_out(self):
        table = [(["ok"], False), (["ok", "out"], True), (["reset", "out", "out"], True),
                 (["ok", "unknown"], False), (["ok", "out", "unknown"], False),
                 (["ok", "ok"], False), (["out", "out"], False), (["unknown", "unknown"], False)]
        for kinds, tight in table:
            with self.subTest(kinds=kinds):
                self.assertIs(self.state_of(kinds)["tight"], tight)

    def test_profiles_with_no_reading_fold_into_one_note(self):
        three = self.state_of(["ok", "unknown", "unknown", "unknown"])
        self.assertEqual(three["no_reading"], "3 with no reading yet")
        self.assertEqual(len(three["profiles"]), 4)
        self.assertEqual(self.state_of(["ok", "out", "unknown"])["no_reading"],
                         "1 with no reading yet")
        self.assertIsNone(self.state_of(["ok", "out"])["no_reading"])
        self.assertIsNone(capacity.EMPTY["no_reading"])

    def test_every_profile_out_promotes_capacity_and_states_the_earliest_reset(self):
        def refused(until):
            return reading_of(report(
                http_status=429, status="rejected", reset=until, binding="7d",
                windows={"7d": window("rejected", 1.0, until)}))

        state = CapacityState({"a": refused(T + 100), "b": refused(T + 50)}, {})
        view_of = capacity_view(["a", "b"], state, T)
        project = ProjectState("p", "/srv/p", 1, "t1")
        item = {"key": "k", "project_id": "p", "answered": False, "held_work": 1}
        records = {("p", "k"): InboxRecord(item, "t1", "t1")}
        view = derive_view([project], records, {}, capacity=view_of)
        self.assertIs(view["capacity"]["all_out"], True)
        self.assertEqual(view["capacity"]["resumes_at"], iso(T + 50))
        self.assertEqual(view["statement"]["sentence"], ALL_OUT_SENTENCE)
        self.assertEqual(view["statement"]["inbox_items"], 1)
        self.assertEqual(view["statement"]["headline"], "1 card needs you")
        stale = derive_view([project], {}, {"p": ReadState(False, None)}, capacity=view_of)
        self.assertEqual(stale["statement"]["headline"], ALL_OUT_HEADLINE)
        self.assertEqual(stale["statement"]["sentence"], ALL_OUT_SENTENCE)
        self.assertTrue(stale["statement"]["stale"])
        quiet = derive_view([project], capacity=view_of)
        self.assertEqual(quiet["statement"]["headline"], ALL_OUT_HEADLINE)
        self.assertEqual(quiet["statement"]["inbox_items"], 0)
        partial = capacity_view(["a", "idle"], CapacityState({"a": state.readings["a"]}, {}), T)
        self.assertIs(partial["all_out"], False)
        ordinary = derive_view([project], capacity=partial)["statement"]
        self.assertEqual(ordinary["headline"], "You're done for now")
        self.assertEqual(ordinary["sentence"],
                         "No sprint is working; we'll put anything that needs you here.")

    def test_no_capacity_argument_equals_the_empty_capacity(self):
        states = [ProjectState("p", "/srv/p", 1, "t1", 2)]
        self.assertEqual(
            encode_view(derive_view(states)),
            encode_view(derive_view(states, capacity=capacity_view((), CapacityState({}, {}), 5.0))))
        self.assertEqual(derive_view(states)["capacity"], capacity.EMPTY)


def refused_reading(until, profile="work"):
    return reading_of(report(
        http_status=429, status="rejected", reset=until, binding="7d",
        windows={"7d": window("rejected", 1.0, until)}), profile)


class SigninCapacityTest(unittest.TestCase):
    def test_each_profile_entry_carries_its_sign_in(self):
        state = CapacityState({"work": open_reading()}, {})
        signins = {"work": SignIn("signed_in", iso(T + 10 * 86400), "t1")}
        shown = capacity_view(["spare", "work"], state, T, signins)
        by_name = {e["profile"]: e for e in shown["profiles"]}
        self.assertEqual(by_name["work"]["signin"], {
            "state": "signed_in", "ends_at": iso(T + 864000), "days_left": 10, "ask": False,
            "since": None, "ever_signed_in": True})
        self.assertEqual(by_name["spare"]["signin"], {
            "state": "unknown", "ends_at": None, "days_left": None, "ask": False, "since": None,
            "ever_signed_in": False})
        self.assertEqual(list(shown), ["tight", "all_out", "resumes_at", "no_reading", "profiles", "words"])

    def test_a_signed_out_profile_is_not_a_profile_with_no_reading(self):
        signins = {"default": SignIn("signed_out", None, "t1")}
        shown = capacity_view(["default", "work"], CapacityState({}, {}), T, signins)
        self.assertEqual(shown["no_reading"], "1 with no reading yet")
        by_name = {e["profile"]: e for e in shown["profiles"]}
        self.assertEqual(by_name["default"]["state"], "unknown")
        self.assertEqual(by_name["default"]["signin"]["state"], "signed_out")
        covered = capacity_view(["default", "work"], CapacityState({"work": open_reading()}, {}),
                                T, signins)
        self.assertIsNone(covered["no_reading"])

    def test_a_signed_out_profile_never_blocks_all_out_or_tight(self):
        signed_out = {"default": SignIn("signed_out", None, "t1")}
        out = CapacityState({"work": refused_reading(T + 100)}, {})
        shown = capacity_view(["default", "work"], out, T, signed_out)
        self.assertIs(shown["all_out"], True)
        self.assertEqual(shown["resumes_at"], iso(T + 100))
        tight = CapacityState({"work": open_reading(), "spare": refused_reading(T + 100, "spare")},
                              {})
        self.assertIs(capacity_view(["default", "spare", "work"], tight, T, signed_out)["tight"],
                      True)
        alone = capacity_view(["default"], CapacityState({}, {}), T, signed_out)
        self.assertIs(alone["all_out"], False)
        self.assertIs(alone["tight"], False)
        self.assertIsNone(alone["no_reading"])
        old = CapacityState({"work": refused_reading(T + 100), "default": open_reading_of("default")},
                            {})
        kept = capacity_view(["default", "work"], old, T, signed_out)
        self.assertIs(kept["all_out"], True)
        self.assertEqual(kept["resumes_at"], iso(T + 100))
        self.assertEqual({e["profile"]: e["state"] for e in kept["profiles"]},
                         {"default": "ok", "work": "out"})
        today = capacity_view(["default", "work"], old, T)
        self.assertIs(today["all_out"], False)

    def test_an_ask_is_open_exactly_within_three_days_or_signed_out(self):
        empty = CapacityState({}, {})

        def ask(signin, now):
            return capacity_view(["work"], empty, now, {"work": signin})["profiles"][0]["signin"]

        ending = SignIn("signed_in", iso(T + 259200), "t1")
        self.assertIs(ask(ending, T - 1)["ask"], False)
        at = ask(ending, T)
        self.assertIs(at["ask"], True)
        self.assertEqual(at["since"], iso(T))
        self.assertIs(ask(SignIn("signed_in", iso(T + 30 * 86400), "t2"), T + 10)["ask"], False)
        out = ask(SignIn("signed_out", None, "t3"), T + 10)
        self.assertIs(out["ask"], True)
        self.assertEqual(out["since"], "t3")
        self.assertIs(ask(SignIn("unknown", None, "t4"), T + 10)["ask"], False)


def S(account, seq=0):
    return SignIn("signed_in", None, "t", True, account, seq)


def seen(reading, seq, at=None):
    return dataclasses.replace(reading, seq=seq, **({} if at is None else {"at": at}))


def by_name(shown):
    return {e["profile"]: e for e in shown["profiles"]}


class DuplicateAccountCapacityTest(unittest.TestCase):
    A = "a@example.invalid"

    def test_two_profiles_on_one_account_are_flagged_and_count_once(self):
        state = CapacityState({
            "p1": seen(open_reading_of("p1"), 2, "t2"),
            "p2": seen(open_reading_of("p2"), 1, "t1"),
            "p3": refused_reading(T + 100, "p3")}, {})
        signins = {"p1": S(self.A), "p2": S(self.A), "p3": S("c@example.invalid")}
        shown = capacity_view(["p1", "p2", "p3"], state, T, signins)
        by = by_name(shown)
        self.assertEqual((by["p1"]["account"], by["p1"]["same_account_as"],
                          by["p1"]["duplicate_of"]), (self.A, ["p2"], None))
        self.assertEqual((by["p2"]["same_account_as"], by["p2"]["duplicate_of"]), (["p1"], "p1"))
        self.assertEqual(by["p2"]["read_at"], by["p1"]["read_at"])
        self.assertEqual((by["p3"]["account"], by["p3"]["same_account_as"],
                          by["p3"]["duplicate_of"]), ("c@example.invalid", [], None))
        self.assertIs(shown["tight"], True)

    def test_a_stale_duplicate_never_gives_room(self):
        signins = {"p1": S(self.A), "p2": S(self.A)}
        state = CapacityState({"p1": seen(refused_reading(T + 100, "p1"), 2),
                               "p2": seen(open_reading_of("p2"), 1)}, {})
        shown = capacity_view(["p1", "p2"], state, T, signins)
        for entry in shown["profiles"]:
            self.assertEqual((entry["state"], entry["out_until"]), ("out", iso(T + 100)))
        self.assertIs(shown["all_out"], True)
        self.assertEqual(shown["resumes_at"], iso(T + 100))
        self.assertEqual(manager.choose_profile(shown, {}), manager.Wait(iso(T + 100)))
        only = CapacityState({"p1": seen(open_reading_of("p1"), 2)}, {})
        shown = capacity_view(["p1", "p2"], only, T, signins)
        self.assertIsNone(shown["no_reading"])
        self.assertEqual((by_name(shown)["p2"]["duplicate_of"], by_name(shown)["p2"]["state"]),
                         ("p1", "ok"))

    def test_a_pinned_alias_reads_the_accounts_newest_reading(self):
        signins = {"p1": S(self.A), "p2": S(self.A)}
        state = CapacityState({"p1": seen(refused_reading(T + 100, "p1"), 2),
                               "p2": seen(open_reading_of("p2"), 1)}, {})
        shown = capacity_view(["p1", "p2"], state, T, signins, pinned="p2")
        by = by_name(shown)
        self.assertEqual(by["p1"]["duplicate_of"], "p2")
        self.assertEqual((by["p2"]["state"], by["p2"]["out_until"]), ("out", iso(T + 100)))
        self.assertIs(manager.has_room(by["p2"]), False)
        self.assertIs(shown["all_out"], True)
        self.assertEqual(manager.choose_profile(shown, {}), manager.Wait(iso(T + 100)))

    def test_an_excluded_aliass_newer_refusal_still_counts(self):
        signins = {"p1": S(self.A), "p2": S(self.A)}
        state = CapacityState({"p1": seen(refused_reading(T + 100, "p1"), 2),
                               "p2": seen(open_reading_of("p2"), 1)}, {})
        shown = capacity_view(["p1", "p2"], state, T, signins, excluded={"p1"})
        by = by_name(shown)
        self.assertEqual(by["p1"]["duplicate_of"], "p2")
        self.assertEqual(by["p2"]["state"], "out")
        self.assertIs(shown["all_out"], True)
        self.assertEqual(shown["resumes_at"], iso(T + 100))

    def test_the_counted_entry_is_the_included_then_pinned_then_smallest(self):
        state = CapacityState({"a": open_reading_of("a"), "b": open_reading_of("b")}, {})
        signins = {"a": S(self.A), "b": S(self.A)}
        table = [
            ({"excluded": {"a"}}, "a", "b"),
            ({"pinned": "b"}, "a", "b"),
            ({}, "b", "a"),
        ]
        for extra, duplicate, counted in table:
            with self.subTest(extra=extra):
                by = by_name(capacity_view(["a", "b"], state, T, signins, **extra))
                self.assertEqual(by[duplicate]["duplicate_of"], counted)
                self.assertIsNone(by[counted]["duplicate_of"])

    def test_a_reading_from_the_previous_account_does_not_count(self):
        signins = {"p1": S(self.A, 0), "p2": S(self.A, 5)}
        readings = {"p1": seen(refused_reading(T + 100, "p1"), 3),
                    "p2": seen(open_reading_of("p2"), 5)}
        shown = capacity_view(["p1", "p2"], CapacityState(readings, {}), T, signins)
        self.assertEqual([e["state"] for e in shown["profiles"]], ["out", "out"])
        self.assertIs(shown["all_out"], True)
        alone = capacity_view(["p2"], CapacityState(readings, {}), T, signins)
        self.assertEqual(by_name(alone)["p2"]["state"], "unknown")
        self.assertEqual(alone["no_reading"], "1 with no reading yet")
        readings["p2"] = seen(open_reading_of("p2"), 6)
        shown = capacity_view(["p1", "p2"], CapacityState(readings, {}), T, signins)
        self.assertEqual([e["state"] for e in shown["profiles"]], ["ok", "ok"])
        self.assertIs(shown["all_out"], False)

    def test_without_shared_accounts_nothing_changes(self):
        state = CapacityState({"work": open_reading_of("work"),
                               "spare": refused_reading(T + 100, "spare"),
                               "home": open_reading_of("home")}, {})
        signins = {"work": S("w@example.invalid"),
                   "spare": SignIn("unknown", None, "t", False, "x@example.invalid", 0)}
        shown = capacity_view(["home", "spare", "work"], state, T, signins)
        by = by_name(shown)
        self.assertEqual(list(by["work"])[-8:], ["signin", "excluded", "pinned", "account",
                                                 "same_account_as", "duplicate_of", "owner", "read"])
        self.assertEqual(by["work"]["account"], "w@example.invalid")
        self.assertEqual(by["spare"]["account"], "x@example.invalid")
        self.assertIsNone(by["home"]["account"])
        self.assertEqual([e["same_account_as"] for e in shown["profiles"]], [[], [], []])
        self.assertEqual([e["duplicate_of"] for e in shown["profiles"]], [None, None, None])
        bare = {name: SignIn(one.state, None, "t", True) for name, one in signins.items()}
        plain = capacity_view(["home", "spare", "work"], state, T, bare)
        for key in ("tight", "all_out", "resumes_at", "no_reading"):
            self.assertEqual(shown[key], plain[key])
        keep = ("profile", "state", "week_left", "five_hour_left", "next_reset", "out_until",
                "read_at")
        self.assertEqual([{k: e[k] for k in keep} for e in shown["profiles"]],
                         [{k: e[k] for k in keep} for e in plain["profiles"]])


def owned(reading, account, seq):
    return dataclasses.replace(reading, account=account, seq=seq)


def refusal_report(account, reset):
    return report(account=account, http_status=429, status="rejected", reset=reset, binding="7d",
                  windows={"7d": window("rejected", 1.0, reset)})


class AccountIdentityCapacityTest(unittest.TestCase):
    A = "a@example.invalid"
    B = "b@example.invalid"
    X = "acct-x"
    Y = "acct-y"

    def test_a_switching_aliass_newer_refusal_stays_with_its_account(self):
        refusal = owned(refused_reading(T + 100, "p2"), self.X, 2)
        signins = {"p1": S(self.A),
                   "p2": SignIn("signed_in", None, "t", True, self.B, 2, self.A, self.X)}
        state = CapacityState({"p1": owned(open_reading_of("p1"), self.X, 1), "p2": refusal}, {})
        by = by_name(capacity_view(["p1", "p2"], state, T, signins))
        self.assertEqual((by["p1"]["state"], by["p1"]["out_until"]), ("out", iso(T + 100)))
        self.assertIs(manager.has_room(by["p1"]), False)
        self.assertEqual(by["p2"]["state"], "unknown")
        later = owned(open_reading_of("p2"), self.Y, 3)
        kept = CapacityState({"p1": state.readings["p1"], "p2": later}, {},
                             {"p2": {self.X: refusal, self.Y: later}})
        by = by_name(capacity_view(["p1", "p2"], kept, T, signins))
        self.assertEqual((by["p1"]["state"], by["p2"]["state"]), ("out", "ok"))

    def test_a_late_reply_of_the_left_account_never_overwrites_the_new_ones(self):
        events = [
            event(1, READING, {**report(account=self.X, reset=T + 3600), "profile": "p1"}),
            event(2, READING, {**report(account=self.Y, reset=T + 3600), "profile": "p3"}),
            event(3, READING, {**report(account=self.X, reset=T + 3600), "profile": "p2"}),
            event(4, READING, {**refusal_report(self.Y, T + 100), "profile": "p2"}),
            event(5, READING, {**report(account=self.X, reset=T + 3600), "profile": "p2"}),
        ]
        signins = {"p1": S(self.A),
                   "p2": SignIn("signed_in", None, "t", True, self.B, 3, self.A, self.X),
                   "p3": S(self.B)}
        shown = capacity_view(["p1", "p2", "p3"], capacity_state(events), T, signins)
        by = by_name(shown)
        self.assertEqual((by["p2"]["state"], by["p3"]["state"]), ("out", "out"))
        self.assertEqual(by["p3"]["out_until"], iso(T + 100))
        self.assertEqual(by["p1"]["state"], "ok")
        self.assertEqual(by["p1"]["read_at"], iso(T + 5))
        self.assertEqual(throughs(capacity_state(events)), {"p2": T + 5})

    def test_the_left_reading_is_the_oldest_one_taken_after_the_boundary(self):
        a_reading = owned(open_reading_of("p"), self.X, 10)
        b_reading = owned(refused_reading(T + 100, "p"), self.Y, 20)
        state = CapacityState({"p": b_reading}, {}, {"p": {self.X: a_reading, self.Y: b_reading}})
        self.assertEqual(capacity.left_candidate(state, "p", S(self.A, 0)), a_reading)
        self.assertIsNone(capacity.left_candidate(state, "p", S(self.A, 20)))
        later = SignIn("signed_in", None, "t", True, self.B, 5, self.A, self.X)
        self.assertEqual(capacity.left_candidate(state, "p", later), b_reading)
        self.assertIsNone(capacity.left_candidate(CapacityState({}, {}), "p", None))

    def test_a_left_account_signed_back_in_to_skips_nothing(self):
        a_reading = owned(open_reading_of("p"), self.X, 50)
        b_reading = owned(refused_reading(T + 100, "p"), self.Y, 60)
        state = CapacityState({"p": b_reading}, {}, {"p": {self.X: a_reading, self.Y: b_reading}})
        back = SignIn("signed_in", None, "t", True, self.A, 5, self.A, self.X)
        left = capacity.left_candidate(state, "p", back)
        self.assertEqual(left, a_reading)
        row = signin.entry("p", signin.Status("signed_in", None, self.B), back,
                           state.readings["p"].seq, left.account, left.seq)[2]
        self.assertEqual((row["account_seq"], row["left_account"], row["left_reading"]),
                         (60, self.A, self.X))
        away = SignIn("signed_in", None, "t", True, self.B, 5, self.A, self.X)
        self.assertEqual(capacity.left_candidate(state, "p", away), b_reading)

    def test_new_account_readings_still_count_after_an_early_request_under_it(self):
        events = [
            event(10, READING, {**report(account=self.X, reset=T + 3600), "profile": "p"}),
            event(20, READING, {**refusal_report(self.Y, T + 100), "profile": "p"}),
        ]
        state = capacity_state(events)
        left = capacity.left_candidate(state, "p", S(self.A, 0))
        row = signin.entry("p", signin.Status("signed_in", None, self.B), S(self.A, 0),
                           state.readings["p"].seq, left.account, left.seq)[2]
        self.assertEqual((row["account_seq"], row["left_account"], row["left_reading"]),
                         (20, self.A, self.X))
        signins = {"p": SignIn("signed_in", None, "t", True, self.B, 20, self.A, self.X),
                   "q": S(self.B)}
        events.append(event(30, READING, {**refusal_report(self.Y, T + 200), "profile": "p"}))
        by = by_name(capacity_view(["p", "q"], capacity_state(events), T, signins))
        self.assertEqual((by["p"]["state"], by["p"]["out_until"]), ("out", iso(T + 200)))
        self.assertEqual(by["q"]["out_until"], iso(T + 200))

    def test_a_status_read_that_failed_keeps_the_known_account_grouping(self):
        signins = {"p1": S(self.A), "p2": SignIn("unknown", None, "t", True, self.A, 0)}
        state = CapacityState({"p1": seen(refused_reading(T + 100, "p1"), 2),
                               "p2": seen(open_reading_of("p2"), 1)}, {})
        shown = capacity_view(["p1", "p2"], state, T, signins)
        by = by_name(shown)
        self.assertEqual((by["p2"]["account"], by["p2"]["same_account_as"],
                          by["p2"]["duplicate_of"]), (self.A, ["p1"], "p1"))
        self.assertEqual(by["p2"]["state"], "out")
        self.assertIs(shown["all_out"], True)
        self.assertEqual(manager.choose_profile(shown, {}), manager.Wait(iso(T + 100)))


class OwnerCapacityTest(unittest.TestCase):
    def test_each_entry_names_the_login_that_owns_it(self):
        first = capacity_view(["colleague-1", "work"], CapacityState({}, {}), T,
                              owners={"colleague-1": "a@example.invalid"})
        second = capacity_view(["colleague-1", "work"], CapacityState({}, {}), T)
        self.assertEqual([e["owner"] for e in first["profiles"]], ["a@example.invalid", None])
        self.assertEqual([e["owner"] for e in second["profiles"]], [None, None])
        self.assertEqual(list(first["profiles"][0])[-2:], ["owner", "read"])
        self.assertEqual(
            [{k: v for k, v in e.items() if k != "owner"} for e in first["profiles"]],
            [{k: v for k, v in e.items() if k != "owner"} for e in second["profiles"]])
        for key in ("tight", "all_out", "resumes_at", "no_reading"):
            self.assertEqual(first[key], second[key])


class ReadAttemptCapacityTest(unittest.TestCase):
    """What an entry with no reading says about its latest allowance read (issue 2466, ADR-console-006)."""

    def test_a_signed_in_entry_with_no_reading_carries_its_read_attempt(self):
        profiles = ["done", "failed", "idle", "out", "run", "shared-b", "shared-a"]
        state = CapacityState({"done": open_reading_of("done"), "shared-a": open_reading_of("shared-a")}, {})
        signins = {name: S(None) for name in profiles}
        signins["out"] = SignIn("signed_out", None, "t")
        signins["shared-a"] = S("s@example.invalid")
        signins["shared-b"] = S("s@example.invalid")
        reads = {
            "done": capacity.ReadAttempt(False, False, None, T + 600),
            "failed": capacity.ReadAttempt(False, True, "timed_out", T + 600),
            "idle": capacity.ReadAttempt(False, False, None, T + 30),
            "out": capacity.ReadAttempt(True, False, None, None),
            "run": capacity.ReadAttempt(True, True, "exited", T + 600),
            "shared-b": capacity.ReadAttempt(False, False, None, T + 30),
        }
        shown = by_name(capacity_view(profiles, state, T, signins, reads=reads))
        self.assertEqual(shown["failed"]["read"], {"state": "failed", "kind": "timed_out", "next_at": iso(T + 600)})
        self.assertEqual(shown["idle"]["read"], {"state": "not_run", "kind": None, "next_at": iso(T + 30)})
        self.assertEqual(shown["run"]["read"], {"state": "running", "kind": None, "next_at": None})
        self.assertIsNone(shown["done"]["read"])
        self.assertIsNone(shown["out"]["read"])
        self.assertEqual(shown["shared-b"]["state"], "ok")
        self.assertIsNone(shown["shared-b"]["read"])
        self.assertEqual(list(shown["run"])[-2:], ["owner", "read"])
        plain = capacity_view(profiles, state, T, signins)
        self.assertEqual({e["read"] for e in plain["profiles"]}, {None})
        shown_view = capacity_view(profiles, state, T, signins, reads=reads)
        for key in ("tight", "all_out", "resumes_at", "no_reading"):
            self.assertEqual(shown_view[key], plain[key])
        words = shown_view["words"]
        self.assertEqual(words["read_running"], "being read now")
        self.assertEqual(words["read_failed_timed_out"], "the read timed out")
        self.assertEqual(words["read_failed"], "the read failed")
        self.assertEqual(words["read_next"], "the next try is at")
        self.assertEqual(words["read_not_run"], "not read yet; the next read is at")
        self.assertEqual(capacity.EMPTY["words"], words)

    def test_a_failure_of_no_known_kind_reads_failed_without_a_kind(self):
        reads = {"work": capacity.ReadAttempt(False, True, "OSError", T + 5)}
        shown = capacity_view(["work"], CapacityState({}, {}), T, {"work": S(None)}, reads=reads)
        self.assertEqual(shown["profiles"][0]["read"], {"state": "failed", "kind": None, "next_at": iso(T + 5)})


    def test_a_read_that_could_not_start_is_named_missing_so_no_view_word_spells_stalled(self):
        reads = {"work": capacity.ReadAttempt(False, True, "not_installed", T + 5)}
        shown = capacity_view(["work"], CapacityState({}, {}), T, {"work": S(None)}, reads=reads)
        self.assertEqual(shown["profiles"][0]["read"], {"state": "failed", "kind": "missing", "next_at": iso(T + 5)})
        self.assertIn("read_failed_missing", shown["words"])
        self.assertNotIn("stalled", json.dumps(shown).replace("not_run", ""))


class PinCapacityTest(unittest.TestCase):
    def test_the_pinned_entry_is_marked_and_changes_no_aggregate(self):
        state = CapacityState({"work": open_reading(), "home": refused_reading(T + 100, "home")}, {})
        plain = capacity_view(["home", "work"], state, T)
        marked = capacity_view(["home", "work"], state, T, pinned="home")
        self.assertEqual({e["profile"]: e["pinned"] for e in marked["profiles"]},
                         {"home": True, "work": False})
        self.assertEqual({e["pinned"] for e in plain["profiles"]}, {False})
        self.assertEqual(list(marked["profiles"][0])[-8:-5], ["signin", "excluded", "pinned"])
        for key in ("tight", "all_out", "resumes_at", "no_reading"):
            self.assertEqual(marked[key], plain[key])
        self.assertEqual(
            [{k: v for k, v in e.items() if k != "pinned"} for e in marked["profiles"]],
            [{k: v for k, v in e.items() if k != "pinned"} for e in plain["profiles"]])


class ExclusionCapacityTest(unittest.TestCase):
    def test_an_excluded_entry_keeps_its_reading_and_sign_in(self):
        state = CapacityState({"work": open_reading(), "home": open_reading_of("home")}, {})
        signins = {"work": SignIn("signed_in", None, "t1")}
        plain = capacity_view(["home", "work"], state, T, signins)
        marked = capacity_view(["home", "work"], state, T, signins, excluded={"work"})
        by_plain = {e["profile"]: e for e in plain["profiles"]}
        by_marked = {e["profile"]: e for e in marked["profiles"]}
        self.assertIs(by_marked["work"]["excluded"], True)
        self.assertIs(by_marked["home"]["excluded"], False)
        self.assertEqual({e["excluded"] for e in plain["profiles"]}, {False})
        for name in ("home", "work"):
            without = {k: v for k, v in by_marked[name].items() if k != "excluded"}
            self.assertEqual(without, {k: v for k, v in by_plain[name].items() if k != "excluded"})
        self.assertEqual(list(by_marked["work"])[-8:-6], ["signin", "excluded"])

    def test_an_excluded_profile_never_gives_room(self):
        out = CapacityState({"work": open_reading(), "spare": refused_reading(T + 100, "spare")}, {})
        shown = capacity_view(["spare", "work"], out, T, excluded={"work"})
        self.assertIs(shown["all_out"], True)
        self.assertEqual(shown["resumes_at"], iso(T + 100))
        self.assertIs(shown["tight"], False)
        self.assertEqual(manager.choose_profile(shown, {}), manager.Wait(iso(T + 100)))
        covered = CapacityState({"work": open_reading()}, {})
        self.assertIsNone(
            capacity_view(["home", "work"], covered, T, excluded={"home"})["no_reading"])
        self.assertEqual(capacity_view(["home", "work"], covered, T)["no_reading"],
                         "1 with no reading yet")
        alone = capacity_view(["work"], covered, T, excluded={"work"})
        self.assertIs(alone["all_out"], False)
        self.assertIs(alone["tight"], False)


class CapacityWordsTest(unittest.TestCase):
    """The fixed capacity phrases have one owner, and a view carries them (#1799, ADR-console-033)."""

    WORDS = {
        "account": "account",
        "out_until": "no allowance left until",
        "out_unknown": "no allowance left, reset time unknown",
        "signed_out": "signed out",
        "excluded": "excluded",
        "every_excluded": "every account excluded",
        "need_one": "1 account needs signing in",
        "need_many": "{n} accounts need signing in",
        "pool_out_until": "No account has allowance left until",
        "pool_out_unknown": "No account has allowance left; when one comes back is unknown.",
        "read_running": "being read now",
        "read_failed": "the read failed",
        "read_failed_missing": "the read could not start: the program is missing",
        "read_failed_timed_out": "the read timed out",
        "read_failed_unavailable": "the read could not run",
        "read_failed_exited": "the read ended with an error",
        "read_next": "the next try is at",
        "read_not_run": "not read yet; the next read is at",
    }

    def test_the_table_holds_the_issues_phrases(self):
        self.assertEqual(dict(capacity.CAPACITY_WORDS), self.WORDS)

    def test_a_capacity_view_and_the_empty_one_carry_the_table(self):
        state = CapacityState({"work": open_reading()}, {})
        self.assertEqual(capacity_view(["work"], state, T)["words"], self.WORDS)
        self.assertEqual(capacity_view([], CapacityState({}, {}), T)["words"], self.WORDS)
        self.assertEqual(capacity.EMPTY["words"], self.WORDS)

    def test_the_guest_pool_passes_the_table_on(self):
        from agent_tools.console import guest
        self.assertEqual(guest.pool_view(capacity.EMPTY, {})["words"], self.WORDS)

    # Guard, not a test of new behaviour: a capacity view already owned its own
    # copy of the table before issue 2466. This pins that the per-account read
    # outcome the view now carries keeps that property.
    def test_a_view_owns_its_copy_of_the_table(self):
        capacity_view([], CapacityState({}, {}), T)["words"]["account"] = "changed"
        self.assertEqual(capacity.EMPTY["words"]["account"], "account")


if __name__ == "__main__":
    unittest.main()
