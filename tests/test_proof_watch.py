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
import tempfile
import threading
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import proof_run, proof_watch
from tests.accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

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


TZ = timezone(timedelta(hours=-8))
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


if __name__ == "__main__":
    unittest.main()
