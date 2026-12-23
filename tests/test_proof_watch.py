"""The proof run's record, the day reading and the console's watch over them.

`RecordTest` pins the record: a run that ends without its `ended` line is closed as `interrupted` by
the next run, an unmoved daily run leaves one `unmoved` line, only newline-terminated lines are
durable, and the gate keeps a scheduled run from being `busy` because of the watch's upkeep.

Run: just test-files tests/test_proof_watch.py
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time as clock
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import proof_run, proof_watch
from tests.accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

FIXTURE = "o/fixture"
SHA_A = "a" * 40
SHA_B = "b" * 40
REAL_FLOCK = fcntl.flock


def write_lines(path: Path, lines: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")


def read_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def refuse(*_arguments):
    raise AssertionError("an unmoved day touches no checkout and no engine")


def prove_unmoved(tmp: Path, *, now: datetime) -> proof_run.Outcome:
    proven = tmp / "proven.jsonl"
    if not proven.exists():
        write_lines(proven, [{"format": 1, "issue": 3, "project": FIXTURE,
                              "proven": "2026-12-01T00:00:00Z", "revision": SHA_B, "run": "r"}])
    return proof_run.prove(lambda: SHA_B, mode="daily", root=refuse, slug=FIXTURE, branch="main",
                           tracker=object(), engine=refuse, proven=proven,
                           attempts=tmp / "proof-runs.jsonl", lock=tmp / "proof-run.lock", env={},
                           now=lambda: now)


def gate_contention(lock: Path, thread_name: str):
    """`(contended, wrapper)`: `contended` is set once the thread `thread_name` finds the gate held."""
    contended = threading.Event()

    def on_the_gate(fd: int) -> bool:
        gate = os.stat(proof_run.gate_path(lock))
        held = os.fstat(fd)
        return (held.st_dev, held.st_ino) == (gate.st_dev, gate.st_ino)

    def wrapper(fd, operation):
        blocking = bool(operation & fcntl.LOCK_EX) and not operation & fcntl.LOCK_NB
        if (threading.current_thread().name == thread_name and blocking and on_the_gate(fd)):
            try:
                return REAL_FLOCK(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                contended.set()
        return REAL_FLOCK(fd, operation)

    return contended, wrapper


def started_line(attempt: str, at: str) -> dict:
    return {"format": 1, "attempt": attempt, "event": "started", "mode": "daily",
            "project": FIXTURE, "revision": SHA_A, "at": at}


class RecordTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.attempts = self.tmp / "proof-runs.jsonl"
        self.lock = self.tmp / "proof-run.lock"

    def test_the_next_run_closes_an_unended_started_line_as_interrupted(self):
        started = started_line("c" * 32, "2026-12-02T14:00:01Z")
        write_lines(self.attempts, [started])

        outcome = prove_unmoved(self.tmp, now=datetime(2026, 12, 3, 14, 0, 1, tzinfo=timezone.utc))

        self.assertEqual(outcome.action, "unmoved")
        self.assertEqual(read_lines(self.attempts)[:2], [
            started,
            {"format": 1, "attempt": "c" * 32, "event": "ended", "code": None, "end": "interrupted",
             "run": None, "issue": None, "at": "2026-12-03T14:00:01Z"}])

    def test_an_unmoved_daily_run_records_one_unmoved_line(self):
        proven = self.tmp / "proven.jsonl"
        write_lines(proven, [{"format": 1, "issue": 3, "project": FIXTURE,
                              "proven": "2026-12-01T00:00:00Z", "revision": SHA_B, "run": "r"}])
        before = proven.read_bytes()

        prove_unmoved(self.tmp, now=datetime(2026, 12, 4, 14, 0, 1, tzinfo=timezone.utc))
        found = read_lines(self.attempts)

        self.assertEqual(len(found), 1)
        line = found[0]
        self.assertEqual(set(line), {"format", "attempt", "event", "mode", "project", "revision", "at"})
        self.assertEqual((line["event"], line["mode"], line["project"], line["revision"], line["at"]),
                         ("unmoved", "daily", FIXTURE, SHA_B, "2026-12-04T14:00:01Z"))
        self.assertRegex(line["attempt"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(proven.read_bytes(), before)

    def test_a_closed_attempt_is_not_closed_again(self):
        write_lines(self.attempts, [
            started_line("d" * 32, "2026-12-02T14:00:01Z"),
            {"format": 1, "attempt": "d" * 32, "event": "ended", "code": 3, "end": "task",
             "run": None, "issue": None, "at": "2026-12-02T14:30:00Z"}])
        before = self.attempts.read_bytes()

        closed = proof_run.close_interrupted(
            self.attempts, datetime(2026, 12, 3, 14, 0, 1, tzinfo=timezone.utc))

        self.assertEqual(closed, [])
        self.assertEqual(self.attempts.read_bytes(), before)

    def test_a_torn_end_is_not_a_durable_end(self):
        torn = {"format": 1, "attempt": "c" * 32, "event": "ended", "code": 0, "end": "done",
                "run": "r", "issue": 3, "at": "2026-12-02T14:30:00Z"}
        self.attempts.write_bytes((json.dumps(started_line("c" * 32, "2026-12-02T14:00:01Z")) + "\n"
                                   + json.dumps(torn)).encode("utf-8"))

        prove_unmoved(self.tmp, now=datetime(2026, 12, 3, 14, 0, 1, tzinfo=timezone.utc))

        found = read_lines(self.attempts)
        self.assertEqual([line["event"] for line in found], ["started", "ended", "unmoved"])
        self.assertEqual(found[1], {"format": 1, "attempt": "c" * 32, "event": "ended", "code": None,
                                    "end": "interrupted", "run": None, "issue": None,
                                    "at": "2026-12-03T14:00:01Z"})
        self.assertTrue(self.attempts.read_bytes().endswith(b"\n"))

    def test_a_second_run_is_busy_and_an_upkeep_does_not_wait_for_a_run(self):
        seen: dict[str, bool] = {}

        def second() -> None:
            with proof_run.run_lock(self.lock) as held:
                seen["second"] = held
            with proof_run.upkeep_lock(self.lock) as held:
                seen["upkeep"] = held

        with proof_run.run_lock(self.lock) as first:
            thread = threading.Thread(target=second, name="second")
            thread.start()
            thread.join(5)

        self.assertIs(first, True)
        self.assertFalse(thread.is_alive())
        self.assertIs(seen["second"], False)
        self.assertIs(seen["upkeep"], False)
        with proof_run.run_lock(self.lock) as third:
            self.assertIs(third, True)

    def test_a_run_started_during_upkeep_waits_for_it_and_records_its_outcome(self):
        inside, release = threading.Event(), threading.Event()
        contended, wrapper = gate_contention(self.lock, "scheduled")
        seen: dict[str, object] = {}

        def upkeep() -> None:
            with proof_run.upkeep_lock(self.lock) as held:
                seen["held"] = held
                inside.set()
                release.wait(10)

        def scheduled() -> None:
            seen["outcome"] = prove_unmoved(
                self.tmp, now=datetime(2026, 12, 4, 14, 0, 1, tzinfo=timezone.utc))

        with mock.patch.object(proof_run.fcntl, "flock", wrapper):
            first = threading.Thread(target=upkeep, name="upkeep")
            first.start()
            self.assertTrue(inside.wait(5))
            second = threading.Thread(target=scheduled, name="scheduled")
            second.start()
            self.assertTrue(contended.wait(5))
            release.set()
            first.join(5)
            second.join(5)

        self.assertIs(seen["held"], True)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(seen["outcome"].action, "unmoved")
        self.assertEqual(read_lines(self.attempts)[-1]["event"], "unmoved")

    def test_a_malformed_end_does_not_stop_recovery(self):
        write_lines(self.attempts, [
            {"format": 1, "attempt": [], "event": "ended", "code": 0, "end": "done", "run": "r",
             "issue": 3, "at": "2026-12-02T14:30:00Z"},
            started_line("c" * 32, "2026-12-02T14:00:01Z")])

        outcome = prove_unmoved(self.tmp, now=datetime(2026, 12, 3, 14, 0, 1, tzinfo=timezone.utc))

        self.assertEqual(outcome.action, "unmoved")
        found = read_lines(self.attempts)
        self.assertEqual([line["event"] for line in found], ["ended", "started", "ended", "unmoved"])
        self.assertEqual(found[2], {"format": 1, "attempt": "c" * 32, "event": "ended", "code": None,
                                    "end": "interrupted", "run": None, "issue": None,
                                    "at": "2026-12-03T14:00:01Z"})

    def test_a_format_that_is_not_the_int_one_is_not_an_end_for_recovery_or_the_watch(self):
        for name, format_ in (("true", True), ("one point zero", 1.0)):
            with self.subTest(name):
                write_lines(self.attempts, [
                    started_line("c" * 32, "2026-12-02T14:00:01Z"),
                    {"format": format_, "attempt": "c" * 32, "event": "ended", "code": 0, "end": "done",
                     "run": "r", "issue": 3, "at": "2026-12-02T14:03:01Z"}])

                found = proof_watch.days(proof_run.records(self.attempts), fixture=FIXTURE,
                                         now=datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc),
                                         since=date(2026, 12, 2), tz=timezone.utc)
                closed = proof_run.close_interrupted(
                    self.attempts, datetime(2026, 12, 3, 14, 0, 1, tzinfo=timezone.utc))

                self.assertEqual(found[-1].state, "running")
                self.assertEqual(closed, ["c" * 32])

    def test_the_latest_proven_revision_never_reads_the_torn_tail(self):
        proven = self.tmp / "proven.jsonl"
        good = json.dumps({"format": 1, "revision": SHA_A})
        torn = json.dumps({"format": 1, "revision": SHA_B})

        proven.write_text(f"{good}\n{torn}", "utf-8")
        self.assertEqual(proof_run.latest_proven(proven), SHA_A)

        proven.write_text(f"{good}\n{torn}\n", "utf-8")
        self.assertEqual(proof_run.latest_proven(proven), SHA_B)

        proven.write_text(json.dumps({"format": True, "revision": SHA_B}) + "\n", "utf-8")
        self.assertIsNone(proof_run.latest_proven(proven))

    def test_a_daily_run_is_not_unmoved_against_a_torn_proven_tail(self):
        proven = self.tmp / "proven.jsonl"
        proven.write_text(json.dumps({"format": 1, "issue": 3, "project": FIXTURE,
                                      "proven": "2026-12-01T00:00:00Z", "revision": SHA_B, "run": "r"}),
                          "utf-8")

        with self.assertRaises(AssertionError):
            prove_unmoved(self.tmp, now=datetime(2026, 12, 4, 14, 0, 1, tzinfo=timezone.utc))

        self.assertNotIn("unmoved", [line["event"] for line in read_lines(self.attempts)])


TZ =timezone(timedelta(hours=-8))
DAYS_NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
WEEK_NOW = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "home/common/verify-pending/checks/proof-run-week"
INTERRUPTED_END = "interrupted"


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def attempt_of(day: date) -> str:
    return f"{day.toordinal():032x}"


def daily(day: date, attempt: str | None = None, *, code: int | None = 0, end: str | None = "done",
          run: str | None = None, ended: bool = True, at: str = "14:00:01") -> list[dict]:
    attempt = attempt or attempt_of(day)
    started = datetime.fromisoformat(f"{day}T{at}+00:00")
    found = [started_line(attempt, stamp(started))]
    if ended:
        found.append({"format": 1, "attempt": attempt, "event": "ended", "code": code, "end": end,
                      "run": run or f"run-{day}", "issue": 3,
                      "at": stamp(started + timedelta(minutes=3))})
    return found


def unmoved(day: date) -> list[dict]:
    return [{"format": 1, "attempt": attempt_of(day), "event": "unmoved", "mode": "daily",
             "project": FIXTURE, "revision": SHA_B, "at": f"{day}T14:00:01Z"}]


def interrupted(day: date, attempt: str) -> list[dict]:
    return [started_line(attempt, f"{day}T14:00:01Z"),
            {"format": 1, "attempt": attempt, "event": "ended", "code": None, "end": "interrupted",
             "run": None, "issue": None, "at": f"{day + timedelta(days=1)}T14:00:01Z"}]


def span(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def greens(*found: date) -> list[dict]:
    return [line for day in found for line in daily(day)]


class DaysTest(unittest.TestCase):
    def read(self, lines, *, since, now=DAYS_NOW):
        return proof_watch.days(lines, fixture=FIXTURE, now=now, since=since, tz=TZ)

    def cards(self, lines, *, since, now=DAYS_NOW):
        return proof_watch.cards(self.read(lines, since=since, now=now), fixture=FIXTURE)

    def test_a_record_missing_one_day_and_one_red_end_gives_one_card_each(self):
        lines = (greens(date(2026, 11, 29), date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3),
                        date(2026, 12, 5))
                 + daily(date(2026, 11, 30), "e" * 32, code=3, end="task",
                         run="6-20261130T140015Z-roxy"))

        found = self.cards(lines, since=date(2026, 11, 29))

        self.assertEqual([card.key for card in found],
                         ["red/2026-11-30/" + "e" * 32, "missing/2026-12-04"])
        self.assertEqual(found[0].question, "The daily proof run 6-20261130T140015Z-roxy of o/fixture "
                                            "on 2026-11-30 ended task (code 3).")
        self.assertEqual(found[0].options, proof_watch.RED_OPTIONS)
        self.assertEqual(found[1].question, "The daily proof run of o/fixture on 2026-12-04 did not "
                                            "start by 09:00 local time.")
        self.assertEqual(found[1].options, proof_watch.MISSING_OPTIONS)

    def test_the_card_titles_name_the_day_and_the_end(self):
        lines = (greens(date(2026, 12, 3), date(2026, 12, 5))
                 + daily(date(2026, 12, 4), "e" * 32, code=3, end="task"))
        lines += []
        found = self.cards(lines, since=date(2026, 12, 3))
        self.assertEqual([card.title for card in found],
                         ["The daily proof run of 2026-12-04 ended task"])
        found = self.cards(greens(date(2026, 12, 3), date(2026, 12, 5)), since=date(2026, 12, 3))
        self.assertEqual([card.title for card in found],
                         ["The daily proof run did not start on 2026-12-04"])

    def test_an_interrupted_attempt_counts_as_a_red_day(self):
        lines = interrupted(date(2026, 12, 2), "a" * 32) + greens(
            date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 5))

        found = self.read(lines, since=date(2026, 12, 2))

        self.assertEqual(found[0], proof_watch.Day(date(2026, 12, 2), "red", False,
                                                   (proof_watch.Red("a" * 32, None, "interrupted", None),)))
        cards = proof_watch.cards(found, fixture=FIXTURE)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].question, "The daily proof run attempt aaaaaaaaaaaa of o/fixture on "
                                            "2026-12-02 ended interrupted (code none).")

    def test_a_successful_retry_does_not_turn_an_interrupted_day_green(self):
        day = date(2026, 12, 3)
        lines = interrupted(day, "a" * 32) + daily(day, "b" * 32, at="15:00:01")

        found = self.read(lines, since=day, now=datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc))

        self.assertEqual(found[0].state, "red")
        self.assertEqual([red.attempt for red in found[0].reds], ["a" * 32])

    def test_a_started_line_with_no_end_is_running_and_raises_nothing(self):
        lines = daily(date(2026, 12, 5), ended=False)

        found = self.read(lines, since=date(2026, 12, 5))

        self.assertEqual(found, [proof_watch.Day(date(2026, 12, 5), "running", False, ())])
        self.assertEqual(proof_watch.cards(found, fixture=FIXTURE), [])

    def test_today_is_pending_before_its_deadline_and_missing_at_it(self):
        lines = daily(date(2026, 12, 4))
        before = datetime(2026, 12, 5, 16, 59, 59, tzinfo=timezone.utc)
        at = datetime(2026, 12, 5, 17, 0, 0, tzinfo=timezone.utc)

        found = self.read(lines, since=date(2026, 12, 4), now=before)
        self.assertEqual([(day.day, day.state) for day in found],
                         [(date(2026, 12, 4), "green"), (date(2026, 12, 5), "pending")])
        self.assertEqual(proof_watch.cards(found, fixture=FIXTURE), [])

        found = self.read(lines, since=date(2026, 12, 4), now=at)
        self.assertEqual((found[1].state, found[1].late), ("missing", True))
        self.assertEqual([card.key for card in proof_watch.cards(found, fixture=FIXTURE)],
                         ["missing/2026-12-05"])

    def test_a_start_after_the_deadline_is_late(self):
        now = datetime(2026, 12, 5, 17, 5, tzinfo=timezone.utc)
        for start, late in (("17:02:00", True), ("16:59:00", False)):
            with self.subTest(start=start):
                lines = daily(date(2026, 12, 5), ended=False, at=start)

                found = self.read(lines, since=date(2026, 12, 5), now=now)

                self.assertEqual((found[0].state, found[0].late), ("running", late))
                self.assertEqual([card.key for card in proof_watch.cards(found, fixture=FIXTURE)],
                                 ["missing/2026-12-05"] if late else [])

    def test_each_red_attempt_is_one_card_whatever_follows_it(self):
        now = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)
        day = date(2026, 12, 3)
        e, f = "e" * 32, "f" * 32
        cases = (
            ("red", daily(day, e, code=3, end="task") + daily(day, f, code=1, end=None, at="15:00:01"),
             [f"red/2026-12-03/{e}", f"red/2026-12-03/{f}"]),
            ("green", daily(day, e, code=3, end="task") + daily(day, f, at="15:00:01"),
             [f"red/2026-12-03/{e}"]),
        )
        for state, lines, keys in cases:
            with self.subTest(state=state):
                found = self.read(lines, since=day, now=now)

                self.assertEqual(found[0].state, state)
                self.assertEqual([card.key for card in proof_watch.cards(found, fixture=FIXTURE)], keys)

    def test_an_unmoved_day_raises_no_card(self):
        lines = greens(date(2026, 12, 3)) + unmoved(date(2026, 12, 4)) + greens(date(2026, 12, 5))

        found = self.read(lines, since=date(2026, 12, 3))

        self.assertEqual(found[1].state, "unmoved")
        self.assertEqual(proof_watch.cards(found, fixture=FIXTURE), [])

    def test_the_day_reading_follows_its_precedence(self):
        day = date(2026, 12, 5)
        cases = (
            ("green", daily(day, "e" * 32, code=3, end="task") + daily(day, "f" * 32, at="15:00:01")),
            ("red", daily(day, "e" * 32, code=3, end="task")
             + daily(day, "f" * 32, ended=False, at="15:00:01")),
            ("running", daily(day, "f" * 32, ended=False) + unmoved(day)),
        )
        for state, lines in cases:
            with self.subTest(state=state):
                self.assertEqual(self.read(lines, since=day)[0].state, state)

    def test_only_the_fixtures_daily_lines_count(self):
        now_mode = {**started_line("1" * 32, "2026-12-04T14:00:01Z"), "mode": "now"}
        other = {**started_line("2" * 32, "2026-12-04T14:00:01Z"), "project": "o/other"}
        lines = [now_mode, other] + greens(date(2026, 12, 5))

        found = self.read(lines, since=date(2026, 12, 4))

        self.assertEqual(found[0].state, "missing")
        self.assertEqual([card.key for card in proof_watch.cards(found, fixture=FIXTURE)],
                         ["missing/2026-12-04"])

    def test_no_day_before_since_or_the_lookback_is_read(self):
        everything = greens(*span(date(2026, 11, 20), date(2026, 12, 5)))
        with self.subTest(since="3 Dec"):
            found = self.read(everything, since=date(2026, 12, 3))
            self.assertEqual([day.day for day in found], span(date(2026, 12, 3), date(2026, 12, 5)))
        with self.subTest(since="20 Nov"):
            found = self.read(everything, since=date(2026, 11, 20))
            self.assertEqual(found[0].day, date(2026, 11, 28))
            self.assertEqual(found[-1].day, date(2026, 12, 5))
        with self.subTest(since="6 Dec"):
            self.assertEqual(self.read(everything, since=date(2026, 12, 6)), [])
        with self.subTest(since="an empty record"):
            found = self.read([], since=date(2026, 12, 5))
            self.assertEqual(found, [proof_watch.Day(date(2026, 12, 5), "missing", True, ())])
            self.assertEqual([card.key for card in proof_watch.cards(found, fixture=FIXTURE)],
                             ["missing/2026-12-05"])
        with self.subTest(since="before the first line"):
            lines = greens(date(2026, 12, 4), date(2026, 12, 5))
            found = self.read(lines, since=date(2026, 12, 3))
            self.assertEqual(found[0].state, "missing")
            self.assertEqual([card.key for card in proof_watch.cards(found, fixture=FIXTURE)],
                             ["missing/2026-12-03"])


class WeekTest(unittest.TestCase):
    FIRST, LAST = date(2026, 12, 2), date(2026, 12, 8)

    def week(self, lines):
        return proof_watch.week(lines, fixture=FIXTURE, now=WEEK_NOW, tz=TZ)

    def rest(self, *left_out: date) -> list[dict]:
        return greens(*(day for day in span(self.FIRST, self.LAST) if day not in left_out))

    def test_the_week_is_met_when_each_of_the_seven_days_has_its_lines(self):
        skipped = (date(2026, 12, 4), date(2026, 12, 6))
        lines = (self.rest(*skipped) + unmoved(skipped[0])
                 + daily(skipped[1], "e" * 32, code=3, end="task"))

        code, report = self.week(lines)

        self.assertEqual(code, 0)
        self.assertEqual(report["state"], "met")
        self.assertEqual([entry["day"] for entry in report["days"]],
                         [str(day) for day in span(self.FIRST, self.LAST)])
        self.assertTrue(all(entry["met"] for entry in report["days"]))

    def test_a_mixed_day_passes_when_it_holds_a_qualifying_line(self):
        day = date(2026, 12, 5)
        cases = (
            ("unmoved", interrupted(day, "a" * 32) + unmoved(day)),
            ("ended task", interrupted(day, "a" * 32) + daily(day, "b" * 32, code=3, end="task")),
        )
        for name, mixed in cases:
            with self.subTest(name):
                code, report = self.week(self.rest(day) + mixed)

                self.assertEqual(code, 0)
                entry = report["days"][3]
                self.assertEqual((entry["day"], entry["met"]), ("2026-12-05", True))
        self.assertEqual(self.week(self.rest(day) + cases[0][1])[1]["days"][3]["state"], "red")

    def test_the_week_is_not_met_for_a_missing_running_or_interrupted_day(self):
        day = date(2026, 12, 5)
        cases = (
            ("missing", [], "missing"),
            ("interrupted", interrupted(day, "a" * 32), "red"),
            ("running", daily(day, ended=False), "running"),
        )
        for name, mixed, state in cases:
            with self.subTest(name):
                code, report = self.week(self.rest(day) + mixed)

                self.assertEqual(code, 1)
                self.assertEqual(report["state"], "not_met")
                entry = report["days"][3]
                self.assertEqual((entry["met"], entry["state"]), (False, state))

    def test_an_end_counts_only_for_its_own_attempt(self):
        day = date(2026, 12, 5)
        other = {"format": 1, "attempt": "b" * 32, "event": "ended", "code": 0, "end": "done",
                 "run": "r", "issue": 3, "at": "2026-12-05T14:03:01Z"}
        started = started_line("a" * 32, "2026-12-05T14:00:01Z")

        code, report = self.week(self.rest(day) + [started, other])
        self.assertEqual((code, report["days"][3]["met"]), (1, False))

        code, report = self.week(self.rest(day) + [started, {**other, "attempt": "a" * 32}])
        self.assertEqual((code, report["days"][3]["met"]), (0, True))

    def test_a_retry_that_ends_well_meets_the_week_for_an_interrupted_day(self):
        day = date(2026, 12, 5)

        code, report = self.week(self.rest(day) + interrupted(day, "a" * 32)
                                 + daily(day, "b" * 32, at="15:00:01"))

        self.assertEqual(code, 0)
        self.assertEqual((report["days"][3]["met"], report["days"][3]["state"]), (True, "red"))

    def test_the_week_cli_exits_two_when_the_record_cannot_be_read(self):
        with tempfile.TemporaryDirectory() as directory:
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(proof_run, "attempts_path", return_value=Path(directory)), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = proof_watch.main(["week", "--fixture", FIXTURE])

        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertTrue(err.getvalue().startswith("proof-watch: "))

    def test_the_week_cli_refuses_a_bad_fixture(self):
        for argv in (["week"], ["week", "--fixture", "nope"], ["month", "--fixture", FIXTURE]):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = proof_watch.main(argv)

                self.assertEqual(code, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(len(err.getvalue().splitlines()), 1)
                self.assertTrue(err.getvalue().startswith("proof-watch: "))

    def test_the_week_check_script_judges_the_week_from_the_repository_root(self):
        text = CHECK.read_text("utf-8")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertNotIn("# verify-period:", text)
        staged = subprocess.run(["git", "-C", str(REPO), "ls-files", "-s", str(CHECK)],
                                capture_output=True, text=True, timeout=30, check=True).stdout
        self.assertTrue(staged.startswith("100755 "), staged)
        self.assertTrue(os.access(CHECK, os.X_OK))

        with tempfile.TemporaryDirectory() as home:
            attempts = Path(home) / ".agents/state/engine/proof-runs.jsonl"
            attempts.parent.mkdir(parents=True)
            attempts.write_text("", "utf-8")

            def run() -> tuple[int, dict]:
                done = subprocess.run([str(CHECK), "--fixture", FIXTURE], cwd=REPO,
                                      env={**os.environ, "HOME": home}, capture_output=True, text=True,
                                      timeout=30)
                self.assertEqual(len(done.stdout.splitlines()), 1, done.stderr)
                return done.returncode, json.loads(done.stdout)

            code, report = run()
            self.assertEqual((code, report["state"]), (1, "not_met"))

            today = date.today()
            lines = []
            for back in range(9):
                noon = datetime.combine(today - timedelta(days=back), time(12)).astimezone()
                lines += [started_line(attempt_of(today - timedelta(days=back)), stamp(noon))]
                lines += [{"format": 1, "attempt": attempt_of(today - timedelta(days=back)),
                           "event": "ended", "code": 0, "end": "done", "run": "r", "issue": 3,
                           "at": stamp(noon + timedelta(minutes=3))}]
            write_lines(attempts, lines)

            code, report = run()
            self.assertEqual((code, report["state"]), (0, "met"))


NOW = DAYS_NOW


class FakeForge:
    """A card forge that records its calls and numbers the issues it files from 100."""

    def __init__(self, state: str = "absent", posts=()):
        self.issues: list[str] = []
        self.states: list[int] = []
        self.labels: list[int] = []
        self.posts: list[tuple[int, str]] = []
        self.answer = state
        self.results = list(posts)
        self.number = 99

    def issue(self, card) -> int:
        self.issues.append(card.key)
        self.number += 1
        return self.number

    def state(self, issue: int, card) -> str:
        self.states.append(issue)
        return self.answer

    def label(self, issue: int) -> None:
        self.labels.append(issue)

    def post(self, issue: int, card, cancel) -> bool:
        self.posts.append((issue, card.key))
        return self.results.pop(0) if self.results else True

    def calls(self) -> list:
        return [self.issues, self.states, self.labels, self.posts]


class PromptForge(FakeForge):
    """A forge that keeps prompts as `PostDecisionAsync` does: a post re-adopts an unanswered prompt of the
    same question, and otherwise appends a new one."""

    def __init__(self, posts=()):
        super().__init__(posts=posts)
        self.prompts: dict[int, list[dict]] = {}
        self.answer_after_state = False

    def post(self, issue: int, card, cancel) -> bool:
        self.posts.append((issue, card.key))
        held = self.prompts.setdefault(issue, [])
        if not any(p["question"] == card.question and not p["answered"] for p in held):
            held.append({"question": card.question, "answered": False})
        return self.results.pop(0)

    def state(self, issue: int, card) -> str:
        self.states.append(issue)
        held = self.prompts.get(issue, [])
        found = ("absent" if not held else "answered" if any(p["answered"] for p in held) else "open")
        if self.answer_after_state:
            for prompt in held:
                prompt["answered"] = True
        return found


class WatcherTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.attempts = self.tmp / "proof-runs.jsonl"
        self.lock = self.tmp / "proof-run.lock"
        self.seen = self.tmp / "proof-watch.json"
        self.out = io.StringIO()

    def watcher(self, forge, *, now=lambda: NOW) -> proof_watch.Watcher:
        return proof_watch.Watcher(FIXTURE, "o/platform", attempts=self.attempts, lock=self.lock,
                                   seen=self.seen, forge=forge, now=now, tz=TZ, out=self.out)

    def seed(self, since: str, raised=(), pending=None) -> None:
        self.seen.write_text(json.dumps({"format": 1, "since": since, "raised": list(raised),
                                         "pending": pending or {}}), "utf-8")

    def saved(self) -> dict:
        return json.loads(self.seen.read_text("utf-8"))

    def one_missing_day(self) -> str:
        write_lines(self.attempts, greens(date(2026, 12, 5)))
        self.seed("2026-12-04")
        return "missing/2026-12-04"

    def test_a_pass_closes_the_unended_line_and_raises_one_card_per_finding_once(self):
        write_lines(self.attempts, greens(date(2026, 11, 29), date(2026, 11, 30), date(2026, 12, 1),
                                          date(2026, 12, 3), date(2026, 12, 5))
                    + daily(date(2026, 12, 2), "a" * 32, ended=False))
        self.seed("2026-11-29")
        fake = FakeForge()
        watcher = self.watcher(fake)
        red, missing = "red/2026-12-02/" + "a" * 32, "missing/2026-12-04"

        first = watcher(threading.Event())
        second = watcher(threading.Event())

        self.assertEqual(first, [red, missing])
        self.assertEqual(second, [])
        ends = [line for line in read_lines(self.attempts)
                if line["event"] == "ended" and line["attempt"] == "a" * 32]
        self.assertEqual(ends, [{"format": 1, "attempt": "a" * 32, "event": "ended", "code": None,
                                 "end": "interrupted", "run": None, "issue": None,
                                 "at": "2026-12-05T18:00:00Z"}])
        self.assertEqual(fake.issues, [red, missing])
        self.assertEqual(fake.states, [100, 101])
        self.assertEqual(fake.posts, [(100, red), (101, missing)])
        self.assertEqual(self.saved()["raised"], sorted([red, missing]))
        self.assertEqual(self.saved()["pending"], {})
        text = self.out.getvalue()
        self.assertEqual(text.count(f"console: proof_watch closed {'a' * 32}"), 1)
        self.assertEqual(text.count("console: proof_watch raised"), 2)

    def test_a_run_started_during_the_pass_recovery_records_its_outcome(self):
        write_lines(self.attempts, daily(date(2026, 12, 2), "a" * 32, ended=False))
        self.seed("2026-12-01")
        real = proof_run.close_interrupted
        inside, release = threading.Event(), threading.Event()

        def close(attempts, now):
            if threading.current_thread().name == "watch":
                inside.set()
                release.wait(10)
            return real(attempts, now)

        contended, wrapper = gate_contention(self.lock, "scheduled")
        seen: dict[str, object] = {}
        watcher = self.watcher(FakeForge())

        def scheduled() -> None:
            seen["outcome"] = prove_unmoved(
                self.tmp, now=datetime(2026, 12, 5, 14, 0, 1, tzinfo=timezone.utc))

        with mock.patch.object(proof_run, "close_interrupted", close), \
                mock.patch.object(proof_run.fcntl, "flock", wrapper):
            first = threading.Thread(target=lambda: watcher(threading.Event()), name="watch")
            first.start()
            self.assertTrue(inside.wait(5))
            second = threading.Thread(target=scheduled, name="scheduled")
            second.start()
            self.assertTrue(contended.wait(5))
            release.set()
            first.join(5)
            second.join(5)

        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(seen["outcome"].action, "unmoved")
        self.assertEqual([line["event"] for line in read_lines(self.attempts)][1:], ["ended", "unmoved"])

    def test_a_failed_post_is_tried_again_on_the_same_issue(self):
        key = self.one_missing_day()
        fake = FakeForge(posts=[False, True])
        watcher = self.watcher(fake)

        first = watcher(threading.Event())

        self.assertEqual(first, [])
        self.assertIn(f"console: proof_watch_failed {key}", self.out.getvalue())
        self.assertEqual(self.saved()["pending"], {key: 100})
        self.assertEqual(self.saved()["raised"], [])
        self.assertEqual(watcher(threading.Event()), [key])
        self.assertEqual(fake.issues, [key])
        self.assertEqual(fake.states, [100, 100])
        self.assertEqual(fake.posts, [(100, key), (100, key)])

    def test_a_pending_card_is_reconciled_with_its_issue(self):
        for state in ("closed", "answered", "open", "unlabelled"):
            with self.subTest(state=state):
                self.out.truncate(0)
                self.out.seek(0)
                key = self.one_missing_day()
                self.seed("2026-12-04", pending={key: 7})
                fake = FakeForge(state=state)

                found = self.watcher(fake)(threading.Event())

                self.assertEqual(found, [])
                self.assertEqual(fake.posts, [])
                self.assertEqual(fake.issues, [])
                self.assertEqual(fake.labels, [7] if state == "unlabelled" else [])
                self.assertEqual(self.saved()["raised"], [key])
                self.assertEqual(self.saved()["pending"], {})
                self.assertIn(f"console: proof_watch kept {key} ({state})", self.out.getvalue())
        with self.subTest(state="absent"):
            key = self.one_missing_day()
            self.seed("2026-12-04", pending={key: 7})
            fake = FakeForge(state="absent")

            found = self.watcher(fake)(threading.Event())

            self.assertEqual(found, [key])
            self.assertEqual(fake.posts, [(7, key)])
            self.assertEqual(fake.issues, [])

    def test_an_answer_between_reconcile_and_retry_leaves_one_prompt(self):
        key = self.one_missing_day()
        fake = PromptForge(posts=[False])
        watcher = self.watcher(fake)

        self.assertEqual(watcher(threading.Event()), [])
        fake.answer_after_state = True
        second = watcher(threading.Event())

        self.assertEqual(second, [])
        self.assertEqual(fake.prompts[100], [{"question": fake.prompts[100][0]["question"],
                                              "answered": True}])
        self.assertEqual(fake.posts, [(100, key)])
        self.assertEqual(self.saved()["raised"], [key])
        self.assertEqual(self.saved()["pending"], {})

    def test_a_pass_while_a_run_holds_the_lock_closes_nothing(self):
        write_lines(self.attempts, daily(date(2026, 12, 5), ended=False))
        self.seed("2026-12-05")
        before = self.attempts.read_bytes()
        fake = FakeForge()

        with proof_run.run_lock(self.lock) as held:
            self.assertTrue(held)
            found = self.watcher(fake)(threading.Event())

        self.assertEqual(found, [])
        self.assertEqual(self.attempts.read_bytes(), before)
        self.assertEqual(fake.calls(), [[], [], [], []])

    def test_a_pass_while_another_holds_the_watch_lock_raises_nothing(self):
        self.one_missing_day()
        fake = FakeForge()
        descriptor = os.open(self.seen.with_name(self.seen.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)

        found = self.watcher(fake)(threading.Event())

        self.assertEqual(found, [])
        self.assertEqual(fake.calls(), [[], [], [], []])

    def test_a_pending_card_outside_the_window_is_retried_until_it_is_raised(self):
        write_lines(self.attempts, greens(*span(date(2026, 11, 3), date(2026, 12, 5))))
        self.seed("2026-11-01", pending={"missing/2026-11-02": 5})
        fake = FakeForge(posts=[False, True])
        watcher = self.watcher(fake)
        key = "missing/2026-11-02"

        first = watcher(threading.Event())

        self.assertEqual((first, fake.posts), ([], [(5, key)]))
        self.assertEqual(self.saved()["pending"], {key: 5})
        self.assertEqual(watcher(threading.Event()), [key])
        self.assertEqual(fake.posts, [(5, key), (5, key)])
        self.assertEqual((self.saved()["pending"], self.saved()["raised"]), ({}, [key]))
        self.assertEqual(watcher(threading.Event()), [])
        self.assertEqual(self.saved()["raised"], [])

    def test_the_first_pass_before_the_deadline_still_raises_that_days_cards(self):
        seven = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)
        nine = datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc)
        write_lines(self.attempts, [])
        fake = FakeForge()

        self.assertEqual(self.watcher(fake, now=lambda: seven)(threading.Event()), [])
        self.assertEqual(self.saved()["since"], "2026-12-06")
        self.assertEqual(self.watcher(fake, now=lambda: nine)(threading.Event()),
                         ["missing/2026-12-06"])

    def test_a_watch_state_that_cannot_be_read_is_kept_and_the_pass_fails(self):
        key = self.one_missing_day()
        self.seed("2026-12-04", raised=["missing/2026-12-03"], pending={key: 7})
        before = self.seen.read_bytes()
        real = Path.read_text

        def unreadable(path, *arguments, **keywords):
            if path == self.seen:
                raise PermissionError(13, "denied")
            return real(path, *arguments, **keywords)

        fake = FakeForge()
        with mock.patch.object(Path, "read_text", unreadable), self.assertRaises(OSError):
            self.watcher(fake)(threading.Event())

        self.assertEqual(self.seen.read_bytes(), before)
        self.assertEqual(fake.calls(), [[], [], [], []])

    def test_a_watch_state_that_is_not_utf8_reads_as_empty_and_is_rewritten(self):
        self.one_missing_day()
        self.seen.write_bytes(b'{"format": 1, "since": "2026-12-01", \xff\xfe garbage')
        fake = FakeForge()

        self.watcher(fake)(threading.Event())

        self.assertIsNotNone(self.saved()["since"])
        self.assertEqual(self.saved()["format"], 1)

    def test_the_seen_record_keeps_only_keys_inside_the_window(self):
        write_lines(self.attempts, greens(*span(date(2026, 11, 1), date(2026, 12, 5))))
        self.seed("2026-11-01", raised=["missing/2026-11-01", "missing/2026-12-04"],
                  pending={"missing/2026-11-02": 5})
        fake = FakeForge()

        found = self.watcher(fake)(threading.Event())

        self.assertEqual(found, [])
        self.assertEqual(fake.calls(), [[], [], [], []])
        self.assertEqual(self.saved()["raised"], ["missing/2026-12-04"])
        self.assertEqual(self.saved()["pending"], {})

    def test_the_first_pass_starts_the_watch_and_a_legacy_gap_raises_nothing(self):
        def utc(day: int, hour: int) -> datetime:
            return datetime(2026, 12, day, hour, tzinfo=timezone.utc)

        cases = (
            ("a legacy gap", greens(date(2026, 12, 3), date(2026, 12, 5)),
             [(NOW, []), (utc(6, 16), []), (utc(6, 17), ["missing/2026-12-06"])]),
            ("an empty record", [], [(utc(6, 12), []), (utc(6, 17), ["missing/2026-12-06"])]),
        )
        for name, lines, passes in cases:
            with self.subTest(name):
                self.seen.unlink(missing_ok=True)
                write_lines(self.attempts, lines)
                fake = FakeForge()
                moment = [NOW]
                watcher = self.watcher(fake, now=lambda: moment[0])

                for index, (at, expected) in enumerate(passes):
                    moment[0] = at
                    self.assertEqual(watcher(threading.Event()), expected, (name, at))
                    if index == 0:
                        self.assertEqual(self.saved()["since"], "2026-12-06")
                        self.assertEqual(fake.calls(), [[], [], [], []])

    def test_a_shutdown_during_a_post_ends_the_child_promptly(self):
        key = self.one_missing_day()
        ready = self.tmp / "ready"
        argv = [sys.executable, "-c",
                f"import os, time; open({str(ready)!r}, 'w').write(str(os.getpid())); time.sleep(30)"]
        forge = proof_watch.CardForge("o/platform", timeout=20)
        watcher = self.watcher(forge)
        stop = threading.Event()

        with mock.patch.object(proof_watch.decision_card, "marked_issue", return_value=100), \
                mock.patch.object(proof_watch.decision_card, "prompt_state", return_value="absent"), \
                mock.patch.object(proof_watch.decision_card.siblings, "platform_argv", return_value=argv), \
                contextlib.redirect_stderr(io.StringIO()):
            thread = proof_watch.start(watcher, stop)
            deadline = clock.monotonic() + 5
            while clock.monotonic() < deadline and not (ready.exists() and ready.read_text("utf-8")):
                clock.sleep(0.02)
            self.assertTrue(ready.exists() and ready.read_text("utf-8"), "the child never ran")
            pid = int(ready.read_text("utf-8"))
            stop.set()
            thread.join(5)

        self.assertFalse(thread.is_alive())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.saved()["pending"], {key: 100})
        self.assertEqual(self.saved()["raised"], [])

    def test_the_loop_passes_at_once_and_reports_a_failing_pass(self):
        stop, second, calls = threading.Event(), threading.Event(), []

        def watch(cancel):
            calls.append(cancel)
            if len(calls) == 1:
                raise RuntimeError("boom")
            second.set()

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            thread = proof_watch.start(watch, stop, seconds=0.01)
            self.assertTrue(second.wait(5))
            stop.set()
            thread.join(5)

        self.assertIn("console: proof_watch_loop_failed RuntimeError: boom", err.getvalue())
        self.assertEqual(thread.name, proof_watch.WATCH_THREAD)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls[0], stop)


if __name__ == "__main__":
    unittest.main()
