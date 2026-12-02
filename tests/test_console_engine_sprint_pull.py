"""A sprint lists the engine run its manager session started, even when its report does not name the run's issue (issue 2166).

Run: just agent-workflow-tests
"""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.console import engine_runs
from agent_tools.console.engine_runs import EngineRuns

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_engine_runs import LIVE, make_run
from .test_console_view import A, MIN, R, entry, line, reported, started, with_manager

TIER = "fast"

MANAGER = "manager-session-0001"
OTHER = "another-session-0002"
ISSUE = 99  # an issue the sprint's report does not name
BASE = dataclasses.replace(reported(with_manager(started(A)), R), manager_session=MANAGER)
NOW = R + 5 * MIN


def polled(starter):
    """The state of a stubbed engine run of `ISSUE` that `starter` started, read through the poller."""
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = make_run(tmp, f"{ISSUE}-20261112T100100Z-ab12", "sprint-moving.jsonl", issue=ISSUE, project="p00")
        document = json.loads((run_dir / "run.json").read_text())
        if starter is not None:
            document["starter"] = starter
            (run_dir / "run.json").write_text(json.dumps(document, separators=(",", ":")))
        return EngineRuns(Path(tmp), alive=LIVE).poll().states[0]


class EngineSprintPullTest(unittest.TestCase):
    def test_engine_run_of_the_manager_session_is_listed_with_its_sprint(self):
        own, other, bare = polled(MANAGER), polled(OTHER), polled(None)
        self.assertEqual((own.starter, other.starter, bare.starter), (MANAGER, OTHER, None))
        self.assertNotIn("starter", own.as_json())

        def manager_of(session):
            return session == MANAGER

        with self.subTest("the view lists the manager session's run"):
            self.assertEqual(entry(line(BASE, NOW, engine_runs=[own]))["movement"]["engine_issues"], [ISSUE])
            self.assertEqual(entry(line(BASE, NOW, engine_runs=[other]))["movement"]["engine_issues"], [])
        with self.subTest("the reading and the started issues"):
            self.assertEqual(engine_runs.sprint_started([own, other, bare], "p00", manager_of), {ISSUE})
            self.assertEqual(engine_runs.sprint_started([other, bare], "p00", manager_of), set())
            self.assertEqual(engine_runs.sprint_started([own], "other/app", manager_of), set())
            reading = engine_runs.sprint_engine([own], "p00", {4}, None, manager_of)
            self.assertEqual((reading.issues, reading.moving), (frozenset({ISSUE}), True))
            self.assertEqual(engine_runs.sprint_engine([own], "p00", {4}, None).issues, frozenset())


if __name__ == "__main__":
    unittest.main()
