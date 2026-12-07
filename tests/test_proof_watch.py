"""The proof run's record, the day reading and the console's watch over them.

`RecordTest` pins the record: a run that ends without its `ended` line is closed as `interrupted` by
the next run, an unmoved daily run leaves one `unmoved` line, only newline-terminated lines are
durable, and the gate keeps a scheduled run from being `busy` because of the watch's upkeep.

Run: just test-files tests/test_proof_watch.py
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import proof_run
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


if __name__ == "__main__":
    unittest.main()
