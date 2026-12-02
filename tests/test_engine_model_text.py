"""Contract tests for model text on an engine command step (issue 2165).

A value an agent step wrote never rides a command line: for a platform id it leaves argv and goes, as one JSON list of
`[flag, word]` pairs, to the child's standard input behind `--stdin-args`; for a lifecycle, project or positional id the
builder refuses it, and `run` answers `refused` with no guard call and no process.
"""

from __future__ import annotations

import json
import sys
import unittest
from unittest import mock

from agent_tools.delivery import engine_commands
from agent_tools.delivery.engine_commands import (
    PLATFORM_MODULES, CommandTable, ModelTextInArgument, run)
from agent_tools.delivery.engine_guard import Hook
from agent_tools.system.siblings import sibling_argv

TIER = "fast"

MARK = "marked `git push` with $HOME and a \"quote\""


def table() -> CommandTable:
    entry = {"argv": [sys.executable, "-c", "pass"], "cwd": "/tmp", "env": []}
    return CommandTable(PLATFORM_MODULES, {"a-project-id": entry}, "/root")


class BuilderTest(unittest.TestCase):
    def test_model_text_rides_stdin_for_a_platform_id_and_is_refused_for_any_other(self):
        args = (("owner-fix.status", "done"), ("owner-fix.notes", MARK), ("run.head", "abc"))
        invocation = table().invocation("landing", "fixed", args, frozenset({"owner-fix.notes"}))
        self.assertEqual(
            (*sibling_argv("delivery.landing"), "fixed", "--status", "done", "--head", "abc", "--stdin-args"),
            invocation.argv)
        self.assertNotIn(MARK, "\n".join(invocation.argv))
        self.assertEqual([["--notes", MARK]], json.loads(invocation.stdin))
        plain = table().invocation("landing", "fixed", args)
        self.assertIsNone(plain.stdin)
        self.assertIn(MARK, plain.argv)

        cases = {
            "git-push": (None, (("run.worktree", "/w"), ("agent.notes", MARK))),
            "pr-create": (None, (("run.repo", "o/r"), ("run.base", "main"), ("run.head", "h"),
                                 ("run.title", "t"), ("agent.body", MARK))),
            "a-project-id": (None, (("agent.notes", MARK),)),
            "diff-scope": (None, (("agent.range", MARK),)),
        }
        guard = Hook("/nonexistent-guard", 5)
        for command, (subcommand, case_args) in cases.items():
            with self.subTest(command=command):
                with self.assertRaises(ModelTextInArgument):
                    table().invocation(command, subcommand, case_args, frozenset({"agent.notes", "agent.body",
                                                                                   "agent.range"}))
                on_start = mock.Mock()
                with mock.patch.object(engine_commands.engine_guard, "judge") as judge, \
                        mock.patch.object(engine_commands.subprocess, "Popen") as popen:
                    ran = run(table(), command, subcommand, case_args, guard=guard, on_start=on_start,
                              model=frozenset({"agent.notes", "agent.body", "agent.range"}))
                self.assertEqual("refused", ran.outcome)
                self.assertEqual("refused", ran.result["verdict"])
                judge.assert_not_called()
                popen.assert_not_called()
                on_start.assert_not_called()

    def test_a_lifecycle_id_is_refused_before_its_injected_result(self):
        injection = engine_commands.Injection(0, b'{"verdict":"merged"}')
        with mock.patch.dict(engine_commands.INJECTED, {"git-push": injection}):
            ran = run(table(), "git-push", None, (("run.worktree", "/w"), ("agent.notes", MARK)),
                      guard=Hook("/nonexistent-guard", 5), on_start=mock.Mock(),
                      model=frozenset({"agent.notes"}))
        self.assertEqual("refused", ran.outcome)


if __name__ == "__main__":
    unittest.main()
