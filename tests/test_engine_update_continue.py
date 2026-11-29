"""A run continues across an engine update (#2056): its procedure copy is migrated when the active commands refuse it.

Each case runs `engine deliver` as a child process against a built fixture project, a fake tracker and a stubbed
launcher (`tests/engine_stubbed_world.py`); the older engine is a copy of `python/` (`tests/engine_older.py`).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_older import older_engine
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_stubbed_world import IMPLEMENTED
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import install_platform_manifest_in_environ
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
        run = self.stubbed(lock_release_fails=True)
        older = older_engine(run.tmp)
        self.stopped(run, run.deliver(engine=older), "unreleased-lock", "owner-decision")
        root = run.runs()[0]
        started_on = sums_digest(root / "procedure")
        run.forge.ref_store(run.fixture.slug, run.forge.refs())

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(len(run.runs()), 1)
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])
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

    def test_an_installed_file_changed_mid_run_stops_engine_updated_before_the_next_step(self):
        run = self.stubbed()
        installed = run.world.home / ".agents/share"
        was = (installed / "host-declaration.json").read_bytes()
        now = json.dumps({**json.loads(was), "schema_version": 1, "routes": {
            **json.loads(was)["routes"], "engine": {"support": "supported", "agent_slots": 9}}}, indent=2) + "\n"
        run.answer("implement#1", {**IMPLEMENTED, "install": {"path": ".agents/share/host-declaration.json", "text": now}})
        run.answer("implement#2", {"reply": IMPLEMENTED["reply"], "same_head": {}})  # the continued call walks a new child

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


if __name__ == "__main__":
    unittest.main()
