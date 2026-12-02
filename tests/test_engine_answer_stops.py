"""`engine deliver --answer` is taken at every stop whose recorded need is `owner-decision` (issue 2168).

The runs are seeded at each stop of the shipped root procedures and continued in this process; the core's replay of the
stop is stood in for, because what is under test is the answer's acceptance, not the walk."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.console import engine_runs as console_runs
from agent_tools.delivery import engine_core, engine_ledger, engine_rounds, engine_runs, engine_shell
from agent_tools.delivery.engine_commands import CommandTable
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING, Scenario
from tests.engine_stubbed_world import CLEAN_LITE, IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_deliver import EngineProject
from tests.test_engine_rounds import FAILED, answer_steps, answer_stops

TIER = "integration"  # the answer's reach runs the engine as a child process over a stubbed repository

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)

ROOT_PROCEDURES = ("deliver", "outline", "default")
INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
NOW = "2026-12-02T00:00:00Z"
ANSWER = "Keep the shell call; the contract requires it.\n"
BLOCKED = {"reply": {**IMPLEMENTED["reply"], "status": "blocked"}}
OTHER = {"reply": IMPLEMENTED["reply"], "commit": {"path": "fixture/other.py", "text": "OTHER = 1\n"}}
FINDINGS = dict(CLEAN_LITE, verdict="findings", findings=[FINDING])  # the fix it leads to reports no commit: direct-fix


def stops_of(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))["stops"]


class AnswerStopsTest(Scenario):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-answer-stops-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.table = CommandTable({}, {}, str(self.base))

    def run_of(self, name: str) -> Path:
        return engine_ledger.create_run(
            project="project", issue=7, procedure=name, procedures_dir=PROCEDURES, platform_revision="revision",
            host="host", inputs=INPUTS, now=datetime(2026, 12, 2, tzinfo=timezone.utc), token="abcd",
            root=self.base / name)

    @staticmethod
    def seeded(run: Path, stop: str, need: str, reenter: str) -> None:
        engine_ledger.append_event(run, {"event": "stop_reached", "at": NOW, "step": reenter, "stop": stop,
                                         "need": need})

    def continued(self, run: Path, stop: str, document: dict) -> None:
        """Continue `run`, stopped at `stop`, with ANSWER; the core's replay is the stop of `document`."""
        spec = document["stops"][stop]
        at = engine_core.Stop(stop, spec["need"], spec["reenter"])
        with mock.patch.object(engine_core, "replay", return_value=mock.Mock(action=at)), \
                mock.patch.object(engine_core, "reentry",
                                  return_value=engine_core.Reentry(spec["reenter"], None, ())):
            engine_rounds.refuse_answer([run], None)
            engine_shell._continue(run, self.table, dict(INPUTS), ANSWER)

    def test_every_owner_decision_stop_of_the_shipped_procedures_takes_an_answer(self):
        taken = 0
        for name in ROOT_PROCEDURES:
            run = self.run_of(name)
            document = json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))
            for stop, spec in document["stops"].items():
                if spec["need"] != "owner-decision":
                    continue
                with self.subTest(procedure=name, stop=stop):
                    self.seeded(run, stop, spec["need"], spec["reenter"])

                    self.continued(run, stop, document)

                    last = engine_ledger.replay(run / "events.jsonl")[-1]
                    self.assertEqual(last["event"], "run_continued")
                    self.assertEqual(last["answer"], ANSWER)
                    taken += 1
        self.assertGreater(taken, 40)

    def test_an_answer_at_a_retry_or_nothing_stop_is_still_refused(self):
        run = self.run_of("direct")
        for stop, spec in stops_of("direct").items():
            if spec["need"] == "owner-decision":
                continue
            with self.subTest(stop=stop, need=spec["need"]):
                self.seeded(run, stop, spec["need"], spec["reenter"])

                with self.assertRaises(engine_runs.Refused) as refused:
                    engine_rounds.refuse_answer([run], None)

                self.assertIn("needs your decision", str(refused.exception))

    @staticmethod
    def prompts(run, step: str) -> list[str]:
        """The stored prompt of every visit of `step`, in the order the run's direct children entered them."""
        found = []
        for child in run.children(run.runs()[0]):
            visits = {int(m.group(1)): path for path in (child / "sessions").glob(f"{step}.*.prompt.md")
                      if (m := re.fullmatch(rf"{re.escape(step)}\.(\d+)\.prompt\.md", path.name))}
            found += [visits[visit].read_text(encoding="utf-8") for visit in sorted(visits)]
        return found

    def issue_body(self, run) -> str:
        read = run.forge.answer(["gh", "api", f"repos/{run.fixture.slug}/issues/{run.issue}"], env=run.forge.env())
        return json.loads(read.stdout)["body"]

    def test_an_answer_at_the_task_stop_reaches_the_reentered_brief_and_leaves_the_issue_body(self):
        run = self.stubbed(replies={"implement#1": BLOCKED, "implement#3": OTHER, "implement": IMPLEMENTED, "lite-review": FINDINGS})
        self.stopped(run, run.deliver(), "task", "owner-decision")
        body = self.issue_body(run)
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        self.stopped(run, run.deliver(answer=answer), "direct-fix", "owner-decision")
        run.answer("lite-review", CLEAN_LITE)
        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        implement, review = self.prompts(run, "implement"), self.prompts(run, "lite-review")
        self.assertNotIn(ANSWER.strip(), implement[0])
        self.assertIn(ANSWER.strip(), implement[1])
        self.assertIn(ANSWER.strip(), review[0])
        self.assertNotIn(ANSWER.strip(), review[-1])
        self.assertEqual(self.issue_body(run), body)
        self.assertEqual([e for e in run.events(run.runs()[0]) if e["event"] == "answer_unread"], [])


    def test_an_answer_no_agent_step_reads_is_recorded_unread_and_named_in_the_result_line(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, FAILED]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([]), encoding="utf-8")
        procedures = project.procedures(answer_steps(False, "checks"), inputs=("issue",), stops=answer_stops("checks"))
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        (run,) = project.runs()
        self.assertEqual([e for e in project.events(run) if e["event"] == "answer_unread"], [])
        path = project.tmp / "answer.txt"
        path.write_text(ANSWER, encoding="utf-8")
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(path))

        again = subprocess.run(argv, capture_output=True, timeout=120, **options)

        self.assertEqual(again.returncode, 3, again.stdout + again.stderr)
        events = project.events(run)
        unread = [i for i, e in enumerate(events) if e["event"] == "answer_unread"]
        self.assertEqual(len(unread), 1)
        self.assertEqual(events[unread[0]]["stop"], "checks")
        self.assertEqual(events[unread[0] + 1]["event"], "stop_reached")
        self.assertEqual(unread[0] + 2, len(events))
        line = json.loads(again.stdout)
        self.assertEqual(line["end"], "checks")
        self.assertTrue(line["detail"].endswith("Your instruction at the stop checks was not read by any step."),
                        line["detail"])

    def test_an_unread_answer_shows_in_the_event_the_result_line_and_the_consoles_run_line(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, FAILED]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([]), encoding="utf-8")
        procedures = project.procedures(answer_steps(False, "checks"), inputs=("issue",), stops=answer_stops("checks"))
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        (run,) = project.runs()
        shown = console_runs.line_text(engine_ledger.fold(engine_ledger.read_run(run), project.events(run), lambda pid, started: False))
        self.assertNotIn("your instruction was not read by any step", shown)
        path = project.tmp / "answer.txt"
        path.write_text(ANSWER, encoding="utf-8")
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(path))

        again = subprocess.run(argv, capture_output=True, timeout=120, **options)

        self.assertEqual(again.returncode, 3, again.stdout + again.stderr)
        events = project.events(run)
        self.assertEqual([e["stop"] for e in events if e["event"] == "answer_unread"], ["checks"])
        self.assertIn("was not read by any step", json.loads(again.stdout)["detail"])
        state = engine_ledger.fold(engine_ledger.read_run(run), events, lambda pid, started: False)
        self.assertEqual(state.answer_unread, "checks")
        self.assertEqual(state.as_json()["answer_unread"], "checks")
        entry = console_runs.engine_entry(state, None)
        self.assertIn("your instruction was not read by any step", entry["text"])
        self.assertTrue(entry["text"].startswith("stopped at "), entry["text"])


if __name__ == "__main__":
    unittest.main()
