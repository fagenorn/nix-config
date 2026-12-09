"""The eleven-m5 python start-up counts: the `starts` poller and the sampler that folds its record.

Drives `omlx_cpu_watch.Poller` over stubbed process tables and parent command lines, then runs
`omlx-memory-watch sample --starts-record` as a child over the records the poller wrote, against a
scratch state directory: what a minute counts, what a restarted poller counts, what the sampler folds
and what a stale record changes.
Run: just agent-workflow-tests
"""

import contextlib
import copy
import io
import json
import os
import stat
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from datetime import datetime, timedelta, timezone

from agent_tools.hosts import omlx_cpu_watch, omlx_memory_watch
from tests.test_omlx_memory_watch import WatchCase

TIER = "fast"

UTC = timezone.utc
FIRST_POLLER = datetime(2026, 11, 24, 12, 0, 30, tzinfo=UTC)
SECOND_POLLER = datetime(2026, 11, 24, 12, 2, 30, tzinfo=UTC)
MAKE = "make"
NODE = "node"
COMMANDS = {50: "/usr/bin/make", 51: "/usr/local/bin/node"}


def at(minute, second):
    return datetime(2026, 11, 24, 12, minute, 0, tzinfo=UTC) + timedelta(seconds=second)


def python(pid, started, parent, comm="python3.12"):
    return omlx_cpu_watch.Process(pid=pid, started=started.timestamp(), ppid=parent, comm=comm)


def minute(number):
    return at(number, 0).isoformat()


class PythonStartsTest(WatchCase):
    def setUp(self):
        super().setUp()
        self.settings_on({"enabled": False})
        self.record = self.d / "starts.json"

    def poller(self, started):
        return omlx_cpu_watch.Poller(
            started, 250, lambda: self.table, lambda pid: COMMANDS.get(pid))

    def write(self, poller, when):
        self.record.write_text(json.dumps(poller.record(when)))

    def starts(self, now):
        self.assertEqual(self.sample("--starts-record", str(self.record), now=now).returncode, 0)
        return json.loads((self.state_dir / "samples" / f"{now[:10]}.jsonl").read_text().splitlines()[-1])

    def test_new_python_processes_are_counted_once_per_minute_by_parent_and_a_restarted_poller_or_stale_record_makes_no_false_peak(self):
        shell = omlx_cpu_watch.Process(pid=50, started=at(0, -600).timestamp(), ppid=1, comm="make")
        old = python(100, at(0, 10), 50)  # alive before the poller started
        # First poller, started at 12:00:30.
        first = self.poller(FIRST_POLLER)
        self.table = [shell, old, python(101, at(0, 30.1), 50),
                      omlx_cpu_watch.Process(pid=200, started=at(0, 30.2).timestamp(), ppid=50, comm="node")]
        first.poll(at(0, 30.25))
        # The same pid again counts nothing; a python of another parent counts under that parent.
        self.table += [python(102, at(0, 30.4), 51)]
        first.poll(at(0, 30.5))
        first.poll(at(0, 30.75))
        # Pid 101 exits and the pid is reused with a new start time: a new process.
        self.table = [shell, old, python(102, at(0, 30.4), 51), python(101, at(0, 44.9), 50)]
        self.assertFalse(first.poll(at(0, 45)))
        # Crossing the minute finishes 12:00, which holds the poller's own start: partial.
        self.assertTrue(first.poll(at(1, 0.25)))
        self.table += [python(104, at(1, 29.9), 50)]
        first.poll(at(1, 30))
        self.assertTrue(first.poll(at(2, 0.5)))
        self.write(first, at(2, 0.5))
        record = json.loads(self.record.read_text())
        self.assertEqual(record, {
            "at": at(2, 0.5).isoformat(), "poll_ms": 250, "poller_started_at": FIRST_POLLER.isoformat(),
            "minutes": [
                {"minute": minute(0), "partial": True, "by_parent": {MAKE: 2, NODE: 1}},
                {"minute": minute(1), "partial": False, "by_parent": {MAKE: 1}},
            ]})

        # The sampler folds each finished minute once.
        line = self.starts("2026-11-24T12:02:10+00:00")
        self.assertEqual((line["python_starts"], line["python_starts_by_parent"]), (4, {MAKE: 3, NODE: 1}))
        self.assertEqual(self.read_state()["starts_minute_seen"], minute(1))
        again = self.starts("2026-11-24T12:02:20+00:00")
        self.assertEqual((again["python_starts"], again["python_starts_by_parent"]), (0, {}))
        self.assertEqual(self.read_state()["starts_minutes_covered"], 1)

        # A second poller over the same live table (five pythons now) counts none of them; a python
        # started after it counts one.
        second = self.poller(SECOND_POLLER)
        self.assertFalse(second.poll(at(2, 30.25)))
        self.assertTrue(second.poll(at(3, 0.25)))
        self.table += [python(105, at(3, 20), 50)]
        second.poll(at(3, 20.25))
        self.assertTrue(second.poll(at(4, 0.25)))
        self.write(second, at(4, 0.25))
        self.assertEqual(
            [(entry["minute"], entry["partial"], entry["by_parent"]) for entry in json.loads(self.record.read_text())["minutes"]],
            [(minute(2), True, {}), (minute(3), False, {MAKE: 1})])
        restarted = self.starts("2026-11-24T12:04:10+00:00")
        self.assertEqual((restarted["python_starts"], restarted["python_starts_by_parent"]), (1, {MAKE: 1}))

        # A burst in 12:04 is in a record 170 s old when sampled: stale, so null figures and no fold.
        self.table += [python(110 + number, at(4, 10 + number), 50) for number in range(6)]
        second.poll(at(4, 30))
        self.assertTrue(second.poll(at(5, 0.25)))
        self.write(second, at(5, 0.25))
        stale = self.starts("2026-11-24T12:07:50+00:00")
        self.assertEqual((stale["python_starts"], stale["python_starts_by_parent"]), (None, None))
        self.assertEqual(self.read_state()["starts_stale_samples"], 1)
        self.assertEqual(self.read_state()["starts_minute_seen"], minute(3))
        # A record that is not JSON is stale too.
        self.record.write_text("not json")
        self.assertIsNone(self.starts("2026-11-24T12:08:00+00:00")["python_starts"])
        self.assertEqual(self.read_state()["starts_stale_samples"], 2)

        # The next day's first sample finishes the day: its peak minute and the parents of that minute.
        self.starts("2026-11-25T00:01:00+00:00")
        [day] = [json.loads(text) for text in self.peaks_file.read_text().splitlines()]
        self.assertEqual(
            {key: day[key] for key in ("peak_python_starts", "peak_python_starts_minute", "top_start_parents",
                                       "starts_minutes_covered", "starts_stale_samples")},
            {"peak_python_starts": 3, "peak_python_starts_minute": minute(0),
             "top_start_parents": [{"parent": MAKE, "count": 2}, {"parent": NODE, "count": 1}],
             "starts_minutes_covered": 2, "starts_stale_samples": 2})
        # The new day starts its own figures and keeps the newest minute folded.
        saved = self.read_state()
        self.assertEqual(
            (saved["starts_minute_seen"], saved["starts_minutes_covered"], saved["starts_stale_samples"]),
            (minute(3), 0, 1))

    def test_the_minutes_that_finished_before_midnight_fold_into_the_finished_day_not_the_new_one(self):
        # The sample after midnight reads a record whose 23:59 minute finished at 00:00: that minute is the
        # old day's peak, and the new day starts with no peak and no start at all.
        def write(now, minutes):
            self.record.write_text(json.dumps({
                "at": now, "poll_ms": 250, "poller_started_at": "2026-11-24T00:00:00+00:00",
                "minutes": [{"minute": when, "partial": False, "by_parent": {MAKE: count}} for when, count in minutes]}))
        write("2026-11-24T23:59:30+00:00", [("2026-11-24T23:58:00+00:00", 1)])
        self.starts("2026-11-24T23:59:30+00:00")
        write("2026-11-25T00:00:10+00:00", [("2026-11-24T23:58:00+00:00", 1), ("2026-11-24T23:59:00+00:00", 7)])
        line = self.starts("2026-11-25T00:00:10+00:00")
        self.assertEqual((line["python_starts"], line["python_starts_by_parent"]), (7, {MAKE: 7}))
        [day] = [json.loads(text) for text in self.peaks_file.read_text().splitlines()]
        self.assertEqual(
            (day["peak_python_starts"], day["peak_python_starts_minute"], day["starts_minutes_covered"]),
            (7, "2026-11-24T23:59:00+00:00", 2))
        saved = self.read_state()
        self.assertEqual((saved["starts_peak"], saved["starts_minutes_covered"]), (None, 0))
        self.assertEqual(saved["starts_minute_seen"], "2026-11-24T23:59:00+00:00")

    def test_a_minute_from_before_midnight_that_arrives_after_the_rollover_is_in_neither_peak_nor_coverage_of_the_new_day(self):
        # The first sample after midnight ran before the poller published 23:59: the next one reads it late.
        def write(now, minutes):
            self.record.write_text(json.dumps({
                "at": now, "poll_ms": 250, "poller_started_at": "2026-11-24T00:00:00+00:00",
                "minutes": [{"minute": when, "partial": False, "by_parent": {MAKE: count}} for when, count in minutes]}))
        write("2026-11-24T23:59:30+00:00", [("2026-11-24T23:58:00+00:00", 1)])
        self.starts("2026-11-24T23:59:30+00:00")
        write("2026-11-25T00:00:05+00:00", [("2026-11-24T23:58:00+00:00", 1)])
        self.starts("2026-11-25T00:00:05+00:00")
        write("2026-11-25T00:01:10+00:00", [
            ("2026-11-24T23:58:00+00:00", 1), ("2026-11-24T23:59:00+00:00", 40), ("2026-11-25T00:00:00+00:00", 2)])
        self.starts("2026-11-25T00:01:10+00:00")
        saved = self.read_state()
        self.assertEqual((saved["starts_peak"]["count"], saved["starts_peak"]["minute"]), (2, "2026-11-25T00:00:00+00:00"))
        self.assertEqual(saved["starts_minutes_covered"], 1)
        self.assertEqual(saved["starts_minute_seen"], "2026-11-25T00:00:00+00:00")

    def test_a_minute_of_a_day_after_the_one_being_summarized_is_in_none_of_its_figures(self):
        # Sampling stopped on the 24th and resumed just after midnight on the 26th: the 25th's 23:59 is the
        # sample's figure, but neither the peak nor the coverage of the 24th, whose line is written first.
        def write(now, minutes):
            self.record.write_text(json.dumps({
                "at": now, "poll_ms": 250, "poller_started_at": "2026-11-24T00:00:00+00:00",
                "minutes": [{"minute": when, "partial": False, "by_parent": {MAKE: count}} for when, count in minutes]}))
        write("2026-11-24T23:59:30+00:00", [])
        self.starts("2026-11-24T23:59:30+00:00")
        write("2026-11-26T00:00:10+00:00", [("2026-11-25T23:59:00+00:00", 7)])
        line = self.starts("2026-11-26T00:00:10+00:00")
        self.assertEqual((line["python_starts"], line["python_starts_by_parent"]), (7, {MAKE: 7}))
        [day] = [json.loads(text) for text in self.peaks_file.read_text().splitlines()]
        self.assertEqual(
            (day["day"], day["peak_python_starts"], day["peak_python_starts_minute"], day["starts_minutes_covered"]),
            ("2026-11-24", None, None, 0))


class PollerTest(unittest.TestCase):
    def poller(self, executables=None, started=FIRST_POLLER):
        return omlx_cpu_watch.Poller(started, 250, lambda: self.table, lambda pid: (executables or COMMANDS).get(pid))

    def test_a_parent_label_is_the_executable_name_alone_so_no_argument_reaches_the_record(self):
        # `sh -c 'python job.py --token VALUE; wait'` is one script argument: it must not be published.
        poller = self.poller({50: "/bin/sh", 51: "/usr/local/bin/tool", 52: ""})
        shell = omlx_cpu_watch.Process(pid=50, started=at(0, -600).timestamp(), ppid=1, comm="sh")
        self.table = [shell, python(101, at(0, 40), 50), python(102, at(0, 41), 51), python(103, at(0, 42), 52)]
        poller.poll(at(0, 45))
        poller.poll(at(1, 1))
        [entry] = poller.record(at(1, 1))["minutes"]
        self.assertEqual(entry["by_parent"], {"sh": 1, "tool": 1, "(exited)": 1})
        self.assertNotIn("VALUE", json.dumps(poller.record(at(1, 1))))

    def test_the_record_is_written_for_its_owner_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "starts.json"
            owner = Path(directory).owner()
            omlx_cpu_watch.write_private(path, {"minutes": []}, owner)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.owner(), owner)
            self.assertEqual(json.loads(path.read_text()), {"minutes": []})
            self.assertEqual([item.name for item in Path(directory).iterdir()], ["starts.json"])

    def test_an_empty_argv0_never_lets_a_later_argument_name_the_parent(self):
        # A process started with an empty argv[0] and `--token=VALUE` after it: the label is the executable path's.
        raw = {
            50: struct.pack("=i", 3) + b"/usr/bin/tool\0\0\0\0" + b"\0--token=VALUE\0x\0" + b"HOME=/root\0",
            51: struct.pack("=i", 2) + b"/usr/bin/other\0\0" + b"other\0--password=SECRET\0" + b"PATH=/bin\0",
            52: b"\0\0"}
        poller = self.poller({pid: omlx_cpu_watch.parse_executable(buffer) for pid, buffer in raw.items()})
        shell = omlx_cpu_watch.Process(pid=50, started=at(0, -600).timestamp(), ppid=1, comm="tool")
        self.table = [shell, python(101, at(0, 40), 50), python(102, at(0, 41), 51), python(103, at(0, 42), 52)]
        poller.poll(at(0, 45))
        poller.poll(at(1, 1))
        [entry] = poller.record(at(1, 1))["minutes"]
        self.assertEqual(entry["by_parent"], {"tool": 1, "other": 1, "(exited)": 1})
        self.assertNotIn("VALUE", json.dumps(poller.record(at(1, 1))))
        self.assertNotIn("SECRET", json.dumps(poller.record(at(1, 1))))
        self.assertIsNone(omlx_cpu_watch.parse_executable(b"\x01"))

    def test_a_restarted_poller_keeps_the_minutes_the_record_already_holds(self):
        # The daemon's first record after a restart holds the finished minutes of the one before it.
        before = {"at": at(2, 1).isoformat(), "poll_ms": 250, "poller_started_at": FIRST_POLLER.isoformat(), "minutes": [
            {"minute": minute(0), "partial": True, "by_parent": {MAKE: 2}},
            {"minute": minute(1), "partial": False, "by_parent": {NODE: 1}},
            {"minute": "not a time", "partial": False, "by_parent": {}},
            {"minute": minute(2), "partial": False, "by_parent": {MAKE: 5}}]}
        written = []

        class Stop(Exception):
            pass

        args = mock.Mock(poll_ms=250, record="starts.json")
        with mock.patch.object(omlx_cpu_watch.time, "sleep", side_effect=Stop), \
                mock.patch.object(omlx_cpu_watch, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 24, 12, 2, 30, tzinfo=UTC)
            with self.assertRaises(Stop):
                omlx_cpu_watch.run_starts(
                    args, lambda path, document: written.append(document), lambda: [], lambda pid: None, lambda path: before)
        [record] = written
        # The minute the new poller started in (12:02) and anything later are not taken over; the garbage entry is dropped.
        self.assertEqual([entry["minute"] for entry in record["minutes"]], [minute(0), minute(1)])

    def test_a_failed_write_is_retried_on_the_next_poll_even_after_an_earlier_write_succeeded(self):
        written = []

        class Stop(Exception):
            pass

        def write(path, document):
            if len(written) == 1 and not failed:
                failed.append(True)
                raise OSError("disk full")
            written.append(document)

        failed = []
        args = mock.Mock(poll_ms=250, record="starts.json")
        clock_times = [datetime(2026, 11, 24, 12, 2, 30, tzinfo=UTC), at(2, 30.25), at(3, 0.25), at(3, 0.5)]
        with mock.patch.object(omlx_cpu_watch.time, "sleep", side_effect=[None, None, Stop]), \
                mock.patch.object(omlx_cpu_watch, "datetime", wraps=datetime) as clock, \
                contextlib.redirect_stderr(io.StringIO()):
            clock.now.side_effect = clock_times
            with self.assertRaises(Stop):
                omlx_cpu_watch.run_starts(args, write, lambda: [], lambda pid: None, lambda path: None)
        # The first poll wrote; the 12:03 boundary's write failed; the next poll wrote the finished 12:02 again.
        self.assertEqual(
            [datetime.fromisoformat(entry["minute"]) for entry in written[-1]["minutes"]], [at(2, 0)])
        self.assertEqual(len(written), 2)

    def test_a_nix_wrapped_python_is_counted_like_any_other(self):
        poller = self.poller()
        self.table = [python(101, at(0, 40), 50, comm=".python3.13-wrap"), python(102, at(0, 41), 50, comm=".sh")]
        poller.poll(at(0, 45))
        poller.poll(at(1, 1))
        [entry] = poller.record(at(1, 1))["minutes"]
        self.assertEqual(entry["by_parent"], {MAKE: 1})

    def test_a_poll_gap_keeps_each_survivor_in_the_minute_it_started_in_and_marks_those_minutes_partial(self):
        poller = self.poller()
        self.table = []
        poller.poll(at(0, 40))
        # Nothing polls until 12:03:20; two pythons born in the skipped minutes are still alive.
        self.table = [python(101, at(1, 10), 50), python(102, at(2, 10), 50), python(103, at(3, 5), 50)]
        self.assertTrue(poller.poll(at(3, 20)))
        self.assertTrue(poller.poll(at(4, 1)))
        self.assertEqual(
            [(entry["minute"], entry["partial"], entry["by_parent"]) for entry in poller.record(at(4, 1))["minutes"]],
            [(minute(0), True, {}), (minute(1), True, {MAKE: 1}), (minute(2), True, {MAKE: 1}),
             (minute(3), True, {MAKE: 1})])

    def test_a_multi_minute_gap_marks_the_minute_before_it_and_the_minute_after_it_partial(self):
        poller = self.poller()
        self.table = []
        poller.poll(at(0, 40))
        poller.poll(at(1, 5))
        # No poll between 12:01:05 and 12:04:20: the rest of 12:01 and the start of 12:04 were never watched.
        poller.poll(at(4, 20))
        poller.poll(at(5, 1))
        poller.poll(at(6, 1))
        self.assertEqual(
            [(entry["minute"], entry["partial"]) for entry in poller.record(at(6, 1))["minutes"]],
            [(minute(0), True), (minute(1), True), (minute(4), True), (minute(5), False)])

    def test_a_gap_of_more_than_a_minute_between_polls_marks_both_minutes_partial_even_across_one_boundary(self):
        poller = self.poller()
        self.table = []
        poller.poll(at(0, 40))
        poller.poll(at(1, 5))
        # 70 s without a poll, from 12:01:05 to 12:02:15: only one minute boundary lies between them.
        poller.poll(at(2, 15))
        poller.poll(at(3, 1))
        poller.poll(at(4, 1))
        self.assertEqual(
            [(entry["minute"], entry["partial"]) for entry in poller.record(at(4, 1))["minutes"]],
            [(minute(0), True), (minute(1), True), (minute(2), True), (minute(3), False)])

    def test_a_first_poll_that_comes_after_a_minute_boundary_keeps_each_survivor_in_its_birth_minute(self):
        poller = self.poller()  # started at 12:00:30
        self.table = [python(101, at(0, 40), 50), python(102, at(1, 10), 50)]
        self.assertTrue(poller.poll(at(1, 20)))
        poller.poll(at(2, 1))
        self.assertEqual(
            [(entry["minute"], entry["partial"], entry["by_parent"]) for entry in poller.record(at(2, 1))["minutes"]],
            [(minute(0), True, {MAKE: 1}), (minute(1), False, {MAKE: 1})])

    def test_a_process_born_before_a_minute_boundary_and_first_seen_after_it_counts_in_the_minute_it_started_in(self):
        poller = self.poller()
        self.table = []
        poller.poll(at(0, 59.9))
        self.table = [python(101, at(0, 59.95), 50), python(102, at(1, 0.05), 50)]
        self.assertTrue(poller.poll(at(1, 0.1)))
        poller.poll(at(2, 0.1))
        self.assertEqual(
            [(entry["minute"], entry["by_parent"]) for entry in poller.record(at(2, 0.1))["minutes"]],
            [(minute(0), {MAKE: 1}), (minute(1), {MAKE: 1})])

    def test_a_record_minute_without_a_timezone_is_skipped_and_does_not_stop_the_fold(self):
        state = {**copy.deepcopy(omlx_cpu_watch.DEFAULTS), "day": "2026-11-24"}
        now = at(3, 10)
        found = {"at": now.isoformat(), "minutes": [
            {"minute": "2026-11-24T12:01:00", "partial": False, "by_parent": {MAKE: 9}},
            {"minute": minute(2), "partial": False, "by_parent": {MAKE: 2}}]}
        figures = omlx_cpu_watch.fold_starts(state, found, True, now)
        self.assertEqual(figures, {"python_starts": 2, "python_starts_by_parent": {MAKE: 2}})
        self.assertEqual(state["starts_minute_seen"], minute(2))

    def test_a_minute_that_had_not_finished_when_the_record_was_published_is_not_folded_and_moves_no_cursor(self):
        state = {**copy.deepcopy(omlx_cpu_watch.DEFAULTS), "day": "2026-11-24"}
        now = at(3, 10)
        found = {"at": now.isoformat(), "minutes": [
            {"minute": minute(2), "partial": False, "by_parent": {MAKE: 2}},
            {"minute": minute(30), "partial": False, "by_parent": {MAKE: 9}}]}
        figures = omlx_cpu_watch.fold_starts(state, found, True, now)
        self.assertEqual(figures, {"python_starts": 2, "python_starts_by_parent": {MAKE: 2}})
        self.assertEqual(state["starts_minute_seen"], minute(2))
        later = at(5, 10)
        found = {"at": later.isoformat(), "minutes": [
            {"minute": minute(2), "partial": False, "by_parent": {MAKE: 2}},
            {"minute": minute(4), "partial": False, "by_parent": {NODE: 1}}]}
        figures = omlx_cpu_watch.fold_starts(state, found, True, later)
        self.assertEqual(figures, {"python_starts": 1, "python_starts_by_parent": {NODE: 1}})
        self.assertEqual(state["starts_minute_seen"], minute(4))

    def test_a_day_of_fully_observed_quiet_minutes_keeps_a_peak_of_zero_and_a_partial_quiet_minute_does_not(self):
        now = at(4, 10)
        state = {**copy.deepcopy(omlx_cpu_watch.DEFAULTS), "day": "2026-11-24"}
        found = {"at": now.isoformat(), "minutes": [{"minute": minute(1), "partial": True, "by_parent": {}}]}
        omlx_cpu_watch.fold_starts(state, found, True, now)
        self.assertIsNone(state["starts_peak"])
        found["minutes"] += [{"minute": minute(2), "partial": False, "by_parent": {}}]
        omlx_cpu_watch.fold_starts(state, found, True, now)
        self.assertEqual(state["starts_peak"], {"count": 0, "minute": minute(2), "by_parent": {}})
        self.assertEqual(omlx_cpu_watch.starts_figures(state)["peak_python_starts"], 0)
        found["minutes"] += [{"minute": minute(3), "partial": False, "by_parent": {MAKE: 2}}]
        omlx_cpu_watch.fold_starts(state, found, True, now)
        self.assertEqual(state["starts_peak"]["count"], 2)

    def test_poll_ms_must_be_above_zero(self):
        for text in ("0", "-5"):
            with self.subTest(text=text), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    omlx_memory_watch.build_parser().parse_args(["starts", "--owner", "me", "--poll-ms", text])
                self.assertEqual(raised.exception.code, 2)
        self.assertEqual(omlx_memory_watch.build_parser().parse_args(["starts", "--owner", "me", "--poll-ms", "250"]).poll_ms, 250)


if __name__ == "__main__":
    sys.exit(unittest.main())
