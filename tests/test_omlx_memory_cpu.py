"""The eleven-m5 watcher's CPU figures: the user/system/idle split and the ten busiest processes.

Runs `agent_tools.hosts.omlx_memory_watch.sample` in this process over stubbed cumulative tick readings
(its injectable ticks reader) and a fake `ps` named by `--cpu-ps`, against a scratch state directory: what
each sample line holds, what a first sample, a reboot and a failed read give, and what the finished day's
line keeps.
Run: just agent-workflow-tests
"""

import contextlib
import io
import json
import sys
import unittest

from agent_tools.hosts import omlx_memory_watch
from tests.test_omlx_memory_watch import WatchCase

TIER = "fast"

DAY = "2026-11-24"


def ticks(user, system, idle, nice=0):
    return {"user": user, "system": system, "idle": idle, "nice": nice}


def listing(rows):
    return "".join(f"{pid:>6} {pct:>6} {comm}\n" for pid, pct, comm in rows)


FIRST = [
    (310, 1.0, "/sbin/launchd"),
    (302, 80.25, "/usr/libexec/configd"),
    (300, 250.5, "/System/Library/CoreServices/mds"),
    (303, 60.0, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    (311, 0.0, "/bin/sleep"),
    (304, 40.0, "(Runner.Worker)"),
    (301, 120.0, "/usr/libexec/audiomxd"),
    (305, 30.0, "/usr/bin/python3"),
    (306, 20.0, "/usr/bin/git"),
    (307, 10.0, "/bin/zsh"),
    (309, 3.0, "/usr/libexec/logd"),
    (308, 5.5, "/usr/sbin/syslogd"),
]
SECOND = [(300, 180.0, "/System/Library/CoreServices/mds"), (312, 400.0, "/usr/local/bin/node"),
          (301, 120.0, "/usr/libexec/audiomxd")]
FOURTH = [(313, 1.0, "/bin/ls")]


class CpuWatchTest(WatchCase):
    def setUp(self):
        super().setUp()
        self.settings_on({"enabled": False})
        self.cpu_listing(listing([]))

    def cpu_listing(self, text):
        (self.d / "cpu-ps.out").write_text(text)
        self.fake("cpu-ps", f'cat "{self.d}/cpu-ps.out"\n')

    def run_sample(self, now, read_ticks):
        args = omlx_memory_watch.build_parser().parse_args([
            "sample", "--state-dir", str(self.state_dir), "--floor-gib", "16", "--others-budget-gib", "46",
            "--unowned-alert-gib", "5", "--verify-alert-gib", "2.5", "--omlx-jetsam-priority", "100",
            "--host", "eleven-m5", "--vm-stat", str(self.d / "vm_stat"), "--sysctl", str(self.d / "sysctl"),
            "--launchctl", str(self.d / "launchctl"), "--ps", str(self.d / "ps"),
            "--cpu-ps", str(self.d / "cpu-ps"), "--footprint", str(self.d / "footprint"),
            "--health-url", (self.d / "health.json").as_uri(), "--alert-settings", str(self.settings),
            "--alert-log", str(self.alert_log), "--telegram-api", self.bot.api,
            "--floor-record", str(self.d / "floor.json"), "--census-record", str(self.d / "census.json"),
            "--fseventsd-record", str(self.d / "fseventsd.json"), "--hdiutil", str(self.d / "hdiutil"),
            "--slot-history", str(self.d / "history.jsonl"), "--colima-pid-file", str(self.d / "vz.pid"),
            "--now", now,
        ])
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = omlx_memory_watch.sample(args, read_ticks=read_ticks)
        self.assertEqual(code, 0, stderr.getvalue())
        day = now[:10]
        return json.loads((self.state_dir / "samples" / f"{day}.jsonl").read_text().splitlines()[-1])

    def take(self, now, counts, rows):
        self.cpu_listing(listing(rows))
        return self.run_sample(now, lambda: counts)

    def shares(self, line):
        return (line["user_pct"], line["system_pct"], line["idle_pct"])

    def test_each_sample_records_the_cpu_split_and_top_ten_and_the_day_line_keeps_each_peak_with_its_time(self):
        # A first sample has no earlier ticks to compare with.
        first = self.take(f"{DAY}T12:00:00", ticks(1000, 500, 8500), FIRST)
        self.assertEqual(self.shares(first), (None, None, None))
        self.assertEqual(first["top_cpu"], [
            {"name": "mds", "pid": 300, "pct": 250.5}, {"name": "audiomxd", "pid": 301, "pct": 120.0},
            {"name": "configd", "pid": 302, "pct": 80.25}, {"name": "Google Chrome", "pid": 303, "pct": 60.0},
            {"name": "(Runner.Worker)", "pid": 304, "pct": 40.0}, {"name": "python3", "pid": 305, "pct": 30.0},
            {"name": "git", "pid": 306, "pct": 20.0}, {"name": "zsh", "pid": 307, "pct": 10.0},
            {"name": "syslogd", "pid": 308, "pct": 5.5}, {"name": "logd", "pid": 309, "pct": 3.0},
        ])
        self.assertEqual(self.read_state()["cpu_ticks_seen"], ticks(1000, 500, 8500))
        # 1000 ticks passed: 300 user, 100 system, 600 idle.
        second = self.take(f"{DAY}T12:01:00", ticks(1300, 600, 9100), SECOND)
        self.assertEqual(self.shares(second), (30.0, 10.0, 60.0))
        self.assertEqual([entry["pid"] for entry in second["top_cpu"]], [312, 300, 301])
        # Lower counts than the last reading (a reboot): no shares, the reading is replaced, and a failed
        # `ps` leaves the top list null without failing the sample.
        self.fake("cpu-ps", "exit 1\n")
        third = self.run_sample(f"{DAY}T12:02:00", lambda: ticks(10, 5, 100))
        self.assertEqual((self.shares(third), third["top_cpu"]), ((None, None, None), None))
        self.assertEqual(self.read_state()["cpu_ticks_seen"], ticks(10, 5, 100))
        # 200 ticks passed: 20 user, 20 system, 160 idle.
        fourth = self.take(f"{DAY}T12:03:00", ticks(30, 25, 260), FOURTH)
        self.assertEqual(self.shares(fourth), (10.0, 10.0, 80.0))

        def unreadable():
            raise OSError("host_statistics failed")

        # A failed tick read is not a failed sample: null shares, the last reading kept.
        fifth = self.run_sample(f"{DAY}T12:04:00", unreadable)
        self.assertEqual(self.shares(fifth), (None, None, None))
        self.assertEqual(self.read_state()["cpu_ticks_seen"], ticks(30, 25, 260))

        # The next day's first sample finishes the day; the ticks carry across it.
        sixth = self.take("2026-11-25T00:01:00", ticks(50, 45, 420), [(314, 2.0, "/bin/cat")])
        self.assertEqual(self.shares(sixth), (10.0, 10.0, 80.0))
        [line] = [json.loads(text) for text in self.peaks_file.read_text().splitlines()]
        self.assertEqual(line["day"], DAY)
        self.assertEqual(
            {key: line[f"peak_{key}"] for key in (
                "user_pct", "user_at", "system_pct", "system_at", "idle_pct", "idle_at")},
            {"user_pct": 30.0, "user_at": f"{DAY}T12:01:00", "system_pct": 10.0, "system_at": f"{DAY}T12:01:00",
             "idle_pct": 80.0, "idle_at": f"{DAY}T12:03:00"})
        self.assertEqual(line["peak_cpu_processes"], [
            {"name": "node", "pid": 312, "pct": 400.0, "at": f"{DAY}T12:01:00"},
            {"name": "mds", "pid": 300, "pct": 250.5, "at": f"{DAY}T12:00:00"},
            {"name": "audiomxd", "pid": 301, "pct": 120.0, "at": f"{DAY}T12:00:00"},
            {"name": "configd", "pid": 302, "pct": 80.25, "at": f"{DAY}T12:00:00"},
            {"name": "Google Chrome", "pid": 303, "pct": 60.0, "at": f"{DAY}T12:00:00"},
            {"name": "(Runner.Worker)", "pid": 304, "pct": 40.0, "at": f"{DAY}T12:00:00"},
            {"name": "python3", "pid": 305, "pct": 30.0, "at": f"{DAY}T12:00:00"},
            {"name": "git", "pid": 306, "pct": 20.0, "at": f"{DAY}T12:00:00"},
            {"name": "zsh", "pid": 307, "pct": 10.0, "at": f"{DAY}T12:00:00"},
            {"name": "syslogd", "pid": 308, "pct": 5.5, "at": f"{DAY}T12:00:00"},
        ])
        # The new day starts its own peaks.
        saved = self.read_state()
        self.assertEqual(saved["cpu_peaks"]["user"], {"pct": 10.0, "at": "2026-11-25T00:01:00"})
        self.assertEqual(saved["peak_cpu_processes"], [
            {"name": "cat", "pid": 314, "pct": 2.0, "at": "2026-11-25T00:01:00"}])


if __name__ == "__main__":
    sys.exit(unittest.main())
