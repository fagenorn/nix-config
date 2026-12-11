"""Contract tests for the round stops of `engine deliver`: a stop declaring `round` is continued by the
engine itself, and the rounds it has recorded reach the steps that declare the ledger input `rounds`.

Every set is a toy procedure over the stand-in project commands of tests/test_engine_deliver_on_dotnet.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence
from unittest import mock

from agent_tools.delivery import (engine_graders, engine_housekeeping, engine_ledger, engine_rounds, engine_runs,
                                  engine_shell)
from agent_tools.system import forge_api
from tests.engine_procedure_copies import PROCEDURES
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_deliver_on_dotnet import EngineProject, run_continued, step

TIER = "integration"  # every case runs `engine deliver` against the stand-in command

setUpModule = install_platform_manifest_in_environ

F1 = {"severity": "major", "summary": "the first gap"}
F2 = {"severity": "major", "summary": "the second gap"}
OK = {"stdout": json.dumps({"verdict": "ok"}), "exit": 0}


def review(verdict: str, *findings: dict) -> dict:
    return {"stdout": json.dumps({"verdict": "ok", "decision": verdict, "findings": list(findings)}),
            "exit": 0}


def toy_steps() -> list[dict]:
    return [
        {"id": "fix", "stage": "setup", "kind": "command", "command": "standin-fix-seq",
         "holds": "run", "in": ["run.rounds"],
         "on": {"ok": "review", "failed": "held", "refused": "held"}},
        {"id": "review", "stage": "setup", "kind": "command", "command": "standin-review-seq",
         "holds": "run", "in": ["run.issue"], "max_visits": 1,
         "on": {"ok": "settled", "failed": "held", "refused": "held", "exhausted": "held"}},
        {"id": "settled", "stage": "setup", "kind": "decide", "grader": "toy-tally",
         "holds": "run", "in": ["review.decision"], "on": {"accept": "done", "revise": "again"}}]


def toy_stops(round_: object = "review.findings") -> dict:
    return {"again": {"need": "nothing", "reenter": "fix", "round": round_},
            "held": {"need": "owner-decision", "reenter": "fix"}}


def arrange(project: EngineProject, fix: list[dict] | None = None, round_: object = "review.findings",
            reviews: list[dict] | None = None) -> Path:
    (project.tmp / "review-seq.json").write_text(json.dumps(
        reviews or [review("revise", F1), review("revise", F2), review("approve")]), encoding="utf-8")
    (project.tmp / "fix-seq.json").write_text(json.dumps(fix or [OK]), encoding="utf-8")
    return project.procedures(toy_steps(), inputs=("issue", "rounds"), stops=toy_stops(round_))


def check(project: EngineProject, procedures: Path) -> subprocess.CompletedProcess:
    argv, options = project.command("check", "--procedures", str(procedures))
    return subprocess.run(argv, capture_output=True, timeout=120, **options)


def of_kind(events: list[dict], kind: str) -> list[dict]:
    return [e for e in events if e["event"] == kind]


class RoundTest(unittest.TestCase):
    def test_a_round_stop_rewinds_to_its_reenter_step_with_the_rounds_until_the_review_is_clean(self):
        project = EngineProject(self)
        procedures = arrange(project)
        checked = check(project, procedures)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        (run,) = project.runs()
        events = project.events(run)
        rounds = of_kind(events, "review_round")
        self.assertEqual([(e["stop"], e["findings"]) for e in rounds], [("again", [F1]), ("again", [F2])])
        continued = run_continued(events)
        self.assertEqual([e["step"] for e in continued], ["fix", "fix"])
        for one in continued:
            self.assertEqual(events[events.index(one) - 1]["event"], "review_round")
        self.assertEqual(of_kind(events, "stop_reached"), [])
        self.assertEqual([json.loads(argv[-1]) for argv in project.argvs("fix-seq")],
                         [[], [{"round": 1, "findings": [F1]}],
                          [{"round": 1, "findings": [F1]}, {"round": 2, "findings": [F2]}]])
        self.assertEqual(engine_ledger.read_run(run)["inputs"], {"issue": 1512})

    def test_a_round_recorded_before_a_kill_is_recorded_once_and_counts_only_once_continued(self):
        project = EngineProject(self)
        procedures = arrange(project, fix=[OK, {**OK, "sleep": 120}, OK])
        self.assertEqual(check(project, procedures).returncode, 0)
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process = subprocess.Popen(argv, start_new_session=True, **options)
        try:
            deadline = time.monotonic() + 60
            # The stand-in logs a call as it starts, so the sleeping answer is consumed once two fixes are logged.
            while len(project.argvs("fix-seq")) < 2:
                self.assertLess(time.monotonic(), deadline, "the second fix never started")
                time.sleep(0.05)
        finally:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
        (run,) = project.runs()
        lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
        first = next(i for i, line in enumerate(lines) if json.loads(line)["event"] == "review_round")
        (run / "events.jsonl").write_text("".join(lines[:first + 1]), encoding="utf-8")
        procedure = json.loads((run / "procedure" / "deliver.json").read_text(encoding="utf-8"))
        self.assertEqual(engine_rounds.run_inputs(run, procedure, engine_ledger.read_run(run)["inputs"])["rounds"], [])
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        events = project.events(run)
        once = [i for i, e in enumerate(events) if e["event"] == "review_round" and e["findings"] == [F1]]
        self.assertEqual(len(once), 1)
        self.assertEqual((events[once[0] + 1]["event"], events[once[0] + 1]["step"]), ("run_continued", "fix"))
        self.assertEqual(len(of_kind(events, "review_round")), 2)

    def test_a_round_recorded_before_a_kill_and_a_stray_sweep_is_recorded_once(self):
        project = EngineProject(self)
        procedures = arrange(project, fix=[OK, {**OK, "sleep": 120}, OK])
        self.assertEqual(check(project, procedures).returncode, 0)
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process = subprocess.Popen(argv, start_new_session=True, **options)
        try:
            deadline = time.monotonic() + 60
            while len(project.argvs("fix-seq")) < 2:
                self.assertLess(time.monotonic(), deadline, "the second fix never started")
                time.sleep(0.05)
        finally:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
        (run,) = project.runs()
        lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
        first = next(i for i, line in enumerate(lines) if json.loads(line)["event"] == "review_round")
        (run / "events.jsonl").write_text("".join(lines[:first + 1]), encoding="utf-8")
        launched = [e for e in project.events(run) if e["event"] == "process_started"][-1]
        engine_ledger.append_event(run, {"event": "process_stopped", "at": "2026-11-29T00:00:00Z",
                                         "step": launched["step"], "visit": launched["visit"], "cause": "stray",
                                         "ended": [4242]})
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        events = project.events(run)
        once = [i for i, e in enumerate(events) if e["event"] == "review_round" and e["findings"] == [F1]]
        self.assertEqual(len(once), 1)
        after = [e for e in events[once[0] + 1:] if e["event"] != "process_stopped"][0]
        self.assertEqual((after["event"], after["step"]), ("run_continued", "fix"))
        self.assertEqual(len(of_kind(events, "review_round")), 2)

    def test_a_round_member_holding_non_objects_records_only_its_objects_and_never_faults(self):
        project = EngineProject(self)
        loose = {"stdout": json.dumps({"verdict": "ok", "decision": "revise", "findings": ["a gap", 3, F1]}),
                 "exit": 0}
        procedures = arrange(project, reviews=[loose, review("approve")])
        self.assertEqual(check(project, procedures).returncode, 0)
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        (run,) = project.runs()
        self.assertEqual([e["findings"] for e in of_kind(project.events(run), "review_round")], [[F1]])

    def test_a_child_procedure_gets_its_own_rounds(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps(
            [review("revise", F1), review("revise", F2), review("approve")]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([OK]), encoding="utf-8")
        call = {"id": "call", "stage": "setup", "kind": "call", "procedure": "inner", "holds": "run",
                "on": {"done": "done", "held": "needs-owner"}}
        procedures = project.procedures(
            [call], children={"inner": {"steps": toy_steps(), "inputs": ("issue", "rounds"),
                                        "stops": toy_stops()}})
        checked = check(project, procedures)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        runs = {engine_ledger.read_run(run).get("parent"): run for run in project.runs()}
        child, root = runs[next(key for key in runs if key is not None)], runs[None]
        self.assertEqual([e["findings"] for e in of_kind(project.events(child), "review_round")],
                         [[F1], [F2]])
        self.assertEqual(of_kind(project.events(root), "review_round"), [])
        self.assertEqual(engine_ledger.read_run(child)["inputs"], {"issue": 1512})
        self.assertEqual([json.loads(argv[-1]) for argv in project.argvs("fix-seq")][-1],
                         [{"round": 1, "findings": [F1]}, {"round": 2, "findings": [F2]}])

    def test_procedure_check_leaves_a_round_stop_out_of_the_parent_calls_outcomes(self):
        project = EngineProject(self)
        call = {"id": "call", "stage": "setup", "kind": "call", "procedure": "inner", "holds": "run",
                "on": {"done": "done", "held": "needs-owner"}}
        procedures = project.procedures(
            [call], children={"inner": {"steps": toy_steps(), "inputs": ("issue", "rounds"),
                                        "stops": toy_stops()}})
        checked = check(project, procedures)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_procedure_check_refuses_a_round_stop_naming_no_step(self):
        project = EngineProject(self)
        for round_ in ("nostep.findings", 3):
            with self.subTest(round=round_):
                checked = check(project, arrange(project, round_=round_))
                self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                self.assertEqual([r["defect"] for r in json.loads(checked.stdout)["refusals"]],
                                 ["invalid_field"])


ANSWER = "Keep the shell call; the contract requires it.\n"
FAILED = {"stdout": json.dumps({"verdict": "failed"}), "exit": 0}
ELSEWHERE = "elsewhere"


def answer_steps(reads: bool = True, stop: str = "direct-review", fix: str = "fix") -> list[dict]:
    """The toy of an answered stop: `review` fails to the stop, and `fix` (reading `run.answers`) ends the run."""
    return [
        {"id": "review", "stage": "setup", "kind": "command", "command": "standin-review-seq",
         "holds": "run", "in": ["run.issue"], "on": {"ok": fix, "failed": stop, "refused": stop}},
        {"id": "fix", "stage": "setup", "kind": "command", "command": "standin-fix-seq", "holds": "run",
         "in": ["run.answers"] if reads else ["run.issue"],
         "on": {"ok": "done", "failed": stop, "refused": stop}}]


def answer_stops(*names: str, need: str = "owner-decision") -> dict:
    return {name: {"need": need, "reenter": "review"} for name in names or ("direct-review",)}


class LastDecisiveTest(unittest.TestCase):
    def test_last_decisive_skips_migrations_and_process_stopped(self):
        stop = {"event": "stop_reached"}
        self.assertIs(engine_ledger.last_decisive(
            [stop, {"event": "process_stopped"}, {"event": "procedure_migrated"}]), stop)
        self.assertIs(engine_ledger.last_decisive(
            [{"event": "procedure_reentered"}, stop, {"event": "procedure_reentered"}]), stop)
        self.assertIsNone(engine_ledger.last_decisive([{"event": "process_stopped"}]))
        self.assertIsNone(engine_ledger.last_decisive([]))

    def test_last_decisive_skips_a_host_build_wait_but_not_another_wait(self):
        stop = {"event": "stop_reached"}
        self.assertIs(engine_ledger.last_decisive(
            [stop, {"event": "wait_started", "wait": "host-build"}, {"event": "wait_ended", "wait": "host-build"}]), stop)
        other = {"event": "wait_ended", "wait": "host-slot"}
        self.assertIs(engine_ledger.last_decisive([stop, other]), other)


class RouteReadsTest(unittest.TestCase):
    @staticmethod
    def command(step_id: str, target: str, reads: bool = False) -> dict:
        return {"id": step_id, "stage": "setup", "kind": "command", "command": "c", "holds": "run",
                "in": ["run.answers"] if reads else ["run.issue"], "on": {"ok": target}}

    def test_a_route_of_steps_none_of_which_reads_the_answer_has_no_reader(self):
        procedure = {"steps": answer_steps(False, "checks"), "stops": answer_stops("checks")}

        self.assertFalse(engine_rounds.route_reads(Path("/nonexistent"), procedure, "review"))

    def test_a_route_through_a_step_that_lists_run_answers_has_a_reader(self):
        procedure = {"steps": answer_steps(True, "checks"), "stops": answer_stops("checks")}

        self.assertTrue(engine_rounds.route_reads(Path("/nonexistent"), procedure, "review"))

    def test_a_route_that_starts_after_the_reader_has_no_reader(self):
        steps = [self.command("a", "b", reads=True), self.command("b", "done")]

        self.assertFalse(engine_rounds.route_reads(Path("/nonexistent"), {"steps": steps, "stops": {}}, "b"))

    def test_an_agent_step_is_a_reader(self):
        agent = {"id": "a", "stage": "setup", "kind": "agent", "holds": "run", "in": ["run.issue"], "on": {}}

        self.assertTrue(engine_rounds.route_reads(Path("/nonexistent"), {"steps": [agent], "stops": {}}, "a"))

    def test_the_shipped_default_route_reads_through_the_build_call(self):
        default = json.loads((PROCEDURES / "default.json").read_text(encoding="utf-8"))

        self.assertTrue(engine_rounds.route_reads(PROCEDURES, default, "route"))

    def test_a_round_stop_re_enters_its_step_so_the_route_goes_on_through_it(self):
        stops = {"round": {"need": "nothing", "reenter": "fix", "round": "a.findings"},
                 "plain": {"need": "owner-decision", "reenter": "fix"}}
        fix = self.command("fix", "done", reads=True)
        first = {**self.command("a", "round"), "on": {"failed": "round", "ok": "done"}}
        elsewhere = {**self.command("a", "plain"), "on": {"failed": "plain"}}

        self.assertTrue(engine_rounds.route_reads(Path("/nonexistent"), {"steps": [first, fix], "stops": stops}, "a"))
        self.assertFalse(engine_rounds.route_reads(
            Path("/nonexistent"), {"steps": [elsewhere, fix], "stops": stops}, "a"))

    def test_a_pending_call_over_no_item_launches_no_child_and_takes_its_done_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            call = {"id": "call", "stage": "setup", "kind": "call", "procedure": "inner", "holds": "run",
                    "each": "run.issue", "in": ["run.issue"], "on": {"done": "after", "child-stop": "other"}}
            steps = [call, self.command("after", "done"), self.command("other", "done", reads=True)]
            parent = {"steps": steps, "stops": {}}
            reader = {"id": "one", "stage": "setup", "kind": "agent", "holds": "run", "in": ["run.issue"], "on": {}}
            (directory / "inner.json").write_text(json.dumps({"steps": [reader], "stops": {}}), encoding="utf-8")

            self.assertTrue(engine_rounds.route_reads(directory, parent, "call"))
            self.assertFalse(engine_rounds.route_reads(directory, parent, "call", no_items=True))
            steps[1] = self.command("after", "done", reads=True)
            self.assertTrue(engine_rounds.route_reads(directory, parent, "call", no_items=True))

    def test_a_called_child_counts_only_when_one_of_its_steps_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            call = {"id": "call", "stage": "setup", "kind": "call", "procedure": "inner", "holds": "run",
                    "on": {"done": "done"}}
            parent = {"steps": [call], "stops": {}}
            inner = {"steps": [self.command("one", "two"), self.command("two", "done")], "stops": {}}
            (directory / "inner.json").write_text(json.dumps(inner), encoding="utf-8")
            self.assertFalse(engine_rounds.route_reads(directory, parent, "call"))
            inner["steps"][1] = {"id": "two", "stage": "setup", "kind": "agent", "holds": "run",
                                 "in": ["run.issue"], "on": {"done": "done"}}
            (directory / "inner.json").write_text(json.dumps(inner), encoding="utf-8")

            self.assertTrue(engine_rounds.route_reads(directory, parent, "call"))


class AnswerTest(unittest.TestCase):
    def arrange(self, project: EngineProject, reviews: list[dict] | None = None, *, reads: bool = True,
                stop: str = "direct-review", need: str = "owner-decision") -> Path:
        (project.tmp / "review-seq.json").write_text(json.dumps(reviews or [FAILED, OK]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([OK]), encoding="utf-8")
        procedures = project.procedures(
            answer_steps(reads, stop), inputs=("issue", "answers") if reads else ("issue",),
            stops=answer_stops(stop, need=need))
        checked = check(project, procedures)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        return procedures

    def write(self, project: EngineProject, text: str, name: str = "answer.txt") -> Path:
        path = project.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def answered(self, project: EngineProject, procedures: Path, path: Path) -> subprocess.CompletedProcess:
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(path))
        return subprocess.run(argv, capture_output=True, timeout=120, **options)

    def stopped(self, project: EngineProject, procedures: Path) -> Path:
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        self.assertEqual(json.loads(first.stdout)["end"], "direct-review")
        (run,) = project.runs()
        return run

    def fix_answers(self, project: EngineProject) -> list:
        return [json.loads(argv[-1]) for argv in project.argvs("fix-seq")]

    def test_an_answer_to_a_direct_review_stop_is_recorded_and_given_to_the_next_step(self):
        project = EngineProject(self)
        procedures = self.arrange(project)
        run = self.stopped(project, procedures)

        done = self.answered(project, procedures, self.write(project, ANSWER))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        events = project.events(run)
        (continued,) = run_continued(events)
        self.assertEqual(continued["answer"], ANSWER)
        self.assertEqual(events[events.index(continued) - 1]["event"], "stop_reached")
        self.assertEqual(events[events.index(continued) - 1]["stop"], "direct-review")
        self.assertEqual(self.fix_answers(project),
                         [[{"stop": "direct-review", "text": ANSWER, "named": []}]])

    def test_a_command_that_receives_the_answer_reads_it_and_the_run_is_not_reported_unread(self):
        project = EngineProject(self)
        procedures = self.arrange(project)
        run = self.stopped(project, procedures)

        done = self.answered(project, procedures, self.write(project, ANSWER))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("not read", json.loads(done.stdout)["detail"])
        events = project.events(run)
        self.assertEqual([e for e in events if e["event"] == "answer_unread"], [])
        started = [e for e in events if e["event"] == "process_started"]
        self.assertEqual([(e["step"], e.get("answered")) for e in started if e["step"] == "fix"], [("fix", True)])
        self.assertEqual([e.get("answered") for e in started if e["step"] == "review"], [None, None])

    def test_an_answer_is_refused_unless_the_open_run_stopped_at_a_stop_that_needs_a_decision(self):
        def everything(project: EngineProject) -> list:
            return [(run.name, project.events(run)) for run in project.runs()]

        def no_run(project: EngineProject) -> tuple[Path, Path]:
            return self.arrange(project), self.write(project, ANSWER)

        def retry_stop(project: EngineProject) -> tuple[Path, Path]:
            procedures = self.arrange(project, stop=ELSEWHERE, need="retry")
            self.stopped_at(project, procedures, ELSEWHERE)
            return procedures, self.write(project, ANSWER)

        def blank(project: EngineProject) -> tuple[Path, Path]:
            procedures = self.arrange(project)
            self.stopped(project, procedures)
            return procedures, self.write(project, " \n\t")

        def missing(project: EngineProject) -> tuple[Path, Path]:
            procedures = self.arrange(project)
            self.stopped(project, procedures)
            return procedures, project.tmp / "absent.txt"

        for name, setup in (("no run yet", no_run), ("a retry stop", retry_stop), ("an empty file", blank),
                            ("a missing file", missing)):
            with self.subTest(name):
                project = EngineProject(self)
                procedures, path = setup(project)
                before = everything(project)

                refused = self.answered(project, procedures, path)

                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertEqual(refused.stdout, "")
                self.assertEqual(everything(project), before)

    def test_an_answer_is_taken_at_a_decision_stop_of_a_procedure_that_declares_no_answers_input(self):
        project = EngineProject(self)
        procedures = self.arrange(project, reads=False)
        run = self.stopped(project, procedures)

        done = self.answered(project, procedures, self.write(project, ANSWER))

        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)  # no step reads it: stops at unread-answer
        self.assertEqual(json.loads(done.stdout)["end"], "unread-answer")
        (continued,) = run_continued(project.events(run))
        self.assertEqual(continued["answer"], ANSWER)

    def stopped_at(self, project: EngineProject, procedures: Path, name: str) -> Path:
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        self.assertEqual(json.loads(first.stdout)["end"], name)
        return project.runs()[0]

    def test_an_answered_continue_cut_after_its_append_is_not_answered_again(self):
        project = EngineProject(self)
        procedures = self.arrange(project)
        run = self.stopped(project, procedures)
        engine_ledger.append_event(run, {"event": "run_continued", "at": "2026-11-28T00:00:00Z",
                                         "step": "review", "visit": 1, "answer": "A"})
        before = project.events(run)

        again = self.answered(project, procedures, self.write(project, "B", "second.txt"))

        self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
        self.assertEqual(project.events(run), before)
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        self.assertEqual(self.fix_answers(project), [[{"stop": "direct-review", "text": "A", "named": []}]])

    def test_an_answer_to_a_stop_a_stray_sweep_followed_is_recorded_and_given_to_the_next_step(self):
        project = EngineProject(self)
        procedures = self.arrange(project)
        run = self.stopped(project, procedures)
        last = [e for e in project.events(run) if e["event"] == "process_started"][-1]
        engine_ledger.append_event(run, {"event": "process_stopped", "at": "2026-11-29T00:00:00Z",
                                         "step": last["step"], "visit": last["visit"], "cause": "stray",
                                         "ended": [4242]})

        done = self.answered(project, procedures, self.write(project, ANSWER))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        self.assertEqual(self.fix_answers(project), [[{"stop": "direct-review", "text": ANSWER, "named": []}]])

    def test_an_answer_to_a_stop_a_migration_followed_is_recorded_and_given_to_the_next_step(self):
        project = EngineProject(self)
        procedures = self.arrange(project)
        run = self.stopped(project, procedures)
        digest = hashlib.sha256((run / "procedure/SHA256SUMS").read_bytes()).hexdigest()
        engine_ledger.append_event(run, {"event": "procedure_migrated", "at": "2026-11-29T00:00:00Z",
                                         "from": "0" * 64, "to": digest, "changed": []})

        done = self.answered(project, procedures, self.write(project, ANSWER))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        self.assertEqual(self.fix_answers(project), [[{"stop": "direct-review", "text": ANSWER, "named": []}]])

    def test_an_answer_to_a_stop_a_migration_cut_between_its_renames_followed_is_recorded(self):
        project = EngineProject(self)
        procedures = self.arrange(project)
        run = self.stopped(project, procedures)
        archived = hashlib.sha256((run / "procedure/SHA256SUMS").read_bytes()).hexdigest()
        extended = project.tmp / "extended"
        shutil.copytree(procedures, extended)
        (extended / "note.md").write_text("a note\n", encoding="utf-8")
        engine_ledger.copy_procedures(extended, run / ".procedure-next")
        engine_ledger.append_event(run, {
            "event": "procedure_migrated", "at": "2026-11-29T00:00:00Z", "from": archived,
            "to": hashlib.sha256((run / ".procedure-next/SHA256SUMS").read_bytes()).hexdigest(), "changed": []})
        (run / "procedure").rename(run / f"procedure-{archived}")  # the kill came here: no `procedure/` at all

        done = self.answered(project, procedures, self.write(project, ANSWER))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        self.assertEqual(self.fix_answers(project), [[{"stop": "direct-review", "text": ANSWER, "named": []}]])
        self.assertTrue((run / "procedure/note.md").is_file())

    def test_two_answers_reach_the_next_step_in_order(self):
        project = EngineProject(self)
        procedures = self.arrange(project, reviews=[FAILED, FAILED, OK])
        self.stopped(project, procedures)

        again = self.answered(project, procedures, self.write(project, "A", "first.txt"))
        self.assertEqual(again.returncode, 3, again.stdout + again.stderr)
        done = self.answered(project, procedures, self.write(project, "B", "second.txt"))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([[one["text"] for one in answers] for answers in self.fix_answers(project)],
                         [["A", "B"]])

    def test_a_child_run_reads_the_answers_of_its_root_run(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, OK]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([OK]), encoding="utf-8")
        call = {"id": "call", "stage": "setup", "kind": "call", "procedure": "inner", "holds": "run",
                "on": {"done": "done", "direct-review": "direct-review"}}
        procedures = project.procedures(
            [call], stops={"direct-review": {"need": "owner-decision", "reenter": "call"}},
            children={"inner": {"steps": answer_steps(), "inputs": ("issue", "answers"),
                                "stops": answer_stops()}})
        checked = check(project, procedures)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)

        done = self.answered(project, procedures, self.write(project, ANSWER))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.fix_answers(project),
                         [[{"stop": "direct-review", "text": ANSWER, "named": []}]])


class NotAnswerableTest(unittest.TestCase):
    """A stop the procedure declares `"answerable": false` is recorded so and takes no `--answer` (issue 2331)."""

    INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
    STOP = {"event": "stop_reached", "at": "2026-12-02T00:00:00Z", "step": "start", "stop": "dirty",
            "need": "owner-decision"}

    def seeded(self, **members) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="not-answerable-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="default", procedures_dir=PROCEDURES, platform_revision="revision",
            host="host", inputs=self.INPUTS, now=datetime(2026, 12, 2, tzinfo=timezone.utc), token="abcd",
            root=tmp / "default")
        engine_ledger.append_event(run, {**self.STOP, **members})
        return run

    def test_a_declared_stop_records_answerable_false_and_refuses_the_answer(self):
        project = EngineProject(self)
        (project.tmp / "review-seq.json").write_text(json.dumps([FAILED, OK]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([OK]), encoding="utf-8")
        procedures = project.procedures(
            answer_steps(True, "dirty"), inputs=("issue", "answers"),
            stops={"dirty": {**answer_stops("dirty")["dirty"], "answerable": False}})
        checked = check(project, procedures)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

        first = project.deliver(procedures)

        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        line = json.loads(first.stdout)
        self.assertEqual((line["end"], line["need"], line["answerable"]), ("dirty", "owner-decision", False))
        (run,) = project.runs()
        (last,) = of_kind(project.events(run), "stop_reached")
        self.assertIs(last["answerable"], False)
        before = (run / "events.jsonl").read_bytes()
        (project.tmp / "answer.txt").write_text(ANSWER, encoding="utf-8")
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(project.tmp / "answer.txt"))

        refused = subprocess.run(argv, capture_output=True, timeout=120, **options)

        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("takes no answer", refused.stderr)
        self.assertEqual((run / "events.jsonl").read_bytes(), before)

    def test_an_answer_at_a_stop_recorded_not_answerable_is_refused_and_nothing_is_written(self):
        run = self.seeded(answerable=False)
        before = (run / "events.jsonl").read_bytes()

        with self.assertRaises(engine_runs.Refused) as refused:
            engine_rounds.refuse_answer([run], None)

        self.assertIn("takes no answer", str(refused.exception))
        self.assertEqual((run / "events.jsonl").read_bytes(), before)

    def test_a_stop_without_the_member_still_takes_an_answer(self):
        run = self.seeded()

        self.assertIsNone(engine_rounds.refuse_answer([run], None))

    def test_a_not_answerable_stop_is_never_repeated(self):
        stop = {"event": "stop_reached", "step": "build", "stop": "slice-conflict", "need": "owner-decision"}
        ledger = [stop, stop]

        self.assertTrue(engine_rounds.repeated_stop(ledger, "slice-conflict", "owner-decision", [], "build"))
        self.assertFalse(engine_rounds.repeated_stop(ledger, "slice-conflict", "owner-decision", [], "build",
                                                     answerable=False))

    def test_a_request_at_a_declared_stop_records_no_answerable(self):
        run = self.seeded()

        code, line = engine_shell._record_stop(run, "start", "dirty", "owner-decision", "d", True, answerable=False)

        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "stopped-by-request"))
        self.assertNotIn("answerable", line)
        last = engine_ledger.replay(run / "events.jsonl")[-1]
        self.assertEqual(last["stop"], "stopped-by-request")
        self.assertNotIn("answerable", last)


class DecideRouteAnswerTest(unittest.TestCase):
    """`refuse_answer` reads the stop's recorded need, not the steps the stop re-enters or the branches they take."""

    def refused(self, need: str) -> engine_runs.Refused | None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "events.jsonl").touch()
            engine_ledger.append_event(run, {"event": "stop_reached", "at": AT, "step": "pick", "stop": "held",
                                             "need": need})
            try:
                engine_rounds.refuse_answer([run], None)
            except engine_runs.Refused as error:
                return error
            return None

    def test_a_stop_that_needs_a_decision_takes_the_answer_whatever_its_branches_receive(self):
        self.assertIsNone(self.refused("owner-decision"))

    def test_a_stop_that_needs_something_else_refuses_it(self):
        for need in ("retry", "nothing", "owner-look"):
            with self.subTest(need=need):
                self.assertIn("needs your decision", str(self.refused(need)))


AT = "2026-11-28T00:00:00Z"


class VisibleRoundsTest(unittest.TestCase):
    """What a decision sees of `rounds` depends on where the walk is: the continues recorded so far."""

    def rounds_after(self, *events: dict) -> list[dict]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        run = Path(directory.name)
        (run / "events.jsonl").touch()
        for event in events:
            engine_ledger.append_event(run, {"at": AT, **event})
        return engine_rounds.run_inputs(run, {"inputs": ["rounds"]}, {})["rounds"]

    @staticmethod
    def entered(step: str, visit: int) -> dict:
        return {"event": "step_entered", "step": step, "visit": visit, "stage": "setup"}

    @staticmethod
    def round_(*findings: dict) -> dict:
        return {"event": "review_round", "stop": "again", "findings": list(findings)}

    @staticmethod
    def continued(step: str, visit: int) -> dict:
        return {"event": "run_continued", "step": step, "visit": visit}

    def test_a_rewind_to_a_step_before_the_loop_ends_the_rounds_it_discards_and_only_for_what_follows(self):
        rounds = self.rounds_after(
            self.entered("preflight", 1), self.entered("fix", 1), self.round_(F1), self.continued("fix", 1),
            self.entered("fix", 2), self.round_(F2), self.continued("fix", 2), self.entered("fix", 3),
            self.continued("preflight", 1), self.entered("preflight", 2), self.entered("fix", 4),
            self.round_(F1), self.continued("fix", 4), self.entered("fix", 5), self.round_(F2))
        seen = [engine_graders.visible_rounds(rounds, continues) for continues in range(6)]
        first, second = {"round": 1, "findings": [F1]}, {"round": 2, "findings": [F2]}

        self.assertEqual(seen[:5], [[], [first], [first, second], [], [first]])
        self.assertEqual(seen[5], [first])  # the round of the last, unrecorded continue is not one

    def test_a_continue_to_a_step_inside_the_loop_keeps_its_rounds(self):
        rounds = self.rounds_after(
            self.entered("preflight", 1), self.entered("fix", 1), self.round_(F1), self.continued("fix", 1),
            self.entered("fix", 2), self.continued("fix", 2), self.entered("fix", 3), self.continued("preflight", 1))
        self.assertEqual([engine_graders.visible_rounds(rounds, n) for n in (2, 3)],
                         [[{"round": 1, "findings": [F1]}], []])
        kept = self.rounds_after(self.entered("fix", 1), self.round_(F1), self.continued("fix", 1),
                                 self.entered("fix", 2), self.continued("fix", 2))
        self.assertEqual(engine_graders.visible_rounds(kept, 2), [{"round": 1, "findings": [F1]}])


def write_family(runs_root: Path, entries: Sequence[Sequence[tuple[str, dict]]]) -> list[Path]:
    """A root `deliver` run with one `call` event per entry and one child `direct` run per entry, under `runs_root`.

    Each entry is the `(step, result)` pairs its child run stores in order, each as the next visit of its step.
    Returns the child run directories; the caller patches `engine_ledger.runs_root` to `runs_root`."""
    procedures = runs_root.parent / "family-procedures"
    procedures.mkdir(parents=True, exist_ok=True)
    for name in ("deliver", "direct"):
        (procedures / f"{name}.json").write_text(json.dumps({"format": 1, "inputs": ["issue"], "stops": {},
                                                             "steps": []}), encoding="utf-8")

    def create(procedure: str, token: str, parent: str | None = None) -> Path:
        return engine_ledger.create_run(
            project="example/engine", issue=2292, procedure=procedure, procedures_dir=procedures,
            platform_revision="source", host="test", inputs={"issue": 2292},
            now=datetime(2026, 12, 5, tzinfo=timezone.utc), token=token, root=runs_root, parent=parent)

    root = create("deliver", "r000")
    children = []
    for number, results in enumerate(entries):
        child = create("direct", f"c{number:03d}", root.name)
        visits: dict[str, int] = {}
        for step_id, result in results:
            visits[step_id] = visits.get(step_id, 0) + 1
            engine_ledger.store_result(child, step=step_id, visit=visits[step_id], result=result, at=AT,
                                       wall_seconds=0, turns=0, tokens=dict(engine_shell.NO_TOKENS), spend_usd=0)
        engine_ledger.append_event(root, {"event": "call", "at": AT, "step": "direct-lane", "visit": 1,
                                          "child": child.name, "index": number, "items": len(entries)})
        children.append(child)
    return children


def proof(**texts: str) -> dict:
    """A `prove` result whose rows are the named tests, each with the given text digest."""
    return {"tests": [{"name": name, "passed": True, "seconds": 0, "text": text} for name, text in texts.items()]}


def answer(*documents: object) -> dict:
    return {"status": "done", "notes": "n", "tests": [], "documents": list(documents)}


class DocumentsFamilyTest(unittest.TestCase):
    """The `documents` input carries every entry's documentation, each stamped with its test's text."""

    def documents(self, *entries: Sequence[tuple[str, dict]]) -> list[dict]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        runs_root = Path(directory.name) / "runs"
        children = write_family(runs_root, entries)
        with mock.patch.object(engine_ledger, "runs_root", return_value=runs_root):
            return engine_rounds.run_inputs(children[-1], {"inputs": ["documents"]}, {})["documents"]

    def test_documents_of_every_entry_are_carried_and_a_later_one_wins(self):
        carried = self.documents(
            [(engine_rounds.PROVE_STEP, proof(A="a", B="b")),
             (engine_rounds.ANSWER_STEP, answer({"test": "A", "behaviour": "one"}, {"test": "B", "behaviour": "two"}))],
            [(engine_rounds.PROVE_STEP, proof(B="b2")),
             (engine_rounds.ANSWER_STEP, answer({"test": "B", "behaviour": "three"}))])

        self.assertEqual(carried, [{"test": "A", "behaviour": "one", "text": "a"},
                                   {"test": "B", "behaviour": "three", "text": "b2"}])

    def test_an_answer_that_documents_nothing_clears_nothing(self):
        carried = self.documents(
            [(engine_rounds.PROVE_STEP, proof(A="a", B="b")),
             (engine_rounds.ANSWER_STEP, answer({"test": "A", "behaviour": "one"}, {"test": "B", "behaviour": "two"}))],
            [(engine_rounds.PROVE_STEP, proof(C="c")), (engine_rounds.ANSWER_STEP, answer())])

        self.assertEqual(carried, [{"test": "A", "behaviour": "one", "text": "a"},
                                   {"test": "B", "behaviour": "two", "text": "b"}])

    def test_a_document_of_a_row_with_no_text_is_not_carried_to_a_later_entry(self):
        bare = {"tests": [{"name": "A", "passed": True, "seconds": 0}, {"name": "B", "passed": True, "seconds": 0}]}
        entries = [[(engine_rounds.PROVE_STEP, bare),
                    (engine_rounds.ANSWER_STEP, answer({"test": "A", "behaviour": "one"}, {"test": "B", "behaviour": "two"}))],
                   [(engine_rounds.PROVE_STEP, bare), (engine_rounds.ANSWER_STEP, answer({"test": "B", "behaviour": "three"}))],
                   [(engine_rounds.PROVE_STEP, bare)]]

        self.assertEqual(self.documents(*entries[:2]), [{"test": "B", "behaviour": "three"}])
        self.assertEqual(self.documents(*entries), [])

    def test_a_malformed_document_is_dropped_and_the_rest_carried(self):
        carried = self.documents(
            [(engine_rounds.ANSWER_STEP, answer({"test": "A", "behaviour": "b"}, {"test": "", "behaviour": "x"},
                                                {"test": "C", "behaviour": "  "}, "junk"))])

        self.assertEqual(carried, [{"test": "A", "behaviour": "b"}])

    def test_a_document_takes_the_text_of_the_proof_before_its_answer(self):
        carried = self.documents(
            [(engine_rounds.PROVE_STEP, proof(A="x")),
             (engine_rounds.ANSWER_STEP, answer({"test": "A", "behaviour": "one"})),
             (engine_rounds.PROVE_STEP, proof(A="y"))])

        self.assertEqual(carried, [{"test": "A", "behaviour": "one", "text": "x"}])


class AcceptedFamilyTest(unittest.TestCase):
    """The `accepted` input carries each test the lead accepted as failing, with the commit it was accepted at."""

    def accepted(self, outcome: str, status: str = "accepted") -> list[dict]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        runs_root = Path(directory.name) / "runs"
        errored = {"verdict": "error", "failing": ["A"], "tests": [], "passing": []}
        fix = {"status": status, "commit": "c" * 40, "notes": "n"}
        first, later = write_family(runs_root, [[(engine_rounds.PROVE_STEP, errored), ("prove-fix", fix)], []])
        engine_ledger.append_event(first, {"event": "transition_taken", "at": AT, "step": "prove-accepted", "visit": 1,
                                           "outcome": outcome, "to": "implemented"})
        with mock.patch.object(engine_ledger, "runs_root", return_value=runs_root):
            return engine_rounds.run_inputs(later, {"inputs": ["accepted"]}, {})["accepted"]

    def test_an_acceptance_the_grader_took_is_carried_with_its_head_and_a_refused_one_is_not(self):
        self.assertEqual(self.accepted("accepted"), [{"test": "A", "head": "c" * 40}])
        self.assertEqual(self.accepted("refused"), [])
        self.assertEqual(self.accepted("accepted", status="done"), [])


TRACKER ={"number": 101,"repository_url": "https://api.github.com/repos/example/engine", "state": "open",
           "title": "t", "body": None}
ZEROS = "0" * 16


class IssueReaderTest(unittest.TestCase):
    def read(self, payload: object) -> engine_housekeeping.IssueReading:
        with mock.patch("agent_tools.system.forge_api.api_get", return_value=payload):
            return engine_housekeeping.forge_issue_reader("example/engine")(101)

    def test_the_reader_answers_the_state_and_the_digest_of_the_title_and_body(self):
        digest = engine_housekeeping.issue_digest
        self.assertEqual(self.read(TRACKER), engine_housekeeping.IssueReading("open", digest("t", None)))
        self.assertEqual(self.read({**TRACKER, "state": "closed", "body": "b"}),
                         engine_housekeeping.IssueReading("closed", digest("t", "b")))
        self.assertEqual(digest("t", None), digest("t", ""))
        self.assertNotEqual(digest("t", "a"), digest("t", "b"))
        self.assertRegex(digest("t", "a"), r"^[0-9a-f]{16}$")

    def test_the_reader_makes_the_trackers_identity_checks_and_reads_only_open_or_closed(self):
        unreadable = {"another repository": {**TRACKER, "repository_url": ".../repos/other/repo"},
                      "another number": {**TRACKER, "number": 102}, "a pull request": {**TRACKER, "pull_request": {}},
                      "a weird state": {**TRACKER, "state": "weird"}, "no title": {**TRACKER, "title": None},
                      "a list body": {**TRACKER, "body": []}, "no payload": None}
        for name, payload in unreadable.items():
            with self.subTest(name), self.assertRaises(engine_housekeeping.IssueUnreadable):
                self.read(payload)
        with mock.patch("agent_tools.system.forge_api.api_get", side_effect=forge_api.ForgeError("gh_failed", "x")), \
                self.assertRaises(engine_housekeeping.TrackerError):
            engine_housekeeping.forge_issue_reader("example/engine")(101)
        with self.assertRaises(engine_housekeeping.TrackerError):
            engine_housekeeping.default_issue_reader({"kind": "gitlab", "repo_slug": "example/engine"})(101)


class MovedRuleTest(unittest.TestCase):
    def deliver(self, project: EngineProject, procedures: Path, reading: engine_housekeeping.IssueReading | None):
        with project.inside():
            return engine_shell.deliver(1512, procedures, reader=lambda number: reading, tracker=lambda number: None)

    def test_the_issue_reading_is_written_before_the_run_is_published(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-json", "done")])
        reading = engine_housekeeping.IssueReading("open", ZEROS)

        with mock.patch.object(engine_ledger, "append_event", wraps=engine_ledger.append_event) as appended:
            code, _ = self.deliver(project, procedures, reading)

        self.assertEqual(code, 0)
        staged, event = appended.call_args_list[0].args[:2]
        self.assertTrue(Path(staged).name.startswith(".") and Path(staged).name.endswith(".tmp"), staged)
        self.assertEqual((event["event"], event["state"], event["digest"]), ("issue_read", "open", ZEROS))
        (run,) = project.runs()
        self.assertEqual([e["event"] for e in project.events(run)[:2]], ["run_started", "issue_read"])
        self.assertEqual(project.events(run)[1]["digest"], ZEROS)

    def test_a_failed_issue_reading_append_publishes_no_run(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-json", "done")])

        with mock.patch.object(engine_ledger, "append_event", side_effect=OSError("disk")), \
                self.assertRaises(engine_shell.Refused):
            self.deliver(project, procedures, engine_housekeeping.IssueReading("open", ZEROS))

        self.assertEqual(project.runs(), [])

    def test_a_run_that_entered_a_pinned_stops_step_is_never_moved(self):
        now = engine_housekeeping.IssueReading("closed", "1" * 16)
        stops = {"stuck": {"need": "owner-decision", "reenter": "early"},
                 "held": {"need": "owner-decision", "reenter": "late", "pinned": True}}
        cases = {"early": ("standin-says-failed", True), "late": ("count-a", False)}
        for name, (command, expected) in cases.items():
            with self.subTest(name):
                project = EngineProject(self)
                procedures = project.procedures([
                    step("early", command, "late", failed="stuck"),
                    step("late", "standin-says-failed", "done", failed="held")], stops=stops)

                code, _ = self.deliver(project, procedures, engine_housekeeping.IssueReading("open", ZEROS))

                self.assertEqual(code, 3)
                (run,) = project.runs()
                self.assertEqual(engine_runs.landed(run), not expected)
                self.assertEqual(engine_runs.moved(run, now), expected)
                self.assertFalse(engine_runs.moved(run, engine_housekeeping.IssueReading("open", ZEROS)))
                self.assertFalse(engine_runs.moved(run, None))

    def test_a_run_of_another_tracker_is_never_moved(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-says-failed", "done")])
        self.deliver(project, procedures, engine_housekeeping.IssueReading("open", ZEROS))
        (run,) = project.runs()
        recorded = engine_ledger.read_run(run)["tracker"]
        now = engine_housekeeping.IssueReading("closed", "1" * 16)

        self.assertTrue(engine_runs.moved(run, now, recorded))
        self.assertFalse(engine_runs.moved(run, now, "github:another/repository"))
        self.assertEqual(engine_runs.replacement([run], now, recorded), (run, True))
        self.assertEqual(engine_runs.replacement([run], now, "github:another/repository"), (None, False))

    def test_a_run_with_no_issue_reading_is_never_moved(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-says-failed", "done")])
        self.deliver(project, procedures, None)
        (run,) = project.runs()
        self.assertFalse(engine_runs.moved(run, engine_housekeeping.IssueReading("closed", "1" * 16)))


def named_stop(stop: str, *findings: str) -> dict:
    return {"event": "stop_reached", "at": AT, "step": "direct-lane", "stop": stop, "need": "owner-decision",
            **({"named": [{"finding": f, "restates": "earlier"} for f in findings]} if findings else {})}


CONTINUED = {"event": "run_continued", "at": AT, "step": "direct-lane"}


class RepeatedStopTest(unittest.TestCase):
    """A third same stop in a row that names nothing new is repeated, and only an answer continues it."""

    def test_a_third_same_stop_naming_nothing_new_is_repeated(self):
        ledger = [named_stop("prove-unresolved"), CONTINUED, named_stop("prove-unresolved"), CONTINUED]
        self.assertTrue(engine_rounds.repeated_stop(ledger, "prove-unresolved", "owner-decision", [], "direct-lane"))
        named = [{"finding": "a.py::A.test_a", "restates": "earlier"}]
        both = [named_stop("prove-unresolved", "a.py::A.test_a", "b.py::B.test_b"), CONTINUED,
                named_stop("prove-unresolved", "a.py::A.test_a"), CONTINUED]
        self.assertTrue(engine_rounds.repeated_stop(both, "prove-unresolved", "owner-decision", named, "direct-lane"))
        self.assertEqual(engine_rounds.repeated_sentence("prove-unresolved"),
                         " This is the third build entry in a row to reach the stop prove-unresolved naming nothing "
                         "new: raise one card for the owner; the run continues only with the owner's answer (--answer).")

    def test_a_stop_naming_a_new_finding_or_another_stop_between_is_not_repeated(self):
        same = [named_stop("prove-unresolved", "x"), CONTINUED, named_stop("prove-unresolved", "x"), CONTINUED]
        new = [{"finding": "y", "restates": "earlier"}]
        updated = [named_stop("prove-unresolved"), CONTINUED, named_stop("engine-updated"), CONTINUED,
                   named_stop("prove-unresolved"), CONTINUED]
        cases = {
            "a new finding": (same, "owner-decision", new, False),
            "another stop between": ([named_stop("prove-unresolved"), CONTINUED, named_stop("test-passes"), CONTINUED],
                                     "owner-decision", [], False),
            "a new finding in the second entry, repeated in the third": (
                [named_stop("prove-unresolved", "a"), CONTINUED, named_stop("prove-unresolved", "b"), CONTINUED],
                "owner-decision", [{"finding": "b", "restates": "earlier"}], False),
            "earlier stops of another step": (
                [{**named_stop("prove-unresolved"), "step": "start"}, CONTINUED,
                 {**named_stop("prove-unresolved"), "step": "start"}, CONTINUED], "owner-decision", [], False),
            "a need of retry": (same, "retry", [], False),
            "only one earlier stop": ([named_stop("prove-unresolved"), CONTINUED], "owner-decision", [], False),
            "no earlier stop": ([], "owner-decision", [], False),
            "an engine-updated stop between still counts": (updated, "owner-decision", [], True)}
        for label, (ledger, need, named, expected) in cases.items():
            with self.subTest(label):
                self.assertIs(engine_rounds.repeated_stop(ledger, "prove-unresolved", need, named, "direct-lane"), expected)

    def test_a_continue_without_an_answer_of_a_repeated_stop_is_refused(self):
        stop = {**named_stop("prove-unresolved"), "repeated": engine_ledger.REPEAT_ENTRIES}
        with tempfile.TemporaryDirectory() as tmp:
            repeated = self.run_stopped(tmp, "a", stop)
            plain = self.run_stopped(tmp, "b", named_stop("prove-unresolved"))
            with self.assertRaises(engine_runs.Refused) as caught:
                engine_rounds.refuse_repeated([repeated], None, None)
            self.assertIn("three build entries in a row", str(caught.exception))
            self.assertIn("--answer", str(caught.exception))
            engine_rounds.refuse_repeated([repeated], None, "the owner's text")
            engine_rounds.refuse_repeated([repeated], Path(tmp) / "elsewhere", None)
            engine_rounds.refuse_repeated([plain], None, None)
            engine_rounds.refuse_repeated([], None, None)

    def run_stopped(self, tmp: str, token: str, stop: dict) -> Path:
        procedures = Path(tmp) / "procedures"
        procedures.mkdir(exist_ok=True)
        (procedures / "toy.json").write_text(json.dumps({"steps": [], "inputs": [], "stops": {}}), encoding="utf-8")
        run = engine_ledger.create_run(
            project="example/project", issue=1511, procedure="toy", procedures_dir=procedures,
            platform_revision="0" * 40, host="host-a", inputs={}, now=datetime(2026, 11, 28, tzinfo=timezone.utc),
            token=token * 4, root=Path(tmp))
        engine_ledger.append_event(run, stop)
        return run


class StopLookTest(unittest.TestCase):
    HEAD = "a" * 40
    PICTURES = {"head": HEAD, "pictures": [{"kind": "before", "path": "/run/look/b.png"},
                                           {"kind": "after", "path": "/run/look/a.png"}]}
    REASON = {"head": HEAD, "reason": "the before run exited 3: boom"}

    def stopped(self, project: EngineProject, procedures: Path) -> tuple[dict, dict]:
        """The stop line `engine deliver` printed and the one `stop_reached` event of the root run."""
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        (root,) = [run for run in project.runs() if "parent" not in engine_ledger.read_run(run)]
        (event,) = of_kind(project.events(root), "stop_reached")
        return json.loads(done.stdout), event

    def command_stop(self, project: EngineProject, review: dict) -> tuple[dict, dict]:
        (project.tmp / "review-seq.json").write_text(json.dumps([review]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([OK]), encoding="utf-8")
        return self.stopped(project, project.procedures(answer_steps(reads=False), stops=answer_stops()))

    def test_a_stop_carries_the_look_its_step_stored_or_its_child_run_reached(self):
        for look in (self.PICTURES, self.REASON):
            with self.subTest(look=look):
                project = EngineProject(self)
                line, event = self.command_stop(
                    project, {"stdout": json.dumps({"verdict": "failed", "look": look}), "exit": 0})
                self.assertEqual(event["look"], look)
                self.assertEqual(line["look"], look)
                self.assertEqual(set(line), {"detail", "end", "need", "run", "look"})
                (run,) = project.runs()
                state = engine_ledger.fold(engine_ledger.read_run(run), project.events(run), lambda pid, started: False)
                self.assertEqual(state.stop, {"name": "direct-review", "need": "owner-decision", "look": look})

        project = EngineProject(self)
        line, event = self.command_stop(project, FAILED)
        self.assertNotIn("look", event)
        self.assertEqual(set(line), {"detail", "end", "need", "run"})
        (run,) = project.runs()
        state = engine_ledger.fold(engine_ledger.read_run(run), project.events(run), lambda pid, started: False)
        self.assertEqual(state.stop, {"name": "direct-review", "need": "owner-decision"})

        # A call step's stop is the child's, and the child's own stop is the child's look; the step
        # that reads `run.root_dir` in the child is given the root run's directory.
        project = EngineProject(self)
        (project.tmp / "fix-seq.json").write_text(json.dumps([
            {"stdout": json.dumps({"verdict": "failed", "look": self.PICTURES}), "exit": 0}]), encoding="utf-8")
        shoot = {"id": "shoot", "stage": "setup", "kind": "command", "command": "standin-fix-seq", "holds": "run",
                 "in": ["run.root_dir"], "on": {"ok": "done", "failed": "held", "refused": "held"}}
        call = {"id": "looking", "stage": "setup", "kind": "call", "procedure": "kid", "holds": "run",
                "on": {"done": "done", "held": "needs-owner"}}
        kid = {"steps": [shoot], "inputs": ["issue", "root_dir"],
               "stops": {"held": {"need": "owner-decision", "reenter": "shoot"}}}
        line, event = self.stopped(project, project.procedures([call], children={"kid": kid}))
        self.assertEqual((event["stop"], event["look"], line["look"]), ("needs-owner", self.PICTURES, self.PICTURES))
        (root,) = [run for run in project.runs() if "parent" not in engine_ledger.read_run(run)]
        (given,) = project.argvs("fix-seq")
        self.assertEqual(os.path.realpath(given[-1]), os.path.realpath(root))

        # A malformed look is refused by the ledger, and a look is the stop's alone.
        stop = {"event": "stop_reached", "at": "2026-01-01T00:00:00Z", "step": "a", "stop": "held", "need": "nothing"}
        self.assertEqual(engine_ledger.validate_event({**stop, "look": self.PICTURES})["look"], self.PICTURES)
        for refused in (None, "x", {}, {"head": self.HEAD}, {"head": self.HEAD, "pictures": []},
                        {"head": self.HEAD, "pictures": [{"kind": "before"}]},
                        {"head": self.HEAD, "pictures": [{"kind": "before", "path": "/p", "extra": 1}]},
                        {"head": self.HEAD, "pictures": [{"kind": "", "path": "/p"}]},
                        {"head": self.HEAD, "reason": ""}, {"head": self.HEAD, "reason": 1},
                        {"head": "a" * 39, "reason": "r"}, {"head": "A" * 40, "reason": "r"},
                        {**self.REASON, "pictures": self.PICTURES["pictures"]}, {**self.REASON, "extra": 1}):
            with self.subTest(refused=refused), self.assertRaises(engine_ledger.LedgerError):
                engine_ledger.validate_event({**stop, "look": refused})
        with self.assertRaises(engine_ledger.LedgerError):
            engine_ledger.validate_event({**EXAMPLES_TAKEN, "look": self.REASON})


class StopEchoTest(unittest.TestCase):
    """A parent's stop that echoes its child run's stop names that child run (issue 2529)."""

    def stopped(self, project: EngineProject, procedures: Path) -> list[dict]:
        (project.tmp / "fix-seq.json").write_text(json.dumps([FAILED]), encoding="utf-8")
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        return [(run, project.events(run)) for run in project.runs()]

    def test_a_parent_stop_names_the_child_run_it_echoes_and_a_stop_of_its_own_names_none(self):
        shoot = {"id": "shoot", "stage": "setup", "kind": "command", "command": "standin-fix-seq", "holds": "run",
                 "in": ["run.issue"], "on": {"ok": "done", "failed": "held", "refused": "held"}}
        stops = {"held": {"need": "owner-decision", "reenter": "shoot"}}
        call = {"id": "building", "stage": "setup", "kind": "call", "procedure": "kid", "holds": "run",
                "on": {"done": "done", "held": "needs-owner"}}
        project = EngineProject(self)
        runs = self.stopped(project, project.procedures(
            [call], children={"kid": {"steps": [shoot], "inputs": ["issue"], "stops": stops}}))
        (root, root_events), = [(run, events) for run, events in runs if "parent" not in engine_ledger.read_run(run)]
        (child, child_events), = [(run, events) for run, events in runs if "parent" in engine_ledger.read_run(run)]
        (echo,) = of_kind(root_events, "stop_reached")
        (own,) = of_kind(child_events, "stop_reached")
        self.assertEqual((echo["stop"], echo["echoes"]), ("needs-owner", child.name))
        self.assertNotIn("echoes", own)

        alone = EngineProject(self)
        (run, events), = self.stopped(alone, alone.procedures([shoot], stops=stops))
        (reached,) = of_kind(events, "stop_reached")
        self.assertEqual(reached["stop"], "held")
        self.assertNotIn("echoes", reached)

    def test_the_ledger_takes_echoes_as_a_run_id_and_refuses_any_other_value(self):
        stop = {"event": "stop_reached", "at": "2026-01-01T00:00:00Z", "step": "a", "stop": "held", "need": "nothing"}
        run = "2529-20261209T163935Z-h4ap"
        self.assertEqual(engine_ledger.validate_event({**stop, "echoes": run})["echoes"], run)
        for refused in (None, "", "not-a-run", 7):
            with self.subTest(refused=refused), self.assertRaises(engine_ledger.LedgerError):
                engine_ledger.validate_event({**stop, "echoes": refused})


EXAMPLES_TAKEN = {"event": "transition_taken", "at": "2026-01-01T00:00:00Z", "step": "a", "visit": 1,
                  "outcome": "ok", "to": "done"}


if __name__ == "__main__":
    unittest.main()
