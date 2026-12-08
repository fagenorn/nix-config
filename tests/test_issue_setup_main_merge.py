"""`issue-setup main-conflict`, `merge-sides` and `merge-unsettled` (issue 2368): what a branch's conflict with the
integration branch is, whether a merge resolution kept one side whole, and whether an unsettled merge was left or
aborted, over a real git project with a local bare origin."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, land_tally, main_merge
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld

TIER = "integration"  # the commands run in process over a real git project with a local bare origin

setUpModule = install_platform_manifest_in_environ

MERGE_MESSAGE = "Merge pull request #41 from o/teach-b\n\nTeach b"
UNREVIEWED = "a merge of the integration branch no review accepted: no head that holds it lands"


class MainMergeTest(unittest.TestCase):
    def setUp(self):
        self.w = SyncWorld(self)

    def conflicting(self, message: str | None = MERGE_MESSAGE) -> str:
        """The fixture: the base file, the branch's change to line 1, main's change to line 2 (adjacent lines conflict)."""
        w = self.w
        w.advance_main("shared.txt", "a\nb\n")
        w.worktree_git("fetch", "origin", "+refs/heads/main:refs/remotes/origin/main")
        w.worktree_git("rebase", "origin/main")  # the branch holds no merge of main
        w.commit("shared.txt", "A\nb\n", "own change")
        return w.advance_main("shared.txt", "a\nB\n", message=message)

    def conflict(self, *extra: str) -> tuple[int, dict]:
        w = self.w
        return w.run(["main-conflict", "--worktree-path", str(w.worktree), "--branch", w.BRANCH, *extra])

    def porcelain(self) -> str:
        return self.w.worktree_git("status", "--porcelain").stdout.strip()

    def merge_head(self) -> bool:
        return self.w.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0

    def tracking(self) -> str:
        return self.w.worktree_git("rev-parse", "refs/remotes/origin/main").stdout.strip()

    def merge_into_worktree(self) -> None:
        self.w.worktree_git("fetch", "origin")
        self.w.worktree_git("merge", "--no-ff", "origin/main", check=False)

    def resolve_with(self, side: str) -> str:
        """Merge origin/main into the worktree and settle `shared.txt` to one side whole; the merge commit."""
        self.merge_into_worktree()
        self.w.worktree_git("checkout", f"--{side}", "shared.txt")
        self.w.worktree_git("add", "shared.txt")
        self.w.worktree_git("commit", "--no-edit")
        return self.w.head()

    def sides(self, merge_commit: str) -> tuple[int, dict]:
        w = self.w
        return w.run(["merge-sides", "--worktree-path", str(w.worktree), "--integration-branch", "main",
                      "--merge-commit", merge_commit])

    def unsettled(self, head: str, notes: str, files: list[str] | None = None, tip: str = "") -> tuple[int, dict]:
        w = self.w
        return w.run(["merge-unsettled", "--worktree-path", str(w.worktree), "--head", head,
                      "--files", json.dumps(files if files is not None else ["shared.txt"]), "--notes", notes,
                      *(["--tip", tip] if tip else [])])

    def builders_merge(self) -> str:
        """The merge `prove-resolve.md` has the builder start, left open and conflicted; the tip it merges."""
        w = self.w
        w.worktree_git("fetch", "origin")
        tip = w.git("rev-parse", "origin/main")
        w.worktree_git("merge", "--no-ff", "--no-commit", "-m", main_merge.RESOLVE_MESSAGE.format(tip=tip), tip, check=False)
        return tip

    def test_main_conflict_names_the_files_the_tip_and_the_pull_requests_that_touched_each_file(self):
        w = self.w
        self.conflicting()
        before = w.head()

        code, answer = self.conflict()

        tip = w.git("rev-parse", "origin/main")
        self.assertEqual((code, answer["verdict"]), (0, "conflict"), answer)
        self.assertEqual(answer["files"], ["shared.txt"])
        self.assertEqual(answer["tip"], tip)
        self.assertEqual(answer["head"], before)
        self.assertEqual(w.head(), before)
        self.assertEqual(answer["integration_branch"], "main")
        self.assertEqual(answer["intent"], [{"file": "shared.txt",
                                             "pulls": [{"number": 41, "commit": tip, "title": "Teach b"}]}])
        self.assertEqual(answer["named"], [{"finding": "shared.txt",
                                            "restates": f"a file that conflicts with origin/main at {tip[:12]}"}])
        self.assertEqual(self.porcelain(), "")
        self.assertFalse(self.merge_head())

    def test_main_conflict_with_a_given_tip_merges_nothing_and_fetches_nothing(self):
        w = self.w
        w.git("config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")  # a push then leaves the ref
        self.conflicting()
        w.worktree_git("fetch", "origin", "+refs/heads/main:refs/remotes/origin/main")
        first = self.tracking()
        w.advance_main("other.txt", "x\n")  # origin moves, and is not fetched
        self.assertNotEqual(w.worktree_git("ls-remote", "origin", "refs/heads/main").stdout.split()[0], first)

        code, answer = self.conflict("--tip", first)

        self.assertEqual((code, answer["verdict"]), (0, "conflict"), answer)
        self.assertEqual(answer["tip"], first)
        self.assertEqual(answer["files"], ["shared.txt"])
        self.assertEqual(self.tracking(), first)

    def test_main_conflict_answers_clean_or_current_with_empty_files(self):
        w = self.w
        w.advance_main("shared.txt", "a\nb\n")
        w.sync(w.unstacked)
        w.advance_main("shared.txt", "a\nB\n")

        code, answer = self.conflict("--holder", w.unstacked)  # the holder whose syncs made the merges in HEAD

        self.assertEqual((code, answer["verdict"], answer["files"], answer["named"], answer["intent"]),
                         (0, "clean", [], [], []), answer)

        w.sync(w.unstacked)
        code, answer = self.conflict("--holder", w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["files"], answer["named"], answer["intent"]),
                         (0, "current", [], [], []), answer)

    def test_main_conflict_answers_resolved_when_head_holds_a_hand_resolved_merge_and_main_moved_cleanly(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")  # the builder's merge of main, settled to the branch's whole file
        before = w.head()
        tip = w.advance_main("other.txt", "x\n")  # main moves on in a file the branch never touched

        code, answer = self.conflict("--holder", w.delivery())

        self.assertEqual((code, answer["verdict"], answer["files"], answer["tip"]), (0, "resolved", [], tip), answer)
        self.assertEqual(answer["since"], w.git("rev-parse", f"{merge}^1"))  # merge-of reads the merge from its first parent
        self.assertEqual(answer["head"], before)
        self.assertEqual(w.head(), before)
        self.assertEqual(self.porcelain(), "")

    def test_main_conflict_names_a_held_resolution_no_review_has_passed_when_head_holds_main_or_main_moved_cleanly(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")
        for moved in (False, True):
            with self.subTest(main_moved_cleanly=moved):
                if moved:
                    w.advance_main("other.txt", "x\n")
                code, answer = self.conflict("--holder", w.unstacked)
                self.assertEqual((code, answer["verdict"]), (0, "resolved" if moved else "current"), answer)
                self.assertEqual(answer["since"], w.git(f"rev-parse", f"{merge}^1"))
                self.assertEqual([each["restates"] for each in answer["named"]], [UNREVIEWED])
        code, answer = self.conflict("--holder", w.delivery((merge, merge, "kept")))
        self.assertEqual((code, answer["named"]), (0, []), answer)  # a passed resolution is named no more

    def test_integration_sync_does_not_answer_current_or_merged_for_a_held_resolution_no_review_has_passed(self):
        for moved in (False, True):
            with self.subTest(main_moved_cleanly=moved):
                self.w = w = SyncWorld(self)
                self.conflicting()
                merge = self.resolve_with("ours")  # a one-sided M1: no review of the run accepted it
                tip = w.advance_main("other.txt", "x\n") if moved else w.git("rev-parse", "origin/main")

                code, answer = w.sync(w.delivery())

                self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["since"]),
                                 (0, "held", merge, w.git("rev-parse", f"{merge}^1")), answer)
                self.assertEqual([each["restates"] for each in answer["named"]], [UNREVIEWED])
                # the head the run had is judged before the command's own merge, which a standing merge leaves unmade
                self.assertEqual(w.worktree_git("merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode,
                                 1 if moved else 0)

    def test_integration_sync_answers_current_or_merged_once_a_review_passed_the_resolution(self):
        for moved, verdict in ((False, "current"), (True, "merged")):
            with self.subTest(main_moved_cleanly=moved):
                self.w = w = SyncWorld(self)
                self.conflicting()
                merge = self.resolve_with("ours")
                if moved:
                    w.advance_main("other.txt", "x\n")

                code, answer = w.sync(w.delivery((merge, merge, "kept")))

                self.assertEqual((code, answer["verdict"]), (0, verdict), answer)

    def test_main_conflict_reads_a_held_resolution_from_its_first_parent_when_main_moves_with_a_conflicting_change(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")  # a one-sided resolution no review has passed
        before = w.head()
        tip = w.advance_main("shared.txt", "a\nB2\n")  # main moves again, in a way that conflicts with the resolution

        code, answer = self.conflict("--holder", w.delivery())

        self.assertEqual((code, answer["verdict"], answer["files"], answer["tip"]), (0, "conflict", ["shared.txt"], tip), answer)
        self.assertEqual(answer["since"], w.git("rev-parse", f"{merge}^1"))  # the review reads the held merge too
        self.assertEqual(answer["head"], before)

    def two_merges(self) -> tuple[str, str]:
        """A held one-sided merge M1, then main conflicts again and the builder's M2 settles that conflict on top of it."""
        w = self.w
        self.conflicting()
        first = self.resolve_with("ours")
        w.advance_main("shared.txt", "a\nB2\n")
        self.merge_into_worktree()
        (w.worktree / "shared.txt").write_text("A\nB2\n", encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        return first, w.head()

    def test_main_conflict_reads_every_merge_of_the_integration_branch_since_the_last_pass_not_only_the_latest(self):
        for step, move, verdict in (("main moved cleanly", ("other.txt", "x\n"), "resolved"),
                                    ("main moved with a conflict", ("shared.txt", "a\nB3\n"), "conflict"),
                                    ("main did not move", None, "current")):
            with self.subTest(step):
                self.w = w = SyncWorld(self)
                first, second = self.two_merges()
                before = w.head()
                self.assertEqual(w.git("rev-parse", f"{second}^1"), first)  # M2 sits on the held M1
                if move:
                    w.advance_main(*move)
                code, answer = self.conflict("--holder", w.delivery())
                self.assertEqual((code, answer["verdict"]), (0, verdict), answer)
                self.assertEqual(answer["since"], w.git("rev-parse", f"{first}^1"))  # from before M1, not from M2's parent
                self.assertEqual(answer["head"], before)

    def test_main_conflict_starts_after_the_head_a_passed_review_recorded_and_ignores_one_that_did_not_pass(self):
        w = self.w
        first, second = self.two_merges()
        w.advance_main("other.txt", "x\n")
        before_first = w.git("rev-parse", f"{first}^1")
        head = w.head()
        for reads, verdict, since, why in (
                ([(first, second, "kept")], "clean", second, "the review passed everything in HEAD"),
                ([(first, first, "kept")], "resolved", first, "the review passed M1 only, so M2 is still under review"),
                ([(first, second, "one-sided")], "unreviewed", head, "a refused review passed nothing and refuses"),
                ([("f" * 40, "f" * 40, "kept")], "resolved", before_first, "a pass at a head the branch does not hold"),
                ([(first, first, "kept"), (second, second, "one-sided")], "unreviewed", head,
                 "a later refused read refuses the merge it read")):
            with self.subTest(why):
                code, answer = self.conflict("--holder", w.delivery(*reads))
                self.assertEqual((code, answer["verdict"], answer["since"]), (0, verdict, since), answer)

    def test_main_conflict_reads_a_conflict_with_no_held_resolution_from_head(self):
        w = self.w
        self.conflicting()

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"], answer["since"]), (0, "conflict", w.head()), answer)

    def test_main_conflict_starts_since_at_the_first_parent_of_an_unreviewed_merge_and_names_it(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")
        w.advance_main("other.txt", "x\n")
        with self.subTest("with a holder"):
            code, answer = self.conflict("--holder", w.delivery())

            self.assertEqual((code, answer["verdict"], answer["since"]), (0, "resolved", w.git(f"rev-parse", f"{merge}^1")),
                             answer)
            self.assertEqual(answer["named"],
                             main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unreviewed"), "main"))
        with self.subTest("no holder"):
            code, answer = self.conflict()

            self.assertEqual((code, answer["verdict"], answer["since"], answer["named"]),
                             (0, "clean", w.head(), []), answer)

    def test_main_conflict_answers_unreviewed_for_a_refused_or_imported_merge(self):
        with self.subTest("refused"):
            w = self.w
            self.conflicting()
            merge = self.resolve_with("ours")

            code, answer = self.conflict("--holder", w.delivery((merge, merge, "one-sided")))

            self.assertEqual((code, answer["verdict"], answer["since"], answer["files"]), (0, "unreviewed", w.head(), []),
                             answer)
            self.assertEqual(answer["named"], land_tally.refusal_named(merge))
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

            code, answer = self.conflict("--holder", w.delivery())

            self.assertEqual((code, answer["verdict"], answer["since"]), (0, "unreviewed", w.head()), answer)
            self.assertEqual(answer["named"],
                             main_merge.standing_named(main_merge.Standing("unreviewed", lane, "imported"), "main"))

    def test_merge_sides_judges_a_merge_made_on_top_of_a_held_resolution_too(self):
        w = self.w
        self.conflicting()
        self.merge_into_worktree()
        (w.worktree / "shared.txt").write_text("A\nB\n", encoding="utf-8")  # the first merge keeps both changes
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        first = w.head()
        w.advance_main("shared.txt", "a\nB2\n")  # main moves again, in a way that conflicts with the first merge
        self.assertEqual(self.sides(first)[1]["verdict"], "kept")
        self.merge_into_worktree()
        w.worktree_git("checkout", "--ours", "shared.txt")  # the second merge keeps the branch's whole file
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")

        code, answer = self.sides(first)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["shared.txt"]), answer)

    def test_main_conflict_answers_clean_when_the_merge_in_head_took_main_without_settling_a_conflict(self):
        w = self.w
        w.advance_main("shared.txt", "a\nb\n")
        w.sync(w.unstacked)
        w.advance_main("other.txt", "x\n")
        w.sync(w.unstacked)  # a plain merge of main: a fresh merge of its parents has its tree
        w.advance_main("more.txt", "y\n")

        code, answer = self.conflict("--holder", w.unstacked)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "clean", []), answer)

    def test_main_conflict_on_another_branch_is_an_error_before_any_fetch(self):
        w = self.w
        w.git("config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")  # a push then leaves the ref
        self.conflicting()
        before = self.tracking()
        self.assertNotEqual(w.worktree_git("ls-remote", "origin", "refs/heads/main").stdout.split()[0], before)

        code, answer = w.run(["main-conflict", "--worktree-path", str(w.worktree), "--branch", "other"])

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "git_failed"), answer)
        self.assertEqual(self.tracking(), before)

    def test_intent_reads_a_squash_subject_and_skips_commits_that_do_not_touch_the_file(self):
        w = self.w
        w.advance_main("shared.txt", "a\nb\n")
        w.sync(w.unstacked)
        w.commit("shared.txt", "A\nb\n", "own change")
        w.advance_main("other.txt", "x\n", message="Touch other (#40)")
        squash = w.advance_main("shared.txt", "a\nB\n", message="Teach b (#42)")

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"]), (0, "conflict"), answer)
        self.assertEqual(answer["intent"], [{"file": "shared.txt", "pulls": [
            {"number": 42, "commit": squash, "title": "Teach b (#42)"}]}])

    def test_intent_lists_a_pull_request_merged_with_a_merge_commit_by_its_first_parent_diff(self):
        w = self.w
        tip = self.conflicting()  # makes the clone, and gives main a first commit to branch from
        other = Path(w.world.home) / "main-clone"
        w.world.git(other, "checkout", "-b", "side", tip)
        (other / "shared.txt").write_text("a\nB\nc\n", encoding="utf-8")
        w.world.git(other, "add", "shared.txt")
        side = w.world.git(other, "commit", "-m", "side change") and w.world.git(other, "rev-parse", "HEAD").strip()
        w.world.git(other, "checkout", "--detach", tip)
        w.world.git(other, "merge", "--no-ff", "-m", "Merge pull request #43 from o/b", side)
        merge = w.world.git(other, "rev-parse", "HEAD").strip()
        w.world.git(other, "push", "origin", "HEAD:refs/heads/main")

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"]), (0, "conflict"), answer)
        pulls = answer["intent"][0]["pulls"]
        self.assertEqual(pulls[0], {"number": 43, "commit": merge, "title": "Merge pull request #43 from o/b"})
        self.assertNotIn(side, [pull["commit"] for pull in pulls])
        self.assertEqual([pull["number"] for pull in pulls], [43, 41])  # newest first

    def test_merge_sides_names_a_conflicted_file_resolved_to_the_branchs_whole_version(self):
        self.conflicting()
        merge = self.resolve_with("ours")

        code, answer = self.sides(merge)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["shared.txt"]), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt",
                                            "restates": "a resolution that keeps the branch's whole version of the file"}])

    def test_merge_sides_reads_a_range_that_starts_at_a_commit_that_is_no_merge_through_the_merges_after_it(self):
        w = self.w
        self.conflicting()
        person = w.commit("person.txt", "by hand\n", "a person's commit")
        self.assertEqual(self.sides(person)[1]["verdict"], "kept")
        merge = self.resolve_with("ours")

        code, answer = self.sides(person)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["shared.txt"]), answer)
        self.assertEqual(self.sides(merge)[1]["files"], ["shared.txt"])

    def test_a_commit_the_run_did_not_record_is_held_for_the_main_merge_review_until_it_accepts_it(self):
        """The way forward (issue 2415): `integration-sync`, `main-held` and `main-conflict` answer `held` for a commit the
        run's ledger lacks, with `since` its first parent, so `landing merge-of --since` reads the range from it; once a
        `held` that kept it is recorded they answer as for a head with nothing to review."""
        w = self.w
        holder = w.delivery()
        w.based(holder, w.base)
        w.built(holder, w.own)
        person = w.commit("person.txt", "by hand\n", "a person's commit")
        named = main_merge.standing_named(main_merge.Standing("unreviewed", person, "unrecorded"), "main")

        code, answer = w.sync(holder)
        self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["since"], answer["named"]),
                         (0, "held", person, w.own, named), answer)
        code, answer = self.held("--holder", holder)
        self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["since"], answer["named"]),
                         (0, "held", person, w.own, named), answer)
        code, answer = self.conflict("--holder", holder)
        self.assertEqual((code, answer["verdict"], answer["since"], answer["named"]), (0, "current", w.own, named), answer)

        accepted = w.delivery((person, person, "kept"))
        w.based(accepted, w.base)
        w.built(accepted, w.own)
        self.assertEqual(w.sync(accepted)[1]["verdict"], "current")
        code, answer = self.held("--holder", accepted)
        self.assertEqual((code, answer["verdict"], answer["named"]), (0, "none", []), answer)

    def test_main_conflict_names_the_unrecorded_commits_when_an_older_unreviewed_merge_of_main_sets_the_reason(self):
        """An unreviewed merge of main older than a person's commit makes the standing's reason `unreviewed`, yet the
        commit on top is still one no review read: the list is passed whatever the reason, so the review is told of it."""
        w = self.w
        w.advance_main("main.txt", "main change\n")
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        merge = w.head()
        person = w.commit("person.txt", "by hand\n", "a person's commit")
        holder = w.delivery()
        w.based(holder, w.base)
        w.built(holder, w.own)

        code, answer = self.conflict("--holder", holder)

        self.assertEqual((code, answer["verdict"], answer["since"]), (0, "current", w.own), answer)
        self.assertEqual(answer["named"], main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unreviewed"),
                                                                    "main"), answer)
        self.assertEqual(answer["unrecorded"], [person], answer)

    def test_merge_sides_names_origins_whole_version(self):
        self.conflicting()
        merge = self.resolve_with("theirs")

        code, answer = self.sides(merge)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["shared.txt"]), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt",
                                            "restates": "a resolution that keeps origin/main's whole version of the file"}])

    def reverse_merge(self, side: str) -> str:
        """A merge made from main's tip (the branch its second parent), conflicted file settled to `side` (`ours` is the
        first parent, main's version); the merge commit, left as HEAD."""
        w = self.w
        w.worktree_git("fetch", "origin")
        branch = w.head()
        w.worktree_git("switch", "-C", "reverse-tmp", "origin/main")
        w.worktree_git("merge", "--no-ff", "--no-edit", branch, check=False)
        w.worktree_git("checkout", f"--{side}", "shared.txt")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        return w.head()

    def test_merge_sides_names_the_side_a_reverse_merge_keeps_by_who_it_is_not_by_parent_order(self):
        for side, whole in (("ours", "origin/main's whole version of the file"),
                            ("theirs", "the branch's whole version of the file")):
            with self.subTest(side=side):
                self.w = SyncWorld(self)
                self.conflicting()
                merge = self.reverse_merge(side)

                code, answer = self.sides(merge)

                self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["shared.txt"]), answer)
                self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": f"a resolution that keeps {whole}"}])

    def test_merge_sides_keeps_a_resolution_with_both_changes_and_a_fix_on_top(self):
        w = self.w
        self.conflicting()
        self.merge_into_worktree()
        (w.worktree / "shared.txt").write_text("A\nB\n", encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")

        code, answer = self.sides(w.head())

        self.assertEqual((code, answer["verdict"], answer["files"], answer["named"]), (0, "kept", [], []), answer)

    def test_merge_sides_reads_the_file_at_head_so_a_fix_on_top_of_a_one_sided_merge_is_kept(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")
        self.assertEqual(self.sides(merge)[1]["verdict"], "one-sided")
        w.commit("shared.txt", "A\nB\n", "restore main's change")

        code, answer = self.sides(merge)

        self.assertEqual((code, answer["verdict"], answer["named"]), (0, "kept", []), answer)

    def test_merge_sides_does_not_judge_a_both_sides_edit_git_merged_cleanly(self):
        w = self.w
        w.advance_main("wide.txt", "1\n2\n3\n4\n5\n")
        w.advance_main("shared.txt", "a\nb\n")
        w.sync(w.unstacked)
        w.commit("wide.txt", "one\n2\n3\n4\n5\n", "own edit of line 1")
        w.commit("shared.txt", "A\nb\n", "own change")
        w.advance_main("wide.txt", "1\n2\n3\n4\nfive\n", message="main edit of line 5")
        w.advance_main("main_only.txt", "m\n")  # a file only main changed: the merge takes main's whole version, cleanly
        w.advance_main("shared.txt", "a\nB\n")
        merge = self.resolve_with("ours")
        self.assertEqual((w.worktree / "wide.txt").read_text(encoding="utf-8"), "one\n2\n3\n4\nfive\n")

        code, answer = self.sides(merge)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["shared.txt"]), answer)
        self.assertEqual([entry["finding"] for entry in answer["named"]], ["shared.txt"])

    def test_merge_sides_fails_closed_when_head_cannot_be_read_and_never_answers_kept(self):
        w = self.w
        self.conflicting()
        self.merge_into_worktree()
        (w.worktree / "shared.txt").write_text("A\nB\n", encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        merge = w.head()
        self.assertEqual(self.sides(merge)[1]["verdict"], "kept")  # the two parents hold two distinct blobs of the file
        head_file = Path(w.worktree_git("rev-parse", "--path-format=absolute", "--git-path", "HEAD").stdout.strip())
        head_file.write_text("ref: refs/heads/no-such-branch\n", encoding="utf-8")  # HEAD names no commit

        code, answer = self.sides(merge)

        self.assertEqual(answer["verdict"], "error", answer)

    def test_merge_unsettled_after_an_aborted_merge_names_each_file_with_the_builders_reason(self):
        w = self.w
        self.conflicting()
        head = w.head()
        self.merge_into_worktree()
        w.worktree_git("merge", "--abort")

        code, answer = self.unsettled(head, "line 2 means two things")

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "aborted", ["shared.txt"]), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": "line 2 means two things"}])

    def test_merge_unsettled_with_no_reason_says_so(self):
        w = self.w
        self.conflicting()
        head = w.head()

        code, answer = self.unsettled(head, "  ")

        self.assertEqual((code, answer["verdict"]), (0, "aborted"), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": "the builder gave no reason"}])

    def test_merge_unsettled_aborts_the_merge_a_builder_left_open_and_keeps_the_files_and_the_reason(self):
        w = self.w
        self.conflicting()
        head = w.head()
        tip = self.builders_merge()
        self.assertTrue(self.merge_head())

        code, answer = self.unsettled(head, "unsure", tip=tip)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "aborted", ["shared.txt"]), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": "unsure"}])
        self.assertIn("aborted", answer["detail"])
        self.assertFalse(self.merge_head())
        self.assertEqual((w.head(), self.porcelain()), (head, ""))

    def test_merge_unsettled_never_aborts_a_merge_the_builder_did_not_start_and_keeps_the_owners_resolution(self):
        for name, message in (("the owner's own message", None), ("a message for another tip", "Merge the integration branch at "
                                                                  + "1" * 40)):
            with self.subTest(name):
                self.w = w = SyncWorld(self)
                self.conflicting()
                head = w.head()
                w.worktree_git("fetch", "origin")
                tip = w.git("rev-parse", "origin/main")
                w.worktree_git("merge", "--no-ff", *(["-m", message] if message else []), "origin/main", check=False)
                (w.worktree / "shared.txt").write_text("half resolved\n", encoding="utf-8")  # the owner's work so far
                self.assertTrue(self.merge_head())

                code, answer = self.unsettled(head, "an owner's merge is in progress", tip=tip)

                self.assertEqual((code, answer["verdict"], answer["files"]), (0, "left", ["shared.txt"]), answer)
                self.assertIn("that the builder did not start", answer["named"][0]["finding"])
                self.assertEqual(answer["named"][0]["restates"], "an owner's merge is in progress")
                self.assertEqual(answer["named"][1:], [{"finding": "shared.txt", "restates": "an owner's merge is in progress"}])
                self.assertTrue(self.merge_head())
                self.assertEqual((w.worktree / "shared.txt").read_text(encoding="utf-8"), "half resolved\n")
        with self.subTest("no tip given"):
            self.w = w = SyncWorld(self)
            self.conflicting()
            head = w.head()
            self.builders_merge()

            code, answer = self.unsettled(head, "unsure")

            self.assertEqual((code, answer["verdict"]), (0, "left"), answer)
            self.assertTrue(self.merge_head())

    def test_merge_unsettled_with_no_notes_names_the_files_and_that_the_builder_gave_no_reply(self):
        w = self.w
        self.conflicting()
        head = w.head()
        tip = self.builders_merge()

        code, answer = w.run(["merge-unsettled", "--worktree-path", str(w.worktree), "--head", head,
                              "--files", json.dumps(["shared.txt"]), "--tip", tip])

        self.assertEqual((code, answer["verdict"]), (0, "aborted"), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": "the builder gave no reply or made no merge"}])
        self.assertFalse(self.merge_head())

    def test_merge_unsettled_names_a_moved_branch(self):
        w = self.w
        self.conflicting()
        head = w.head()
        w.commit("extra.txt", "x\n", "an extra commit")

        code, answer = self.unsettled(head, "unsure")

        self.assertEqual((code, answer["verdict"]), (0, "left"), answer)
        self.assertTrue(answer["named"][0]["finding"].startswith("the branch moved from "), answer)

    def test_merge_unsettled_names_uncommitted_changes(self):
        w = self.w
        self.conflicting()
        head = w.head()
        (w.worktree / "own.txt").write_text("changed\n", encoding="utf-8")

        code, answer = self.unsettled(head, "unsure")

        self.assertEqual((code, answer["verdict"]), (0, "left"), answer)
        self.assertEqual(answer["named"][0], {"finding": f"the worktree {w.worktree} has uncommitted changes",
                                              "restates": "unsure"})

    def test_merge_sides_judges_a_renamed_file_by_the_content_each_side_had_before_the_merge(self):
        w = self.w
        w.advance_main("old.py", "a\nb\nc\nd\n")
        w.sync(w.unstacked)
        w.worktree_git("mv", "old.py", "new.py")
        (w.worktree / "new.py").write_text("A\nb\nc\nd\n", encoding="utf-8")
        w.worktree_git("add", "new.py")
        w.worktree_git("commit", "-m", "rename and edit line 1")
        w.advance_main("old.py", "a\nB\nc\nd\n")
        self.merge_into_worktree()
        self.assertEqual(w.worktree_git("diff", "--name-only", "--diff-filter=U").stdout.split(), ["new.py"])
        main_old = w.worktree_git("show", "origin/main:old.py").stdout
        (w.worktree / "new.py").write_text(main_old, encoding="utf-8")  # main's whole version, under the new name
        w.worktree_git("add", "new.py")
        w.worktree_git("commit", "--no-edit")

        code, answer = self.sides(w.head())

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["new.py"]), answer)
        self.assertEqual(answer["named"], [{"finding": "new.py",
                                            "restates": "a resolution that keeps origin/main's whole version of the file"}])

    def test_intent_reads_a_commit_body_that_holds_the_record_separator_bytes(self):
        w = self.w
        tip = self.conflicting(message="Merge pull request #41 from o/b\n\nTeach b \x1e and \x1f too")

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"]), (0, "conflict"), answer)
        self.assertEqual(answer["intent"], [{"file": "shared.txt", "pulls": [
            {"number": 41, "commit": tip, "title": "Teach b \x1e and \x1f too"}]}])

    def test_main_conflict_refuses_a_merge_in_progress_and_names_it(self):
        w = self.w
        self.conflicting()
        self.merge_into_worktree()

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "merge_in_progress"), answer)
        self.assertEqual(answer["named"][0]["finding"], f"a merge is in progress in {w.worktree}")

    def test_main_conflict_refuses_an_ignored_local_file_main_adds_under_another_spelling(self):
        w = self.w
        w.worktree_git("config", "core.ignorecase", "true")  # as on APFS, where out.log and Out.log are one file
        self.conflicting()
        w.commit(".gitignore", "*.log\n", "ignore logs")
        (w.worktree / "out.log").write_text("mine\n", encoding="utf-8")
        w.advance_main("Out.log", "main's\n")

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "ignored_file"), answer)
        self.assertEqual([entry["finding"] for entry in answer["named"]], ["out.log"])
        self.assertEqual((w.worktree / "out.log").read_text(encoding="utf-8"), "mine\n")

    def test_main_conflict_names_what_it_could_not_read_when_it_fails(self):
        w = self.w
        self.conflicting()

        code, answer = w.run(["main-conflict", "--worktree-path", str(w.worktree), "--branch", "other"])

        self.assertEqual(answer["named"], [{"finding": "the conflict with the integration branch could not be read",
                                            "restates": answer["detail"]}])

    def held(self, *extra: str) -> tuple[int, dict]:
        w = self.w
        return w.run(["main-held", "--worktree-path", str(w.worktree), "--branch", w.BRANCH, *extra])

    def test_main_held_names_a_resolution_no_review_has_passed_however_main_moved_and_none_once_one_has(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")
        for moved in (None, "other.txt", "shared.txt"):  # main in HEAD, moved cleanly, moved in conflict with HEAD
            with self.subTest(main_moved=moved):
                if moved:
                    w.advance_main(moved, "x\n")
                before = w.head()

                code, answer = self.held("--holder", w.unstacked)

                self.assertEqual((code, answer["verdict"]), (0, "held"), answer)
                self.assertEqual(answer["since"], w.git("rev-parse", f"{merge}^1"))
                self.assertEqual([each["restates"] for each in answer["named"]], [UNREVIEWED])
                self.assertEqual((w.head(), self.porcelain()), (before, ""))
        code, answer = self.held("--holder", w.delivery((merge, merge, "kept")))
        self.assertEqual((code, answer["verdict"], answer["named"]), (0, "none", []), answer)

    def test_main_held_answers_none_held_or_unreviewed_from_the_record(self):
        w = self.w
        self.conflicting()
        with self.subTest("none, no merge of main on the branch"):
            code, answer = self.held("--holder", w.unstacked)

            self.assertEqual((code, answer["verdict"], answer["named"]), (0, "none", []), answer)
            self.assertEqual((answer["head"], answer["tip"]), (w.head(), self.tracking()))
        merge = self.resolve_with("ours")
        with self.subTest("held, a merge no review accepted"):
            code, answer = self.held("--holder", w.unstacked)

            self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["since"]),
                             (0, "held", merge, w.git(f"rev-parse", f"{merge}^1")), answer)
            self.assertEqual(answer["named"],
                             main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unreviewed"), "main"))
            self.assertEqual((answer["head"], answer["tip"]), (merge, self.tracking()))
        with self.subTest("unreviewed, a refused merge"):
            code, answer = self.held("--holder", w.delivery((merge, merge, "one-sided")))

            self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", merge), answer)
            self.assertEqual(answer["named"], land_tally.refusal_named(merge))
        with self.subTest("none, once a review accepted the merge"):
            code, answer = self.held("--holder", w.delivery((merge, merge, "kept")))

            self.assertEqual((code, answer["verdict"], answer["named"]), (0, "none", []), answer)
        with self.subTest("unreviewed, an imported lane merge"):
            self.w = w = SyncWorld(self)
            w.worktree_git("switch", "-c", "lane")
            w.advance_main("other.txt", "x\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
            lane = w.head()
            w.commit("slice.txt", "slice\n", "the slice")
            w.worktree_git("switch", w.BRANCH)
            w.worktree_git("merge", "--no-ff", "-m", "Merge slice 1 of issue 7", "lane")

            code, answer = self.held("--holder", w.delivery())

            self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", lane), answer)
            self.assertEqual(answer["named"],
                             main_merge.standing_named(main_merge.Standing("unreviewed", lane, "imported"), "main"))
        for name, extra in (("a holder naming no run", ("--holder", "host-a/7-no-such-run")), ("no holder", ())):
            with self.subTest(f"error, {name}"):
                code, answer = self.held(*extra)

                self.assertEqual((code, answer["verdict"]), (1, "error"), answer)
                self.assertEqual(len(answer["named"]), 1, answer)

    def test_merge_unsettled_files_must_be_a_json_list_of_strings(self):
        w = self.w
        code, answer = w.run(["merge-unsettled", "--worktree-path", str(w.worktree), "--head", w.head(),
                              "--files", '"shared.txt"', "--notes", "n"])

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "usage"), answer)


FINDINGS = {"verdict": "findings", "findings": [
    {"severity": "important", "file": "shared.txt:1", "failing_input": "x", "finding": "drops a side"}]}
PASS = {"verdict": "pass", "findings": []}


class MergeStandingTest(unittest.TestCase):
    """`main_merge.standing`, `fence` and `judge` over the delivery's own record of its merge reviews (issue 2368)."""

    def setUp(self):
        self.w = SyncWorld(self)
        patch = mock.patch.dict(os.environ, {"HOME": str(self.w.world.home)})
        patch.start()
        self.addCleanup(patch.stop)

    def conflicting(self, w: SyncWorld | None = None) -> None:
        """The base file on main, the branch's change to line 1 and main's change to line 2: adjacent lines conflict. The
        branch takes the base by rebase, so it holds no merge of main."""
        w = w or self.w
        w.advance_main("shared.txt", "a\nb\n")
        w.worktree_git("fetch", "origin")
        w.worktree_git("rebase", "origin/main")
        w.commit("shared.txt", "A\nb\n", "own change")
        w.advance_main("shared.txt", "a\nB\n")

    def settle(self, text: str = "A\nB\n", ref: str = "origin/main", w: SyncWorld | None = None) -> str:
        """Merge `ref` into the worktree by hand, settling `shared.txt` to `text`; the merge commit."""
        w = w or self.w
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "--no-edit", ref, check=False)
        (w.worktree / "shared.txt").write_text(text, encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        return w.head()

    def plain(self, w: SyncWorld | None = None) -> str:
        """Main moves in a file the branch never touched; merge it by hand, with no conflict: the merge commit."""
        w = w or self.w
        w.advance_main("other.txt", "x\n")
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        return w.head()

    def tip(self, w: SyncWorld | None = None) -> str:
        w = w or self.w
        w.worktree_git("fetch", "origin")
        return w.worktree_git("rev-parse", "origin/main").stdout.strip()

    def standing(self, holder: str, head: str | None = None, fence: tuple = ()):
        w = self.w
        reviews = land_tally.merge_reviews(holder)
        return main_merge.standing(w.worktree, reviews, head or w.head(), self.tip(), fence)

    def read(self, merge: str, head: str, held: str = "kept", visit: int = 1) -> tuple:
        return (("merge-of", visit, "review", {"verdict": "review", "merge_commit": merge, "head": head}),
                ("held", visit, held, {"verdict": held, "files": [], "named": []}))

    def test_the_record_reads_the_delivery_base_its_fast_forwards_and_its_fix_heads(self):
        w = self.w
        first = w.head()
        second = w.commit("x.txt", "x\n", "x")

        holder = w.delivery()
        found = land_tally.merge_reviews(holder)
        self.assertIsNone(found.base)
        self.assertEqual(list(found.forwarded), [])
        self.assertEqual(list(found.fixes), [])

        holder = w.delivery()
        w.based(holder, first)
        w.based(holder, second, "adopted")
        self.assertEqual(land_tally.merge_reviews(holder).base, first)

        holder = w.delivery()
        w.based(holder, "")
        w.based(holder, second)
        self.assertEqual(land_tally.merge_reviews(holder).base, "")

        holder = w.delivery()
        w.based(holder, "not-a-sha")
        with self.assertRaises(land_tally.TallyError) as raised:
            land_tally.merge_reviews(holder)
        self.assertEqual(raised.exception.code, "ledger_unreadable")

        holder = w.delivery()
        w.forwarded(holder, second)
        self.assertEqual(list(land_tally.merge_reviews(holder).forwarded), [second])
        holder = w.delivery()
        w.forwarded(holder, second, "error")
        self.assertEqual(list(land_tally.merge_reviews(holder).forwarded), [second])
        holder = w.delivery()
        w.forwarded(holder, "nope")
        with self.assertRaises(land_tally.TallyError) as raised:
            land_tally.merge_reviews(holder)
        self.assertEqual(raised.exception.code, "ledger_unreadable")

        holder = w.delivery()
        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": first, "head": first}),
                   ("merge-fix", 1, "done", {"status": "done", "start_head": first, "commit": second, "tests": ["t"],
                                             "notes": "n"}),
                   ("merge-fixed", 1, "committed", {"verdict": "committed"}),
                   ("held", 1, "kept", {"verdict": "kept", "files": [], "named": []}))
        found = land_tally.merge_reviews(holder)
        self.assertEqual(found.accepted, [(first, second)])
        self.assertEqual(list(found.fixes), [(first, second, first)])

    def test_the_record_reads_the_commits_the_runs_sessions_made(self):
        w = self.w
        first = w.head()
        second = w.commit("x.txt", "x\n", "x")
        third = w.commit("y.txt", "y\n", "y")

        holder = w.delivery()
        self.assertEqual(list(land_tally.merge_reviews(holder).tasks), [])
        w.built(holder, second, first)
        w.built(holder, third, step="ci-fix", procedure="land-attempt")
        w.cut(holder, first)
        self.assertEqual(list(land_tally.merge_reviews(holder).tasks), [(first, second), ("", third), ("", first)])

        holder = w.delivery()  # a result that names no commit, a step the table does not name, a procedure it does not
        w.built(holder, "not-a-sha")
        w.built(holder, second, step="lite-review")
        w.built(holder, second, procedure="restack")
        self.assertEqual(list(land_tally.merge_reviews(holder).tasks), [])

        holder = w.delivery()
        w.sliced(holder, second, third)
        w.sliced(holder, first, verdict="conflict")
        self.assertEqual(land_tally.merge_reviews(holder).made, [second, third, first])

        holder = w.delivery()  # written before the member existed: it records nothing, and reads
        w._child(holder, "outline-build", ("merge", 1, "merged", {"verdict": "merged", "merged": [1]}))
        self.assertEqual(land_tally.merge_reviews(holder).made, [])

        holder = w.delivery()
        w.sliced(holder, "not-a-sha")
        with self.assertRaises(land_tally.TallyError) as raised:
            land_tally.merge_reviews(holder)
        self.assertEqual(raised.exception.code, "ledger_unreadable")

    def test_a_sessions_range_records_its_non_merge_commits_and_never_a_merge(self):
        with self.world() as w:
            self.conflicting(w)
            base = self.merge_base(w)
            own = self.mine(w, base)
            merge = self.settle(w=w)  # a hand merge of main inside the range the session reports
            fix = w.commit("fix.txt", "fix\n", "the fix")

            holder = self.based_holder(w, base)
            w.built(holder, fix, base)
            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", merge, "unreviewed"))

            holder = self.based_holder(w, base)  # a start the commit does not hold records only the commit
            w.built(holder, fix, "f" * 40)
            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", own[-1], "unrecorded"))

            holder = self.based_holder(w, base, (merge, fix, "kept"))
            w.built(holder, fix, base)
            self.assertIsNone(self.verdict(w, holder))

    def test_a_commit_a_person_made_is_unrecorded_until_a_review_accepts_it_and_clear_after(self):
        with self.world() as w:
            holder = self.based_holder(w, w.base, own=(w.own,))
            self.assertIsNone(self.verdict(w, holder))
            person = w.commit("person.txt", "by hand\n", "a person's commit")
            later = w.commit("later.txt", "later\n", "a later commit")
            w.built(holder, later, person)
            flagged = main_merge.Standing("unreviewed", person, "unrecorded")

            self.assertEqual(self.verdict(w, holder), flagged)  # a session's later commit clears none before it
            for read, head in ((person, person), (person, later)):
                with self.subTest(f"a review that read up to {head[:7]}"):
                    reviewed = self.based_holder(w, w.base, (read, head, "kept"), own=(w.own,))
                    w.built(reviewed, later, person)
                    self.assertIsNone(self.verdict(w, reviewed))
            unread = self.based_holder(w, w.base, (person, person, "kept"), own=(w.own,))
            self.assertEqual(self.verdict(w, unread), main_merge.Standing("unreviewed", later, "unrecorded"))

    @staticmethod
    def fixed_range(w: SyncWorld, merge: str, fix: str) -> str:
        """The holder of a delivery whose review read `merge` at the head `merge`, whose fix `fix` was recorded
        `committed` and whose hold was kept: the way an old run, or a retained procedure copy, settled it."""
        holder = w.delivery()
        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                   ("merge-fix", 1, "done", {"status": "done", "start_head": merge, "commit": fix, "tests": ["t"],
                                             "notes": "n"}),
                   ("merge-fixed", 1, "committed", {"verdict": "committed"}),
                   ("held", 1, "kept", {"verdict": "kept", "files": [], "named": []}))
        return holder

    def test_a_settled_fix_that_is_not_one_commit_on_the_read_head_credits_only_what_the_review_read(self):
        w = self.w
        with self.subTest("a hand merge under the fix"):
            self.conflicting()
            merge = self.settle()
            hand = self.plain()
            fix = w.commit("fix.txt", "fix\n", "the fix")

            holder = self.fixed_range(w, merge, fix)

            self.assertEqual(land_tally.merge_reviews(holder).accepted, [(merge, fix)])
            self.assertEqual(self.standing(holder), main_merge.Standing("unreviewed", hand, "unreviewed"))
        with self.subTest("one commit on the read head that restores main's line"):
            with self.world() as w:
                self.conflicting(w)
                merge = self.settle("A\nb\n", w=w)  # main's B is dropped
                fix = w.commit("shared.txt", "A\nB\n", "the fix restores main's line")

                holder = self.fixed_range(w, merge, fix)

                self.assertIsNone(self.standing(holder))

    def test_a_settled_range_whose_fix_the_head_does_not_hold_credits_nothing(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        w.commit("first.txt", "first\n", "the first commit")
        fix = w.commit("fix.txt", "fix\n", "the fix")  # two commits on the read head
        holder = self.fixed_range(w, merge, fix)
        self.assertEqual(land_tally.merge_reviews(holder).accepted, [(merge, fix)])

        with self.subTest("a head that dropped the fix"):
            self.assertEqual(self.standing(holder, head=merge), main_merge.Standing("unreviewed", merge, "unreviewed"))
        with self.subTest("a head that holds the fix"):
            self.assertIsNone(self.standing(holder, head=fix))
        with self.subTest("a fix commit the repository does not hold"):
            gone = self.fixed_range(w, merge, "f" * 40)
            self.assertEqual(self.standing(gone, head=merge), main_merge.Standing("unreviewed", merge, "unreviewed"))

    def main_merges(self, branch: str) -> None:
        """Origin's main merges the local branch `branch`, with `--no-ff`."""
        w = self.w
        other = Path(w.world.home) / "main-clone"
        w.world.git(other, "merge", "--no-ff", "-m", f"Merge {branch}", branch)
        w.world.git(other, "push", "origin", "HEAD:refs/heads/main")

    @contextlib.contextmanager
    def world(self):
        """A fresh world as `self.w`, with `HOME` its own (the ledger helpers resolve the runs root from it)."""
        self.w = w = SyncWorld(self)
        with mock.patch.dict(os.environ, {"HOME": str(w.world.home)}):
            yield w

    @staticmethod
    def merge_base(w: SyncWorld) -> str:
        return w.worktree_git("merge-base", "HEAD", "origin/main").stdout.strip()

    @staticmethod
    def verdict(w: SyncWorld, holder: str):
        w.worktree_git("fetch", "origin")
        return main_merge.judge(w.worktree, holder, "HEAD", "main", fetch=False)

    @staticmethod
    def main_clone(w: SyncWorld) -> Path:
        """The detached clone main's commits other than a text write are made in (as `advance_main` makes it)."""
        other = Path(w.world.home) / "main-clone"
        if not other.exists():
            w.git("worktree", "add", "--detach", str(other), "origin/main")
        return other

    def main_commit(self, w: SyncWorld, message: str, *changes: tuple[str, bytes | None]) -> None:
        """Commit `changes` (a path and its bytes, or `None` for a chmod +x) in the main clone and push it to main."""
        other = self.main_clone(w)
        for name, data in changes:
            if data is None:
                w.world.git(other, "update-index", "--chmod=+x", name)
            else:
                (other / name).write_bytes(data)
                w.world.git(other, "add", name)
        w.world.git(other, "commit", "-m", message)
        w.world.git(other, "push", "origin", "HEAD:refs/heads/main")

    def settled(self, w: SyncWorld, text: str = "A\nB\n") -> None:
        """Write `text` to `shared.txt` and commit the merge in progress."""
        (w.worktree / "shared.txt").write_text(text, encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")

    def based_holder(self, w: SyncWorld, base: str, *reads: tuple[str, str, str], own: tuple[str, ...] = ()) -> str:
        """A delivery whose setup recorded `base`, with the `own` commits recorded as made by a session of the run."""
        holder = w.delivery(*reads)
        w.based(holder, base)
        for commit in own:
            w.built(holder, commit)
        return holder

    @staticmethod
    def mine(w: SyncWorld, base: str) -> tuple[str, ...]:
        """The non-merge commits of the branch's first-parent line since `base`: the work a session of the run made."""
        return tuple(w.worktree_git("rev-list", "--first-parent", "--no-merges", f"{base}..HEAD").stdout.split())

    def deletion_world(self, w: SyncWorld) -> str:
        """`del.txt` of three lines on main and on the branch; the base the delivery recorded, read after the rebase."""
        w.advance_main("del.txt", "x\ny\nz\n")
        w.worktree_git("fetch", "origin")
        w.worktree_git("rebase", "origin/main")
        return self.merge_base(w)

    def test_every_hidden_shape_of_a_merge_of_main_answers_unreviewed_with_an_empty_record(self):
        def check(w: SyncWorld, base: str, own: tuple[str, ...], named: str, reason: str) -> None:
            """The branch's own commits `own` are recorded, so only the hidden shape is unrecorded: it is the first
            commit the judge names, until a review of the run accepts the range from it."""
            head = w.head()
            holder = self.based_holder(w, base, own=own)
            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", named, reason))
            self.assertIsNone(self.verdict(w, self.based_holder(w, base, (named, head, "kept"), own=own)))

        with self.subTest("a merge of a branch forked from main's tip"), self.world() as w:
            self.conflicting(w)
            base = self.merge_base(w)
            own = self.mine(w, base)
            w.worktree_git("fetch", "origin")
            w.worktree_git("switch", "-c", "side", "origin/main")
            w.commit("side.txt", "side\n", "a side commit")
            w.worktree_git("switch", w.BRANCH)
            w.worktree_git("merge", "--no-ff", "--no-edit", "side", check=False)
            self.settled(w)
            check(w, base, own, w.head(), "unrecorded")  # the merge carries the side commit no session of the run made

        with self.subTest("a merge of a main commit off the first-parent line"), self.world() as w:
            w.advance_main("shared.txt", "a\nb\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("rebase", "origin/main")
            w.commit("shared.txt", "A\nb\n", "own change")
            base = self.merge_base(w)
            own = self.mine(w, base)
            other = self.main_clone(w)
            tip = w.world.git(other, "rev-parse", "HEAD").strip()
            (other / "shared.txt").write_text("a\nB\n", encoding="utf-8")
            w.world.git(other, "add", "shared.txt")
            w.world.git(other, "commit", "-m", "x")
            side = w.world.git(other, "rev-parse", "HEAD").strip()
            w.world.git(other, "switch", "--detach", tip)
            (other / "g.txt").write_text("g\n", encoding="utf-8")
            w.world.git(other, "add", "g.txt")
            w.world.git(other, "commit", "-m", "g")
            w.world.git(other, "merge", "--no-ff", "-m", "Merge pull request #9 from o/feat", side)
            w.world.git(other, "push", "origin", "HEAD:refs/heads/main")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "--no-edit", side, check=False)
            self.settled(w)
            check(w, base, own, w.head(), "unreviewed")

        with self.subTest("a squash of main's change"), self.world() as w:
            self.conflicting(w)
            base = self.merge_base(w)
            own = self.mine(w, base)
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--squash", "origin/main", check=False)
            (w.worktree / "shared.txt").write_text("A\nB\n", encoding="utf-8")
            w.worktree_git("add", "shared.txt")
            w.worktree_git("commit", "-m", "squash of main")
            check(w, base, own, w.head(), "unrecorded")

        with self.subTest("a rebase onto main"), self.world() as w:
            w.advance_main("shared.txt", "a\nb\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("rebase", "origin/main")
            w.commit("shared.txt", "A\nb\n", "own change")
            base = self.merge_base(w)
            own = self.mine(w, base)  # recorded under the shas the rebase is about to change
            w.advance_main("shared.txt", "a\nB\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("rebase", "origin/main", check=False)
            (w.worktree / "shared.txt").write_text("A\nB\n", encoding="utf-8")
            w.worktree_git("add", "shared.txt")
            w.worktree_git("-c", "core.editor=true", "rebase", "--continue")
            first = w.worktree_git("rev-list", "--first-parent", "origin/main..HEAD").stdout.split()[-1]
            check(w, base, own, first, "unrecorded")

        with self.subTest("a cherry-pick of a main commit"), self.world() as w:
            pick = w.advance_main("other.txt", "x\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("cherry-pick", pick)
            head = w.head()
            check(w, w.base, (w.own,), head, "unrecorded")
            holder = self.based_holder(w, w.base, own=(w.own,))
            w.recorded(holder, ("continue-sync", 1, "merged", {"verdict": "merged", "head": head}), run="root")
            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", head, "unrecorded"))

        with self.subTest("a lane merge after main took the branch"), self.world() as w:
            self.main_clone(w)
            w.worktree_git("switch", "-c", "lane")
            lane = w.commit("lane.txt", "lane\n", "a lane commit")
            w.worktree_git("switch", w.BRANCH)
            w.worktree_git("merge", "--no-ff", "--no-edit", "lane")
            merged = w.head()
            self.main_merges(w.BRANCH)
            holder = self.based_holder(w, w.base, own=(w.own, lane))
            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", merged, "unrecorded"))
            w.sliced(holder, merged)
            self.assertIsNone(self.verdict(w, holder))

    def test_a_merge_that_carries_a_commit_the_run_never_recorded_is_unrecorded_however_the_run_recorded_the_merge(self):
        """A commit reachable from the head, not from the base, that no session recorded by sha and main does not hold clears
        only through a review that accepts it: no recorded merge of main that carries it is exempt (issue 2415)."""
        def carried(w: SyncWorld) -> tuple[str, str]:
            """Main moves; a commit `extra` is made on top of main's new tip on a side branch; the issue branch merges it
            under a landing sync agent's sign. The merge brings main's commit and carries `extra`, which is not main's."""
            w.advance_main("main.txt", "main change\n")
            w.worktree_git("fetch", "origin")
            before = w.head()
            w.worktree_git("switch", "-c", "xbranch", "origin/main")
            extra = w.commit("evil.txt", "not reviewed\n", "extra commit on top of main")
            w.worktree_git("switch", w.BRANCH)
            sign = land_tally.SYNC_SIGN.format(head=before)
            w.worktree_git("merge", "--no-ff", "-m", "Merge origin/main into b" + sign, "xbranch")
            return extra, w.head()

        with self.subTest("a lane from main's new tip, its merge recorded as a slice merge the run made"), self.world() as w:
            w.advance_main("main.txt", "main change\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("switch", "-c", "lane", "origin/main")
            person = w.commit("evil.txt", "not reviewed\n", "person's lane commit")
            w.worktree_git("switch", w.BRANCH)
            w.worktree_git("merge", "--no-ff", "--no-edit", "lane")
            merged = w.head()
            holder = self.based_holder(w, w.base, own=(w.own,))
            w.sliced(holder, merged)
            flagged = main_merge.Standing("unreviewed", merged, "unrecorded")

            self.assertEqual(self.verdict(w, holder), flagged)
            self.assertEqual(main_merge.unrecorded(w.worktree, holder, "HEAD", "main", fetch=False), [person])
            read = self.based_holder(w, w.base, (merged, merged, "kept"), own=(w.own,))
            w.sliced(read, merged)
            self.assertIsNone(self.verdict(w, read))
            self.assertEqual(main_merge.unrecorded(w.worktree, read, "HEAD", "main", fetch=False), [])

        for name, made in (("a sync agent's reply naming the merge", land_tally.Reported), ("a command recording it", str)):
            with self.subTest(f"a merge of a commit made on top of main, {name}"), self.world() as w:
                _, merge = carried(w)
                tip = self.tip(w)
                tasks = ((w.base, w.own),)

                reviews = land_tally.Reviews([], [], [made(merge)], [], base=w.base, tasks=tasks)
                self.assertEqual(main_merge.standing(w.worktree, reviews, merge, tip),
                                 main_merge.Standing("unreviewed", merge, "unrecorded"))

                accepted = land_tally.Reviews([], [(merge, merge)], [made(merge)], [], base=w.base, tasks=tasks)
                self.assertIsNone(main_merge.standing(w.worktree, accepted, merge, tip))

        with self.subTest("a merge of main alone, recorded as made, stays the run's own"), self.world() as w:
            w.advance_main("main.txt", "main change\n")
            w.worktree_git("fetch", "origin")
            before = w.head()
            sign = land_tally.SYNC_SIGN.format(head=before)
            w.worktree_git("merge", "--no-ff", "-m", "Merge origin/main into b" + sign, "origin/main")
            reviews = land_tally.Reviews([], [], [land_tally.Reported(w.head())], [], base=w.base, tasks=((w.base, w.own),))
            self.assertIsNone(main_merge.standing(w.worktree, reviews, w.head(), self.tip(w)))

    def test_a_person_commit_or_a_hand_squash_is_listed_for_the_review_to_read_as_a_change_to_accept(self):
        with self.world() as w:
            holder = self.based_holder(w, w.base, own=(w.own,))
            self.assertEqual(main_merge.unrecorded(w.worktree, holder, "HEAD", "main", fetch=False), [])
            person = w.commit("person.txt", "by hand\n", "a person's commit")
            w.advance_main("other.txt", "x\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--squash", "origin/main")
            w.worktree_git("commit", "-m", "a hand squash of main")
            squash = w.head()

            self.assertEqual(main_merge.unrecorded(w.worktree, holder, "HEAD", "main", fetch=False), [person, squash])
            read = self.based_holder(w, w.base, (person, squash, "kept"), own=(w.own,))
            self.assertIsNone(self.verdict(w, read))
            self.assertEqual(main_merge.unrecorded(w.worktree, read, "HEAD", "main", fetch=False), [])

    def test_a_head_that_does_not_hold_its_recorded_base_is_unproven(self):
        with self.subTest("setup recorded no base"), self.world() as w:
            holder = w.delivery()
            w.based(holder, "")
            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", w.head(), "unproven"))

        with self.subTest("a head without its recorded base"), self.world() as w:
            self.conflicting(w)
            base = self.merge_base(w)
            w.worktree_git("reset", "--hard", w.base)
            w.commit("own2.txt", "own\n", "another own commit")
            self.assertEqual(self.verdict(w, self.based_holder(w, base)),
                             main_merge.Standing("unreviewed", w.head(), "unproven"))

        with self.subTest("a first-parent line that never meets main"), self.world() as w:
            w.worktree_git("switch", "--orphan", "lone")
            w.commit("lone.txt", "lone\n", "a lone commit")
            w.worktree_git("merge", "--allow-unrelated-histories", "--no-edit", w.base)
            self.assertEqual(self.verdict(w, self.based_holder(w, w.base)),
                             main_merge.Standing("unreviewed", w.head(), "unproven"))

        with self.subTest("an orphan head of a ledger that records no base"), self.world() as w:
            w.worktree_git("switch", "--orphan", "lone")
            w.commit("lone.txt", "lone\n", "a lone commit")
            self.assertEqual(self.verdict(w, w.delivery()), main_merge.Standing("unreviewed", w.head(), "unproven"))

    def test_a_fast_forward_the_delivery_recorded_moves_its_base_and_an_unrecorded_one_is_unrecorded(self):
        with self.world() as w:
            w.worktree_git("reset", "--hard", w.base)
            first = w.advance_main("other.txt", "x\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--ff-only", "origin/main")
            own = w.commit("lane.txt", "lane\n", "own after the fast-forward")
            recorded = self.based_holder(w, w.base, own=(own,))
            w.forwarded(recorded, first)
            unrecorded = self.based_holder(w, w.base, own=(own,))

            self.assertIsNone(self.verdict(w, recorded))
            self.assertEqual(self.verdict(w, unrecorded), main_merge.Standing("unreviewed", own, "unrecorded"))

    def test_a_cherry_pick_stays_unrecorded_after_a_later_own_sync_takes_main(self):
        with self.world() as w:
            pick = w.advance_main("other.txt", "x\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("cherry-pick", pick)
            picked = w.head()
            w.advance_main("more.txt", "y\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
            holder = self.based_holder(w, w.base, own=(w.own,))
            w.recorded(holder, ("continue-sync", 1, "merged", {"verdict": "merged", "head": w.head()}), run="root")

            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", picked, "unrecorded"))

    def test_a_commit_the_run_did_not_record_is_unrecorded_and_one_it_recorded_is_clear_whatever_it_changes(self):
        def unrecorded(w: SyncWorld, base: str, own: tuple[str, ...]) -> None:
            self.assertEqual(self.verdict(w, self.based_holder(w, base, own=own)),
                             main_merge.Standing("unreviewed", w.head(), "unrecorded"))

        def own_change(w: SyncWorld, base: str, name: str, text: bytes) -> None:
            before = self.mine(w, base)
            (w.worktree / name).write_bytes(text)
            w.worktree_git("add", name)
            w.worktree_git("commit", "-m", f"own {name}")
            self.assertIsNone(self.verdict(w, self.based_holder(w, base, own=(*before, w.head()))))
            unrecorded(w, base, before)  # the same commit, when no session of the run recorded it

        with self.subTest("a cherry-pick of a deletion"), self.world() as w:
            base = self.deletion_world(w)
            own = self.mine(w, base)
            deletion = w.advance_main("del.txt", "x\nz\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("cherry-pick", deletion)
            unrecorded(w, base, own)

        with self.subTest("a squash of a deletion"), self.world() as w:
            base = self.deletion_world(w)
            own = self.mine(w, base)
            w.advance_main("del.txt", "x\nz\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--squash", "origin/main")
            w.worktree_git("commit", "-m", "squash of main")
            unrecorded(w, base, own)

        with self.subTest("a cherry-pick of a binary file"), self.world() as w:
            base = self.deletion_world(w)
            own = self.mine(w, base)
            self.main_commit(w, "binary", ("bin.dat", b"\x00\x01\x02"))
            w.worktree_git("fetch", "origin")
            w.worktree_git("cherry-pick", "origin/main")
            unrecorded(w, base, own)

        with self.subTest("a cherry-pick of a mode change"), self.world() as w:
            base = self.deletion_world(w)
            own = self.mine(w, base)
            self.main_commit(w, "mode", ("del.txt", None))
            w.worktree_git("fetch", "origin")
            w.worktree_git("cherry-pick", "origin/main")
            unrecorded(w, base, own)

        with self.subTest("a cherry-pick of a blank line's deletion"), self.world() as w:
            w.advance_main("blank.txt", "x\n\nz\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("rebase", "origin/main")
            base = self.merge_base(w)
            own = self.mine(w, base)
            deletion = w.advance_main("blank.txt", "x\nz\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("cherry-pick", deletion)
            unrecorded(w, base, own)

        with self.subTest("an own edit of a line main also changed"), self.world() as w:
            base = self.deletion_world(w)
            w.advance_main("del.txt", "x\nY\nz\n")
            w.worktree_git("fetch", "origin")
            own_change(w, base, "del.txt", b"x\nQ\nz\n")

        with self.subTest("an own binary file main never changed"), self.world() as w:
            base = self.deletion_world(w)
            w.advance_main("other.txt", "x\n")
            w.worktree_git("fetch", "origin")
            own_change(w, base, "own.bin", b"\x00\x01\x02")

        with self.subTest("an own commit that adds the very line main added"), self.world() as w:
            text = "import os\n\n\ndef base():\n    pass\n"
            w.advance_main("m.py", text)
            w.worktree_git("fetch", "origin")
            w.worktree_git("rebase", "origin/main")
            base = self.merge_base(w)
            w.advance_main("m.py", f"{text}\n\ndef mine():\n    return None\n")
            w.worktree_git("fetch", "origin")
            own_change(w, base, "m.py", f"{text}\n\ndef mine():\n    return None\n".encode())

    def test_a_lane_merge_is_clear_only_when_the_run_made_it_whatever_the_lane_changes_in_what_main_changed(self):
        with self.world() as w:
            w.advance_main("f.txt", "a\nb\nc\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("rebase", "origin/main")
            base = self.merge_base(w)
            w.worktree_git("switch", "-c", "lane")
            lane = w.commit("f.txt", "a\nc\n", "the lane drops line b")  # a hunk main also removes
            w.worktree_git("switch", w.BRANCH)
            own = self.mine(w, base)
            w.advance_main("f.txt", "a\nc\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "-m", "Merge slice 1 of issue 7", "lane")
            merged = w.head()
            holder = self.based_holder(w, base, own=(*own, lane))

            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", merged, "unrecorded"))
            w.sliced(holder, merged)
            self.assertIsNone(self.verdict(w, holder))

    def test_a_slice_merge_the_run_made_does_not_clear_a_lane_commit_the_record_lacks(self):
        for how in ("squash", "cherry-pick"):
            with self.subTest(how), self.world() as w:
                pick = w.advance_main("main.txt", "main change\n")
                w.worktree_git("fetch", "origin")
                w.worktree_git("switch", "-c", "lane")
                if how == "squash":
                    w.worktree_git("merge", "--squash", "origin/main")
                    w.worktree_git("commit", "-m", "lane work")
                else:
                    w.worktree_git("cherry-pick", pick)
                w.worktree_git("switch", w.BRANCH)
                w.worktree_git("merge", "--no-ff", "--no-edit", "lane")
                merged = w.head()
                holder = self.based_holder(w, w.base, own=(w.own,))
                found = main_merge.Standing("unreviewed", merged, "unrecorded")

                self.assertEqual(self.verdict(w, holder), found)
                w.sliced(holder, merged)  # the run made the merge, not the commit it brought in
                self.assertEqual(self.verdict(w, holder), found)

    def test_a_merge_made_by_hand_is_unrecorded_though_the_run_named_it_and_whatever_its_settlement_wrote(self):
        with self.world() as w:
            base = self.merge_base(w)
            w.worktree_git("switch", "-c", "lane")
            lane = w.commit("lane.txt", "lane\n", "a lane commit")
            w.worktree_git("switch", w.BRANCH)
            own = self.mine(w, base)
            w.advance_main("f.txt", "a\nMAIN LINE\n")
            w.worktree_git("fetch", "origin")
            w.worktree_git("merge", "--no-ff", "--no-commit", "lane")
            (w.worktree / "f.txt").write_text("a\nMAIN LINE\n", encoding="utf-8")  # main's change, slipped into the merge
            w.worktree_git("add", "f.txt")
            w.worktree_git("commit", "-m", "merge the lane")
            merged = w.head()
            holder = self.based_holder(w, base, own=(*own, lane))
            w.sliced(holder, merged)  # named as made, but a fresh merge of its parents has another tree

            self.assertEqual(self.verdict(w, holder), main_merge.Standing("unreviewed", merged, "unrecorded"))

    def test_two_reviews_that_record_the_same_fix_each_credit_only_what_they_read(self):
        w = self.w
        self.conflicting()
        first = self.settle()
        hand = self.plain()  # a merge of main no review read
        w.advance_main("other2.txt", "y\n")
        w.worktree_git("fetch", "origin")
        w.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        second = w.head()
        fix = w.commit("fix.txt", "fix\n", "the fix")  # one commit on `second`, not on `first`
        holder = w.delivery()
        for visit, merge in ((1, first), (2, second)):
            w.recorded(holder, ("merge-of", visit, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                       ("merge-fix", visit, "done", {"status": "done", "start_head": merge, "commit": fix,
                                                     "tests": ["t"], "notes": "n"}),
                       ("merge-fixed", visit, "committed", {"verdict": "committed"}),
                       ("held", visit, "kept", {"verdict": "kept", "files": [], "named": []}))

        self.assertEqual(land_tally.merge_reviews(holder).accepted, [(first, fix), (second, fix)])
        self.assertEqual(self.standing(holder), main_merge.Standing("unreviewed", hand, "unreviewed"))

    def test_a_merge_the_resolver_committed_with_no_review_recorded_is_unreviewed_until_a_held_kept_accepts_it(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        holder = w.delivery()
        tip = self.tip()

        self.assertEqual(main_merge.standing(w.worktree, land_tally.merge_reviews(holder), merge, tip),
                         main_merge.Standing("unreviewed", merge, "unreviewed"))

        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                   ("merge-review", 1, "pass", PASS),
                   ("held", 1, "kept", {"verdict": "kept", "files": [], "named": []}))

        self.assertIsNone(main_merge.standing(w.worktree, land_tally.merge_reviews(holder), merge, tip))

    def test_a_main_merge_read_with_no_held_kept_is_refused(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        holder = w.delivery()
        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                   ("merge-review", 1, "findings", FINDINGS))

        self.assertEqual(self.standing(holder), main_merge.Standing("refused", merge, "refused"))

    def test_a_refusal_wins_over_a_later_runs_acceptance_of_the_same_merge(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        holder = w.delivery((merge, merge, "one-sided"))
        fix = w.commit("fix.txt", "fix\n", "a fix on the merge")
        root = w.runs.root / holder.rsplit("/", 1)[-1]
        second = w.runs.run("main-merge", [{"id": "start", "kind": "command"}], issue=w.ISSUE, inputs={})
        w.runs.call(root, "main-merge", 2, second, 0, 1)
        w.recorded(holder, *self.read(merge, fix))

        reviews = land_tally.merge_reviews(holder)

        self.assertEqual((reviews.refused, reviews.accepted), ([merge], [(merge, fix)]))
        self.assertEqual(self.standing(holder), main_merge.Standing("refused", merge, "refused"))

    def test_an_accepted_range_covers_only_the_merges_inside_it(self):
        w = self.w
        self.conflicting()
        first = self.settle("A\nb\n")
        w.advance_main("shared.txt", "a\nB2\n")
        second = self.settle("A\nB2\n")
        holder = w.delivery((second, second, "kept"))

        self.assertEqual(self.standing(holder), main_merge.Standing("unreviewed", first, "unreviewed"))

    def test_a_plain_merge_of_main_made_outside_the_run_is_unreviewed_until_this_runs_record_exempts_it(self):
        w = self.w
        merge = self.plain()
        holder, other = w.delivery(), w.delivery()
        outside = main_merge.Standing("unreviewed", merge, "unreviewed")
        made = ("continue-sync", 1, "merged", {"verdict": "merged", "head": merge})

        self.assertEqual(self.standing(holder), outside)

        w.recorded(other, made, run="root")  # another delivery's merge is no credit to this one

        self.assertEqual(self.standing(holder), outside)

        w.recorded(holder, made, run="root")

        self.assertIsNone(self.standing(holder))
        self.assertIsNone(self.standing(w.delivery((merge, merge, "kept"))))  # or a review of this run accepted it

    def test_a_merge_only_a_sync_agents_reply_named_is_exempt_only_when_it_carries_the_agents_sign(self):
        for name, subject, exempt in (("its own sign", "Merge origin/main into b (landing sync of {before})", True),
                                      ("no sign", "Merge branch 'main'", False),
                                      ("another head's sign", "Merge origin/main into b (landing sync of " + "f" * 40 + ")",
                                       False)):
            with self.subTest(name):
                self.w = w = SyncWorld(self)
                w.advance_main("other.txt", "x\n")
                w.worktree_git("fetch", "origin")
                before = w.head()
                w.worktree_git("merge", "--no-ff", "-m", subject.format(before=before), "origin/main")
                merge, tip = w.head(), self.tip()
                unreviewed = main_merge.Standing("unreviewed", merge, "unreviewed")

                reported = main_merge.standing(w.worktree, land_tally.Reviews([], [], [land_tally.Reported(merge)], []), merge, tip)
                recorded = main_merge.standing(w.worktree, land_tally.Reviews([], [], [merge], []), merge, tip)

                self.assertEqual(reported, None if exempt else unreviewed)
                self.assertIsNone(recorded)  # a command's own record needs no sign

    def reverse_settle(self, text: str = "A\nB\n") -> str:
        """A person merges the branch into main's tip (`git switch -C tmp origin/main && git merge branch`), settles the
        conflict by hand and the result is the branch head: main's tip is the merge's FIRST parent."""
        w = self.w
        w.worktree_git("fetch", "origin")
        branch = w.head()
        w.worktree_git("switch", "-C", "reverse-tmp", "origin/main")
        w.worktree_git("merge", "--no-ff", "--no-edit", branch, check=False)
        (w.worktree / "shared.txt").write_text(text, encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        return w.head()

    def test_a_hand_settled_merge_whose_first_parent_is_mains_tip_is_unreviewed_until_a_review_accepts_it(self):
        w = self.w
        self.conflicting()
        merge = self.reverse_settle()
        holder = w.delivery()
        tip = self.tip()
        self.assertEqual(w.worktree_git("rev-parse", f"{merge}^1").stdout.strip(), tip)
        unreviewed = main_merge.Standing("unreviewed", merge, "unreviewed")

        self.assertEqual(main_merge.standing(w.worktree, land_tally.Reviews([], [], [], []), merge, tip), unreviewed)
        self.assertEqual(main_merge.standing(w.worktree, land_tally.merge_reviews(holder), merge, tip), unreviewed)
        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                   ("merge-review", 1, "pass", PASS),
                   ("held", 1, "kept", {"verdict": "kept", "files": [], "named": []}))

        self.assertIsNone(main_merge.standing(w.worktree, land_tally.merge_reviews(holder), merge, tip))

    def test_a_merge_whose_first_parent_is_on_mains_line_but_whose_second_holds_it_is_not_a_merge_of_main(self):
        w = self.w
        w.worktree_git("switch", "-c", "side")
        w.commit("side.txt", "side\n", "a side commit")
        w.worktree_git("switch", "-C", "reverse-tmp", "origin/main")
        w.worktree_git("merge", "--no-ff", "--no-edit", "side")

        self.assertIsNone(main_merge.standing(w.worktree, land_tally.Reviews([], [], [], []), w.head(), self.tip()))

    def test_a_merge_this_run_recorded_as_made_but_settled_by_hand_is_unreviewed(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        holder = w.delivery()
        w.recorded(holder, ("continue-sync", 1, "merged", {"verdict": "merged", "head": merge}), run="root")

        self.assertEqual(self.standing(holder), main_merge.Standing("unreviewed", merge, "unreviewed"))

    def test_a_merge_of_a_commit_main_does_not_hold_is_not_judged(self):
        w = self.w
        w.worktree_git("switch", "-c", "side")
        w.commit("side.txt", "side\n", "a side commit")
        w.worktree_git("switch", w.BRANCH)
        w.worktree_git("merge", "--no-ff", "--no-edit", "side")

        self.assertIsNone(self.standing(w.delivery()))

    def test_an_empty_record_leaves_a_hand_settled_merge_unreviewed(self):
        w = self.w
        self.conflicting()
        merge = self.settle()

        self.assertEqual(main_merge.standing(w.worktree, land_tally.Reviews([], [], [], []), merge, self.tip()),
                         main_merge.Standing("unreviewed", merge, "unreviewed"))

    def test_a_review_pass_the_held_gate_refused_settles_nothing(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        holder = w.delivery()
        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                   ("merge-review", 1, "pass", PASS),
                   ("held", 1, "one-sided", {"verdict": "one-sided", "files": ["shared.txt"], "named": []}))

        self.assertEqual(self.standing(holder), main_merge.Standing("refused", merge, "refused"))

    def test_an_accepted_fix_covers_the_merge_only_in_a_head_that_holds_the_fix(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        fix = w.commit("fix.txt", "fix\n", "the reviewed fix")
        holder = w.delivery()
        w.recorded(holder, ("merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge}),
                   ("merge-review", 1, "findings", FINDINGS),
                   ("merge-fix", 1, "done", {"status": "done", "commit": fix, "notes": "n", "tests": []}),
                   ("merge-fixed", 1, "committed", {"verdict": "committed"}),
                   ("merge-rereview", 1, "pass", PASS),
                   ("held", 1, "kept", {"verdict": "kept", "files": [], "named": []}))

        self.assertEqual(land_tally.merge_reviews(holder).accepted, [(merge, fix)])
        self.assertIsNone(self.standing(holder, fix))

        w.worktree_git("reset", "--hard", merge)

        self.assertEqual(self.standing(holder), main_merge.Standing("unreviewed", merge, "unreviewed"))

    def test_an_accepted_range_does_not_cover_a_merge_that_entered_it_off_the_first_parent_line(self):
        w = self.w
        self.conflicting()
        first = self.settle("A\nb\n")
        w.worktree_git("switch", "-c", "side")
        w.advance_main("shared.txt", "a\nB2\n")
        second = self.settle("A\nB2\n")
        w.worktree_git("switch", w.BRANCH)
        w.worktree_git("merge", "--no-ff", "--no-edit", "side")
        entered = w.head()
        holder = w.delivery((first, entered, "kept"))

        self.assertEqual(self.standing(holder), main_merge.Standing("unreviewed", second, "imported"))

        w.worktree_git("reset", "--hard", second)

        self.assertEqual(self.standing(holder), main_merge.Standing("unreviewed", first, "unreviewed"))

    def test_a_merge_of_a_branch_main_later_merged_is_judged_unless_the_fence_holds_it(self):
        w = self.w
        w.advance_main("shared.txt", "a\nb\n")
        w.worktree_git("fetch", "origin")
        w.worktree_git("rebase", "origin/main")
        w.commit("shared.txt", "A\nb\n", "own change")
        w.worktree_git("switch", "-c", "blocker", "origin/main")
        w.commit("shared.txt", "a\nB\n", "the blocker's change")
        w.worktree_git("switch", w.BRANCH)
        w.worktree_git("merge", "--no-ff", "--no-edit", "blocker", check=False)
        (w.worktree / "shared.txt").write_text("A\nB\n", encoding="utf-8")
        w.worktree_git("add", "shared.txt")
        w.worktree_git("commit", "--no-edit")
        merge = w.head()
        self.main_merges("blocker")
        reviews = land_tally.Reviews([], [], [], [])
        blocker = w.worktree_git("rev-parse", "blocker").stdout.strip()

        self.assertEqual(main_merge.standing(w.worktree, reviews, merge, self.tip()),
                         main_merge.Standing("unreviewed", merge, "unreviewed"))
        self.assertIsNone(main_merge.standing(w.worktree, reviews, merge, self.tip(), [blocker]))

    def test_a_head_main_already_holds_keeps_its_hand_settled_merge_in_view(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        self.main_merges(w.BRANCH)

        self.assertEqual(main_merge.standing(w.worktree, land_tally.Reviews([], [], [], []), merge, self.tip()),
                         main_merge.Standing("unreviewed", merge, "unreviewed"))

    def blocker_branch(self) -> str:
        """A blocker branch that holds a hand-settled merge of main, and the run's branch on it plus one commit; the
        blocker's tip."""
        w = self.w
        self.conflicting()
        blocker = self.settle()
        w.commit("run.txt", "run\n", "the run's own commit")
        return blocker

    def test_a_stacked_runs_chain_stops_at_its_blocker(self):
        w = self.w
        blocker = self.blocker_branch()
        holder = w.stacked(blocker)
        reviews = land_tally.merge_reviews(holder)

        self.assertEqual(main_merge.fence(holder, reviews), [blocker])
        self.assertIsNone(main_merge.standing(w.worktree, reviews, w.head(), self.tip(), [blocker]))
        self.assertEqual(main_merge.standing(w.worktree, reviews, w.head(), self.tip()),
                         main_merge.Standing("unreviewed", blocker, "unreviewed"))

    def test_a_stacked_runs_fence_holds_the_blocker_tips_its_syncs_read(self):
        w = self.w
        blocker = self.blocker_branch()
        holder = w.stacked(blocker)
        w.worktree_git("switch", "issue-41-the-blocker")
        second = self.plain()
        moved = w.commit("blocker2.txt", "more\n", "the blocker moves on")
        w.worktree_git("switch", w.BRANCH)
        w.worktree_git("merge", "--no-ff", "--no-edit", "issue-41-the-blocker")
        w.recorded(holder, ("stack-sync-verify", 1, "conflict", {
            "verdict": "conflict", "tip": moved, "blocker": 3, "branch": "b", "files": ["shared.txt"]}), run="root")
        reviews = land_tally.merge_reviews(holder)

        self.assertEqual(main_merge.fence(holder, reviews), [blocker, moved])
        self.assertIsNone(main_merge.standing(w.worktree, reviews, w.head(), self.tip(), [blocker, moved]))
        self.assertEqual(main_merge.standing(w.worktree, reviews, w.head(), self.tip(), [blocker]),
                         main_merge.Standing("unreviewed", second, "imported"))

    def test_the_judge_answers_unreviewed_and_never_none_when_it_cannot_read(self):
        def case(name: str, reason: str, *, holder=None, **given) -> None:
            with self.subTest(name):
                self.w = w = SyncWorld(self)
                self.conflicting(w)
                prepare = given.pop("prepare", None)
                shown = holder(w) if callable(holder) else holder
                shown = prepare(w, shown) if prepare else shown
                ref = given.pop("ref", "HEAD")
                found = main_merge.judge(w.worktree, shown, ref, "main", **given)
                self.assertEqual(found, main_merge.Standing("unreviewed", "", reason))

        def child_of(holder: str, w: SyncWorld) -> Path:
            return [path for path in land_tally.delivery_runs(holder) if path.name != holder.rsplit("/", 1)[-1]][0]

        def corrupt(w, holder):
            with (child_of(holder, w) / "events.jsonl").open("a", encoding="utf-8") as events:
                events.write("not json\n")
            return holder

        def short(w, holder):
            child = child_of(holder, w)
            engine_ledger.append_event(w.runs.root / holder.rsplit("/", 1)[-1], {
                "event": "run_continued", "at": "2026-11-27T12:00:00Z", "step": "call",
                "carry": {"step": "main-merge", "child": child.name,
                          "seen": len(engine_ledger.replay(child / "events.jsonl")) + 1}})
            return holder

        def unreachable(w, holder):
            w.git("remote", "set-url", "origin", f"{w.world.home}/no-such-origin")
            return holder

        def broken_stack(w, holder):
            (w.runs.root / holder.rsplit("/", 1)[-1] / "stack.json").write_text("not json", encoding="utf-8")
            return holder

        def shallow(w, holder):
            merge = self.settle(w=w)
            w.commit("after.txt", "x\n", "a commit on the merge")
            path = w.worktree_git("rev-parse", "--path-format=absolute", "--git-path", "shallow").stdout.strip()
            Path(path).write_text(merge + "\n", encoding="utf-8")
            return holder

        case("no holder", "no_holder")
        case("no run", "no_run", holder="host-a/no-such-run")
        case("unreadable ledger", "ledger_unreadable", holder=lambda w: w.delivery(), prepare=corrupt)
        case("short ledger", "ledger_short", holder=lambda w: w.delivery(), prepare=short)
        case("fetch failed", "fetch_failed", holder=lambda w: w.delivery(), prepare=unreachable)
        case("unknown ref", "git_failed", holder=lambda w: w.delivery(), ref="f" * 40)
        case("stack unreadable", "stack_unreadable", holder=lambda w: w.delivery(), prepare=broken_stack)
        case("shallow", "shallow_history", holder=lambda w: w.delivery(), prepare=shallow)

    def test_the_judge_reads_the_local_tracking_ref_without_fetch(self):
        w = self.w
        self.conflicting()
        merge = self.settle()
        holder = w.delivery()
        w.git("remote", "set-url", "origin", f"{w.world.home}/no-such-origin")

        self.assertEqual(main_merge.judge(w.worktree, holder, "HEAD", "main", fetch=False),
                         main_merge.Standing("unreviewed", merge, "unreviewed"))

    def test_a_merge_of_main_inside_a_merged_lane_is_imported_and_never_covered(self):
        for kind in ("a conflict settled by hand", "a plain merge"):
            with self.subTest(kind):
                self.w = w = SyncWorld(self)
                if kind != "a plain merge":
                    self.conflicting(w)
                w.worktree_git("switch", "-c", "lane")
                lane = self.settle(w=w) if kind != "a plain merge" else self.plain(w)
                w.commit("slice.txt", "slice\n", "the slice")
                w.worktree_git("switch", w.BRANCH)
                w.worktree_git("merge", "--no-ff", "-m", "Merge slice 1 of issue 7", "lane")
                merged = w.head()
                holder = w.delivery((merged, merged, "kept"))

                self.assertEqual(main_merge.standing(w.worktree, land_tally.merge_reviews(holder), merged, self.tip(w)),
                                 main_merge.Standing("unreviewed", lane, "imported"))

    def test_the_named_shapes_of_a_standing(self):
        merge = "1" * 40
        self.assertEqual(main_merge.standing_named(main_merge.Standing("refused", merge, "refused"), "main"),
                         land_tally.refusal_named(merge))
        self.assertEqual(
            main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unreviewed"), "main"),
            [{"finding": f"the branch holds merge {merge} of origin/main, which no review of this run accepted",
              "restates": "a merge of the integration branch no review accepted: no head that holds it lands"}])
        self.assertEqual(
            main_merge.standing_named(main_merge.Standing("unreviewed", merge, "imported"), "main"),
            [{"finding": f"the branch holds merge {merge} of origin/main inside a branch it merged, "
                         "which no review of this run reads",
              "restates": "a merge of the integration branch brought in through a merged branch: "
                          "no head that holds it lands"}])
        self.assertEqual(
            main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unrecorded"), "main"),
            [{"finding": f"the branch holds commit {merge}, which this run did not record making and no review of this "
                         "run accepted",
              "restates": "a commit the run's ledger does not record: no head that holds it lands until a review of "
                          "the run accepts it"}])
        self.assertEqual(
            main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unproven"), "main"),
            [{"finding": f"the branch head {merge} does not hold the base this delivery recorded, so its history cannot "
                         "be proven to be its own commits and accepted merges",
              "restates": "a head the merge judge cannot prove: no head that holds it lands"}])
        self.assertEqual(
            main_merge.standing_named(main_merge.Standing("unreviewed", "", "ledger_short"), "main"),
            [{"finding": "the merge-review record could not be read: ledger_short",
              "restates": "an unreadable merge-review record: no head lands until it reads"}])


if __name__ == "__main__":
    unittest.main()
