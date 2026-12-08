"""The eleven-m5 python start-up counts: the `starts` poller and the sampler that folds its record.

Drives `omlx_cpu_watch.Poller` over stubbed process tables and parent command lines, then runs
`omlx-memory-watch sample --starts-record` as a child over the records the poller wrote, against a
scratch state directory: what a minute counts, what a restarted poller counts, what the sampler folds
and what a stale record changes.
Run: just agent-workflow-tests
"""

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.hosts import omlx_cpu_watch
from tests.test_omlx_memory_watch import WatchCase

TIER = "fast"

UTC = timezone.utc
FIRST_POLLER = datetime(2026, 11, 24, 12, 0, 30, tzinfo=UTC)
SECOND_POLLER = datetime(2026, 11, 24, 12, 2, 30, tzinfo=UTC)
MAKE = "make -C /repo"
NODE = "node run.js --token=<redacted>"
COMMANDS = {50: "make -C /repo build all", 51: "node run.js --token=s3cret now"}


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


if __name__ == "__main__":
    sys.exit(unittest.main())
