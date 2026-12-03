"""Contract tests for the stacked-branch readings (`agent_tools.delivery.stacked_branch`, issue 2176).

A real git project with a local bare origin holds the blocker's branch and worktree; its run is written through
`engine_ledger`, and every expected sha and tree comes from git itself.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import stacked_branch
from agent_tools.verification import verified_tree

from .outline_runs import RunTree

TIER = "integration"

PROJECT = "example/project"
BLOCKER = 41
BRANCH = "issue-41-blocker"
DONE = {"items": [{"end": "done", "item": None, "run": "41-20261127T120000Z-0001"}]}
GIT_ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, env=GIT_ENV, check=True)
    return done.stdout.strip()


class StackedBranchTest(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        self.origin = self.scratch / "origin.git"
        subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(self.origin)],
                       check=True, capture_output=True, env=GIT_ENV)
        self.repo = self.scratch / "repo"
        subprocess.run(["git", "clone", str(self.origin), str(self.repo)], check=True, capture_output=True, env=GIT_ENV)
        git(self.repo, "checkout", "-b", "main")
        self.commit(self.repo, "base.txt", "base")
        git(self.repo, "push", "origin", "main")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.worktree = self.scratch / "wt-41"
        git(self.repo, "worktree", "add", "-b", BRANCH, str(self.worktree), "main")
        self.tree = RunTree(self, self.scratch / "runs")

    def commit(self, root: Path, name: str, text: str) -> str:
        (root / name).write_text(text, encoding="utf-8")
        git(root, "add", name)
        git(root, "commit", "-m", f"add {name}")
        return git(root, "rev-parse", "HEAD")

    def blocker_run(self) -> Path:
        run = self.tree.run("default", [{"id": "start", "kind": "command"}], issue=BLOCKER, inputs={})
        self.tree.result(run, "start", 1, {"branch": BRANCH, "worktree_path": str(self.worktree)})
        return run

    def verify_tip(self, run: Path) -> None:
        """The blocker verifies its worktree's tree and the run stores a done `verification`."""
        record = verified_tree.record_path(self.worktree)
        record.write_text(json.dumps({"schema": verified_tree.SCHEMA, "tree": git(self.worktree, "rev-parse", "HEAD^{tree}"),
                                      "verification": ["lint"]}), encoding="utf-8")
        self.tree.result(run, "verification", 1, DONE)

    def built(self) -> stacked_branch.Stack | None:
        return stacked_branch.built(self.tree.root, BLOCKER, PROJECT, self.repo)

    def state(self, stack: stacked_branch.Stack) -> stacked_branch.Reading:
        return stacked_branch.blocker_state(stack, self.repo, "main")

    def test_a_blocker_reads_built_only_after_its_verification_passed_then_live_landed_or_dropped_by_its_branch(self):
        self.assertIsNone(self.built(), "no run of the blocker yet")
        run = self.blocker_run()
        verified = self.commit(self.worktree, "feature.txt", "feature")
        self.assertIsNone(self.built(), "a run with no verification done")

        self.verify_tip(run)
        stack = self.built()
        self.assertEqual(stack, stacked_branch.Stack(BLOCKER, run.name, BRANCH, verified))

        self.commit(self.worktree, "fix.txt", "a fix past the verified tree")
        self.assertIsNone(self.built(), "a tip past the verified tree is not built")

        reading = self.state(stack)
        newer = git(self.repo, "rev-parse", f"refs/heads/{BRANCH}")
        self.assertEqual((reading.state, reading.tip), ("live", newer))

        git(self.repo, "push", "origin", f"{verified}:refs/heads/main")
        self.assertEqual(self.state(stack).state, "landed")

        unlanded = Path(self.scratch / "wt-other")
        git(self.repo, "worktree", "add", "-b", "issue-41-other", str(unlanded), self.base)
        head = self.commit(unlanded, "other.txt", "other")
        other = stacked_branch.Stack(BLOCKER, run.name, "issue-41-other", head)
        self.assertEqual(self.state(other).state, "live")

        git(self.repo, "update-ref", "refs/heads/issue-41-other", self.base)
        reset = self.state(other)
        self.assertEqual(reset.state, "dropped")
        self.assertIn("#41", reset.detail)
        self.assertIn("reset", reset.detail)

        git(self.repo, "update-ref", "-d", "refs/heads/issue-41-other")
        deleted = self.state(other)
        self.assertEqual(deleted.state, "dropped")
        self.assertIn("#41", deleted.detail)
        self.assertIn("absent", deleted.detail)

        dependent = self.tree.run("default", [{"id": "start", "kind": "command"}], issue=43, inputs={})
        self.assertIsNone(stacked_branch.read(dependent))
        stacked_branch.write(dependent, stack)
        self.assertEqual(stacked_branch.read(dependent), stack)
        with self.assertRaises(stacked_branch.StackError):
            stacked_branch.write(dependent, other)
        self.assertEqual(stacked_branch.read(dependent), stack, "a record is written once and never rewritten")


if __name__ == "__main__":
    unittest.main()
