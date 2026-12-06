"""Contract tests for the re-review brief judge (`agent_tools.delivery.rereview_brief`) and its subcommand.

The judge reads a real git project with a bare origin; the subcommand runs as a child process
(`python -m agent_tools.delivery.issue_setup rereview-brief`).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.rereview_brief import (END, NOTES, PLACEHOLDER_TEXT, START, is_placeholder, judge)

from .guard_policy_world import GuardPolicyWorld, install_platform_manifest_in_environ

TIER = "integration"

setUpModule = install_platform_manifest_in_environ

BRANCH = "issue-9-x"
NOTES_TEXT = "Fixed farewell('') with a regression test."
UNFILLABLE = "The re-review brief cannot be filled: "


class BriefWorld(unittest.TestCase):
    def setUp(self):
        self.world = GuardPolicyWorld(self)
        self.root = self.world.project("example/brief", "example/brief", register=False)
        self.world.git(self.root, "switch", "-c", BRANCH)
        self.reviewed = self.commit("a.txt")
        self.world.git(self.root, "push", "--quiet", "origin", BRANCH)
        self.counter = 0

    def commit(self, name: str) -> str:
        (self.root / name).write_text(f"{name}\n", encoding="utf-8")
        self.world.git(self.root, "add", name)
        self.world.git(self.root, "commit", "--quiet", "-m", f"add {name}")
        return self.world.git(self.root, "rev-parse", "HEAD").strip()

    def judge(self, start, end, notes=NOTES_TEXT) -> dict:
        return judge(str(self.root), BRANCH, start, end, notes)


class JudgeTest(BriefWorld):
    def test_a_fix_of_two_commits_is_filled_with_the_range_from_the_reviewed_head(self):
        first = self.commit("b.txt")
        second = self.commit("c.txt")

        result = self.judge(self.reviewed, second)

        self.assertEqual(result, {"verdict": "filled", "diff": f"git diff {self.reviewed}..{second}",
                                  "start_head": self.reviewed, "commit": second, "detail": result["detail"]})
        self.assertEqual(self.world.git(self.root, "rev-list", "--reverse", f"{self.reviewed}..{second}").split(),
                         [first, second])

    def test_an_end_or_start_that_names_no_commit_is_unfillable_and_named(self):
        self.commit("b.txt")
        second = self.commit("c.txt")
        invented = second[:9] + "d3e8e2a2d6e5f8c3a1b4c0f5e7a9d21"
        rows = [(self.reviewed, invented, END, invented), (self.reviewed, second[:9], END, second[:9]),
                (self.reviewed, "0" * 40, END, "0" * 40), ("f" * 40, second, START, "f" * 40)]
        for start, end, finding, shown in rows:
            with self.subTest(start=start, end=end):
                result = self.judge(start, end)

                self.assertEqual(result["verdict"], "unfillable")
                self.assertEqual(result["named"], [{"finding": finding,
                                                    "restates": f"a revision that names no commit ({shown[:80]})"}])
                self.assertNotIn("diff", result)

    def test_a_start_that_is_not_the_head_the_fix_began_from_is_unfillable(self):
        c1 = self.commit("b.txt")
        self.world.git(self.root, "push", "--quiet", "origin", BRANCH)
        c2 = self.commit("c.txt")

        result = self.judge(self.reviewed, c2)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": START, "restates":
                                            f"a commit the fix did not begin from ({self.reviewed}; origin/{BRANCH} is at {c1})"}])

    def test_an_end_that_is_not_the_branch_live_head_is_unfillable_even_when_start_equals_end(self):
        c1 = self.commit("b.txt")
        c2 = self.commit("c.txt")
        for start, end, live in ((self.reviewed, c1, c2), (self.reviewed, self.reviewed, c2)):
            with self.subTest(end=end):
                result = self.judge(start, end)

                self.assertEqual(result["verdict"], "unfillable")
                self.assertEqual(result["named"], [{"finding": END, "restates":
                                                    f"a commit that is not the branch's live head ({end}; {BRANCH} is at {live})"}])

    def test_blank_or_placeholder_notes_are_unfillable_but_prose_that_mentions_the_word_is_not(self):
        second = self.commit("b.txt")
        for notes in ("", "  \n", "PLACEHOLDER", "TBD", "<notes>", "{{lite-fix.notes}}", None):
            with self.subTest(notes=notes):
                result = self.judge(self.reviewed, second, notes)

                self.assertTrue(is_placeholder(notes))
                self.assertEqual(result["verdict"], "unfillable")
                self.assertEqual(result["named"], [{"finding": NOTES, "restates": PLACEHOLDER_TEXT}])
        for notes in ("The brief's notes were a PLACEHOLDER last round; nothing changed.", "n"):
            with self.subTest(notes=notes):
                self.assertFalse(is_placeholder(notes))
                self.assertEqual(self.judge(self.reviewed, second, notes)["verdict"], "filled")

    def test_every_missing_part_of_the_2288_brief_is_named_in_one_result(self):
        second = self.commit("b.txt")

        result = self.judge(self.reviewed, second[:9] + "d3e8e2a2d6e5f8c3a1b4c0f5e7a9d21", "PLACEHOLDER")

        self.assertEqual([entry["finding"] for entry in result["named"]], [END, NOTES])
        self.assertTrue(result["detail"].startswith(UNFILLABLE))

    def test_a_fix_that_committed_nothing_on_the_live_head_is_empty_and_names_that_one_commit(self):
        result = self.judge(self.reviewed, self.reviewed)

        self.assertEqual(result["verdict"], "empty")
        self.assertEqual(result["diff"], f"no diff: the fix committed nothing, and its start head and its commit are "
                                         f"both {self.reviewed}, the branch's live head")
        self.assertEqual((result["start_head"], result["commit"]), (self.reviewed, self.reviewed))


class SubcommandTest(BriefWorld):
    def run_it(self, *args: str, stdin: str | None = None):
        done = subprocess.run([sys.executable, "-m", "agent_tools.delivery.issue_setup", "rereview-brief", *args],
                              capture_output=True, text=True, timeout=120, env=self.world.env,
                              cwd=self.world.home, input=stdin)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 1, (done.stdout, done.stderr))
        return done.returncode, json.loads(lines[0])

    def pairs(self, path, second) -> list[list[str]]:
        return [["--worktree-path", str(path)], ["--branch", BRANCH], ["--start-head", self.reviewed],
                ["--commit", second], ["--notes", NOTES_TEXT]]

    def argv(self, path, second) -> list[str]:
        return [word for pair in self.pairs(path, second) for word in pair]

    def test_the_subcommand_prints_the_verdict_and_reports_an_unreadable_worktree_as_an_error(self):
        second = self.commit("b.txt")

        code, printed = self.run_it(*self.argv(self.root, second))
        self.assertEqual((code, printed["verdict"]), (0, "filled"))

        code, through_stdin = self.run_it("--stdin-args", stdin=json.dumps(self.pairs(self.root, second)))
        self.assertEqual((code, through_stdin), (0, printed))

        with tempfile.TemporaryDirectory() as empty:
            code, failed = self.run_it(*self.argv(Path(empty).resolve(), second))
        self.assertEqual(code, 1)
        self.assertEqual({key: failed[key] for key in ("verdict", "error", "transient")},
                         {"verdict": "error", "error": "git_failed", "transient": False})


if __name__ == "__main__":
    unittest.main()
