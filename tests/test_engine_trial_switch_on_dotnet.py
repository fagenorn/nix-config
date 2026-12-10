"""Whole-engine runs of the trial-switch record (#2525), on the fixture project: the first event and the history line of the
root run and of each child run, with no switch set and with one set. The ledger and the history line are measured in
`tests/test_engine_trial_switch.py`.
"""

from __future__ import annotations

import json
import unittest

from agent_tools.delivery import engine_housekeeping, engine_trials
from tests.engine_fixture import AdoptedFixtures
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # runs the engine

FIXTURES = AdoptedFixtures()
ALL_OFF = {name: False for name in engine_trials.SWITCHES}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def history(home) -> list[dict]:
    path = home / ".agents/state/engine/history.jsonl"
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


def tree_of(run: StubbedRun) -> list:
    tree = [run.runs()[0]]
    for directory in tree:
        tree.extend(run.children(directory))
    return tree


class RunRecordTest(unittest.TestCase):
    def test_a_run_with_no_switch_set_records_every_switch_off_on_its_first_event_and_in_its_line(self):
        run = StubbedRun(self, fixtures=FIXTURES)

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        tree = tree_of(run)
        for directory in tree:  # the root run and each child run
            first = run.events(directory)[0]
            self.assertEqual(first["event"], "run_started", directory.name)
            self.assertEqual(first["trials"], ALL_OFF)
        lines = history(run.world.home)
        self.assertEqual({line["run"] for line in lines}, {directory.name for directory in tree})
        for line in lines:
            self.assertEqual(line["trials"], ALL_OFF)
            self.assertTrue(set(engine_housekeeping.HISTORY_MEMBERS) <= set(line))

    def test_a_run_on_a_host_with_a_switch_set_records_it_on_for_the_run_and_its_children(self):
        name = engine_trials.SWITCHES[0]
        run = StubbedRun(self, fixtures=FIXTURES)
        run.env[engine_trials.ENV] = name

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        tree = tree_of(run)
        self.assertGreater(len(tree), 1)
        for directory in tree:
            self.assertEqual(run.events(directory)[0]["trials"], {**ALL_OFF, name: True}, directory.name)
        for line in history(run.world.home):
            self.assertEqual(line["trials"], {**ALL_OFF, name: True})


if __name__ == "__main__":
    unittest.main()
