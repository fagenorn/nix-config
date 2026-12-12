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
from unittest import mock

from agent_tools.delivery import blocker_reading, issue_branch, stacked_branch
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

    def state(self, stack: stacked_branch.Stack) -> blocker_reading.Reading:
        return blocker_reading.blocker_state(stack, self.repo, "main")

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


    def test_the_blocker_branch_is_resolved_once_so_a_head_is_never_paired_with_the_tree_of_another(self):
        run = self.blocker_run()
        verified = self.commit(self.worktree, "feature.txt", "feature")
        self.verify_tip(run)
        self.commit(self.worktree, "fix.txt", "a fix past the verified tree")  # the branch is at an unverified commit
        real = stacked_branch._rev

        def moving(root: Path, revision: str) -> str | None:
            found = real(root, revision)
            if revision == f"refs/heads/{BRANCH}":
                git(self.repo, "update-ref", f"refs/heads/{BRANCH}", verified)  # reset to the verified commit between reads
            return found

        with mock.patch.object(stacked_branch, "_rev", moving):
            self.assertIsNone(self.built(), "the unverified head read first is not admitted with the verified tree")

    def test_a_blocker_deleted_on_origin_reads_dropped_though_its_cached_remote_ref_stays(self):
        head = self.commit(self.worktree, "other.txt", "other")
        git(self.repo, "branch", "issue-41-gone", head)
        git(self.repo, "push", "origin", "issue-41-gone")
        git(self.repo, "fetch", "origin")  # the remote-tracking ref is cached, and a fetch without --prune keeps it
        stack = stacked_branch.Stack(BLOCKER, "41-20261127T120000Z-0001", "issue-41-gone", head)
        git(self.repo, "branch", "-D", "issue-41-gone")
        self.assertEqual(self.state(stack).state, "live", "origin still has the branch")
        self.assertEqual(self.state(stack).tip, head)

        git(self.origin, "update-ref", "-d", "refs/heads/issue-41-gone")  # deleted on origin; this clone never pruned
        git(self.repo, "rev-parse", "--verify", "refs/remotes/origin/issue-41-gone")  # still cached
        reading = self.state(stack)
        self.assertEqual(reading.state, "dropped")
        self.assertIn("#41", reading.detail)
        self.assertIn("absent", reading.detail)

    def test_a_landed_blocker_reads_the_integration_commit_as_its_tip_and_a_run_measures_its_own_work_from_what_it_holds(self):
        run = self.blocker_run()
        verified = self.commit(self.worktree, "feature.txt", "feature")
        self.verify_tip(run)
        stack = self.built()
        dependent = self.scratch / "wt-43"
        git(self.repo, "worktree", "add", "-b", "issue-43-dependent", str(dependent), verified)
        self.commit(dependent, "own.txt", "the dependent's own work")
        self.assertEqual(blocker_reading.own_base(stack, self.repo, "main"), verified)

        later = self.commit(self.worktree, "later.txt", "a later blocker commit")
        git(dependent, "merge", "--no-ff", "-m", "sync", later)
        self.assertEqual(blocker_reading.own_base(stack, self.repo, "main"), later,
                         "the blocker commit the run took in is not the run's own work")
        self.assertEqual(git(dependent, "diff", "--name-only", f"{later}...HEAD"), "own.txt")

        git(self.repo, "push", "origin", f"{later}:refs/heads/main")
        landed = self.state(stack)
        self.assertEqual((landed.state, landed.tip), ("landed", later))
        self.assertEqual(blocker_reading.own_base(stack, self.repo, "main"), later)

    def test_a_run_measures_its_own_work_from_the_blocker_tip_though_the_blocker_moved_past_what_the_run_holds(self):
        run = self.blocker_run()
        verified = self.commit(self.worktree, "feature.txt", "feature")
        self.verify_tip(run)
        stack = self.built()
        dependent = self.scratch / "wt-43"
        git(self.repo, "worktree", "add", "-b", "issue-43-dependent", str(dependent), verified)
        self.commit(dependent, "dependent.txt", "the dependent's own work")
        taken = self.commit(self.worktree, "blocker2.txt", "a blocker commit the run takes in")
        git(dependent, "merge", "--no-ff", "-m", "sync", taken)

        newest = self.commit(self.worktree, "blocker3.txt", "the blocker moves again, past what the run holds")
        self.assertEqual(blocker_reading.own_base(stack, self.repo, "main"), newest)
        self.assertEqual(git(dependent, "diff", "--name-only", f"{newest}...HEAD"), "dependent.txt")

        git(self.repo, "push", "origin", f"{newest}:refs/heads/main")  # the blocker lands
        git(self.repo, "fetch", "origin")
        self.assertEqual(blocker_reading.own_base(stack, self.repo, "main"), newest)

        git(self.repo, "update-ref", f"refs/heads/{BRANCH}", self.base)  # a reset blocker is dropped: the recorded head
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(blocker_reading.own_base(stack, self.repo, "main"), stack.head)

    def lose_the_first_fetch_of_the_blocker_branch(self, lost):
        # the blocker run's own `git fetch origin` moves the tracking ref first, right after the blocker pushed a new tip
        head = self.commit(self.worktree, "held.txt", "the head the dependent started from")
        git(self.repo, "push", "origin", f"{head}:refs/heads/issue-41-remote")
        other = self.scratch / "other"
        subprocess.run(["git", "clone", "--branch", "issue-41-remote", str(self.origin), str(other)],
                       check=True, capture_output=True, env=GIT_ENV)
        tip = self.commit(other, "remote.txt", "a tip this clone does not hold")
        git(other, "push", "origin", "issue-41-remote")
        stack = stacked_branch.Stack(BLOCKER, "41-20261127T120000Z-0001", "issue-41-remote", head)
        real = stacked_branch._git
        fetches = []

        def racing(root, *args):
            if args[0] != "fetch":
                return real(root, *args)
            fetches.append(args)
            if len(fetches) == 1:
                return subprocess.CompletedProcess(args, 1, "", lost)
            return real(root, *args)

        # the binding in stacked_branch, not time.sleep itself: subprocess waits on that function too
        with mock.patch.object(stacked_branch, "_git", racing), mock.patch.object(blocker_reading, "time") as clock:
            reading = self.state(stack)
        self.assertEqual((reading.state, reading.tip), ("live", tip))
        self.assertEqual(len(fetches), 2)
        clock.sleep.assert_called_once_with(issue_branch.FETCH_RETRY_PAUSE)

    def test_a_fetch_of_the_blocker_branch_that_loses_a_race_for_a_tracking_ref_is_run_once_more(self):
        self.lose_the_first_fetch_of_the_blocker_branch(
            "error: cannot lock ref 'refs/remotes/origin/issue-41-remote': incorrect old value provided\n")

    def test_a_fetch_of_the_blocker_branch_that_finds_the_tracking_ref_moved_is_run_once_more(self):
        self.lose_the_first_fetch_of_the_blocker_branch(
            "error: cannot lock ref 'refs/remotes/origin/issue-41-remote': is at 1a2b3c but expected 4d5e6f\n")

    def test_a_stack_file_is_read_only_from_a_regular_record_and_never_taken_for_absent_when_it_exists(self):
        run = self.tree.run("default", [{"id": "start", "kind": "command"}], issue=43, inputs={})
        (run / stacked_branch.STACK_FILE).mkdir()
        with self.assertRaises(stacked_branch.StackError):
            stacked_branch.read(run)
        with self.assertRaises(stacked_branch.StackError):
            stacked_branch.read_file(run / "absent.json")


if __name__ == "__main__":
    unittest.main()
