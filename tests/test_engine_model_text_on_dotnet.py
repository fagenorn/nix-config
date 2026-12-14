"""Contract tests for model text on an engine command step (issue 2165).

A value an agent step wrote never rides a command line: for a platform id of `STDIN_ARGS` it leaves argv and goes, as
one JSON list of `[flag, word]` pairs, to the child's standard input behind `--stdin-args`, and so does any word that
holds a shell-active character, whichever step wrote it; for any other id the builder refuses marked text, and `run`
answers `refused` with no guard call and no process.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_commands, engine_core
from agent_tools.delivery.engine_commands import (
    PLATFORM_MODULES, STDIN_ARGS, CommandTable, ModelTextInArgument, command_text, run)
from agent_tools.delivery.engine_guard import Hook, Verdict
from agent_tools.system.siblings import sibling_argv
from tests.engine_fixture import narrowed_subprocess
from tests.engine_guards import real_guard

TIER = "integration"

PROCEDURES = Path(engine_commands.__file__).parent / "procedures"

MARK = "marked `git push` with $HOME and a \"quote\""
RELAYED = "ran `git push origin main` after the fix"   # text a command step relays: a backticked command
QUOTED = "a command substitution inside a quoted word cannot be validated"
NO_STDIN_ARGS = frozenset({"diff-scope", "forge-claim", "look-approval", "look-shoot",
                           "mechanical-fix", "resolve-project", "verified-tree", "verify-rounds"})


def table(root: str = "/root") -> CommandTable:
    entry = {"argv": [sys.executable, "-c", "pass"], "cwd": "/tmp", "env": []}
    return CommandTable(PLATFORM_MODULES, {"a-project-id": entry}, root)


class BuilderTest(unittest.TestCase):
    def test_model_text_rides_stdin_for_a_platform_id_and_is_refused_for_any_other(self):
        args = (("owner-fix.status", "done"), ("owner-fix.notes", MARK), ("run.head", "abc"))
        invocation = table().invocation("landing", "fixed", args, frozenset({"owner-fix.notes"}))
        self.assertEqual(
            (*sibling_argv("delivery.landing"), "fixed", "--status", "done", "--head", "abc", "--stdin-args"),
            invocation.argv)
        self.assertNotIn(MARK, "\n".join(invocation.argv))
        self.assertEqual([["--notes", MARK]], json.loads(invocation.stdin))
        self.assertEqual(invocation, table().invocation("landing", "fixed", args))   # unmarked: its word is shell-active
        plain = table().invocation("landing", "fixed", (("looked.notes", "plain words"),))
        self.assertIsNone(plain.stdin)
        self.assertEqual(("--notes", "plain words"), plain.argv[-2:])
        kept = table().invocation("verify-rounds", "early", (("early.notes", MARK),))   # no `--stdin-args` there
        self.assertIsNone(kept.stdin)
        self.assertEqual(("--notes", MARK), kept.argv[-2:])

        cases = {
            "git-push": (None, (("run.worktree", "/w"), ("agent.notes", MARK))),
            "pr-create": (None, (("run.repo", "o/r"), ("run.base", "main"), ("run.head", "h"),
                                 ("run.title", "t"), ("agent.body", MARK))),
            "a-project-id": (None, (("agent.notes", MARK),)),
            "diff-scope": (None, (("agent.range", MARK),)),
            "verify-rounds": ("early", (("run.holder", "h"), ("agent.notes", MARK))),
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


class ShippedStepsTest(unittest.TestCase):
    def test_no_marked_agent_text_reaches_the_argv_of_any_shipped_command_step(self):
        judged: list[str] = []
        spawned: list[list[str]] = []
        fed: list[bytes] = []
        real = subprocess.Popen

        def popen(argv, **kwargs):
            spawned.append(list(argv))
            process = real([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"], **{
                key: value for key, value in kwargs.items() if key != "env"})
            return process

        def communicate(process, data, **kwargs):
            fed.append(data)
            if process.stdin is not None:
                process.stdin.close()
            process.wait()
            process.stdout.close()
            return b"", b""

        def judge(guard, text, directory, stop=None):
            judged.append(text)
            return Verdict(True, None)

        steps = 0
        for path in sorted(PROCEDURES.glob("*.json")):
            procedure = json.loads(path.read_text(encoding="utf-8"))
            by_id = {step["id"]: step for step in procedure.get("steps", [])}
            for step in by_id.values():
                model = engine_core.model_paths(step, by_id) if step["kind"] == "command" else frozenset()
                if not model:
                    continue
                steps += 1
                args = tuple((item, MARK if item in model else "x") for item in step["in"])
                with self.subTest(procedure=path.name, step=step["id"]):
                    judged.clear(), spawned.clear(), fed.clear()
                    with mock.patch.object(engine_commands.engine_guard, "judge", judge), \
                            mock.patch.object(engine_commands, "subprocess", narrowed_subprocess(popen)), \
                            mock.patch.object(engine_commands.engine_stop, "communicate", communicate):
                        ran = run(table("/tmp"), step["command"], step.get("subcommand"), args,
                                  guard=Hook("/nonexistent-guard", 5), on_start=mock.Mock(), model=model)
                    self.assertNotEqual("refused", ran.outcome)
                    self.assertEqual(1, len(spawned))
                    self.assertNotIn("marked", "\n".join(judged + [word for argv in spawned for word in argv]))
                    self.assertEqual(1, len(fed))
                    payload = json.loads(fed[0])
                    self.assertEqual(len(model), len(payload))
                    self.assertTrue(all(word == MARK for _, word in payload))
        self.assertGreaterEqual(steps, 12)

    def test_a_backticked_command_in_any_step_output_passes_the_real_guard_on_every_shipped_platform_step(self):
        """Every input a platform step reads from another step holds a backticked command, whatever kind of step
        wrote it. A command that expands `--stdin-args` passes the real guard; one of `NO_STDIN_ARGS` keeps the text
        in its argv and the guard refuses it."""
        self.assertEqual(NO_STDIN_ARGS, frozenset(PLATFORM_MODULES) - STDIN_ARGS)
        refused: list[str] = []
        passed = kept = 0
        with tempfile.TemporaryDirectory() as raw:
            guard = Hook(str(real_guard(Path(raw) / "guard-fixture")), 30)
            verdicts: dict[str, Verdict] = {}
            for path in sorted(PROCEDURES.glob("*.json")):
                procedure = json.loads(path.read_text(encoding="utf-8"))
                by_id = {step["id"]: step for step in procedure.get("steps", [])}
                for step in by_id.values():
                    if step["kind"] != "command" or step["command"] not in PLATFORM_MODULES:
                        continue
                    if all(item.startswith("run.") for item in step["in"]):
                        continue
                    args = tuple((item, "x" if item.startswith("run.") else RELAYED) for item in step["in"])
                    invocation = table(raw).invocation(step["command"], step.get("subcommand"), args,
                                                       engine_core.model_paths(step, by_id))
                    text = command_text(invocation.argv)
                    if text not in verdicts:
                        verdicts[text] = engine_commands.engine_guard.judge(guard, text, invocation.cwd)
                    verdict = verdicts[text]
                    if step["command"] in NO_STDIN_ARGS:
                        with self.subTest(procedure=path.name, step=step["id"]):
                            self.assertIsNone(invocation.stdin)
                            self.assertNotIn("--stdin-args", invocation.argv)
                            self.assertFalse(verdict.allowed)
                            self.assertIn(QUOTED, verdict.reason)
                        kept += 1
                    elif verdict.allowed:
                        self.assertNotIn(RELAYED, "\n".join(invocation.argv))
                        passed += 1
                    else:
                        refused.append(f"{path.name}:{step['id']}")
        self.maxDiff = None
        self.assertEqual([], refused)
        self.assertGreaterEqual(passed, 60)
        self.assertGreaterEqual(kept, 10)


if __name__ == "__main__":
    unittest.main()
