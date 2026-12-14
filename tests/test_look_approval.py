"""Tests for `agent_tools.delivery.look_approval` (issue 1138): post, status and judge."""
import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers
from agent_tools.console import sprints
from agent_tools.delivery import look_approval, look_marker as lm, look_shoot
from agent_tools.project_contract import resolve_project
from .forge_world import ForgeWorld
from .guard_policy_world import install_platform_manifest_in_environ

setUpModule = install_platform_manifest_in_environ

SLUG, ISSUE, PR = "octo/widgets", 7, 12
HEAD = "1a2b3c4" + "d" * 33
OTHER = "e" * 40
WHAT = "the settings page at 390 px"
BODY = ("## Acceptance criteria\n\n- [ ] [human] before merge: " + WHAT
        + " — measured: the owner, on the console\n")
NO_ANSWER = f"<!-- agent:look v1 issue=7 pr=12 head={HEAD} message=m2 -->\nx"
REPO_ROOT = Path(__file__).resolve().parents[1]
T0 = "2026-11-16T10:00:00Z"
ISSUE_ARGV = ["api", f"repos/{SLUG}/issues/{ISSUE}"]
POST = ["--repo", SLUG, "--issue", "7", "--pr", "12", "--head", HEAD]
STATUS = ["status", *POST]
A = "5" * 40
B = "b" * 40
BT = "3" * 40
MC = "2" * 40
FORK = "e" * 40
PAGE = "python/agent_tools/console/page.html"
TESTF = "tests/test_console_page.py"
PULL_ARGV = ["api", f"repos/{SLUG}/pulls/{PR}"]


def record_ids(folder):
    """The `ids.json` `look_shoot.shoot` writes into `folder`: run -> file name -> sha256 of the bytes it copied."""
    ids = {run: {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted((folder / run).glob("*.png"))}
           for run in ("before", "after")}
    (folder / "ids.json").write_text(json.dumps(ids), encoding="utf-8")


def comment(cid, body, association="OWNER"):
    return {"id": cid, "body": body, "updated_at": T0, "created_at": T0,
            "author_association": association, "user": {"login": "octo"}}


def contents(text):
    raw = base64.b64encode(text.encode()).decode()
    return {"type": "file", "encoding": "base64",
            "content": "\n".join(raw[i:i + 60] for i in range(0, len(raw), 60))}


def cmp(files=(), status="ahead", commits=()):
    listed = [{"filename": name, "status": "modified",
               "patch": f"@@ -1,2 +1,2 @@\n {name} line 0\n-{name} old\n+{name} new"} for name in files]
    return {"status": status, "files": listed, "total_commits": len(commits),
            "commits": [{"sha": sha, "parents": [{"sha": p} for p in parents]} for sha, parents in commits]}


CONSOLE = contents('{"version": 1, "sets": {"console": ["python/agent_tools/console/**"]}}')
SHRUNK = contents('{"version": 1, "sets": {"console": ["python/agent_tools/console/*.py"]}}')


def reads(base, ah_files=(TESTF,)):
    return {
        f"contents/.github/look-files.json?ref={base}": CONSOLE,
        f"compare/{base}...{A}": cmp([PAGE, "python/agent_tools/console/view.py"], commits=[(A, [FORK])]),
        f"compare/{A}...{HEAD}": cmp(ah_files),
        f"compare/{base}...{HEAD}": cmp(commits=[(A, [FORK]), (HEAD, [A])]),
    }


def serve(world, slug, served):
    for path, value in served.items():
        world.respond_json("gh", ["api", f"repos/{slug}/{path}"], value)


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = look_approval.main(list(argv))
    lines = out.getvalue().splitlines()
    assert len(lines) == 1, out.getvalue()
    return code, json.loads(lines[0])


class PostTest(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)

    def post(self):
        return run("post", *POST, "--answer", "approved", "--message", "msg-1")

    def test_post_writes_one_look_marker_and_reads_it_back(self):
        self.world.comment_store(SLUG, ISSUE, [], labels=[])
        code, out = self.post()
        self.assertEqual(code, 0)
        self.assertEqual(out["verdict"], "posted")
        self.assertEqual(out["comment_id"], 100)
        self.assertEqual({k: out[k] for k in ("command", "action", "repo", "issue", "pr", "head", "answer", "message")},
                         {"command": "look-approval", "action": "post", "repo": SLUG, "issue": 7, "pr": 12,
                          "head": HEAD, "answer": "approved", "message": "msg-1"})
        stored = self.world.stored()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["body"].splitlines()[0],
                         f"<!-- agent:look v1 issue=7 pr=12 head={HEAD} answer=approved message=msg-1 -->")

    def test_a_post_the_forge_does_not_trust_is_untrusted(self):
        self.world.comment_store(SLUG, ISSUE, [])
        code, out = self.post()
        self.assertEqual(code, 1)
        self.assertEqual(out["verdict"], "untrusted")


class PostFixTest(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def words_file(self, text):
        path = self.tmp / "words.txt"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def fix(self, *tail):
        return run("post", *POST, "--answer", "fix", "--message", "msg-1", *tail)

    def test_a_fix_approval_posts_the_words(self):
        self.world.comment_store(SLUG, ISSUE, [], labels=[])
        code, out = self.fix("--words-file", self.words_file("make the label bold\n"))
        self.assertEqual((code, out["verdict"], out["answer"]), (0, "posted", "fix"))
        lines = self.world.stored()[0]["body"].splitlines()
        self.assertEqual(lines[0], f"<!-- agent:look v1 issue=7 pr=12 head={HEAD} answer=fix message=msg-1 -->")
        self.assertEqual(lines[1], "The owner approved head 1a2b3c4 of pull request 12 with one fix.")
        self.assertEqual(lines[2], "The fix: make the label bold")

    def test_a_changes_answer_posts_the_words(self):
        self.world.comment_store(SLUG, ISSUE, [], labels=[])
        code, out = run("post", *POST, "--answer", "changes", "--message", "m",
                        "--words-file", self.words_file("move the label\n"))
        self.assertEqual((code, out["verdict"]), (0, "posted"))
        self.assertEqual(self.world.stored()[0]["body"].splitlines()[2], "The changes: move the label")

    def test_fix_word_errors_come_before_any_gh_call(self):
        cases = {
            "no words file": ["--answer", "fix", "--message", "m"],
            "words with approved": ["--answer", "approved", "--message", "m",
                                    "--words-file", self.words_file("x")],
            "missing file": ["--answer", "fix", "--message", "m", "--words-file", str(self.tmp / "none.txt")],
            "only spaces": ["--answer", "fix", "--message", "m", "--words-file", self.words_file("   \n ")],
            "too long": ["--answer", "fix", "--message", "m", "--words-file", self.words_file("x" * 2001)],
        }
        for name, tail in cases.items():
            with self.subTest(name):
                code, out = run("post", *POST, *tail)
                self.assertEqual((code, out["error"], out["verdict"]), (2, "usage", "error"))
        self.assertEqual(self.world.argvs("gh"), [])


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)

    def seed(self, comments, body=BODY):
        self.world.comment_store(SLUG, ISSUE, comments)
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": body})

    def test_status_reads_only_trusted_approvals(self):
        approval = lm.approval_body(7, 12, HEAD, "approved", "m1")
        self.seed([comment(5, approval, "CONTRIBUTOR")])
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "needed", None))
        self.world.append_comment(comment(6, approval, "OWNER"))
        code, out = run(*STATUS)
        self.assertEqual(code, 0)
        self.assertEqual((out["verdict"], out["comment_id"], out["answer"]), ("approved", 6, "approved"))
        self.assertEqual(out["covers"], [WHAT])

    def test_status_prints_the_words_of_a_changes_answer(self):
        self.seed([comment(5, lm.approval_body(7, 12, HEAD, "changes", "m5", words="say hello in French"))])
        code, out = run(*STATUS)
        self.assertEqual(code, 0)
        self.assertEqual((out["verdict"], out["answer"], out["words"]), ("needed", "changes", "say hello in French"))

    def test_read_status_is_the_status_output(self):
        self.seed([comment(5, lm.approval_body(7, 12, HEAD, "changes", "m5", words="say hello in French"))])
        code, out = run(*STATUS)
        self.assertEqual(code, 0)
        self.assertEqual(look_approval.read_status(SLUG, ISSUE, PR, HEAD), out)

    def test_status_prints_the_words_of_a_fix_answer(self):
        self.seed([comment(5, lm.approval_body(7, 12, HEAD, "fix", "m5", words="bold"))])
        code, out = run(*STATUS)
        self.assertEqual(code, 0)
        self.assertEqual((out["verdict"], out["answer"], out["words"]), ("needed", "fix", "bold"))

    def test_status_prints_no_words_for_an_approval_or_a_wordless_changes_answer(self):
        for answer in ("approved", "changes"):
            with self.subTest(answer):
                self.seed([comment(5, lm.approval_body(7, 12, HEAD, answer, "m5"))])
                code, out = run(*STATUS)
                self.assertEqual(code, 0)
                self.assertIsNone(out["words"])

    def test_status_prints_no_words_for_an_unmarked_issue_with_a_changes_comment(self):
        self.seed([comment(5, lm.approval_body(7, 12, HEAD, "changes", "m5", words="say hello"))], body="plain")
        code, out = run(*STATUS)
        self.assertEqual(code, 0)
        self.assertEqual((out["verdict"], out["answer"], out["words"]), ("unmarked", "changes", None))

    def test_status_of_another_head_is_needed(self):
        self.seed([comment(5, lm.approval_body(7, 12, A, "approved", "m1"))])
        self.world.respond_json("gh", PULL_ARGV, {"number": 12, "base": {"ref": "main"}, "head": {"sha": HEAD}})
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/branches/main"], {"name": "main", "commit": {"sha": B}})
        serve(self.world, SLUG, reads(B, ah_files=(PAGE,)))
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"]), (0, "needed"))

    def test_status_of_an_unmarked_issue_is_unmarked(self):
        self.seed([], body="plain")
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"]), (0, "unmarked"))

    def test_status_of_an_issue_with_no_body_key_is_an_error(self):
        self.world.comment_store(SLUG, ISSUE, [])
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7})
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))

    def test_status_of_a_marker_with_no_answer_is_needed(self):
        cases = {
            "only": ([comment(5, NO_ANSWER)], 5),
            "latest": ([comment(5, lm.approval_body(7, 12, HEAD, "approved", "m1")), comment(6, NO_ANSWER)], 6),
        }
        for name, (comments, cid) in cases.items():
            with self.subTest(name):
                self.seed(comments)
                code, out = run(*STATUS)
                self.assertEqual(code, 0)
                self.assertEqual((out["verdict"], out["answer"], out["comment_id"]), ("needed", None, cid))

    def test_a_forge_outage_is_an_error(self):
        self.world.outage()
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"]), (1, "error"))


class LatestApprovalTest(unittest.TestCase):
    LATEST = ["latest", "--repo", SLUG, "--issue", "7", "--pr", "1300"]

    def setUp(self):
        self.world = ForgeWorld(self)

    def seed(self, comments, body=BODY):
        self.world.comment_store(SLUG, ISSUE, comments)
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": body})

    def approval(self, cid, head, pr=1300, answer="approved", association="OWNER"):
        return comment(cid, lm.approval_body(7, pr, head, answer, f"m{cid}"), association)

    def test_latest_names_the_newest_trusted_approval_of_that_pull_request_only(self):
        self.seed([self.approval(5, A), self.approval(6, B, pr=1301),
                   self.approval(7, OTHER, association="CONTRIBUTOR")])
        code, out = run(*self.LATEST)
        self.assertEqual(code, 0)
        self.assertEqual(out, {"command": "look-approval", "action": "latest", "repo": SLUG, "issue": 7,
                               "pr": 1300, "verdict": "approved", "head": A, "comment_id": 5})
        self.world.append_comment(self.approval(8, B, answer="changes"))
        code, out = run(*self.LATEST)
        self.assertEqual((code, out["verdict"]), (0, "none"))
        self.assertNotIn("head", out)

    def test_latest_of_an_issue_with_no_such_approval_is_none(self):
        self.seed([self.approval(6, B, pr=1301)])
        self.assertEqual(run(*self.LATEST)[1]["verdict"], "none")

    def test_latest_of_an_unmarked_issue_is_unmarked(self):
        self.seed([self.approval(5, A)], body="plain")
        self.assertEqual(run(*self.LATEST)[0:2], (0, {
            "command": "look-approval", "action": "latest", "repo": SLUG, "issue": 7, "pr": 1300,
            "verdict": "unmarked"}))

    def test_latest_with_a_failing_forge_read_is_an_error(self):
        self.world.outage()
        code, out = run(*self.LATEST)
        self.assertEqual((code, out["verdict"], out["action"]), (1, "error", "latest"))
        self.assertIn("detail", out)

    def test_latest_of_a_malformed_stored_approval_is_an_error_naming_it(self):
        self.seed([comment(5, lm.approval_body(7, 1300, A, "approved", "m5").replace(A, "abc1234"))])
        code, out = run(*self.LATEST)
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "malformed"))
        self.assertIn("comment 5", out["detail"])
        self.assertNotIn("head", out)

    def test_latest_needs_a_pull_request(self):
        code, out = run("latest", "--repo", SLUG, "--issue", "7")
        self.assertEqual((code, out["error"]), (2, "usage"))


class MarkedTest(unittest.TestCase):
    MARKED = ["marked", "--repo", SLUG, "--issue", "7"]

    def setUp(self):
        self.world = ForgeWorld(self)

    def test_marked_reads_the_marker_from_the_issue_body_alone(self):
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": BODY})
        code, out = run(*self.MARKED)
        self.assertEqual((code, out), (0, {"command": "look-approval", "action": "marked", "repo": SLUG,
                                           "issue": 7, "verdict": "marked", "covers": [WHAT],
                                           "acs": ["AC1"]}))
        self.assertEqual([call["argv"] for call in self.world.calls()], [ISSUE_ARGV])

    def test_marked_names_the_criteria_of_the_marker_lines_by_their_place_in_the_issue(self):
        """#1356: a plan may reword the look criterion, so the issue's own marker line is named by its AC id."""
        body = ("## Problem\n\n- [ ] not a criterion\n\n## Acceptance criteria\n\n- [ ] [code] a test\n"
                "- [ ] [human] before merge: " + WHAT + " \u2014 measured: the owner, on the console\n"
                "- [ ] [human] the owner reads the notes \u2014 measured: the owner\n")
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": body})
        code, out = run(*self.MARKED)
        self.assertEqual((code, out["verdict"], out["acs"]), (0, "marked", ["AC2"]))

    def test_marked_names_only_the_marker_lines_that_tick_ticks(self):
        """#1356: a fence the console parser closes but the marker reader opens must not suppress a marker tick leaves open."""
        marker = "- [ ] [human] before merge: " + WHAT + " \u2014 measured: the owner, on the console\n"
        body = "## Acceptance criteria\n\n" + marker + "- ```\n  sample\n  ```\n" + marker
        self.assertEqual(lm.tick_markers(body)[1], 1)
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": body})
        code, out = run(*self.MARKED)
        self.assertEqual((code, out["verdict"], out["acs"]), (0, "marked", ["AC1"]))

    def test_an_unmarked_or_fenced_body_is_unmarked(self):
        for body in ("plain", None, "```\n" + BODY + "```\n"):
            with self.subTest(body=body):
                self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": body})
                code, out = run(*self.MARKED)
                self.assertEqual((code, out["verdict"], out["covers"], out["acs"]), (0, "unmarked", [], []))

    def test_an_issue_with_no_body_key_is_a_forge_error(self):
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7})
        code, out = run(*self.MARKED)
        self.assertEqual((code, out["verdict"], out["error"], out["action"]),
                         (1, "error", "payload_invalid", "marked"))

    def test_marked_usage_errors_come_before_any_gh_call(self):
        cases = [["marked", "--repo", "bad", "--issue", "7"],
                 ["marked", "--repo", SLUG, "--issue", "0"],
                 ["marked", "--repo", SLUG]]
        for argv in cases:
            with self.subTest(argv=argv):
                code, out = run(*argv)
                self.assertEqual((code, out["error"], out["action"]), (2, "usage", "marked"))
        self.assertEqual(self.world.calls(), [])


class TickTest(unittest.TestCase):
    PULL_ARGV = ["api", f"repos/{SLUG}/pulls/{PR}"]
    TICK = ["tick", *POST]
    MERGED = {"number": 12, "merged": True, "head": {"sha": HEAD}}
    TICK_BODY = ("## Acceptance criteria\n\n- [ ] [code] the label — measured: a test\n"
                 "- [ ] [human] before merge: " + WHAT + " — measured: the owner, on the console\n"
                 "- [ ] [human] the footer — measured: the owner\n\n```\n"
                 "- [ ] [human] before merge: an example — measured: nobody\n```\n")
    TICKED_BODY = TICK_BODY.replace("- [ ] [human] before merge: " + WHAT, "- [x] [human] before merge: " + WHAT)
    PATCH = ["api", "-X", "PATCH", f"repos/{SLUG}/issues/{ISSUE}", "-f", "body=" + TICKED_BODY]

    def setUp(self):
        self.world = ForgeWorld(self)

    def seed(self, comments, body, pull):
        self.world.comment_store(SLUG, ISSUE, comments)
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": body})
        self.world.respond_json("gh", self.PULL_ARGV, pull)
        self.world.respond_json("gh", self.PATCH, {"number": 7})

    def approval(self, cid=5, head=HEAD, answer="approved", association="OWNER"):
        return comment(cid, lm.approval_body(7, 12, head, answer, f"m{cid}"), association)

    def patches(self):
        return [argv for argv in self.world.argvs("gh") if argv[:3] == ["api", "-X", "PATCH"]]

    def test_tick_ticks_only_the_look_marker_box_of_an_approved_merged_head(self):
        self.seed([self.approval()], self.TICK_BODY, self.MERGED)
        code, out = run(*self.TICK)
        self.assertEqual((code, out["verdict"], out["ticked"], out["covers"]), (0, "ticked", 1, [WHAT]))
        self.assertEqual({k: out[k] for k in ("command", "action", "repo", "issue", "pr", "head")},
                         {"command": "look-approval", "action": "tick", "repo": SLUG, "issue": 7, "pr": 12,
                          "head": HEAD})
        self.assertEqual(self.world.argvs("gh").count(self.PATCH), 1)

    def test_tick_writes_nothing_without_a_trusted_approval_of_that_head(self):
        cases = {
            "untrusted": [self.approval(5, association="CONTRIBUTOR")],
            "changes after": [self.approval(5), self.approval(6, answer="changes")],
        }
        for name, comments in cases.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed(comments, self.TICK_BODY, self.MERGED)
                code, out = run(*self.TICK)
                self.assertEqual((code, out["verdict"]), (1, "needed"))
                self.assertEqual(self.patches(), [])

    def test_tick_writes_nothing_unless_the_pull_request_merged_at_that_head(self):
        cases = {
            "not merged": {**self.MERGED, "merged": False},
            "other head": {**self.MERGED, "head": {"sha": OTHER}},
        }
        for name, pull in cases.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.approval()], self.TICK_BODY, pull)
                code, out = run(*self.TICK)
                self.assertEqual((code, out["verdict"]), (1, "not_merged"))
                self.assertEqual(self.patches(), [])

    def test_an_already_ticked_or_unmarked_issue_writes_nothing(self):
        cases = {
            "already": (self.TICKED_BODY, "already"),
            "unmarked": ("## Acceptance criteria\n\n- [ ] [code] x\n", "unmarked"),
        }
        for name, (body, verdict) in cases.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.approval()], body, self.MERGED)
                code, out = run(*self.TICK)
                self.assertEqual((code, out["verdict"], out["ticked"]), (0, verdict, 0))
                self.assertEqual(self.patches(), [])

    def test_tick_usage_errors_come_before_any_gh_call(self):
        code, out = run("tick", "--repo", SLUG, "--issue", "7", "--pr", "12", "--head", "abc")
        self.assertEqual((code, out["error"]), (2, "usage"))
        self.assertEqual(self.world.argvs("gh"), [])


class StatusCarryTest(unittest.TestCase):
    BRANCH_ARGV = ["api", f"repos/{SLUG}/branches/main"]
    PULL = {"number": 12, "base": {"ref": "main"}, "head": {"sha": HEAD}}

    def setUp(self):
        self.world = ForgeWorld(self)

    def seed(self, comments, served=None):
        self.world.comment_store(SLUG, ISSUE, comments)
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": BODY})
        self.world.respond_json("gh", PULL_ARGV, self.PULL)
        self.world.respond_json("gh", self.BRANCH_ARGV, {"name": "main", "commit": {"sha": B}})
        serve(self.world, SLUG, reads(B) if served is None else served)

    def kept(self):
        return [comment(5, lm.approval_body(7, 12, A, "approved", "m1"))]

    def test_status_of_a_head_that_keeps_an_approval_is_approved(self):
        self.seed(self.kept())
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["answer"], out["comment_id"], out["kept_from"]),
                         (0, "approved", "approved", 5, A))
        for argv in self.world.argvs("gh"):
            self.assertFalse(any("ref=main" in part or "compare/main" in part for part in argv), argv)

    def test_status_of_a_head_that_changed_a_look_file_is_needed(self):
        self.seed(self.kept(), reads(B, ah_files=(PAGE,)))
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["answer"], out["comment_id"], out["kept_from"]),
                         (0, "needed", None, None, None))

    def test_status_reports_an_unreadable_carry_as_an_error(self):
        malformed = {
            "empty compare": (f"compare/{B}...{HEAD}", {}),
            "unknown file status": (f"compare/{A}...{HEAD}",
                                    {"status": "ahead", "files": [{"filename": PAGE, "status": "weird"}]}),
            "set file a dir": (f"contents/.github/look-files.json?ref={B}", {"type": "dir"}),
        }
        self.seed(self.kept())
        self.world.respond("gh", ["api", f"repos/{SLUG}/compare/{B}...{HEAD}"], exit=1,
                           stderr="gh: Internal Server Error (HTTP 500)")
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"]), (1, "error"))
        self.assertNotIn("kept_from", out)
        for name, (path, value) in malformed.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed(self.kept())
                self.world.respond_json("gh", ["api", f"repos/{SLUG}/{path}"], value)
                code, out = run(*STATUS)
                self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))
                self.assertNotIn("kept_from", out)
        with self.subTest("pull without a base"):
            self.world = ForgeWorld(self)
            self.seed(self.kept())
            self.world.respond_json("gh", PULL_ARGV, {"number": 12})
            code, out = run(*STATUS)
            self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))
            self.assertNotIn("kept_from", out)
        with self.subTest("branch not found"):
            self.world = ForgeWorld(self)
            self.seed(self.kept())
            self.world.not_found("gh", self.BRANCH_ARGV)
            code, out = run(*STATUS)
            self.assertEqual((code, out["verdict"]), (1, "error"))
            self.assertNotIn("kept_from", out)

    def test_status_of_an_absent_carry_read_is_needed(self):
        for path in (f"contents/.github/look-files.json?ref={B}", f"compare/{A}...{HEAD}"):
            with self.subTest(path):
                self.world = ForgeWorld(self)
                self.seed(self.kept())
                self.world.not_found("gh", ["api", f"repos/{SLUG}/{path}"])
                code, out = run(*STATUS)
                self.assertEqual((code, out["verdict"], out["answer"], out["comment_id"], out["kept_from"]),
                                 (0, "needed", None, None, None))

    def test_an_exact_approval_reports_no_kept_head(self):
        self.seed([comment(5, lm.approval_body(7, 12, HEAD, "approved", "m1"))])
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["kept_from"]), (0, "approved", None))
        self.assertNotIn(PULL_ARGV, self.world.argvs("gh"))


class StatusMergeCarryTest(unittest.TestCase):
    """Issue 1566: a carried head is judged from compares alone, the set file never read."""
    BRANCH_ARGV = ["api", f"repos/{SLUG}/branches/main"]
    PULL = {"number": 12, "base": {"ref": "main"}, "head": {"sha": HEAD}}
    DIG = hashlib.sha256(("a" * 64 + "\n" + "c" * 64).encode()).hexdigest()
    X = "7" * 40

    def setUp(self):
        self.world = ForgeWorld(self)

    def pics(self, cid):
        return comment(cid, lm.approval_body(7, 12, A, "approved", f"m{cid}", pictures=self.DIG))

    def line(self, cid):
        return comment(cid, lm.carry_body(7, 12, A, HEAD, self.DIG))

    def served(self, base):
        return {
            f"compare/{base}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
            f"compare/{A}...{HEAD}": cmp([TESTF]),
            f"compare/{base}...{HEAD}": cmp(commits=[(A, [FORK]), (HEAD, [A, self.X])]),
        }

    def seed(self, comments):
        self.world.comment_store(SLUG, ISSUE, comments)
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": BODY})
        self.world.respond_json("gh", PULL_ARGV, self.PULL)
        self.world.respond_json("gh", self.BRANCH_ARGV, {"name": "main", "commit": {"sha": B}})
        serve(self.world, SLUG, self.served(B))
        self.world.not_found("gh", ["api", f"repos/{SLUG}/contents/.github/look-files.json?ref={B}"])

    def test_status_of_a_carried_head_is_approved(self):
        self.seed([self.pics(5), self.line(6)])
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["answer"], out["comment_id"], out["kept_from"]),
                         (0, "approved", "approved", 5, A))
        for argv in self.world.argvs("gh"):
            self.assertFalse(any("contents/" in part for part in argv), argv)

    def test_a_non_merge_edit_outside_the_look_files_does_not_keep_a_pictured_approval(self):
        # Issue 1566 review: the look file rule alone would approve it and the landing would skip the owner's look.
        for pictured, verdict in ((True, "needed"), (False, "approved")):
            with self.subTest(pictured=pictured):
                self.world = ForgeWorld(self)
                found = self.pics(5) if pictured else comment(5, lm.approval_body(7, 12, A, "approved", "m5"))
                self.world.comment_store(SLUG, ISSUE, [found])
                self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": BODY})
                self.world.respond_json("gh", PULL_ARGV, self.PULL)
                self.world.respond_json("gh", self.BRANCH_ARGV, {"name": "main", "commit": {"sha": B}})
                serve(self.world, SLUG, reads(B))
                code, out = run(*STATUS)
                self.assertEqual((code, out["verdict"]), (0, verdict))

    def test_a_clean_integration_merge_whose_look_diff_changed_is_approved_only_through_its_carry_line(self):
        # Issue 2800: here B...A and B...H differ in the look files, so the look-files rule refuses and only the digest line keeps it.
        for lined, verdict in ((False, "needed"), (True, "approved")):
            with self.subTest(lined=lined):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5), *([self.line(6)] if lined else [])])
                self.world.respond_json("gh", ["api", f"repos/{SLUG}/contents/.github/look-files.json?ref={B}"], CONSOLE)
                code, out = run(*STATUS)
                self.assertEqual((code, out["verdict"]), (0, verdict))

    def test_a_pictured_approval_is_kept_by_the_file_rules_across_a_clean_merge_with_no_picture(self):
        # Issue 2800: no carry line and no picture; one clean merge of main, no look file in A...H, same B...A and B...H look diff.
        self.seed([self.pics(5)])
        serve(self.world, SLUG, {
            f"compare/{B}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
            f"compare/{A}...{HEAD}": cmp(["docs/x.md"]),
            f"compare/{B}...{HEAD}": cmp([PAGE], commits=[(A, [FORK]), (HEAD, [A, self.X])]),
            f"contents/.github/look-files.json?ref={B}": CONSOLE,
            # The merge changes what main changed and nothing else: a clean merge over every file, not a hand-resolved one.
            f"compare/{self.X}...{HEAD}": cmp([PAGE]),  # the pull request's own page edit, on both sides of the merge
            f"compare/{A}...{self.X}": cmp(["docs/x.md"]),
            f"compare/{self.X}...{A}": cmp([PAGE]),
        })
        with mock.patch.object(look_shoot, "shoot") as shoot, mock.patch.object(look_shoot, "run_in_checkout") as shot:
            code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["answer"], out["comment_id"], out["kept_from"]),
                         (0, "approved", "approved", 5, A))
        self.assertEqual([a for a in self.world.argvs("gh") if a[:3] == ["api", "-X", "POST"]], [])
        shoot.assert_not_called()  # no screenshot command ran, and no picture was given
        shot.assert_not_called()

    def test_a_pictured_approval_is_not_kept_by_the_file_rules_across_a_merge_resolved_by_hand(self):
        # Issue 2800 review: the merge edits a file neither parent diverges on, so it is no clean merge of its parents.
        self.seed([self.pics(5)])
        serve(self.world, SLUG, {
            f"compare/{B}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
            f"compare/{A}...{HEAD}": cmp(["docs/x.md", "src/hand.py"]),
            f"compare/{B}...{HEAD}": cmp([PAGE], commits=[(A, [FORK]), (HEAD, [A, self.X])]),
            f"contents/.github/look-files.json?ref={B}": CONSOLE,
            f"compare/{self.X}...{HEAD}": cmp(),
            f"compare/{A}...{self.X}": cmp(["docs/x.md"]),
            f"compare/{self.X}...{A}": cmp(),
        })
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["kept_from"]), (0, "needed", None))

    def test_tick_ticks_a_carried_merged_head(self):
        pull = {"number": 12, "merged": True, "head": {"sha": HEAD}, "base": {"ref": "main"},
                "merge_commit_sha": MC}
        self.world.comment_store(SLUG, ISSUE, [self.pics(5), self.line(6)])
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": TickTest.TICK_BODY})
        self.world.respond_json("gh", PULL_ARGV, pull)
        self.world.respond_json("gh", TickTest.PATCH, {"number": 7})
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{MC}"],
                                {"sha": MC, "parents": [{"sha": BT}, {"sha": HEAD}]})
        serve(self.world, SLUG, self.served(BT))
        self.world.not_found("gh", ["api", f"repos/{SLUG}/contents/.github/look-files.json?ref={BT}"])
        code, out = run("tick", *POST)
        self.assertEqual((code, out["verdict"], out["ticked"], out["kept_from"]), (0, "ticked", 1, A))


    def files_served(self, base):
        return {
            f"compare/{base}...{A}": cmp([TESTF], commits=[(A, [FORK])]),
            f"compare/{A}...{HEAD}": cmp(["docs/x.md"]),
            f"compare/{base}...{HEAD}": cmp([TESTF], commits=[(A, [FORK]), (HEAD, [A, self.X])]),
            f"contents/.github/look-files.json?ref={base}": CONSOLE,
        }

    def plain(self, cid):
        return comment(cid, lm.approval_body(7, 12, A, "approved", f"m{cid}"))

    def look_files_line(self, cid):
        return comment(cid, lm.carry_body(7, 12, A, HEAD, None))

    def test_status_of_a_look_files_carried_head_is_approved(self):
        for lined, expected in ((True, (0, "approved", "approved", 5, A)), (False, (0, "needed", None, None, None))):
            with self.subTest(lined=lined):
                self.world = ForgeWorld(self)
                self.seed([self.plain(5), *([self.look_files_line(6)] if lined else [])])
                serve(self.world, SLUG, self.files_served(B))
                code, out = run(*STATUS)
                self.assertEqual((code, out["verdict"], out["answer"], out["comment_id"], out["kept_from"]), expected)

    def test_tick_ticks_a_look_files_carried_merged_head(self):
        pull = {"number": 12, "merged": True, "head": {"sha": HEAD}, "base": {"ref": "main"},
                "merge_commit_sha": MC}
        self.world.comment_store(SLUG, ISSUE, [self.plain(5), self.look_files_line(6)])
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": TickTest.TICK_BODY})
        self.world.respond_json("gh", PULL_ARGV, pull)
        self.world.respond_json("gh", TickTest.PATCH, {"number": 7})
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{MC}"],
                                {"sha": MC, "parents": [{"sha": BT}, {"sha": HEAD}]})
        serve(self.world, SLUG, self.files_served(BT))
        code, out = run("tick", *POST)
        self.assertEqual((code, out["verdict"], out["ticked"], out["kept_from"]), (0, "ticked", 1, A))


class CarryVerbTest(unittest.TestCase):
    """Issue 1566: `carry` checks a merges-only head and records one carry line for it."""
    BRANCH_ARGV = ["api", f"repos/{SLUG}/branches/main"]
    X = "7" * 40
    T = "6" * 40
    DIG = lm.picture_digest([("before", lm.picture_id(b"before")), ("after", lm.picture_id(b"after"))])
    PM_FIELDS = {"issue": "7", "pr": "12", "from": A, "to": HEAD, "pictures": DIG, "rule": "picture-match"}
    LINE = lm.carry_body(7, 12, A, HEAD, DIG)

    def setUp(self):
        self.world = ForgeWorld(self)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.before = self.tmp / "before.png"
        self.after = self.tmp / "after.png"
        self.before.write_bytes(b"before")
        self.after.write_bytes(b"after")

    def carry_args(self, *, source=A):
        return ["carry", *POST, "--from", source, "--before", str(self.before), "--after", str(self.after)]

    def merges(self, tail=None):
        return {
            f"compare/{B}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
            f"compare/{A}...{HEAD}": cmp(["docs/x.md"]),
            f"compare/{B}...{HEAD}": cmp(commits=tail or [(A, [FORK]), (HEAD, [A, self.X])]),
        }

    def seed(self, comments, compares=None, *, body=BODY, head=HEAD, state="open", trusted=True):
        self.world.comment_store(SLUG, ISSUE, comments, **({"labels": []} if trusted else {}))
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": body})
        self.world.respond_json("gh", PULL_ARGV, {"number": 12, "state": state, "base": {"ref": "main"},
                                                  "head": {"sha": head}})
        self.world.respond_json("gh", self.BRANCH_ARGV, {"name": "main", "commit": {"sha": B}})
        serve(self.world, SLUG, self.merges() if compares is None else compares)

    def pics(self, cid, pictures=None, head=A, answer="approved"):
        return comment(cid, lm.approval_body(7, 12, head, answer, f"m{cid}", pictures=(pictures or self.DIG) if answer == "approved" else None))

    def pm_line(self, cid, issue=7, **change):
        fields = {**self.PM_FIELDS, "issue": str(issue), **change}
        fields = {key: value for key, value in fields.items() if value is not None}
        return comment(cid, forge_markers.render(lm.CARRY_KIND, fields, "x"))

    def posted(self):
        return [a for a in self.world.argvs("gh") if a[:3] == ["api", "-X", "POST"]]

    def test_carry_posts_one_carry_line_when_only_merges_came_in_and_the_pictures_match(self):
        self.seed([self.pics(5)])
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["from"], out["reason"], out["pictures"], out["comment_id"]),
                         (0, "carried", A, None, self.DIG, 100))
        self.assertEqual(list(out), ["command", "action", "repo", "issue", "pr", "head", "verdict", "from",
                                     "reason", "rule", "pictures", "comment_id"])
        self.assertEqual(out["rule"], "pictures")
        stored = self.world.stored()
        self.assertEqual([c["id"] for c in stored], [5, 100])
        self.assertEqual(stored[1]["body"], self.LINE)
        self.assertFalse([c for c in stored if c["id"] != 5 and c["body"].startswith("<!-- agent:look v1")])

    def test_a_repeat_carry_posts_nothing_new(self):
        self.seed([self.pics(5), comment(6, self.LINE)])
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "carried", 6))
        self.assertEqual(len(self.world.stored()), 2)
        self.assertEqual(self.posted(), [])

    def assert_needed(self, reason, code=0):
        got, out = run(*self.carry_args())
        self.assertEqual((got, out["verdict"], out["reason"], out["comment_id"]), (code, "needed", reason, None))
        self.assertEqual(self.posted(), [])
        return out

    def test_a_changed_picture_carries_nothing(self):
        self.after.write_bytes(b"after, moved")
        self.seed([self.pics(5)])
        self.assert_needed("pictures-differ")
        for argv in self.world.argvs("gh"):
            self.assertFalse(any("pulls/" in part or "compare/" in part for part in argv), argv)

    def test_swapped_before_and_after_pictures_carry_nothing(self):
        # The same two picture ids, each in the other's role, are another card: the approved after picture differs.
        self.seed([self.pics(5)])
        argv = ["carry", *POST, "--from", A, "--before", str(self.after), "--after", str(self.before)]
        code, out = run(*argv)
        self.assertEqual((code, out["verdict"], out["reason"], out["comment_id"]), (0, "needed", "pictures-differ", None))
        self.assertEqual(self.posted(), [])
        for argv in self.world.argvs("gh"):
            self.assertFalse(any("pulls/" in part or "compare/" in part for part in argv), argv)

    def test_a_repeat_carry_names_the_line_the_writers_kept_when_two_are_visible(self):
        # Writers keep the smallest live line and delete the other, so a retry that sees both names the smaller.
        self.seed([self.pics(5), comment(101, self.LINE), comment(100, self.LINE)])
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "carried", 100))
        self.assertEqual(self.posted(), [])

    DIG3 = lm.picture_digest([("before", lm.picture_id(b"before")), ("after", lm.picture_id(b"after")), (None, lm.picture_id(b"detail"))])

    def shots3(self):
        """Three files, names and times differing from any approved ones: a before, an after and an unpaired detail."""
        paths = [self.tmp / "shots3" / d / n for d, n in (("before", "host-alerts-panel-1440.png"), ("after", "host-alerts-panel-1440.png"), ("after", "host-alerts-detail-1440.png"))]
        paths[0].parent.mkdir(parents=True), paths[1].parent.mkdir(parents=True)
        for path, data, stamp in zip(paths, (b"before", b"after", b"detail"), (1, 2_000_000_000, 3)):
            path.write_bytes(data)
            os.utime(path, (stamp, stamp))
        return [str(p) for p in paths]

    def test_a_pictures_carry_compares_content_not_names_or_times(self):
        self.seed([self.pics(5, pictures=self.DIG3)])
        before, after, detail = self.shots3()
        code, out = run("carry", *POST, "--from", A, "--before", before, "--after", after, "--picture", detail)
        self.assertEqual((code, out["verdict"], out["rule"], out["pictures"]), (0, "carried", "pictures", self.DIG3))
        lines = self.world.stored()[1]["body"].splitlines()
        self.assertEqual(lines[0], lm.carry_body(7, 12, A, HEAD, self.DIG3).splitlines()[0])
        self.assertIn(f"head {A[:7]}", lines[1])

    def test_added_or_missing_pictures_carry_nothing(self):
        before, after, detail = self.shots3()
        (self.tmp / "extra.png").write_bytes(b"extra")
        for name, extra in {"added": ["--picture", detail, "--picture", str(self.tmp / "extra.png")], "missing": []}.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5, pictures=self.DIG3)])
                code, out = run("carry", *POST, "--from", A, "--before", before, "--after", after, *extra)
                self.assertEqual((code, out["verdict"], out["reason"]), (0, "needed", "pictures-differ"))
                self.assertEqual(self.posted(), [])

    def test_a_resumed_picture_set_makes_a_valid_look_card(self):
        def card(*pairs):
            members = [{"picture": lm.picture_id(w.encode()), "line": w, **({"pair": p} if p else {})} for w, p in pairs]
            return {"questions": [{"question": "Does it look right?", "blocks": "the slice", "options": ["Approve this version", "Ask for changes"],
                                   "recommended": "Approve this version", "look": {"issue": 7, "pr": 12, "head": HEAD, "approve": "Approve this version"}, "pictures": members}]}
        kept = sprints.checked_round(card(("before", "before"), ("after", "after"), ("detail", None)))["questions"][0]["pictures"]
        self.assertEqual([m.get("pair") for m in kept], ["before", "after", None])
        for name, pairs, refusal in (("one after", [("after", "after"), ("detail", None)], sprints.LOOK_PAIR.format(n=1)),
                                     ("two afters", [("before", "before"), ("after", "after"), ("again", "after")], sprints.PAIR_TWICE.format(n=1, pair="after"))):
            with self.subTest(name), self.assertRaises(sprints.Refused) as caught:
                sprints.checked_round(card(*pairs))
            self.assertEqual(str(caught.exception), refusal)

    def test_a_non_merge_commit_carries_nothing(self):
        self.seed([self.pics(5)], self.merges([(A, [FORK]), (HEAD, [A])]))
        self.assert_needed("not-merges")

    def test_a_pictured_approval_with_no_pictures_carries_by_the_look_files_rule(self):
        # Issue 2800: no picture flag takes the look-files rule; a non-merge commit and a closed pull request answer first.
        argv = ["carry", *POST, "--from", A]
        cases = {"merges only": (self.files(), {}, (0, "carried", None, "look-files", 100), 1),
                 "non-merge commit": (self.files(tail=[(A, [FORK]), (HEAD, [A])]), {}, (0, "needed", "not-merges", "look-files", None), 0),
                 "closed pull request": (self.files(), {"state": "closed"}, (1, "moved", None, "look-files", None), 0)}
        for name, (compares, extra, want, posts) in cases.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5)], compares, **extra)
                code, out = run(*argv)
                self.assertEqual((code, out["verdict"], out["reason"], out["rule"], out["comment_id"]), want)
                self.assertNotEqual(out["reason"], "pictures-missing")
                self.assertEqual(len(self.posted()), posts)
        # The files cannot carry it, or the merge is no clean merge: only pictures can settle it, and nothing is written.
        refused = {"a look file differs": self.files(h_files=(TESTF, PAGE)),
                   "a merge resolved by hand": self.files(ah_files=("docs/x.md", "src/hand.py")) | {
                       f"compare/{A}...{self.X}": cmp(["docs/x.md"])},
                   "a screenshot tool changed": self.files(ah_files=(lm.PICTURE_TOOL_FILES[0],))}
        for name, compares in refused.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5)], compares)
                code, out = run(*argv)
                self.assertEqual((code, out["verdict"], out["reason"], out["rule"], out["comment_id"]),
                                 (0, "needed", "pictures-missing", "pictures", None))
                self.assertEqual(self.posted(), [])
        # A repeat names the existing look-files line and writes nothing, not even a post it would delete (never the digest line).
        self.world = ForgeWorld(self)
        self.seed([self.pics(5), comment(6, self.LINE), comment(7, lm.carry_body(7, 12, A, HEAD, None))], self.files())
        code, out = run(*argv)
        self.assertEqual((code, out["verdict"], out["rule"], out["comment_id"]), (0, "carried", "look-files", 7))
        self.assertEqual(self.posted(), [])
        self.assertFalse([a for a in self.world.argvs("gh") if "DELETE" in a])
        self.assertEqual([c["id"] for c in self.world.stored()], [5, 6, 7])

    def test_no_carried_approval_carries_nothing(self):
        cases = {
            "no comments": [],
            "changes on another head": [self.pics(5, head=OTHER, answer="changes")],
            "a fix approval": [comment(5, lm.approval_body(7, 12, A, "fix", "m5", words="bold"))],
        }
        for name, comments in cases.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed(comments)
                self.assert_needed("no-approval")

    def test_a_carry_from_another_head_than_the_approval_carries_nothing(self):
        self.seed([self.pics(5)])
        got, out = run(*self.carry_args(source=self.T))
        self.assertEqual((got, out["verdict"], out["reason"], out["from"]), (0, "needed", "source-differs", A))
        self.assertEqual(self.posted(), [])
        for argv in self.world.argvs("gh"):
            self.assertFalse(any("pulls/" in part or "compare/" in part for part in argv), argv)

    def test_an_exact_approval_needs_no_carry(self):
        self.seed([comment(5, lm.approval_body(7, 12, HEAD, "approved", "m5"))])
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "approved", None))
        self.assertEqual(self.posted(), [])

    def test_an_unmarked_issue_is_unmarked(self):
        self.seed([self.pics(5)], body="no marker here")
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"]), (0, "unmarked"))
        self.assertEqual(self.world.argvs("gh"), [ISSUE_ARGV])

    def test_a_moved_pull_request_posts_nothing(self):
        for name, extra in {"head": {"head": OTHER}, "state": {"state": "closed"}}.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5)], **extra)
                code, out = run(*self.carry_args())
                self.assertEqual((code, out["verdict"]), (1, "moved"))
                self.assertEqual(self.posted(), [])

    def test_an_untrusted_carry_post_is_untrusted(self):
        self.seed([self.pics(5)], trusted=False)
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"]), (1, "untrusted"))

    def test_an_unreadable_compare_is_an_error(self):
        compares = self.merges()
        compares[f"compare/{B}...{HEAD}"] = {}
        self.seed([self.pics(5)], compares)
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))
        self.assertEqual(self.posted(), [])

    def test_overlapping_carries_settle_on_one_trusted_line(self):
        real = forge_markers._posted
        for rival, comment_id, deleted in ((99, 99, True), (101, 100, False)):
            with self.subTest(rival=rival):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5)])

                def rival_first(slug, issue, body, rival=rival):
                    self.world.append_comment({"id": rival, "body": self.LINE, "author_association": "OWNER",
                                               "created_at": T0, "updated_at": T0})
                    return real(slug, issue, body)

                with mock.patch.object(forge_markers, "_posted", side_effect=rival_first):
                    code, out = run(*self.carry_args())
                self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "carried", comment_id))
                delete = ["api", "-X", "DELETE", f"repos/{SLUG}/issues/comments/100"]
                self.assertEqual(delete in self.world.argvs("gh"), deleted)
                lines = [c["id"] for c in self.world.stored() if c["body"].startswith("<!-- agent:look-carry")]
                self.assertEqual(lines, [99] if deleted else [100, 101])

    TESTCONTENTS = f"contents/.github/look-files.json?ref={B}"

    def files(self, a_files=(TESTF,), h_files=(TESTF,), tail=None, ah_files=("docs/x.md",)):
        return {
            f"compare/{B}...{A}": cmp(a_files, commits=[(A, [FORK])]),
            f"compare/{A}...{HEAD}": cmp(ah_files),
            f"compare/{B}...{HEAD}": cmp(h_files, commits=tail or [(A, [FORK]), (HEAD, [A, self.X])]),
            self.TESTCONTENTS: CONSOLE,
            # The merge's other compares, read for a pictured approval only: main changed what A...H lists, nothing else.
            f"compare/{self.X}...{HEAD}": cmp(),
            f"compare/{A}...{self.X}": cmp(ah_files),
            f"compare/{self.X}...{A}": cmp(),
        }

    def plain(self, cid):
        return comment(cid, lm.approval_body(7, 12, A, "approved", f"m{cid}"))

    def look_files_run(self, *extra):
        return run("carry", *POST, "--from", A, *extra)

    def assert_look_needed(self, reason, rule="look-files"):
        code, out = self.look_files_run()
        self.assertEqual((code, out["verdict"], out["reason"], out["rule"], out["comment_id"]),
                         (0, "needed", reason, rule, None))
        self.assertEqual(self.posted(), [])
        return out

    def test_an_approval_without_pictures_carries_by_the_unchanged_look_file_diff(self):
        self.seed([self.plain(5)], self.files())
        code, out = self.look_files_run()
        self.assertEqual((code, out["verdict"], out["from"], out["reason"], out["rule"], out["pictures"],
                          out["comment_id"]), (0, "carried", A, None, "look-files", None, 100))
        self.assertEqual(list(out), ["command", "action", "repo", "issue", "pr", "head", "verdict", "from",
                                     "reason", "rule", "pictures", "comment_id"])
        self.assertEqual(self.world.stored()[-1]["body"], lm.carry_body(7, 12, A, HEAD, None))

    def test_an_unchanged_change_to_a_look_file_carries(self):
        self.seed([self.plain(5)], self.files((PAGE,), (PAGE,)))
        code, out = self.look_files_run()
        self.assertEqual((code, out["verdict"], out["rule"]), (0, "carried", "look-files"))

    def test_a_changed_look_file_diff_carries_nothing(self):
        self.seed([self.plain(5)], self.files((TESTF,), (TESTF, PAGE)))
        self.assert_look_needed("look-files-differ")

    def test_a_non_merge_commit_carries_nothing_under_the_look_file_rule(self):
        self.seed([self.plain(5)], self.files(tail=[(A, [FORK]), (HEAD, [A])]))
        self.assert_look_needed("not-merges")

    def test_an_absent_look_file_set_carries_nothing(self):
        compares = self.files()
        del compares[self.TESTCONTENTS]
        self.seed([self.plain(5)], compares)
        self.world.not_found("gh", ["api", f"repos/{SLUG}/{self.TESTCONTENTS}"])
        self.assert_look_needed("no-look-files")

    def test_an_unreadable_look_file_set_is_an_error(self):
        compares = self.files()
        compares[self.TESTCONTENTS] = contents("{}")
        self.seed([self.plain(5)], compares)
        code, out = self.look_files_run()
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))
        self.assertEqual(self.posted(), [])

    OWN = "docs/own.md"
    TOOL = "tests/console_screenshots.py"

    def test_a_pictured_approval_with_the_wrong_pictures_still_carries_nothing(self):
        self.seed([self.pics(5, pictures="0" * 64)], self.files((self.OWN,), (self.OWN,)))
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["reason"]), (0, "needed", "pictures-differ"))

    def test_a_repeat_look_files_carry_posts_nothing_new(self):
        self.seed([self.plain(5), comment(6, lm.carry_body(7, 12, A, HEAD, None))], self.files())
        code, out = self.look_files_run()
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "carried", 6))
        self.assertEqual(self.posted(), [])

    def test_the_look_file_carry_reads_each_path_once(self):
        self.seed([self.plain(5)], self.files())
        self.look_files_run()
        reads_made = [a for a in self.world.argvs("gh")
                      if a[0] == "api" and ("compare/" in a[1] or "contents/" in a[1])]
        self.assertEqual(len(reads_made), 4)
        self.assertEqual(len(reads_made), len({tuple(a) for a in reads_made}))

    def test_a_look_files_line_does_not_carry_a_pictured_approval(self):
        self.seed([self.pics(5), comment(6, lm.carry_body(7, 12, A, HEAD, None))])
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["rule"], out["comment_id"]), (0, "carried", "pictures", 100))
        self.assertEqual(self.world.stored()[-1]["body"], self.LINE)

    def test_a_merge_that_brought_a_look_file_in_carries_nothing(self):
        self.seed([self.plain(5)], self.files(ah_files=("docs/x.md", PAGE)))
        self.assert_look_needed("look-files-differ")

    def test_a_look_file_one_merge_brought_in_and_a_later_merge_took_out_carries_nothing(self):
        two = [(A, [FORK]), (self.T, [A, self.X]), (HEAD, [self.T, OTHER])]
        compares = self.files(tail=two)
        compares[f"compare/{A}...{self.T}"] = cmp([PAGE])
        compares[f"compare/{self.T}...{HEAD}"] = cmp([PAGE])
        self.seed([self.plain(5)], compares)
        self.assert_look_needed("look-files-differ")
        compares[f"compare/{A}...{self.T}"] = cmp(["docs/x.md"])
        compares[f"compare/{self.T}...{HEAD}"] = cmp(["docs/y.md"])
        self.seed([self.plain(5)], compares)
        code, out = self.look_files_run()
        self.assertEqual((code, out["verdict"], out["rule"]), (0, "carried", "look-files"))

    def test_an_unreadable_listing_of_the_merges_is_an_error(self):
        compares = self.files()
        compares[f"compare/{A}...{HEAD}"] = {"status": "ahead", "files": "x", "total_commits": 0, "commits": []}
        self.seed([self.plain(5)], compares)
        code, out = self.look_files_run()
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))
        self.assertIn(f"compare/{A}...{HEAD}", out["detail"])
        self.assertEqual(self.posted(), [])

    def test_a_malformed_pictures_field_carries_nothing(self):
        bad = comment(5, forge_markers.render(lm.KIND, {"issue": "7", "pr": "12", "head": A,
                                                         "answer": "approved", "message": "m5",
                                                         "pictures": "zz"}, "x"))
        for name, extra in (("none given", []), ("pictures given", ["--before", str(self.before), "--after", str(self.after)])):
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([bad], self.files())
                code, out = self.look_files_run(*extra)
                self.assertEqual((code, out["verdict"], out["reason"], out["rule"]),
                                 (0, "needed", "pictures-unreadable", None))
                self.assertEqual(self.posted(), [])
                for argv in self.world.argvs("gh"):
                    self.assertFalse(any("pulls/" in part or "compare/" in part for part in argv), argv)

    def test_a_line_naming_both_rules_never_wins_the_write(self):
        odd = comment(6, forge_markers.render(lm.CARRY_KIND, {"issue": "7", "pr": "12", "from": A, "to": HEAD,
                                                              "pictures": self.DIG, "rule": "look-files"}, "x"))
        for name, approval, compares, argv in (
                ("look-files", self.plain(5), self.files(), ["carry", *POST, "--from", A]),
                ("pictures", self.pics(5), None, self.carry_args())):
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([approval, odd], compares)
                code, out = run(*argv)
                self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "carried", 100))
                self.assertFalse([a for a in self.world.argvs("gh") if a[:3] == ["api", "-X", "DELETE"]])
                self.assertEqual([c["id"] for c in self.world.stored()], [5, 6, 100])
                if name == "look-files":
                    code, out = run(*STATUS)
                    self.assertEqual((code, out["verdict"], out["comment_id"], out["kept_from"]),
                                     (0, "approved", 5, A))

    def own_files_comment(self, cid, **extra):
        fields = {"issue": "7", "pr": "12", "from": A, "to": HEAD, "rule": "own-files", **extra}
        return comment(cid, forge_markers.render(lm.CARRY_KIND, fields, "x"))

    def shot(self, head, changed=None):
        """`<run>/look/<head>/` as `look_shoot.shoot` leaves it: before/a.png, after/a.png, after/z.png."""
        folder = self.tmp / "run" / "look" / head
        for name, data in {"before/a.png": b"before", "after/a.png": b"after", "after/z.png": b"extra",
                           **(changed or {})}.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)
        record_ids(folder)

    def three(self):
        return lm.picture_digest([("before", lm.picture_id(b"before")), ("after", lm.picture_id(b"after")),
                                  (None, lm.picture_id(b"extra"))])

    def rematch(self):
        return run("rematch", *POST, "--run-dir", str(self.tmp / "run"))

    def screenshots_merge(self):
        shots = "tests/console_screenshots.py"
        compares = self.merges()
        compares[f"compare/{A}...{HEAD}"] = cmp([shots])
        compares[f"compare/{B}...{HEAD}"] = cmp([PAGE, shots], commits=[(A, [FORK]), (HEAD, [A, self.X])])
        compares[f"contents/.github/look-files.json?ref={B}"] = CONSOLE
        return compares

    def test_rematch_asks_again_naming_the_one_differing_picture_and_carries_identical_ones(self):
        shots = "tests/console_screenshots.py"
        self.shot(A)
        self.shot(HEAD, {"after/a.png": b"after, moved"})
        self.seed([self.pics(5, pictures=self.three())], self.screenshots_merge())
        code, out = self.rematch()
        self.assertEqual((code, out["verdict"], out["rule"], out["comment_id"]), (0, "asked", None, None))
        look = out["look"]
        self.assertEqual((look["head"], look["repeat"]["from"], look["repeat"]["changed"]), (HEAD, A, shots))
        self.assertIn(shots, look["repeat"]["why"])
        run_head = self.tmp / "run" / "look" / HEAD
        self.assertEqual(look["pictures"],
                         [{"kind": "before", "path": str(run_head / "before/a.png"), "unchanged": True,
                           "id": hashlib.sha256(b"before").hexdigest()},
                          {"kind": "after", "path": str(run_head / "after/a.png"),
                           "id": hashlib.sha256(b"after, moved").hexdigest()},
                          {"kind": "picture", "path": str(run_head / "after/z.png"), "unchanged": True,
                           "id": hashlib.sha256(b"extra").hexdigest()}])
        self.assertEqual(self.posted(), [])
        kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
        # Issue 2800 review: the merge changed a screenshot tool, so no file rule keeps the approval the rematch asked about.
        self.assertEqual((kept["verdict"], kept["reason"], kept["comment_id"]),
                         ("needed", "a shoot and rematch decide", None))
        with self.subTest("the approved pictures are not kept"):
            shutil.rmtree(self.tmp / "run" / "look" / A)
            code, out = self.rematch()
            self.assertEqual((code, out["verdict"]), (0, "asked"))
            self.assertFalse([p for p in out["look"]["pictures"] if "unchanged" in p])
            self.assertIn("not kept", out["look"]["repeat"]["why"])
            self.assertEqual(out["look"]["repeat"]["changed"], shots)
        with self.subTest("a folder of other pictures is not compared"):
            self.shot(A, {"before/a.png": b"older before"})
            code, out = self.rematch()
            self.assertFalse([p for p in out["look"]["pictures"] if "unchanged" in p])
            self.assertIn("not kept", out["look"]["repeat"]["why"])
        with self.subTest("identical pictures carry"):
            self.shot(A)
            self.shot(HEAD)
            code, out = self.rematch()
            self.assertEqual((code, out["verdict"], out["rule"], out["pictures"], out["comment_id"]),
                             (0, "carried", "picture-match", self.three(), 100))
            self.assertEqual(self.world.stored()[-1]["body"].splitlines()[0],
                             f"<!-- agent:look-carry v1 issue=7 pr=12 from={A} to={HEAD} pictures={self.three()} "
                             f"rule=picture-match -->")
            code, status = run(*STATUS)
            self.assertEqual((code, status["verdict"], status["comment_id"], status["kept_from"]),
                             (0, "approved", 5, A))
            self.assertEqual(len(self.posted()), 1)
            kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
            self.assertEqual((kept["verdict"], kept["comment_id"]), ("approved", 5))

    def test_rematch_asks_without_an_approval_and_answers_moved_and_not_merges_as_carry_does(self):
        self.shot(HEAD)
        with self.subTest("no approval"):
            self.seed([], self.screenshots_merge())
            code, out = self.rematch()
            self.assertEqual((code, out["verdict"], list(out["look"])), (0, "asked", ["head", "pictures"]))
            self.assertEqual(len(out["look"]["pictures"]), 3)
        with self.subTest("moved"):
            self.world = ForgeWorld(self)
            self.seed([self.pics(5, pictures=self.three())], self.screenshots_merge(), head=OTHER)
            code, out = self.rematch()
            self.assertEqual((code, out["verdict"]), (1, "moved"))
        with self.subTest("not merges"):
            self.world = ForgeWorld(self)
            self.seed([self.pics(5, pictures=self.three())], self.merges([(A, [FORK]), (HEAD, [A])]))
            code, out = self.rematch()
            self.assertEqual((code, out["verdict"], out["reason"]), (0, "needed", "not-merges"))
        with self.subTest("no pictures shot"):
            code, out = run("rematch", *POST, "--run-dir", str(self.tmp / "none"))
            self.assertEqual((code, out["error"]), (2, "usage"))

    def test_rematch_takes_the_ids_the_shoot_recorded_and_refuses_a_picture_replaced_since(self):
        """Issue 2707: the stop's ids are the shoot's, so a file swapped between the shoot and the rematch is refused."""
        self.shot(HEAD)
        folder = self.tmp / "run" / "look" / HEAD
        recorded = {"before": {"a.png": hashlib.sha256(b"before").hexdigest()},
                    "after": {"a.png": hashlib.sha256(b"after").hexdigest(), "z.png": hashlib.sha256(b"extra").hexdigest()}}
        (folder / "ids.json").write_text(json.dumps(recorded), encoding="utf-8")
        self.seed([], self.screenshots_merge())
        code, out = self.rematch()
        self.assertEqual((code, out["verdict"], {str(Path(item["path"]).relative_to(folder)): item["id"]
                                                 for item in out["look"]["pictures"]}),
                         (0, "asked", {"before/a.png": recorded["before"]["a.png"], "after/a.png": recorded["after"]["a.png"],
                                       "after/z.png": recorded["after"]["z.png"]}))
        (folder / "after" / "z.png").write_bytes(b"swapped after the shoot")
        self.world = ForgeWorld(self)
        self.seed([], self.screenshots_merge())
        code, out = self.rematch()
        self.assertEqual((code, out["error"]), (2, "usage"))

    def test_rematch_digests_the_ids_it_verified_not_the_files_read_again(self):
        """A file swapped after `shot_pictures` verified it must not change the digest rematch carries an approval for."""
        self.shot(HEAD)
        folder = self.tmp / "run" / "look" / HEAD
        real = look_shoot.shot_pictures

        def verified_then_swapped(run_dir, head):
            listing = real(run_dir, head)
            (folder / "after" / "z.png").write_bytes(b"swapped after the check")
            return listing

        self.seed([self.pics(5, pictures=self.three())], self.screenshots_merge())
        with mock.patch.object(look_shoot, "shot_pictures", verified_then_swapped):
            out = look_approval.rematch_result(SLUG, ISSUE, PR, HEAD, str(self.tmp / "run"))
        self.assertEqual((out["verdict"], out["pictures"]), ("carried", self.three()))

    def test_rematch_refuses_a_folder_whose_record_was_deleted_and_a_picture_swapped(self):
        """Issue 2707: a folder with no `ids.json` is never read by hashing its files, so deleting the record gets nothing through."""
        self.shot(HEAD)
        folder = self.tmp / "run" / "look" / HEAD
        (folder / "ids.json").unlink()
        (folder / "after" / "z.png").write_bytes(b"swapped after the shoot")
        self.seed([], self.screenshots_merge())
        code, out = self.rematch()
        self.assertEqual((code, out["error"]), (2, "usage"))
        self.assertIn("no ids.json", out["detail"])

    def test_rematch_says_which_states_the_before_run_took_a_picture_of_and_names_none_it_cannot_tell(self):
        """Issue 2707: a stop names the states the before run is known to have run; an after-only stop names none."""
        folder = self.tmp / "run" / "look" / HEAD
        cases = (("a state new beside one the before run took",
                  {"before/settings-390.png": b"b", "after/settings-390.png": b"a", "after/dashboard-390.png": b"d"},
                  ["settings"]),
                 ("an after-only look", {"after/dashboard-390.png": b"d"}, []),
                 ("every state pictured at main", {"before/settings-390.png": b"b", "after/settings-390.png": b"a"}, None))
        for name, files, ran in cases:
            with self.subTest(name):
                shutil.rmtree(folder, ignore_errors=True)
                (folder / "before").mkdir(parents=True)
                for path, data in files.items():
                    (folder / path).parent.mkdir(parents=True, exist_ok=True)
                    (folder / path).write_bytes(data)
                record_ids(folder)
                self.world = ForgeWorld(self)
                self.seed([], self.screenshots_merge())
                code, out = self.rematch()
                self.assertEqual((code, out["verdict"], out["look"].get("before_ran")), (0, "asked", ran))

    def test_status_does_not_read_an_own_files_carry_line_as_a_kept_approval(self):
        self.seed([self.pics(5), self.own_files_comment(6)], self.files((TESTF,), (TESTF, PAGE)))
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["comment_id"], out["kept_from"]), (0, "needed", None, None))

    def test_keep_answers_only_what_status_reads_and_writes_nothing(self):
        merged = self.merges()
        merged[f"compare/{A}...{HEAD}"] = cmp([PAGE])
        looks = {f"contents/.github/look-files.json?ref={B}": CONSOLE}
        cases = (("an exact approval", [self.pics(5, head=HEAD)], None, ("approved", 5)),
                 ("a picture-match line carrying the digest", [self.pics(5), self.pm_line(6)], merged,
                  ("approved", 5)),
                 ("only an own-files line on the open pull request", [self.pics(5), self.own_files_comment(6)],
                  {**self.merges(), **looks}, ("needed", None)),
                 ("no line after a merge touching no own file", [self.pics(5)], {**self.merges(), **looks},
                  ("needed", None)))
        for name, comments, compares, expected in cases:
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed(comments, compares)
                kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
                self.assertEqual((kept["verdict"], kept["comment_id"]), expected)
                self.assertEqual(self.posted(), [])

    def test_keep_holds_an_approval_across_commits_that_touch_only_test_files(self):
        kept_test = "tests/test_engine_verify_checks_continue.py"
        shell_test = "home/common/agent-skills/evals/tests/test-run-eval-tree.sh"
        cases = (("only a test file", (kept_test,), ("approved", 5)),
                 ("a declared shell test", (kept_test, shell_test), ("approved", 5)),
                 ("a test file and a delivery module", (kept_test, "python/agent_tools/delivery/landing.py"),
                  ("needed", None)),
                 ("a production module named test_", (kept_test, "python/agent_tools/console/test_renderer.py"),
                  ("needed", None)),
                 ("a picture tool", (kept_test, "tests/console_screenshots.py"), ("needed", None)),
                 ("a picture tool named test_ (Home's pictures are drawn from it)", (kept_test, TESTF),
                  ("needed", None)))
        for name, listed, expected in cases:
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.plain(5)], self.files((TESTF,), (TESTF,), tail=[(A, [FORK]), (HEAD, [A])],
                                                      ah_files=listed))
                kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
                self.assertEqual((kept["verdict"], kept["comment_id"]), expected)
                self.assertEqual(self.posted(), [])

    def test_keep_judges_each_commit_after_the_approved_head_not_only_their_sum(self):
        kept_test, prod, mid = "tests/test_engine_verify_checks_continue.py", "python/agent_tools/delivery/landing.py", "8" * 40
        cases = (("a production edit a later commit reverted", (prod,), ("needed", None)),
                 ("two commits that list only test files", (kept_test,), ("approved", 5)))
        for name, first, expected in cases:
            with self.subTest(name):
                self.world = ForgeWorld(self)
                compares = self.files((TESTF,), (TESTF,), tail=[(A, [FORK]), (mid, [A]), (HEAD, [mid])],
                                      ah_files=(kept_test,))
                compares[f"compare/{A}...{mid}"] = cmp(first)
                compares[f"compare/{mid}...{HEAD}"] = cmp((*first, kept_test))
                self.seed([self.plain(5)], compares)
                kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
                self.assertEqual((kept["verdict"], kept["comment_id"]), expected)

    def test_the_test_file_globs_are_the_contracts_declared_test_paths(self):
        snapshot = resolve_project.resolve(str(REPO_ROOT))
        self.assertEqual(list(lm.TEST_FILE_GLOBS), snapshot["bindings"]["workflow"]["tests"]["paths"])

    def test_keep_names_the_issues_look_states(self):
        marker = BODY.rstrip("\n")
        cases = (("two states", marker + "\n  look states: stopped-runs, desk-rows\n", [self.pics(5, head=HEAD)],
                  "approved", "stopped-runs,desk-rows"),
                 ("needed with two states", marker + "\n  look states: stopped-runs, desk-rows\n", [],
                  "needed", "stopped-runs,desk-rows"),
                 ("one state", marker + "\n  look states: desk-rows\n", [], "needed", "desk-rows"),
                 ("no line", BODY, [], "needed", ""),
                 ("no marker", "no marker here", [], "unmarked", ""))
        for name, body, comments, verdict, states in cases:
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed(comments, body=body)
                kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
                self.assertEqual((kept["verdict"], kept["states"]), (verdict, states))
                self.assertEqual(self.posted(), [])

    def test_a_merge_changing_a_page_import_outside_the_look_globs_is_carried_only_by_a_rematch_of_the_shot_pictures(self):
        host = "python/agent_tools/hosts/host_alerts_panel.py"  # the page imports it; no look glob names it
        for name, merged in (("no own file touched", (host,)), ("an own file touched", (PAGE, host))):
            compares = {**self.merges(), f"compare/{A}...{HEAD}": cmp(merged),
                        f"contents/.github/look-files.json?ref={B}": CONSOLE}
            with self.subTest(name, shot="identical"):
                self.world = ForgeWorld(self)
                self.shot(A)
                self.shot(HEAD)
                self.seed([self.pics(5, pictures=self.three())], compares)
                kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
                self.assertEqual((kept["verdict"], kept["comment_id"]), ("needed", None))
                self.assertEqual(self.posted(), [])
                code, out = self.rematch()
                self.assertEqual((code, out["verdict"], out["rule"], out["comment_id"]),
                                 (0, "carried", "picture-match", 100))
                self.assertEqual(len(self.posted()), 1)
                code, status = run(*STATUS)
                self.assertEqual((code, status["verdict"], status["comment_id"], status["kept_from"]),
                                 (0, "approved", 5, A))
            with self.subTest(name, shot="differing"):
                self.world = ForgeWorld(self)
                self.shot(HEAD, {"after/a.png": b"after, moved"})
                self.seed([self.pics(5, pictures=self.three())], compares)
                kept = look_approval.keep_result(SLUG, ISSUE, PR, HEAD)
                self.assertEqual((kept["verdict"], kept["comment_id"]), ("needed", None))
                code, out = self.rematch()
                self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "asked", None))
                self.assertEqual(self.posted(), [])

    def test_status_reads_a_picture_match_carry_line_as_a_kept_approval(self):
        compares = self.merges()
        compares[f"compare/{A}...{HEAD}"] = cmp([PAGE])
        self.seed([self.pics(5), self.pm_line(6)], compares)
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["comment_id"], out["kept_from"]), (0, "approved", 5, A))

    def test_status_holds_a_picture_match_line_only_where_every_commit_is_a_merge(self):
        served = {f"compare/{B}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
                  f"compare/{A}...{HEAD}": cmp(["docs/x.md"]),
                  f"compare/{B}...{HEAD}": cmp(commits=[(A, [FORK]), (HEAD, [A])]),
                  f"contents/.github/look-files.json?ref={B}": CONSOLE}
        for name, line, expected in (("digest-only line", comment(6, self.LINE), (0, "approved", 5, A)),
                                     ("picture-match line", self.pm_line(6), (0, "needed", None, None))):
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5), line], served)
                code, out = run(*STATUS)
                self.assertEqual((code, out["verdict"], out["comment_id"], out["kept_from"]), expected)

    def test_a_picture_match_line_with_no_or_another_digest_carries_nothing(self):
        for change in ({"pictures": None}, {"pictures": "0" * 64}):
            with self.subTest(change=change):
                self.world = ForgeWorld(self)
                self.seed([self.pics(5), self.pm_line(6, **change)], self.files((TESTF,), (TESTF, PAGE)))
                code, out = run(*STATUS)
                self.assertEqual((code, out["verdict"], out["kept_from"]), (0, "needed", None))

    def test_carry_fields_of_the_picture_match_rule_name_the_digest_and_the_rule(self):
        fields = lm.carry_fields(7, 12, A, HEAD, self.DIG, lm.PICTURE_MATCH_RULE)
        self.assertEqual(fields, self.PM_FIELDS)
        self.assertEqual(list(fields), list(self.PM_FIELDS))
        lines = lm.carry_body(7, 12, A, HEAD, self.DIG, rule=lm.PICTURE_MATCH_RULE).splitlines()
        self.assertEqual(lines[0], f"<!-- agent:look-carry v1 issue=7 pr=12 from={A} to={HEAD} "
                                   f"pictures={self.DIG} rule=picture-match -->")
        self.assertIn("picture-match", lines[1])
        with self.assertRaises(ValueError):
            lm.carry_fields(7, 12, A, HEAD, None, lm.PICTURE_MATCH_RULE)

    def test_a_line_naming_own_files_and_pictures_carries_nothing(self):
        self.seed([self.pics(5), self.own_files_comment(6, pictures=self.DIG)], self.files((TESTF,), (TESTF, PAGE)))
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"]), (0, "needed"))

    def test_plain_carry_does_not_short_circuit_on_an_own_files_line(self):
        self.seed([self.pics(5), self.own_files_comment(70)])
        code, out = run(*self.carry_args())
        self.assertEqual((code, out["verdict"], out["rule"], out["comment_id"]), (0, "carried", "pictures", 100))
        self.assertEqual(len(self.posted()), 1)

    def test_carry_usage_errors_come_before_any_gh_call(self):
        full = self.carry_args()
        cases = {
            "unreadable after": ["carry", *POST, "--from", A, "--before", str(self.before),
                                 "--after", str(self.tmp / "none.png")],
            "missing file": ["carry", *POST, "--from", A, "--picture", str(self.tmp / "none.png")],
            "head not hex": ["carry", *POST[:-1], "xyz", "--from", A, "--picture", str(self.before)],
            "no from": ["carry", *POST, "--picture", str(self.before)],
            "from is head": ["carry", *POST, "--from", HEAD, "--picture", str(self.before)],
        }
        self.assertEqual(full[0], "carry")
        for name, argv in cases.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                code, out = run(*argv)
                self.assertEqual((code, out["verdict"], out["error"]), (2, "error", "usage"))
                self.assertEqual(self.world.argvs("gh"), [])


class StatusMergedTest(unittest.TestCase):
    BRANCH_ARGV = ["api", f"repos/{SLUG}/branches/main"]
    COMMIT_ARGV = ["api", f"repos/{SLUG}/commits/{MC}"]
    PULL = {"number": 12, "merged": True, "head": {"sha": HEAD}, "base": {"ref": "main"}, "merge_commit_sha": MC}

    def setUp(self):
        self.world = ForgeWorld(self)

    def seed(self, pull=None):
        self.world.comment_store(SLUG, ISSUE, [comment(5, lm.approval_body(7, 12, A, "approved", "m1"))])
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": BODY})
        self.world.respond_json("gh", PULL_ARGV, self.PULL if pull is None else pull)
        self.world.respond_json("gh", self.COMMIT_ARGV, {"sha": MC, "parents": [{"sha": BT}, {"sha": HEAD}]})
        self.world.respond_json("gh", self.BRANCH_ARGV, {"name": "main", "commit": {"sha": B}})
        for path in (f"contents/.github/look-files.json?ref={B}", f"compare/{B}...{A}", f"compare/{B}...{HEAD}"):
            self.world.not_found("gh", ["api", f"repos/{SLUG}/{path}"])
        serve(self.world, SLUG, reads(BT))

    def test_status_of_a_merged_head_settles_a_kept_approval_at_the_merge_commits_first_parent(self):
        self.seed()
        code, out = run(*STATUS)
        self.assertEqual((code, out["verdict"], out["answer"], out["comment_id"], out["kept_from"]),
                         (0, "approved", "approved", 5, A))
        self.assertNotIn(self.BRANCH_ARGV, self.world.argvs("gh"))

    def test_status_of_a_merged_head_with_an_unreadable_merge_commit_is_an_error(self):
        with self.subTest("no merge commit sha"):
            self.seed({k: v for k, v in self.PULL.items() if k != "merge_commit_sha"})
            code, out = run(*STATUS)
            self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))
            self.assertNotIn("kept_from", out)
        with self.subTest("merge commit not found"):
            self.world = ForgeWorld(self)
            self.seed()
            self.world.not_found("gh", self.COMMIT_ARGV)
            code, out = run(*STATUS)
            self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "payload_invalid"))
            self.assertNotIn("kept_from", out)

    def test_an_indirect_merge_is_settled_at_the_landing_commit_the_caller_resolved(self):
        """#1356 I3: a null merge_commit_sha alone is an error; the resolved landing commit stands in for it."""
        indirect = {k: v for k, v in self.PULL.items() if k != "merge_commit_sha"}
        self.seed(dict(indirect, merge_commit_sha=None))
        code, out = run(*STATUS, "--merge-commit", MC)
        self.assertEqual((code, out["verdict"], out["kept_from"]), (0, "approved", A))
        self.assertIn(self.COMMIT_ARGV, self.world.argvs("gh"))


class TickCarryTest(unittest.TestCase):
    TICK = ["tick", *POST]
    PULL = {"number": 12, "merged": True, "head": {"sha": HEAD}, "base": {"ref": "main"}, "merge_commit_sha": MC}
    COMMIT = {"sha": MC, "parents": [{"sha": BT}, {"sha": HEAD}]}
    PATCH = TickTest.PATCH

    def setUp(self):
        self.world = ForgeWorld(self)

    def seed(self, served=None, pull=None, comments=None):
        self.world.comment_store(SLUG, ISSUE, [comment(5, lm.approval_body(7, 12, A, "approved", "m5"))]
                                 if comments is None else comments)
        self.world.respond_json("gh", ISSUE_ARGV, {"number": 7, "body": TickTest.TICK_BODY})
        self.world.respond_json("gh", PULL_ARGV, self.PULL if pull is None else pull)
        self.world.respond_json("gh", self.PATCH, {"number": 7})
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{MC}"], self.COMMIT)
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/contents/.github/look-files.json?ref=main"], SHRUNK)
        serve(self.world, SLUG, reads(BT) if served is None else served)

    def patches(self):
        return [argv for argv in self.world.argvs("gh") if argv[:3] == ["api", "-X", "PATCH"]]

    def test_tick_ticks_under_a_kept_approval(self):
        self.seed()
        code, out = run(*self.TICK)
        self.assertEqual((code, out["verdict"], out["ticked"], out["kept_from"]), (0, "ticked", 1, A))
        self.assertEqual(len(self.patches()), 1)

    def test_tick_accepts_an_own_files_carry_line(self):
        pictured = comment(5, lm.approval_body(7, 12, A, "approved", "m5", pictures=CarryVerbTest.DIG))
        line = comment(6, lm.carry_body(7, 12, A, HEAD, None, rule=lm.OWN_FILES_RULE))
        served = {f"compare/{BT}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
                  f"compare/{A}...{HEAD}": cmp(["docs/x.md"]),
                  f"compare/{BT}...{HEAD}": cmp(commits=[(A, [FORK]), (HEAD, [A, "7" * 40])])}
        self.seed(served, comments=[pictured, line])
        code, out = run(*self.TICK)
        self.assertEqual((code, out["verdict"], out["ticked"], out["kept_from"]), (0, "ticked", 1, A))
        self.assertEqual(len(self.patches()), 1)

    def test_tick_accepts_a_picture_match_carry_line_across_a_touched_own_file(self):
        pictured = comment(5, lm.approval_body(7, 12, A, "approved", "m5", pictures=CarryVerbTest.DIG))
        line = comment(6, forge_markers.render(lm.CARRY_KIND, CarryVerbTest.PM_FIELDS, "x"))
        served = {f"compare/{BT}...{A}": cmp([PAGE], commits=[(A, [FORK])]),
                  f"compare/{A}...{HEAD}": cmp([PAGE]),
                  f"compare/{BT}...{HEAD}": cmp([PAGE], commits=[(A, [FORK]), (HEAD, [A, "7" * 40])])}
        self.seed(served, comments=[pictured, line])
        code, out = run(*self.TICK)
        self.assertEqual((code, out["verdict"], out["ticked"], out["kept_from"]), (0, "ticked", 1, A))
        self.assertEqual(len(self.patches()), 1)

    def test_tick_of_an_indirect_merge_ticks_at_the_landing_commit_the_caller_resolved(self):
        """#1356 I3: the same resolved landing commit serves `tick`; without it the null merge_commit_sha is an error."""
        self.seed(pull=dict(self.PULL, merge_commit_sha=None))
        code, out = run(*self.TICK)
        self.assertEqual((code, out["verdict"]), (1, "error"))
        self.assertEqual(self.patches(), [])
        code, out = run(*self.TICK, "--merge-commit", MC)
        self.assertEqual((code, out["verdict"], out["ticked"], out["kept_from"]), (0, "ticked", 1, A))
        self.assertEqual(len(self.patches()), 1)

    def test_tick_reads_the_set_at_the_merge_base(self):
        self.seed(reads(BT, ah_files=(PAGE,)))
        code, out = run(*self.TICK)
        self.assertEqual((code, out["verdict"]), (1, "needed"))
        self.assertEqual(self.patches(), [])
        for argv in self.world.argvs("gh"):
            self.assertFalse(argv[-1].endswith("?ref=main"), argv)

    def test_tick_reports_an_unreadable_carry_as_an_error(self):
        cases = {
            "http 500": lambda: self.world.respond(
                "gh", ["api", f"repos/{SLUG}/compare/{BT}...{HEAD}"], exit=1,
                stderr="gh: Internal Server Error (HTTP 500)"),
            "empty compare": lambda: self.world.respond_json(
                "gh", ["api", f"repos/{SLUG}/compare/{BT}...{HEAD}"], {}),
            "no merge commit sha": lambda: self.world.respond_json(
                "gh", PULL_ARGV, {k: v for k, v in self.PULL.items() if k != "merge_commit_sha"}),
            "merge commit not found": lambda: self.world.not_found("gh", ["api", f"repos/{SLUG}/commits/{MC}"]),
        }
        for name, break_it in cases.items():
            with self.subTest(name):
                self.world = ForgeWorld(self)
                self.seed()
                break_it()
                code, out = run(*self.TICK)
                self.assertEqual((code, out["verdict"]), (1, "error"))
                if name != "http 500":
                    self.assertEqual(out["error"], "payload_invalid")
                self.assertEqual(self.patches(), [])


class JudgeTest(unittest.TestCase):
    def judge(self, stdin):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")}
        done = subprocess.run([sys.executable, "-m", "agent_tools.delivery.look_approval", "judge"],
                              input=stdin, env=env, capture_output=True, text=True)
        self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout + done.stderr)
        return done.returncode, json.loads(done.stdout)

    def payload(self, comments=(), pr=12):
        return json.dumps({"pr": pr, "head": HEAD, "issues": [
            {"number": 1200, "body": BODY, "comments": list(comments)}]})

    def test_judge_answers_from_stdin(self):
        approval = comment(5, lm.approval_body(1200, 12, HEAD, "approved", "m1"))
        code, out = self.judge(self.payload())
        self.assertEqual((code, out), (1, {"command": "look-approval", "action": "judge",
                                           "verdict": "refuse", "issue": 1200, "covers": [WHAT]}))
        code, out = self.judge(self.payload([approval]))
        self.assertEqual((code, out), (0, {"command": "look-approval", "action": "judge", "verdict": "admit",
                                           "marked": [1200]}))
        unmarked = json.dumps({"pr": 12, "head": HEAD, "issues": [
            {"number": 7, "body": "plain", "comments": []}]})
        code, out = self.judge(unmarked)
        self.assertEqual((code, out), (0, {"command": "look-approval", "action": "judge",
                                           "verdict": "admit", "marked": []}))
        code, out = self.judge("{")
        self.assertEqual((code, out["error"]), (2, "usage"))
        code, out = self.judge(self.payload(pr=True))
        self.assertEqual((code, out["error"]), (2, "usage"))
        code, out = self.judge(self.payload([{**approval, "id": "x"}]))
        self.assertEqual((code, out["verdict"], out["error"]), (2, "error", "payload_invalid"))


if __name__ == "__main__":
    unittest.main()
