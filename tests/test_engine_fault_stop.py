"""An error that ends an engine walk is recorded as the run's stop `engine-fault` (issue 2328)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import (
    engine, engine_core, engine_housekeeping, engine_ledger, engine_resume, engine_session, engine_shell, engine_stop,
)
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_deliver import EngineProject, step
from tests.test_engine_ledger import FIXTURES, sibling_run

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


if __name__ == "__main__":
    unittest.main()
