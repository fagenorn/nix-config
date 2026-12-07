"""The comparison contract of `agent_tools.delivery.never_rise` (#1455).

Measures the comparison against real git worlds: each rule is counted on its own
on the merge base and on the head commit, and rises only when the branch count
exceeds the base count; a per-file rule rises for a file whose violation grew or
is new, following git renames; a new enforcer over existing violations passes;
only commits are read; no git child writes, fetches or follows an inherited
repository selection or forced colour; and a failed git read is no verdict.

The suite holds `standard:B17`, the 1,500-line size rule, by judging its enforcer
`agent_tools.delivery.size_lint` against real git worlds, so the rule index lists
this enforcer. `RecordHistoryTest` judges the record enforcers of
`agent_tools.delivery.record_lint` against real git worlds.
"""

import contextlib
import gzip
import io
import os
import random
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import comment_lint, never_rise, record_lint, rule_ids, size_lint
from agent_tools.delivery.dotnet_solution import SOLUTION_ROOT
from agent_tools.delivery.never_rise import (
    Enforcer, Finding, Rise, Snapshot, Violation)

from .never_rise_world import (
    commit_all, fixture_env, git, mark_base, merge_no_commit, repo, write)
from .process_liveness import process_alive

TIER = "integration"

REPO_ROOT = Path(__file__).resolve().parents[1]
BAR = REPO_ROOT / "home/common/agent-skills/standards/the-bar.md"

BAD = Enforcer("FX1", lambda snap: [
    Violation("FX1", p, 1) for p in sorted(snap.line_counts) if p.endswith(".bad")])
WORSE = Enforcer("FX3", lambda snap: [
    Violation("FX3", p, 1) for p in sorted(snap.line_counts) if p.endswith(".worse")])
LONG = Enforcer("FX2", lambda snap: [
    Violation("FX2", p, n) for p, n in sorted(snap.line_counts.items()) if n > 3],
    per_file=True)
MEASURED = Enforcer("FX4", lambda snap: [
    Violation("FX4", p, 1, len(snap.blobs[p]))
    for p in sorted(snap.blobs) if p.endswith(".rec") and len(snap.blobs[p]) > 3],
    per_file=True, reads=lambda path: path.endswith(".rec"))


def lines(count, prefix="line"):
    return "".join(f"{prefix} {n}\n" for n in range(count))


def recordings(root):
    return (git(root, "--no-optional-locks", "status", "--porcelain"),
            (Path(root) / ".git/index").stat().st_mtime_ns, git(root, "for-each-ref"))


def one_more_bad(root):
    """Base holds a.bad; the branch adds b.bad. Returns the base revision."""
    write(root, "a.bad", "x\n")
    commit_all(root)
    base = mark_base(root)
    write(root, "b.bad", "x\n")
    commit_all(root)
    return base


FIRST_RISES = (Rise("FX1", 1, 2, (Violation("FX1", "b.bad", 1),)),)


class NeverRiseTest(unittest.TestCase):
    def judge(self, root, enforcers=(BAD,)):
        return never_rise.judge(root, "main", list(enforcers), timeout=60)

    def test_one_more_violation_on_the_branch_fails_naming_the_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            base = one_more_bad(root)
            verdict = self.judge(root)
            self.assertEqual(verdict.rises, FIRST_RISES)
            self.assertEqual(verdict.merge_base, base)
            self.assertEqual(verdict.head, git(root, "rev-parse", "HEAD").strip())

    def test_the_same_count_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.bad", "x\n")
            commit_all(root)
            mark_base(root)
            write(root, "a.bad", "y\n")
            write(root, "c.txt", "z\n")
            commit_all(root)
            self.assertEqual(self.judge(root).rises, ())

    def test_fewer_violations_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.bad", "x\n")
            write(root, "b.bad", "x\n")
            commit_all(root)
            mark_base(root)
            git(root, "rm", "-q", "b.bad")
            commit_all(root)
            self.assertEqual(self.judge(root).rises, ())

    def test_each_rule_is_counted_on_its_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.bad", "x\n")
            write(root, "x.worse", "x\n")
            write(root, "y.worse", "x\n")
            commit_all(root)
            mark_base(root)
            write(root, "b.bad", "x\n")
            git(root, "rm", "-q", "y.worse")
            commit_all(root)
            self.assertEqual(self.judge(root, [BAD, WORSE]).rises, FIRST_RISES)

    def test_the_base_is_the_merge_base_not_the_integration_tip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.bad", "x\n")
            commit_all(root)
            base = git(root, "rev-parse", "HEAD").strip()
            git(root, "branch", "side")
            write(root, "b.bad", "x\n")
            commit_all(root)
            git(root, "checkout", "-q", "side")
            write(root, "c.bad", "x\n")
            commit_all(root)
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
            git(root, "checkout", "-q", "main")
            verdict = self.judge(root)
            self.assertEqual(verdict.merge_base, base)
            self.assertEqual(verdict.rises, FIRST_RISES)

    def test_a_rule_at_zero_rises_from_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "c.txt", "x\n")
            commit_all(root)
            mark_base(root)
            write(root, "a.bad", "x\n")
            commit_all(root)
            self.assertEqual(
                self.judge(root).rises, (Rise("FX1", 0, 1, (Violation("FX1", "a.bad", 1),)),))

    def test_a_renamed_violation_keeps_the_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.bad", "x\n")
            commit_all(root)
            mark_base(root)
            git(root, "mv", "a.bad", "d.bad")
            commit_all(root)
            self.assertEqual(self.judge(root).rises, ())

    def test_a_new_enforcer_with_existing_violations_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            for name in ("a.bad", "b.bad", "c.bad"):
                write(root, name, "x\n")
            commit_all(root)
            mark_base(root)
            write(root, "c.txt", "z\n")
            commit_all(root)
            self.assertEqual(self.judge(root).rises, ())

    def test_the_new_violations_name_only_the_added_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            one_more_bad(root)
            self.assertEqual(self.judge(root).rises[0].new, (Violation("FX1", "b.bad", 1),))

    def test_a_per_file_violation_that_grows_rises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "long.txt", lines(5))
            commit_all(root)
            mark_base(root)
            write(root, "long.txt", lines(6))
            commit_all(root)
            self.assertEqual(
                self.judge(root, [LONG]).rises,
                (Rise("FX2", 1, 1, (Violation("FX2", "long.txt", 6),)),))

    def test_a_per_file_violation_that_holds_passes(self):
        for case, text in (("same size", lines(5, "other")), ("smaller", lines(4))):
            with self.subTest(case), tempfile.TemporaryDirectory() as tmp:
                root = repo(tmp)
                write(root, "long.txt", lines(5))
                commit_all(root)
                mark_base(root)
                write(root, "long.txt", text)
                write(root, "unrelated.txt", "z\n")
                commit_all(root)
                self.assertEqual(self.judge(root, [LONG]).rises, ())

    def test_a_moved_per_file_violation_is_matched_to_its_source(self):
        for case, extra, rises in (
                ("unchanged", "", ()),
                ("grown", "one more\n", (Rise("FX2", 1, 1, (Violation("FX2", "moved.txt", 41),)),))):
            with self.subTest(case), tempfile.TemporaryDirectory() as tmp:
                root = repo(tmp)
                write(root, "long.txt", lines(40))
                commit_all(root)
                mark_base(root)
                git(root, "mv", "long.txt", "moved.txt")
                write(root, "moved.txt", lines(40) + extra)
                commit_all(root)
                self.assertEqual(self.judge(root, [LONG]).rises, rises)

    def test_a_move_git_does_not_pair_is_a_new_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "long.txt", lines(40, "before"))
            commit_all(root)
            mark_base(root)
            git(root, "rm", "-q", "long.txt")
            write(root, "other.txt", lines(40, "entirely different"))
            commit_all(root)
            self.assertEqual(
                self.judge(root, [LONG]).rises,
                (Rise("FX2", 1, 1, (Violation("FX2", "other.txt", 40),)),))

    def test_a_per_file_rule_compares_the_measure_when_a_violation_carries_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.rec", "abcdef\n")
            commit_all(root)
            mark_base(root)
            write(root, "a.rec", "abcdefg\n")
            commit_all(root)
            verdict = self.judge(root, [MEASURED])
            self.assertEqual(
                verdict.rises, (Rise("FX4", 1, 1, (Violation("FX4", "a.rec", 1, 8),)),))

    def test_a_measured_violation_that_holds_or_shrinks_passes(self):
        for name, branch in (("holds", {"a.rec": "abcdef\n", "other.txt": "x\n"}),
                             ("shrinks", {"a.rec": "abcde\n"})):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = repo(tmp)
                write(root, "a.rec", "abcdef\n")
                commit_all(root)
                mark_base(root)
                for relative, text in branch.items():
                    write(root, relative, text)
                commit_all(root)
                self.assertEqual(self.judge(root, [MEASURED]).rises, ())

    def test_the_snapshot_holds_every_committed_blobs_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.txt", b"x\ny")
            write(root, "bin.dat", b"a\0b")
            write(root, "empty.txt", b"")
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            write(root, "a.txt", b"changed\n")
            snapshot = never_rise.read_snapshot(root, head, timeout=60)
            self.assertEqual(
                dict(snapshot.blobs),
                {"a.txt": b"x\ny", "bin.dat": b"a\0b", "empty.txt": b""})
            self.assertEqual(snapshot.line_counts, {"a.txt": 2})

    def test_the_snapshot_keeps_only_the_blobs_asked_for_but_every_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.rec", b"x\ny")
            write(root, "bin.dat", b"a\0b")
            write(root, "empty.txt", b"")
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            snapshot = never_rise.read_snapshot(
                root, head, timeout=60, keep=lambda path: path.endswith(".rec"))
            self.assertEqual(dict(snapshot.blobs), {"a.rec": b"x\ny"})
            self.assertEqual(snapshot.paths, {"a.rec", "bin.dat", "empty.txt"})
            self.assertEqual(snapshot.line_counts, {"a.rec": 2})

    def test_the_verdict_lists_the_added_paths_and_the_renames(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "keep.txt", lines(5))
            write(root, "old.txt", lines(40))
            commit_all(root)
            mark_base(root)
            write(root, "new.txt", "x\n")
            write(root, "empty.txt", b"")
            git(root, "mv", "old.txt", "moved.txt")
            write(root, "keep.txt", lines(5) + "one more\n")
            commit_all(root)
            reading = Enforcer("FX1", BAD.find, reads=lambda path: path.endswith(".txt"))
            verdict = self.judge(root, [reading])
            self.assertEqual(verdict.added, ("empty.txt", "moved.txt", "new.txt"))
            self.assertEqual(dict(verdict.renamed), {"moved.txt": "old.txt"})
            self.assertEqual(
                dict(verdict.rename_blobs),
                {"moved.txt": (lines(40).encode(), lines(40).encode())})

    def test_a_rename_carries_a_violation_only_when_the_enforcer_allows_it(self):
        base = Snapshot("a" * 40, {}, blobs={"a.rec": b"abcdef\n"})
        branch = Snapshot("b" * 40, {}, blobs={"b.rec": b"abcdef\n"})
        renamed = {"b.rec": "a.rec"}
        rows = (
            ("no carries", MEASURED, ()),
            ("carries the pair", Enforcer(
                "FX4", MEASURED.find, per_file=True,
                carries=lambda old, new: old == new), ()),
            ("refuses the pair", Enforcer(
                "FX4", MEASURED.find, per_file=True,
                carries=lambda old, new: False),
             (Rise("FX4", 1, 1, (Violation("FX4", "b.rec", 1, 7),)),)),
        )
        for name, enforcer, expected in rows:
            with self.subTest(name):
                self.assertEqual(
                    never_rise.compare(base, branch, renamed, [enforcer]), expected)

    def test_a_rule_that_follows_no_renames_matches_each_violation_by_path(self):
        total = lambda snap: [Violation("FX6", "surface/total", sum(snap.line_counts.values()))]
        by_path = Enforcer("FX6", total, per_file=True, follows_renames=False)
        through_renames = Enforcer("FX6", total, per_file=True)
        base = Snapshot("a" * 40, {"notes.txt": 5})
        renamed = {"surface/total": "notes.txt"}
        rows = (
            (by_path, {"surface/total": 5}, ()),
            (by_path, {"surface/total": 6},
             (Rise("FX6", 1, 1, (Violation("FX6", "surface/total", 6),)),)),
            (through_renames, {"surface/total": 5},
             (Rise("FX6", 1, 1, (Violation("FX6", "surface/total", 5),)),)),
        )
        for enforcer, counts, expected in rows:
            with self.subTest(follows=enforcer.follows_renames, counts=counts):
                self.assertEqual(
                    never_rise.compare(base, Snapshot("b" * 40, counts), renamed, [enforcer]),
                    expected)

    def test_an_enforcer_emitting_another_rule_is_refused(self):
        snapshot = Snapshot("a" * 40, {"a": 1})
        stray = Enforcer("FX1", lambda snap: [Violation("FX9", "a", 1)])
        with self.assertRaises(ValueError):
            never_rise.compare(snapshot, snapshot, {}, [stray])

    def test_an_uncommitted_violation_is_not_judged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.txt", "x\n")
            commit_all(root)
            mark_base(root)
            write(root, "z.bad", "x\n")
            self.assertEqual(self.judge(root).rises, ())

    def test_judging_writes_nothing_to_the_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            one_more_bad(root)
            before = recordings(root)
            self.assertIsNotNone(self.judge(root))
            self.assertEqual(recordings(root), before)

    def test_a_partial_clone_missing_a_blob_is_no_verdict_and_fetches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "x.py", "x\n")
            commit_all(root)
            mark_base(root)
            bare = Path(tmp) / "bare.git"
            partial = Path(tmp) / "partial"
            git(root, "clone", "-q", "--bare", str(root), str(bare))
            git(bare, "config", "uploadpack.allowFilter", "true")
            git(Path(tmp), "clone", "-q", "--no-checkout", "--filter=blob:none",
                f"file://{bare}", str(partial))
            blob = git(partial, "rev-parse", "HEAD:x.py").strip()
            self.assertIsNone(never_rise.judge(partial, "main", [BAD], 60))
            probe = subprocess.run(
                ["git", "-C", str(partial), "cat-file", "-e", blob],
                env=fixture_env({"GIT_NO_LAZY_FETCH": "1"}), capture_output=True)
            self.assertNotEqual(probe.returncode, 0)

    def test_a_partial_clone_with_some_blobs_present_is_no_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.bad", "x\n")
            commit_all(root)
            base = mark_base(root)
            write(root, "b.bad", "padding line\n" * 200)
            commit_all(root)
            bare = Path(tmp) / "bare.git"
            partial = Path(tmp) / "partial"
            git(root, "clone", "-q", "--bare", str(root), str(bare))
            git(bare, "config", "uploadpack.allowFilter", "true")
            git(Path(tmp), "clone", "-q", "--no-checkout", "--filter=blob:limit=1k",
                f"file://{bare}", str(partial))
            git(partial, "update-ref", "refs/remotes/origin/main", base)
            present = git(partial, "rev-parse", "HEAD:a.bad").strip()
            missing = git(partial, "rev-parse", "HEAD:b.bad").strip()
            for blob, exit_code in ((present, 0), (missing, 1)):
                probe = subprocess.run(
                    ["git", "-C", str(partial), "cat-file", "-e", blob],
                    env=fixture_env({"GIT_NO_LAZY_FETCH": "1"}), capture_output=True)
                self.assertEqual(probe.returncode == 0, exit_code == 0)
            self.assertIsNone(never_rise.judge(partial, "main", [BAD], 60))

    def test_an_inherited_repository_selection_redirects_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "other"
            other.mkdir()
            git(other, "init", "-q", "-b", "main")
            write(other, "o.txt", "o\n")
            commit_all(other)
            before = recordings(other)
            selection = {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
                         "GIT_INDEX_FILE": str(other / ".git/index")}
            with mock.patch.dict(os.environ, selection):
                root = repo(tmp)
                one_more_bad(root)
                verdict = self.judge(root)
            self.assertEqual(verdict.rises, FIRST_RISES)
            self.assertEqual(verdict.head, git(root, "rev-parse", "HEAD").strip())
            self.assertEqual(recordings(other), before)

    def test_forced_colour_changes_no_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            git(root, "config", "color.ui", "always")
            write(root, "a.bad", "x\n")
            write(root, "long.txt", lines(40))
            commit_all(root)
            base = mark_base(root)
            write(root, "b.bad", "x\n")
            git(root, "mv", "long.txt", "moved.txt")
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            self.assertEqual(self.judge(root).rises, FIRST_RISES)
            snapshot = never_rise.read_snapshot(root, head, 60)
            self.assertEqual(
                dict(snapshot.line_counts), {"a.bad": 1, "b.bad": 1, "moved.txt": 40})
            self.assertEqual(
                never_rise.renames(root, base, head, 60), {"moved.txt": "long.txt"})

    def test_no_integration_ref_is_no_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.txt", "x\n")
            commit_all(root)
            self.assertIsNone(self.judge(root))
            self.assertIsNone(never_rise.revisions(root, "main", 60))

    def test_a_plain_directory_is_no_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(self.judge(Path(tmp)))

    def test_the_snapshot_counts_lines_as_git_grep_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "x.py", "a\nb\nc")
            write(root, "y.py", "a\n")
            write(root, "z.py", "")
            write(root, "bin.dat", b"\0\1\2")
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            self.assertEqual(
                dict(never_rise.read_snapshot(root, head, 60).line_counts),
                {"x.py": 3, "y.py": 1})

    def test_the_snapshot_keeps_each_text_file_s_committed_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "x\n")
            write(root, "b.bin", b"\0x")
            write(root, "empty", "")
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            write(root, "a.py", "changed\n")
            self.assertEqual(
                never_rise.read_snapshot(root, head, 60).contents, {"a.py": b"x\n"})

    def test_a_diff_attribute_does_not_change_which_files_are_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, ".gitattributes", "hidden.py -diff\nbinary.py binary\nforced.dat diff\n")
            write(root, "hidden.py", lines(5))
            write(root, "binary.py", lines(4))
            write(root, "forced.dat", b"a\0b\n")
            write(root, "plain.py", lines(3))
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            self.assertEqual(
                dict(never_rise.read_snapshot(root, head, 60).line_counts),
                {".gitattributes": 3, "hidden.py": 5, "binary.py": 4, "plain.py": 3})

    def test_an_integration_branch_git_cannot_be_given_is_no_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            one_more_bad(root)
            self.assertIsNone(never_rise.judge(root, "ma\0in", [BAD], 60))
            self.assertIsNone(never_rise.revisions(root, "ma\0in", 60))

    def test_the_merge_base_belongs_to_the_head_that_was_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.txt", "x\n")
            commit_all(root)
            fork = git(root, "rev-parse", "HEAD").strip()
            git(root, "branch", "other")
            write(root, "b.txt", "x\n")
            commit_all(root)
            mark_base(root)
            git(root, "checkout", "-q", "-b", "feature", fork)
            write(root, "c.txt", "x\n")
            commit_all(root)
            first = git(root, "rev-parse", "HEAD").strip()
            git(root, "checkout", "-q", "other")
            git(root, "reset", "-q", "--hard", "main")
            real_git = never_rise._git
            moves = []

            def git_then_move_head(root_, args, timeout, stdin=None):
                done = real_git(root_, args, timeout, stdin)
                if not moves and "rev-parse" in args and any(
                        str(arg).startswith("HEAD") for arg in args):
                    moves.append(subprocess.run(
                        ["git", "-C", str(root), "checkout", "-q", "other"],
                        env=fixture_env(), capture_output=True, check=True))
                return done
            git(root, "checkout", "-q", "feature")
            with mock.patch.object(never_rise, "_git", git_then_move_head):
                pair = never_rise.revisions(root, "main", 60)
            self.assertEqual(len(moves), 1)
            self.assertEqual(pair, (fork, first))

    def test_a_violation_prints_rule_path_and_line(self):
        self.assertEqual(Violation("FX1", "a b/c.py", 7).text(), "FX1 a b/c.py:7")
        for path, expected in (
                ("a\nb.py", "FX1 a\\nb.py:7"), ("a\\b.py", "FX1 a\\\\b.py:7"),
                ("a\x1cb", "FX1 a\\x1cb:7"), ("a b", "FX1 a\\u2028b:7"),
                ("a\x85b\x7f", "FX1 a\\u0085b\\x7f:7")):
            with self.subTest(path=path):
                text = Violation("FX1", path, 7).text()
                self.assertEqual(text, expected)
                self.assertEqual(len(text.splitlines()), 1)

    def test_an_enforcer_that_cannot_judge_is_raised_not_passed(self):
        def find(snapshot):
            raise never_rise.EnforcerFailed("fx", "broken")
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            one_more_bad(root)
            broken = Enforcer("FX9", find)
            with self.assertRaises(never_rise.EnforcerFailed) as caught:
                self.judge(root, (BAD, broken))
            self.assertEqual(caught.exception.enforcer, "fx")
            self.assertEqual(caught.exception.reason, "broken")
            self.assertEqual(str(caught.exception), "fx: broken")

    def test_an_enforcer_whose_history_read_fails_is_no_verdict(self):
        def find(snapshot):
            raise never_rise.HistoryUnavailable()
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            one_more_bad(root)
            unreadable = Enforcer("FX8", find)
            self.assertIsNone(self.judge(root, (BAD, unreadable)))


def committed_snapshot(root):
    return never_rise.read_snapshot(root, never_rise.resolve_commit(root, "HEAD", 60), 60)


class SnapshotFilesTest(unittest.TestCase):
    def test_a_snapshot_reads_the_committed_bytes_not_the_working_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "pkg/a.py", "one\n")
            commit_all(root)
            write(root, "pkg/a.py", "two\n")
            snap = committed_snapshot(root)
            self.assertEqual(never_rise.read_files(snap, ["pkg/a.py"]), {"pkg/a.py": b"one\n"})
            self.assertEqual(snap.root, root)
            self.assertEqual(set(snap.files), {"pkg/a.py"})

    def test_a_symlink_is_counted_but_is_no_file_to_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "x = 1\n")
            os.symlink("a.py", root / "link.py")
            commit_all(root)
            snap = committed_snapshot(root)
            with self.assertRaises(ValueError):
                never_rise.read_files(snap, ["link.py"])
            self.assertIn("link.py", snap.line_counts)
            self.assertNotIn("link.py", snap.files)

    def test_an_empty_file_is_a_file_with_no_line_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "pyproject.toml", "")
            write(root, "m.py", "x = 1\n")
            write(root, "b.bin", b"\0x")
            commit_all(root)
            snap = committed_snapshot(root)
            self.assertIn("pyproject.toml", snap.files)
            self.assertNotIn("pyproject.toml", snap.line_counts)
            self.assertNotIn("b.bin", snap.files)
            self.assertNotIn("b.bin", snap.line_counts)
            self.assertEqual(never_rise.read_files(snap, ["pyproject.toml"]),
                             {"pyproject.toml": b""})

    def test_a_hand_built_snapshot_reads_nothing(self):
        with self.assertRaises(ValueError):
            never_rise.read_files(Snapshot("a" * 40, {"a": 1}), ["a"])
        self.assertEqual(never_rise.read_files(Snapshot("a" * 40, {"a": 1}), []), {})

    def test_reading_files_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "one\n")
            commit_all(root)
            snap = committed_snapshot(root)
            before = recordings(root)
            never_rise.read_files(snap, ["a.py"])
            self.assertEqual(recordings(root), before)

    def test_a_malformed_batch_is_history_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "one\n")
            commit_all(root)
            snap = committed_snapshot(root)
            oid = snap.files["a.py"]
            other = "f" * 40
            answers = {
                "child failed": None,
                "another oid": f"{other} blob 4\none\n\n".encode(),
                "size not digits": f"{oid} blob x\none\n\n".encode(),
                "payload short": f"{oid} blob 9\none\n".encode(),
                "no terminator": f"{oid} blob 4\none\nX".encode(),
                "missing": f"{oid} missing\n".encode(),
                "not a blob": f"{oid} tree 4\none\n\n".encode(),
                "trailing bytes": f"{oid} blob 4\none\n\nextra".encode()}
            for name, answer in answers.items():
                with self.subTest(name):
                    with mock.patch.object(never_rise, "_git", return_value=answer):
                        with self.assertRaises(never_rise.HistoryUnavailable):
                            never_rise.read_files(snap, ["a.py"])
            self.assertEqual(never_rise.read_files(snap, ["a.py"]), {"a.py": b"one\n"})

    def inside_watch(self, tmp):
        """A repository with one committed file, a directory inside it and a recorder of
        every path opened through `os.open`; returns the root, snapshot, directory and
        the recorded paths with the patched `open`."""
        root = repo(tmp)
        write(root, "a.py", "one\n")
        commit_all(root)
        snap = committed_snapshot(root)
        inside = root / "inside"
        inside.mkdir()
        opened = []
        real_open = os.open

        def watch(path, *args, **kwargs):
            opened.append(os.fspath(path))
            return real_open(path, *args, **kwargs)

        return root, snap, inside, opened, watch

    def test_the_object_id_file_is_never_made_inside_the_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, snap, inside, opened, watch = self.inside_watch(tmp)
            places = {
                "TMPDIR": (mock.patch.object(never_rise.tempfile, "tempdir", None),
                           mock.patch.dict(os.environ, {"TMPDIR": str(inside)})),
                "tempfile.tempdir": (
                    mock.patch.object(never_rise.tempfile, "tempdir", str(inside)),
                    mock.patch.dict(os.environ, {}))}
            for name, (tempdir, environment) in places.items():
                with self.subTest(name):
                    opened.clear()
                    with mock.patch.object(os, "open", watch), tempdir, environment:
                        contents = never_rise.read_files(snap, ["a.py"])
                        cached = never_rise.tempfile.tempdir
                    self.assertEqual(contents, {"a.py": b"one\n"})
                    self.assertEqual([path for path in opened if str(inside) in path], [])
                    self.assertEqual(list(inside.iterdir()), [])
                    if name == "TMPDIR":
                        self.assertIsNone(cached)

    def test_with_no_temporary_directory_outside_the_repository_the_read_is_unread(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, snap, inside, opened, watch = self.inside_watch(tmp)
            head = git(root, "rev-parse", "HEAD").strip()
            names = {name: str(inside) for name in ("TMPDIR", "TEMP", "TMP")}
            with mock.patch.object(never_rise.tempfile, "tempdir", None), \
                    mock.patch.dict(os.environ, names), \
                    mock.patch.object(never_rise, "TEMPORARY_DIRECTORIES", (str(inside),)), \
                    mock.patch.object(os, "getcwd", return_value=str(inside)), \
                    mock.patch.object(os, "open", watch):
                snapshot = never_rise.read_snapshot(root, head, 60)
                with self.assertRaises(never_rise.HistoryUnavailable):
                    never_rise.read_files(snap, ["a.py"])
            self.assertIsNone(snapshot)
            self.assertEqual([path for path in opened if str(inside) in path], [])
            self.assertEqual(list(inside.iterdir()), [])

    def test_a_differently_spelled_name_of_the_repository_is_still_inside_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, snap, inside, opened, watch = self.inside_watch(tmp)
            top = root.resolve()
            real_resolve = Path.resolve

            def respelled(path, *args, **kwargs):
                resolved = real_resolve(path, *args, **kwargs)
                if resolved == top:
                    return Path(top.parent, top.name.swapcase() + "-alias")
                return resolved

            names = {name: str(inside) for name in ("TMPDIR", "TEMP", "TMP")}
            with mock.patch.object(never_rise.tempfile, "tempdir", None), \
                    mock.patch.dict(os.environ, names), \
                    mock.patch.object(never_rise, "TEMPORARY_DIRECTORIES", ()), \
                    mock.patch.object(Path, "resolve", respelled), \
                    mock.patch.object(os, "open", watch):
                with self.assertRaises(never_rise.HistoryUnavailable):
                    never_rise.read_files(snap, ["a.py"])
            self.assertEqual([path for path in opened if str(inside) in path], [])
            self.assertEqual(list(inside.iterdir()), [])

    def test_a_temporary_directory_given_as_bytes_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "one\n")
            commit_all(root)
            snap = committed_snapshot(root)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            with mock.patch.object(never_rise.tempfile, "tempdir", os.fsencode(outside)):
                contents = never_rise.read_files(snap, ["a.py"])
            self.assertEqual(contents, {"a.py": b"one\n"})

    def test_an_object_id_file_that_fails_when_flushed_and_closed_is_an_unread_read(self):
        class FailingRaw(io.RawIOBase):
            def readable(self):
                return True

            def writable(self):
                return True

            def seekable(self):
                return True

            def seek(self, offset, whence=0):
                return 0

            def tell(self):
                return 0

            def write(self, data):
                raise OSError(28, "No space left on device")

        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "one\n")
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            snap = committed_snapshot(root)
            made = mock.Mock(side_effect=lambda **kwargs: io.BufferedRandom(FailingRaw()))
            with mock.patch.object(never_rise.tempfile, "TemporaryFile", made):
                snapshot = never_rise.read_snapshot(root, head, 60)
                with self.assertRaises(never_rise.HistoryUnavailable):
                    never_rise.read_files(snap, ["a.py"])
            self.assertIsNone(snapshot)
            self.assertTrue(made.called)

    def test_a_sigterm_to_the_reader_ends_the_git_group_and_its_holder(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = repo(tmp.name)
        write(root, "a.py", "one\n")
        commit_all(root)
        head = git(root, "rev-parse", "HEAD").strip()
        pid_file = Path(tmp.name) / "holder.pid"
        leader_file = Path(tmp.name) / "leader.pid"
        self.addCleanup(BlobReadBoundTest.kill_holder, pid_file)
        self.addCleanup(BlobReadBoundTest.kill_holder, leader_file)
        bin_dir = stub_git(
            Path(tmp.name),
            f'echo $$ > "{leader_file}"; sleep 60 & echo $! > "{pid_file}"; sleep 60')
        program = (
            "import sys\n"
            "from pathlib import Path\n"
            "from agent_tools.delivery import never_rise\n"
            "never_rise.read_snapshot(Path(sys.argv[1]), sys.argv[2], timeout=60)\n")
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               "PYTHONPATH": str(Path(never_rise.__file__).parents[2])}
        reader = subprocess.Popen(
            [sys.executable, "-c", program, str(root), head], env=env, cwd=tmp.name)
        self.addCleanup(lambda: (reader.kill(), reader.wait()) if reader.poll() is None else None)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (
                pid_file.exists() and pid_file.read_text() and leader_file.exists()
                and leader_file.read_text()):
            time.sleep(0.05)
        self.assertTrue(pid_file.exists() and leader_file.exists(), "cat-file never started")
        holder, leader = int(pid_file.read_text()), int(leader_file.read_text())
        reader.send_signal(signal.SIGTERM)
        self.assertEqual(reader.wait(timeout=10), 128 + signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (process_alive(holder) or process_alive(leader)):
            time.sleep(0.05)
        self.assertFalse(process_alive(holder), "the pipe holder outlived the reader's SIGTERM")
        self.assertFalse(process_alive(leader), "git outlived the reader's SIGTERM")


def finish_within(seconds, call):
    outcome = {}

    def run():
        try:
            outcome["result"] = call()
        except BaseException as error:
            outcome["error"] = error

    worker = threading.Thread(target=run, daemon=True)
    started = time.monotonic()
    worker.start()
    worker.join(seconds)
    elapsed = time.monotonic() - started
    finished = not worker.is_alive()
    if finished and "error" in outcome:
        raise outcome["error"]
    return finished, outcome.get("result"), elapsed


def stub_git(directory, cat_file_body):
    """A `git` in `directory/bin` that runs `cat_file_body` for `cat-file` and the real git
    for every other command; returns the bin directory."""
    real = shutil.which("git")
    bin_dir = Path(directory) / "bin"
    bin_dir.mkdir()
    script = bin_dir / "git"
    script.write_text(
        "#!/bin/sh\n"
        'case " $* " in\n'
        f"*' cat-file '*)\n{cat_file_body}\n;;\n"
        f'*) exec "{real}" "$@" ;;\n'
        "esac\n")
    script.chmod(0o755)
    return bin_dir


def holder_command(pid_file):
    """Shell text that starts, in the background, a process of its own session that keeps
    stdout open for a minute and records its pid in `pid_file`."""
    return (
        f"\"{sys.executable}\" -c 'import os, sys, time; os.setsid(); "
        f"open(sys.argv[1], \"w\").write(str(os.getpid())); time.sleep(60)' "
        f"\"{pid_file}\" &")


class BlobReadBoundTest(unittest.TestCase):
    def read_with(self, cat_file_body, message):
        """Read a one-file snapshot with `cat_file_body` standing in for `cat-file`, under a
        2 s git timeout; asserts the read ended and was unread."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = repo(tmp.name)
        write(root, "a.py", "one\n")
        commit_all(root)
        head = git(root, "rev-parse", "HEAD").strip()
        pid_file = Path(tmp.name) / "holder.pid"
        self.addCleanup(self.kill_holder, pid_file)
        response = Path(tmp.name) / "response.bin"
        blob = git(root, "rev-parse", "HEAD:a.py").strip()
        response.write_bytes(f"{blob} blob 4\none\n\n".encode("ascii"))
        bin_dir = stub_git(
            Path(tmp.name), cat_file_body.format(pid_file=pid_file, response=response))
        path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path}):
            finished, snapshot, elapsed = finish_within(
                10, lambda: never_rise.read_snapshot(root, head, timeout=2))
        self.assertTrue(finished, message)
        self.assertLess(elapsed, 10)
        self.assertIsNone(snapshot)
        return pid_file

    @staticmethod
    def kill_holder(pid_file):
        if pid_file.exists():
            with contextlib.suppress(ValueError, ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)

    def test_a_git_that_never_exits_and_forks_a_pipe_holder_is_unread_at_its_timeout(self):
        pid_file = self.read_with(
            'sleep 60 & echo $! > "{pid_file}"; sleep 60',
            "read_snapshot did not end at its timeout")
        holder = int(pid_file.read_text())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if not process_alive(holder):
                return
            time.sleep(0.05)
        self.fail("the forked pipe holder outlived the timeout")

    def test_a_refused_group_signal_still_ends_the_read_and_the_leader(self):
        refused = PermissionError(1, "Operation not permitted")
        real_popen = subprocess.Popen
        children = []

        def recording_popen(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            if "cat-file" in args[0]:
                children.append(child)
            return child

        self.addCleanup(lambda: [
            (c.kill(), c.wait()) for c in children if c.poll() is None])
        with mock.patch.object(never_rise.os, "killpg", side_effect=refused), \
                mock.patch.object(never_rise.subprocess, "Popen", recording_popen):
            self.read_with("exec sleep 60", "read_snapshot hung on a refused group signal")
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(
            children[0].returncode, "the leader was left running after a refused group signal")

    def test_a_leader_that_survives_both_signals_is_left_after_a_bounded_reap(self):
        refused = PermissionError(1, "Operation not permitted")
        children = []

        class Unkillable(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                if "cat-file" in self.args:
                    children.append(self)

            def kill(self):
                if self in children:
                    raise refused
                super().kill()

        def reap():
            for child in children:
                if child.poll() is None:
                    os.kill(child.pid, signal.SIGKILL)
                    child.wait()

        self.addCleanup(reap)
        with mock.patch.object(never_rise.os, "killpg", side_effect=refused), \
                mock.patch.object(never_rise.subprocess, "Popen", Unkillable), \
                mock.patch.object(never_rise, "REAP_SECONDS", 1):
            self.read_with(
                "exec sleep 60",
                "read_snapshot waited without a bound for a leader that survived both signals")
        self.assertEqual(len(children), 1)
        self.assertIsNone(children[0].poll())

    def test_an_interrupt_while_reading_ends_and_reaps_the_git_child(self):
        children = self.read_interrupted(KeyboardInterrupt, raises=KeyboardInterrupt)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)

    def test_a_read_failure_while_reading_is_unread_and_ends_the_git_child(self):
        children = self.read_interrupted(OSError("read failed"), raises=None)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)

    def read_interrupted(self, error, raises):
        """Read a one-file snapshot whose `cat-file` child sleeps and whose `communicate` raises
        `error`; returns the `cat-file` children, expecting `raises` to propagate when not None."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = repo(tmp.name)
        write(root, "a.py", "one\n")
        commit_all(root)
        head = git(root, "rev-parse", "HEAD").strip()
        children = []

        class Failing(subprocess.Popen):
            def communicate(self, *args, **kwargs):
                if "cat-file" not in self.args:
                    return super().communicate(*args, **kwargs)
                children.append(self)
                raise error

        self.addCleanup(lambda: [c.kill() for c in children if c.poll() is None])
        bin_dir = stub_git(Path(tmp.name), "exec sleep 60")
        path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path}), \
                mock.patch.object(never_rise.subprocess, "Popen", Failing):
            if raises is None:
                self.assertIsNone(never_rise.read_snapshot(root, head, timeout=2))
            else:
                with self.assertRaises(raises):
                    never_rise.read_snapshot(root, head, timeout=2)
        return children

    def test_a_pipe_holder_outside_the_process_group_does_not_hold_the_read(self):
        self.read_with(
            holder_command("{pid_file}") + " sleep 60",
            "read_snapshot waited for a holder outside its process group")

    def test_a_git_that_exits_leaving_only_a_holder_outside_its_group_is_unread_at_its_timeout(
            self):
        pid_file = self.read_with(
            'cat "{response}"; ' + holder_command("{pid_file}"),
            "read_snapshot did not end when git left only a holder outside its group")
        self.assertTrue(pid_file.exists(), "the holder never started")

    def test_a_snapshot_of_six_hundred_blobs_is_read_within_ten_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            for i in range(600):
                write(root, f"blob-{i:03}.txt", f"{i}\n" + ("x" * 63 + "\n") * 64)
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            finished, snapshot, elapsed = finish_within(
                10, lambda: never_rise.read_snapshot(root, head, timeout=60))
            self.assertTrue(finished, "read_snapshot did not finish within 10 s")
            self.assertLess(elapsed, 10)
            self.assertIsNotNone(snapshot)
            self.assertEqual(len(snapshot.blobs), 600)
            self.assertEqual(
                snapshot.blobs["blob-000.txt"], b"0\n" + (b"x" * 63 + b"\n") * 64)
            self.assertEqual(snapshot.blobs["blob-599.txt"][:4], b"599\n")

    def test_git_reads_the_object_ids_from_a_file_and_only_stdout_is_a_pipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "one\n")
            commit_all(root)
            snap = committed_snapshot(root)
            real = subprocess.Popen
            calls = []

            def recording(*args, **kwargs):
                source = kwargs.get("stdin")
                regular = hasattr(source, "fileno") and stat.S_ISREG(
                    os.fstat(source.fileno()).st_mode)
                calls.append((args[0], {**kwargs, "regular": regular}))
                return real(*args, **kwargs)

            with mock.patch.object(never_rise.subprocess, "Popen", recording):
                contents = never_rise.read_files(snap, ["a.py"])
            self.assertEqual(contents, {"a.py": b"one\n"})
            batch = [kwargs for argv, kwargs in calls if "cat-file" in argv]
            self.assertEqual(len(batch), 1)
            kwargs = batch[0]
            self.assertIsNot(kwargs["stdin"], subprocess.PIPE)
            self.assertTrue(kwargs["regular"], "git's standard input was no regular file")
            self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
            self.assertIs(kwargs["stdout"], subprocess.PIPE)

    def test_a_temporary_file_that_cannot_be_made_is_an_unread_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "one\n")
            commit_all(root)
            head = git(root, "rev-parse", "HEAD").strip()
            snap = committed_snapshot(root)
            full = OSError(28, "No space left on device")
            with mock.patch.object(never_rise.tempfile, "TemporaryFile", side_effect=full):
                snapshot = never_rise.read_snapshot(root, head, 60)
                with self.assertRaises(never_rise.HistoryUnavailable):
                    never_rise.read_files(snap, ["a.py"])
            self.assertIsNone(snapshot)


def numbered(count):
    return "".join(f"{i}\n" for i in range(count))


class SizeRuleTest(unittest.TestCase):
    def judge(self, root):
        return never_rise.judge(root, "main", [size_lint.ENFORCER], timeout=60)

    def branch_over(self, base_files, change):
        """Commit `base_files` as the base, apply `change(root)` on the branch, judge: the
        findings, the size rule being a reporting rule that never rises."""
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            for path, count in base_files.items():
                write(root, path, numbered(count))
            write(root, "README", "x\n")
            commit_all(root)
            mark_base(root)
            change(root)
            commit_all(root)
            verdict = self.judge(root)
            self.assertEqual(verdict.rises, ())
            return verdict.findings

    def test_an_over_budget_file_that_grows_is_a_finding(self):
        findings = self.branch_over(
            {"src/big.py": 1600}, lambda root: write(root, "src/big.py", numbered(1601)))
        self.assertEqual(findings, (Finding("B17", "src/big.py", 1601, 1600, 1601),))

    def test_a_file_that_crosses_the_line_reads_from_its_base_size(self):
        findings = self.branch_over(
            {"src/big.py": 1490}, lambda root: write(root, "src/big.py", numbered(1530)))
        self.assertEqual(findings, (Finding("B17", "src/big.py", 1530, 1490, 1530),))

    def test_an_over_budget_file_that_shrinks_passes(self):
        self.assertEqual(self.branch_over(
            {"src/big.py": 1600}, lambda root: write(root, "src/big.py", numbered(1599))), ())

    def test_an_over_budget_file_that_is_unchanged_passes(self):
        self.assertEqual(self.branch_over(
            {"src/big.py": 1600}, lambda root: write(root, "src/other.py", "x\n")), ())

    def test_growing_from_1400_to_1500_passes(self):
        self.assertEqual(self.branch_over(
            {"src/big.py": 1400}, lambda root: write(root, "src/big.py", numbered(1500))), ())

    def test_a_new_1501_line_file_is_a_finding(self):
        findings = self.branch_over(
            {}, lambda root: write(root, "src/new.py", numbered(1501)))
        self.assertEqual(findings, (Finding("B17", "src/new.py", 1501, 0, 1501),))

    def test_an_extensionless_script_is_judged(self):
        for path, text in (
                ("bin/tool", "#!/bin/sh\n" + numbered(1500)),
                ("data/zshrc/common/50-fragment", numbered(1501))):
            with self.subTest(path=path):
                findings = self.branch_over({}, lambda root: write(root, path, text))
                self.assertEqual(findings, (Finding("B17", path, 1501, 0, 1501),))

    def test_a_diff_attribute_does_not_hide_a_new_oversize_file(self):
        def add(root):
            write(root, ".gitattributes", "src/*.py -diff\n*.dat binary\n")
            write(root, "src/new.py", numbered(1501))
            write(root, "src/new.dat", numbered(1501))
        self.assertEqual(self.branch_over({}, add), (
            Finding("B17", "src/new.dat", 1501, 0, 1501),
            Finding("B17", "src/new.py", 1501, 0, 1501)))

    def test_a_planted_csharp_file_under_the_solution_root_counts_until_it_holds_the_budget(self):
        for path in (f"{SOLUTION_ROOT}/Planted/Oversize.cs",
                     f"{SOLUTION_ROOT}/Planted/Planted.csproj",
                     f"{SOLUTION_ROOT}/Planted.slnx"):
            with self.subTest(path=path):
                over = self.branch_over({}, lambda root: write(root, path, numbered(1501)))
                self.assertEqual(over, (Finding("B17", path, 1501, 0, 1501),))
                self.assertEqual(
                    self.branch_over({}, lambda root: write(root, path, numbered(1500))), ())

    def test_a_long_document_or_data_file_is_not_judged(self):
        for path in ("docs/long.md", "data/table.json", "LICENSE"):
            with self.subTest(path=path):
                self.assertEqual(self.branch_over(
                    {}, lambda root: write(root, path, numbered(2000))), ())

    def test_a_moved_over_budget_file_that_holds_passes(self):
        self.assertEqual(self.branch_over(
            {"src/big.py": 1600}, lambda root: git(root, "mv", "src/big.py", "src/moved.py")), ())

    def test_a_moved_over_budget_file_that_grows_is_a_finding(self):
        def move_and_grow(root):
            git(root, "mv", "src/big.py", "src/moved.py")
            write(root, "src/moved.py", numbered(1601))
        self.assertEqual(self.branch_over({"src/big.py": 1600}, move_and_grow),
                         (Finding("B17", "src/moved.py", 1601, 1600, 1601),))


def bare_marker(rule):
    """A bare suppression marker, assembled so this file holds no literal marker."""
    return "suppress" + "-standard:" + rule


class BareMarkerOnReportingRuleTest(unittest.TestCase):
    """A bare marker is a rule about how suppressions are written: it gates even where the
    rule it names only reports its size, length or count."""

    def judge(self, enforcer, base_files, branch_files):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            for path, text in base_files.items():
                write(root, path, text)
            commit_all(root)
            mark_base(root)
            for path, text in branch_files.items():
                write(root, path, text)
            commit_all(root)
            return never_rise.judge(root, "main", [enforcer], timeout=60)

    def test_a_bare_marker_for_a_reporting_per_file_rule_rises(self):
        verdict = self.judge(
            size_lint.ENFORCER, {"src/a.py": "x = 1\n"},
            {"src/a.py": "x = 1\nx = 2  # " + bare_marker("B17") + "\n"})
        self.assertEqual(verdict.rises, (Rise("B17", 0, 1, (Violation("B17", "src/a.py", 2),)),))
        self.assertEqual(verdict.findings, ())

    def test_a_bare_marker_for_a_reporting_count_rule_rises(self):
        verdict = self.judge(
            comment_lint.enforcers(None)[0], {"src/a.py": "x = 1\n"},
            {"src/a.py": "x = 1\nx = 2  # " + bare_marker("B18") + "\n"})
        self.assertEqual(verdict.rises, (Rise("B18", 0, 1, (Violation("B18", "src/a.py", 2),)),))
        self.assertEqual(verdict.findings, ())

    def test_a_bare_marker_beside_a_growing_size_rises_and_the_growth_reports(self):
        verdict = self.judge(
            size_lint.ENFORCER, {"src/big.py": numbered(1600)},
            {"src/big.py": numbered(1601) + "x = 2  # " + bare_marker("B17") + "\n"})
        self.assertEqual(verdict.rises, (Rise("B17", 0, 1, (Violation("B17", "src/big.py", 1602),)),))
        self.assertEqual(verdict.findings, (Finding("B17", "src/big.py", 1602, 1600, 1602),))

    def test_a_real_count_growth_of_a_reporting_rule_is_a_finding_and_no_rise(self):
        verdict = self.judge(
            comment_lint.enforcers(None)[0], {"src/a.py": "x = 1\n"},
            {"src/a.py": "x = 1\n# see issue 12\n"})
        self.assertEqual(verdict.rises, ())
        self.assertEqual(verdict.findings, (Finding("B18", "src/a.py", 2, 0, 1),))


class ConsolePageGzipTest(unittest.TestCase):
    """A console page over its gzip cap is a second B17 violation of the file, in compressed bytes."""

    PAGE = "python/agent_tools/console/page.html"

    @staticmethod
    def snapshot(size):
        noise = random.Random(7).randbytes(size)
        return Snapshot("a" * 40, {}, contents={ConsolePageGzipTest.PAGE: noise})

    def test_a_page_over_its_cap_reports_its_gzip_bytes_and_one_under_it_reports_nothing(self):
        self.assertEqual(size_lint.find(self.snapshot(70000)), [])
        over = size_lint.find(self.snapshot(80000))
        compressed = len(gzip.compress(self.snapshot(80000).contents[self.PAGE], 9))
        self.assertGreater(compressed, 77824)
        self.assertEqual(over, [Violation("B17", self.PAGE, 1, compressed, "gzip")])

    def test_a_page_that_grows_past_its_cap_is_a_finding_in_gzip_bytes(self):
        rises, found = never_rise.compare_all(
            self.snapshot(80000), self.snapshot(90000), {}, [size_lint.ENFORCER])
        sizes = [len(gzip.compress(self.snapshot(n).contents[self.PAGE], 9)) for n in (80000, 90000)]
        self.assertEqual((rises, found), ((), (Finding("B17", self.PAGE, 1, *sizes),)))


class MergeOfMainTest(unittest.TestCase):
    """The shape of the 1805 failure: main's lines and the change's own lines reach the head
    together through a merge of main and cross a line neither crossed alone."""

    LIB = "import os\n\n{block}def f():\n    return os.sep\n"

    @staticmethod
    def lines(prefix, count):
        return "".join(f"{prefix}{i} = {i}\n" for i in range(count))

    def test_growth_through_a_merge_of_main_fails_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "view.py", self.lines("v", 1450))
            write(root, "lib.py", self.LIB.format(block="# c1\n# c2\n# c3\n"))
            write(root, "other.py", self.lines("o", 1510))
            write(root, "util.py", "x = 1\n")
            commit_all(root, "fork")
            git(root, "checkout", "-q", "-b", "side")
            git(root, "checkout", "-q", "main")
            write(root, "view.py", self.lines("m", 40) + self.lines("v", 1450))
            write(root, "lib.py", self.LIB.format(block="# m0\n# c1\n# c2\n# c3\n"))
            write(root, "other.py", self.lines("o", 1560))
            write(root, "util.py", "# " + "w" * 128 + "\nx = 1\n")
            commit_all(root, "main")
            main_tip = mark_base(root)
            git(root, "checkout", "-q", "side")
            write(root, "view.py", self.lines("v", 1450) + self.lines("s", 40))
            write(root, "lib.py", self.LIB.format(block="# c1\n# c2\n# c3\n# s1\n# s2\n"))
            commit_all(root, "side")
            merge_no_commit(root, "main")
            write(root, "view.py", self.lines("m", 40) + self.lines("v", 1450) + self.lines("s", 40))
            write(root, "lib.py", self.LIB.format(block="# m0\n# c1\n# c2\n# c3\n# s1\n# s2\n"))
            write(root, "other.py", self.lines("o", 1560))
            write(root, "util.py", "# " + "w" * 128 + "\nx = 1\n")
            commit_all(root, "merge main")
            verdict = never_rise.judge(
                root, "main", [size_lint.ENFORCER, *comment_lint.enforcers(None)], timeout=60)
        self.assertEqual(verdict.merge_base, main_tip)
        self.assertEqual(verdict.rises, ())
        self.assertEqual(verdict.findings, (
            Finding("B17", "view.py", 1530, 1490, 1530),
            Finding("B19", "lib.py", 3, 0, 1)))


class ReportingBaseTest(unittest.TestCase):
    """A reporting rule's base is judged before reasoned suppressions and its new count
    violations are matched to the base through the hunks, so a shrunk file, a moved block and
    a removed reasoned marker raise no finding."""

    BLOCK = "".join(f"# comment {n}\n" for n in range(6))

    @staticmethod
    def code(count, prefix="x"):
        return "".join(f"{prefix}{i} = {i}\n" for i in range(count))

    def test_a_shrunk_file_and_a_removed_suppression_raise_no_finding(self):
        marker = "x = 1  # " + bare_marker("B17") + " kept whole"
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", self.code(99) + self.BLOCK + "y = 1\n")
            write(root, "big.py", self.code(1599, "b") + marker + "\n")
            commit_all(root)
            mark_base(root)
            write(root, "a.py", self.code(89) + self.BLOCK + "y = 1\n")
            write(root, "b.py", "z = 1\n" + self.BLOCK)
            write(root, "big.py", self.code(1599, "b"))
            commit_all(root)
            verdict = never_rise.judge(
                root, "main", [size_lint.ENFORCER, *comment_lint.enforcers(None)], timeout=60)
        self.assertEqual(verdict.rises, ())
        self.assertEqual(verdict.findings, (Finding("B19", "b.py", 2, 1, 2),))

    def test_a_carried_suppressed_violation_does_not_hide_an_added_one(self):
        marked = f"# comment 0 {bare_marker('B19')} kept whole\n" + self.BLOCK.split("\n", 1)[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "a.py", "z = 1\n" + marked)
            commit_all(root)
            mark_base(root)
            write(root, "b.py", "z = 1\n" + self.BLOCK)
            commit_all(root)
            verdict = never_rise.judge(root, "main", [*comment_lint.enforcers(None)], timeout=60)
        self.assertEqual(verdict.findings, (Finding("B19", "b.py", 2, 1, 1),))


class SizeLintOutputTest(unittest.TestCase):
    def run_command(self, *arguments):
        return subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.size_lint", *arguments],
            capture_output=True, text=True, timeout=60, env=fixture_env())

    def committed(self, tmp, files):
        root = repo(tmp)
        for path, count in files.items():
            write(root, path, numbered(count))
        commit_all(root)
        return root

    def test_each_violation_prints_rule_path_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.committed(tmp, {"a.py": 1501, "b/c.py": 1502, "d.py": 10, "e.md": 2000})
            done = self.run_command("--repo-root", str(root))
            self.assertEqual((done.returncode, done.stdout), (1, "B17 a.py:1501\nB17 b/c.py:1502\n"))
        with tempfile.TemporaryDirectory() as tmp:
            root = self.committed(tmp, {"d.py": 10})
            done = self.run_command("--repo-root", str(root))
            self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_a_path_with_a_line_break_prints_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.committed(tmp, {"x\ny.py": 1501})
            done = self.run_command("--repo-root", str(root))
            self.assertEqual((done.returncode, done.stdout), (1, "B17 x\\ny.py:1501\n"))

    def test_a_subdirectory_root_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.committed(tmp, {"a.py": 1501, "docs/standards/s.md": 3})
            done = self.run_command("--repo-root", str(root / "docs/standards"))
            self.assertEqual((done.returncode, done.stdout), (2, ""))
            self.assertTrue(done.stderr.startswith("size-lint: "), done.stderr)

    def test_resolving_a_revision_fetches_nothing_in_a_partial_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "x.py", "x\n")
            commit_all(root)
            bare = Path(tmp) / "bare.git"
            partial = Path(tmp) / "partial"
            git(root, "clone", "-q", "--bare", str(root), str(bare))
            git(bare, "config", "uploadpack.allowFilter", "true")
            git(Path(tmp), "clone", "-q", "--no-checkout", "--filter=blob:none",
                f"file://{bare}", str(partial))
            blob = git(partial, "rev-parse", "HEAD:x.py").strip()
            done = self.run_command("--repo-root", str(partial), "--revision", blob)
            self.assertEqual((done.returncode, done.stdout), (2, ""))
            self.assertTrue(done.stderr.startswith("size-lint: "), done.stderr)
            probe = subprocess.run(
                ["git", "-C", str(partial), "cat-file", "-e", blob],
                env=fixture_env({"GIT_NO_LAZY_FETCH": "1"}), capture_output=True)
            self.assertNotEqual(probe.returncode, 0)

    def test_a_relative_root_exits_2(self):
        done = self.run_command("--repo-root", "repo")
        self.assertEqual(done.returncode, 2)
        self.assertTrue(done.stderr.startswith("size-lint: "))
        with tempfile.TemporaryDirectory() as tmp:
            root = self.committed(tmp, {"a.py": 1501})
            done = subprocess.run(
                [sys.executable, "-m", "agent_tools.delivery.size_lint", "--repo-root", "."],
                capture_output=True, text=True, timeout=60, env=fixture_env(), cwd=root)
            self.assertEqual((done.returncode, done.stdout), (2, ""))

    def test_the_rule_id_is_a_rule_of_the_bar(self):
        self.assertIn(size_lint.RULE_ID, rule_ids.sections(BAR.read_text(encoding="utf-8")))

    def test_the_command_is_a_row_of_the_command_table(self):
        table = (REPO_ROOT / "lib/agent-tools.nix").read_text("utf-8")
        self.assertIn('"size-lint" = "delivery.size_lint";', table)


class RecordHistoryTest(unittest.TestCase):
    P = "docs/areas/a/adr/001-a.md"

    def judge(self, root):
        return never_rise.judge(root, "main", record_lint.RECORD_ENFORCERS, timeout=60)

    def test_an_added_empty_record_breaches_the_form_and_is_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "README.md", "x\n")
            commit_all(root)
            mark_base(root)
            write(root, self.P, b"")
            commit_all(root)
            verdict = self.judge(root)
            self.assertEqual(
                verdict.rises, (Rise("B22", 0, 1, (Violation("B22", self.P, 1, 1),)),))
            self.assertEqual(record_lint.added_records(verdict), [self.P])

    def test_an_over_cap_guide_moved_into_a_record_is_a_finding_and_is_listed(self):
        moved = "docs/areas/a/adr/002-b.md"
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "docs/guides/old.md", b"# Guide\n\n" + b"x" * 2000 + b"\n")
            commit_all(root)
            mark_base(root)
            (root / "docs/areas/a/adr").mkdir(parents=True)
            git(root, "mv", "docs/guides/old.md", moved)
            write(root, moved, "# ADR-a-002 \u2014 B\n\n".encode() + b"x" * 2000 + b"\n")
            commit_all(root)
            verdict = self.judge(root)
            self.assertEqual(dict(verdict.renamed), {moved: "docs/guides/old.md"})
            self.assertEqual(verdict.rises, ())
            self.assertEqual(verdict.findings, (Finding("B21", moved, 3, 0, 2020),))
            self.assertEqual(record_lint.added_records(verdict), [moved])

    def test_a_guide_moved_into_a_record_is_listed_and_a_moved_record_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, "docs/guides/old.md",
                  "# Old guide\n\n- **Status:** draft\nHow the cache warms up after a restart.\n")
            write(root, self.P, "# ADR-a-001 \u2014 T\n\nOne paragraph about the queue backend choice.\n")
            commit_all(root)
            mark_base(root)
            git(root, "mv", "docs/guides/old.md", "docs/areas/a/adr/002-b.md")
            (root / "docs/areas/b/adr").mkdir(parents=True)
            git(root, "mv", self.P, "docs/areas/b/adr/001-a.md")
            commit_all(root)
            verdict = self.judge(root)
            self.assertEqual(
                record_lint.added_records(verdict), ["docs/areas/a/adr/002-b.md"])
            self.assertEqual(verdict.rises, (Rise("B22", 0, 1, (
                Violation("B22", "docs/areas/a/adr/002-b.md", 3, 1),)),))

    def test_a_renamed_over_cap_record_may_not_grow_through_its_header(self):
        prose = "".join(f"Line {n} of the context about the queue backend.\n" for n in range(40))
        old = "docs/areas/a/adr/001-x.md"
        moved = "docs/areas/b/adr/002-x.md"
        header = "# ADR-a-001 \u2014 X\n\n"
        rows = {
            "a padded header title": (
                "# ADR-b-002 \u2014 X" + " padded" * 150 + "\n\n**Formerly:** ADR-a-001\n\n", True),
            "a padded Formerly line": (
                "# ADR-b-002 \u2014 X\n\n**Formerly:** ADR-a-001" + " " * 1000 + "\n\n", True),
            "a well-formed migration": ("# ADR-b-002 \u2014 X\n\n**Formerly:** ADR-a-001\n\n", False),
        }
        for name, (new_head, rises) in rows.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = repo(tmp)
                write(root, old, header + prose)
                commit_all(root)
                mark_base(root)
                (root / "docs/areas/b/adr").mkdir(parents=True)
                git(root, "mv", old, moved)
                write(root, moved, new_head + prose)
                commit_all(root)
                verdict = self.judge(root)
                self.assertEqual(dict(verdict.renamed), {moved: old})
                self.assertGreater(len((header + prose).encode()), 1500)
                self.assertEqual(verdict.rises, ())
                self.assertEqual(tuple(finding.rule for finding in verdict.findings),
                                 ("B21",) if rises else ())
                self.assertEqual(record_lint.added_records(verdict), [moved] if rises else [])

    def test_a_similar_superseding_record_is_judged_and_listed_as_added(self):
        prose = "".join(f"Line {n} of the context about the queue backend.\n" for n in range(8))
        new = "docs/areas/a/adr/002-new.md"
        with tempfile.TemporaryDirectory() as tmp:
            root = repo(tmp)
            write(root, self.P, "# ADR-a-001 \u2014 Old\n\n- **Status:** accepted\n\n## Context\n\n" + prose)
            commit_all(root)
            mark_base(root)
            git(root, "rm", "-q", self.P)
            write(root, new, "# ADR-a-002 \u2014 New\n\n- **Status:** accepted\n\n" + prose
                  + "Superseded by the new backend.\n")
            commit_all(root)
            verdict = self.judge(root)
            self.assertEqual(dict(verdict.renamed), {new: self.P})
            self.assertEqual(record_lint.added_records(verdict), [new])
            self.assertEqual(verdict.rises, (Rise("B22", 1, 1, (Violation("B22", new, 3, 2),)),))


if __name__ == "__main__":
    unittest.main()
