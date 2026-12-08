"""The shared base of the moved-main landing modules (`tests/test_engine_land_moved_main_on_dotnet.py`,
`tests/test_engine_land_forced_wait_on_dotnet.py` and `tests/test_engine_land_forced_wait_report_on_dotnet.py`): the `MovedMain` case, with the
stubbed runs whose `main` moves once under the pull request, and the fixture files they move it with."""

from __future__ import annotations

import json
from pathlib import Path

from tests.engine_stubbed_scenario import SYNCED, Scenario
from tests.engine_stubbed_world import GREEN, StubbedRun
from tests.engine_verify_fixtures import implementing

GREET = 'def greet(name: str) -> str:\n    return "Hello, " + name + "."\n'
UNRELATED = {"path": "notes.txt", "text": "main moved\n"}
SELECTED_TEST = {"path": "checks/check_greet.py", "text": "import unittest\n\n\nclass Moved(unittest.TestCase):\n    pass\n"}


MAIN_RED = [{"name": "Fixture Checks", "status": "completed", "conclusion": "failure",
             "started_at": "2026-11-06T09:00:00Z", "completed_at": "2026-11-06T09:05:00Z"}]
MAIN_GREEN = [{**MAIN_RED[0], "conclusion": "success", "started_at": "2026-11-06T09:10:00Z",
               "completed_at": "2026-11-06T09:15:00Z"}]


class MovedMain(Scenario):
    def moved(self, main_change: dict, main_runs=None, **members) -> StubbedRun:
        """A strict-off run whose `main` moves once under the pull request; `main_runs` are the check runs `main`'s
        newest commit answers at each read (see `StubbedRun`)."""
        return self.stubbed(before_pull_request=True, advance_main=1, main_change=main_change, strict=False,
                            rollups=[GREEN], main_runs=main_runs,
                            replies={"implement": implementing("fixture/greet.py", GREET),
                                     "lock-sync": SYNCED}, **members)

    def forced(self) -> StubbedRun:
        """A run with branch protection's up-to-date rule on (the default), so an unrelated move forces a wait."""
        return self.stubbed(before_pull_request=True, advance_main=1, main_change=UNRELATED, rollups=[GREEN],
                            replies={"implement": implementing("fixture/greet.py", GREET), "lock-sync": SYNCED})

    def attempt(self, run: StubbedRun) -> Path:
        land = self.child(run, "land")
        return [child for child in run.children(land)
                if json.loads((child / "run.json").read_text("utf-8"))["procedure"] == "land-attempt"][-1]

    def rollup_heads(self, run: StubbedRun) -> list[str]:
        return json.loads(run.pulls_state.read_text("utf-8"))["rollup_heads"]

    def stamped(self, run: StubbedRun, attempt: Path, step: str, outcome: str) -> list[str]:
        """The `at` of every `result_stored` event of `step` in the run whose graded outcome is `outcome`."""
        events = run.events(attempt)
        graded = {(e["step"], e["visit"]): e["outcome"] for e in events if e["event"] == "outcome_graded"}
        return [e["at"] for e in events if e["event"] == "result_stored" and e["step"] == step
                and graded.get((step, e["visit"])) == outcome]
