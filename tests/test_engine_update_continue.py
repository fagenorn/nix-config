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
import threading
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
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_stubbed_world import CLEAN_LITE, DEFAULT_BODY, IMPLEMENTED
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_resume import orphan_sleeper, rfc
from tests.test_engine_stop import gone
from tests.test_engine_stubbed_run import Scenario
from tests import test_engine_stubbed_run as lane_cases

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

    def test_an_edited_issue_replaces_a_run_whose_swap_a_kill_cut_after_the_swap_is_finished(self):
        run = self.stubbed(body=lane_cases.LaneTest.OVER_THE_RULE, replies=REFUSED_REPLIES)
        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")
        root = run.runs()[0]
        started_on = sums_digest(root / "procedure")
        engine_ledger.copy_procedures(PROCEDURES, root / ".procedure-next")
        engine_ledger.append_event(root, {"event": "procedure_migrated", "at": NOW, "from": started_on,
                                          "to": source_digest(PROCEDURES), "changed": []})
        (root / "procedure").rename(root / f"procedure-{started_on}")  # the kill came here: no `procedure/` at all
        run.edit_issue(body=DEFAULT_BODY)

        self.finish(run, "done")

        old, new = run.runs()
        self.assertEqual([e for e in run.events(old) if e["event"] == "stop_reached"][-1]["stop"], "superseded")
        self.assertEqual(sums_digest(old / "procedure"), source_digest(PROCEDURES))
        self.assertFalse((old / ".procedure-next").exists())
        self.assertEqual(run.events(new)[-1]["event"], "run_done")

    def implementer_launches(self, run) -> int:
        return sum(launch["key"] == "implement" for launch in run.launches())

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
        self.assertEqual(run.events(directory)[:len(events)], events)  # the child's record of the stop stays, walked on
        root = run.events(run.runs()[0])
        at = next(i for i, e in enumerate(root) if e.get("stop") == "engine-updated")
        called = root[at]["step"]
        self.assertEqual([e["visit"] for e in root if e["event"] == "step_entered" and e["step"] == called], [1])
        self.assertEqual([e["event"] for e in root if e["event"] == "call" and e["step"] == called], ["call"])
        self.assertEqual(self.implementer_launches(run), 1)  # the finished implementer is not run again

    def test_engine_stop_ends_a_reloaded_engine_that_walks_a_kept_child_run_on(self):
        run = self.stubbed()
        installed = run.world.home / ".agents/share/host-declaration.json"
        now = json.dumps({**json.loads(installed.read_text(encoding="utf-8")), "schema_version": 1, "routes": {
            **json.loads(installed.read_text(encoding="utf-8"))["routes"],
            "engine": {"support": "supported", "agent_slots": 9}}}, indent=2) + "\n"
        run.answer("implement#1", {**IMPLEMENTED, "install": {"path": ".agents/share/host-declaration.json", "text": now}})
        self.stopped(run, run.deliver(), "engine-updated", "retry")
        run.answer("lite-review", {"reply": CLEAN_LITE, "sleep": 120})  # the kept child's next session, still open
        self.addCleanup(run.end_started)
        walking = subprocess.Popen(run._engine_argv(None), cwd=run.fixture.root, env=run._engine_env(None),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(lambda: walking.poll() is None and os.killpg(walking.pid, signal.SIGKILL))
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and walking.poll() is None and not run.asleep("lite-review"):
            time.sleep(0.05)
        self.assertTrue(run.asleep("lite-review"), "the reloaded engine never reached the kept child's session")
        root = run.events(run.runs()[0])  # the reloaded engine's only mark on the root is run_reloaded after the stop
        self.assertEqual([e["event"] for e in root[-2:]], ["stop_reached", "run_reloaded"])
        self.assertEqual(root[-2]["stop"], "engine-updated")

        asked = subprocess.run([sys.executable, "-m", "agent_tools.delivery.engine", "stop", str(run.issue)],
                               cwd=run.fixture.root, env=run.env, capture_output=True, text=True, timeout=60)

        self.assertEqual(asked.returncode, 0, asked.stdout + asked.stderr)
        self.assertTrue(json.loads(asked.stdout)["requested"])
        stdout, stderr = walking.communicate(timeout=120)
        self.assertEqual(run.line(subprocess.CompletedProcess([], walking.returncode, stdout, stderr))["end"],
                         "stopped-by-request")
        self.assertEqual(run.events(run.runs()[0])[-1]["stop"], "stopped-by-request")

    def test_a_reloaded_run_records_run_reloaded_and_its_status_names_the_current_step_and_no_stop(self):
        run = self.stubbed()
        installed = run.world.home / ".agents/share/host-declaration.json"
        was = installed.read_bytes()
        now = json.dumps({**json.loads(was), "schema_version": 1, "routes": {
            **json.loads(was)["routes"], "engine": {"support": "supported", "agent_slots": 9}}}, indent=2) + "\n"
        run.answer("implement#1", {**IMPLEMENTED, "install": {"path": ".agents/share/host-declaration.json", "text": now}})
        self.stopped(run, run.deliver(), "engine-updated", "retry")
        root = run.runs()[0]
        called = run.events(root)[-1]["step"]
        self.assertEqual(json.loads(run.status().stdout)["stop"]["name"], "engine-updated")
        run.answer("lite-review", {"reply": CLEAN_LITE, "sleep": 120})  # the kept child's next session, still open
        self.addCleanup(run.end_started)
        walking = subprocess.Popen(run._engine_argv(None), cwd=run.fixture.root, env=run._engine_env(None),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(lambda: walking.poll() is None and os.killpg(walking.pid, signal.SIGKILL))
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and walking.poll() is None and not run.asleep("lite-review"):
            time.sleep(0.05)
        self.assertTrue(run.asleep("lite-review"), "the reloaded engine never reached the kept child's session")

        status = json.loads(run.status().stdout)

        reloaded = [e for e in run.events(root) if e["event"] == "run_reloaded"]
        self.assertEqual(len(reloaded), 1)
        self.assertEqual(reloaded[0]["from"], {"host-declaration.json": hashlib.sha256(was).hexdigest(),
                                               "platform-revision.json": None})
        self.assertEqual(reloaded[0]["to"], {"host-declaration.json": hashlib.sha256(now.encode("utf-8")).hexdigest(),
                                             "platform-revision.json": None})
        self.assertEqual((status["step"], status["stop"], status["done"]), (called, None, False))
        asked = subprocess.run([sys.executable, "-m", "agent_tools.delivery.engine", "stop", str(run.issue)],
                               cwd=run.fixture.root, env=run.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(asked.returncode, 0, asked.stdout + asked.stderr)
        walking.communicate(timeout=120)
        self.assertEqual(run.events(root)[-1]["stop"], "stopped-by-request")

    def test_a_stop_request_accepted_before_the_old_engine_released_its_lock_stops_the_reloaded_engine(self):
        run = self.stubbed()
        installed = run.world.home / ".agents/share/host-declaration.json"
        now = json.dumps({**json.loads(installed.read_text(encoding="utf-8")), "schema_version": 1, "routes": {
            **json.loads(installed.read_text(encoding="utf-8"))["routes"],
            "engine": {"support": "supported", "agent_slots": 9}}}, indent=2) + "\n"
        run.answer("implement#1", {**IMPLEMENTED, "install": {"path": ".agents/share/host-declaration.json", "text": now}})
        run.answer("lite-review", {"reply": CLEAN_LITE, "sleep": 30})  # the kept child's next session, still open
        self.addCleanup(run.end_started)
        # The active `engine` is the old engine's own process after its exec: it writes the request the old holder
        # would have been given in the window (`request_stop` accepted, the lock not yet released), then execs on.
        (run.engine_bin / "engine").write_text(
            f"#!{sys.executable}\nimport json\nimport os\nimport sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0, {str(Path(engine_shell.__file__).parents[2])!r})\n"
            "os.environ['PYTHONPATH'] = sys.path[0]\n"
            "from agent_tools.delivery import engine_ledger, engine_stop\n"
            "for directory in sorted(engine_ledger.runs_root().iterdir()):\n"
            "    if not (directory / 'run.json').is_file():\n"
            "        continue\n"
            "    holder = engine_ledger.read_holder(directory)\n"
            "    document = json.loads((directory / 'run.json').read_text(encoding='utf-8'))\n"
            "    if holder is not None and holder['pid'] == os.getpid() and 'parent' not in document:\n"
            "        engine_stop.write_request(directory, holder)\n"
            "os.execv(sys.executable, [sys.executable, '-m', 'agent_tools.delivery.engine', *sys.argv[1:]])\n",
            encoding="utf-8")

        done = run.deliver(engine=older_engine(run.tmp))

        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "stopped-by-request")
        root = run.events(run.runs()[0])
        self.assertEqual([e["stop"] for e in root if e["event"] == "stop_reached"], ["engine-updated", "stopped-by-request"])
        self.assertFalse(engine_stop.request_path(run.runs()[0]).exists())
        self.assertEqual(self.implementer_launches(run), 1)

    def test_a_running_engine_whose_host_declaration_gains_a_member_it_does_not_know_reloads_and_its_checks_run(self):
        run = self.stubbed()
        record = run.tmp / "memory-floor.json"
        self.keep_fresh(record)
        installed = run.world.home / ".agents/share/host-declaration.json"
        now = json.dumps({**json.loads(installed.read_text(encoding="utf-8")), "verify_memory": {
            "floor_record": str(record), "default_run_gib": 1, "repository_run_gib": {}}}, indent=2) + "\n"
        run.answer("implement#1", {**IMPLEMENTED, "install": {"path": ".agents/share/host-declaration.json", "text": now}})

        done = run.deliver(engine=older_engine(run.tmp))

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        root = run.events(run.runs()[0])
        stop = next(i for i, e in enumerate(root) if e.get("stop") == "engine-updated")
        verification = next(i for i, e in enumerate(root) if e["event"] == "call" and e["step"] == "verification")
        self.assertLess(stop, verification)
        self.assertEqual(self.implementer_launches(run), 1)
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


NOW = "2026-11-29T00:00:00Z"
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
    NEWER = {"platform-revision.json": None, "host-declaration.json": "c" * 64}

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-changed-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.run_dir = engine_ledger.create_run(
            project="project", issue=7, procedure="close-out", procedures_dir=PROCEDURES,
            platform_revision="revision", host="host", inputs=INPUTS, token="abcd", root=self.base / "runs",
            now=datetime(2026, 11, 29, tzinfo=timezone.utc))
        document = json.loads((PROCEDURES / "close-out.json").read_text(encoding="utf-8"))
        self.step = document["steps"][0]
        self.action = engine_core.RunCommand(self.step["id"], 1, self.step["command"], self.step["subcommand"], ())
        self.ran = engine_commands.Ran("merged", {}, 0, 0.0)
        for patched in (mock.patch.object(engine_commands, "run", return_value=self.ran),
                        mock.patch.object(engine_shell, "_guard", return_value=object()),
                        mock.patch.object(engine_shell, "installed_fingerprint", return_value=self.NEW)):
            patched.start()
            self.addCleanup(patched.stop)

    def events(self) -> list[str]:
        return [e["event"] for e in engine_ledger.replay(self.run_dir / "events.jsonl")]

    def visit(self, step: dict) -> None:
        engine_shell._visit(self.run_dir, mock.Mock(), step, self.action, lambda: False, installed=self.OLD)

    def test_a_read_step_that_ran_while_an_installed_file_changed_is_not_graded(self):
        with self.assertRaises(engine_shell._Updated) as changed:
            self.visit(self.step)

        self.assertEqual(changed.exception.now, self.NEW)
        self.assertEqual(self.events(), ["step_entered"])

    def test_a_mutating_step_that_ran_while_an_installed_file_changed_is_still_graded(self):
        self.visit({**self.step, "mutates": True})

        self.assertEqual(self.events()[1:], ["result_stored", "outcome_graded", "transition_taken"])

    def test_the_walk_stops_engine_updated_after_a_step_that_ran_while_an_installed_file_changed(self):
        scope = engine_shell._Scope(self.run_dir, {"pid": 1, "started": "x"}, 1, self.NEW)
        with mock.patch.object(engine_shell, "_visit", side_effect=engine_shell._Updated(self.NEWER)):
            code, line = engine_shell._walk(self.run_dir, mock.Mock(), scope)

        self.assertEqual((code, line["end"], line["need"]), (engine_shell.EXIT_STOP, "engine-updated", "retry"))
        events = engine_ledger.replay(self.run_dir / "events.jsonl")
        self.assertEqual([e["event"] for e in events[-2:]], ["engine_reloading", "stop_reached"])
        self.assertEqual(events[-2]["to"], self.NEWER)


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
