"""The verify slot's memory wait: a long-lane run starts only on a fresh floor-record reading with room for it.

It starts `verify-slot` processes in scratch git repositories against a floor record the test writes.

Run: just agent-workflow-tests
"""

import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_tools.delivery import verify_queue, verify_slot
from agent_tools.delivery.verify_slot import (
    MEMORY_LINE, MEMORY_UNREAD_LINE, NO_SLOT_EXIT, NO_SLOT_LINE, WAITING_LINE, MemoryRule)
from .test_verify_slot import SlotHarness, is_place, read_until, wait_for

TIER = "integration"

GIB = 1 << 30
FLOOR_GIB = 10
BIG_URL = "https://github.com/example/big.git"
SMALL_URL = "https://github.com/example/small.git"


def memory_line(available, bound, floor=FLOOR_GIB):
    return MEMORY_LINE.format(available=available, floor=floor, bound=bound)


def is_line(text):
    return lambda line: line == text


class MemoryAdmissionTest(SlotHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.record = Path(self.home) / "floor.json"

    def declare_memory(self, **extra):
        self.declare(verify_memory={
            "floor_record": str(self.record), "default_run_gib": 4,
            "repository_run_gib": {"example/big": 9}}, **extra)

    def floor(self, available_gib, age=0):
        now = datetime.now(timezone.utc)
        self.write({"at": now.isoformat(), "floor_bytes": FLOOR_GIB * GIB,
                    "available_bytes": int(available_gib * GIB),
                    "available_at": (now - timedelta(seconds=age)).isoformat()})

    def write(self, value):
        text = value if isinstance(value, str) else json.dumps(value)
        self.record.write_text(text)

    def test_a_run_waits_while_memory_is_under_the_floor_plus_its_bound_and_starts_once_it_is_not(self):
        self.floor(13)
        self.declare_memory(verify_slots=2)
        p = self.start("a")
        lines = read_until(p, is_line(memory_line(13.0, 4)))
        self.assertEqual(lines[-1], "verify-slot: available memory 13.0 GiB is under the 10.0 GiB floor "
                                    "plus this repository's 4 GiB run bound; waiting")
        self.assertFalse(self.mark("a", "start").exists())
        self.floor(14)
        self.assertTrue(wait_for(self.mark("a", "start")))
        self.release("a")
        self.assertEqual(self.finish(p)[0], 0)

    def test_the_repository_bound_is_used_and_the_run_behind_it_keeps_its_place(self):
        self.floor(15)
        self.declare_memory(verify_slots=2)
        big = self.start("big", cwd=self.repository("big", BIG_URL))
        read_until(big, is_line(memory_line(15.0, 9)))
        small = self.start("small", cwd=self.repository("small", SMALL_URL))
        read_until(small, is_place(2))
        self.assertFalse(self.mark("small", "start").exists())
        big.kill()
        big.wait()
        self.assertTrue(wait_for(self.mark("small", "start")))
        self.release("small")
        self.assertEqual(self.finish(small)[0], 0)

    def test_the_slot_count_stays_the_upper_bound(self):
        self.floor(100)
        self.declare_memory(verify_slots=1)
        first = self.start("first")
        self.assertTrue(wait_for(self.mark("first", "start")))
        second = self.start("second")
        read_until(second, is_line(WAITING_LINE.format(count=1)))
        self.assertFalse(self.mark("second", "start").exists())
        self.release("first")
        self.assertEqual(self.finish(first)[0], 0)
        self.assertTrue(wait_for(self.mark("second", "start")))
        self.release("second")
        code, err = self.finish(second)
        self.assertEqual(code, 0)
        self.assertNotIn("available memory", err)

    def test_an_unusable_reading_waits_with_a_line_and_a_fresh_one_at_the_threshold_starts(self):
        now = datetime.now(timezone.utc).isoformat()
        self.declare_memory(verify_slots=2)
        rows = (
            ("missing", None),
            ("unreadable", "not json"),
            ("malformed", {"at": now, "floor_bytes": True, "available_bytes": 30 * GIB, "available_at": now}),
            ("malformed", {"at": now, "floor_bytes": FLOOR_GIB * GIB, "available_bytes": 30 * GIB}),
            ("stale", "stale"),
            ("future", "future"),
        )
        for number, (why, row) in enumerate(rows):
            with self.subTest(why=why, row=number):
                name = f"run{number}"
                self.record.unlink(missing_ok=True)
                if row == "stale":
                    self.floor(30, age=120)
                elif row == "future":
                    self.floor(30, age=-120)  # the clock stepped back after the floor stamped it
                elif row is not None:
                    self.write(row)
                p = self.start(name)
                read_until(p, is_line(MEMORY_UNREAD_LINE.format(why=why)))
                self.assertFalse(self.mark(name, "start").exists())
                self.floor(14)
                self.assertTrue(wait_for(self.mark(name, "start")))
                self.release(name)
                self.assertEqual(self.finish(p)[0], 0)

    def test_one_reading_with_room_for_one_run_admits_one_run(self):
        self.floor(15)  # 5 GiB over the floor: room for one 4 GiB run, not two
        self.declare_memory(verify_slots=2)
        a = self.start("a")
        self.assertTrue(wait_for(self.mark("a", "start")))
        b = self.start("b")
        read_until(b, is_line(memory_line(11.0, 4)))  # a's 4 GiB is already off the reading
        time.sleep(1)  # several polls on the same reading
        self.assertFalse(self.mark("b", "start").exists())
        self.floor(17, age=5)  # a reading taken before a started still counts a: 17 - 4 < 10 + 4
        time.sleep(1)
        self.assertFalse(self.mark("b", "start").exists())
        self.floor(17)  # a reading taken after a started has a in it
        self.assertTrue(wait_for(self.mark("b", "start")))
        self.release("a")
        self.release("b")
        self.assertEqual(self.finish(a)[0], 0)
        self.assertEqual(self.finish(b)[0], 0)

    def test_a_reading_stamped_after_now_is_never_room_for_a_run_admitted_before_the_stamp(self):
        self.floor(15, age=-120)  # 5 GiB over the floor, stamped two minutes ahead of the clock
        admitted = verify_queue.Holder(None, "just test", at=time.time() - 30, run_gib=4)
        for holders in ((), (admitted,)):
            with self.subTest(holders=len(holders)):
                self.assertEqual(
                    verify_slot.memory_wait(MemoryRule(self.record, 4), time.time(), holders),
                    ("unread", "future"),
                )

    def test_a_finished_run_no_longer_counts_against_the_reading(self):
        self.floor(15)
        self.declare_memory(verify_slots=2)
        a = self.start("a")
        self.assertTrue(wait_for(self.mark("a", "start")))
        b = self.start("b")
        read_until(b, is_line(memory_line(11.0, 4)))
        self.release("a")
        self.assertEqual(self.finish(a)[0], 0)
        self.assertTrue(wait_for(self.mark("b", "start")))
        self.release("b")
        self.assertEqual(self.finish(b)[0], 0)

    def test_a_memory_wait_ends_at_the_wait_limit(self):
        self.floor(1)
        self.declare_memory(verify_slots=2)
        p = self.start("a", "--wait-limit", "1")
        code, err = self.finish(p)
        self.assertEqual(code, NO_SLOT_EXIT)
        self.assertIn(NO_SLOT_LINE.format(limit=1), err)
        self.assertFalse(self.mark("a", "start").exists())

    def test_the_short_lane_ignores_memory(self):
        with tempfile.TemporaryDirectory() as scratch:
            record = Path(scratch) / "floor.json"
            now = datetime.now(timezone.utc).isoformat()
            record.write_text(json.dumps({"at": now, "floor_bytes": FLOOR_GIB * GIB,
                                          "available_bytes": GIB, "available_at": now}))
            slots = Path(scratch) / "slots"
            slots.mkdir()
            ticket, held, reason, _, _, _ = verify_slot._decide(
                slots, 1, False, None, "k", "just lint", None, 1,
                lane=verify_queue.SHORT_LANE, memory=MemoryRule(record, 4))
            try:
                self.assertIsNotNone(held)
                self.assertIsNone(reason)
            finally:
                if held is not None:
                    verify_slot._close_all(held[1], held[0])


if __name__ == "__main__":
    unittest.main()
