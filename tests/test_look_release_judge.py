"""The look check of a release pull request: an issue whose own pull request merged into the
integration branch under an approval stays approved when the integration branch is promoted.

The world is the nodocom release 3417 shape: the owner approved head A of pull request 3393, an
own-files carry line carried it to head H, H merged into `dev` as M, and `dev` moved on to the
release head R.
"""
import contextlib
import io
import json
import unittest

from agent_tools.delivery import look_approval, look_marker as lm
from .test_look_approval import BODY, FORK, PAGE, WHAT, cmp, comment

TIER = "fast"

ISSUE, OLD, RELEASE = 1200, 1300, 1484
A, H, M, P, R, X, TIP = "5" * 40, "6" * 40, "2" * 40, "3" * 40, "7" * 40, "8" * 40, "b" * 40
DOC = "docs/x.md"
DIGEST = "d" * 64


def pull(merged=True, head=H, base="dev", merge_commit=M):
    return {"merged": merged, "head": {"sha": head}, "base": {"ref": base}, "merge_commit_sha": merge_commit}


def world():
    """The forge's answers the check may ask for."""
    return {
        f"pulls/{OLD}": pull(),
        f"commits/{M}": {"parents": [{"sha": P}, {"sha": H}]},
        f"compare/{M}...{R}": cmp(status="ahead"),
        f"compare/{P}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
        f"compare/{A}...{H}": cmp([DOC]),
        f"compare/{P}...{H}": cmp(commits=[(A, [FORK]), (H, [A, X])]),
    }


APPROVAL = comment(5, lm.approval_body(ISSUE, OLD, A, "approved", "m1"))
OWN_LINE = comment(6, lm.carry_body(ISSUE, OLD, A, H, None, rule=lm.OWN_FILES_RULE))


class ReleaseJudgeTest(unittest.TestCase):
    def drive(self, comments, served, integration="dev", head=R, pr=RELEASE):
        """The guard's protocol: run one without a carry, then at most `CARRY_RUNS` carry runs.

        Returns the last verdict, the runs it took and the reads made.
        """
        facts = [lm.IssueFacts(ISSUE, BODY, tuple(comments))]
        carry, reads = None, {}
        for runs in range(1, lm.CARRY_RUNS + 2):
            verdict = lm.judge(pr, head, facts, carry, integration)
            if verdict.admit or not verdict.need or runs == lm.CARRY_RUNS + 1:
                return verdict, runs, reads
            for path in verdict.need:
                self.assertNotIn(path, reads)
                reads[path] = served.get(path)
            carry = lm.Carry(TIP, dict(reads))
        raise AssertionError("unreachable")

    def test_a_release_admits_an_issue_whose_pull_request_merged_under_a_carried_approval(self):
        verdict, runs, reads = self.drive([APPROVAL, OWN_LINE], world())
        self.assertEqual((verdict.admit, verdict.marked), (True, (ISSUE,)))
        self.assertLessEqual(runs, lm.CARRY_RUNS + 1)
        self.assertLessEqual(len(reads), lm.READ_LIMIT)
        self.assertEqual(sorted(reads), sorted([
            f"pulls/{OLD}", f"commits/{M}", f"compare/{M}...{R}", f"compare/{P}...{A}",
            f"compare/{A}...{H}", f"compare/{P}...{H}"]))

    def test_a_release_admits_an_issue_merged_under_a_pictured_approval_carried_by_a_picture_line(self):
        pictured = comment(5, lm.approval_body(ISSUE, OLD, A, "approved", "m1", pictures=DIGEST))
        match = comment(6, lm.carry_body(ISSUE, OLD, A, H, DIGEST, rule=lm.PICTURE_MATCH_RULE))
        digest = comment(6, lm.carry_body(ISSUE, OLD, A, H, DIGEST))
        for name, line in (("picture-match", match), ("digest", digest)):
            with self.subTest(line=name):
                verdict, runs, reads = self.drive([pictured, line], world())
                self.assertEqual((verdict.admit, verdict.marked), (True, (ISSUE,)))
                self.assertLessEqual(runs, lm.CARRY_RUNS + 1)
                self.assertEqual(sorted(reads), sorted([
                    f"pulls/{OLD}", f"commits/{M}", f"compare/{M}...{R}", f"compare/{P}...{A}",
                    f"compare/{A}...{H}", f"compare/{P}...{H}"]))

    def test_a_release_refuses_a_pictured_carry_that_is_not_merges_only_or_names_other_pictures(self):
        pictured = comment(5, lm.approval_body(ISSUE, OLD, A, "approved", "m1", pictures=DIGEST))
        match = comment(6, lm.carry_body(ISSUE, OLD, A, H, DIGEST, rule=lm.PICTURE_MATCH_RULE))
        other = comment(6, lm.carry_body(ISSUE, OLD, A, H, "e" * 64, rule=lm.PICTURE_MATCH_RULE))
        commit = {**world(), f"compare/{P}...{H}": cmp(commits=[(A, [FORK]), (H, [A])])}
        cases = {
            "a commit that is not a merge": ([pictured, match], commit),
            "another digest": ([pictured, other], world()),
            "no carry line": ([pictured], world()),
        }
        for name, (comments, served) in cases.items():
            with self.subTest(case=name):
                verdict, _, _ = self.drive(comments, served)
                self.assertEqual((verdict.admit, verdict.issue), (False, ISSUE))

    def test_a_release_admits_an_issue_whose_pull_request_merged_under_an_exact_approval(self):
        exact = comment(5, lm.approval_body(ISSUE, OLD, H, "approved", "m1"))
        verdict, _, reads = self.drive([exact], world())
        self.assertEqual((verdict.admit, sorted(reads)), (True, sorted([f"pulls/{OLD}", f"compare/{M}...{R}"])))

    def test_the_same_pull_request_without_the_integration_branch_is_refused_as_before(self):
        verdict, runs, reads = self.drive([APPROVAL, OWN_LINE], world(), integration=None)
        self.assertEqual((verdict.admit, verdict.issue, verdict.need, runs, reads), (False, ISSUE, (), 1, {}))

    def test_a_release_refuses_each_shape_the_merged_approval_does_not_cover(self):
        edited = world()
        edited[f"compare/{A}...{H}"] = cmp([DOC, PAGE])
        fix = comment(5, lm.approval_body(ISSUE, OLD, A, "fix", "m1", words="shrink it"))
        withdrawn = comment(7, lm.approval_body(ISSUE, OLD, A, "changes", "m2"))
        cases = {
            "a changed own file": ([APPROVAL, OWN_LINE], edited),
            "a fix answer": ([fix, OWN_LINE], world()),
            "a later changes answer": ([APPROVAL, OWN_LINE, withdrawn], world()),
            "no carry line": ([APPROVAL], world()),
            "merged to another branch": ([APPROVAL, OWN_LINE], {**world(), f"pulls/{OLD}": pull(base="feature")}),
            "not merged": ([APPROVAL, OWN_LINE], {**world(), f"pulls/{OLD}": pull(merged=False)}),
            "no merge commit": ([APPROVAL, OWN_LINE], {**world(), f"pulls/{OLD}": pull(merge_commit=None)}),
            "a merged head the line does not name": (
                [APPROVAL, OWN_LINE], {**world(), f"pulls/{OLD}": pull(head=X)}),
            "a release head that does not hold the merge": (
                [APPROVAL, OWN_LINE], {**world(), f"compare/{M}...{R}": cmp(status="diverged")}),
            "a release head behind the merge": (
                [APPROVAL, OWN_LINE], {**world(), f"compare/{M}...{R}": cmp(status="behind")}),
            "an unreadable pull request": ([APPROVAL, OWN_LINE], {k: v for k, v in world().items() if k != f"pulls/{OLD}"}),
            "an unreadable merge commit": ([APPROVAL, OWN_LINE], {**world(), f"commits/{M}": {"parents": []}}),
            "an unreadable containment compare": (
                [APPROVAL, OWN_LINE], {k: v for k, v in world().items() if k != f"compare/{M}...{R}"}),
            "no approval at all": ([], world()),
        }
        for name, (comments, served) in cases.items():
            with self.subTest(case=name):
                verdict, _, _ = self.drive(comments, served)
                self.assertEqual((verdict.admit, verdict.issue), (False, ISSUE))

    def test_an_answer_on_the_release_head_stands_over_a_merged_approval(self):
        fix = comment(7, lm.approval_body(ISSUE, RELEASE, R, "fix", "m3", words="shrink it"))
        changes = comment(7, lm.approval_body(ISSUE, RELEASE, R, "changes", "m3"))
        for name, answer in (("changes", changes), ("fix", fix)):
            with self.subTest(answer=name):
                verdict, runs, reads = self.drive([APPROVAL, OWN_LINE, answer], world())
                self.assertEqual((verdict.admit, verdict.issue, verdict.need, runs, reads),
                                 (False, ISSUE, (), 1, {}))

    def test_an_ineligible_merged_pull_request_does_not_block_an_eligible_one(self):
        other, a2, h2, m2 = 1301, "4" * 40, "1" * 40, "9" * 40
        fix = comment(8, lm.approval_body(ISSUE, other, a2, "fix", "m4", words="shrink it"))
        served = {**world(), f"pulls/{other}": pull(head=h2, merge_commit=m2),
                  f"compare/{m2}...{R}": cmp(status="ahead"), f"commits/{m2}": {"parents": [{"sha": P}]}}
        verdict, _, reads = self.drive([fix, APPROVAL, OWN_LINE], served)
        self.assertTrue(verdict.admit)
        self.assertEqual([p for p in reads if p.startswith("contents/") or p.endswith(m2)
                          or p.startswith(f"compare/{P}...{a2}") or p.startswith(f"compare/{a2}")], [])

    def test_a_release_mixing_two_approval_routes_keeps_both_pending_outputs(self):
        second = 1201
        on_release = comment(9, lm.approval_body(ISSUE, RELEASE, A, "approved", "m5"))
        merged = comment(10, lm.approval_body(second, OLD, A, "approved", "m6"))
        line = comment(11, lm.carry_body(second, OLD, A, H, None, rule=lm.OWN_FILES_RULE))
        facts = [lm.IssueFacts(ISSUE, BODY, (on_release,)), lm.IssueFacts(second, BODY, (merged, line))]
        verdict = lm.judge(RELEASE, R, facts, None, "dev")
        self.assertEqual((verdict.admit, [c.issue for c in verdict.candidates], verdict.need),
                         (False, [ISSUE], (f"pulls/{OLD}",)))

    def test_the_release_pull_request_itself_is_never_its_own_merged_pull_request(self):
        verdict, runs, reads = self.drive([APPROVAL, OWN_LINE], world(), pr=OLD)
        self.assertEqual((verdict.admit, verdict.need, reads), (False, (), {}))


class ReleasePayloadTest(unittest.TestCase):
    def judge(self, **extra):
        data = {"pr": RELEASE, "head": R, "issues": [{"number": ISSUE, "body": BODY, "comments": []}], **extra}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = look_approval.judge(json.dumps(data))
        return code, json.loads(out.getvalue())

    def test_an_integration_branch_that_is_not_a_name_is_a_usage_error(self):
        for value in ("", 7, None, ["dev"]):
            with self.subTest(value=value):
                code, out = self.judge(integration=value)
                self.assertEqual((code, out["error"]), (2, "usage"))

    def test_a_release_run_names_the_pull_requests_to_read(self):
        comments = [APPROVAL]
        code, out = self.judge(integration="dev", issues=[{"number": ISSUE, "body": BODY, "comments": comments}])
        self.assertEqual((code, out["verdict"], out["need"]), (1, "refuse", [f"pulls/{OLD}"]))

    def test_the_carry_reads_may_name_a_pull_request_and_a_commit_and_nothing_wider(self):
        base = {"base": TIP, "reads": {}}
        for path, ok in ((f"pulls/{OLD}", True), (f"commits/{M}", True), (f"pulls/{OLD}/merge", False),
                         ("pulls/0", False), ("pulls/01", False), (f"commits/{M[:39]}", False),
                         ("commits/" + "A" * 40, False), ("commits/main", False)):
            with self.subTest(path=path):
                code, out = self.judge(integration="dev", carry={**base, "reads": {path: {}}})
                self.assertEqual(code == 2, not ok, out)


if __name__ == "__main__":
    unittest.main()
