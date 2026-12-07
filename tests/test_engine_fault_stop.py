"""An error that ends an engine walk is recorded as the run's stop `engine-fault` (issue 2328)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import (
    engine, engine_core, engine_housekeeping, engine_ledger, engine_resume, engine_rounds, engine_session, engine_shell,
    engine_stop,
)
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_deliver_on_dotnet import EngineProject, step
from tests.test_engine_ledger import FIXTURES, RUN, sibling_run

setUpModule = install_platform_manifest_in_environ

TIER = "integration"

RUN_NAME = "1511-20261122T090000Z-zzzz"
CRASHED_AT = {"event": "stop_reached", "step": "full-reprove", "stop": "engine-fault", "need": "retry"}


def without_at(event: dict) -> dict:
    return {key: value for key, value in event.items() if key != "at"}


class RecordFaultTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_of(self, events: str, name: str = RUN_NAME) -> Path:
        return sibling_run(self.tmp.name, name, events=events)

    def test_a_fault_after_a_transition_stops_at_the_step_that_took_it(self):
        run_dir = self.run_of("crashed.jsonl")
        engine_ledger.record_fault(run_dir, engine_core.CoreError("no value for 'full-mark.began_from'"))
        self.assertEqual(without_at(engine_ledger.replay(run_dir / "events.jsonl")[-1]),
                         {**CRASHED_AT, "fault": "no value for 'full-mark.began_from'"})

    def test_a_fault_after_a_transition_into_a_stop_names_the_step_not_the_stop(self):
        run_dir = self.run_of("stopped.jsonl")
        lines = (FIXTURES / "stopped.jsonl").read_text().splitlines(keepends=True)
        (run_dir / "events.jsonl").write_text("".join(lines[:5]))
        engine_ledger.record_fault(run_dir, RuntimeError("boom"))
        self.assertEqual(engine_ledger.replay(run_dir / "events.jsonl")[-1]["step"], "scope")

    def test_a_fault_tagged_with_a_member_of_this_run_names_it_and_one_tagged_for_another_run_does_not(self):
        run_dir = self.run_of("crashed.jsonl")
        mine, other = RuntimeError("one"), RuntimeError("two")
        mine.fault_at, other.fault_at = (run_dir, "full-mark"), (run_dir.parent / "elsewhere", "full-mark")
        engine_ledger.record_fault(run_dir, mine)
        engine_ledger.record_fault(run_dir, other)
        self.assertEqual([e["step"] for e in engine_ledger.replay(run_dir / "events.jsonl")[-2:]],
                         ["full-mark", "full-reprove"])

    def test_a_fault_with_no_step_recorded_stops_at_deliver_and_an_empty_message_names_the_type(self):
        run_dir = self.run_of("crashed.jsonl")
        (run_dir / "events.jsonl").write_text("")
        engine_ledger.record_fault(run_dir, RuntimeError())
        last = engine_ledger.replay(run_dir / "events.jsonl")[-1]
        self.assertEqual((last["step"], last["fault"]), ("deliver", "RuntimeError"))

    def test_a_run_that_already_ended_gets_no_second_end(self):
        for name, events in (("1511-20261122T090000Z-aaaa", "stopped.jsonl"),
                             ("1511-20261122T090000Z-bbbb", "done.jsonl")):
            with self.subTest(events=events):
                run_dir = self.run_of(events, name)
                before = engine_ledger.replay(run_dir / "events.jsonl")
                engine_ledger.record_fault(run_dir, RuntimeError("boom"))
                self.assertEqual(engine_ledger.replay(run_dir / "events.jsonl"), before)

    def test_a_second_fault_after_an_engine_fault_stop_is_recorded_with_its_own_message(self):
        run_dir = self.run_of("crashed.jsonl")
        engine_ledger.record_fault(run_dir, RuntimeError("one"))
        engine_ledger.record_fault(run_dir, RuntimeError("two"))
        last = engine_ledger.replay(run_dir / "events.jsonl")[-2:]
        self.assertEqual([(e["stop"], e["fault"]) for e in last],
                         [("engine-fault", "one"), ("engine-fault", "two")])

    def test_the_history_line_of_a_faulted_run_ends_at_fault_though_its_engine_fault_stop_is_recorded(self):
        run_dir = self.run_of("crashed.jsonl")
        engine_ledger.record_fault(run_dir, RuntimeError("boom"))
        state = engine_ledger.fold(engine_ledger.read_run(run_dir), engine_ledger.replay(run_dir / "events.jsonl"),
                                   lambda pid, started: False)
        line = engine_housekeeping.history_line(state, datetime(2026, 11, 22, tzinfo=timezone.utc), fault=True)
        self.assertEqual((line["end"], line["need"]), ("fault", None))

    def test_a_child_stopped_at_engine_fault_is_walked_again(self):
        run_dir = self.run_of("crashed.jsonl")
        engine_ledger.record_fault(run_dir, RuntimeError("boom"))
        self.assertIsNone(engine_resume.ended(run_dir))


class FaultStopTest(unittest.TestCase):
    def deliver_faulting(self, project: EngineProject, procedures: Path, graded) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.TextIOWrapper(io.BytesIO(), encoding="utf-8")  # a command's stderr is forwarded in bytes
        with project.inside(), mock.patch.object(engine_shell, "_graded", graded), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = engine.main(["deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint"])
        err.flush()
        return code, out.getvalue(), err.buffer.getvalue().decode("utf-8")

    def test_a_step_whose_transition_raises_stops_the_run_at_engine_fault_naming_the_step_and_exits_1(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-json", "b"), step("b", "standin-json", "done")])
        real = engine_shell._graded

        def graded(run_dir, step_doc, visit, outcome, **kw):
            if step_doc["id"] == "b":
                raise RuntimeError("boom in b")
            return real(run_dir, step_doc, visit, outcome, **kw)

        code, out, err = self.deliver_faulting(project, procedures, graded)
        status = project.status(1512)
        self.assertEqual(code, engine_shell.EXIT_FAULT)
        self.assertEqual(out, "")
        self.assertEqual(len(err.splitlines()), 1)
        self.assertIn("boom in b", err)
        self.assertEqual(without_at(project.events(project.runs()[0])[-1]),
                         {"event": "stop_reached", "step": "b", "stop": "engine-fault", "need": "retry",
                          "fault": "boom in b"})
        self.assertEqual(json.loads(status.stdout)["stop"],
                         {"name": "engine-fault", "need": "retry", "fault": "boom in b"})

    def test_a_retry_whose_own_grading_raises_records_its_fault_and_exits_1_with_one_line(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-json", "b"), step("b", "standin-json", "done")])
        real = engine_shell._graded

        def raising(message):
            def graded(run_dir, step_doc, visit, outcome, **kw):
                if step_doc["id"] == "b":
                    raise RuntimeError(message)
                return real(run_dir, step_doc, visit, outcome, **kw)
            return graded

        self.deliver_faulting(project, procedures, raising("boom one"))
        run = project.runs()[0]
        before = project.events(run)
        code, out, err = self.deliver_faulting(project, procedures, raising("boom two"))
        self.assertEqual((code, out), (engine_shell.EXIT_FAULT, ""))
        self.assertEqual(len(err.splitlines()), 1)
        self.assertIn("boom two", err)
        added = project.events(run)[len(before):]
        self.assertEqual(without_at(added[-1]), {"event": "stop_reached", "step": "b", "stop": "engine-fault",
                                                 "need": "retry", "fault": "boom two"})
        self.assertEqual(json.loads(project.status(1512).stdout)["stop"],
                         {"name": "engine-fault", "need": "retry", "fault": "boom two"})

    def test_a_group_member_that_faults_is_named_though_a_sibling_entered_after_it(self):
        project = EngineProject(self)
        group = {"id": "g", "stage": "setup", "kind": "group", "holds": "run",
                 "members": [{"step": "x", "pass": ["ok"]}, {"step": "y", "pass": ["ok"]}],
                 "on": {"pass": "done", "blocked": "needs-owner"}}
        members = [{key: value for key, value in step(name, "standin-json", None).items() if key != "on"}
                   for name in ("x", "y")]
        procedures = project.procedures([group, *members])
        real, record = engine_shell._graded, engine_shell._record
        x_entered, y_graded = threading.Event(), threading.Event()

        def recording(run_dir, event, **fields):
            if event == "step_entered" and fields["step"] == "y":
                x_entered.wait(10)  # y enters strictly after x: the last entered step is the healthy sibling
            record(run_dir, event, **fields)
            if event == "step_entered" and fields["step"] == "x":
                x_entered.set()

        def graded(run_dir, step_doc, visit, outcome, **kw):
            if step_doc["id"] == "x":
                y_graded.wait(10)
                raise RuntimeError("boom in x")
            real(run_dir, step_doc, visit, outcome, **kw)
            y_graded.set()

        with mock.patch.object(engine_shell, "_record", recording):
            code, _, err = self.deliver_faulting(project, procedures, graded)
        self.assertEqual(code, engine_shell.EXIT_FAULT, err)
        last = project.events(project.runs()[0])[-1]
        self.assertEqual((last["stop"], last["step"], last["fault"]), ("engine-fault", "x", "boom in x"))

    def test_an_engine_that_is_ending_leaves_no_record(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-json", "b"), step("b", "standin-json", "done")])

        def graded(run_dir, step_doc, visit, outcome, **kw):
            raise RuntimeError("boom")

        with mock.patch.object(engine_session, "ending", return_value=True):
            code, _, _ = self.deliver_faulting(project, procedures, graded)
        self.assertEqual(code, 1)
        self.assertNotIn("stop_reached", [e["event"] for e in project.events(project.runs()[0])])

    def test_a_stop_the_parent_records_is_re_raised_and_records_nothing(self):
        for flow in (engine_session.EngineStop("quota-wait", "retry", "d"), engine_stop.Stopped()):
            with self.subTest(flow=type(flow).__name__), tempfile.TemporaryDirectory() as tmp:
                run_dir = sibling_run(tmp, RUN_NAME, events="crashed.jsonl")
                before = engine_ledger.replay(run_dir / "events.jsonl")
                with mock.patch.dict(os.environ, {"HOME": tmp}), \
                        mock.patch.object(engine_shell, "_walk", side_effect=flow), \
                        self.assertRaises(type(flow)):
                    engine_shell._walk_recorded(run_dir, None, None,
                                                lambda: datetime(2026, 11, 21, tzinfo=timezone.utc))
                self.assertEqual(engine_ledger.replay(run_dir / "events.jsonl"), before)


T = "2026-11-21T16:00:00Z"


def stop_event(stop: str, step: str = "scope", need: str = "owner-decision") -> dict:
    return {"at": T, "event": "stop_reached", "step": step, "stop": stop, "need": need}


class WalkedOnTest(unittest.TestCase):
    def test_a_call_whose_child_faulted_keeps_its_child_run(self):
        ledger = [{"at": T, "event": "step_entered", "stage": "building", "step": "build", "visit": 1},
                  {"at": T, "event": "call", "step": "build", "visit": 1, "child": "41-20261121T160000Z-c0a1",
                   "index": 0, "items": 1},
                  {**stop_event("engine-fault", "build", "retry"), "fault": "boom"}]
        self.assertEqual(engine_resume.named_children(ledger, "build", 1), {0: "41-20261121T160000Z-c0a1"})

    def test_the_standing_answer_stands_past_an_engine_fault(self):
        ledger = [stop_event("needs-owner"),
                  {"at": T, "event": "run_continued", "step": "scope", "answer": "use the blue one"},
                  stop_event("engine-fault", "scope", "retry")]
        self.assertEqual(engine_rounds.standing_answer(Path("/nonexistent"), ledger),
                         {"stop": "needs-owner", "text": "use the blue one"})

    def test_stopped_names_the_stop_before_an_engine_fault(self):
        self.assertEqual(engine_rounds._stopped([stop_event("needs-owner"), stop_event("engine-fault", "scope", "retry")]),
                         "needs-owner")

    def test_an_engine_fault_between_two_entries_does_not_break_a_repeated_stop(self):
        ledger = [stop_event("S", "build"), stop_event("S", "build"), stop_event("engine-fault", "build", "retry")]
        self.assertIs(engine_rounds.repeated_stop(ledger, "S", "owner-decision", [], "build"), True)

    def test_a_stop_request_is_taken_while_a_process_walks_on_past_an_engine_fault(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = sibling_run(tmp, RUN_NAME, events="crashed.jsonl")
            engine_ledger.record_fault(run_dir, RuntimeError("boom"))
            retry_started = "2099-01-01T00:00:00Z"
            held = engine_ledger.take_run_lock(run_dir, retry_started)
            try:
                self.assertEqual(engine_shell.request_stop(run_dir), {"pid": os.getpid(), "started": retry_started})
                self.assertTrue((run_dir / "stop-request").exists())
            finally:
                os.close(held)

    def test_a_stop_request_is_refused_while_the_faulting_process_that_recorded_the_fault_still_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = sibling_run(tmp, RUN_NAME, events="crashed.jsonl")
            engine_ledger.record_fault(run_dir, RuntimeError("boom"))
            held = engine_ledger.take_run_lock(run_dir, T)  # the faulting process took the lock before its fault
            try:
                self.assertIsNone(engine_shell.request_stop(run_dir))
                self.assertFalse((run_dir / "stop-request").exists())
            finally:
                os.close(held)

    def test_a_procedure_stop_that_faulted_before_it_was_recorded_is_recorded_on_the_retry_not_passed_over(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-fail", "done")])
        with project.inside(), mock.patch.object(engine_rounds, "stop_look", side_effect=RuntimeError("boom at stop")), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
            code = engine.main(["deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint"])
        self.assertEqual(code, 1)
        run = project.runs()[0]
        before = project.events(run)
        self.assertEqual((before[-1]["event"], before[-1]["step"], before[-1]["stop"], before[-1]["fault"]),
                         ("stop_reached", "a", "engine-fault", "boom at stop"))
        retry = project.deliver(procedures)
        self.assertEqual(retry.returncode, 3, retry.stderr)
        after = project.events(run)[len(before):]
        self.assertEqual([e["event"] for e in after if e["event"] in ("run_continued", "step_entered")], [])
        self.assertEqual((after[-1]["event"], after[-1]["step"], after[-1]["stop"], after[-1]["need"]),
                         ("stop_reached", "a", "needs-owner", "owner-decision"))

    def test_the_folded_engine_fault_stop_ends_at_the_next_decisive_event(self):
        base = engine_ledger.replay(FIXTURES / "crashed.jsonl")
        fault = {**stop_event("engine-fault", "full-reprove", "retry"), "fault": "boom"}
        entered = {"at": T, "event": "step_entered", "stage": "building", "step": "full-brief", "visit": 1}
        swept = {"at": T, "event": "process_stopped", "step": "full-reprove", "visit": 1, "cause": "stray", "ended": []}

        def fold(*more: dict):
            return engine_ledger.fold(RUN, [*base, *more], lambda pid, started: False)

        self.assertEqual(fold(fault).stop["name"], "engine-fault")
        self.assertIsNone(fold(fault, entered).stop)
        self.assertEqual(fold(fault, swept).stop["name"], "engine-fault")
        owner = stop_event("needs-owner")
        self.assertEqual(fold(owner, entered).stop, {"name": "needs-owner", "need": "owner-decision"})


if __name__ == "__main__":
    unittest.main()
