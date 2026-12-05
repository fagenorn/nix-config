"""The eleven-m5 jetsam week check: the kernel ends oMLX zero times in the 7 full days after activation.

Runs `agent_tools.hosts.omlx_memory_jetsam_week` as a child against a scratch state directory:
7 full days with no jetsam exit meet, a day with one is named, fewer than 7 days are not yet, the
`--since` day is never judged, and a line that is not a JSON object is a usage error.
Run: just agent-workflow-tests
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

TIER = "fast"

ROOT = Path(__file__).resolve().parent.parent
SINCE = "2026-12-05"


def days(count, jetsam=None):
    """Peaks lines for `count` days after SINCE; `jetsam` maps a day to its jetsam_exits."""
    first = date.fromisoformat(SINCE)
    stamps = [(first + timedelta(days=offset)).isoformat() for offset in range(1, count + 1)]
    return [{"day": stamp, "jetsam_exits": (jetsam or {}).get(stamp, 0), "samples": 1440} for stamp in stamps]


class JetsamWeekTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name)

    def run_check(self, text):
        (self.state / "memory-peaks.jsonl").write_text(text)
        env = {**os.environ, "PYTHONPATH": str(ROOT / "python")}
        return subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.omlx_memory_jetsam_week",
             "--state-dir", str(self.state), "--since", SINCE],
            capture_output=True, text=True, env=env, cwd=self.state)

    def run_lines(self, lines):
        return self.run_check("".join(json.dumps(line) + "\n" for line in lines))

    def test_seven_clean_days_meet_and_one_jetsam_exit_does_not(self):
        since_day = {"day": SINCE, "jetsam_exits": 3, "samples": 1440}
        met = self.run_lines([since_day, *days(7)])
        self.assertEqual(met.returncode, 0, met.stderr)
        self.assertEqual(json.loads(met.stdout), {"verdict": "met", "full_days": 7})

        bad = self.run_lines(days(7, {"2026-12-09": 1}))
        self.assertEqual(bad.returncode, 1, bad.stderr)
        self.assertEqual(json.loads(bad.stdout),
                         {"verdict": "not_met", "day": "2026-12-09", "jetsam_exits": 1})

        early = self.run_lines(days(5))
        self.assertEqual(early.returncode, 75, early.stderr)
        self.assertEqual(json.loads(early.stdout), {"verdict": "not_yet", "full_days": 5})

        early_bad = self.run_lines(days(3, {"2026-12-07": 2}))
        self.assertEqual(early_bad.returncode, 1, early_bad.stderr)

    def test_only_the_seven_distinct_dates_after_since_are_judged(self):
        week = days(7)
        duplicate = self.run_lines(days(6) + [days(6)[-1]])
        self.assertEqual(duplicate.returncode, 75, duplicate.stderr)
        self.assertEqual(json.loads(duplicate.stdout), {"verdict": "not_yet", "full_days": 6})

        later = self.run_lines(days(6) + days(8)[-1:])
        self.assertEqual(later.returncode, 75, later.stderr)
        self.assertEqual(json.loads(later.stdout), {"verdict": "not_yet", "full_days": 6})

        after = self.run_lines(days(8, {"2026-12-13": 1}))
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(json.loads(after.stdout), {"verdict": "met", "full_days": 7})

        twice = self.run_lines(week + [{"day": "2026-12-08", "jetsam_exits": 2, "samples": 1}])
        self.assertEqual(twice.returncode, 1, twice.stderr)
        self.assertEqual(json.loads(twice.stdout), {"verdict": "not_met", "day": "2026-12-08", "jetsam_exits": 2})

    def test_a_line_that_is_not_a_json_object_is_unreadable(self):
        result = self.run_check('{"day": "2026-12-06", "jetsam_exits": 0}\n[1]\n')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("omlx-memory-jetsam-week", result.stderr)
