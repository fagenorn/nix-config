"""Contract tests for the `main` reading of `landing` (issue 1999, ADR-delivery-033): is the integration branch red?

Their world (`LandingWorld`) and helpers stay in `tests/test_landing_on_dotnet.py`; the expected answers are the ones the
reading's own docstring states, over check runs the fake forge serves per commit of `origin/main`.
"""

from __future__ import annotations

import argparse
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import closing, landing

from .test_landing_on_dotnet import SLUG, LandingWorld, commit_text, publish

TIER = "integration"  # every case builds a repository and a worktree


PROTECTION = ".github/branch-protection.json"
APP = 15368  # the GitHub Actions app, the one the committed protection names for each required context


def run(conclusion: str, status: str = "completed", at: int = 5, name: str = "Fixture Checks", app: int | None = None) -> dict:
    """A check run of the REST listing that completed at minute `at` of 2026-11-06 09:00, made by app `app`."""
    made = {"name": name, "status": status, "conclusion": conclusion,
            "started_at": "2026-11-06T09:00:00Z", "completed_at": f"2026-11-06T09:{at:02d}:00Z"}
    return made if app is None else {**made, "app": {"id": app}}


def protection(*contexts: str, app_id: int = APP) -> str:
    """A committed branch protection that requires `contexts`, each of the app `app_id`."""
    return json.dumps({"required_status_checks": {"strict": False, "checks": [
        {"context": context, "app_id": app_id} for context in contexts]}})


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

    def test_fresh_given_the_repository_and_the_head_reads_main_first_and_answers_red_with_the_failing_check(self):
        land, worktree = self.world()
        tip = publish(land, "notes.txt", "x\n")
        head = self.head_of(land, worktree)
        self.serve(land, {tip: [run("failure")]})

        status, answer = land.call("fresh", "--worktree-path", str(worktree), "--integration-branch", "main",
                                   "--repo", SLUG, "--pr", "7", "--holder", "host-a/none",
                                   "--repo-root", str(land.fixture.root), "--head", head)

        self.assertEqual((status, answer), (0, {"verdict": "red", "failing": ["Fixture Checks"], "commit": tip}))

    def test_a_contract_that_declares_no_required_check_judges_main_by_the_committed_branch_protection(self):
        land, worktree = self.world(required_checks=[])
        tip = publish(land, PROTECTION, protection("Fixture Checks"))
        head = self.head_of(land, worktree)
        self.serve(land, {tip: [run("failure", app=APP)]})
        self.assertEqual(self.main(land, head), (0, {"verdict": "red", "failing": ["Fixture Checks"], "commit": tip}))

        self.serve(land, {tip: [run("success", app=APP)]})
        self.assertEqual(self.main(land, head)[1], {"verdict": "green"})

        with mock.patch.dict(os.environ, land.env):  # the close-out's push run reads the same checks
            self.serve(land, {tip: [run("failure", app=APP)]})
            self.assertEqual(landing.push_run(str(land.fixture.root), SLUG, tip, "main"), ("red", ["Fixture Checks"]))
            self.serve(land, {tip: []})
            self.assertEqual(landing.push_run(str(land.fixture.root), SLUG, tip, "main"), ("pending", []))

    def test_a_later_success_of_another_app_does_not_mask_the_failure_of_the_required_apps_check(self):
        land, worktree = self.world()
        tip = publish(land, PROTECTION, protection("Fixture Checks"))
        head = self.head_of(land, worktree)
        self.serve(land, {tip: [run("failure", at=1, app=APP), run("success", at=9, app=4242)]})
        self.assertEqual(self.main(land, head)[1], {"verdict": "red", "failing": ["Fixture Checks"], "commit": tip})

        self.serve(land, {tip: [run("success", at=1, app=APP), run("failure", at=9, app=4242)]})
        self.assertEqual(self.main(land, head)[1], {"verdict": "green"})

        self.serve(land, {tip: [run("success", at=9, app=4242)]})  # only another app ran it: the required one has not
        self.assertEqual(self.main(land, head)[1], {"verdict": "green"})

    def test_a_red_push_run_of_the_merge_commit_is_superseded_by_a_later_commits_passing_runs_and_by_nothing_less(self):
        land, worktree = self.world()
        merge = publish(land, "merged.txt", "x\n")
        self.serve(land, {merge: [run("failure", at=1)]})
        asked = argparse.Namespace(repo_root=str(land.fixture.root), repo=SLUG, integration_branch="main",
                                   merge_commit=merge)
        with mock.patch.dict(os.environ, land.env):
            red = closing.main_run(asked)
            self.assertEqual((red["verdict"], red["failing"], red["commit"]), ("red", ["Fixture Checks"], merge))

            fix = publish(land, "fix.txt", "y\n")
            self.serve(land, {merge: [run("failure", at=1)], fix: [run("", status="in_progress")]})
            self.assertEqual(closing.main_run(asked)["verdict"], "red")  # the fix has not completed: still red

            self.serve(land, {merge: [run("failure", at=1)], fix: [run("success", at=9)]})
            self.assertEqual(closing.main_run(asked), {"verdict": "green", "commit": merge})

    def test_check_runs_that_cannot_be_read_are_an_error(self):
        land, worktree = self.world()
        publish(land, "notes.txt", "x\n")  # no answer is registered for the new tip's check runs

        status, answer = self.main(land, self.head_of(land, worktree))

        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


if __name__ == "__main__":
    unittest.main()
