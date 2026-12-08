"""The shared base of the land recovery scenario modules (`tests/test_engine_land_*.py`): the `Landing` case, which reads
the walk of the last `land-attempt` run, and the replies two or more of them use."""

from __future__ import annotations

import json
from pathlib import Path

from tests.engine_stubbed_scenario import FINDING, RESOLVED, UPSTREAM_IMPLEMENTED, Scenario, committing
from tests.engine_stubbed_world import StubbedRun

PASS = {"verdict": "pass", "findings": []}
FINDINGS = {"verdict": "findings", "findings": [FINDING]}
FIXED = committing("fixture/fix.py", "FIXED = 1\n", tests=["checks/check_greet.py"])


class Landing(Scenario):
    def land_run(self, run: StubbedRun) -> Path:
        """The latest land run: a continue re-enters the verification, which calls the landing again."""
        return self.child(run, "land", last=True)

    def attempt(self, run: StubbedRun) -> Path:
        """The last child of the land run that runs `land-attempt`."""
        found = [child for child in run.children(self.land_run(run))
                 if json.loads((child / "run.json").read_text("utf-8"))["procedure"] == "land-attempt"]
        return found[-1]

    def walk(self, run: StubbedRun) -> list[tuple[str, str]]:
        return run.transitions(self.attempt(run))

    def assert_in_order(self, walk: list, *edges: tuple[str, str]) -> None:
        """Each edge occurs in `walk`, each after the one before it."""
        at = 0
        for edge in edges:
            self.assertIn(edge, walk[at:], f"{edge} not after position {at} of {walk}")
            at = walk.index(edge, at) + 1

    def count(self, run: StubbedRun, step: str) -> int:
        return sum(1 for launch in run.launches() if launch["key"] == step)

    def main_file(self, run: StubbedRun, path: str) -> str:
        return run.world.git(run.fixture.root, "--git-dir", run.bare, "show", f"main:{path}")

    def fixing(self, **replies) -> dict:
        return {"ci-fix": FIXED, "ci-review": PASS, **replies}

    def probe_conflict(self, **replies) -> StubbedRun:
        return self.stubbed(replies={
            "implement": UPSTREAM_IMPLEMENTED, "resolve": RESOLVED, "merge-review": PASS, **replies})
