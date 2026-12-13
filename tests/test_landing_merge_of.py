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

    def review_prompts(self, worktree: Path, answer: dict) -> dict[str, str]:
        """The prompt each step the shipped `merge-of` `review` edge leads through renders for `answer`: `merge-review`,
        then the fix and the re-review its findings lead to, each with the inputs its own `in` list names."""
        document = json.loads((PROCEDURES / "land-attempt.json").read_text("utf-8"))
        steps = {step["id"]: step for step in document["steps"]}
        self.assertEqual(steps["merge-of"]["on"]["review"], "merge-review")
        self.assertEqual(steps["merge-review"]["on"]["findings"], "merge-fixes")
        self.assertEqual(steps["merge-fixes"]["on"]["fix"], "merge-fix")
        known = {"prepare.worktree_path": str(worktree), "prepare.integration_branch": "main",
                 "merge-of.merge_commit": answer["merge_commit"], "merge-of.head": answer["head"],
                 "merge-review.findings": "[]", "merge-fix.start_head": answer["head"],
                 "merge-fix.commit": answer["head"], "merge-fix.notes": "n", "merge-fix.declines": "[]"}
        return {step: engine_session.render_prompt((PROCEDURES / steps[step]["prompt"]).read_text("utf-8"),
                                                   [(name, known[name]) for name in steps[step]["in"]])
                for step in ("merge-review", "merge-fix", "merge-rereview")}

    def test_a_resolution_that_took_a_file_whole_from_the_branch_is_reviewed_by_prompts_that_show_the_dropped_hunk(self):
        land, worktree = self.shared, self.shared_worktree
        since, merge = self.conflicted_merge(land, worktree, "one\n")  # the branch's file kept whole, main's change dropped
        answer = self.shipped(land, worktree, since)
        self.assertEqual(answer, (0, {"verdict": "review", "merge_commit": merge, "head": merge}))  # never graded clean
        self.assertNotIn("diff --cc", land.world.git(worktree, "show", "--cc", merge))  # the old form hides the file
        rule = ("A change of either side that the merge drops is a finding: a branch hunk that the first diff reverts, "
                "or an origin/main hunk that the second diff reverts.")
        for step, text in self.review_prompts(worktree, answer[1]).items():
            with self.subTest(step=step):
                self.assertIn(f"git -C <worktree> diff {merge}^1 {merge}", text)
                self.assertIn(f"git -C <worktree> diff {merge}^2 {merge}", text)
                self.assertNotIn("show --cc", text)
                if step == "merge-review":
                    self.assertIn(rule, text)
        self.assertIn("-two", land.world.git(worktree, "diff", f"{merge}^2", merge).splitlines())

    def test_the_review_prompts_send_the_reviewer_to_a_later_merge_that_dropped_a_hunk_the_first_merge_never_touched(self):
        land, worktree = self.shared, self.shared_worktree
        commit_text(land, worktree, "mine.txt", "mine\n")
        since = self.head(land, worktree)
        publish(land, "theirs.txt", "theirs\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")  # M1: a clean merge of main
        first = self.head(land, worktree)
        _, second = self.conflicted_merge(land, worktree, "one\n")  # M2: main moved again; the branch's file kept whole
        status, answer = self.shipped(land, worktree, since)
        self.assertEqual((status, answer), (0, {"verdict": "review", "merge_commit": first, "head": second}))

        listing = f"git -C <worktree> rev-list --first-parent --merges {first}..{second}"
        for step, text in self.review_prompts(worktree, answer).items():
            with self.subTest(step=step):
                self.assertIn(listing, text)
        self.assertEqual(land.world.git(worktree, "rev-list", "--first-parent", "--merges", f"{first}..{second}").split(),
                         [second])
        for parent in ("^1", "^2"):  # M1's own diffs never show the file M2 resolved; only M2's second-parent diff drops main's hunk
            self.assertNotIn("fixture/farewell.py", land.world.git(worktree, "diff", f"{first}{parent}", first))
        self.assertIn("-two", land.world.git(worktree, "diff", f"{second}^2", second).splitlines())

    def test_a_clean_merge_of_main_at_head_answers_clean(self):
        land = self.shared
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "clean", "merge_commit": head, "head": head}))

    def test_a_clean_merge_whose_record_main_also_numbers_is_renumbered_on_top_and_answers_review_with_the_move(self):
        land = self.shared
        worktree = self.moved(land)
        publish(land, "docs/areas/console/adr/134-a.md", "# ADR-console-134 \u2014 a\n")
        commit_text(land, worktree, "docs/areas/console/adr/134-b.md", "# ADR-console-134 \u2014 b\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        merge = self.head(land, worktree)

        code, answer = self.merge_of(land, worktree)

        head = self.head(land, worktree)
        self.assertEqual(land.world.git(worktree, "log", "-1", "--format=%s").strip(),
                         "Renumber ADR-console-134 to ADR-console-135 after taking in main")
        self.assertEqual((code, answer), (0, {
            "verdict": "review", "merge_commit": merge, "head": head,
            "renumbered": [{"from": "ADR-console-134", "to": "ADR-console-135", "commit": head,
                            "record": "docs/areas/console/adr/135-b.md"}],
            "report": "Renumbered ADR-console-134 to ADR-console-135 after taking in main."}))

    def test_a_renumber_the_tool_refuses_is_an_error_naming_the_reason_and_commits_nothing(self):
        land = self.shared
        worktree = self.moved(land)
        publish(land, "docs/areas/console/adr/134-a.md", "# ADR-console-134 \u2014 a\n")
        commit_text(land, worktree, "docs/areas/console/adr/134-b.md", "# ADR-console-999 \u2014 b\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        head = self.head(land, worktree)

        code, answer = self.merge_of(land, worktree)

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "renumber_refused"))
        self.assertIn("adr-number refused: header_mismatch", answer["detail"])
        self.assertEqual(self.head(land, worktree), head)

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
