"""Run it again on a held period check passes the answer's time to the check and holds its expiry (#2317).

Runner passes over a held issue against ForgeWorld, running the committed oMLX memory-day and
memory-floor checks as real children: the rerun result carries the time of the answer, every run of
the check while the rerun is its latest result gets it as `VERIFY_PENDING_ANCHOR` (never one the
runner inherited), and the expiry window of a not-yet answer that names the end of its period
starts no earlier than that end.
Run: just agent-workflow-tests
"""
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers as fm
from agent_tools.hosts import memory_floor_check, omlx_memory_day
from agent_tools.verification import verify_card, verify_issues, verify_owner
from agent_tools.verification import verify_exec as vx

from .test_memory_floor_activation import finished, make_store
from .test_memory_floor_check import watcher_state
from .test_omlx_memory_day import LINE, RUN, dump
from .test_verify_pending import bkey, check, line, result, stored_comment
from .test_verify_pending_failure_card import SENTENCE_TAIL
from .test_verify_pending_owner import OwnerBase

TIER = "integration"  # its cases run PassBase passes against ForgeWorld and spawn real children

REPO = Path(__file__).resolve().parents[1]
STALE = "2026-01-01T00:00:00+00:00"
ANSWER = "2026-12-06T07:36:00+00:00"
FLOOR_ANSWER = "2026-12-06T07:55:00+00:00"
FLOOR_END = "2026-12-13T07:55:00+00:00"
PANIC = "panic-full-2026-12-02-101500.0002.panic"


def day_lines(first, last):
    """The ISO days from `first` through `last`."""
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


class AnchorBase(OwnerBase):
    """The scratch directories, the stand-in checks and the clocks the anchored passes share."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"TZ": "UTC", "VERIFY_PENDING_ANCHOR": STALE})
        patch.start()
        self.addCleanup(patch.stop)
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.scratch / "state"
        self.state.mkdir()
        self.history = self.scratch / "history.jsonl"
        self.reports = self.scratch / "reports"
        self.reports.mkdir()
        self.record = self.scratch / "floor.json"
        (self.scratch / "now").write_text("2026-11-06T10:00:00+00:00", encoding="utf-8")
        checks = self.world.checkout / "checks"
        checks.mkdir()
        self.stand_in("memory-day", f"#!/bin/sh\nPYTHONPATH={REPO}/python exec {sys.executable} "
                                    '-m agent_tools.hosts.omlx_memory_day "$@"\n')
        self.stand_in("memory-floor", f"#!/bin/sh\nPYTHONPATH={REPO}/python exec {sys.executable} "
                                      f'-m agent_tools.hosts.memory_floor_check "$@" --now "$(/bin/cat {self.scratch}/now)"\n')  # the world's PATH has no cat
        self.stand_in("env.py", f"#!{sys.executable}\nimport json, os\n"
                                f"print(json.dumps(os.environ.get('VERIFY_PENDING_ANCHOR')))\n")

    def stand_in(self, name, text):
        path = self.world.checkout / "checks" / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def at(self, when):
        """Move the forge's clock and the clock the floor check reads together."""
        self.advance(when)
        (self.scratch / "now").write_text(when, encoding="utf-8")

    def counting_card(self, *checks):
        """Failing `checks` held and a pass that counts the failure and posts the card."""
        self.hold(*checks)
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        return card

    def output(self, state):
        """The one JSON line the check printed, of the latest result in `state`."""
        marker = [m for m in self.markers("verify-result") if m.fields["state"] == state][-1]
        return json.loads(verify_card.unfenced(marker.body)[1].splitlines()[0])

    def rerun_marker(self):
        return [m for m in self.markers("verify-result") if m.fields["state"] == "rerun"][-1]

    def due(self):
        stored = [m for m in (fm.parse(c) for c in self.world.stored()) if m]  # the ends too, which retire a due
        return verify_issues.live_one(stored, "verify-due", {"check": "0"})


class RunAgainAnchorTest(AnchorBase):
    # --- the omlx memory day ---------------------------------------------------

    def day_check(self, *args):
        return check(run={"script": "checks/memory-day",
                          "args": ["--state-dir", str(self.state), "--slot-history", str(self.history), *args]})

    def arrange_days(self, lines, runs):
        (self.state / "memory-watch.json").write_text(json.dumps({"since": "2026-11-24", "day": "2026-12-08"}))
        (self.state / "memory-peaks.jsonl").write_text("".join(dump(entry) for entry in lines))
        self.history.write_text("".join(dump(entry) for entry in runs))

    ANSWERING_RUNS = [RUN("2026-12-07T10:00:00Z", 600.0), RUN("2026-12-07T10:05:00Z", 600.0)]

    def test_run_again_on_omlx_memory_day_measures_the_first_full_day_after_the_answer(self):
        self.arrange_days([LINE("2026-11-25", jetsam=1), LINE("2026-12-07")], self.ANSWERING_RUNS)
        card = self.counting_card(self.day_check())
        self.at(ANSWER)
        self.tick(card.comment_id, "Run it again")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertEqual(self.rerun_marker().fields["anchor"], ANSWER)
        passed = self.output("pass")
        self.assertEqual((passed["day"], passed["anchor"]), ("2026-12-07", ANSWER))

    def test_a_run_again_measures_from_the_time_of_the_answer_not_of_the_pass_that_honours_it(self):
        self.arrange_days([LINE("2026-11-25", jetsam=1), LINE("2026-12-07")], self.ANSWERING_RUNS)
        card = self.counting_card(self.day_check())
        self.at(ANSWER)
        self.tick(card.comment_id, "Run it again")
        self.at("2026-12-07T09:00:00+00:00")  # the runner resumes the next day
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertEqual(self.rerun_marker().fields["anchor"], ANSWER)
        self.assertEqual(self.output("pass")["day"], "2026-12-07")

    def test_the_anchor_stays_while_the_check_run_again_is_not_yet(self):
        lines = [LINE("2026-11-25", jetsam=1)]
        self.arrange_days(lines, [])
        card = self.counting_card(self.day_check())
        self.at(ANSWER)
        self.tick(card.comment_id, "Run it again")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.results(), ["fail", "rerun"])
        self.assertEqual(self.due().fields["until"], "2026-12-08T00:00:00+00:00")
        self.arrange_days([*lines, LINE("2026-12-07")], self.ANSWERING_RUNS)
        self.at("2026-12-08T09:00:00+00:00")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertEqual(self.output("pass")["anchor"], ANSWER)

    def test_run_again_overrides_an_anchor_the_hold_names(self):
        self.arrange_days([LINE("2026-11-25", jetsam=1), LINE("2026-12-07")], self.ANSWERING_RUNS)
        card = self.counting_card(self.day_check("--anchor", "2026-11-24T00:00:00+00:00"))
        self.at(ANSWER)
        self.tick(card.comment_id, "Run it again")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertEqual(self.output("pass")["day"], "2026-12-07")

    # --- the memory floor week -------------------------------------------------

    def floor_check(self):
        return check(expires_after_days=3, run={"script": "checks/memory-floor", "args": [
            "week", "--record", str(self.record), "--state-dir", str(self.state), "--reports-dir", str(self.reports)]})

    def arrange_floor(self):
        self.record.write_text(json.dumps({"since": "2026-11-24T09:29:38-08:00"}))
        jetsam = {"2026-12-02": 7}
        (self.state / "memory-peaks.jsonl").write_text("".join(
            json.dumps({"day": day, "jetsam_exits": jetsam.get(day, 0)}) + "\n" for day in day_lines("2026-11-24", "2026-12-05")))
        (self.state / "memory-watch.json").write_text(json.dumps({"day": "2026-12-05", "jetsam_exits": 0}))
        panic = self.reports / PANIC
        panic.write_text("panic")
        stamp = datetime.fromisoformat("2026-12-02T12:00:00+00:00").timestamp()
        os.utime(panic, (stamp, stamp))

    def floor_answered(self):
        """A week not met, counted on its card, then Run it again ticked and the pass that runs it."""
        self.arrange_floor()
        self.hold(self.floor_check())
        self.at("2026-12-05T12:00:00+00:00")
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        self.at(FLOOR_ANSWER)
        self.tick(card.comment_id, "Run it again")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun"])
        self.assertEqual(self.due().fields["until"], FLOOR_END)

    def test_run_again_on_memory_floor_week_counts_a_fresh_week_from_the_answer(self):
        self.floor_answered()
        self.at("2026-12-10T08:00:00+00:00")  # past the answer plus the three days, inside the week
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun"])
        (self.state / "memory-peaks.jsonl").write_text((self.state / "memory-peaks.jsonl").read_text() + "".join(
            json.dumps({"day": day, "jetsam_exits": 0}) + "\n" for day in day_lines("2026-12-06", "2026-12-12")))
        (self.state / "memory-watch.json").write_text(json.dumps(watcher_state("2026-12-13")))
        self.at("2026-12-13T08:00:00+00:00")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertEqual(self.output("pass"), {"verdict": "met", "since": FLOOR_ANSWER, "until": FLOOR_END,
                                               "panics": [], "jetsam_exits": 0})

    def test_a_run_again_expires_its_allowance_after_the_period_ends(self):
        self.floor_answered()
        self.at("2026-12-13T08:00:00+00:00")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.results(), ["fail", "rerun"])
        self.at("2026-12-16T07:56:00+00:00")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "expired"])

    # --- no anchor -------------------------------------------------------------

    def test_a_run_with_no_run_again_gets_no_anchor(self):
        self.hold(check(run={"script": "checks/env.py"}))
        self.run_pass()
        self.assertEqual(self.results(), ["pass"])
        self.assertIsNone(self.output("pass"))

    def test_a_rerun_recorded_without_an_anchor_passes_none(self):
        c = check(run={"script": "checks/env.py"})
        key = bkey(c)
        card = fm.render("owner-action", {"reason": "verify-failure", "block": key, "check": "0", "checks": "0",
                                          "round": "1"}, "A check failed" + SENTENCE_TAIL,
                         verify_card.boxes(ticked=(verify_owner.RERUN,)))
        self.hold(c, extra=[stored_comment(11, result(key, 0, "fail")), stored_comment(12, card),
                            stored_comment(13, result(key, 0, "rerun", owner="12"))])
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertIsNone(self.output("pass"))

    def test_the_checks_read_the_variable_the_runner_sets(self):
        self.assertEqual({vx.ANCHOR_ENV, omlx_memory_day.ANCHOR_ENV, memory_floor_check.ANCHOR_ENV},
                         {"VERIFY_PENDING_ANCHOR"})

    # --- an until the check prints is never trusted ----------------------------

    def answer_not_yet(self, text):
        return json.dumps({"verdict": "not_yet", "until": text})

    def test_period_end_takes_only_a_time_the_marker_grammar_can_carry(self):
        good = "2026-12-13T07:55:00+00:00"
        self.assertEqual(vx.period_end(self.answer_not_yet(good)), good)
        self.assertEqual(vx.period_end(self.answer_not_yet("2026-12-13T07:55:00Z")), "2026-12-13T07:55:00Z")
        for bad in ("2026-12-13 07:55:00+00:00", "2026-12-13T07:55:00,5+00:00", "2026-12-13T07:55:00", 5, None):
            with self.subTest(until=bad):
                self.assertIsNone(vx.period_end(self.answer_not_yet(bad)))

    def test_period_end_is_none_for_output_nested_past_the_parser(self):
        self.assertIsNone(vx.period_end("[" * 16000 + "]" * 16000))

    def not_yet_check(self, until, **over):
        self.stand_in("not-yet.py", f"#!{sys.executable}\nimport json, sys\n"
                                    "print(json.dumps({'verdict': 'not_yet', 'until': sys.argv[1]}))\n"
                                    "sys.exit(75)\n")
        return check(run={"script": "checks/not-yet.py", "args": [until]}, **over)

    def test_a_deadline_far_in_the_future_holds_the_expiry_only_as_far_as_the_runner_allows(self):
        self.hold(self.not_yet_check("9999-12-31T23:59:59+00:00", expires_after_days=3))
        self.run_pass()
        start = self.due().updated_at
        self.at((start + timedelta(days=32)).isoformat())  # the runner allows 30 days, then the 3 days of the hold
        self.run_pass()
        self.assertEqual(self.results(), [])
        self.at((start + timedelta(days=34)).isoformat())
        self.run_pass()
        self.assertEqual(self.results(), ["expired"])

    def test_a_not_yet_until_outside_the_marker_grammar_writes_a_due_with_no_until(self):
        self.hold(self.not_yet_check("2026-12-13 07:55:00+00:00"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertNotIn("until", self.due().fields)

    def test_a_not_yet_until_in_the_far_future_does_not_stop_the_next_pass(self):
        self.hold(self.not_yet_check("9999-12-31T23:59:59+00:00"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.due().fields["until"], "9999-12-31T23:59:59+00:00")
        self.at("2026-12-07T00:00:00+00:00")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.results(), [])


class HoldAnchorTest(AnchorBase):
    """A hold whose week is counted from the activation of a merge (`--activated`)."""

    ACTIVATED = "d" * 40
    DEPLOYED = "e" * 40
    ACTIVATION_AT = "2026-12-05T23:16:36.785421+00:00"
    ACTIVATION_END = "2026-12-12T23:16:36.785421+00:00"

    def activation_check(self, **over):
        self.store = self.scratch / "events.sqlite3"
        make_store(self.store, [finished(self.ACTIVATION_AT, self.DEPLOYED)])
        self.world.respond("git", ["-C", str(self.world.checkout), "merge-base", "--is-ancestor",
                                   self.ACTIVATED, self.DEPLOYED], exit=0)
        return check(run={"script": "checks/memory-floor", "args": [
            "week", "--record", str(self.record), "--state-dir", str(self.state), "--reports-dir", str(self.reports),
            "--activated", self.ACTIVATED, "--log", str(self.store), "--repo-root", str(self.world.checkout)]}, **over)

    def arrange_activation(self, panic_day="2026-12-02"):
        self.record.write_text(json.dumps({"since": "2026-11-24T09:29:38-08:00"}))
        jetsam = {"2026-12-02": 7}
        days = ["2026-12-02", *day_lines("2026-12-05", "2026-12-12")]
        (self.state / "memory-peaks.jsonl").write_text("".join(
            json.dumps({"day": day, "jetsam_exits": jetsam.get(day, 0)}) + "\n" for day in days))
        (self.state / "memory-watch.json").write_text(json.dumps(watcher_state("2026-12-13")))
        panic = self.reports / PANIC
        panic.write_text("panic")
        stamp = datetime.fromisoformat(f"{panic_day}T12:00:00+00:00").timestamp()
        os.utime(panic, (stamp, stamp))

    def test_a_hold_anchored_at_an_activation_counts_the_week_from_it(self):
        self.arrange_activation()
        self.hold(self.activation_check())
        self.at("2026-12-13T00:00:00+00:00")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(self.output("pass"), {
            "verdict": "met", "since": self.ACTIVATION_AT, "until": self.ACTIVATION_END,
            "panics": [], "jetsam_exits": 0})

    def test_a_week_found_after_the_first_wait_still_holds_the_expiry_until_it_ends(self):
        self.arrange_activation()
        self.hold(self.activation_check(expires_after_days=3))
        self.store.unlink()
        make_store(self.store, [])  # no activation yet
        self.at("2026-12-05T12:00:00+00:00")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertNotIn("until", self.due().fields)
        self.store.unlink()
        make_store(self.store, [finished(self.ACTIVATION_AT, self.DEPLOYED)])
        self.at("2026-12-06T00:00:00+00:00")
        self.run_pass()
        self.assertEqual(self.due().fields["until"], self.ACTIVATION_END)
        self.at("2026-12-10T00:00:00+00:00")  # past three days from the first wait, inside the week
        self.run_pass()
        self.assertEqual(self.results(), [])

    def test_run_again_on_an_activation_anchored_week_measures_a_fresh_week_before_it_can_expire(self):
        self.arrange_activation(panic_day="2026-12-08")
        self.hold(self.activation_check(expires_after_days=3))
        self.at("2026-12-13T00:00:00+00:00")
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        self.at("2026-12-13T08:00:00+00:00")
        self.tick(card.comment_id, "Run it again")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun"])
        self.assertEqual(self.due().fields["until"], "2026-12-20T08:00:00+00:00")
        self.at("2026-12-17T09:00:00+00:00")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun"])
        peaks = self.state / "memory-peaks.jsonl"
        peaks.write_text(peaks.read_text() + "".join(
            json.dumps({"day": day, "jetsam_exits": 0}) + "\n" for day in day_lines("2026-12-13", "2026-12-19")))
        (self.state / "memory-watch.json").write_text(json.dumps(watcher_state("2026-12-20")))
        self.at("2026-12-20T09:00:00+00:00")
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertEqual(self.output("pass")["since"], "2026-12-13T08:00:00+00:00")
