"""The eleven-m5 memory floor's pressure trigger, replayed against the recorded kill windows.

Feeds the memory watch's recorded samples (compressor plus unowned memory, available memory) of the
three windows in which the kernel ended oMLX through `enforce_once`, one sample per call, with the floor
daemon restarted between samples, and checks the floor ends one agent tree in the 1 Dec and 2 Dec
windows before the recorded kill, ends at most 8 across the 29 Nov stretch, and never signals oMLX or
its child. Available memory read 20 to 41 GiB in all of them, so the available-only floor ends nothing.
Run: just agent-workflow-tests
"""

import dataclasses
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from agent_tools.hosts.memory_floor import GIB, Limits, enforce_once, protected_pids, restore_loop
from tests.test_memory_floor import OWNERS, W1, FakeIo, proc, table_of

TIER = "fast"

WINDOWS = json.loads((Path(__file__).parent / "fixtures" / "memory-floor" / "kill-windows.json").read_text())["windows"]
LIMITS = Limits(
    10 * GIB, 3, 5, 16 * GIB, 2 * GIB, 2, 10, 400 * GIB, 190, GIB,
    pressure_bytes=115 * GIB, pressure_gap=timedelta(minutes=30),
)
OMLX, OMLX_CHILD = 900, 901
WORKTREES = "/Users/anis/Projects/jarbird/.worktrees/"


def agent_trees(count):
    """The oMLX server and its child (the largest processes, inside a declared root) and `count` agent trees."""
    members = [proc(OMLX, 1, 501, W1, 150, "omlx serve"), proc(OMLX_CHILD, OMLX, 501, W1, 20, "omlx worker")]
    for number in range(count):
        members.append(proc(300 + number, 1, 501, f"{WORKTREES}t{number}", 3 + number % 4, "node vitest run"))
    return table_of(*members)


class SampleIo(FakeIo):
    """Answers each reading from one recorded sample; oMLX is the job's pid."""

    def __init__(self, table):
        super().__init__([0], table)
        self.sample = None

    def set(self, sample):
        self.sample = sample
        self.readings = [sample[1] / GIB]

    def now(self):
        return datetime.fromisoformat(self.sample[0])

    def omlx_pid(self):
        return OMLX

    def io(self):
        return dataclasses.replace(super().io(), compressor=lambda: self.sample[2], census=lambda: self.sample[3])


def replay(window, trees, signal=None):
    fake = SampleIo(agent_trees(trees))
    if signal is not None:
        fake.signal = signal
    io, record, kills = fake.io(), {}, []
    for sample in window["samples"]:
        fake.set(sample)
        # A daemon restart between samples: the loop is rebuilt from what the record kept.
        enforce_once(LIMITS, OWNERS, io, restore_loop(json.loads(json.dumps(record))), record, lambda line: None)
        kills += [entry for entry in record.get("recent", []) if entry["seq"] > len(kills)]
    fake.record = record
    return fake, kills


class PressureReplayTest(unittest.TestCase):
    def test_the_recorded_kill_windows_end_one_agent_tree_each_and_never_omlx(self):
        windows = {window["name"]: window for window in WINDOWS}
        first_pressure = {"2026-12-01": "10:50:26", "2026-12-02": "13:30:16"}
        for name, over in first_pressure.items():
            with self.subTest(name):
                fake, kills = replay(windows[name], 3)
                self.assertEqual([entry["reason"] for entry in kills], ["pressure"])
                (entry,) = kills
                self.assertEqual(entry["at"][11:19], over)
                self.assertLess(datetime.fromisoformat(entry["at"]), datetime.fromisoformat(windows[name]["kill_at"]))
                self.assertEqual(fake.record["pressure_line_bytes"], 115 * GIB)
                self.assertEqual(entry["root_pid"], 302)  # the largest of the three trees goes first
                row = next(sample for sample in windows[name]["samples"] if sample[0][11:19] == over)
                self.assertEqual(entry["pressure_bytes"], row[2] + row[3])
                self.assertEqual({sent for _, sent in fake.signals} & {OMLX, OMLX_CHILD}, set())
        with self.subTest("2026-11-29"):
            stretch = windows["2026-11-29"]
            fake, kills = replay(stretch, 10)
            before = [e for e in kills if datetime.fromisoformat(e["at"]) < datetime.fromisoformat(stretch["kill_at"])]
            self.assertEqual({e["reason"] for e in kills}, {"pressure"})
            self.assertEqual(len(before), len(kills))
            self.assertGreaterEqual(len(kills), 2)
            self.assertLessEqual(len(kills), 8)
            times = [datetime.fromisoformat(e["at"]) for e in kills]
            self.assertTrue(all(b - a >= timedelta(minutes=30) for a, b in zip(times, times[1:])))
            self.assertEqual({sent for _, sent in fake.signals} & {OMLX, OMLX_CHILD}, set())


def sample(at, compressor_gib, unowned_gib):
    return [at, 30 * GIB, int(compressor_gib * GIB), int(unowned_gib * GIB)]


class PressureEdgesTest(unittest.TestCase):
    def test_a_negative_unowned_figure_lowers_the_pressure_it_is_added_to(self):
        # 116 GiB compressed and -2 GiB unowned sum to 114 GiB, under the 115 GiB line.
        window = {"samples": [sample("2026-12-01T10:00:00+00:00", 116, -2)]}
        fake, kills = replay(window, 3)
        self.assertEqual(kills, [])
        self.assertEqual(fake.signals, [])
        over = {"samples": [sample("2026-12-01T10:00:00+00:00", 116, 0)]}
        self.assertEqual([entry["reason"] for entry in replay(over, 3)[1]], ["pressure"])

    def test_a_tree_whose_every_footprint_read_failed_is_no_small_tree_that_holds_a_later_class(self):
        verify = "python3 -I -m agent_tools.delivery.verify_slot run --wait-limit 600 -- just test"
        table = dict(agent_trees(0))
        table[300] = dataclasses.replace(proc(300, 1, 501, f"{WORKTREES}u", 0, "node vitest run"), footprint=None)
        table[310] = proc(310, 1, 501, f"{WORKTREES}v", 5, verify)
        fake = SampleIo(table)
        fake.holders = lambda: {310}
        fake.io = lambda: dataclasses.replace(SampleIo.io(fake), holders=fake.holders)
        fake.set(sample("2026-12-01T10:00:00+00:00", 120, 0))
        record = {}
        enforce_once(LIMITS, OWNERS, fake.io(), restore_loop({}), record, lambda line: None)
        # The unread agent run is a candidate and goes first; read as 0 bytes it would be skipped and block 310.
        self.assertEqual([(e["reason"], e["root_pid"]) for e in record["recent"]], [("pressure", 300)])

    def test_a_tree_gone_before_its_signal_does_not_start_the_gap(self):
        tried = []

        def gone(pid, sig):
            tried.append(pid)
            raise ProcessLookupError(pid)

        window = {"samples": [sample("2026-12-01T10:00:00+00:00", 120, 0), sample("2026-12-01T10:01:00+00:00", 120, 0)]}
        fake, kills = replay(window, 3, signal=gone)
        self.assertNotIn("pressure_last_kill_at", fake.record)
        self.assertIsNone(restore_loop(fake.record).pressure_last_kill_at)
        # The next sample is not held back, and a tree that was already gone is no kill for the alert to report.
        self.assertEqual(kills, [])
        self.assertEqual(fake.record["kills"], 0)
        self.assertEqual((len(set(tried)), len(tried)), (1, 4))  # one tree, a TERM and a KILL at each sample

    def test_a_daemon_stopped_during_the_grace_period_leaves_the_gap_to_its_replacement(self):
        class Stopped(Exception):
            pass

        fake = SampleIo(agent_trees(3))
        kept = []

        def stop(pid, sig):
            raise Stopped

        fake.signal = stop
        io, record = fake.io(), {}
        fake.set(sample("2026-12-01T10:00:00+00:00", 120, 0))
        with self.assertRaises(Stopped):
            enforce_once(
                LIMITS, OWNERS, io, restore_loop({}), record, lambda line: None,
                lambda document: kept.append(json.loads(json.dumps(document))),
            )
        # The record written before the signal is all the replacement reads.
        replacement = restore_loop(kept[-1])
        self.assertEqual(replacement.pressure_last_kill_at, datetime.fromisoformat("2026-12-01T10:00:00+00:00"))
        survivor = SampleIo(agent_trees(3))
        survivor.set(sample("2026-12-01T10:01:00+00:00", 120, 0))
        enforce_once(LIMITS, OWNERS, survivor.io(), replacement, dict(kept[-1]), lambda line: None)
        self.assertEqual(survivor.signals, [])

    def test_the_gap_holds_to_the_fraction_of_a_second_across_a_restart(self):
        # Killed at :00.900, so 30:00.000 later is :30:00.900; a sample at :30:00.200 is 29:59.3 in.
        early = {"samples": [sample("2026-12-01T10:00:00.900000+00:00", 120, 0), sample("2026-12-01T10:30:00.200000+00:00", 120, 0)]}
        self.assertEqual(len(replay(early, 3)[1]), 1)
        due = {"samples": [sample("2026-12-01T10:00:00.900000+00:00", 120, 0), sample("2026-12-01T10:30:00.900000+00:00", 120, 0)]}
        self.assertEqual(len(replay(due, 3)[1]), 2)

    def test_a_runaway_whose_every_member_left_before_the_signal_does_not_hold_pressure_relief_back(self):
        runaway = [
            proc(10_000 + i, 10_000 + i - 1 if i else 1, 501, "/private/tmp/claude-501/scratch", 0.001, "node fork.js")
            for i in range(1001)
        ]
        fake = SampleIo({**agent_trees(3), **table_of(*runaway)})
        real = fake.signal

        def signal(pid, sig):
            if pid >= 10_000:
                raise ProcessLookupError(pid)  # the runaway's members have all left
            real(pid, sig)

        fake.signal = signal
        fake.set(sample("2026-12-01T10:00:00+00:00", 116, 0))
        record = {}
        enforce_once(LIMITS, OWNERS, fake.io(), restore_loop({}), record, lambda line: None)
        self.assertEqual([entry["reason"] for entry in record["recent"]], ["pressure"])
        self.assertEqual(record.get("runaway_kills", 0), 0)


if __name__ == "__main__":
    unittest.main()
