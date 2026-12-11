"""The look gate's own-files carry, and a release's honouring of it, at the lifecycle guard's merge seam.

These cases borrow the look-gate world of `ClaudePermissionGuardTest` (its fixture, its
helpers and its constants) without inheriting its tests, because that file is past the
file-size bar and may not grow.
"""
import importlib.util
import json
import unittest
from pathlib import Path

from agent_tools.delivery import look_marker

from . import test_claude_permission_guard as guard_tests

TIER = "nightly"  # the guard under test comes from a host build


class OwnFilesCarryGuardTest(unittest.TestCase):
    for _name, _member in vars(guard_tests.ClaudePermissionGuardTest).items():
        inherited = _name.startswith(("test_", "__")) or _name in vars(unittest.TestCase)
        if _name in {"setUpClass", "tearDownClass"} or not inherited:
            locals()[_name] = _member
    del _name, _member, inherited

    def own_files_line(self, cid, a, h, association="OWNER", rule=look_marker.OWN_FILES_RULE):
        body = look_marker.carry_body(1200, 1300, a, h, None, rule=look_marker.OWN_FILES_RULE)
        # The page-files rule is retired and has no writer: its line is the own-files line renamed.
        return {"id": cid, "body": body.replace("rule=own-files", f"rule={rule}"),
                "updated_at": "2026-11-16T10:00:00Z", "author_association": association}

    def test_an_own_files_carry_does_not_admit_an_approval_across_a_main_merge(self):
        a, h, x = self.LOOK_APPROVED, self.LOOK_HEAD, self.LOOK_X
        compares = self.merges_world([(h, [a, x])])
        for name, comments in {
            "a pictured approval, own-files": [
                self.look_pics_comment(10, a), self.own_files_line(11, a, h)],
            "a pictureless approval, own-files": [
                self.look_comment(10, head=a), self.own_files_line(11, a, h)],
            "a pictured approval, page-files": [
                self.look_pics_comment(10, a), self.own_files_line(11, a, h, rule="page-files")],
            "a pictureless approval, page-files": [
                self.look_comment(10, head=a), self.own_files_line(11, a, h, rule="page-files")],
        }.items():
            with self.subTest(case=name):
                result = self.run_guard(
                    self.LOOK_PINNED, self.look_repo(),
                    self.look_carry_env(comments, compares, look_files={}))
                self.assert_look_refusal(result)

    def test_the_look_gate_refuses_each_shape_an_own_files_carry_does_not_cover(self):
        repo = self.look_repo()
        a, h, x, t = self.LOOK_APPROVED, self.LOOK_HEAD, self.LOOK_X, self.LOOK_T
        pics, line = self.look_pics_comment(10, a), self.own_files_line(11, a, h)
        merged = self.merges_world([(h, [a, x])])
        own = self.merges_world([(h, [a, x])])
        own[f"{a}...{h}"] = self.look_compare([self.DOC, self.PAGE])
        edited = self.merges_world([(h, [a, x])])
        edited[f"{self.LOOK_BASE}...{h}"]["files"] = self.look_compare([self.PAGE, self.DOC])["files"]
        many = self.merges_world([(h, [a, x])])
        many[f"{a}...{h}"] = self.look_compare([f"docs/d{n}.md" for n in range(300)])
        diverged = self.merges_world([(h, [a, x])])
        diverged[f"{a}...{h}"]["status"] = "diverged"
        first, *sentences = look_marker.carry_body(1200, 1300, a, h, self.LOOK_DIGEST).split("\n")
        assert first.endswith(" -->")
        both = {**line, "body": "\n".join(
            [first[:-len(" -->")] + " rule=own-files -->"] + sentences)}
        cases = {
            "no line": ([pics], merged),
            "a merge that brought in an own file": ([pics, line], own),
            "a merge that itself edits a file neither side touched": ([pics, line], edited),
            "a one-parent commit": ([pics, line], self.merges_world([(h, [a])])),
            "a pull request commit as second parent": (
                [pics, line], self.merges_world([(t, [a]), (h, [t, a])])),
            "a line naming another head": ([pics, self.own_files_line(11, a, t)], merged),
            "a collaborator's line": (
                [pics, self.own_files_line(11, a, h, association="COLLABORATOR")], merged),
            "a line that was ended": ([pics, line, self.look_end_comment(12, of=11)], merged),
            "a line naming own-files and pictures": ([pics, both], merged),
            "a later changes answer": (
                [pics, line, self.look_comment(12, head=x, answer="changes")], merged),
            "a compare of 300 files": ([pics, line], many),
            "A...H diverged": ([pics, line], diverged),
        }
        for name, (comments, compares) in cases.items():
            with self.subTest(case=name):
                result = self.run_guard(
                    self.LOOK_PINNED, repo,
                    self.look_carry_env(comments, compares, look_files={}))
                self.assert_look_refusal(result)


class ReleaseLookGuardTest(unittest.TestCase):
    """A release admits an issue whose own pull request merged into the integration branch under a carried approval."""
    for _name, _member in vars(guard_tests.ClaudePermissionGuardTest).items():
        inherited = _name.startswith(("test_", "__")) or _name in vars(unittest.TestCase)
        if _name in {"setUpClass", "tearDownClass"} or not inherited:
            locals()[_name] = _member
    del _name, _member, inherited

    OLD = 1300
    M, P, H, A, X = "2" * 40, "3" * 40, "6" * 40, "5" * 40, "8" * 40
    MERGE = ("gh pr merge 1484 --repo elevenyellow/nodocom --merge --match-head-commit "
             + guard_tests.ClaudePermissionGuardTest.HEAD_SHA)

    def own_files_line(self, cid):
        return {"id": cid, "body": look_marker.carry_body(
                    1200, self.OLD, self.A, self.H, None, rule=look_marker.OWN_FILES_RULE),
                "updated_at": "2026-11-16T10:00:00Z", "author_association": "OWNER"}

    def pull(self, **changes):
        return {"merged": True, "head": {"sha": self.H}, "base": {"ref": "dev"}, "merge_commit_sha": self.M,
                **changes}

    def release_world(self, comments=None, pull=None, a_h=None, contained="ahead", commits=None, **env):
        """The 3417 shape: approved at A, carried to H, H merged into dev as M, then the release head."""
        a, h, m, p, x = self.A, self.H, self.M, self.P, self.X
        if comments is None:
            comments = [self.look_comment(5, pr=self.OLD, head=a), self.own_files_line(6)]
        compares = {
            f"{m}...{self.HEAD_SHA}": {"status": contained, "files": []},
            f"{p}...{a}": self.look_compare([self.PAGE], commits=[(a, [self.LOOK_FORK])]),
            f"{a}...{h}": a_h if a_h is not None else self.look_compare([self.DOC]),
            f"{p}...{h}": self.look_compare(commits=[(a, [self.LOOK_FORK]), (h, [a, x])]),
        }
        return {
            **self.release_env(),
            "FAKE_BODY_JSON": self.look_pr_json("Closes #1200"),
            "FAKE_ISSUES": json.dumps({"1200": {"body": self.LOOK_BODY, "comments": comments}}),
            f"FAKE_PULL_{self.OLD}_JSON": json.dumps(pull if pull is not None else self.pull()),
            "FAKE_COMMIT_TABLE": json.dumps(
                {m: {"parents": [{"sha": p}, {"sha": h}]}} if commits is None else commits),
            "FAKE_COMPARES": json.dumps(compares),
            **env,
        }

    def repo(self):
        return self.make_repo("git@github.com:elevenyellow/nodocom.git")

    def refusal(self):
        return self.LOOK_REFUSAL.replace("1a2b3c4", self.HEAD_SHA[:7])

    def test_a_release_admits_an_issue_whose_pull_request_merged_under_a_carried_approval(self):
        log = Path(self.fixture_dir.name) / "gh-log-release-look"
        log.unlink(missing_ok=True)
        result = self.run_guard(self.MERGE, self.repo(), self.release_world(FAKE_GH_LOG=str(log)))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stderr)
        read = [argv[-1].split("/", 3)[3] for argv in self.gh_log(log)
                if "/compare/" in argv[-1] or "/commits/" in argv[-1] or f"/pulls/{self.OLD}" in argv[-1]]
        self.assertEqual(sorted(read), sorted([
            f"pulls/{self.OLD}", f"commits/{self.M}", f"compare/{self.M}...{self.HEAD_SHA}",
            f"compare/{self.P}...{self.A}", f"compare/{self.A}...{self.H}", f"compare/{self.P}...{self.H}"]))

    def test_a_release_without_the_pin_still_needs_the_pinned_head(self):
        result = self.run_guard(
            "gh pr merge 1484 --repo elevenyellow/nodocom --merge", self.repo(), self.release_world())
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn("issue 1200 awaits the owner's look, so the merge must carry --match-head-commit "
                      + self.HEAD_SHA, result.stderr)

    def test_a_release_refuses_each_shape_the_merged_approval_does_not_cover(self):
        fix = {"id": 5, "body": look_marker.approval_body(
                   1200, self.OLD, self.A, "fix", "m5", words="make the heading bold"),
               "updated_at": "2026-11-16T10:00:00Z", "author_association": "OWNER"}
        cases = {
            "a changed own file": self.release_world(a_h=self.look_compare([self.DOC, self.PAGE])),
            "a fix answer": self.release_world(comments=[fix, self.own_files_line(6)]),
            "merged to another branch": self.release_world(pull=self.pull(base={"ref": "feature"})),
            "merged to the default branch": self.release_world(pull=self.pull(base={"ref": "main"})),
            "a release head that does not hold the merge": self.release_world(contained="diverged"),
            "no carry line": self.release_world(comments=[self.look_comment(5, pr=self.OLD, head=self.A)]),
            "a pull request that is not merged": self.release_world(pull=self.pull(merged=False)),
            "an unreadable pull request": self.release_world(FAKE_PULL_MODE="nonzero"),
            "an unreadable merge commit": self.release_world(commits={}),
            "a head repository that is a fork's": self.release_world(
                FAKE_PR_JSON=json.dumps({**self.RELEASE_PR, "isCrossRepository": True})),
            "a head repository that is not known": self.release_world(
                FAKE_PR_JSON=json.dumps({k: v for k, v in self.RELEASE_PR.items() if k != "isCrossRepository"})),
            "changes answered on the release head": self.release_world(comments=[
                self.look_comment(5, pr=self.OLD, head=self.A), self.own_files_line(6),
                self.look_comment(7, pr=1484, head=self.HEAD_SHA, answer="changes")]),
            "fix answered on the release head": self.release_world(comments=[
                self.look_comment(5, pr=self.OLD, head=self.A), self.own_files_line(6),
                {"id": 7, "body": look_marker.approval_body(
                    1200, 1484, self.HEAD_SHA, "fix", "m7", words="shrink it"),
                 "updated_at": "2026-11-16T10:00:00Z", "author_association": "OWNER"}]),
        }
        for name, env in cases.items():
            with self.subTest(case=name):
                self.assert_look_refusal(self.run_guard(self.MERGE, self.repo(), env), self.refusal())

    def test_the_guard_and_the_reader_share_the_read_grammar(self):
        spec = importlib.util.spec_from_file_location("lifecycle_guard_release_look", guard_tests.GUARD_SOURCE)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        self.assertEqual("|".join(grammar.pattern for grammar in look_marker.READ_PATHS),
                         guard.LOOK_READ_PATH.pattern)


if __name__ == "__main__":
    unittest.main()
