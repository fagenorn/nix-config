"""A run continues across an engine update (ADR-delivery-027): its procedure copy is migrated when the active commands refuse it.

Each case runs `engine deliver` as a child process against a built fixture project, a fake tracker and a stubbed
launcher (`tests/engine_stubbed_world.py`); the older engine is a copy of `python/` (`tests/engine_older.py`).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import os
import sys
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine, engine_ledger, engine_shell, engine_stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_older import older_engine
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_stubbed_world import IMPLEMENTED
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_resume import orphan_sleeper, rfc
from tests.test_engine_stop import gone
from tests.test_engine_stubbed_run import Scenario

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def sums_digest(directory: Path) -> str:
    """The sha256 of the `SHA256SUMS` a copy of the procedures in `directory` holds."""
    return hashlib.sha256((directory / "SHA256SUMS").read_bytes()).hexdigest()


def source_digest(directory: Path) -> str:
    """The same digest, computed from the procedure files of a directory that holds no `SHA256SUMS`."""
    lines = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                    for path in sorted(directory.iterdir()) if path.suffix in (".json", ".md"))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def without_landing_step(tmp: Path) -> Path:
    """A copy of the shipped procedures whose `deliver` has no `landing` step: it is `land-out` there."""
    source = tmp / "procedures-without-landing"
    shutil.copytree(PROCEDURES, source)
    path = source / "deliver.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    for step in document["steps"]:
        if step["id"] == "landing":
            step["id"] = "land-out"
        step["on"] = {outcome: "land-out" if target == "landing" else target for outcome, target in step["on"].items()}
    for stop in document["stops"].values():
        if stop.get("reenter") == "landing":
            stop["reenter"] = "land-out"
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return source


class EngineUpdateContinueTest(Scenario):
    def test_a_run_stopped_mid_landing_before_an_outcome_was_added_continues_to_a_merge_and_records_its_migration(self):
        run = self.stubbed(forge_events=("steal-lock",))
        older = older_engine(run.tmp)
        self.stopped(run, run.deliver(engine=older), "land-contended", "retry")
        root = run.runs()[0]
        started_on = sums_digest(root / "procedure")
        self.assertEqual(run.pulls()[0]["state"], "OPEN")  # nothing is merged before the update
        run.forge.ref_store(run.fixture.slug, {})  # the other pull request's lock is released

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(len(run.runs()), 1)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")  # the updated engine merged it
        migrated = [e for e in run.events(root) if e["event"] == "procedure_migrated"]
        self.assertEqual(len(migrated), 1)
        self.assertEqual(migrated[0]["from"], started_on)
        self.assertEqual(migrated[0]["to"], source_digest(PROCEDURES))
        self.assertEqual(migrated[0]["changed"], ["land-attempt/find-pull", "land-attempt/opened",
                                                  "look/find-pull", "look/opened"])
        self.assertEqual(sums_digest(root / "procedure"), migrated[0]["to"])
        self.assertEqual(sums_digest(root / f"procedure-{started_on}"), started_on)

    def test_a_continue_whose_stop_step_is_gone_from_the_active_procedures_stops_procedure_moved(self):
        run = self.stubbed(lock_release_fails=True)
        self.stopped(run, run.deliver(engine=older_engine(run.tmp)), "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        copy = {str(path.relative_to(root)): path.read_bytes() for path in sorted((root / "procedure").iterdir())}
        before = len(run.events(root))

        moved = run.deliver(without_landing_step(run.tmp))

        line = self.stopped(run, moved, "procedure-moved", "owner-decision")
        self.assertEqual(line["run"], root.name)
        events = run.events(root)
        self.assertEqual(len(events), before + 1)
        self.assertEqual({key: events[-1][key] for key in ("event", "step", "stop", "need")},
                         {"event": "stop_reached", "step": "landing", "stop": "procedure-moved",
                          "need": "owner-decision"})
        self.assertEqual({str(path.relative_to(root)): path.read_bytes() for path in sorted((root / "procedure").iterdir())},
                         copy)
        self.assertEqual(sorted(path.name for path in root.iterdir() if path.name.startswith(("procedure-", ".procedure"))), [])
        history = [json.loads(line) for line in (run.world.home / ".agents/state/engine/history.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual([(line["run"], line["end"], line["need"]) for line in history][-1],
                         (root.name, "procedure-moved", "owner-decision"))

    def test_a_continue_that_stops_procedure_moved_ends_the_process_group_the_killed_engine_left_first(self):
        run = self.stubbed(lock_release_fails=True)
        self.stopped(run, run.deliver(engine=older_engine(run.tmp)), "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        entered = next(e for e in reversed(run.events(root)) if e["event"] == "step_entered")
        leftover = orphan_sleeper(self)
        with mock.patch.dict(os.environ, {"PATH": "/bin:/usr/bin"}):  # `ps`, whatever the scenario put on PATH
            started = engine_stop.process_started_at(leftover)
        engine_ledger.append_event(root, {
            "event": "process_started", "at": "2026-11-29T00:00:00Z", "step": entered["step"],
            "visit": entered["visit"], "pid": leftover, "started": rfc(started)})

        moved = run.deliver(without_landing_step(run.tmp))

        self.stopped(run, moved, "procedure-moved", "owner-decision")
        gone(self, leftover)

    def test_a_continue_finds_a_swap_cut_between_its_two_renames_and_finishes_it(self):
        run = self.stubbed(lock_release_fails=True)
        self.stopped(run, run.deliver(engine=older_engine(run.tmp)), "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        started_on = sums_digest(root / "procedure")
        engine_ledger.copy_procedures(PROCEDURES, root / ".procedure-next")
        engine_ledger.append_event(root, {"event": "procedure_migrated", "at": "2026-11-29T00:00:00Z", "from": started_on,
                                          "to": source_digest(PROCEDURES), "changed": ["land-attempt/find-pull"]})
        (root / "procedure").rename(root / f"procedure-{started_on}")  # the kill came here: no `procedure/` at all
        run.forge.ref_store(run.fixture.slug, run.forge.refs())

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(sums_digest(root / "procedure"), source_digest(PROCEDURES))
        self.assertEqual(sums_digest(root / f"procedure-{started_on}"), started_on)
        self.assertFalse((root / ".procedure-next").exists())
        self.assertEqual(len([e for e in run.events(root) if e["event"] == "procedure_migrated"]), 1)

    def test_an_installed_file_changed_mid_run_stops_engine_updated_before_the_next_step(self):
        run = self.stubbed()
        installed = run.world.home / ".agents/share"
        was = (installed / "host-declaration.json").read_bytes()
        now = json.dumps({**json.loads(was), "schema_version": 1, "routes": {
            **json.loads(was)["routes"], "engine": {"support": "supported", "agent_slots": 9}}}, indent=2) + "\n"
        run.answer("implement#1", {**IMPLEMENTED, "install": {"path": ".agents/share/host-declaration.json", "text": now}})
        run.answer("implement#2", {"reply": IMPLEMENTED["reply"], "same_head": {}})  # the continued call walks one more

        first = run.deliver()

        line = self.stopped(run, first, "engine-updated", "retry")
        reloading = [(directory, event) for directory in run.run_dirs() for event in run.events(directory)
                     if event["event"] == "engine_reloading"]
        self.assertEqual(len(reloading), 1)
        directory, event = reloading[0]
        self.assertEqual(event["from"], {"host-declaration.json": hashlib.sha256(was).hexdigest(),
                                         "platform-revision.json": None})
        self.assertEqual(event["to"], {"host-declaration.json": hashlib.sha256(now.encode("utf-8")).hexdigest(),
                                       "platform-revision.json": None})
        events = run.events(directory)
        stop = events[-1]
        self.assertEqual((events[-2]["event"], stop["event"], stop["stop"], stop["need"]),
                         ("engine_reloading", "stop_reached", "engine-updated", "retry"))
        self.assertEqual([e for e in events if e["event"] == "step_entered" and e["step"] == stop["step"]], [])
        self.assertEqual(run.events(run.runs()[0])[-1]["stop"], "engine-updated")
        self.assertEqual(line["run"], run.runs()[0].name)
        self.assertEqual([pull["state"] for pull in run.pulls()], [])

        second = run.deliver()

        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(run.line(second)["end"], "done")
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])
        self.assertEqual(run.events(directory)[-2:], events[-2:])  # the child's record of the stop stays
        root = run.events(run.runs()[0])
        at = next(i for i, e in enumerate(root) if e.get("stop") == "engine-updated")
        self.assertEqual(root[at + 1]["event"], "run_continued")  # the continue rewinds the root's stop

    def test_a_running_engine_whose_host_declaration_gains_a_member_it_does_not_know_reloads_and_its_checks_run(self):
        run = self.stubbed()
        record = run.tmp / "memory-floor.json"
        self.keep_fresh(record)
        installed = run.world.home / ".agents/share/host-declaration.json"
        now = json.dumps({**json.loads(installed.read_text(encoding="utf-8")), "verify_memory": {
            "floor_record": str(record), "default_run_gib": 1, "repository_run_gib": {}}}, indent=2) + "\n"
        run.answer("implement#1", {**IMPLEMENTED, "install": {"path": ".agents/share/host-declaration.json", "text": now}})
        run.answer("implement#2", {"reply": IMPLEMENTED["reply"], "same_head": {}})  # the reloaded call walks one more

        done = run.deliver(engine=older_engine(run.tmp))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        root = run.events(run.runs()[0])
        stop = next(i for i, e in enumerate(root) if e.get("stop") == "engine-updated")
        verification = next(i for i, e in enumerate(root) if e["event"] == "call" and e["step"] == "verification")
        self.assertLess(stop, verification)
        self.assertIn("run_continued", [e["event"] for e in root[stop + 1:verification]])
        self.assertEqual(sum(e["event"] == "engine_reloading" for d in run.run_dirs() for e in run.events(d)), 1)
        verify = self.child(run, "verify")
        event = next(e for e in run.events(verify) if e["event"] == "result_stored" and e["step"] == "checks")
        checks = json.loads((verify / event["result"]).read_text("utf-8"))
        self.assertEqual(checks["verdict"], "passed")
        history = run.slot_history()
        self.assertEqual(len(history), 2)
        self.assertNotIn("declaration", json.dumps(history))
        self.assertNotIn("declaration members", done.stdout + done.stderr)

    def keep_fresh(self, record: Path) -> None:
        """The memory floor's record, read again every half second: room for any run, never stale."""
        stopped = threading.Event()

        def write() -> None:
            while not stopped.is_set():
                temporary = record.with_suffix(".tmp")
                temporary.write_text(json.dumps({
                    "floor_bytes": 2 ** 30, "available_bytes": 2 ** 36,
                    "available_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}), encoding="utf-8")
                os.replace(temporary, record)
                stopped.wait(0.5)
        writer = threading.Thread(target=write, daemon=True)
        writer.start()
        self.addCleanup(writer.join)
        self.addCleanup(stopped.set)


class StartedProcessTest(unittest.TestCase):
    def test_the_installed_files_are_fingerprinted_before_the_issue_is_read(self):
        order: list[str] = []

        def fingerprint() -> dict:
            order.append("fingerprint")
            return {}

        def read(*_: object) -> None:
            order.append("read")

        snapshot = {"project": {"id": "p", "root": "/r"}, "bindings": {"tracker": {"repo_slug": "o/r"}}}
        with (mock.patch.object(engine_shell, "installed_fingerprint", fingerprint),
              mock.patch.object(engine_shell, "_resolve", return_value=(snapshot, mock.Mock())),
              mock.patch.object(engine_shell, "_guard", return_value=object()),
              mock.patch.object(engine_shell.engine_housekeeping, "tracker_identity", return_value="id"),
              mock.patch.object(engine_shell.engine_runs, "read_issue", read),
              mock.patch.object(engine_shell, "_admitted", side_effect=KeyboardInterrupt)):
            with self.assertRaises(KeyboardInterrupt):
                engine_shell.deliver(7, Path("/procedures"))

        self.assertEqual(order, ["fingerprint", "read"])

    def test_a_reload_names_the_procedures_only_when_the_caller_did(self):
        self.assertIsNone(engine.build_parser().parse_args(["deliver", "7"]).procedures)
        explicit = engine.build_parser().parse_args(["deliver", "7", "--procedures", str(engine.PROCEDURES_DIR)])
        self.assertEqual(explicit.procedures, engine.PROCEDURES_DIR)
        with mock.patch.object(engine.shutil, "which", return_value="/bin/engine"), mock.patch.object(engine.os, "execv") as execv:
            engine._reload(7, None, "outline")
            engine._reload(7, explicit.procedures, "outline")
        self.assertEqual([call.args[1] for call in execv.call_args_list], [
            ["/bin/engine", "deliver", "7", "--plan", "outline"],
            ["/bin/engine", "deliver", "7", "--plan", "outline", "--procedures", str(engine.PROCEDURES_DIR)]])

    def test_a_reload_names_the_plan_only_when_the_caller_did(self):
        self.assertIsNone(engine.build_parser().parse_args(["deliver", "7"]).plan)
        with mock.patch.object(engine.shutil, "which", return_value="/bin/engine"), mock.patch.object(engine.os, "execv") as execv:
            engine._reload(7, None, None)
            engine._reload(7, None, "blueprint")
        self.assertEqual([call.args[1] for call in execv.call_args_list], [
            ["/bin/engine", "deliver", "7"],
            ["/bin/engine", "deliver", "7", "--plan", "blueprint"]])


if __name__ == "__main__":
    unittest.main()
