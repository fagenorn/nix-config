"""`issue-setup integration-sync` (issue 2301): a continued verification takes the integration branch in, over a real git
project with a local bare origin."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import fail_proof, land_tally, main_merge
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld

TIER = "integration"  # the command runs in process over a real git project with a local bare origin

setUpModule = install_platform_manifest_in_environ


class IntegrationSyncTest(unittest.TestCase):
    def setUp(self):
        self.w = SyncWorld(self)

    def porcelain(self) -> str:
        return self.w.worktree_git("status", "--porcelain").stdout.strip()

    def merge_head(self) -> bool:
        return self.w.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0

    def test_a_branch_behind_the_integration_branch_is_merged_up_to_it_and_counts_the_gap(self):
        w = self.w
        tip = w.advance_main("main.txt", "main", commits=2)

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "merged", 2), answer)
        self.assertEqual(w.worktree_git("merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode, 0)
        self.assertEqual(answer["head"], w.head())
        self.assertEqual(w.worktree_git("log", "-1", "--format=%s").stdout.strip(),
                         "Merge origin/main into issue-7-the-change")
        self.assertEqual(self.porcelain(), "")

    def test_the_sync_does_not_judge_the_merge_it_makes(self):
        w = self.w
        holder = w.delivery()
        w.advance_main("main.txt", "main")
        argv = ["integration-sync", "--holder", holder, "--issue", str(w.ISSUE), "--branch", w.BRANCH,
                "--worktree-path", str(w.worktree)]

        code, answer = w.run(argv)  # not `w.sync`, which records the answer the engine records

        self.assertEqual((code, answer["verdict"]), (0, "merged"), answer)  # never `conflict`: the merge is this run's own

        w.recorded(holder, ("continue-sync", 1, "merged", answer), run="root")
        code, again = w.run(argv)

        self.assertEqual((code, again["verdict"]), (0, "current"), again)

    def test_a_conflicting_merge_is_aborted_and_names_the_gap_and_the_files(self):
        w = self.w
        before = w.commit("shared.txt", "own\n", "own change")
        tip = w.advance_main("shared.txt", "main", commits=1)

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"], answer["files"]), (0, "conflict", 1, ["shared.txt"]), answer)
        self.assertEqual(answer["tip"], tip)
        self.assertEqual(w.head(), before)
        self.assertEqual(self.porcelain(), "")
        self.assertFalse(self.merge_head())
        self.assertEqual(answer["named"], [{"finding": "the branch is 1 commit behind origin/main",
                                            "restates": "merging origin/main conflicts in shared.txt"}])
        self.assertTrue(answer["detail"].startswith("the branch is 1 commit behind origin/main; "), answer["detail"])

    def test_a_merge_in_progress_is_left_as_it_is_and_reads_behind(self):
        w = self.w
        w.commit("shared.txt", "own\n", "own change")
        w.advance_main("shared.txt", "main", commits=1)
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "origin/main", check=False)
        (w.worktree / "shared.txt").write_text("half resolved\n", encoding="utf-8")
        self.assertTrue(self.merge_head())

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "behind", 1), answer)
        self.assertEqual(answer["files"], [])
        self.assertTrue(self.merge_head())
        self.assertEqual((w.worktree / "shared.txt").read_text(encoding="utf-8"), "half resolved\n")
        self.assertIn("merge is already in progress", answer["named"][0]["restates"])

    def test_a_branch_that_holds_the_integration_tip_answers_current_and_commits_nothing(self):
        w = self.w
        before = w.head()

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "current", 0), answer)
        self.assertEqual(w.head(), before)

    def test_a_tip_another_process_took_in_after_the_count_is_judged_and_never_recorded_as_merged_with_no_head(self):
        w = self.w
        holder = w.delivery()
        w.advance_main("main.txt", "main")
        real = fail_proof.sync_branch

        def taken_first(root, branch, integration):  # a person merges the tip in between the behind count and the sync
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
            return real(root, branch, integration)

        with mock.patch.object(fail_proof, "sync_branch", taken_first):
            code, answer = w.sync(holder)

        merge = w.head()
        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "held", merge), answer)
        self.assertNotIn("head", answer)
        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                   ("held", 1, "kept", {"verdict": "kept", "files": [], "named": []}))
        land_tally.merge_reviews(holder)  # every ledger read still reads

    def test_a_tip_taken_in_after_the_count_by_a_merge_the_run_recorded_answers_current(self):
        w = self.w
        holder = w.delivery()
        w.advance_main("main.txt", "main")
        real = fail_proof.sync_branch

        def taken_first(root, branch, integration):
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
            w.recorded(holder, ("continue-sync", 1, "merged", {"verdict": "merged", "head": w.head()}), run="root")
            return real(root, branch, integration)

        with mock.patch.object(fail_proof, "sync_branch", taken_first):
            code, answer = w.sync(holder)

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "current", 0), answer)
        self.assertNotIn("head", answer)

    def test_a_stacked_run_answers_stacked_and_merges_nothing(self):
        w = self.w
        holder = w.stacked()
        w.advance_main("main.txt", "main")
        before = w.head()

        code, answer = w.sync(holder)

        self.assertEqual((code, answer["verdict"], answer["blocker"]), (0, "stacked", 41), answer)
        self.assertEqual(w.head(), before)

    def test_a_branch_that_holds_a_merge_no_landing_review_passed_answers_unreviewed_and_fetches_nothing(self):
        w = self.w
        merge = w.merged_main()
        holder = w.refused(merge)
        w.advance_main("later.txt", "later")
        tracking = w.worktree_git("rev-parse", "refs/remotes/origin/main").stdout.strip()

        code, answer = w.sync(holder)

        finding = f"the branch holds merge {merge}, which no landing review passed"
        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", merge), answer)
        self.assertEqual(w.head(), merge)
        self.assertEqual(w.worktree_git("rev-parse", "refs/remotes/origin/main").stdout.strip(), tracking)
        self.assertEqual(answer["named"], [{"finding": finding,
                                            "restates": "a refused merge review: no head that holds it lands"}])
        self.assertEqual(answer["detail"], f"{finding}; reset the branch off it or resolve the merge again, then continue")

    def test_a_stacked_run_that_holds_such_a_merge_answers_unreviewed(self):
        w = self.w
        holder = w.stacked()
        merge = w.merged_main()
        w.refused(merge, root=w.runs.root / holder.partition("/")[2])

        code, answer = w.sync(holder)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", merge), answer)

    def test_a_branch_reset_off_the_refused_merge_takes_main_in_as_before(self):
        w = self.w
        merge = w.merged_main()
        holder = w.refused(merge)
        w.worktree_git("reset", "--hard", f"{merge}^1")
        w.advance_main("later.txt", "later")

        code, answer = w.sync(holder)

        self.assertEqual((code, answer["verdict"]), (0, "merged"), answer)

    def test_a_refused_merge_that_git_pruned_is_held_by_nothing_and_the_sync_goes_on(self):
        w = self.w
        merge = w.merged_main()
        holder = w.refused(merge)
        w.worktree_git("reset", "--hard", f"{merge}^1")  # the owner's recovery: the branch no longer holds the merge
        w.worktree_git("reflog", "expire", "--expire=now", "--all")
        w.worktree_git("gc", "--prune=now", "--quiet")
        gone = w.worktree_git("rev-parse", "--verify", "--quiet", f"{merge}^{{commit}}", check=False)
        self.assertEqual(gone.returncode, 1, "the fixture must have pruned the merge")
        w.advance_main("later.txt", "later")

        code, answer = w.sync(holder)

        self.assertEqual((code, answer["verdict"]), (0, "merged"), answer)

    def test_a_later_refusal_never_hides_an_earlier_one_the_branch_is_restored_to(self):
        w = self.w
        first = w.merged_main()
        holder = w.refused(first)
        w.worktree_git("reset", "--hard", f"{first}^1")  # off the first merge
        w.advance_main("other.txt", "other")
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        second = w.head()
        w.refused(second, root=w.runs.root / holder.partition("/")[2], visit=2)  # a replacement merge, refused too
        w.worktree_git("reset", "--hard", first)  # back to the first, whose refusal no pass settled

        code, answer = w.sync(holder)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", first), answer)
        self.assertEqual(w.head(), first)

    def test_a_holder_with_no_run_is_an_error_and_nothing_is_fetched(self):
        w = self.w
        w.advance_main("main.txt", "main")
        before = w.head()

        code, answer = w.sync("host-a/no-such-run")

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "no_run"), answer)
        self.assertEqual(w.head(), before)

    def test_a_failed_fetch_is_an_error(self):
        w = self.w
        w.git("remote", "set-url", "origin", f"{w.world.home}/no-such-origin")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"]), (1, "error"), answer)


    def test_a_branch_holding_a_merge_of_main_no_review_read_answers_held_before_any_fetch_even_stacked(self):
        w = self.w
        merge = w.merged_main()
        holder = w.stacked()  # its recorded head is the base, below the merge; its delivery accepts nothing
        w.advance_main("later.txt", "later")
        w.git("remote", "set-url", "origin", f"{w.world.home}/no-such-origin")  # a fetch would fail
        tracking = w.worktree_git("rev-parse", "refs/remotes/origin/main").stdout.strip()

        code, answer = w.sync(holder)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["since"]),
                         (0, "held", merge, w.git("rev-parse", f"{merge}^1")), answer)
        self.assertEqual(answer["named"],
                         main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unreviewed"), "main"))
        self.assertEqual(w.worktree_git("rev-parse", "refs/remotes/origin/main").stdout.strip(), tracking)
        self.assertEqual(w.head(), merge)

    def test_a_merge_of_a_main_tip_the_tracking_ref_did_not_hold_answers_held_after_the_fetch(self):
        w = self.w
        w.git("config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        w.commit("shared.txt", "own\n", "own change")
        w.advance_main("shared.txt", "main\n")
        w.worktree_git("fetch", "origin", "refs/heads/main")  # into FETCH_HEAD only: the tracking ref stays stale
        w.worktree_git("merge", "--no-ff", "-m", "Merge main", "FETCH_HEAD", check=False)
        (w.worktree / "shared.txt").write_text("settled\n", encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        merge = w.head()
        self.assertEqual(w.git("rev-parse", "origin/main"), w.base)

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["since"]),
                         (0, "held", merge, w.git("rev-parse", f"{merge}^1")), answer)
        self.assertEqual((answer["tip"], w.head()), (w.git("rev-parse", "origin/main"), merge))

    def test_a_branch_whose_merges_of_main_a_review_accepted_syncs_as_before(self):
        w = self.w
        merge = w.merged_main()

        code, answer = w.sync(w.delivery((merge, merge, "kept")))

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "current", 0), answer)

    def test_a_refused_or_imported_merge_answers_unreviewed_and_names_it(self):
        with self.subTest("refused"):
            merge = self.w.merged_main()
            holder = self.w.delivery((merge, merge, "one-sided"))

            code, answer = self.w.sync(holder)

            finding = f"the branch holds merge {merge}, which no landing review passed"
            self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", merge), answer)
            self.assertEqual(answer["named"], land_tally.refusal_named(merge))
            self.assertEqual(answer["detail"],
                             f"{finding}; reset the branch off it or resolve the merge again, then continue")
        with self.subTest("imported"):
            self.w = w = SyncWorld(self)
            w.worktree_git("switch", "-c", "lane")
            w.advance_main("other.txt", "x\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
            lane = w.head()
            w.commit("slice.txt", "slice\n", "the slice")
            w.worktree_git("switch", w.BRANCH)
            w.worktree_git("merge", "--no-ff", "-m", "Merge slice 1 of issue 7", "lane")

            code, answer = w.sync(w.unstacked)

            named = main_merge.standing_named(main_merge.Standing("unreviewed", lane, "imported"), "main")
            self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["named"]),
                             (0, "unreviewed", lane, named), answer)
            self.assertEqual(answer["detail"],
                             f"{named[0]['finding']}; reset the branch off it or resolve the merge again, then continue")

    def test_a_mergeoptions_of_no_commit_still_commits_the_merge(self):
        w = self.w
        tip = w.advance_main("main.txt", "main")
        w.git("config", f"branch.{w.BRANCH}.mergeOptions", "--no-commit")
        before = w.head()

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"]), (0, "merged"), answer)
        self.assertFalse(self.merge_head())
        self.assertNotEqual(w.head(), before)
        self.assertEqual(answer["head"], w.head())
        self.assertEqual(w.worktree_git("merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode, 0)

    def test_a_restricted_fetch_refspec_still_takes_the_remote_integration_tip_in(self):
        w = self.w
        w.git("config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        tip = w.advance_main("main.txt", "main")
        self.assertNotEqual(w.git("rev-parse", "origin/main"), tip)  # the tracking ref is stale before the command

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "merged", 1), answer)
        self.assertEqual(w.worktree_git("merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode, 0)

    def test_a_worktree_on_another_branch_is_an_error_and_nothing_is_fetched_or_merged(self):
        w = self.w
        w.advance_main("main.txt", "main")
        w.worktree_git("switch", "-c", "elsewhere")
        before, tracking, issue = w.head(), w.git("rev-parse", "origin/main"), w.git("rev-parse", f"refs/heads/{w.BRANCH}")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"]), (1, "error"), answer)
        self.assertEqual((w.head(), w.git("rev-parse", "origin/main")), (before, tracking))
        self.assertEqual(w.git("rev-parse", f"refs/heads/{w.BRANCH}"), issue)
        self.assertFalse(self.merge_head())

    def test_an_ignored_local_file_at_a_path_main_adds_is_never_overwritten(self):
        w = self.w
        before = w.head()
        w.advance_main("secret.txt", "from main\n")
        (Path(w.root) / ".git" / "info" / "exclude").write_text("secret.txt\n", encoding="utf-8")
        (w.worktree / "secret.txt").write_text("only copy\n", encoding="utf-8")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "behind", 1), answer)
        self.assertIn("secret.txt", answer["named"][0]["restates"])
        self.assertEqual((w.worktree / "secret.txt").read_text(encoding="utf-8"), "only copy\n")
        self.assertEqual(w.head(), before)
        self.assertFalse(self.merge_head())


if __name__ == "__main__":
    unittest.main()
