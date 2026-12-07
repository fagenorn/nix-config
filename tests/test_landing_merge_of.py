"""Contract tests for the `merge-of` reading of `landing` (issues 1999 and 2219): how the merge of the integration branch
a sync made is graded.

Their world (`SharedLandingWorld`) and helpers stay in `tests/test_landing.py`; the expected answers are the ones the
reading's own docstring states, over a real repository and a bare origin. `Shipped` reads the argument list from the
`merge-of` step of `land-attempt.json`, so the grading a landing gets is the one these cases prove.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_tools.delivery import engine_session
from tests.engine_look_support import step_argv
from tests.engine_procedure_copies import PROCEDURES

from .test_landing import FIXTURES, LandingWorld, SharedLandingWorld, commit_text, publish

TIER = "integration"  # every case builds a repository and a worktree


def tearDownModule() -> None:
    FIXTURES.close()


class MergeOfTest(SharedLandingWorld, unittest.TestCase):
    def merge_of(self, land: LandingWorld, worktree: Path) -> tuple[int, dict]:
        return land.call("merge-of", "--worktree-path", str(worktree), "--integration-branch", "main")

    def shipped(self, land: LandingWorld, worktree: Path, since: str) -> tuple[int, dict]:
        """`merge-of` with the arguments the shipped `land-attempt` step's own `in` list names, `since` the head the
        landing published (`expect.head`)."""
        document = json.loads((PROCEDURES / "land-attempt.json").read_text("utf-8"))
        values = {"prepare.worktree_path": str(worktree), "prepare.integration_branch": "main", "expect.head": since}
        status, answer = land.call(*step_argv(document, "merge-of", values))
        return status, answer

    def moved(self, land: LandingWorld) -> Path:
        """A worktree with one commit of its own and a fetched `origin/main` that moved on."""
        worktree = self.shared_worktree
        commit_text(land, worktree, "mine.txt", "mine\n")
        publish(land, "theirs.txt", "theirs\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        return worktree

    def head(self, land: LandingWorld, worktree: Path) -> str:
        return land.world.git(worktree, "rev-parse", "HEAD").strip()

    def conflicted_merge(self, land: LandingWorld, worktree: Path, resolution: str = "resolved\n") -> tuple[str, str]:
        """A commit of the worktree (the head the landing published), then a conflicting `origin/main` merged and
        resolved to `resolution`: (the published head, the resolving merge)."""
        commit_text(land, worktree, "fixture/farewell.py", "one\n")
        since = self.head(land, worktree)
        publish(land, "fixture/farewell.py", "two\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        with self.assertRaises(Exception):
            land.world.git(worktree, "merge", "--no-edit", "origin/main")
        commit_text(land, worktree, "fixture/farewell.py", resolution)
        return since, self.head(land, worktree)

    def test_the_landing_review_prompts_show_a_file_the_resolution_took_whole_from_the_branch(self):
        land, worktree = self.shared, self.shared_worktree
        _, merge = self.conflicted_merge(land, worktree, "one\n")  # the branch's file kept whole, main's change dropped
        self.assertNotIn("diff --cc", land.world.git(worktree, "show", "--cc", merge))  # the old form hides the file
        rule = ("A change of either side that the merge drops is a finding: a branch hunk that the first diff reverts, "
                "or an origin/main hunk that the second diff reverts.")
        values = [("prepare.worktree_path", str(worktree)), ("prepare.integration_branch", "main"),
                  ("merge-of.merge_commit", merge), ("merge-of.head", merge), ("merge-review.findings", "[]"),
                  ("merge-fix.start_head", merge), ("merge-fix.commit", merge), ("merge-fix.notes", "n"),
                  ("merge-fix.declines", "[]")]
        for name in ("land-sync-review", "land-sync-rereview", "land-sync-fix"):
            with self.subTest(name=name):
                text = engine_session.render_prompt((PROCEDURES / f"{name}.md").read_text("utf-8"), values)
                self.assertIn(f"git -C <worktree> diff {merge}^1 {merge}", text)
                self.assertIn(f"git -C <worktree> diff {merge}^2 {merge}", text)
                self.assertNotIn("show --cc", text)
                if name == "land-sync-review":
                    self.assertIn(rule, text)
        self.assertIn("-two", land.world.git(worktree, "diff", f"{merge}^2", merge).splitlines())

    def test_a_clean_merge_of_main_at_head_answers_clean(self):
        land = self.shared
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "clean", "merge_commit": head, "head": head}))

    def test_a_conflicted_merge_answers_review_with_its_merge_commit(self):
        land, worktree = self.shared, self.shared_worktree
        _, head = self.conflicted_merge(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "review", "merge_commit": head, "head": head}))

    def test_an_evil_merge_answers_review(self):
        land = self.shared
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-commit", "--no-ff", "origin/main")
        commit_text(land, worktree, "extra.txt", "snuck in\n")
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "review", "merge_commit": head, "head": head}))

    def test_plain_commits_on_top_of_the_merge_answer_review_with_the_head(self):
        land = self.shared
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        merge = self.head(land, worktree)
        top = commit_text(land, worktree, "more.txt", "more\n")
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "review", "merge_commit": merge, "head": top}))

    def test_a_head_with_no_merge_of_the_moved_main_answers_none(self):
        land = self.shared
        worktree = self.moved(land)
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "none", "merge_commit": "", "head": head}))

    def test_a_merge_of_main_that_main_moved_past_answers_moved_with_no_fetch_by_the_caller(self):
        land = self.shared
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        merge = self.head(land, worktree)
        publish(land, "later.txt", "later\n")  # the worktree has not fetched it: the reading reads origin itself
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "moved", "merge_commit": merge, "head": merge}))

    def test_a_merge_the_landing_did_not_make_is_no_move_of_main(self):
        land, worktree = self.shared, self.shared_worktree
        commit_text(land, worktree, "base.txt", "base\n")
        publish(land, "first.txt", "first\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")  # a merge the branch inherited
        commit_text(land, worktree, "mine.txt", "mine\n")
        since = self.head(land, worktree)
        publish(land, "second.txt", "second\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        head = self.head(land, worktree)
        self.assertEqual(self.shipped(land, worktree, since), (0, {"verdict": "none", "merge_commit": "", "head": head}))

    def test_a_clean_merge_on_a_conflicted_merge_since_the_start_answers_review(self):
        land, worktree = self.shared, self.shared_worktree
        since, conflicted = self.conflicted_merge(land, worktree)
        publish(land, "later.txt", "later\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree)[1]["verdict"], "clean")
        self.assertEqual(self.shipped(land, worktree, since), (0, {"verdict": "review", "merge_commit": conflicted, "head": head}))


if __name__ == "__main__":
    unittest.main()
