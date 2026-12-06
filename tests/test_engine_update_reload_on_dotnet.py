"""A run continues across an engine update (ADR-delivery-027): an installed file changed under a running engine reloads it,
and a swap of the run's procedure copy that a kill cut is finished.

Split from tests/test_engine_update_continue_on_dotnet.py so that each module records at most 180 s (issue 2124). Each case runs
`engine deliver` as a child process against a built fixture project, a fake tracker and a stubbed launcher
(`tests/engine_stubbed_world.py`); the older engine is a copy of `python/` (`tests/engine_older.py`).
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_shell, engine_stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_older import older_engine
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import CLEAN_LITE, DEFAULT_BODY, IMPLEMENTED
from tests.engine_update_support import NOW, source_digest, sums_digest
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_stubbed_run_on_dotnet import Scenario
from tests import test_engine_stubbed_run_on_dotnet as lane_cases

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class EngineReloadTest(Scenario):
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
        event = next(e for e in run.events(verify) if e["event"] == "result_stored" and e["step"] == "early")
        early = json.loads((verify / event["result"]).read_text("utf-8"))  # the checks beside the final review stood
        self.assertEqual((early["verdict"], early["reading"]), ("current", "passed"))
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


if __name__ == "__main__":
    unittest.main()
