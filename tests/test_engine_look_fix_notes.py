"""In-process step test of the look's `owner-fixed` through the real lifecycle guard (issue 2165).

The look's `owner-fix` agent writes notes that may hold a backticked git word, a dollar sign and a double quote. The
step `owner-fixed` runs `landing fixed` with them; they ride standard input, so the guard never reads them.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_commands, engine_core
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable, command_text, run
from agent_tools.delivery.engine_guard import Hook
from tests.engine_guards import real_guard
from tests.guard_policy_world import REAL_GIT

TIER = "integration"

LOOK = Path(engine_commands.__file__).parent / "procedures" / "look.json"

NOTES = "ran `git push origin main` with $HOME and a \"quoted\" word"   # a backticked git word, a `$` and a `"`


def git(worktree: Path, *words: str) -> str:
    return subprocess.run(
        [REAL_GIT, "-C", str(worktree), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *words], check=True, capture_output=True, text=True).stdout.strip()


class OwnerFixedNotesTest(unittest.TestCase):
    def test_owner_fixed_with_a_backtick_a_dollar_and_a_quote_in_its_notes_is_committed_through_the_real_guard(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            worktree = tmp / "worktree"
            worktree.mkdir()
            git(worktree, "init", "-q")
            git(worktree, "commit", "-q", "--allow-empty", "-m", "looked head")
            head = git(worktree, "rev-parse", "HEAD")
            git(worktree, "commit", "-q", "--allow-empty", "-m", "the fix")
            commit = git(worktree, "rev-parse", "HEAD")

            procedure = json.loads(LOOK.read_text(encoding="utf-8"))
            steps = {step["id"]: step for step in procedure["steps"]}
            step = steps["owner-fixed"]
            model = engine_core.model_paths(step, steps)
            self.assertIn("owner-fix.notes", model)
            values = {"owner-fix.status": "done", "owner-fix.start_head": head, "owner-fix.commit": commit,
                      "owner-fix.tests": json.dumps(["just test"]), "owner-fix.notes": NOTES,
                      "looked.head": head, "looked.worktree_path": str(worktree)}
            args = tuple((path, values[path]) for path in step["in"])
            table = CommandTable(PLATFORM_MODULES, {}, str(worktree))
            guard = Hook(str(real_guard(tmp / "guard-fixture")), 30)

            ran = run(table, step["command"], step["subcommand"], args, guard=guard,
                      on_start=lambda pid: None, timeout=60, model=model)
            self.assertEqual("committed", ran.outcome, ran.result)

            built = table.invocation(step["command"], step["subcommand"], args, model)
            self.assertNotIn(NOTES, built.argv)
            before = engine_commands.engine_guard.judge(
                guard, command_text([*built.argv[:-1], "--notes", NOTES]), str(worktree))   # the notes in argv
            self.assertFalse(before.allowed)
            self.assertIn("a command substitution inside a quoted word cannot be validated", before.reason)


if __name__ == "__main__":
    unittest.main()
