"""Contract tests for the `main` reading of `landing` (issue 1999, ADR-delivery-031): is the integration branch red?

Their world (`LandingWorld`) and helpers stay in `tests/test_landing.py`; the expected answers are the ones the
reading's own docstring states, over check runs the fake forge serves per commit of `origin/main`.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from .test_landing import SLUG, LandingWorld, commit_text, publish

TIER = "integration"  # every case builds a repository and a worktree


def run(conclusion: str, status: str = "completed", at: int = 5, name: str = "Fixture Checks") -> dict:
    """A check run of the REST listing that completed at minute `at` of 2026-11-06 09:00."""
    return {"name": name, "status": status, "conclusion": conclusion,
            "started_at": "2026-11-06T09:00:00Z", "completed_at": f"2026-11-06T09:{at:02d}:00Z"}


class MainReadingTest(unittest.TestCase):
    def world(self, **options) -> tuple[LandingWorld, Path]:
        land = LandingWorld(self, **options)
        return land, land.worktree()

    def serve(self, land: LandingWorld, served: dict[str, list[dict]]) -> None:
        """Answer the check runs of each commit of `served`; every other commit of origin's `main` has none, and a
        commit that is not on `main` is not answered."""
        bare = land.world.git(land.fixture.root, "remote", "get-url", "origin").strip()
        runs_of = {sha: [] for sha in land.world.git(Path(bare), "rev-list", "main").split()}
        runs_of.update(served)
        for sha, runs in runs_of.items():
            land.forge.respond_json("gh", ["api", "--paginate", "--slurp",
                                           f"repos/{SLUG}/commits/{sha}/check-runs?per_page=100"],
                                    [{"total_count": len(runs), "check_runs": runs}])

    def main(self, land: LandingWorld, head: str) -> tuple[int, dict]:
        return land.call("main", "--repo-root", str(land.fixture.root), "--repo", SLUG,
                         "--integration-branch", "main", "--head", head)

    def head_of(self, land: LandingWorld, worktree: Path) -> str:
        return land.world.git(worktree, "rev-parse", "HEAD").strip()

    def test_main_whose_latest_required_run_passed_is_green(self):
        land, worktree = self.world()
        tip = publish(land, "notes.txt", "x\n")
        self.serve(land, {tip: [run("success")]})

        self.assertEqual(self.main(land, self.head_of(land, worktree)), (0, {"verdict": "green"}))

    def test_main_whose_latest_required_run_failed_is_red_naming_the_check_and_the_commit(self):
        land, worktree = self.world()
        tip = publish(land, "notes.txt", "x\n")
        self.serve(land, {tip: [run("failure")]})

        self.assertEqual(self.main(land, self.head_of(land, worktree)),
                         (0, {"verdict": "red", "failing": ["Fixture Checks"], "commit": tip}))

    def test_only_the_newest_completed_run_of_a_check_counts(self):
        land, worktree = self.world()
        tip = publish(land, "notes.txt", "x\n")
        head = self.head_of(land, worktree)
        self.serve(land, {tip: [run("failure", at=1), run("success", at=9)]})
        self.assertEqual(self.main(land, head)[1], {"verdict": "green"})

        self.serve(land, {tip: [run("success", at=1), run("failure", at=9), run("success", status="in_progress", at=12)]})
        self.assertEqual(self.main(land, head)[1], {"verdict": "red", "failing": ["Fixture Checks"], "commit": tip})

    def test_a_run_still_in_progress_on_the_tip_leaves_the_judgement_to_the_newest_completed_run_of_an_older_commit(self):
        land, worktree = self.world()
        older = publish(land, "older.txt", "x\n")
        tip = publish(land, "tip.txt", "y\n")
        head = self.head_of(land, worktree)
        self.serve(land, {tip: [run("", status="in_progress")], older: [run("failure")]})
        self.assertEqual(self.main(land, head)[1], {"verdict": "red", "failing": ["Fixture Checks"], "commit": older})

        self.serve(land, {tip: [run("", status="in_progress")], older: [run("success")]})
        self.assertEqual(self.main(land, head)[1], {"verdict": "green"})

    def test_a_check_with_no_completed_run_and_a_contract_declaring_no_check_are_not_judged(self):
        land, worktree = self.world()
        tip = publish(land, "notes.txt", "x\n")
        self.serve(land, {tip: [run("failure", name="Another Check")]})
        self.assertEqual(self.main(land, self.head_of(land, worktree))[1], {"verdict": "green"})

        bare, bare_worktree = self.world(required_checks=[])
        tip = publish(bare, "notes.txt", "x\n")
        self.serve(bare, {tip: [run("failure")]})
        self.assertEqual(self.main(bare, self.head_of(bare, bare_worktree))[1], {"verdict": "green"})

    def test_a_head_that_contains_the_red_tip_and_passes_its_own_checks_is_the_fix_and_one_that_does_not_is_still_red(self):
        land, stale = self.world()
        tip = publish(land, "notes.txt", "x\n")
        behind = self.head_of(land, stale)  # made before the red commit: it does not contain it
        self.serve(land, {tip: [run("failure")], behind: [run("success")]})
        self.assertEqual(self.main(land, behind)[1], {"verdict": "red", "failing": ["Fixture Checks"], "commit": tip})

        land.world.git(stale, "fetch", "--quiet", "origin")
        land.world.git(stale, "merge", "--quiet", "--no-edit", "origin/main")
        fix = commit_text(land, stale, "fix.txt", "fixed\n")
        self.serve(land, {tip: [run("failure")], fix: [run("success")]})
        self.assertEqual(self.main(land, fix)[1], {"verdict": "fixing", "failing": ["Fixture Checks"], "commit": tip})

        self.serve(land, {tip: [run("failure")], fix: [run("failure")]})  # the head contains the red tip but is red itself
        self.assertEqual(self.main(land, fix)[1], {"verdict": "red", "failing": ["Fixture Checks"], "commit": tip})

        self.serve(land, {tip: [run("failure")], fix: [run("", status="in_progress")]})  # or its checks have not completed
        self.assertEqual(self.main(land, fix)[1]["verdict"], "red")

    def test_check_runs_that_cannot_be_read_are_an_error(self):
        land, worktree = self.world()
        publish(land, "notes.txt", "x\n")  # no answer is registered for the new tip's check runs

        status, answer = self.main(land, self.head_of(land, worktree))

        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


if __name__ == "__main__":
    unittest.main()
