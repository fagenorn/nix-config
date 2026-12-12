"""An agent step's reply may report problems; each is posted once after a fresh store (#2489, ADR-console-137).

Run: just agent-workflow-tests
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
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
PROBLEMS_MEMBER = {"type": "array", "items": {"type": "object", "properties": {
    "kind": {"enum": ["environment", "tool", "task", "credential"]},
    "what": {"type": "string", "minLength": 1}, "evidence": {"type": "string", "minLength": 1}},
    "required": ["kind", "what", "evidence"], "additionalProperties": False}}  # written out here, not read from a schema

STAND_IN_SPRINT = """import json, os, sys
open(sys.argv[1], "a").write(json.dumps([sys.argv[2:], json.loads(sys.stdin.read())]) + "\\n")
if os.path.exists(sys.argv[1] + ".down"):
    print("sprint: refused 500: stand-in is down", file=sys.stderr)
    sys.exit(1)
"""


class StepProblemsTest(unittest.TestCase):
    def visit(self, reply: dict, sprint: bool = True, down: bool = False,
              after: bool = False) -> tuple[list[dict], dict, list[list], Path]:
        """Run one agent step on the shipped plan schema; its events, its result file, the `sprint` calls, the run.

        With `down` the stand-in `sprint` refuses every post; with `after` the run is then continued with it up."""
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
        if down:
            Path(f"{calls}.down").write_text("", encoding="utf-8")
        with project.inside(), mock.patch.dict("os.environ", environment), \
                mock.patch.object(step_problems, "sibling_argv", lambda module: [sys.executable, str(script), str(calls)]):
            engine_shell.deliver(1520, procedures)
            if after:
                Path(f"{calls}.down").unlink()
                engine_shell.deliver(1520, procedures, answer="go on")
        (run,) = project.runs()
        posted = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()] if calls.exists() else []
        stored = json.loads((run / "results/draft.1.json").read_text(encoding="utf-8"))
        return project.events(run), stored, posted, run

    def graded(self, events: list[dict]) -> list[tuple[str, str]]:
        return [(e["step"], e["outcome"]) for e in events if e["event"] == "outcome_graded"]

    def test_a_reply_with_problems_is_stored_and_posted_and_one_without_reads_as_today(self):
        with_problems = {**PLAN_REPLY, "problems": PROBLEMS}
        events, stored, posted, run = self.visit(with_problems)
        self.assertEqual(stored, with_problems)
        self.assertEqual(self.graded(events), [("draft", "planned")])
        self.assertEqual([call for call, _ in posted], [["problem", "--problem-file", "-"]] * 2)
        self.assertEqual([entry for _, entry in posted],
                         [{**p, "key": f"{run.name}:draft.1.{index}"} for index, p in enumerate(PROBLEMS)])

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
            self.assertEqual(schema["properties"].get("problems"), PROBLEMS_MEMBER, path.name)
            self.assertNotIn("problems", schema["required"], path.name)

    def test_an_entry_the_console_would_refuse_breaks_the_schema_and_is_never_stored_as_a_reply(self):
        for entry in ({"kind": "tool", "what": "line one\nline two", "evidence": "x"},
                      {"kind": "tool", "what": "w" * 201, "evidence": "x"},
                      {"kind": "tool", "what": "just lint fails", "evidence": "e" * 2001}):
            with self.subTest(what=entry["what"][:12], evidence=len(entry["evidence"])):
                events, stored, posted, _ = self.visit({**PLAN_REPLY, "problems": [entry]})
                self.assertEqual((stored, posted), ({}, []))
                self.assertEqual(self.graded(events), [("draft", "no-reply")])

    def test_a_stopped_run_posts_what_a_down_console_refused_when_it_continues_and_counts_each_entry_once(self):
        blocked = {**PLAN_REPLY, "status": "blocked", "problems": PROBLEMS}
        events, _, posted, run = self.visit(blocked, down=True, after=True)
        keys = [entry["key"] for _, entry in posted]
        # visit 1 is refused, then sent again with the same keys when the run continues; the re-entered visit 2 has its own
        self.assertEqual(keys, [f"{run.name}:draft.{visit}.{i}" for visit in (1, 1, 2) for i in (0, 1)])
        self.assertTrue((run / "sessions/draft.1.problems-posted").is_file())

    def test_recover_posts_only_visits_whose_progress_is_not_on_disk_and_keeps_a_failed_one_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run-1"
            (run / "results").mkdir(parents=True)
            (run / "sessions").mkdir()
            (run / "results/draft.1.json").write_text(json.dumps({"problems": PROBLEMS}), encoding="utf-8")
            ledger = [{"event": "session_starting", "step": "draft", "visit": 1},
                      {"event": "result_stored", "step": "draft", "visit": 1, "outcome": "planned"}]
            environment = {"CONSOLE_SPRINT_ID": SPRINT, "CONSOLE_SPRINT_SECRET": "stand-in"}
            sent = []

            def fake(code):
                def run_(argv, *, input, **options):
                    sent.append(json.loads(input)["key"])
                    return subprocess.CompletedProcess(argv, code, "", "sprint: refused 500: down\n")
                return run_

            step_problems.recover(run, ledger, environment, fake(1))
            self.assertEqual(sent, ["run-1:draft.1.0", "run-1:draft.1.1"])
            step_problems.recover(run, ledger, environment, fake(0))  # the same keys again: the console counts each once
            self.assertEqual(sent[2:], ["run-1:draft.1.0", "run-1:draft.1.1"])
            step_problems.recover(run, ledger, environment, fake(0))
            self.assertEqual(len(sent), 4)


if __name__ == "__main__":
    unittest.main()
