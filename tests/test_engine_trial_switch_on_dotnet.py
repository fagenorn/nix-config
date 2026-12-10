"""Whole-engine runs of the trial-switch record (#2525), on the fixture project: the first event and the history line of the
root run and of each child run, with no switch set and with one set. The ledger and the history line are measured in
`tests/test_engine_trial_switch.py`.

The one-review trial (#2485) is shown end to end by two more whole runs with the switch on, an issue of each arm: the trial
arm's launcher gets no `lite-review` session and its companion the independent review, the control arm's gets both, and each
run records its arm and its `review-arm` outcome. The route's steps are replayed in `tests/test_engine_one_review.py`.
"""

from __future__ import annotations

import json
import unittest

from agent_tools.delivery import engine_housekeeping, engine_trials, independent_review
from tests.engine_fixture import AdoptedFixtures
from tests.engine_stubbed_world import IMPLEMENTED, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # runs the engine

FIXTURES = AdoptedFixtures()
ALL_OFF = {name: False for name in engine_trials.SWITCHES}
SLUG = "example/fixture"  # the fixture project's slug, the project of the arm rule
NEW_TEST = "checks/check_farewell.py"  # the test the stand-in implementer adds: the proof finds it failing without the change
BUILT = {**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [NEW_TEST],
                                  "acceptance": [{**IMPLEMENTED["reply"]["acceptance"][0],
                                                  "result": f"{NEW_TEST} fails without the change"}]},
         "commit_again": {"path": NEW_TEST, "text": "def check_farewell():\n    return True\n"}}
CLEAN_COMPANION = {"stdout": json.dumps({"status": 0, "touchedFiles": [], "runtime": {
    "model": independent_review.MODEL, "reasoningEffort": independent_review.EFFORT},
    "rawOutput": "Critical\nNone.\nImportant\nNone.\nMinor\nNone.\n"}), "exit": 0}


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

    def deliver_in(self, arm: str) -> tuple[StubbedRun, int]:
        issue = issue_in(arm)
        run = StubbedRun(self, fixtures=FIXTURES, issue=issue, tests="dependent", review_code=[CLEAN_COMPANION],
                         replies={"implement": BUILT})
        run.env[engine_trials.ENV] = "one-review"
        done = run.deliver()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return run, issue

    def assert_recorded(self, run: StubbedRun, issue: int, arm: str, verdict: str) -> None:
        key = f"{SLUG}#{issue}"
        tree = tree_of(run)
        self.assertGreater(len(tree), 1)
        for directory in tree:  # the root run and each child run
            first = run.events(directory)[0]
            self.assertEqual((first["arm"], first["arm_key"]), (arm, key), directory.name)
        lines = {line["run"]: line for line in history(run.world.home)}
        self.assertEqual(set(lines), {directory.name for directory in tree})
        for line in lines.values():
            self.assertEqual((line["arm"], line["arm_key"]), (arm, key))
        parent = lines[run.runs()[0].name]
        self.assertEqual([step["outcome"] for step in parent["steps"] if step["step"] == "review-arm"], [verdict])

    def test_with_one_review_on_a_trial_arm_issue_runs_the_independent_review_alone_and_a_control_arm_issue_runs_both(self):
        trial, trial_issue = self.deliver_in("trial")
        control, control_issue = self.deliver_in("control")

        self.assert_recorded(trial, trial_issue, "trial", "one")
        keys = [launch["key"] for launch in trial.launches()]
        self.assertNotIn("lite-review", keys)
        self.assertEqual(len(trial.companion_launches()), 1)
        self.assertIn("lite-independent", trial.visited())
        self.assertIn("direct-one-lane", trial.visited())

        self.assert_recorded(control, control_issue, "control", "both")
        keys = [launch["key"] for launch in control.launches()]
        self.assertIn("lite-review", keys)
        self.assertEqual(len(control.companion_launches()), 1)
        self.assertNotIn("direct-one-lane", control.visited())


def issue_in(arm: str) -> int:
    """The first issue number from 41 on that the arm rule puts in `arm` for the fixture project."""
    return next(issue for issue in range(41, 200) if engine_trials.arm(SLUG, issue) == arm)


if __name__ == "__main__":
    unittest.main()
