"""Contract tests for a continued engine run that cannot be resumed as it was: a run whose
procedure copy is in a format the engine does not read ends `superseded`, and the same
`engine deliver` call opens a new run from the current procedures.

The hermetic project, the stand-in command and the shared step helpers come from
tests/test_engine_deliver_on_dotnet.py.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent_tools.delivery import engine_core, engine_ledger, engine_resume, engine_session, engine_stop
from tests.outline_runs import RunTree
from tests.test_process_wait_allowance import PROCESS_WAIT_SECONDS
from tests.process_liveness import process_alive
from tests.test_engine_continue import gated
from tests.test_engine_deliver_on_dotnet import EngineProject, run_continued, shape, start_deliver, step
from tests.test_engine_session import (
    RESULT_LIMIT, RESULT_MISSING, RESULT_NORMAL, after, agent_step, canned_result, copy_roles,
    install_answers, one_step, write_procedures,
)
from tests.test_engine_stop import gone, reap

TIER = "integration"  # every case runs `engine deliver` against the stand-in command


def seed(project: EngineProject, procedures: Path, token: str, trials: dict | None = None) -> Path:
    root = project.world.home / ".agents/state/engine/runs"
    return engine_ledger.create_run(
        project="example/engine", issue=1512, procedure="deliver",
        procedures_dir=procedures, platform_revision="source", host="test",
        inputs={"issue": 1512}, now=datetime(2026, 11, 21, tzinfo=timezone.utc),
        token=token, root=root, trials=trials)


def history(project: EngineProject) -> list[dict]:
    path = project.world.home / ".agents/state/engine/history.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def rewrite(path: Path, **members) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    document.update(members)
    path.write_text(json.dumps(document), encoding="utf-8")


def wait_until(test: unittest.TestCase, predicate, seconds: float = PROCESS_WAIT_SECONDS) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            test.fail("the condition did not hold in time")
        time.sleep(0.05)


def rfc(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# An orphan sleeper lives until a test ends it (its cleanup reaps it): longer than any wait of a test, so a
# `gone` that passes proves the engine ended it, never that its own sleep ran out.
ORPHAN_SLEEP_SECONDS = 3600


def orphan_sleeper(test: unittest.TestCase, ignore_term: bool = False) -> int:
    """Start a sleeper in its own session whose parent has exited, so init reaps it; return its pid.

    The pid is returned once the sleeper has installed its signal disposition.
    """
    ignore = "signal.signal(signal.SIGTERM, signal.SIG_IGN); " if ignore_term else ""
    sleeper = f"import signal,time; {ignore}print('ready',flush=True); time.sleep({ORPHAN_SLEEP_SECONDS})"
    starter = ("import subprocess,sys; "
               f"p=subprocess.Popen([sys.executable,'-c',{sleeper!r}],start_new_session=True,"
               "stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL); "
               "p.stdout.readline(); print(p.pid)")
    out = subprocess.run([sys.executable, "-c", starter], capture_output=True, text=True,
                         check=True, timeout=PROCESS_WAIT_SECONDS).stdout
    pid = int(out)
    test.addCleanup(reap, pid)
    return pid


class SupersededTest(unittest.TestCase):
    def test_a_copy_in_a_format_the_engine_does_not_read_ends_superseded_and_the_same_call_opens_a_new_run(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-record", "done")])
        future = project.procedures([step("a", "standin-record", "done")])
        rewrite(future / "deliver.json", format=2)
        old = seed(project, future, "aaaa")
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual(line["end"], "done")
        self.assertNotEqual(line["run"], old.name)
        self.assertEqual(len(project.runs()), 2)
        self.assertEqual([(e["event"], e["step"], e["stop"], e["need"])
                          for e in project.events(old)],
                         [("stop_reached", "deliver", "superseded", "nothing")])
        (new,) = [run for run in project.runs() if run != old]
        self.assertEqual(project.events(new)[-1]["event"], "run_done")
        self.assertTrue(project.record.exists())
        lines = [entry for entry in history(project) if entry["run"] == old.name]
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["end"], lines[0]["need"]), ("superseded", "nothing"))

    def test_a_run_whose_first_event_records_an_ended_switch_is_continued_to_its_end(self):
        recorded = ("one-builder", "review-calibration", "mechanical-fix", "plan-review")
        for name in ("one-builder", "mechanical-fix", "plan-review"):
            with self.subTest(name):
                project = EngineProject(self)
                procedures = project.procedures([step("a", "standin-record", "done")])
                legacy = {each: each == name for each in recorded}
                old = seed(project, procedures, "aaaa", trials=legacy)
                done = project.deliver(procedures)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                line = json.loads(done.stdout)
                self.assertEqual((line["run"], line["end"]), (old.name, "done"))
                self.assertEqual(len(project.runs()), 1)
                events = project.events(old)
                self.assertEqual(events[0], {"event": "run_started", "at": events[0]["at"], "trials": legacy})
                self.assertEqual(events[-1]["event"], "run_done")
                self.assertEqual(history(project)[-1]["trials"], legacy)

    def test_a_superseded_run_is_never_continued_again_and_names_its_last_entered_step(self):
        project = EngineProject(self)
        procedures = gated(project)
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        (old,) = project.runs()
        rewrite(old / "procedure/deliver.json", format=2)
        second = project.deliver(procedures)
        self.assertEqual(second.returncode, 3, second.stdout + second.stderr)
        self.assertEqual(project.events(old)[-1]["stop"], "superseded")
        self.assertEqual(project.events(old)[-1]["step"], "g")
        self.assertNotEqual(json.loads(second.stdout)["run"], old.name)
        (project.tmp / "gate-open").write_text("", encoding="utf-8")
        third = project.deliver(procedures)
        self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
        self.assertEqual(json.loads(third.stdout)["run"], json.loads(second.stdout)["run"])
        self.assertEqual(len(project.runs()), 2)
        (new,) = [run for run in project.runs() if run != old]
        self.assertEqual(len(run_continued(project.events(new))), 1)

    def test_a_copy_that_differs_only_in_content_is_continued(self):
        project = EngineProject(self)
        procedures = gated(project)
        first = project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        (old,) = project.runs()
        path = old / "procedure/deliver.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for item in document["steps"]:
            if item["id"] == "d":
                item["stage"] = "building"
        path.write_text(json.dumps(document), encoding="utf-8")
        second = project.deliver(procedures)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads(second.stdout)["run"], old.name)
        self.assertEqual(len(project.runs()), 1)
        events = project.events(old)
        self.assertFalse([e for e in events if e.get("stop") == "superseded"])
        self.assertEqual(len(run_continued(events)), 1)

    def test_a_copy_that_does_not_parse_is_refused_and_nothing_is_written(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-record", "done")])
        old = seed(project, procedures, "aaaa")
        (old / "procedure/deliver.json").write_bytes(b"not json")
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn(("unreadable_procedure", "deliver"),
                      [(r["defect"], r["procedure"]) for r in json.loads(done.stdout)["refusals"]])
        self.assertEqual((old / "events.jsonl").read_bytes(), b"")
        self.assertEqual(project.runs(), [old])

    def test_a_copy_that_does_not_parse_is_refused_the_same_way_when_a_grant_is_given(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-record", "done")])
        old = seed(project, procedures, "aaaa")
        (old / "procedure/deliver.json").write_bytes(b"not json")
        answer = project.tmp / "answer.md"
        answer.write_text("fix it", encoding="utf-8")
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        "--answer", str(answer), "--grant", "lead")
        done = subprocess.run(argv, capture_output=True, timeout=PROCESS_WAIT_SECONDS, **options)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)  # a refusal, not a crash (exit 1)
        self.assertIn(("unreadable_procedure", "deliver"),
                      [(r["defect"], r["procedure"]) for r in json.loads(done.stdout)["refusals"]])
        self.assertEqual((old / "events.jsonl").read_bytes(), b"")
        self.assertEqual(project.runs(), [old])


class LeftoverTest(unittest.TestCase):
    def hung_run(self):
        """Start a delivery whose agent session hangs, then kill the engine; return what is left."""
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer")
        log = install_answers(project, [
            {"stdout": str(RESULT_NORMAL), "exit": "hang", "account": "p1"},
            {"stdout": str(RESULT_NORMAL), "exit": 0, "account": "p1"}])
        procedures = one_step(project)
        running = start_deliver(self, project, procedures)
        wait_until(self, lambda: log.exists() and '"hang"' in log.read_text())
        hung = json.loads(log.read_text().splitlines()[0])["hang"]
        self.addCleanup(reap, hung["pid"])
        self.addCleanup(reap, hung["child"])
        running.kill()
        running.wait(PROCESS_WAIT_SECONDS)
        return project, procedures, log, hung

    def test_a_leftover_session_group_is_ended_before_the_continued_run_launches_again(self):
        project, procedures, log, hung = self.hung_run()
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]["hung_alive"], [{"child": False, "pid": False}])
        self.assertFalse(process_alive(hung["pid"]))
        self.assertFalse(process_alive(hung["child"]))

    def test_a_live_process_with_the_recorded_pid_but_another_start_time_is_left_alone(self):
        project, procedures, log, hung = self.hung_run()
        reap(hung["pid"])
        reap(hung["child"])
        gone(self, hung["pid"])
        gone(self, hung["child"])
        decoy = orphan_sleeper(self)
        (run,) = project.runs()
        now = datetime.now(timezone.utc)
        engine_ledger.append_event(run, {
            "event": "process_started", "at": rfc(now), "step": "draft", "visit": 1,
            "pid": decoy, "started": rfc(engine_stop.process_started_at(decoy) - timedelta(hours=1))})
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(process_alive(decoy))

    def test_a_superseded_runs_leftover_group_is_ended_before_the_new_run(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-record", "done")])
        future = project.procedures([step("a", "standin-record", "done")])
        rewrite(future / "deliver.json", format=2)
        old = seed(project, future, "aaaa")
        decoy = orphan_sleeper(self)
        now = datetime.now(timezone.utc)
        engine_ledger.append_event(old, {"event": "step_entered", "at": rfc(now), "step": "a",
                                         "visit": 1, "stage": "setup"})
        engine_ledger.append_event(old, {
            "event": "process_started", "at": rfc(now), "step": "a", "visit": 1, "pid": decoy,
            "started": rfc(engine_stop.process_started_at(decoy))})
        done = project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        gone(self, decoy)
        last = project.events(old)[-1]
        self.assertEqual((last["event"], last["stop"], last["step"]),
                         ("stop_reached", "superseded", "a"))


class StartTimeTest(unittest.TestCase):
    def test_the_start_time_is_read_in_utc_and_matches_only_within_the_slack(self):
        before = datetime.now(timezone.utc).replace(microsecond=0)
        pid = orphan_sleeper(self)
        after_ = datetime.now(timezone.utc)
        with mock.patch.dict(os.environ, {"TZ": "America/New_York"}):
            at = engine_stop.process_started_at(pid)
        self.assertIsNotNone(at)
        self.assertLessEqual(before - timedelta(seconds=1), at)
        self.assertLessEqual(at, after_ + timedelta(seconds=1))
        self.assertTrue(engine_stop.same_process(pid, rfc(at)))
        self.assertTrue(engine_stop.same_process(pid, rfc(at + timedelta(seconds=3))))
        self.assertFalse(engine_stop.same_process(pid, rfc(at - timedelta(hours=1))))
        self.assertFalse(engine_stop.same_process(pid, "not a time"))
        reap(pid)
        gone(self, pid)
        self.assertFalse(engine_stop.same_process(pid, rfc(at)))
        self.assertIsNone(engine_stop.process_started_at(pid))

    def test_a_leftover_that_ignores_sigterm_is_killed_after_the_grace(self):
        pid = orphan_sleeper(self, ignore_term=True)
        began = time.monotonic()
        engine_stop.end_leftover(pid)
        self.assertLess(time.monotonic() - began, 2 * engine_stop.END_SECONDS + 2)
        # The leader may linger as a zombie until init reaps it, and killpg then raises
        # PermissionError on macOS, so poll the zombie-aware liveness rather than the group.
        wait_until(self, lambda: not process_alive(pid))


class ResumeTest(unittest.TestCase):
    def setUp(self):
        self.project = EngineProject(self)
        self.project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(self.project, "implementer")

    def hang(self) -> dict:
        return {"stdout": str(RESULT_NORMAL), "exit": "hang", "account": "p1"}

    def normal(self) -> dict:
        return {"stdout": str(RESULT_NORMAL), "exit": 0, "account": "p1"}

    def kill_during_hang(self, procedures: Path, log: Path, lines: int) -> None:
        running = start_deliver(self, self.project, procedures)
        wait_until(self, lambda: log.exists() and len(log.read_text().splitlines()) >= lines
                   and '"hang"' in log.read_text().splitlines()[lines - 1])
        hung = json.loads(log.read_text().splitlines()[lines - 1])["hang"]
        self.addCleanup(reap, hung["pid"])
        self.addCleanup(reap, hung["child"])
        running.kill()
        running.wait(PROCESS_WAIT_SECONDS)

    def records(self, log: Path) -> list[dict]:
        return [json.loads(line) for line in log.read_text().splitlines()]

    def cut(self, run: Path, event: str, *, drop: tuple[str, ...] = (), nth: int = 1) -> int:
        """Cut the ledger right after the `nth` `event` line and delete the named files."""
        lines = (run / "events.jsonl").read_text().splitlines(keepends=True)
        cut = [i for i, line in enumerate(lines) if json.loads(line)["event"] == event][nth - 1] + 1
        (run / "events.jsonl").write_text("".join(lines[:cut]), encoding="utf-8")
        for name in drop:
            (run / name).unlink()
        return cut

    def delivered_once(self) -> tuple[Path, Path, Path, str]:
        log = install_answers(self.project, [self.normal(), self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        return procedures, log, run, after(self.records(log)[0]["argv"], "--session-id")

    def entered(self, run: Path) -> list[int]:
        return [e["visit"] for e in self.project.events(run)
                if e["event"] == "step_entered" and e["step"] == "draft"]

    def test_a_run_killed_during_an_agent_step_resumes_its_recorded_session_once(self):
        log = install_answers(self.project, [self.hang(), self.normal()])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 1)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        (run,) = self.project.runs()
        records = self.records(log)
        self.assertEqual(len(records), 2)
        session = after(records[0]["argv"], "--session-id")
        self.assertEqual(after(records[1]["argv"], "--resume"), session)
        self.assertNotIn("--session-id", records[1]["argv"])
        self.assertTrue(records[1]["announced"])
        self.assertEqual(records[1]["stdin"],
                         (run / "sessions/draft.1.continue-2.prompt.md").read_text())
        events = self.project.events(run)
        self.assertEqual(self.entered(run), [1])
        self.assertEqual([e["session"] for e in events if e["event"] == "session_starting"],
                         [session])
        self.assertEqual(run_continued(events), [])
        self.assertEqual([(e["step"], e["visit"], e["session"], e["attempt"])
                          for e in events if e["event"] == "session_resuming"],
                         [("draft", 1, session, 2)])
        self.assertEqual(len([e for e in events if e["event"] == "result_stored"
                              and (e["step"], e["visit"]) == ("draft", 1)]), 1)
        self.assertTrue((run / "results/draft.1.json").exists())
        self.assertFalse((run / "results/draft.2.json").exists())
        self.assertTrue((run / "sessions/draft.1.continue-2.json").exists())

    def test_a_resumed_visit_closes_the_usage_limit_wait_the_killed_engine_left_open(self):
        limit = {"stdout": str(RESULT_LIMIT), "exit": 1, "account": "p1"}
        log = install_answers(self.project, [limit, self.hang(), self.normal()])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 2)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "done")
        (run,) = self.project.runs()
        events = self.project.events(run)
        self.assertEqual(run_continued(events), [])
        started = [e for e in events if e["event"] == "wait_started"]
        ended = [e for e in events if e["event"] == "wait_ended"]
        self.assertEqual([e["wait"] for e in started], ["usage-limit"])
        self.assertEqual([e["wait"] for e in ended], ["usage-limit"])
        self.assertLess(events.index(started[0]), events.index(ended[0]))
        self.assertLess(events.index(ended[0]),
                        next(i for i, e in enumerate(events) if e["event"] == "run_done"))
        self.assertIsNone(json.loads(self.project.status(1512).stdout)["wait"])
        (line,) = [entry for entry in history(self.project) if entry["run"] == run.name]
        (visit,) = [entry for entry in line["steps"] if entry["step"] == "draft"]
        self.assertIsNotNone(visit["waits"][0]["seconds"])

    def test_a_session_recorded_but_never_started_is_launched_with_its_recorded_id(self):
        procedures, log, run, session = self.delivered_once()
        cut = self.cut(run, "session_starting",
                       drop=("results/draft.1.json", "sessions/draft.1.json"))
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 2)
        self.assertEqual(after(records[1]["argv"], "--session-id"), session)
        self.assertNotIn("--resume", records[1]["argv"])
        self.assertEqual(records[1]["stdin"], (run / "sessions/draft.1.prompt.md").read_text())
        events = self.project.events(run)[cut:]
        self.assertEqual(shape(events)[0], ("session_resuming", "draft", 1))
        self.assertFalse([e for e in events if e["event"] in ("step_entered", "run_continued")])

    def test_a_miss_on_the_continued_resume_is_no_reply_with_no_second_ask(self):
        log = install_answers(self.project, [
            self.hang(), {"stdout": str(RESULT_MISSING), "exit": 0, "account": "p1"}])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 1)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["end"], "step-failed")
        (run,) = self.project.runs()
        self.assertEqual(len(self.records(log)), 2)
        self.assertEqual([e["outcome"] for e in self.project.events(run)
                          if e["event"] == "outcome_graded" and e["step"] == "draft"
                          and e["visit"] == 1], ["no-reply"])
        self.assertTrue((run / "sessions/draft.1.continue-2.json").exists())
        self.assertFalse((run / "sessions/draft.1.resume.json").exists())

    def denying(self, command: str, ident: str = "toolu_01") -> dict:
        path = self.project.tmp / f"denying-{ident}.json"
        path.write_bytes(canned_result(permission_denials=[
            {"tool_name": "Bash", "tool_use_id": ident, "tool_input": {"command": command}}]))
        return {"stdout": str(path), "exit": 0, "account": "p1"}

    def test_a_first_denial_on_the_continued_resume_is_asked_again_once(self):
        log = install_answers(self.project, [self.hang(), self.denying("rm x"), self.normal()])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 1)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(after(records[2]["argv"], "--resume"), after(records[0]["argv"], "--session-id"))
        (run,) = self.project.runs()
        (prompt,) = (run / "sessions").glob("*.denied.prompt.md")
        self.assertEqual(records[2]["stdin"], prompt.read_text())
        self.assertIn(repr("rm x"), prompt.read_text())
        self.assertNotIn("tool-denied", [e.get("stop") for e in self.project.events(run)])

    def test_a_second_denial_after_the_continued_reask_stops_at_tool_denied_naming_both(self):
        log = install_answers(self.project, [
            self.hang(), self.denying("git log | head"), self.denying("rm x", "toolu_02")])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 1)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual(line["end"], "tool-denied")
        self.assertLess(line["detail"].index(repr("git log | head")), line["detail"].index(repr("rm x")))
        (run,) = self.project.runs()
        self.assertEqual(len(self.records(log)), 3)
        self.assertEqual(len(list((run / "sessions").glob("*.denied.prompt.md"))), 1)

    def test_a_continued_denial_reask_cut_short_names_both_calls_when_the_visit_continues_again(self):
        log = install_answers(self.project, [
            self.hang(), self.denying("git log | head"), self.hang(), self.denying("rm x", "toolu_02")])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 1)
        self.kill_during_hang(procedures, log, 3)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual(line["end"], "tool-denied")
        self.assertEqual(len(self.records(log)), 4)
        self.assertLess(line["detail"].index(repr("git log | head")), line["detail"].index(repr("rm x")))

    def test_a_denial_reask_cut_short_names_both_calls_when_the_visit_continues(self):
        log = install_answers(self.project, [
            self.denying("git log | head"), self.hang(), self.denying("rm x", "toolu_02")])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 2)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual(line["end"], "tool-denied")
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(after(records[2]["argv"], "--resume"),
                         after(records[0]["argv"], "--session-id"))
        self.assertLess(line["detail"].index(repr("git log | head")),
                        line["detail"].index(repr("rm x")))
        (run,) = self.project.runs()
        self.assertEqual(len(list((run / "sessions").glob("*.denied.prompt.md"))), 1)
        record = json.loads((run / "sessions/draft.1.continue-3.json").read_text())
        self.assertEqual([d["tool_input"]["command"] for d in record["denials"]], ["rm x"])

    def test_a_denial_reask_after_a_miss_cut_short_names_the_miss_resumes_denied_call(self):
        log = install_answers(self.project, [
            {"stdout": str(RESULT_MISSING), "exit": 0, "account": "p1"},
            self.denying("git log | head"), self.hang(), self.denying("rm x", "toolu_02")])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 3)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual(line["end"], "tool-denied")
        self.assertEqual(len(self.records(log)), 4)
        self.assertLess(line["detail"].index(repr("git log | head")),
                        line["detail"].index(repr("rm x")))

    def test_a_run_killed_once_the_first_denial_was_saved_sends_the_reask_on_the_original_session(self):
        log = install_answers(self.project, [self.denying("git log | head"), self.normal(), self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        retry = (run / "sessions/draft.1.denied.prompt.md").read_text()
        self.cut(run, "session_answered",
                 drop=("results/draft.1.json", "sessions/draft.1.denied.json"))
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(after(records[2]["argv"], "--resume"), after(records[0]["argv"], "--session-id"))
        self.assertEqual(records[2]["stdin"], retry)
        self.assertIn(repr("git log | head"), retry)
        self.assertEqual(self.entered(run), [1])
        self.assertEqual(run_continued(self.project.events(run)), [])

    def test_a_run_killed_after_the_reask_was_announced_and_before_it_launched_sends_the_saved_reask(self):
        log = install_answers(self.project, [self.denying("git log | head"), self.normal(), self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        retry = (run / "sessions/draft.1.denied.prompt.md").read_text()
        self.cut(run, "session_resuming",
                 drop=("results/draft.1.json", "sessions/draft.1.denied.json"))
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(after(records[2]["argv"], "--resume"), after(records[0]["argv"], "--session-id"))
        self.assertEqual(records[2]["stdin"], retry)
        self.assertIn(repr("git log | head"), retry)
        self.assertEqual(self.entered(run), [1])
        self.assertEqual(run_continued(self.project.events(run)), [])

    def test_a_run_killed_after_the_reask_process_started_and_before_it_was_written_sends_the_saved_reask(self):
        log = install_answers(self.project, [self.denying("git log | head"), self.normal(), self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        retry = (run / "sessions/draft.1.denied.prompt.md").read_text()
        self.cut(run, "process_started", nth=2,
                 drop=("results/draft.1.json", "sessions/draft.1.denied.json"))
        self.assertEqual(self.project.events(run)[-1]["event"], "process_started")
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(after(records[2]["argv"], "--resume"), after(records[0]["argv"], "--session-id"))
        self.assertEqual(records[2]["stdin"], retry)
        self.assertIn(repr("git log | head"), retry)
        self.assertEqual(self.entered(run), [1])

    def test_a_run_killed_after_the_reask_process_started_whose_tree_end_was_recorded_sends_the_saved_reask(self):
        log = install_answers(self.project, [self.denying("git log | head"), self.normal(), self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        retry = (run / "sessions/draft.1.denied.prompt.md").read_text()
        self.cut(run, "process_started", nth=2,
                 drop=("results/draft.1.json", "sessions/draft.1.denied.json"))
        pid = self.project.events(run)[-1]["pid"]
        engine_ledger.append_event(run, {"event": "process_stopped", "at": "2026-11-29T00:00:00Z", "step": "draft",
                                         "visit": 1, "cause": "signal", "ended": [pid]})
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(records[2]["stdin"], retry)

    def test_a_run_killed_after_the_second_denial_was_saved_and_before_its_stop_was_recorded_stops_naming_both(self):
        log = install_answers(self.project, [
            self.denying("git log | head"), self.denying("rm x", "toolu_02"), self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        (run,) = self.project.runs()
        lines = (run / "events.jsonl").read_text().splitlines(keepends=True)
        self.assertEqual(json.loads(lines[-1])["event"], "stop_reached")
        (run / "events.jsonl").write_text("".join(lines[:-1]), encoding="utf-8")
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual((line["end"], line["need"]), ("tool-denied", "owner-decision"))
        self.assertLess(line["detail"].index(repr("git log | head")), line["detail"].index(repr("rm x")))
        self.assertEqual(len(self.records(log)), 2)  # nothing was launched again
        self.assertEqual(self.entered(run), [1])
        self.assertEqual(run_continued(self.project.events(run)), [])
        self.assertEqual([e["stop"] for e in self.project.events(run) if e["event"] == "stop_reached"],
                         ["tool-denied"])

    def second_denial_after_a_cut(self, event: str) -> None:
        log = install_answers(self.project, [
            self.denying("git log | head"), self.normal(), self.denying("rm x", "toolu_02")])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        self.cut(run, event, drop=("results/draft.1.json", "sessions/draft.1.denied.json"))
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual(line["end"], "tool-denied")
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(after(records[2]["argv"], "--resume"), after(records[0]["argv"], "--session-id"))
        self.assertLess(line["detail"].index(repr("git log | head")), line["detail"].index(repr("rm x")))
        self.assertEqual(len(list((run / "sessions").glob("*.denied.prompt.md"))), 1)

    def test_a_run_killed_once_the_first_denial_was_saved_and_denied_again_stops_at_tool_denied_naming_both(self):
        self.second_denial_after_a_cut("session_answered")

    def test_a_run_killed_after_the_reask_was_announced_and_denied_again_stops_at_tool_denied_naming_both(self):
        self.second_denial_after_a_cut("session_resuming")

    def test_a_run_killed_after_two_launches_were_announced_and_neither_started_sends_the_saved_reask(self):
        log = install_answers(self.project, [self.denying("git log | head"), self.normal(), self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        retry = (run / "sessions/draft.1.denied.prompt.md").read_text()
        cut = self.cut(run, "session_resuming",
                       drop=("results/draft.1.json", "sessions/draft.1.denied.json"))
        lines = (run / "events.jsonl").read_text().splitlines(keepends=True)
        again = {**json.loads(lines[cut - 1]), "attempt": 3}
        with (run / "events.jsonl").open("a", encoding="utf-8") as events:
            events.write(json.dumps(again) + "\n")
        self.assertEqual([e["attempt"] for e in self.project.events(run) if e["event"] == "session_resuming"],
                         [2, 3])
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertEqual(after(records[2]["argv"], "--resume"), after(records[0]["argv"], "--session-id"))
        self.assertEqual(records[2]["stdin"], retry)
        self.assertEqual(self.entered(run), [1])

    def test_a_denied_visit_whose_reask_was_cut_short_stores_the_turns_and_spend_of_every_launch(self):
        denied = self.project.tmp / "denied-counted.json"
        denied.write_bytes(canned_result(
            permission_denials=[{"tool_name": "Bash", "tool_use_id": "t", "tool_input": {"command": "rm x"}}],
            num_turns=3, total_cost_usd=0.1, duration_ms=1000,
            usage={"input_tokens": 1, "cache_creation_input_tokens": 2,
                   "cache_read_input_tokens": 3, "output_tokens": 4}))
        log = install_answers(self.project, [
            {"stdout": str(denied), "exit": 0, "account": "p1"}, self.hang(), self.normal()])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 2)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (run,) = self.project.runs()
        (stored,) = [e for e in self.project.events(run) if e["event"] == "result_stored"
                     and (e["step"], e["visit"]) == ("draft", 1)]
        self.assertEqual(stored["turns"], 10)  # 3 turns refused, then the normal fixture's 7
        self.assertAlmostEqual(stored["spend_usd"], 0.5321)
        self.assertEqual(stored["tokens"], {"input": 12, "cache_write": 24, "cache_read": 36, "output": 48})
        self.assertAlmostEqual(stored["wall_seconds"], 13.345)

    def test_a_miss_then_a_denial_then_a_cut_reask_stores_the_use_of_every_launch(self):
        missed = self.project.tmp / "missed-counted.json"
        missed.write_bytes(canned_result(
            structured_output=..., num_turns=2, total_cost_usd=0.05, duration_ms=500,
            usage={"input_tokens": 1, "cache_creation_input_tokens": 1,
                   "cache_read_input_tokens": 1, "output_tokens": 1}))
        denied = self.project.tmp / "denied-counted.json"
        denied.write_bytes(canned_result(
            permission_denials=[{"tool_name": "Bash", "tool_use_id": "t", "tool_input": {"command": "rm x"}}],
            num_turns=3, total_cost_usd=0.1, duration_ms=1000,
            usage={"input_tokens": 1, "cache_creation_input_tokens": 2,
                   "cache_read_input_tokens": 3, "output_tokens": 4}))
        log = install_answers(self.project, [
            {"stdout": str(missed), "exit": 0, "account": "p1"},
            {"stdout": str(denied), "exit": 0, "account": "p1"}, self.hang(), self.normal()])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 3)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (run,) = self.project.runs()
        (stored,) = [e for e in self.project.events(run) if e["event"] == "result_stored"
                     and (e["step"], e["visit"]) == ("draft", 1)]
        self.assertEqual(stored["turns"], 12)  # 2 + 3 + the normal fixture's 7
        self.assertAlmostEqual(stored["spend_usd"], 0.5821)
        self.assertEqual(stored["tokens"], {"input": 13, "cache_write": 25, "cache_read": 37, "output": 49})
        self.assertAlmostEqual(stored["wall_seconds"], 13.845)

    def test_an_agent_result_published_before_its_event_is_recorded_with_its_use(self):
        log = install_answers(self.project, [self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (run,) = self.project.runs()
        lines = (run / "events.jsonl").read_text().splitlines(keepends=True)
        last = next(i for i, line in enumerate(lines) if json.loads(line)["event"] == "result_stored")
        original = json.loads(lines[last])
        for member in ("turns", "wall_seconds", "spend_usd"):
            self.assertTrue(original[member], member)
        self.assertIn("startup_seconds", original)
        self.assertTrue(any(original["tokens"].values()))
        (run / "events.jsonl").write_text("".join(lines[:last]), encoding="utf-8")

        second = self.project.deliver(procedures)

        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        (stored,) = [e for e in self.project.events(run) if e["event"] == "result_stored"]
        self.assertEqual(stored, original)
        self.assertEqual(len(self.records(log)), 1)

    def test_a_second_interruption_resumes_again_under_the_next_attempt(self):
        log = install_answers(self.project, [self.hang(), self.hang(), self.normal()])
        procedures = one_step(self.project)
        self.kill_during_hang(procedures, log, 1)
        self.kill_during_hang(procedures, log, 2)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (run,) = self.project.runs()
        records = self.records(log)
        self.assertEqual(len(records), 3)
        session = after(records[0]["argv"], "--session-id")
        self.assertEqual([after(r["argv"], "--resume") for r in records[1:]], [session, session])
        events = self.project.events(run)
        self.assertEqual([e["attempt"] for e in events if e["event"] == "session_resuming"],
                         [2, 3])
        for attempt in (2, 3):
            self.assertTrue((run / f"sessions/draft.1.continue-{attempt}.prompt.md").exists())
        self.assertEqual(self.entered(run), [1])

    def faulted_then_normal(self, first: dict, code: int = 1) -> None:
        log = install_answers(self.project, [first, self.normal()])
        procedures = one_step(self.project)
        faulted = self.project.deliver(procedures)
        self.assertEqual(faulted.returncode, code, faulted.stdout + faulted.stderr)
        session = after(self.records(log)[0]["argv"], "--session-id")
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (run,) = self.project.runs()
        records = self.records(log)
        self.assertEqual(len(records), 2)
        self.assertIn("--session-id", records[1]["argv"])
        self.assertNotIn("--resume", records[1]["argv"])
        self.assertNotEqual(after(records[1]["argv"], "--session-id"), session)
        self.assertEqual(self.entered(run), [1, 2])
        self.assertEqual(len(run_continued(self.project.events(run))), 1)
        self.assertFalse([e for e in self.project.events(run) if e["event"] == "session_resuming"])

    def test_a_visit_that_faulted_with_no_structured_reply_is_entered_again_under_a_new_visit(self):
        empty = self.project.tmp / "empty.json"
        empty.write_bytes(b"")
        self.faulted_then_normal({"stdout": str(empty), "exit": 1, "account": "p1"})

    def test_a_visit_stopped_on_a_denied_shell_command_is_entered_again_under_a_new_visit(self):
        denied = self.denying("rm -rf x")
        log = install_answers(self.project, [denied, denied, self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        session = after(self.records(log)[0]["argv"], "--session-id")
        self.assertEqual(after(self.records(log)[1]["argv"], "--resume"), session)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (run,) = self.project.runs()
        records = self.records(log)
        self.assertEqual(len(records), 3)
        self.assertIn("--session-id", records[2]["argv"])
        self.assertNotIn("--resume", records[2]["argv"])
        self.assertNotEqual(after(records[2]["argv"], "--session-id"), session)
        self.assertEqual(self.entered(run), [1, 2])
        self.assertEqual(len(run_continued(self.project.events(run))), 1)
        resuming = [e for e in self.project.events(run) if e["event"] == "session_resuming"]
        self.assertEqual([e["visit"] for e in resuming], [1])

    def test_a_stale_earlier_result_still_rewinds_before_the_interrupted_session(self):
        log = install_answers(self.project, [self.hang(), self.normal()])
        procedures = write_procedures(self.project, [
            step("a", "count-a", "draft", holds="live"),
            agent_step("draft", "implementer", {"drafted": "done", "stuck": "needs-owner"})])
        self.kill_during_hang(procedures, log, 1)
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (run,) = self.project.runs()
        self.assertEqual(self.project.calls("a"), 2)
        records = self.records(log)
        self.assertNotEqual(after(records[1]["argv"], "--session-id"),
                            after(records[0]["argv"], "--session-id"))
        self.assertEqual(self.entered(run), [1, 2])

    def test_an_entered_visit_with_no_recorded_session_is_entered_again_under_a_new_visit(self):
        procedures, log, run, _ = self.delivered_once()
        self.cut(run, "step_entered", drop=("results/draft.1.json", "sessions/draft.1.json",
                                            "sessions/draft.1.system.md",
                                            "sessions/draft.1.prompt.md"))
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertIn("--session-id", records[1]["argv"])
        self.assertNotIn("--resume", records[1]["argv"])
        self.assertEqual(self.entered(run), [1, 2])
        self.assertEqual(len(run_continued(self.project.events(run))), 1)

    def test_a_visit_whose_result_is_stored_without_an_outcome_is_entered_again_under_a_new_visit(self):
        procedures, log, run, session = self.delivered_once()
        self.cut(run, "result_stored")
        lines = (run / "events.jsonl").read_text().splitlines()
        stored = json.loads(lines[-1])
        del stored["outcome"]
        lines[-1] = json.dumps(stored, sort_keys=True, separators=(",", ":"))
        (run / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertEqual(len(records), 2)
        self.assertNotEqual(after(records[1]["argv"], "--session-id"), session)
        self.assertNotIn("--resume", records[1]["argv"])
        self.assertEqual(self.entered(run), [1, 2])
        self.assertEqual(len(run_continued(self.project.events(run))), 1)
        self.assertTrue((run / "results/draft.2.json").exists())

    def test_a_visit_that_stopped_at_quota_wait_is_entered_again_under_a_new_visit(self):
        empty = self.project.tmp / "empty.json"
        empty.write_bytes(b"")
        all_out = {"stdout": str(empty), "exit": 75, "account": None,
                   "all_out": {"resumes_at": "2026-11-24T12:00:00Z"}}
        log = install_answers(self.project, [all_out, self.normal()])
        procedures = one_step(self.project)
        first = self.project.deliver(procedures)
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        self.assertEqual(json.loads(first.stdout)["end"], "quota-wait")
        session = after(self.records(log)[0]["argv"], "--session-id")
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (run,) = self.project.runs()
        records = self.records(log)
        self.assertEqual(len(records), 2)
        self.assertNotEqual(after(records[1]["argv"], "--session-id"), session)
        self.assertNotIn("--resume", records[1]["argv"])
        self.assertEqual(self.entered(run), [1, 2])
        events = self.project.events(run)
        (continued,) = run_continued(events)
        at = events.index(continued)
        self.assertLess(max(i for i, e in enumerate(events) if e["event"] == "wait_started"), at)
        self.assertLess(max(i for i, e in enumerate(events)
                            if e["event"] == "stop_reached" and e["stop"] == "quota-wait"), at)
        self.assertFalse([e for e in events if e["event"] == "session_resuming"])

    def test_a_visit_that_stopped_by_request_is_entered_again_under_a_new_visit(self):
        procedures, log, run, session = self.delivered_once()
        self.cut(run, "session_starting", drop=("results/draft.1.json", "sessions/draft.1.json"))
        engine_ledger.append_event(run, {
            "event": "stop_reached", "at": rfc(datetime.now(timezone.utc)), "step": "draft",
            "stop": "stopped-by-request", "need": "retry"})
        done = self.project.deliver(procedures)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        records = self.records(log)
        self.assertNotEqual(after(records[1]["argv"], "--session-id"), session)
        self.assertNotIn("--resume", records[1]["argv"])
        self.assertEqual(self.entered(run), [1, 2])
        self.assertEqual(len(run_continued(self.project.events(run))), 1)


AT = "2026-11-21T16:02:31Z"
ZERO_TOKENS = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}


class AdoptStagedTest(unittest.TestCase):
    """`engine_resume.adopt_staged` over a run directory a cut left with a result file and its staged event."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = engine_ledger.create_run(
            project="example/project", issue=1511, procedure="toy",
            procedures_dir=Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures",
            platform_revision="0" * 40, host="host-a", inputs={"issue": 1511},
            now=datetime(2026, 11, 21, tzinfo=timezone.utc), token="a1b2", root=Path(self.tmp.name))

    def enter(self, step_id: str, visit: int) -> None:
        engine_ledger.append_event(self.run, {"event": "step_entered", "at": AT, "step": step_id,
                                              "visit": visit, "stage": "setup"})

    def store(self, step_id: str, visit: int, **overrides) -> None:
        arguments = dict(result={"verdict": "ok"}, at="2026-11-21T16:02:40Z", wall_seconds=0.0,
                         turns=0, tokens=dict(ZERO_TOKENS), spend_usd=0)
        arguments.update(overrides)
        engine_ledger.store_result(self.run, step=step_id, visit=visit, **arguments)

    def cut_before_result(self) -> list[dict]:
        """Truncate the ledger before its last `result_stored`, leaving the result file and the staged event."""
        path = self.run / "events.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        last = max(i for i, line in enumerate(lines) if json.loads(line)["event"] == "result_stored")
        path.write_text("".join(lines[:last]), encoding="utf-8")
        return engine_ledger.replay(path)

    def events(self) -> list[dict]:
        return engine_ledger.replay(self.run / "events.jsonl")

    def command(self, step_id: str, visit: int) -> engine_core.RunCommand:
        return engine_core.RunCommand(step_id, visit, "c", None, ())

    def test_a_pending_visits_staged_result_is_recorded_as_staged(self):
        self.enter("a", 1)
        self.store("a", 1, outcome="made", wall_seconds=2.5, turns=0,
                   tokens={"input": 1, "cache_write": 2, "cache_read": 3, "output": 4}, spend_usd=0.25)
        ledger = self.cut_before_result()
        staged = engine_ledger.staged_event(self.run, "a", 1)
        self.assertEqual(staged["spend_usd"], 0.25)

        adopted = engine_resume.adopt_staged(self.run, ledger, self.command("a", 1))

        self.assertEqual(self.events()[len(ledger):], [staged])
        self.assertEqual(adopted, self.events())

    def test_a_reply_whose_own_field_is_bound_keeps_its_staged_outcome(self):
        self.enter("draft", 1)
        self.store("draft", 1, result={"bound": "done"}, outcome="done")
        ledger = self.cut_before_result()
        action = engine_core.StartSession("draft", 1, "r", "p.md", "r.reply.json", ())

        engine_resume.adopt_staged(self.run, ledger, action)

        self.assertEqual(self.events()[-1]["outcome"], "done")

    def test_a_result_file_with_no_staged_event_is_not_adopted(self):
        self.enter("a", 1)
        self.store("a", 1, outcome="made")
        ledger = self.cut_before_result()
        engine_ledger.staged_path(self.run, "a", 1).unlink()

        adopted = engine_resume.adopt_staged(self.run, ledger, self.command("a", 1))

        self.assertIs(adopted, ledger)
        self.assertEqual(self.events(), ledger)

    def test_an_orphan_of_a_rewound_visit_is_not_adopted(self):
        self.enter("a", 1)
        self.store("a", 1, outcome="made")
        self.cut_before_result()
        engine_ledger.append_event(self.run, {"event": "run_continued", "at": AT, "step": "a", "visit": 1})
        self.enter("a", 2)
        ledger = self.events()

        adopted = engine_resume.adopt_staged(self.run, ledger, self.command("a", 2))

        self.assertIs(adopted, ledger)
        self.assertEqual(self.events(), ledger)

    def test_a_waiting_group_members_staged_result_is_recorded(self):
        self.enter("g", 1)
        self.enter("m", 1)
        self.store("m", 1, outcome="made")
        ledger = self.cut_before_result()
        staged = engine_ledger.staged_event(self.run, "m", 1)
        action = engine_core.RunGroup("g", 1, (self.command("m", 1),))

        engine_resume.adopt_staged(self.run, ledger, action)

        self.assertEqual(self.events()[len(ledger):], [staged])

    def test_a_pending_action_re_enters_its_own_visit_only_when_entered(self):
        action = self.command("a", 1)
        self.enter("a", 1)
        self.assertEqual(engine_resume.pending_reentry(action, self.events()),
                         engine_core.Reentry("a", 1, ()))
        self.assertIsNone(engine_resume.pending_reentry(action, []))


class UnchangedReadTest(unittest.TestCase):
    """`engine_resume.unchanged` over a read step whose stored result a later step consumes field by field."""

    PROCEDURE = {"format": 1, "inputs": ["issue"], "stops": {},
                 "steps": [{"id": "r", "stage": "setup", "kind": "command", "command": "c", "holds": "read",
                            "in": ["run.issue"], "on": {"clear": "done", "failed": "done", "refused": "done"}}]}
    STORED = {"verdict": "clear", "issue_text": "the issue as first read", "branch": "issue-1-a",
              "published": None}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = engine_ledger.create_run(
            project="example/project", issue=1, procedure="toy",
            procedures_dir=Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures",
            platform_revision="0" * 40, host="host-a", inputs={"issue": 1},
            now=datetime(2026, 11, 21, tzinfo=timezone.utc), token="a1b2", root=Path(self.tmp.name))
        engine_ledger.append_event(self.run, {"event": "step_entered", "at": AT, "step": "r", "visit": 1,
                                              "stage": "setup"})
        engine_ledger.store_result(self.run, step="r", visit=1, result=self.STORED, at=AT, wall_seconds=0.0,
                                   turns=0, tokens=dict(ZERO_TOKENS), spend_usd=0, outcome="clear")

    def read_again(self, result: dict, outcome: str = "clear") -> bool:
        ran = SimpleNamespace(timed_out=False, outcome=outcome, result=result)
        return engine_resume.unchanged(self.PROCEDURE, {"issue": 1}, engine_ledger.replay(self.run / "events.jsonl"),
                                       ("r",), run_dir=self.run, events=lambda part: [],
                                       rerun=lambda pending: ran)

    def test_a_read_that_answers_with_the_outcome_and_result_it_stored_is_unchanged(self):
        self.assertTrue(self.read_again(dict(self.STORED)))

    def test_a_read_that_keeps_its_outcome_but_changes_a_result_field_is_changed(self):
        for field, value in (("issue_text", "the issue as edited"), ("branch", "issue-1-b")):
            with self.subTest(field=field):
                self.assertFalse(self.read_again({**self.STORED, field: value}))

    def test_a_read_whose_quoted_claim_was_only_renewed_by_the_run_is_unchanged(self):
        claim = "<!-- agent:claim v1 issue=1 holder=h/1 branch=issue-1-a renewed={} -->\nClaimed by h/1."
        text = "# Title\n\nBody\n\n## Comment 1\n\n" + claim
        run = engine_ledger.create_run(
            project="example/project", issue=2, procedure="toy",
            procedures_dir=Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures",
            platform_revision="0" * 40, host="host-a", inputs={"issue": 2},
            now=datetime(2026, 11, 22, tzinfo=timezone.utc), token="a1b2", root=Path(self.tmp.name))
        engine_ledger.append_event(run, {"event": "step_entered", "at": AT, "step": "r", "visit": 1,
                                         "stage": "setup"})
        engine_ledger.store_result(run, step="r", visit=1, result={**self.STORED, "issue_text": text.format(1)},
                                   at=AT, wall_seconds=0.0, turns=0, tokens=dict(ZERO_TOKENS), spend_usd=0,
                                   outcome="clear")
        ledger = engine_ledger.replay(run / "events.jsonl")

        def again(issue_text: str) -> bool:
            ran = SimpleNamespace(timed_out=False, outcome="clear",
                                  result={**self.STORED, "issue_text": issue_text})
            return engine_resume.unchanged(self.PROCEDURE, {"issue": 2}, ledger, ("r",), run_dir=run,
                                           events=lambda part: [], rerun=lambda pending: ran)

        self.assertTrue(again(text.format(7)))
        self.assertFalse(again(text.format(7).replace("Body", "Edited body")))
        self.assertFalse(again(text.format(7).replace("branch=issue-1-a", "branch=issue-1-b")))

    def test_a_read_whose_published_pull_request_is_the_only_change_is_unchanged(self):
        """Fault caught: the run's own publication of its draft changes `published`, so every continue after it
        (an answer at `direct-fix`) was rewound to preflight instead of re-entering the `again` step (issue 2523)."""
        self.assertTrue(self.read_again({**self.STORED, "published": 7}))
        self.assertFalse(self.read_again({**self.STORED, "published": 7, "branch": "issue-1-b"}))

    def test_a_read_that_changes_its_outcome_is_changed(self):
        self.assertFalse(self.read_again(dict(self.STORED), outcome="failed"))

    def test_a_read_whose_stored_result_cannot_be_read_is_changed(self):
        (self.run / "results" / "r.1.json").write_text("{", encoding="utf-8")

        self.assertFalse(self.read_again(dict(self.STORED)))


class EndedTest(unittest.TestCase):
    """`engine_resume.ended` over child runs a `RunTree` stops or ends by hand."""

    STEPS = [{"id": "look", "kind": "command", "command": "issue-setup", "subcommand": "look"}]

    def test_ended_answers_the_procedure_stop_name_none_for_an_engine_stop_and_done_for_a_done_child(self):
        scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, scratch, ignore_errors=True)
        tree = RunTree(self, scratch / "runs")
        root = tree.run("deliver", self.STEPS, issue=1512, inputs={})

        def child() -> Path:
            return tree.run("deliver", self.STEPS, issue=1512, inputs={}, parent=root.name)

        at_stop, denied, finished = child(), child(), child()
        tree.stopped(at_stop, "look", "awaiting-look")
        self.assertNotIn("awaiting-look", engine_resume.ENGINE_STOPS)
        tree.stopped(denied, "look", "tool-denied")
        self.assertIn("tool-denied", engine_resume.ENGINE_STOPS)
        tree.done(finished)

        answers = [engine_resume.ended(run) for run in (at_stop, denied, finished)]
        self.assertEqual(answers, ["awaiting-look", None, "done"])
        self.assertEqual(len(set(answers)), 3)


class DeniedRecordTest(unittest.TestCase):
    """`engine_resume.resumed` over a record that holds denials and no re-ask (the launcher stand-in never
    prints a reading for an all-out launch, so the record is written by hand)."""

    LEDGER = [{"event": "step_entered", "step": "draft", "visit": 1},
              {"event": "session_starting", "step": "draft", "visit": 1, "session": "s-1"}]

    def resumed(self, exit_code: int):
        with tempfile.TemporaryDirectory() as scratch:
            run = Path(scratch)
            (run / "sessions").mkdir()
            denial = {"tool_name": "Bash", "tool_use_id": "toolu_01", "tool_input": {"command": "rm x"}}
            (run / "sessions/draft.1.json").write_text(json.dumps(
                {"attempt": 1, "denials": [denial], "exit_code": exit_code}), encoding="utf-8")
            return engine_resume.resumed(run, self.LEDGER, "draft", 1)

    def test_a_refused_launch_cut_before_its_stop_was_recorded_resumes_with_the_tool_denied_stop(self):
        resumed = self.resumed(0)
        self.assertIsNotNone(resumed)
        self.assertIn(repr("rm x"), resumed.stop)

    def test_an_all_out_launch_holding_denials_is_entered_again_not_stopped_tool_denied(self):
        self.assertIsNone(self.resumed(engine_session.ALL_OUT_EXIT))


class AnsweredRecordTest(unittest.TestCase):
    """`engine_resume.resumed` over a launch that answered and stored its record, cut before its result was stored."""

    LEDGER = [{"event": "step_entered", "step": "build", "visit": 1},
              {"event": "session_starting", "step": "build", "visit": 1, "session": "s-1"},
              {"event": "process_started", "step": "build", "visit": 1},
              {"event": "session_answered", "step": "build", "visit": 1, "session": "s-1", "attempt": 1}]

    def resumed(self, ledger: list[dict], **record):
        with tempfile.TemporaryDirectory() as scratch:
            run = Path(scratch)
            (run / "sessions").mkdir()
            (run / "sessions/build.1.json").write_text(json.dumps(
                {"attempt": 1, "denials": [], "exit_code": 0, **record}), encoding="utf-8")
            return engine_resume.resumed(run, ledger, "build", 1)

    def test_a_visit_cut_after_its_answered_launch_stored_its_record_resumes_that_session(self):
        resumed = self.resumed(self.LEDGER)

        self.assertIsNotNone(resumed)
        self.assertEqual((resumed.session, resumed.resume, resumed.attempt), ("s-1", True, 2))

    ANSWER = engine_session.Launched(1, b"\xff{}", b"warn\n", 2.5, True, (7,))

    def resumed_with_answer(self, ledger: list[dict], attempt: int = 1, **record):
        with tempfile.TemporaryDirectory() as scratch:
            run = Path(scratch)
            (run / "sessions").mkdir()
            (run / "sessions/build.1.json").write_text(json.dumps(
                {"attempt": attempt, "denials": [], "exit_code": 0, **record}), encoding="utf-8")
            engine_session.store_answered(run, ("build", 1, attempt), self.ANSWER, "p1")
            return engine_resume.resumed(run, ledger, "build", 1)

    def test_a_visit_cut_after_its_answer_was_stored_replays_that_answer_and_launches_nothing(self):
        resumed = self.resumed_with_answer(self.LEDGER)

        self.assertEqual((resumed.attempt, resumed.answered), (1, (self.ANSWER, "p1")))

    def test_a_visit_cut_after_the_answer_of_a_later_attempt_replays_that_attempt(self):
        ledger = [*self.LEDGER, {"event": "session_resuming", "step": "build", "visit": 1, "session": "s-1",
                                 "attempt": 2},
                  {"event": "session_answered", "step": "build", "visit": 1, "session": "s-1", "attempt": 2}]

        resumed = self.resumed_with_answer(ledger, attempt=2)

        self.assertEqual((resumed.attempt, resumed.answered), (2, (self.ANSWER, "p1")))

    def test_a_stored_answer_the_ledger_never_announced_is_not_replayed(self):
        resumed = self.resumed_with_answer(self.LEDGER[:3])

        self.assertEqual((resumed.attempt, resumed.answered), (2, None))

    def test_a_stored_answer_whose_record_saved_a_re_ask_is_not_replayed(self):
        resumed = self.resumed_with_answer(self.LEDGER, retry="Ask again.")

        self.assertEqual((resumed.attempt, resumed.text, resumed.answered), (2, "Ask again.", None))

    def test_a_stored_answer_reads_back_whole(self):
        with tempfile.TemporaryDirectory() as scratch:
            engine_session.store_answered(Path(scratch), ("build", 1, 1), self.ANSWER, "p1")

            self.assertEqual(engine_session.stored_answer(Path(scratch), "build", 1, 1), (self.ANSWER, "p1"))
            self.assertIsNone(engine_session.stored_answer(Path(scratch), "build", 1, 2))

    def test_a_visit_whose_answered_launch_stored_its_record_and_whose_stop_was_recorded_is_entered_again(self):
        stopped = [*self.LEDGER, {"event": "stop_reached", "step": "build", "visit": 1, "stop": "engine-fault"}]

        self.assertIsNone(self.resumed(stopped))


if __name__ == "__main__":
    unittest.main()
