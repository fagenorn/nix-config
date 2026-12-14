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
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, FINDING, Scenario, committing
from tests.engine_stubbed_world import CLEAN_LITE, IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_deliver_on_dotnet import EngineProject
from tests.test_engine_rounds import FAILED, answer_steps, answer_stops
from tests.test_engine_update_continue_on_dotnet import without_procedure
from tests.engine_older import older_engine

TIER = "integration"  # the answer's reach runs the engine as a child process over a stubbed repository

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)

INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
NOW = "2026-12-02T00:00:00Z"
ANSWER = "Keep the shell call; the contract requires it.\n"
BLOCKED = {"reply": {**IMPLEMENTED["reply"], "status": "blocked"}}
OTHER = {"reply": IMPLEMENTED["reply"], "commit": {"path": "fixture/other.py", "text": "OTHER = 1\n"}}
FINDINGS = dict(CLEAN_LITE, verdict="findings", findings=[FINDING])  # the fix it leads to reports no commit: direct-fix
# the session that applies an answer to a build stop in the child the continue starts anew: it changes nothing and says so
APPLIED = {"reply": {"status": "done", "start_head": "a" * 40, "commit": "a" * 40, "tests": [], "declines": [],
                     "notes": "the answer asks for no change of its own"}}


def stops_of(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))["stops"]


def shipped_procedures() -> list[str]:
    """Every procedure the shipped set holds that declares stops (the files beside them are prompts and schemas)."""
    found = []
    for path in sorted(PROCEDURES.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and "steps" in document and document.get("stops"):
            found.append(path.stem)
    return found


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
        for name in shipped_procedures():
            run = self.run_of(name)
            document = json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))
            for stop, spec in document["stops"].items():
                if spec["need"] != "owner-decision" or spec.get("answerable") is False:
                    continue
                with self.subTest(procedure=name, stop=stop):
                    self.seeded(run, stop, spec["need"], spec["reenter"])

                    self.continued(run, stop, document)

                    last = engine_ledger.replay(run / "events.jsonl")[-1]
                    self.assertEqual(last["event"], "run_continued")
                    self.assertEqual(last["answer"], ANSWER)
                    taken += 1
        self.assertGreater(taken, 40)
        self.assertIn("close-out", shipped_procedures())

    def test_an_answer_at_each_declared_not_answerable_stop_is_refused(self):
        refused_at = 0
        for name in shipped_procedures():
            run = self.run_of(name)
            for stop, spec in stops_of(name).items():
                if spec.get("answerable") is not False:
                    continue
                with self.subTest(procedure=name, stop=stop):
                    engine_ledger.append_event(run, {"event": "stop_reached", "at": NOW, "step": spec["reenter"],
                                                     "stop": stop, "need": spec["need"], "answerable": False})

                    with self.assertRaises(engine_runs.Refused) as refused:
                        engine_rounds.refuse_answer([run], None)

                    self.assertIn("takes no answer", str(refused.exception))
                    refused_at += 1
        # The stops declared not answerable: the state, close-out, restack and relay stops and the eight stops of the landing fix round
        # (issue 2573), each refused a plain answer because only `--grant lead|owner` starts or continues a round. A `claim-lost` stop
        # is not among them: it ends the run with need `nothing`, which `engine_rounds.refuse_answer` refuses as it does any stop that asks no one.
        self.assertEqual(refused_at, 100)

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

    @staticmethod
    def issue_calls(run) -> tuple[list, list]:
        """The `gh` calls on the issue itself, as (reads, body edits): a read is exactly `gh api repos/<slug>/issues/<n>`,
        an edit one that sets a `body` (an `api` field or `--body`/`--body-file`/`--input`)."""
        endpoint = f"repos/{run.fixture.slug}/issues/{run.issue}"
        named = [argv for argv in run.forge.argvs("gh") if endpoint in argv or ("issue" in argv and str(run.issue) in argv)]
        sets_body = lambda argv: any(word.startswith("body") or word in ("--body", "--body-file", "--input") for word in argv)
        return [a for a in named if a[-2:] == ["api", endpoint]], [a for a in named if sets_body(a)]

    def at_direct_fix(self):
        """A run whose answer at the `task` stop led to the `direct-fix` stop of its `direct` child."""
        run = self.stubbed(replies={"implement#1": BLOCKED, "implement#3": OTHER, "implement": IMPLEMENTED,
                                    "lite-review": FINDINGS, "answer-apply": APPLIED})
        self.stopped(run, run.deliver(), "task", "owner-decision")
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        self.stopped(run, run.deliver(answer=answer), "direct-fix", "owner-decision")
        return run

    @staticmethod
    def directs(run) -> list[Path]:
        return [child for child in run.children(run.runs()[0])
                if json.loads((child / "run.json").read_text(encoding="utf-8"))["procedure"] == "direct"]

    @staticmethod
    def first_continued(run, child: Path) -> str:
        """The step of the first `run_continued` of `child` after its first `direct-fix` stop (the child the answered
        continue built is the last of `directs`; the one before it stopped at `task`)."""
        events = run.events(child)
        stop = min(i for i, e in enumerate(events) if e["event"] == "stop_reached" and e["stop"] == "direct-fix")
        return next(e for e in events[stop:] if e["event"] == "run_continued")["step"]

    def test_an_answer_at_the_task_stop_reaches_the_reentered_brief_and_leaves_the_issue_body(self):
        run = self.at_direct_fix()
        built = self.directs(run)
        run.answer("lite-review", CLEAN_LITE)
        run.answer("lite-fix", committing("fixture/farewell.py", "FAREWELL = 1\n"))
        run.answer("lite-rereview", CLEAN_REREVIEW)
        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.directs(run), built)  # the continue went on in the same child run
        self.assertEqual(self.first_continued(run, built[-1]), "lite-fix")  # its unchanged preflight read was passed over
        implement, review = self.prompts(run, "implement"), self.prompts(run, "lite-review")
        self.assertNotIn(ANSWER.strip(), implement[0])
        self.assertIn(ANSWER.strip(), implement[1])
        self.assertIn(ANSWER.strip(), review[0])
        self.assertNotIn("BEGIN OWNER ANSWER", self.prompts(run, "lite-fix")[-1])  # the standing answer ended at the stop
        reads, edits = self.issue_calls(run)
        self.assertTrue(reads)  # the log holds the engine's own reads of the issue, so an edit would show beside them
        self.assertEqual(edits, [])
        self.assertEqual([e for e in run.events(run.runs()[0]) if e["event"] == "answer_unread"], [])
        spawned = [e for child in run.children(run.runs()[0]) for e in run.events(child)
                   if e["event"] == "process_started" and e["step"] == "implement"]
        self.assertNotIn("answered", spawned[0])  # the first brief was delivered before the answer
        self.assertEqual(len([e for e in spawned if e.get("answered")]), 1)  # the answered brief's first spawn only
        self.assertEqual([e for child in run.children(run.runs()[0]) for e in run.events(child)
                          if e["event"] == "step_entered" and "answered" in e], [])

    def test_a_carried_direct_child_whose_preflight_reads_differently_is_rewound_to_preflight(self):
        run = self.at_direct_fix()
        built = self.directs(run)
        run.post_comment("The owner adds a note after the stop.")  # the issue's own text stays: an edit would supersede the run

        run.deliver()

        self.assertEqual(self.directs(run), built)
        self.assertEqual(self.first_continued(run, built[-1]), "preflight")

    def test_an_answer_given_at_a_continue_that_stops_procedure_moved_is_reported_unrecorded(self):
        run = self.stubbed(replies={"implement#1": BLOCKED})
        self.stopped(run, run.deliver(engine=older_engine(run.tmp)), "task", "owner-decision")
        root = run.runs()[0]
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        line = self.stopped(run, run.deliver(without_procedure(run.tmp, "deliver"), answer=answer),
                            "procedure-moved", "owner-decision")

        self.assertIn("Your instruction was not recorded", line["detail"])
        self.assertEqual([e for e in run.events(root) if e["event"] == "run_continued" and "answer" in e], [])

    def standing(self) -> Path:
        """A run stopped at `direct-review`, then continued with ANSWER and entered at an agent step."""
        run = self.run_of("direct")
        self.seeded(run, "direct-review", "owner-decision", "implement")
        engine_ledger.append_event(run, {"event": "run_continued", "at": NOW, "step": "implement", "answer": ANSWER})
        return run

    def test_a_standing_answer_reaches_a_brief_whose_template_has_no_run_answers_placeholder(self):
        run = self.standing()

        prompt, answered = engine_rounds.with_standing(run, "Implement the issue.\n", "Implement the issue.\n")

        self.assertTrue(answered)
        self.assertIn(ANSWER.strip(), prompt)

    def test_a_standing_answer_is_not_repeated_in_a_brief_whose_template_carries_run_answers(self):
        run = self.standing()

        prompt, answered = engine_rounds.with_standing(run, "Answers: {{run.answers}}", "Answers: [the answers]")

        self.assertTrue(answered)
        self.assertEqual(prompt, "Answers: [the answers]")

    @staticmethod
    def entered(run: Path, spawned: bool) -> None:
        engine_ledger.append_event(run, {"event": "step_entered", "at": NOW, "step": "implement", "visit": 1,
                                         "stage": "building"})
        if spawned:
            engine_ledger.append_event(run, {"event": "process_started", "at": NOW, "step": "implement", "visit": 1,
                                             "pid": 1, "started": NOW, "answered": True})

    def test_an_answer_is_unread_when_the_step_that_took_it_never_spawned(self):
        run = self.standing()
        self.entered(run, spawned=False)  # the step waited for a slot and a stop request ended it before the launch

        self.assertEqual(engine_rounds.record_unread(run), "direct-review")

    def test_an_answer_is_read_when_the_step_that_took_it_spawned(self):
        run = self.standing()
        self.entered(run, spawned=True)

        self.assertIsNone(engine_rounds.record_unread(run))

    def test_an_unread_answer_is_recorded_once_when_a_killed_walk_reaches_the_stop_again(self):
        run = self.standing()

        first, again = engine_rounds.record_unread(run), engine_rounds.record_unread(run)

        self.assertEqual((first, again), ("direct-review", "direct-review"))
        unread = [e for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "answer_unread"]
        self.assertEqual(len(unread), 1)


    def test_an_answer_whose_route_has_no_reader_stops_before_any_step_and_is_named_unread(self):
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
        line = json.loads(again.stdout)
        self.assertEqual((line["end"], line["need"]), ("unread-answer", "owner-decision"))
        self.assertTrue(line["detail"].endswith("Your instruction at the stop checks was not read by any step."),
                        line["detail"])
        events = project.events(run)
        answered = max(i for i, e in enumerate(events) if e["event"] == "run_continued" and "answer" in e)
        after = events[answered + 1:]
        self.assertEqual([e["event"] for e in after], ["answer_unread", "stop_reached"])
        self.assertEqual(after[0]["stop"], "checks")
        self.assertEqual((after[1]["stop"], after[1]["need"], after[1]["step"]),
                         ("unread-answer", "owner-decision", "review"))

    def test_a_plain_continue_after_an_unread_answer_stop_walks_the_route(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, FAILED]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([]), encoding="utf-8")
        procedures = project.procedures(answer_steps(False, "checks"), inputs=("issue",), stops=answer_stops("checks"))
        self.assertEqual(project.deliver(procedures).returncode, 3)
        (run,) = project.runs()
        path = project.tmp / "answer.txt"
        path.write_text(ANSWER, encoding="utf-8")
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(path))
        answered = subprocess.run(argv, capture_output=True, timeout=120, **options)
        self.assertEqual(json.loads(answered.stdout)["end"], "unread-answer", answered.stdout + answered.stderr)
        entered = len([e for e in project.events(run) if e["event"] == "step_entered"])

        plain = project.deliver(procedures)

        self.assertEqual(plain.returncode, 3, plain.stdout + plain.stderr)
        self.assertEqual(json.loads(plain.stdout)["end"], "checks")
        events = project.events(run)
        self.assertGreater(len([e for e in events if e["event"] == "step_entered"]), entered)
        self.assertEqual([e["event"] for e in events if e["event"] == "answer_unread"], ["answer_unread"])

    def test_a_retry_after_an_answered_continue_that_died_makes_the_unread_check_too(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, FAILED]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([]), encoding="utf-8")
        procedures = project.procedures(answer_steps(False, "checks"), inputs=("issue",), stops=answer_stops("checks"))
        self.assertEqual(project.deliver(procedures).returncode, 3)
        (run,) = project.runs()
        engine_ledger.append_event(run, {"event": "run_continued", "at": NOW, "step": "review", "visit": 1,
                                         "answer": ANSWER})  # the engine died right after recording the answer
        entered = len([e for e in project.events(run) if e["event"] == "step_entered"])

        plain = project.deliver(procedures)

        self.assertEqual(plain.returncode, 3, plain.stdout + plain.stderr)
        line = json.loads(plain.stdout)
        self.assertEqual(line["end"], "unread-answer", plain.stdout)
        self.assertTrue(line["detail"].endswith("Your instruction at the stop checks was not read by any step."))
        events = project.events(run)
        self.assertEqual(len([e for e in events if e["event"] == "step_entered"]), entered)
        self.assertEqual([e["event"] for e in events if e["event"] == "answer_unread"], ["answer_unread"])

    def test_an_answered_continue_whose_first_step_is_a_call_over_no_item_stops_unread_when_nothing_reads(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, FAILED]), encoding="utf-8")
        steps = [
            {"id": "list", "stage": "setup", "kind": "command", "holds": "run", "command": "standin-json",
             "on": {"ok": "fan", "failed": "needs-owner", "refused": "needs-owner"}},
            {"id": "fan", "stage": "landing", "kind": "call", "holds": "run", "procedure": "fan-child",
             "in": ["list.argv"], "each": "list.argv", "parallel": 1,
             "on": {"done": "review", "child-stop": "needs-owner"}},
            {"id": "review", "stage": "setup", "kind": "command", "command": "standin-review-seq", "holds": "run",
             "in": ["run.issue"], "on": {"ok": "done", "failed": "checks", "refused": "checks"}}]
        reader = {"id": "work", "stage": "building", "kind": "command", "holds": "run", "command": "standin-stamp",
                  "in": ["run.item", "run.answers"], "on": {"ok": "done", "failed": "child-stop", "refused": "child-stop"}}
        children = {"fan-child": {"steps": [reader], "inputs": ["issue", "item", "answers"],
                                  "stops": {"child-stop": {"need": "retry", "reenter": "work"}}}}
        procedures = project.procedures(steps, inputs=("issue",), children=children,
                                        stops={"checks": {"need": "owner-decision", "reenter": "fan"},
                                               "needs-owner": {"need": "owner-decision", "reenter": "list"}})
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        self.assertEqual(json.loads(first.stdout)["end"], "checks", first.stdout)
        (run,) = project.runs()
        entered = len([e for e in project.events(run) if e["event"] == "step_entered"])
        path = project.tmp / "answer.txt"
        path.write_text(ANSWER, encoding="utf-8")
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(path))

        answered = subprocess.run(argv, capture_output=True, timeout=120, **options)

        self.assertEqual(json.loads(answered.stdout)["end"], "unread-answer", answered.stdout + answered.stderr)
        self.assertEqual(len([e for e in project.events(run) if e["event"] == "step_entered"]), entered)
        self.assertEqual(len(project.runs()), 1)

    def test_a_call_over_no_item_after_a_readerless_command_stops_unread_before_the_step_that_follows_it(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, FAILED]), encoding="utf-8")
        steps = [
            {"id": "list", "stage": "setup", "kind": "command", "holds": "run", "command": "standin-json",
             "on": {"ok": "fan", "failed": "needs-owner", "refused": "needs-owner"}},
            {"id": "fan", "stage": "landing", "kind": "call", "holds": "run", "procedure": "fan-child",
             "in": ["list.argv"], "each": "list.argv", "parallel": 1,
             "on": {"done": "review", "child-stop": "needs-owner"}},
            {"id": "review", "stage": "setup", "kind": "command", "command": "standin-review-seq", "holds": "run",
             "in": ["run.issue"], "on": {"ok": "done", "failed": "checks", "refused": "checks"}}]
        reader = {"id": "work", "stage": "building", "kind": "command", "holds": "run", "command": "standin-stamp",
                  "in": ["run.item", "run.answers"], "on": {"ok": "done", "failed": "child-stop", "refused": "child-stop"}}
        children = {"fan-child": {"steps": [reader], "inputs": ["issue", "item", "answers"],
                                  "stops": {"child-stop": {"need": "retry", "reenter": "work"}}}}
        procedures = project.procedures(steps, inputs=("issue",), children=children,
                                        stops={"checks": {"need": "owner-decision", "reenter": "list"},
                                               "needs-owner": {"need": "owner-decision", "reenter": "list"}})
        first = project.deliver(procedures)
        self.assertEqual(json.loads(first.stdout)["end"], "checks", first.stdout + first.stderr)
        (run,) = project.runs()
        before = len(project.events(run))
        path = project.tmp / "answer.txt"
        path.write_text(ANSWER, encoding="utf-8")
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(path))

        answered = subprocess.run(argv, capture_output=True, timeout=120, **options)

        line = json.loads(answered.stdout)
        self.assertEqual((line["end"], line["need"]), ("unread-answer", "owner-decision"), answered.stdout)
        events = project.events(run)[before:]
        self.assertEqual([e["step"] for e in events if e["event"] == "step_entered"], ["list"])
        self.assertEqual(events[-1]["step"], "fan")
        self.assertEqual([e["stop"] for e in events if e["event"] == "answer_unread"], ["checks"])
        self.assertEqual(len(project.runs()), 1)

    def test_an_unread_answer_shows_in_the_event_the_result_line_and_the_consoles_run_line(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, FAILED]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([]), encoding="utf-8")
        procedures = project.procedures(answer_steps(False, "checks"), inputs=("issue",), stops=answer_stops("checks"))
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        (run,) = project.runs()
        shown = console_runs.engine_entry(engine_ledger.fold(engine_ledger.read_run(run), project.events(run), lambda pid, started: False), None)
        self.assertIsNone(shown["unread"])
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
        self.assertEqual(entry["unread"], "an answer given to it was not taken up")
        self.assertNotIn("an answer given to it was not taken up", entry["text"])
        self.assertTrue(entry["text"].startswith("its manager is working on it"), entry["text"])


if __name__ == "__main__":
    unittest.main()
