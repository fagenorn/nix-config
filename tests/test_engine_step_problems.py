"""An agent step's reply may report problems; each is posted once after a fresh store (#2489, ADR-console-135).

Run: just agent-workflow-tests
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_shell, step_problems

from tests.test_engine_deliver_on_dotnet import EngineProject
from tests.test_engine_session import (
    ROLE_NAMES, agent_step, canned_result, copy_roles, install_stub, write_procedures,
)

TIER = "integration"  # the engine runs a stand-in launcher and a stand-in `sprint` as child processes

PROCEDURES = Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures"
SHIPPED_REPLIES = sorted(PROCEDURES.glob("*.reply.json"))

PLAN_REPLY = {"status": "planned", "evidence": "read it", "tasks": [], "task_numbers": [],
              "notes": "", "declines": [], "obsolete_facts": ""}
PROBLEMS = [{"kind": "credential", "what": "gh token expired", "evidence": "gh auth status: 401"},
            {"kind": "tool", "what": "just lint cannot start", "evidence": "command not found: just"}]
SPRINT = "0123456789abcdef"

STAND_IN_SPRINT = """import json, sys
open(sys.argv[1], "a").write(json.dumps(sys.argv[2:]) + "\\n")
sys.exit(int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 0)
"""


class StepProblemsTest(unittest.TestCase):
    def visit(self, reply: dict, sprint: bool = True) -> tuple[list[dict], dict, list[list[str]], Path]:
        """Run one agent step on the shipped plan schema; its events, its result file, the `sprint` calls, the run."""
        project = EngineProject(self)
        for name in ("CLAUDE_ACCOUNT", "CONSOLE_SPRINT_ID", "CONSOLE_SPRINT_SECRET"):
            project.env.pop(name, None)  # the run is in a sprint only when the case says so
        copy_roles(project, *ROLE_NAMES)
        result = json.loads(canned_result().decode())
        result["structured_output"] = reply
        install_stub(project, json.dumps(result).encode())
        shipped = (PROCEDURES / "plan.reply.json").read_text(encoding="utf-8")
        procedures = write_procedures(
            project, [agent_step("draft", "implementer", {"planned": "done", "blocked": "needs-owner", "no-longer-applies": "done"},
                                 outcome_from="status")],
            files={"draft.md": "Draft issue {{run.issue}}.\n", "draft.reply.json": shipped})
        calls = project.tmp / "sprint-calls.log"
        script = project.tmp / "sprint_stand_in.py"
        script.write_text(STAND_IN_SPRINT, encoding="utf-8")
        environment = {"CONSOLE_SPRINT_ID": SPRINT, "CONSOLE_SPRINT_SECRET": "stand-in"} if sprint else {}
        with project.inside(), mock.patch.dict("os.environ", environment), \
                mock.patch.object(step_problems, "sibling_argv", lambda module: [sys.executable, str(script), str(calls)]):
            engine_shell.deliver(1520, procedures)
        (run,) = project.runs()
        posted = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()] if calls.exists() else []
        stored = json.loads((run / "results/draft.1.json").read_text(encoding="utf-8"))
        return project.events(run), stored, posted, run

    def graded(self, events: list[dict]) -> list[tuple[str, str]]:
        return [(e["step"], e["outcome"]) for e in events if e["event"] == "outcome_graded"]

    def test_a_reply_with_problems_is_stored_and_posted_and_one_without_reads_as_today(self):
        with_problems = {**PLAN_REPLY, "problems": PROBLEMS}
        events, stored, posted, _ = self.visit(with_problems)
        self.assertEqual(stored, with_problems)
        self.assertEqual(self.graded(events), [("draft", "planned")])
        self.assertEqual(posted, [["problem", "--kind", p["kind"], "--what", p["what"], "--evidence", p["evidence"]]
                                  for p in PROBLEMS])

        events, stored, posted, _ = self.visit(PLAN_REPLY)
        self.assertEqual((stored, self.graded(events), posted), (PLAN_REPLY, [("draft", "planned")], []))

        events, stored, posted, _ = self.visit(with_problems, sprint=False)
        self.assertEqual((stored, self.graded(events), posted), (with_problems, [("draft", "planned")], []))

        project = EngineProject(self)
        argv, options = project.command("check", "--procedures", str(PROCEDURES))
        checked = subprocess.run(argv, capture_output=True, timeout=120, **options)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(len(SHIPPED_REPLIES), 22)
        for path in SHIPPED_REPLIES:
            schema = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("problems", schema["properties"], path.name)
            self.assertNotIn("problems", schema["required"], path.name)


if __name__ == "__main__":
    unittest.main()
