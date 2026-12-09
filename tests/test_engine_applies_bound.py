"""The shipped outline step tells its session to use its shell only to read, and a session cut at its wall bound stores what it was doing.

The case runs `engine deliver` in this process over the shipped `outline` step, the first working agent of the outline route (its
prompt, reply schema, role, outcome member and `nonblank` rule are read from `procedures/outline.json`), with the role's wall bound
patched down. The stand-in launcher reads
the prompt from its standard input, writes a transcript whose last tool call is a test run and then holds past the bound.
The stored result names the bound and the tool call the transcript ends on.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_session, engine_shell
from tests.test_engine_cut_spend import LAUNCHER
from tests.test_engine_deliver_on_dotnet import EngineProject
from tests.test_engine_session import agent_step, copy_roles, write_procedures

TIER = "integration"  # the case runs the engine over a launcher child process held past its wall bound

PROCEDURES = Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures"

TOOL_LINE = {"type": "assistant", "message": {
    "id": "m1", "model": "claude-sonnet-5-5", "role": "assistant",
    "content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                 "input": {"command": "python3 -m unittest tests.test_fail_proof_cases", "timeout": 300000}}],
    "usage": {"input_tokens": 1, "output_tokens": 1}}}

STDIN_READ = "sys.stdin.read()"
STDIN_KEPT = 'Path(str(log) + ".stdin").write_text(sys.stdin.read(), encoding="utf-8")'


class AppliesBoundTest(unittest.TestCase):
    def test_the_shipped_outline_step_tells_its_session_to_use_its_shell_only_to_read_and_a_cut_records_what_it_was_doing(self):
        steps = json.loads((PROCEDURES / "outline.json").read_text(encoding="utf-8"))["steps"]
        (shipped,) = [step for step in steps if step["id"] == "outline"]
        prompt_text = (PROCEDURES / shipped["prompt"]).read_text(encoding="utf-8")
        reply_text = (PROCEDURES / shipped["reply"]).read_text(encoding="utf-8")
        rendered = engine_session.render_prompt(prompt_text, [
            (path, f"<{path}>") for path in shipped["in"]])

        self.project = project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, shipped["role"])
        step = agent_step("outline", shipped["role"],
                          {"planned": "done", "blocked": "setup", "no-longer-applies": "done", "out-of-bounds": "setup"},
                          prompt=shipped["prompt"], reply=shipped["reply"], outcome_from=shipped["outcome_from"],
                          nonblank=shipped["nonblank"])
        procedures = write_procedures(project, [step], files={shipped["prompt"]: rendered,
                                                              shipped["reply"]: reply_text},
                                      stops={"setup": {"need": "owner-decision", "reenter": "outline"},
                                             "step-failed": {"need": "retry", "reenter": "outline"}})
        launcher_text = LAUNCHER.replace(STDIN_READ, STDIN_KEPT)
        self.assertNotEqual(launcher_text, LAUNCHER)
        scenario, log = project.tmp / "scenario.json", project.tmp / "launches.log"
        scenario.write_text(json.dumps([{"transcript": [TOOL_LINE], "sleep": 60}]), encoding="utf-8")
        script = project.tmp / "launcher.py"
        script.write_text(launcher_text, encoding="utf-8")
        launcher = project.bin / "claude-account"
        launcher.write_text(f'#!/bin/sh\nexec {sys.executable} {script} {scenario} {log} "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        bounds = {**engine_session.ROLE_BOUNDS, shipped["role"]: engine_session.Bounds(3, 80, 3.0)}

        with project.inside(), mock.patch.object(engine_session, "ROLE_BOUNDS", bounds):
            code, line = engine_shell.deliver(1520, procedures)

        (run,) = project.runs()
        self.assertEqual((code, line["end"]), (3, "setup"), line)
        prompt = Path(str(log) + ".stdin").read_text(encoding="utf-8")
        self.assertIn("Use your shell only to read", prompt)
        self.assertEqual(json.loads((run / "results/outline.1.json").read_text(encoding="utf-8")),
                         {"bound": "wall-time", "doing": "Bash: python3 -m unittest tests.test_fail_proof_cases"})
        self.assertEqual([e["outcome"] for e in project.events(run) if e["event"] == "outcome_graded"],
                         ["out-of-bounds"])


if __name__ == "__main__":
    unittest.main()
