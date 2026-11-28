"""Contract tests for the round stops of `engine deliver`: a stop declaring `round` is continued by the
engine itself, and the rounds it has recorded reach the steps that declare the ledger input `rounds`.

Every set is a toy procedure over the stand-in project commands of tests/test_engine_deliver.py.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import unittest
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_rounds
from tests.test_engine_deliver import EngineProject, run_continued

TIER = "integration"  # every case runs `engine deliver` against the stand-in command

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
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures),
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process = subprocess.Popen(argv, start_new_session=True, **options)
        try:
            deadline = time.monotonic() + 60
            while not any(e["event"] == "step_entered" and e["step"] == "fix" and e["visit"] > 1
                          for run in project.runs() for e in project.events(run)):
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


def answer_stops(*names: str) -> dict:
    return {name: {"need": "owner-decision", "reenter": "review"} for name in names or ("direct-review",)}


class AnswerTest(unittest.TestCase):
    def arrange(self, project: EngineProject, reviews: list[dict] | None = None, *, reads: bool = True,
                stop: str = "direct-review") -> Path:
        (project.tmp / "review-seq.json").write_text(json.dumps(reviews or [FAILED, OK]), encoding="utf-8")
        (project.tmp / "fix-seq.json").write_text(json.dumps([OK]), encoding="utf-8")
        procedures = project.procedures(
            answer_steps(reads, stop), inputs=("issue", "answers") if reads else ("issue",),
            stops=answer_stops(stop))
        checked = check(project, procedures)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        return procedures

    def write(self, project: EngineProject, text: str, name: str = "answer.txt") -> Path:
        path = project.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def answered(self, project: EngineProject, procedures: Path, path: Path) -> subprocess.CompletedProcess:
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures),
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

    def test_an_answer_is_refused_unless_the_open_run_stopped_at_a_review_stop(self):
        def everything(project: EngineProject) -> list:
            return [(run.name, project.events(run)) for run in project.runs()]

        def no_run(project: EngineProject) -> tuple[Path, Path]:
            return self.arrange(project), self.write(project, ANSWER)

        def other_stop(project: EngineProject) -> tuple[Path, Path]:
            procedures = self.arrange(project, stop=ELSEWHERE)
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

        def no_answers_input(project: EngineProject) -> tuple[Path, Path]:
            procedures = self.arrange(project, reads=False)
            self.stopped(project, procedures)
            return procedures, self.write(project, ANSWER)

        for name, setup in (("no run yet", no_run), ("another stop", other_stop), ("an empty file", blank),
                            ("a missing file", missing), ("a copy without the input", no_answers_input)):
            with self.subTest(name):
                project = EngineProject(self)
                procedures, path = setup(project)
                before = everything(project)

                refused = self.answered(project, procedures, path)

                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertEqual(refused.stdout, "")
                self.assertEqual(everything(project), before)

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


if __name__ == "__main__":
    unittest.main()
