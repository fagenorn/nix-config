"""Tests for the usage errors and the carry reads of `agent_tools.delivery.look_approval`."""
import json
import unittest

from agent_tools.claims import forge_markers
from agent_tools.delivery import look_marker as lm
from . import test_look_approval as base
from .forge_world import ForgeWorld
from .test_look_approval import A, B, BODY, FORK, HEAD, PAGE, POST, SLUG, WHAT, cmp, comment, reads, run

TIER = "fast"


class UsageTest(unittest.TestCase):
    def test_bad_arguments_are_usage_errors_before_any_gh_call(self):
        world = ForgeWorld(self)
        cases = {
            "short head": ["status", "--repo", SLUG, "--issue", "7", "--pr", "12", "--head", HEAD[:39]],
            "answer": ["post", *POST, "--answer", "maybe", "--message", "m"],
            "message": ["post", *POST, "--answer", "approved", "--message", "a b"],
            "issue": ["status", "--repo", SLUG, "--issue", "x", "--pr", "12", "--head", HEAD],
            "repo": ["status", "--repo", "nope", "--issue", "7", "--pr", "12", "--head", HEAD],
            "verb": ["frobnicate", *POST],
            "merge commit": ["tick", *POST, "--merge-commit", ("2" * 40)[:39]],
            "missing pr": ["status", "--repo", SLUG, "--issue", "7", "--head", HEAD],
        }
        for name, argv in cases.items():
            with self.subTest(name):
                code, out = run(*argv)
                self.assertEqual((code, out["error"], out["verdict"]), (2, "usage", "error"))
                self.assertEqual(out["command"], "look-approval")
        self.assertEqual(world.calls(), [])


class CarryJudgeTest(unittest.TestCase):
    ROUND_ONE = sorted([f"contents/.github/look-files.json?ref={B}", f"compare/{B}...{A}",
                        f"compare/{A}...{HEAD}", f"compare/{B}...{HEAD}"])

    def judge(self, stdin):
        return base.JudgeTest.judge(self, stdin)

    def payload(self, carry=None):
        data = {"pr": 12, "head": HEAD, "issues": [{"number": 1200, "body": BODY, "comments": [
            comment(5, lm.approval_body(1200, 12, A, "approved", "m1"))]}]}
        if carry is not None:
            data["carry"] = carry
        return json.dumps(data)

    def test_a_refusal_names_the_carry_candidates(self):
        code, out = self.judge(self.payload())
        self.assertEqual((code, out), (1, {
            "command": "look-approval", "action": "judge", "verdict": "refuse", "issue": 1200, "covers": [WHAT],
            "candidates": [{"issue": 1200, "head": A, "answer": "approved"}]}))

    def test_a_carry_run_names_its_reads(self):
        code, out = self.judge(self.payload({"base": B, "reads": {}}))
        self.assertEqual(code, 1)
        self.assertEqual(out["need"], self.ROUND_ONE)

    def test_a_kept_approval_admits_once_its_reads_are_given(self):
        served = {path: value for path, value in reads(B).items()}
        code, out = self.judge(self.payload({"base": B, "reads": served}))
        self.assertEqual((code, out), (0, {"command": "look-approval", "action": "judge", "verdict": "admit",
                                           "marked": [1200]}))

    def test_a_changed_look_file_refuses_with_nothing_to_read(self):
        code, out = self.judge(self.payload({"base": B, "reads": reads(B, ah_files=(PAGE,))}))
        self.assertEqual((code, out["verdict"]), (1, "refuse"))
        self.assertNotIn("need", out)

    def test_the_guard_runs_admit_a_pictured_approval_carried_by_its_own_files_line(self):
        digest = base.CarryVerbTest.DIG
        data = {"pr": 12, "head": HEAD, "issues": [{"number": 1200, "body": BODY, "comments": [
            comment(5, lm.approval_body(1200, 12, A, "approved", "m1", pictures=digest)),
            comment(6, lm.carry_body(1200, 12, A, HEAD, None, rule=lm.OWN_FILES_RULE))]}]}
        served = {f"compare/{B}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
                  f"compare/{A}...{HEAD}": cmp(["docs/b.md"]),
                  f"compare/{B}...{HEAD}": cmp(commits=[(A, [FORK]), (HEAD, [A, "7" * 40])])}
        code, out = self.judge(json.dumps(data))
        self.assertEqual((code, out["verdict"], out["candidates"]),
                         (1, "refuse", [{"issue": 1200, "head": A, "answer": "approved"}]))
        code, out = self.judge(json.dumps({**data, "carry": {"base": B, "reads": {}}}))
        self.assertEqual((code, out["verdict"]), (1, "refuse"))
        self.assertEqual(out["need"], sorted(f"compare/{x}...{y}" for x, y in ((B, A), (A, HEAD), (B, HEAD))))
        for path in out["need"]:
            self.assertTrue(lm.read_path_ok(path, B), path)
        code, out = self.judge(json.dumps({**data, "carry": {"base": B, "reads": served}}))
        self.assertEqual((code, out), (0, {"command": "look-approval", "action": "judge", "verdict": "admit",
                                           "marked": [1200]}))

    def test_the_guard_runs_admit_an_approval_carried_by_its_page_files_line_over_an_own_file_merge(self):
        digest = base.CarryVerbTest.DIG
        skips = "python/agent_tools/delivery/allowed_skips.json"

        def data(carry_rule):
            return {"pr": 12, "head": HEAD, "issues": [{"number": 1200, "body": BODY, "comments": [
                comment(5, lm.approval_body(1200, 12, A, "approved", "m1", pictures=digest)),
                comment(6, lm.carry_body(1200, 12, A, HEAD, None, rule=carry_rule))]}]}

        def served(merged):
            return {f"contents/.github/look-files.json?ref={B}": base.CONSOLE,
                    f"compare/{B}...{A}": cmp([PAGE, skips], commits=[(A, [FORK])]),
                    f"compare/{A}...{HEAD}": cmp(merged),
                    f"compare/{B}...{HEAD}": cmp(commits=[(A, [FORK]), (HEAD, [A, "7" * 40])])}

        admit = (0, {"command": "look-approval", "action": "judge", "verdict": "admit", "marked": [1200]})
        code, out = self.judge(json.dumps({**data(lm.PAGE_FILES_RULE), "carry": {"base": B, "reads": {}}}))
        self.assertEqual((code, out["verdict"]), (1, "refuse"))
        self.assertEqual(out["need"], self.ROUND_ONE)
        for path in out["need"]:
            self.assertTrue(lm.read_path_ok(path, B), path)
        code, out = self.judge(json.dumps({**data(lm.PAGE_FILES_RULE), "carry": {"base": B, "reads": served([skips])}}))
        self.assertEqual((code, out), admit)
        for merged in ([skips, PAGE], [skips, "tests/console_screenshots.py"]):
            with self.subTest(merged=merged):
                code, out = self.judge(json.dumps({**data(lm.PAGE_FILES_RULE),
                                                   "carry": {"base": B, "reads": served(merged)}}))
                self.assertEqual((code, out["verdict"]), (1, "refuse"))
        code, out = self.judge(json.dumps({**data(lm.OWN_FILES_RULE), "carry": {"base": B, "reads": served([skips])}}))
        self.assertEqual((code, out["verdict"]), (1, "refuse"))

    def test_the_guard_runs_admit_a_pictured_approval_carried_by_its_picture_match_line(self):
        digest = base.CarryVerbTest.DIG
        data = {"pr": 12, "head": HEAD, "issues": [{"number": 1200, "body": BODY, "comments": [
            comment(5, lm.approval_body(1200, 12, A, "approved", "m1", pictures=digest)),
            comment(6, forge_markers.render(lm.CARRY_KIND, {**base.CarryVerbTest.PM_FIELDS, "issue": "1200"}, "x"))]}]}
        served = {f"compare/{B}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
                  f"compare/{A}...{HEAD}": cmp([PAGE]),
                  f"compare/{B}...{HEAD}": cmp(commits=[(A, [FORK]), (HEAD, [A, "7" * 40])])}
        code, out = self.judge(json.dumps(data))
        self.assertEqual((code, out["verdict"], out["candidates"]),
                         (1, "refuse", [{"issue": 1200, "head": A, "answer": "approved"}]))
        code, out = self.judge(json.dumps({**data, "carry": {"base": B, "reads": {}}}))
        self.assertEqual((code, out["verdict"]), (1, "refuse"))
        self.assertEqual(out["need"], sorted(f"compare/{x}...{y}" for x, y in ((B, A), (A, HEAD), (B, HEAD))))
        code, out = self.judge(json.dumps({**data, "carry": {"base": B, "reads": served}}))
        self.assertEqual((code, out), (0, {"command": "look-approval", "action": "judge", "verdict": "admit",
                                           "marked": [1200]}))

    def test_a_malformed_carry_is_a_usage_error(self):
        cases = [[], {"base": B}, {"base": "main", "reads": {}}, {"base": B, "reads": []},
                 {"base": B, "reads": {"issues/1": {}}}, {"base": B, "reads": {}, "x": 1}]
        for carry in cases:
            with self.subTest(carry=carry):
                code, out = self.judge(self.payload(carry))
                self.assertEqual((code, out["verdict"], out["error"]), (2, "error", "usage"))


if __name__ == "__main__":
    unittest.main()
