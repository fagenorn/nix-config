"""A run continues across an engine update (#2056): its procedure copy is migrated when the active commands refuse it.

Each case runs `engine deliver` as a child process against a built fixture project, a fake tracker and a stubbed
launcher (`tests/engine_stubbed_world.py`); the older engine is a copy of `python/` (`tests/engine_older.py`).
"""

from __future__ import annotations

import hashlib
import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_older import older_engine
from tests.engine_procedure_copies import PROCEDURES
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


if __name__ == "__main__":
    unittest.main()
