"""Contract tests for `trial-faults` (#2485): the faults file `trial-report` reads, produced from the forge.

The stand-in world is two merged issues of one project: 10, merged 9 December 09:00 (in the trial window), and 20, merged 5
December 09:00 (in the 1 to 8 December window). The suite's fake `gh` (`tests/forge_world.py`) answers the canned reads. Every
expected value is worked out by hand from the dates below: a fault counts from the merge to 7 days after it, 8 days does not.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import trial_faults, trial_report
from tests.forge_world import ForgeWorld

TIER = "fast"  # the fake `gh` is a script of the suite's world; no repository is built

SLUG = "example/engine"
OWNER, NAME = SLUG.split("/")
MERGE_10, MERGE_20 = "2026-12-09T10:00:00Z", "2026-12-05T09:00:00Z"
SHAS = {name: f"{index:x}" * 40 for index, name in enumerate(("c10a", "c10b", "m10", "c20a", "m20", "m99"), 1)}


def sha(name: str) -> str:
    return SHAS[name]


def pull(number: int, closes: list[int], merge: str, commits: list[str]) -> dict:
    return {"number": number, "mergeCommit": {"oid": sha(merge)},
            "commits": {"nodes": [{"commit": {"oid": sha(name)}} for name in commits]},
            "closingIssuesReferences": {"nodes": [{"number": each} for each in closes]}}


PULLS = [
    {"data": {"repository": {"pullRequests": {"nodes": [pull(100, [10], "m10", ["c10a", "c10b"]),
                                                          pull(200, [20], "m20", ["c20a"])]}}}},
    {"data": {"repository": {"pullRequests": {"nodes": [pull(300, [99], "m99", [])]}}}},
]


def commit(sha_: str, message: str, at: str) -> dict:
    return {"sha": sha_, "commit": {"message": message, "committer": {"date": at}}}


def issue(number: int, body: str, at: str, **more) -> dict:
    return {"number": number, "body": body, "created_at": at, **more}


COMMITS_10 = [
    commit("a1" * 20, f"Revert a change\n\nThis reverts commit {sha('m10')}.\n", "2026-12-10T08:00:00Z"),
    commit("a2" * 20, f"Revert \"Add it (#100)\"\n\nReverts {SLUG}#100\n", "2026-12-12T09:00:00Z"),
    commit("a3" * 20, f"Revert another\n\nThis reverts commit {sha('m99')}.\n", "2026-12-11T09:00:00Z"),
    commit("a4" * 20, f"Revert late\n\nThis reverts commit {sha('c10a')}.\n", "2026-12-17T10:00:00Z"),  # 8 days after
    commit("a5" * 20, f"Revert a branch commit\n\nThis reverts commit {sha('c10b')[:12]}.\n", "2026-12-16T10:00:00Z"),  # 7 days: counts
    commit("a6" * 20, f"Mention only\n\nSee {SLUG}#1000 and #100 but reverts nothing", "2026-12-10T12:00:00Z"),
]
ISSUES_10 = [
    issue(11, "Broke it.\n\nFault origin: #10\n", "2026-12-12T10:00:00Z"),  # 3 days: follow-up
    issue(12, "Blocked by #10\n", "2026-12-10T10:00:00Z"),  # mention only, linked by the lead
    issue(13, "See #10 for context\n", "2026-12-11T10:00:00Z"),  # mention only, no link
    issue(14, "Fault origin: #10\n", "2026-12-17T10:00:00Z"),  # 8 days after: none
    issue(15, "Fault origin: #10\n", "2026-12-10T10:00:00Z", pull_request={"url": "x"}),  # a pull request, no issue
    issue(16, "Looks like\nfault ORIGIN:   #10\n", "2026-12-10T11:00:00Z"),  # case-insensitive: follow-up
    issue(17, "Fault origin: #20\n", "2026-12-10T12:00:00Z"),  # another change's origin
    issue(18, "Fault origin: #100\nsee #1000\n", "2026-12-10T13:00:00Z"),  # #100 and #1000 are not #10
    issue(10, "the issue itself, mentioning #10", "2026-12-01T00:00:00Z"),
]
COMMITS_20 = [commit("b1" * 20, f"Revert\n\nThis reverts commit {sha('c20a')}.\n", "2026-12-06T09:00:00Z")]
ISSUES_20 = [issue(17, "Fault origin: #20\n", "2026-12-10T12:00:00Z"),
             issue(11, "Fault origin: #10\n", "2026-12-12T10:00:00Z")]  # after issue 20's window


def step(name: str) -> dict:
    return {"step": name, "visit": 1, "outcome": "ok", "wall_seconds": 1.0, "waits": [], "tokens": None, "spend_usd": 1.0,
            "account": None, "role": None, "turns": 1, "startup_seconds": None, "procedure": "direct", "bounds": None}


def history_line(issue_: int, ended: str, on: bool) -> dict:
    return {"format": 1, "run": f"{issue_}-root", "project": SLUG, "issue": issue_, "end": "done", "need": None,
            "ended": ended, "steps": [step("implement")], "trials": {"one-builder": False, "one-review": on}}


class FaultsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.history = self.dir / "history.jsonl"
        self.history.write_text("".join(json.dumps(each) + "\n" for each in (
            history_line(10, MERGE_10, True), history_line(20, MERGE_20, False))), encoding="utf-8")
        self.world = ForgeWorld(self)
        self.world.respond_json("gh", ["api", "graphql", "--paginate", "--slurp", "-f", f"query={trial_faults.PULLS_QUERY}",
                                       "-f", f"owner={OWNER}", "-f", f"name={NAME}"], PULLS)
        for merged, until, commits, issues in ((MERGE_10, "2026-12-16T10:00:00Z", COMMITS_10, ISSUES_10),
                                               (MERGE_20, "2026-12-12T09:00:00Z", COMMITS_20, ISSUES_20)):
            self.world.respond_json("gh", ["api", "--paginate", "--slurp",
                                           f"repos/{SLUG}/commits?since={merged}&until={until}&per_page=100"], [commits])
            self.world.respond_json("gh", ["api", "--paginate", "--slurp",
                                           f"repos/{SLUG}/issues?state=all&since={merged}&per_page=100"], [issues])
        self.links = self.dir / "links.jsonl"
        self.links.write_text(json.dumps({"issue": 12, "origin": 10}) + "\n\n", encoding="utf-8")

    def run_command(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = trial_faults.main(["--history", str(self.history), "--project", SLUG, "--repo", SLUG, *extra])
        return code, out.getvalue(), err.getvalue()

    def test_reverts_and_follow_ups_within_seven_days_of_a_merge_are_listed_and_mentions_without_an_origin_are_left_for_the_lead(self):
        code, out, err = self.run_command("--links", str(self.links))

        self.assertEqual((code, err), (0, ""))
        faults = [json.loads(each) for each in out.splitlines()]
        self.assertEqual(faults, [  # by issue, then instant
            {"issue": 10, "kind": "revert", "at": "2026-12-10T08:00:00Z"},      # names the merge commit
            {"issue": 10, "kind": "follow-up", "at": "2026-12-10T10:00:00Z"},   # #12, linked by the lead
            {"issue": 10, "kind": "follow-up", "at": "2026-12-10T11:00:00Z"},   # #16, `fault ORIGIN:   #10`
            {"issue": 10, "kind": "revert", "at": "2026-12-12T09:00:00Z"},      # `Reverts example/engine#100`
            {"issue": 10, "kind": "follow-up", "at": "2026-12-12T10:00:00Z"},   # #11, 3 days after
            {"issue": 10, "kind": "revert", "at": "2026-12-16T10:00:00Z"},      # a branch commit, 7 days after
            {"issue": 20, "kind": "revert", "at": "2026-12-06T09:00:00Z"},
            {"issue": 20, "kind": "follow-up", "at": "2026-12-10T12:00:00Z"},   # #17
        ])

        # no link: the mention-only #12 is not a follow-up
        code, unlinked, _ = self.run_command()
        self.assertEqual((code, len(unlinked.splitlines())), (0, 7))

        code, mentions, err = self.run_command("--mentions", "--links", str(self.links))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([json.loads(each) for each in mentions.splitlines()],
                         [{"issue": 13, "mention": 10, "at": "2026-12-11T10:00:00Z"}])
        code, mentions, _ = self.run_command("--mentions")
        self.assertEqual([(each["issue"], each["mention"]) for each in map(json.loads, mentions.splitlines())],
                         [(12, 10), (13, 10)])

        # the report counts each arm's own faults
        file = self.dir / "faults.jsonl"
        file.write_text(out, encoding="utf-8")
        report, shown = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(report), contextlib.redirect_stderr(shown):
            code = trial_report.main(["--history", str(self.history), "--project", SLUG, "--faults", str(file),
                                      "--arm", "trial=on:one-review", "--arm", "date=2026-12-01..2026-12-08"])
        self.assertEqual((code, shown.getvalue()), (0, ""))
        trial, date = json.loads(report.getvalue())["arms"]
        self.assertEqual((trial["issues"], trial["after_merge_faults"]), (1, 6))
        self.assertEqual((date["issues"], date["after_merge_faults"]), (1, 2))

    def test_a_malformed_links_line_or_an_unreadable_forge_exits_2_with_one_stderr_line(self):
        for text in ("not json\n", json.dumps({"issue": 12}) + "\n", json.dumps({"issue": "12", "origin": 10}) + "\n",
                     json.dumps({"issue": 12, "origin": 10, "x": 1}) + "\n"):
            with self.subTest(text):
                self.links.write_text(text, encoding="utf-8")
                code, out, err = self.run_command("--links", str(self.links))
                self.assertEqual((code, out, len(err.splitlines())), (2, "", 1))
                self.assertIn("--links", err)

        self.world.reset()
        code, out, err = self.run_command()
        self.assertEqual((code, out, len(err.splitlines())), (2, "", 1))


if __name__ == "__main__":
    unittest.main()
