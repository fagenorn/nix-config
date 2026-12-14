"""A run continues across an engine update (ADR-delivery-027): its procedure copy is migrated when the active commands refuse it.

Each case runs `engine deliver` as a child process against a built fixture project, a fake tracker and a stubbed
launcher (`tests/engine_stubbed_world.py`); the older engine is a copy of `python/` (`tests/engine_older.py`).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import (
    engine, engine_commands, engine_core, engine_ledger, engine_migrate, engine_resume, engine_session, engine_shell,
    engine_stop,
)
from tests.engine_fixture import AdoptedFixtures
from tests.engine_older import older_engine
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_update_support import NOW, source_digest, sums_digest
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_resume import orphan_sleeper, rfc
from tests.test_engine_stop import gone
from tests.test_engine_stubbed_run_on_dotnet import Scenario

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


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


def without_procedure(tmp: Path, name: str) -> Path:
    """A copy of the shipped procedures with no `<name>.json`: the active procedures have no such procedure."""
    source = tmp / f"procedures-without-{name}"
    shutil.copytree(PROCEDURES, source)
    (source / f"{name}.json").unlink()
    return source


def with_renamed_step(tmp: Path, procedure: str, step: str, renamed: str) -> Path:
    """A copy of the shipped procedures whose `procedure` calls its `step` `renamed`, every pointer to it following."""
    source = tmp / f"procedures-{procedure}-{renamed}"
    shutil.copytree(PROCEDURES, source)
    path = source / f"{procedure}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    for item in document["steps"]:
        item["id"] = renamed if item["id"] == step else item["id"]
        item["on"] = {outcome: renamed if target == step else target for outcome, target in item["on"].items()}
    for stop in document["stops"].values():
        stop["reenter"] = renamed if stop.get("reenter") == step else stop["reenter"]
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return source


def with_stop_reentering(tmp: Path, procedure: str, stop: str, step: str) -> Path:
    """A copy of the shipped procedures, every one of them checking, whose `procedure` stop `stop` re-enters `step`."""
    source = tmp / f"procedures-{procedure}-{stop}-{step}"
    shutil.copytree(PROCEDURES, source)
    path = source / f"{procedure}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["stops"][stop]["reenter"] = step
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return source


def with_landing_stop_moved(tmp: Path) -> Path:
    """A copy of the shipped procedures, every one of them checking, whose `deliver` lands a contended lock at the
    `main-red` stop and whose `main-red` and `land-contended` stops re-enter `land-gate`: the shipped ledger walk reaches
    `land-contended` and re-enters `verification`, another stop and another re-entry."""
    source = tmp / "procedures-landing-stop-moved"
    shutil.copytree(PROCEDURES, source)
    path = source / "deliver.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    for step in document["steps"]:
        if step["id"] == "landing":
            step["on"]["land-contended"] = "main-red"
    for stop in ("main-red", "land-contended"):
        document["stops"][stop]["reenter"] = "land-gate"
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return source


class EngineUpdateContinueTest(Scenario):
    def test_a_run_whose_copy_checks_and_lags_but_whose_ledger_reaches_another_stop_through_the_source_continues_on_its_copy(self):
        run = self.stubbed(forge_events=("steal-lock",))
        self.stopped(run, run.deliver(with_landing_stop_moved(run.tmp)), "main-red", "retry")
        root = run.runs()[0]
        started_on = sums_digest(root / "procedure")
        run.forge.ref_store(run.fixture.slug, {})  # the other pull request's lock is released

        done = run.deliver()  # the shipped procedures reach `land-contended` through the same ledger: another stop

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertEqual([e for e in run.events(root) if e["event"] == "procedure_migrated"], [])
        self.assertEqual(sums_digest(root / "procedure"), started_on)

    def test_a_run_whose_copy_checks_but_whose_stop_re_enters_another_step_than_the_active_procedures_is_migrated(self):
        run = self.stubbed(forge_events=("steal-lock",))
        self.stopped(run, run.deliver(with_stop_reentering(run.tmp, "deliver", "land-contended", "land-gate")),
                     "land-contended", "retry")
        root = run.runs()[0]
        started_on = sums_digest(root / "procedure")
        run.forge.ref_store(run.fixture.slug, {})  # the other pull request's lock is released

        done = run.deliver()  # the shipped procedures: the same stop re-enters `verification`

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        migrated = [e for e in run.events(root) if e["event"] == "procedure_migrated"]
        self.assertEqual([(e["from"], e["to"], e["changed"]) for e in migrated], [(started_on, source_digest(PROCEDURES), [])])
        self.assertEqual(sums_digest(root / "procedure"), source_digest(PROCEDURES))
        continued = [e for e in run.events(root) if e["event"] == "run_continued"]
        self.assertEqual(continued[-1]["step"], "verification")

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
        self.assertEqual(migrated[0]["changed"], ["land-answer/pull", "land-attempt/find-pull", "land-attempt/opened",
                                                  "look/find-pull", "look/opened", "publish/find-pull"])
        self.assertEqual(sums_digest(root / "procedure"), migrated[0]["to"])
        self.assertEqual(sums_digest(root / f"procedure-{started_on}"), started_on)

    def test_a_run_standing_in_a_landing_step_an_update_renames_continues_to_merge_and_records_its_reentry(self):
        run = self.stubbed()
        older = older_engine(run.tmp)

        def attempt() -> Path | None:
            return next((one for one in run.run_dirs() if not one.name.startswith(".") and (one / "events.jsonl").is_file()
                         and json.loads((one / "run.json").read_text("utf-8"))["procedure"] == "land-attempt"), None)

        def pushing() -> bool:  # the attempt entered its mutating push step
            return attempt() is not None and any(e["event"] == "step_entered" and e["step"] == "push"
                                                 for e in run.events(attempt()))
        walking = subprocess.Popen(run._engine_argv(None), cwd=run.fixture.root, env=run._engine_env(older),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.addCleanup(run.end_started)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and walking.poll() is None and not pushing():
            time.sleep(0.02)
        os.killpg(walking.pid, signal.SIGKILL)  # the engine is killed while the attempt stands in its landing steps
        walking.communicate()
        root, landing = run.runs()[0], attempt()
        self.assertFalse([e for e in run.events(root) if e["event"] == "stop_reached"])
        entered = [e["step"] for e in run.events(landing) if e["event"] == "step_entered"]
        stood = entered[-1]
        earlier = next(step for step in reversed(entered) if step != stood)  # the nearest earlier step the update keeps
        started_on = sums_digest(landing / "procedure")

        done = run.deliver(with_renamed_step(run.tmp, "land-attempt", stood, f"{stood}-again"))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        reentered = [e for e in run.events(landing) if e["event"] == "procedure_reentered"]
        self.assertEqual(len(reentered), 1)
        self.assertEqual((reentered[0]["from"], reentered[0]["step"], reentered[0]["stood"]), (started_on, earlier, stood))
        self.assertEqual(reentered[0]["to"], sums_digest(landing / "procedure"))
        self.assertEqual(sums_digest(landing / f"procedure-{started_on}"), started_on)
        self.assertEqual(run.events(root)[-1]["event"], "run_done")

    def test_a_continue_whose_stop_step_is_gone_from_the_active_procedures_re_enters_at_the_nearest_surviving_step(self):
        run = self.stubbed(lock_release_fails=True)
        self.stopped(run, run.deliver(engine=older_engine(run.tmp)), "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        entered = [e["step"] for e in run.events(root) if e["event"] == "step_entered"]
        self.assertEqual(entered[-1], "landing")
        started_on = sums_digest(root / "procedure")

        moved = run.deliver(without_landing_step(run.tmp))  # the run's stand-in step is gone: it re-enters before it

        self.stopped(run, moved, "unreleased-lock", "owner-decision")  # the same landing fault, reached through the new copy
        events = run.events(root)
        reentered = [e for e in events if e["event"] == "procedure_reentered"]
        self.assertEqual(len(reentered), 1)
        self.assertEqual((reentered[0]["from"], reentered[0]["to"], reentered[0]["step"], reentered[0]["stood"]),
                         (started_on, sums_digest(root / "procedure"), entered[-2], "landing"))
        self.assertEqual([e["event"] for e in events if e["event"] in ("procedure_migrated", "procedure_reentered")],
                         ["procedure_migrated", "procedure_reentered"])
        self.assertNotIn("procedure-moved", [e["stop"] for e in events if e["event"] == "stop_reached"])
        self.assertEqual(sums_digest(root / f"procedure-{started_on}"), started_on)

    def test_a_continue_whose_active_procedures_lack_the_run_procedure_stops_procedure_moved(self):
        run = self.stubbed(lock_release_fails=True)
        self.stopped(run, run.deliver(engine=older_engine(run.tmp)), "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        copy = {str(path.relative_to(root)): path.read_bytes() for path in sorted((root / "procedure").iterdir())}
        before = len(run.events(root))

        moved = run.deliver(without_procedure(run.tmp, "deliver"))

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

        moved = run.deliver(without_procedure(run.tmp, "deliver"))

        self.stopped(run, moved, "procedure-moved", "owner-decision")
        gone(self, leftover)

    def test_a_continue_that_stops_procedure_moved_ends_the_process_group_a_child_run_left(self):
        run = self.stubbed(lock_release_fails=True)
        self.stopped(run, run.deliver(engine=older_engine(run.tmp)), "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        child = run.children(root)[0]
        entered = next(e for e in reversed(run.events(child)) if e["event"] == "step_entered")
        leftover = orphan_sleeper(self)
        with mock.patch.dict(os.environ, {"PATH": "/bin:/usr/bin"}):  # `ps`, whatever the scenario put on PATH
            started = engine_stop.process_started_at(leftover)
        engine_ledger.append_event(child, {
            "event": "process_started", "at": "2026-11-29T00:00:00Z", "step": entered["step"],
            "visit": entered["visit"], "pid": leftover, "started": rfc(started)})

        moved = run.deliver(without_procedure(run.tmp, "deliver"))

        self.stopped(run, moved, "procedure-moved", "owner-decision")
        gone(self, leftover)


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


INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}


class RunFamilyTest(unittest.TestCase):
    """Runs built in a scratch runs root, with the engine's shell functions called directly."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-update-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        for patched in (mock.patch.object(engine_ledger, "runs_root", return_value=self.base / "runs"),
                        mock.patch.dict(os.environ, {"HOME": str(self.base)})):
            patched.start()
            self.addCleanup(patched.stop)

    def run_of(self, token: str, parent: Path | None = None) -> Path:
        return engine_ledger.create_run(
            project="project", issue=7, procedure="close-out", procedures_dir=PROCEDURES,
            platform_revision="revision", host="host", inputs=INPUTS, token=token, root=self.base / "runs",
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), parent=None if parent is None else parent.name)

    def leave_process(self, run_dir: Path) -> int:
        """A live process group the run's ledger names as its interrupted visit's."""
        pid = orphan_sleeper(self)
        engine_ledger.append_event(run_dir, {
            "event": "process_started", "at": NOW, "step": "read", "visit": 1, "pid": pid,
            "started": rfc(engine_stop.process_started_at(pid))})
        return pid

    def family(self) -> tuple[Path, Path]:
        root = self.run_of("aaaa")
        child = self.run_of("bbbb", root)
        engine_ledger.append_event(root, {"event": "call", "at": NOW, "step": "read", "visit": 1,
                                          "child": child.name, "index": 0, "items": 1})
        return root, child

    def test_the_procedure_moved_stop_of_a_root_ends_the_process_group_a_child_run_left(self):
        root, child = self.family()
        leftover = self.leave_process(child)

        code, line = engine_shell._stop_moved(root, engine_migrate.Moved("no such step"), {"pid": 1, "started": "x"},
                                              lambda: datetime(2026, 11, 29, tzinfo=timezone.utc))

        self.assertEqual((code, line["end"], line["need"]),
                         (engine_shell.EXIT_STOP, "procedure-moved", "owner-decision"))
        gone(self, leftover)

    def test_the_procedure_moved_stop_honors_a_stop_request_the_holder_accepted(self):
        root, _ = self.family()
        holder = {"pid": os.getpid(), "started": "2026-11-29T00:00:00Z"}
        engine_stop.write_request(root, holder)

        _, line = engine_shell._stop_moved(root, engine_migrate.Moved("no such step"), holder,
                                           lambda: datetime(2026, 11, 29, tzinfo=timezone.utc))

        self.assertEqual(line["end"], engine_stop.STOPPED_BY_REQUEST)
        self.assertFalse(engine_stop.request_path(root).exists())

    def test_a_child_whose_procedure_moved_ends_its_process_group_before_the_stop_is_raised(self):
        root, child = self.family()
        leftover = self.leave_process(child)
        descriptor = lambda *_: os.open(os.devnull, os.O_RDONLY)  # noqa: E731 - a lock descriptor `_release` closes
        action = mock.Mock(step="read", visit=1)
        with (mock.patch.object(engine_resume, "named_children", return_value={0: child.name}),
              mock.patch.object(engine_shell, "_lock_creation", descriptor),
              mock.patch.object(engine_shell, "_take_run_lock", descriptor),
              mock.patch.object(engine_migrate, "migrate", return_value=engine_migrate.Moved("no such step"))):
            with self.assertRaises(engine_session.EngineStop) as stopped:
                engine_shell._child(root, mock.Mock(), {"issue": 7}, {}, action, None, 0, 1, mock.Mock())

        self.assertEqual(stopped.exception.name, "procedure-moved")
        gone(self, leftover)


class StopRequestAfterAnEngineUpdateTest(unittest.TestCase):
    """A root whose last event is the `engine-updated` stop while an engine holds its lock is a call walked on."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-update-stop-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.root = engine_ledger.create_run(
            project="project", issue=7, procedure="deliver", procedures_dir=PROCEDURES,
            platform_revision="revision", host="host", inputs=INPUTS, token="aaaa", root=self.base / "runs",
            now=datetime(2026, 11, 29, tzinfo=timezone.utc))
        self.holder = {"pid": os.getpid(), "started": NOW}

    def ended_by(self, *events: dict) -> dict | None:
        for event in ({"event": "step_entered", "at": NOW, "step": "landing", "visit": 1, "stage": "landing"}, *events):
            engine_ledger.append_event(self.root, event)
        with mock.patch.object(engine_shell, "lock_holder", return_value=self.holder):
            return engine_shell.request_stop(self.root)

    def stop(self, name: str) -> dict:
        return {"event": "stop_reached", "at": NOW, "step": "landing", "stop": name, "need": "retry"}

    def test_a_request_is_accepted_while_an_engine_holds_the_lock_of_a_run_left_at_engine_updated(self):
        self.assertEqual(self.ended_by(self.stop("engine-updated")), self.holder)
        self.assertTrue(engine_stop.requested(self.root, self.holder))

    def test_a_request_is_still_refused_for_a_run_left_at_any_other_stop_or_done(self):
        for other in ("quota-wait", "tool-denied", "stopped-by-request", "owner-decision"):
            with self.subTest(stop=other):
                self.setUp()
                self.assertIsNone(self.ended_by(self.stop(other)))
                self.assertFalse((self.root / "stop-request").exists())
        self.setUp()
        self.assertIsNone(self.ended_by({"event": "run_done", "at": NOW}))

    def test_a_stop_request_is_refused_when_a_process_stopped_follows_the_end(self):
        swept = {"event": "process_stopped", "at": NOW, "step": "landing", "visit": 1, "cause": "stray",
                 "ended": [4242]}
        for name, end in (("a terminal stop", self.stop("owner-decision")),
                          ("run_done", {"event": "run_done", "at": NOW})):
            with self.subTest(end=name):
                self.setUp()
                self.assertIsNone(self.ended_by(end, swept))
                self.assertFalse((self.root / "stop-request").exists())

    def test_no_request_is_published_when_no_process_holds_the_lock(self):
        engine_ledger.append_event(self.root, self.stop("engine-updated"))
        self.assertIsNone(engine_shell.request_stop(self.root))


class AdoptStartedTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-adopt-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def adopted(self, pid: int, started: str) -> str:
        (self.base / engine_ledger.HOLDER_FILE).write_text(
            json.dumps({"pid": pid, "started": started}), encoding="utf-8")
        holder = {"pid": os.getpid(), "started": "2000-01-01T00:00:00Z"}
        engine_shell._adopt_started(self.base, holder)
        return holder["started"]

    def test_the_started_of_the_last_holder_is_kept_when_that_holder_is_this_process(self):
        began = engine_stop.process_started_at(os.getpid()).strftime("%Y-%m-%dT%H:%M:%SZ")

        self.assertEqual(self.adopted(os.getpid(), began), began)

    def test_a_holder_whose_started_lags_this_process_start_past_the_slack_is_kept_and_its_request_is_honoured(self):
        lagged = (engine_stop.process_started_at(os.getpid()) + timedelta(seconds=7)).strftime("%Y-%m-%dT%H:%M:%SZ")

        kept = self.adopted(os.getpid(), lagged)

        self.assertEqual(kept, lagged)
        holder = {"pid": os.getpid(), "started": kept}
        engine_stop.write_request(self.base, holder)
        self.assertTrue(engine_stop.requested(self.base, holder))
        engine_stop.clear(self.base)
        self.assertFalse(engine_stop.requested(self.base, holder))

    def test_the_started_of_a_holder_that_began_long_before_this_process_is_not_kept(self):
        self.assertEqual(self.adopted(os.getpid(), "2001-01-01T00:00:00Z"), "2000-01-01T00:00:00Z")  # a reused pid

    def test_the_started_of_another_process_is_not_kept(self):
        began = engine_stop.process_started_at(os.getpid()).strftime("%Y-%m-%dT%H:%M:%SZ")

        self.assertEqual(self.adopted(os.getpid() + 1, began), "2000-01-01T00:00:00Z")

    def test_a_run_with_no_holder_file_keeps_the_started_of_this_call(self):
        holder = {"pid": os.getpid(), "started": "2000-01-01T00:00:00Z"}

        engine_shell._adopt_started(self.base, holder)

        self.assertEqual(holder["started"], "2000-01-01T00:00:00Z")


class EngineChangedDuringStepTest(unittest.TestCase):
    OLD = {"platform-revision.json": None, "host-declaration.json": "a" * 64}
    NEW = {"platform-revision.json": None, "host-declaration.json": "b" * 64}

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-changed-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.run_dir = engine_ledger.create_run(
            project="project", issue=7, procedure="close-out", procedures_dir=PROCEDURES,
            platform_revision="revision", host="host", inputs=INPUTS, token="abcd", root=self.base / "runs",
            now=datetime(2026, 11, 29, tzinfo=timezone.utc))
        patched = mock.patch.object(engine_shell, "_guard", return_value=object())
        patched.start()
        self.addCleanup(patched.stop)

    def test_a_round_that_finishes_under_the_engine_that_started_it_keeps_its_result_and_status_names_it(self):
        now, ended = [100.0], []

        def run(table, command, subcommand, args, **options):  # the installed file changes while `read` runs, 24 minutes
            ended.append(subcommand)
            now[0] += 24 * 60
            return engine_commands.Ran("merged", {"integration_branch": "main", "merge_commit": "c0ffee"}, 0, 0.0)

        scope = engine_shell._Scope(self.run_dir, {"pid": 1, "started": "x"}, 1, self.OLD, self.run_dir)
        with (mock.patch.object(engine_commands, "run", side_effect=run),
              mock.patch.object(engine_shell, "installed_fingerprint",
                                side_effect=lambda: self.NEW if ended else self.OLD),
              mock.patch.object(engine_shell, "time", mock.Mock(monotonic=lambda: now[0]))):
            code, line = engine_shell._walk(self.run_dir, mock.Mock(), scope)

        kept = {"step": "read", "visit": 1, "minutes": 24}
        self.assertEqual((code, line["end"], line["need"]), (engine_shell.EXIT_STOP, "engine-updated", "retry"))
        self.assertEqual(ended, ["read"])
        self.assertIn("read", line["detail"])
        self.assertIn("24 minutes", line["detail"])
        events = engine_ledger.replay(self.run_dir / "events.jsonl")
        self.assertEqual([e["event"] for e in events if e.get("step") == "read"],
                         ["step_entered", "result_stored", "outcome_graded", "transition_taken"])
        self.assertEqual([e["step"] for e in events if e["event"] == "step_entered"], ["read"])
        self.assertEqual([e["event"] for e in events[-2:]], ["engine_reloading", "stop_reached"])
        self.assertEqual(events[-2]["kept"], kept)
        self.assertEqual(events[-2]["to"], self.NEW)
        run = engine_ledger.read_run(self.run_dir)
        self.assertEqual(engine_ledger.fold(run, events, lambda *_: False).as_json()["kept"], kept)
        self.assertEqual(engine_resume.reload_origin(self.run_dir)["kept"], kept)

    def test_a_member_of_a_group_that_finishes_under_the_engine_that_started_it_is_named_in_kept(self):
        step = json.loads((PROCEDURES / "close-out.json").read_text(encoding="utf-8"))["steps"][0]
        action = engine_core.RunCommand(step["id"], 1, step["command"], step["subcommand"], ())
        now = [100.0]

        def run(table, command, subcommand, args, **options):
            now[0] += 3 * 60
            return engine_commands.Ran("merged", {"integration_branch": "main", "merge_commit": "c0ffee"}, 0, 0.0)

        scope = engine_shell._Scope(self.run_dir, {"pid": 1, "started": "x"}, 1, self.OLD, self.run_dir)
        with (mock.patch.object(engine_commands, "run", side_effect=run),
              mock.patch.object(engine_shell, "installed_fingerprint", return_value=self.NEW),
              mock.patch.object(engine_shell, "time", mock.Mock(monotonic=lambda: now[0]))):
            engine_shell._member(self.run_dir, mock.Mock(), step, action, scope)

        self.assertEqual(scope.kept, [{"step": step["id"], "visit": 1, "minutes": 3, "heavy": False}])

    def test_a_step_a_child_run_finished_under_the_engine_that_started_it_is_named_when_the_parent_stops(self):
        kept = {"step": "read", "visit": 1, "minutes": 5}  # a child's walk ended `done` after it: only the scope remembers it
        scope = engine_shell._Scope(self.run_dir, {"pid": 1, "started": "x"}, 1, self.OLD, self.run_dir,
                                    kept=[{**kept, "heavy": False}])
        with mock.patch.object(engine_shell, "installed_fingerprint", return_value=self.NEW):
            code, line = engine_shell._walk(self.run_dir, mock.Mock(), scope)

        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "engine-updated"))
        self.assertIn("5 minutes", line["detail"])
        events = engine_ledger.replay(self.run_dir / "events.jsonl")
        self.assertEqual([e["kept"] for e in events if e["event"] == "engine_reloading"], [kept])

    def test_the_verification_round_is_named_whichever_step_ended_last(self):
        checks, independent = ({"step": "lite-checks", "visit": 1, "minutes": 9}, {"step": "lite-independent", "visit": 1, "minutes": 20})
        scope = engine_shell._Scope(self.run_dir, {"pid": 1, "started": "x"}, 1, self.OLD, self.run_dir,
                                    kept=[{**checks, "heavy": True}, {**independent, "heavy": False}])  # the review ended second and ran longer
        with mock.patch.object(engine_shell, "installed_fingerprint", return_value=self.NEW):
            _, line = engine_shell._walk(self.run_dir, mock.Mock(), scope)

        events = engine_ledger.replay(self.run_dir / "events.jsonl")
        self.assertEqual([e["kept"] for e in events if e["event"] == "engine_reloading"], [checks])
        self.assertIn("lite-checks", line["detail"])

    def test_a_step_kept_across_a_change_is_named_when_the_run_stops_at_its_own_stop(self):
        changed = []

        def run(table, command, subcommand, args, **options):  # `read` finds the issue unmerged: the procedure's own stop, no later step
            changed.append(subcommand)
            return engine_commands.Ran("unmerged", {}, 0, 0.0)

        scope = engine_shell._Scope(self.run_dir, {"pid": 1, "started": "x"}, 1, self.OLD, self.run_dir)
        with (mock.patch.object(engine_commands, "run", side_effect=run),
              mock.patch.object(engine_shell, "installed_fingerprint", side_effect=lambda: self.NEW if changed else self.OLD)):
            code, line = engine_shell._walk(self.run_dir, mock.Mock(), scope)

        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "close-out"))
        events = engine_ledger.replay(self.run_dir / "events.jsonl")
        self.assertEqual([e["event"] for e in events[-2:]], ["engine_reloading", "stop_reached"])
        self.assertEqual(events[-2]["kept"]["step"], "read")
        run = engine_ledger.read_run(self.run_dir)
        self.assertEqual(engine_ledger.fold(run, events, lambda *_: False).as_json()["kept"], events[-2]["kept"])

    def test_a_step_kept_by_a_child_run_is_named_in_the_parent_when_the_child_stops_the_call(self):
        parent = engine_ledger.create_run(
            project="project", issue=8, procedure="land", procedures_dir=PROCEDURES,
            platform_revision="revision", host="host", inputs=INPUTS, token="efgh", root=self.base / "runs",
            now=datetime(2026, 11, 29, tzinfo=timezone.utc))
        kept = {"step": "read", "visit": 1, "minutes": 5}
        scope = engine_shell._Scope(parent, {"pid": 1, "started": "x"}, 1, self.OLD, parent, kept=[{**kept, "heavy": True}])
        ended = engine_session.EngineStop("engine-updated", "retry", "the child stopped")
        with (mock.patch.object(engine_shell, "_call", side_effect=ended),
              mock.patch.object(engine_shell, "installed_fingerprint", return_value=self.OLD)):
            code, line = engine_shell._walk(parent, mock.Mock(), scope)

        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "engine-updated"))
        events = engine_ledger.replay(parent / "events.jsonl")
        self.assertEqual([e["event"] for e in events[-2:]], ["engine_reloading", "stop_reached"])
        self.assertEqual(engine_ledger.fold(engine_ledger.read_run(parent), events, lambda *_: False).as_json()["kept"], kept)


class InstalledFingerprintTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="engine-installed-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        (self.home / ".agents/share").mkdir(parents=True)
        (self.home / ".agents/share/host-declaration.json").write_text("{}", encoding="utf-8")
        patched = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patched.start()
        self.addCleanup(patched.stop)

    def test_a_file_that_cannot_be_read_has_no_fingerprint(self):
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("denied")):
            self.assertEqual(engine_shell.installed_fingerprint(),
                             {"platform-revision.json": None, "host-declaration.json": None})

    def test_a_file_that_vanishes_after_it_was_found_has_no_fingerprint(self):
        with mock.patch.object(Path, "is_file", return_value=True):  # `platform-revision.json` is not there to read
            found = engine_shell.installed_fingerprint()

        self.assertIsNone(found["platform-revision.json"])
        self.assertEqual(found["host-declaration.json"], hashlib.sha256(b"{}").hexdigest())


class NamedChildrenAcrossAStopTest(unittest.TestCase):
    ENTERED = {"event": "step_entered", "step": "implement", "visit": 1}
    CALL = {"event": "call", "step": "implement", "visit": 1, "child": "child-run", "index": 0}

    def stop(self, name: str) -> dict:
        return {"event": "stop_reached", "step": "implement", "stop": name, "need": "retry"}

    def test_the_child_of_a_call_survives_an_engine_update_stop_after_its_entry(self):
        ledger = [self.ENTERED, self.CALL, self.stop("engine-updated")]

        self.assertEqual(engine_resume.named_children(ledger, "implement", 1), {0: "child-run"})

    def test_the_child_of_a_call_does_not_survive_any_other_stop_after_its_entry(self):
        for other in ("tool-denied", "stopped-by-request", "quota-wait"):
            with self.subTest(stop=other):
                ledger = [self.ENTERED, self.CALL, self.stop("engine-updated"), self.stop(other)]

                self.assertEqual(engine_resume.named_children(ledger, "implement", 1), {})


if __name__ == "__main__":
    unittest.main()
