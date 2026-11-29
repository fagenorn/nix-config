"""The shared base of the verify fix-round scenario modules (`tests/test_engine_verify_*.py`): the `RoundsCase` case, which
reads the walk of the last `verify` run, and the reviews two of them use."""

from __future__ import annotations

from pathlib import Path

from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import StubbedRun
from tests.engine_verify_fixtures import ATTESTED, FORMAT, FOUR, PASS_ATTESTED, RETESTED, TWO_SPACES, fixing

IMPORTANT = {"severity": "important", "file": "fixture/greeting.json:2", "failing_input": "indent 2",
             "summary": "s", "kind": "other"}
MINOR = dict(IMPORTANT, severity="minor")
FOUND = {"verdict": "findings", "findings": [IMPORTANT], **ATTESTED}
UNUSABLE = {"verdict": "findings", "findings": [dict(IMPORTANT, file="", failing_input="")], **ATTESTED}
NEW_FILE_FIX = {
    "fix.1": fixing("fixture/second.py", "SECOND = 1\n", tests=["checks/check_format.py"]),
    "fix.2": fixing("fixture/third.py", "THIRD = 1\n", tests=["checks/check_format.py"])}


class RoundsCase(Scenario):
    def verify(self, run: StubbedRun, last: bool = False) -> Path:
        return self.child(run, "verify", last=last)

    def walk(self, run: StubbedRun) -> list[tuple[str, str]]:
        return run.transitions(self.verify(run, last=True))

    def entered(self, run: StubbedRun, step: str) -> int:
        return sum(1 for e in run.events(self.verify(run, last=True))
                   if e["event"] == "step_entered" and e["step"] == step)

    def count(self, run: StubbedRun, step: str) -> int:
        return sum(1 for launch in run.launches() if launch["key"] == step)

    def nothing_pushed(self, run: StubbedRun) -> None:
        self.assertIsNone(run.origin_tip(run.branch))
        self.assertEqual(run.pulls(), [])

    def merged(self, run: StubbedRun) -> None:
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])

    def untested(self, retest: dict) -> StubbedRun:
        return self.stubbed(extra_files=FORMAT, replies={
            "implement": FOUR, "fix": fixing("fixture/greeting.json", TWO_SPACES), "fix-review": PASS_ATTESTED,
            "retest": retest})

    def retest_reply(self, **members) -> dict:
        return {**RETESTED, "reply": {**RETESTED["reply"], **members}}
