"""The console's per-project suite time reading (issue 2140): the weekly sums of a project's committed timings
record on `origin/<integration>` and the week's change in plain words. A real git repository holds the history;
the contract is the snapshot shape the resolver gives. Expected values are written by hand."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.console import suite_time

TIER = "integration"  # the history is read from a real git repository

DAY = 86400
NOW = 1_800_000_000
TIMINGS = "record/timings.json"


def snapshot(record):
    tests = {"paths": ["tests/*.py"], "run": "test", "results": {"file": "r.json"}}
    if record:
        tests["record"] = {"timings": TIMINGS, "catches": "record/catches.json", "case_separator": "::"}
    return {"bindings": {"vcs": {"integration_branch": "main"}, "workflow": {"tests": tests}}}


class SuiteTimeReadingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.test")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args, **env):
        done = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, check=True,
                              env={**os.environ, **env})
        return done.stdout.strip()

    def record(self, days_ago, timings):
        """Commit the timings file with a commit date `days_ago` days before NOW."""
        (self.root / "record").mkdir(exist_ok=True)
        (self.root / TIMINGS).write_text(json.dumps(timings), encoding="utf-8")
        when = f"{NOW - int(days_ago * DAY)} +0000"
        self.git("add", "record")
        self.git("commit", "-q", "-m", "record", GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def read(self, record=True):
        return suite_time.read(str(self.root), NOW, resolve=lambda root: snapshot(record))

    def test_a_project_record_history_gives_weekly_suite_seconds_and_the_weeks_change_in_plain_words(self):
        self.record(15, {"tests/a.py": 600.0, "tests/b.py": 400.0})
        self.record(8, {"tests/a.py": 600.0, "tests/b.py": 605.0})
        self.record(3, {"tests/a.py": 640.0, "tests/b.py": 600.0})
        self.record(1, {"tests/a.py": 640.0, "tests/b.py": 600.0, "tests/c.py": 0.0})
        reading = self.read()
        self.assertEqual(reading.weeks, (1000.0, 1205.0, 1240.0))
        self.assertEqual(reading.text, "Suite time 20 min 40 s, 35 s slower than a week ago")
        self.assertEqual(self.read(record=False), None)


if __name__ == "__main__":
    unittest.main()
