"""`issue-setup main-conflict`, `merge-sides` and `merge-unsettled` (issue 2368): what a branch's conflict with the
integration branch is, whether a merge resolution kept one side whole, and whether an unsettled merge was left or
aborted, over a real git project with a local bare origin."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld

TIER = "integration"  # the commands run in process over a real git project with a local bare origin

setUpModule = install_platform_manifest_in_environ

MERGE_MESSAGE = "Merge pull request #41 from o/teach-b\n\nTeach b"


class MainMergeTest(unittest.TestCase):
    def setUp(self):
        self.w = SyncWorld(self)

    def conflicting(self, message: str | None = MERGE_MESSAGE) -> str:
        """The fixture: the base file, the branch's change to line 1, main's change to line 2 (adjacent lines conflict)."""
        w = self.w
        w.advance_main("shared.txt", "a\nb\n")
        w.sync(w.unstacked)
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

    def unsettled(self, head: str, notes: str, files: list[str] | None = None) -> tuple[int, dict]:
        w = self.w
        return w.run(["merge-unsettled", "--worktree-path", str(w.worktree), "--head", head,
                      "--files", json.dumps(files if files is not None else ["shared.txt"]), "--notes", notes])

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

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"], answer["files"], answer["named"], answer["intent"]),
                         (0, "clean", [], [], []), answer)

        w.sync(w.unstacked)
        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"], answer["files"], answer["named"], answer["intent"]),
                         (0, "current", [], [], []), answer)

    def test_main_conflict_answers_resolved_when_head_holds_a_hand_resolved_merge_and_main_moved_cleanly(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")  # the builder's merge of main, settled to the branch's whole file
        before = w.head()
        tip = w.advance_main("other.txt", "x\n")  # main moves on in a file the branch never touched

        code, answer = self.conflict()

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
                self.assertEqual([each["restates"] for each in answer["named"]],
                                 ["a resolution of origin/main that no review has passed"])
        code, answer = self.conflict("--holder", w.delivery((merge, "kept")))
        self.assertEqual((code, answer["named"]), (0, []), answer)  # a passed resolution is named no more

    def test_integration_sync_does_not_answer_current_or_merged_for_a_held_resolution_no_review_has_passed(self):
        for moved in (False, True):
            with self.subTest(main_moved_cleanly=moved):
                self.w = w = SyncWorld(self)
                self.conflicting()
                merge = self.resolve_with("ours")  # a one-sided M1 a review refused: no pass is recorded for it
                tip = w.advance_main("other.txt", "x\n") if moved else w.git("rev-parse", "origin/main")

                code, answer = w.sync(w.delivery((merge, "one-sided")))

                self.assertEqual((code, answer["verdict"], answer["files"], answer["tip"]), (0, "conflict", [], tip), answer)
                self.assertEqual(answer["behind"], 1 if moved else 0)
                self.assertEqual([each["restates"] for each in answer["named"]],
                                 ["a resolution of origin/main that no review has passed"])
                self.assertEqual(w.worktree_git("merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode, 0)

    def test_integration_sync_answers_current_or_merged_once_a_review_passed_the_resolution(self):
        for moved, verdict in ((False, "current"), (True, "merged")):
            with self.subTest(main_moved_cleanly=moved):
                self.w = w = SyncWorld(self)
                self.conflicting()
                merge = self.resolve_with("ours")
                if moved:
                    w.advance_main("other.txt", "x\n")

                code, answer = w.sync(w.delivery((merge, "kept")))

                self.assertEqual((code, answer["verdict"]), (0, verdict), answer)

    def test_main_conflict_reads_a_held_resolution_from_its_first_parent_when_main_moves_with_a_conflicting_change(self):
        w = self.w
        self.conflicting()
        merge = self.resolve_with("ours")  # a one-sided resolution no review has passed
        before = w.head()
        tip = w.advance_main("shared.txt", "a\nB2\n")  # main moves again, in a way that conflicts with the resolution

        code, answer = self.conflict()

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
                code, answer = self.conflict()
                self.assertEqual((code, answer["verdict"]), (0, verdict), answer)
                self.assertEqual(answer["since"], w.git("rev-parse", f"{first}^1"))  # from before M1, not from M2's parent
                self.assertEqual(answer["head"], before)

    def test_main_conflict_starts_after_the_head_a_passed_review_recorded_and_ignores_one_that_did_not_pass(self):
        w = self.w
        first, second = self.two_merges()
        w.advance_main("other.txt", "x\n")
        before_first = w.git("rev-parse", f"{first}^1")
        for reads, verdict, since, why in (
                ([(second, "kept")], "clean", second, "the review passed everything in HEAD"),
                ([(first, "kept")], "resolved", first, "the review passed M1 only, so M2 is still under review"),
                ([(second, "one-sided")], "resolved", before_first, "a refused review passed nothing"),
                ([("f" * 40, "kept")], "resolved", before_first, "a pass at a head the branch does not hold"),
                ([(first, "kept"), (second, "one-sided")], "resolved", first, "the latest pass counts, not the latest read")):
            with self.subTest(why):
                code, answer = self.conflict("--holder", w.delivery(*reads))
                self.assertEqual((code, answer["verdict"], answer["since"]), (0, verdict, since), answer)

    def test_main_conflict_reads_a_conflict_with_no_held_resolution_from_head(self):
        w = self.w
        self.conflicting()

        code, answer = self.conflict()

        self.assertEqual((code, answer["verdict"], answer["since"]), (0, "conflict", w.head()), answer)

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

        code, answer = self.conflict()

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

    def test_merge_sides_names_origins_whole_version(self):
        self.conflicting()
        merge = self.resolve_with("theirs")

        code, answer = self.sides(merge)

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "one-sided", ["shared.txt"]), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt",
                                            "restates": "a resolution that keeps origin/main's whole version of the file"}])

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
        self.merge_into_worktree()
        self.assertTrue(self.merge_head())

        code, answer = self.unsettled(head, "unsure")

        self.assertEqual((code, answer["verdict"], answer["files"]), (0, "aborted", ["shared.txt"]), answer)
        self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": "unsure"}])
        self.assertIn("aborted", answer["detail"])
        self.assertFalse(self.merge_head())
        self.assertEqual((w.head(), self.porcelain()), (head, ""))

    def test_merge_unsettled_with_no_notes_names_the_files_and_that_the_builder_gave_no_reply(self):
        w = self.w
        self.conflicting()
        head = w.head()
        self.merge_into_worktree()

        code, answer = w.run(["merge-unsettled", "--worktree-path", str(w.worktree), "--head", head,
                              "--files", json.dumps(["shared.txt"])])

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
                self.assertEqual([each["restates"] for each in answer["named"]],
                                 ["a resolution of origin/main that no review has passed"])
                self.assertEqual((w.head(), self.porcelain()), (before, ""))
        code, answer = self.held("--holder", w.delivery((merge, "kept")))
        self.assertEqual((code, answer["verdict"], answer["named"]), (0, "none", []), answer)

    def test_main_held_is_none_for_a_branch_with_no_hand_settled_merge_and_names_what_it_could_not_read(self):
        w = self.w
        self.conflicting()

        code, answer = self.held("--holder", w.unstacked)
        self.assertEqual((code, answer["verdict"], answer["named"]), (0, "none", []), answer)

        code, answer = w.run(["main-held", "--worktree-path", str(w.worktree), "--branch", "other"])
        self.assertEqual((code, answer["verdict"]), (1, "error"), answer)
        self.assertEqual(answer["named"], [{"finding": "the conflict with the integration branch could not be read",
                                            "restates": answer["detail"]}])

    def test_merge_unsettled_files_must_be_a_json_list_of_strings(self):
        w = self.w
        code, answer = w.run(["merge-unsettled", "--worktree-path", str(w.worktree), "--head", w.head(),
                              "--files", '"shared.txt"', "--notes", "n"])

        self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "usage"), answer)


if __name__ == "__main__":
    unittest.main()
