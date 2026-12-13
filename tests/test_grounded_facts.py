"""The `grounded-facts` command (issue 2524): whether the facts of a `no-longer-applies` answer name a real commit or file.

The command reads git in a worktree and prints its verdict; the delivery engine only asks it through its command table
(`engine_commands.run`), passing the facts on standard input, so the engine package holds no git reading of its own.

Run: just agent-workflow-tests
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_commands, size_caps

from .never_rise_world import commit_all, fixture_env, git, mark_base, repo, write

TIER = "integration"  # every case builds a git repository and runs the command as a child process

DELIVERY = Path(__file__).resolve().parents[1] / "python/agent_tools/delivery"


def ask(facts: str, worktree: Path, branch: str = "main") -> tuple[int, dict]:
    """The command as the engine runs it: the facts as model text on standard input."""
    table = engine_commands.CommandTable(engine_commands.PLATFORM_MODULES, {}, str(worktree))
    invocation = table.invocation("grounded-facts", None, (("grounded.worktree", str(worktree)), ("grounded.branch", branch),
                                                           ("grounded.facts", facts)), frozenset({"grounded.facts"}))
    done = subprocess.run(invocation.argv, input=invocation.stdin, capture_output=True, timeout=60, env=fixture_env())
    return done.returncode, json.loads(done.stdout or "{}")


class GroundedFactsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = repo(tmp.name)
        write(self.root, "src/greet.py", "print('hello')\n")
        write(self.root, "justfile", "default:\n")
        commit_all(self.root)
        self.landed = mark_base(self.root)

    def test_a_commit_of_the_branch_or_a_file_at_its_tip_is_grounded(self):
        for label, facts in (("a short commit", f"already landed by commit {self.landed[:10]}."),
                             ("a full commit", f"landed in ({self.landed})"),
                             ("a file with a line", "`src/greet.py:3` already returns it."),
                             ("a file with no slash or extension", "the justfile already has it")):
            with self.subTest(label):
                self.assertEqual(ask(facts, self.root), (0, {"verdict": "grounded"}))

    def test_facts_naming_nothing_real_are_ungrounded(self):
        write(self.root, "src/later.py", "x = 1\n")
        commit_all(self.root)  # a commit and a file that origin/main does not hold
        later = git(self.root, "rev-parse", "HEAD").strip()
        for label, facts in (("a made-up commit and a missing path", "src/missing/nothing.py; commit deadbee1234 did it."),
                             ("a commit that is not on the branch", f"landed by {later[:10]}"),
                             ("a file that is not at its tip", "src/later.py has it"),
                             ("no commit or path at all", "it was fixed a while ago"),
                             ("a path out of the tree", "../outside.py and ../../etc/passwd"),
                             ("a directory is no file", "see src and src/ and `src/.`")):
            with self.subTest(label):
                self.assertEqual(ask(facts, self.root), (1, {"verdict": "ungrounded"}))

    def test_a_branch_with_no_origin_ref_names_nothing_and_a_dash_branch_is_no_branch(self):
        self.assertEqual(ask(f"commit {self.landed}", self.root, "no-such-branch"), (1, {"verdict": "ungrounded"}))
        self.assertEqual(ask(f"commit {self.landed}", self.root, "-x"), (2, {}))  # a word argparse reads as a flag: a usage error

    def test_a_missing_option_is_a_usage_error(self):
        done = subprocess.run([sys.executable, "-m", "agent_tools.delivery.grounded_facts"], capture_output=True, text=True,
                              timeout=60, env=fixture_env())
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertTrue(done.stderr.strip())


class EngineHoldsNoGitReadingTest(unittest.TestCase):
    def test_the_counted_engine_package_holds_neither_the_old_module_nor_the_command(self):
        counted = {path.name for path in size_caps.engine_modules(DELIVERY)}
        self.assertTrue((DELIVERY / "grounded_facts.py").is_file())  # the command is a module of the package, run by name as a child
        self.assertFalse(counted & {"obsolete_facts.py", "grounded_facts.py"}, counted)
        self.assertFalse((DELIVERY / "obsolete_facts.py").exists())
