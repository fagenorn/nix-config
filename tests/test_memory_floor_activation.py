"""The memory-floor week counted from the activation of a given merge (#2317).

Runs `agent_tools.hosts.memory_floor_check week --activated SHA` as a child against a scratch git
repository, a scratch console event store and scratch record, state and reports directories: the
week starts at the earliest ok `activation.finished` whose commit has SHA as an ancestor, an anchor
or the environment's anchor beats it, a merge not yet activated is not yet, and a store or a
repository that cannot be read, or a value that is not a SHA, is exit 2. The file also reads the eleven-m5 floor daemon's
git-directory argument through tests/host_readings.py.
Run: just agent-workflow-tests
"""

import json
import os
import sqlite3
import subprocess
import unittest
from pathlib import Path
from unittest import mock

try:
    from . import host_readings
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import host_readings

from .test_memory_floor_check import (ANCHOR_ENV, LATER_PANIC, THROUGH_DEC_5, Scratch, write_week)
from .test_verify_pending import HERMETIC_GIT

TIER = "integration"  # it builds a real git repository

ANCHOR_AT = "2026-11-30T00:00:00+00:00"


def make_store(path, rows):
    """A console event store at `path` holding `rows`, each `(at, kind, payload)`, in sequence order."""
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
        connection.executemany(
            "INSERT INTO events(at, kind, payload) VALUES (?, ?, ?)",
            [(at, kind, json.dumps(payload)) for at, kind, payload in rows])
        connection.commit()
    finally:
        connection.close()


def finished(at, commit, ok=True):
    return at, "activation.finished", {"commit": commit, "ok": ok}


class ActivationWeekTest(Scratch):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, HERMETIC_GIT)
        patch.start()
        self.addCleanup(patch.stop)
        self.repo = self.scratch / "repo"
        self.repo.mkdir()
        self.first = self.commit("one", init=True)
        self.second = self.commit("two")
        self.store = self.scratch / "events.sqlite3"

    def commit(self, message, init=False):
        if init:
            subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], check=True)
        return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def arrange(self, rows, **more):
        write_week(self, jetsam={"2026-11-27": 2}, panics={LATER_PANIC: "2026-11-28"},
                   **{"days": THROUGH_DEC_5, "state_day": "2026-12-06", **more})
        make_store(self.store, rows)

    def rows(self):
        return [
            finished("2026-11-26T00:00:00Z", self.first),
            finished("2026-11-28T10:00:00Z", self.second, ok=False),
            finished("2026-11-29T00:00:00Z", self.second),
            finished("2026-11-30T00:00:00Z", self.second),
        ]

    def week(self, activated=None, now="2026-12-06T13:00:00+00:00", extra=(), log=None, env=None):
        activated = self.second if activated is None else activated
        return self.child("week", "--record", str(self.record), "--state-dir", str(self.state),
                          "--reports-dir", str(self.reports), "--activated", activated,
                          "--log", str(log or self.store), "--repo-root", str(self.repo),
                          "--now", now, *extra, env=env)

    def later_week(self, **more):
        self.arrange(self.rows(), days=THROUGH_DEC_5 + ["2026-12-06"], state_day="2026-12-07")
        return self.week(now="2026-12-07T13:00:00+00:00", **more)

    def test_the_earliest_ok_activation_that_holds_the_commit_anchors_the_week(self):
        self.arrange(self.rows())
        result = self.week()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "verdict": "met", "since": "2026-11-29T00:00:00+00:00", "until": "2026-12-06T00:00:00+00:00",
            "panics": [], "jetsam_exits": 0})

    def test_no_activation_yet_is_not_yet(self):
        self.arrange(self.rows()[:1])
        result = self.week()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"verdict": "not_yet", "since": None})

    def test_an_anchor_beats_the_activation(self):
        result = self.later_week(extra=("--anchor", ANCHOR_AT))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["since"], ANCHOR_AT)

    def test_the_environment_anchor_beats_the_activation(self):
        result = self.later_week(env={ANCHOR_ENV: ANCHOR_AT})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["since"], ANCHOR_AT)

    def test_an_unreadable_store_is_unreadable(self):
        self.arrange(self.rows())
        directory = self.scratch / "a-directory"
        directory.mkdir()
        self.assert_unreadable(self.week(log=directory))

    def test_an_activated_value_that_is_not_a_sha_is_unreadable(self):
        self.arrange(self.rows())
        self.assert_unreadable(self.week(activated="main"))


class FloorDaemonArgumentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "memory-budget")

    def test_the_eleven_m5_floor_daemon_declares_the_git_directory_of_agent_worktrees(self):
        flag = f"--agent-git-root '/Users/{self.got['owner']}/Projects/*/.git/worktrees/*' "
        self.assertEqual(self.got["floor"]["command"].count(flag), 1)


if __name__ == "__main__":
    unittest.main()
