"""verified-tree run: a command that passed at a tree is not run again at that tree (issue 1815).

Each test drives `python -m agent_tools.verification.verified_tree run` in a throwaway git
repository, in a project with no `verification_before_pull_request` binding, through the
fixture `tests.test_verified_tree.RunTest` builds.
Run: just agent-workflow-tests
"""
import json
from pathlib import Path
import unittest

from tests import test_verified_tree as base

TIER = "integration"


class SameTreeSkipTest(base.RunTest):
    def ledger_path(self):
        git_dir = self.git("rev-parse", "--absolute-git-dir", cwd=self.worktree)
        return Path(git_dir) / "verified-tree-passes.json"

    def tamper(self, **changes):
        """Rewrite every stored pass with `changes` replaced, as another command or contract would leave it."""
        document = json.loads(self.ledger_path().read_text())
        for entry in document["passes"]:
            entry.update(changes)
        self.ledger_path().write_text(json.dumps(document))

    def passed_once(self, **declare):
        self.declare({"lint": "", "test": ""}, **declare)
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["pass", "pass"])
        return first

    def test_a_second_run_at_the_same_tree_runs_nothing_and_names_the_earlier_run(self):
        first = self.passed_once()
        logged = self.logged()
        second = self.answer(self.run_verified())
        self.assertEqual(second["verdict"], "passed")
        self.assertEqual([(r["id"], r["status"]) for r in second["results"]],
                         [("lint", "skipped"), ("test", "skipped")])
        for result in second["results"]:
            self.assertIn(first["head"], result["reason"])
            self.assertEqual(result["summary"], result["reason"])
        self.assertEqual(self.logged(), logged)
        record = json.loads(base.verified_tree.record_path(self.worktree).read_text())
        self.assertEqual((record["tree"], record["verification"]), (first["tree"], ["lint", "test"]))

    def test_a_new_commit_with_the_same_tree_is_skipped_and_names_the_head_that_passed(self):
        first = self.passed_once()
        self.git("commit", "-q", "--allow-empty", "-m", "same tree", cwd=self.worktree)
        second = self.answer(self.run_verified())
        self.assertNotEqual(second["head"], first["head"])
        self.assertEqual(second["tree"], first["tree"])
        self.assertEqual([r["status"] for r in second["results"]], ["skipped", "skipped"])
        self.assertIn(first["head"], second["results"][0]["reason"])
        self.assertEqual(len(self.logged()), 2)

    def test_a_different_tree_runs_every_command(self):
        first = self.passed_once()
        (self.worktree / "more.txt").write_text("more\n")
        self.git("add", "-A", cwd=self.worktree)
        self.git("commit", "-q", "-m", "another tree", cwd=self.worktree)
        second = self.answer(self.run_verified())
        self.assertNotEqual(second["tree"], first["tree"])
        self.assertEqual([r["status"] for r in second["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), 4)

    def test_a_different_command_runs_again_at_the_same_tree(self):
        self.passed_once()
        self.tamper(command={"argv": ["python3", "-c", "pass"], "cwd": "."})
        second = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in second["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), 4)

    def test_a_different_contract_runs_again_at_the_same_tree(self):
        self.passed_once()
        self.tamper(contract="0" * 64)
        second = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in second["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), 4)

    def test_a_missing_integration_ref_runs_a_changed_tree_instead_of_erroring(self):
        self.passed_once(before=["lint", "test"])
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        (self.worktree / "more.txt").write_text("more\n")
        self.git("add", "-A", cwd=self.worktree)
        self.git("commit", "-q", "-m", "another tree", cwd=self.worktree)
        answer = self.answer(self.run_verified())
        self.assertEqual(answer["verdict"], "passed")
        self.assertNotIn("synced_since", answer)
        self.assertEqual(len(self.logged()), 4)

    def test_only_the_command_that_passed_is_skipped_when_another_failed(self):
        self.declare({"lint": "sys.exit(3)", "test": ""})
        self.assertEqual(self.answer(self.run_verified())["verdict"], "failed")
        where = str(self.worktree.resolve())
        before = self.logged()
        second = self.answer(self.run_verified())
        lint, test = second["results"]
        self.assertEqual((lint["status"], test["status"]), ("fail", "skipped"))
        self.assertEqual(self.logged()[len(before):], [f"{where} lint", f"{where} lint"])


if __name__ == "__main__":
    unittest.main()
