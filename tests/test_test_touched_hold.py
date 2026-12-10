"""The `test-touched-hold` check: the median slot hold of `just test-touched` runs whose head changes the justfile or the command table.

Runs `agent_tools.delivery.touched_hold` and its committed wrapper as children over a fixture verify-slot history
and a fixture git repository: which runs count, the median it prints, and the met, not met and not yet verdicts.
Run: just agent-workflow-tests
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

TIER = "fast"

ROOT = Path(__file__).resolve().parent.parent
WRAPPER = "home/common/verify-pending/checks/test-touched-hold"
REPOSITORY = "fagenorn/nix-config"
SINCE = datetime.now(timezone.utc) - timedelta(hours=30)
UNKNOWN_HEAD = "0123456789abcdef0123456789abcdef01234567"
TREE = "f" * 40


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class TestTouchedHoldTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.repo = Path(scratch.name)
        cls.git("init", "-q", "-b", "main")
        cls.commit("base", {"justfile": "a\n", "lib/agent-tools.nix": "a\n", "other.txt": "a\n"})
        cls.base = cls.git("rev-parse", "HEAD")
        # Each branch commit comes off the merge base, as a feature branch's head does.
        cls.just_head = cls.branch_head("just", {"justfile": "b\n"})
        cls.table_head = cls.branch_head("table", {"lib/agent-tools.nix": "b\n"})
        cls.other_head = cls.branch_head("other", {"other.txt": "b\n"})
        # `main` moves on and changes the justfile: a head is judged against the merge base, not this tip.
        cls.git("checkout", "-q", "main")
        cls.commit("main moves", {"justfile": "m\n"})
        # Landed branches: the PR merge commit puts the head in main, so it is no longer ahead of main.
        cls.git("checkout", "-q", "-b", "landed", cls.base)
        cls.commit("landed table", {"lib/agent-tools.nix": "c\n"})
        cls.commit("landed extra", {"extra.txt": "c\n"})
        cls.landed_head = cls.git("rev-parse", "HEAD")
        cls.landed_other_head = cls.branch_head("landed-other", {"other.txt": "d\n"})
        cls.git("checkout", "-q", "main")
        cls.git("merge", "-q", "--no-ff", "-m", "Merge landed", cls.landed_head)
        cls.git("merge", "-q", "--no-ff", "-m", "Merge landed-other", cls.landed_other_head)
        cls.commit("main moves on", {"other.txt": "z\n"})

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.history = self.scratch / "history.jsonl"

    @classmethod
    def git(cls, *argv):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-c",
                               "commit.gpgsign=false", *argv], cwd=cls.repo, capture_output=True, text=True,
                              check=True).stdout.strip()

    @classmethod
    def commit(cls, message, files):
        for name, text in files.items():
            path = cls.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            cls.git("add", name)
        cls.git("commit", "-q", "-m", message)

    @classmethod
    def branch_head(cls, name, files):
        cls.git("checkout", "-q", "-b", name, cls.base)
        cls.commit(name, files)
        return cls.git("rev-parse", "HEAD")

    def run_record(self, head, held, command="just test-touched", repository=REPOSITORY, age=timedelta(hours=1)):
        return {"command": command, "exit": 0, "head": head, "tree": None if head is None else TREE, "held_seconds": held, "repository": repository,
                "started": stamp(datetime.now(timezone.utc) - age), "waited_seconds": 1.0, "place": 1}

    def write(self, records):
        self.history.write_text("".join(json.dumps(record) + "\n" for record in records))

    def args(self, below="1503", minimum="3"):
        return ["--repository", REPOSITORY, "--since", stamp(SINCE), "--median-below", below, "--min-runs", minimum,
                "--history", str(self.history), "--root", str(self.repo), "--base", "main"]

    def env(self):
        return {**os.environ, "PYTHONPATH": str(ROOT / "python")}

    def run_check(self, *argv):
        return subprocess.run([sys.executable, "-m", "agent_tools.delivery.touched_hold", *argv],
                              capture_output=True, text=True, env=self.env(), cwd=self.scratch)

    def three_runs(self):
        return [self.run_record(self.just_head, 900.0), self.run_record(self.table_head, 1400.0),
                self.run_record(self.just_head, 1200.0)]

    def test_three_runs_that_change_either_file_print_their_median_and_pass_under_the_target(self):
        self.write(self.three_runs())
        result = self.run_check(*self.args())
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual((answer["verdict"], answer["runs"], answer["median_held_seconds"]), ("met", 3, 1200.0))

    def test_a_median_at_the_target_is_not_met(self):
        self.write(self.three_runs())
        result = self.run_check(*self.args(below="1200"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], "not_met")

    def test_fewer_runs_than_the_minimum_is_not_yet(self):
        self.write(self.three_runs()[:2])
        result = self.run_check(*self.args())
        self.assertEqual(result.returncode, 75, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual((answer["verdict"], answer["runs"]), ("not_yet", 2))

    def test_only_test_touched_runs_of_this_repository_since_the_time_whose_head_changes_a_named_file_count(self):
        self.write(self.three_runs() + [
            self.run_record(self.other_head, 9000.0),
            self.run_record(self.base, 9000.0),
            self.run_record(UNKNOWN_HEAD, 9000.0),
            self.run_record(None, 9000.0),
            self.run_record(self.just_head, 9000.0, command="just test"),
            self.run_record(self.just_head, 9000.0, repository="other/repo"),
            self.run_record(self.just_head, 9000.0, age=timedelta(hours=40)),
            self.run_record(self.just_head, None),
        ])
        result = self.run_check(*self.args())
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual((answer["runs"], answer["median_held_seconds"]), (3, 1200.0))

    def test_a_head_is_judged_against_its_merge_base_with_main_not_main_s_tip(self):
        # main's tip changed the justfile after the other branch left it, which no run of that branch did.
        self.write([self.run_record(self.other_head, 100.0)] * 3)
        result = self.run_check(*self.args())
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout)["runs"], 0)

    def test_a_head_already_merged_into_main_is_still_judged_by_the_branch_it_came_from(self):
        self.write([self.run_record(self.landed_head, 900.0), self.run_record(self.landed_head, 1400.0),
                    self.run_record(self.landed_head, 1200.0), self.run_record(self.landed_other_head, 9000.0)])
        result = self.run_check(*self.args())
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual((answer["verdict"], answer["runs"], answer["median_held_seconds"]), ("met", 3, 1200.0))

    def test_a_missing_root_a_non_repository_root_or_an_unknown_base_is_unreadable(self):
        self.write(self.three_runs())
        arguments = self.args()
        for name, replaced in (("a missing root", ("--root", str(self.scratch / "absent"))),
                               ("a non-repository root", ("--root", str(self.scratch))),
                               ("an unknown base", ("--base", "no-such-ref"))):
            with self.subTest(name):
                changed = list(arguments)
                changed[changed.index(replaced[0]) + 1] = replaced[1]
                result = self.run_check(*changed)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("test-touched-hold: "), result.stderr)

    def test_an_absent_history_is_not_yet(self):
        result = self.run_check(*self.args())
        self.assertEqual(result.returncode, 75, result.stderr)

    def test_an_unreadable_history_fails(self):
        result = self.run_check(*self.args(), "--history", str(self.scratch))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith("test-touched-hold: "), result.stderr)

    def test_the_wrapper_is_committed_executable_and_runs_the_check(self):
        listing = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-s", WRAPPER],
                                 capture_output=True, text=True, check=True).stdout
        self.assertTrue(listing.startswith("100755"), listing)
        self.write(self.three_runs())
        result = subprocess.run([str(ROOT / WRAPPER), *self.args()], capture_output=True, text=True, cwd=ROOT,
                                env={**os.environ, "PYTHONPATH": ""})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["runs"], 3)


if __name__ == "__main__":
    unittest.main()
