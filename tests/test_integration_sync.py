"""`issue-setup integration-sync` (issue 2301): a continued verification takes the integration branch in, over a real git
project with a local bare origin."""

from __future__ import annotations

import unittest
from pathlib import Path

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

    def test_a_conflicting_merge_is_aborted_and_names_the_gap_and_the_files(self):
        w = self.w
        before = w.commit("shared.txt", "own\n", "own change")
        w.advance_main("shared.txt", "main", commits=1)

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"], answer["files"]), (0, "behind", 1, ["shared.txt"]), answer)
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

    RECORD = "docs/areas/console/adr"
    MOVE = "Renumbered ADR-console-134 to ADR-console-135 after taking in main."

    def last_commit(self) -> tuple[str, list[str]]:
        """(subject, sorted paths) of the commit at HEAD."""
        subject = self.w.worktree_git("log", "-1", "--format=%s").stdout.strip()
        paths = self.w.worktree_git("show", "--name-only", "--no-renames", "--format=").stdout.split()
        return subject, sorted(paths)

    def test_a_record_main_now_also_numbers_is_renumbered_in_one_commit_and_reported(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["head"]), (0, "merged", w.head()), answer)
        self.assertEqual(self.last_commit(), ("Renumber ADR-console-134 to ADR-console-135 after taking in main",
                                              [f"{self.RECORD}/134-b.md", f"{self.RECORD}/135-b.md", "docs/guides/cite.md"]))
        self.assertEqual(w.worktree_git("log", "-2", "--format=%s").stdout.splitlines()[1],
                         "Merge origin/main into issue-7-the-change")
        self.assertEqual(answer["renumbered"], [{"from": "ADR-console-134", "to": "ADR-console-135", "commit": w.head(),
                                                 "record": f"{self.RECORD}/135-b.md"}])
        self.assertEqual(answer["report"], self.MOVE)
        self.assertIn(self.MOVE.rstrip("."), answer["detail"])
        self.assertEqual((w.worktree / "docs/guides/cite.md").read_text(encoding="utf-8"), "See ADR-console-135.\n")
        self.assertTrue((w.worktree / self.RECORD / "135-b.md").read_text(encoding="utf-8").startswith("# ADR-console-135 "))
        self.assertEqual(self.porcelain(), "")

    def test_a_branch_already_renumbered_reads_no_collision_on_its_next_sync(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b")
        w.sync(w.unstacked)
        before = w.head()

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], w.head()), (0, "current", before), answer)
        self.assertNotIn("renumbered", answer)

    def test_a_run_cut_after_the_merge_renumbers_on_its_next_current_answer(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b")
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["report"]), (0, "current", self.MOVE), answer)
        self.assertEqual(answer["head"], w.head())
        self.assertEqual(self.last_commit()[0], "Renumber ADR-console-134 to ADR-console-135 after taking in main")

    def test_a_published_record_and_one_at_the_merge_base_keep_their_numbers(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(140, "b")  # a number main does not use
        before = w.head()
        w.worktree_git("fetch", "origin")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"]), (0, "merged"), answer)
        self.assertNotIn("renumbered", answer)
        self.assertEqual(w.worktree_git("rev-list", "--count", f"{before}..HEAD").stdout.strip(), "2")  # main's and the merge
        self.assertEqual(self.last_commit()[0], "Merge origin/main into issue-7-the-change")
        for name in ("134-a.md", "140-b.md"):
            self.assertTrue((w.worktree / self.RECORD / name).is_file(), name)

    def test_a_renumber_the_tool_refuses_is_an_error_naming_its_reason_and_commits_nothing(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b", header="# ADR-console-999 — b\n\nThe b decision.\n")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "renumber_refused"), answer)
        self.assertEqual(len(answer["named"]), 1)
        self.assertEqual(answer["named"][0]["finding"], "docs/areas/console/adr/134-b.md shares its number with a record main holds")
        self.assertIn("adr-number refused: header_mismatch (", answer["named"][0]["restates"])
        self.assertEqual(self.last_commit()[0], "Merge origin/main into issue-7-the-change")
        self.assertEqual(self.porcelain(), "")

    def test_a_conflicting_merge_renumbers_nothing(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.advance_main("shared.txt", "main")
        w.branch_adds_record(134, "b")
        before = w.commit("shared.txt", "own\n", "own change")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "behind", ["shared.txt"]), answer)
        self.assertNotIn("renumbered", answer)
        self.assertEqual(w.head(), before)
        self.assertTrue((w.worktree / self.RECORD / "134-b.md").is_file())

    def test_an_untracked_draft_is_seen_whatever_status_shows_untracked_files_as(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b")
        w.worktree_git("config", "status.showUntrackedFiles", "no")
        draft = w.worktree / "docs" / "draft.md"
        draft.write_text("A draft citing ADR-console-134.\n", encoding="utf-8")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "renumber_refused"), answer)
        self.assertIn("uncommitted", answer["named"][0]["restates"])
        self.assertEqual(draft.read_text(encoding="utf-8"), "A draft citing ADR-console-134.\n")
        self.assertEqual(self.last_commit()[0], "Merge origin/main into issue-7-the-change")  # nothing renumbered

    def test_a_refusal_after_one_record_moved_commits_nothing_and_the_retry_reports_both_moves(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.main_adds_record(135, "c")
        w.branch_adds_record(134, "b")
        w.branch_adds_record(135, "d", cited_in="docs/guides/other.md", header="# ADR-console-999 \u2014 d\n\nThe d decision.\n")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["error"]), (1, "renumber_refused"), answer)
        self.assertEqual(self.last_commit()[0], "Merge origin/main into issue-7-the-change")  # the first move is taken back
        self.assertEqual(self.porcelain(), "")
        self.assertTrue((w.worktree / self.RECORD / "134-b.md").is_file())
        (w.worktree / self.RECORD / "135-d.md").write_text("# ADR-console-135 \u2014 d\n\nThe d decision.\n", encoding="utf-8")
        w.worktree_git("add", "-A")
        w.worktree_git("commit", "-m", "fix the header")

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"]), (0, "current"), answer)
        self.assertEqual(answer["report"], "Renumbered ADR-console-134 to ADR-console-136 after taking in main. "
                                           "Renumbered ADR-console-135 to ADR-console-137 after taking in main.")

    def test_a_renumber_commit_a_cut_run_never_reported_is_reported_on_the_next_answer(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b")
        w.sync(w.unstacked)  # the run is cut here: its answer is never stored
        before = w.head()

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["report"]), (0, "current", self.MOVE), answer)
        self.assertNotIn("renumbered", answer)
        self.assertEqual(w.head(), before)

    def test_a_commit_that_fails_restores_the_tree_and_a_retry_renumbers(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b")
        hook = Path(w.worktree_git("rev-parse", "--git-common-dir").stdout.strip())
        hook = (hook if hook.is_absolute() else w.worktree / hook) / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["error"]), (1, "renumber_refused"), answer)
        self.assertIn("hook says no", answer["named"][0]["restates"])
        self.assertEqual(self.last_commit()[0], "Merge origin/main into issue-7-the-change")
        self.assertEqual(self.porcelain(), "")
        self.assertTrue((w.worktree / self.RECORD / "134-b.md").is_file())
        hook.unlink()

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["report"]), (0, "current", self.MOVE), answer)

    def test_a_merge_the_owner_has_in_progress_is_never_concluded_by_a_renumber(self):
        w = self.w
        w.main_adds_record(134, "a")
        w.branch_adds_record(134, "b")
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        w.commit("shared.txt", "own\n", "own shared")
        w.worktree_git("checkout", "-q", "-b", "side", w.base)
        w.commit("shared.txt", "side\n", "side shared")
        w.worktree_git("checkout", "-q", w.BRANCH)
        w.worktree_git("merge", "--no-ff", "--no-edit", "side", check=False)
        w.worktree_git("checkout", "--ours", "shared.txt")
        w.worktree_git("add", "shared.txt")
        self.assertEqual(self.porcelain(), "")
        self.assertTrue(self.merge_head())
        before = w.head()

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["error"]), (1, "renumber_refused"), answer)
        self.assertIn("has a merge in progress", answer["named"][0]["restates"])
        self.assertTrue(self.merge_head())
        self.assertEqual(w.head(), before)

    def test_a_branch_that_holds_the_integration_tip_answers_current_and_commits_nothing(self):
        w = self.w
        before = w.head()

        code, answer = w.sync(w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "current", 0), answer)
        self.assertEqual(w.head(), before)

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
