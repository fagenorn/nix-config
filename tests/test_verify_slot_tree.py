"""The verify-slot history records the head and tree a run ran at, and the report counts same-tree repeats (issue 1815).

Runs `agent_tools.delivery.verify_slot` as a child against a scratch slot directory, in a throwaway git
repository and outside one, and reads the history it wrote; the report is read from a written history.
Run: just agent-workflow-tests
"""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone

from tests import test_verify_slot as base

TIER = "fast"

HERMETIC_GIT = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
HEAD_A, TREE_A = "a" * 40, "1" * 40
HEAD_B, TREE_B = "b" * 40, "2" * 40


class HistoryTreeTest(base.SlotHarness, unittest.TestCase):
    def git(self, directory, *args):
        return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True,
                              text=True, env={**os.environ, **HERMETIC_GIT}).stdout.strip()

    def run_in(self, directory):
        self.release("a")
        code, _ = self.finish(self.start("a", cwd=directory))
        self.assertEqual(code, 0)
        return self.history()[-1]

    def test_a_run_in_a_repository_records_its_head_and_tree(self):
        repo = self.repository("alpha")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        entry = self.run_in(repo)
        self.assertEqual(entry["head"], self.git(repo, "rev-parse", "HEAD"))
        self.assertEqual(entry["tree"], self.git(repo, "rev-parse", "HEAD^{tree}"))

    def test_a_run_outside_a_repository_records_neither(self):
        entry = self.run_in(self.home)
        self.assertIn("head", entry)
        self.assertIn("tree", entry)
        self.assertEqual((entry["head"], entry["tree"]), (None, None))


class SameTreeReportTest(base.SlotHarness, unittest.TestCase):
    def write_history(self, *records, raw=()):
        self.slots.mkdir(exist_ok=True)
        lines = [json.dumps(record, separators=(",", ":")) for record in records] + list(raw)
        (self.slots / "history.jsonl").write_text("".join(line + "\n" for line in lines))

    def rec(self, hours_ago, code=0, repository="example/alpha", command="just test",
            head=HEAD_A, tree=TREE_A, held=60):
        started = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        return {"command": command, "exit": code, "head": head, "held_seconds": held,
                "repository": repository, "started": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tree": tree, "waited_seconds": 1}

    def report(self):
        result = subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.verify_slot", "report"],
            env=self.env(), cwd=self.home, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines(), result.stderr

    def test_a_run_at_a_tree_that_already_passed_is_counted_as_a_repeat(self):
        self.write_history(self.rec(3), self.rec(2, head=HEAD_B), self.rec(1))
        lines, _ = self.report()
        self.assertEqual(len(lines), 1)
        self.assertIn(" runs=3 ", lines[0])
        self.assertIn(" same_tree=2", lines[0])

    def test_a_repeat_needs_the_same_repository_command_and_tree_and_an_earlier_pass(self):
        self.write_history(
            self.rec(5, tree=TREE_B),
            self.rec(4, repository="example/beta"),
            self.rec(3, command="just lint"),
            self.rec(2, code=1),
            self.rec(1, tree=TREE_A, head=HEAD_B))
        lines, _ = self.report()
        self.assertEqual({line.split(" ", 1)[0]: line for line in lines}.keys(),
                         {"example/alpha", "example/beta"})
        alpha = [line for line in lines if line.startswith("example/alpha ")][0]
        beta = [line for line in lines if line.startswith("example/beta ")][0]
        self.assertIn(" same_tree=0", alpha)
        self.assertIn(" same_tree=0", beta)

    def test_a_failed_run_does_not_make_the_next_one_a_repeat_but_a_pass_does(self):
        self.write_history(self.rec(3, code=1), self.rec(2), self.rec(1))
        self.assertIn(" same_tree=1", self.report()[0][0])

    def test_runs_that_carry_no_tree_are_never_repeats(self):
        self.write_history(self.rec(2, head=None, tree=None), self.rec(1, head=None, tree=None))
        self.assertIn(" same_tree=0", self.report()[0][0])

    def test_a_line_with_only_one_of_head_and_tree_or_a_malformed_one_is_skipped(self):
        self.write_history(
            self.rec(3), {**self.rec(2), "tree": None}, {**self.rec(2), "head": "abc"},
            {**self.rec(2), "tree": 7})
        lines, err = self.report()
        self.assertIn(" runs=1 ", lines[0])
        self.assertIn("skipped 3 unreadable lines", err)


if __name__ == "__main__":
    unittest.main()
