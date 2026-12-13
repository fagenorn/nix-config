"""The shared base of the stubbed-delivery scenario modules: the `Scenario` case, the `Landing` case of the land
and close-out runs, and the replies and checks several modules use.

Each scenario module (`tests/test_engine_stubbed_*.py`, `tests/test_engine_land_*.py`, `tests/test_engine_verify_*.py`,
`tests/test_engine_outline_on_dotnet.py` and the cut and tool-denied modules) builds a run through `Scenario.stubbed`, which takes
its fixtures from the module of the test's own class, so each module defines `FIXTURES` and `STEPS`.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path

from agent_tools.claims import forge_markers
from tests.engine_stubbed_world import CLEAN_LITE, IMPLEMENTED, StubbedRun

FINDING = {"severity": "important", "file": "fixture/farewell.py:2", "failing_input": "farewell('')",
           "summary": "s", "kind": "other"}
CLEAN_FULL = {key: value for key, value in CLEAN_LITE.items() if key != "escalate"}
CLEAN_REREVIEW = {"verdict": "pass", "findings": []}
SHA = "a" * 40
LOOK_BODY = ("Add a greet() function.\n\n## Acceptance criteria\n\n"
             "- [ ] [human] before merge: the greeting text — measured: the owner, on the pull request\n")
LOOK_STATES_BODY = LOOK_BODY + "  look states: stopped-runs, desk-rows\n"
SYNCED = {"reply": {"status": "done", "notes": "n", "tests": ["checks/check_greet.py"]}, "merge": {}}
CONFLICTED = {"reply": {"status": "conflicted", "notes": "n", "tests": []}, "merge": {}}
RESOLVED_TEXT = IMPLEMENTED["commit"]["text"] + "OTHER = 1\n"
RESOLVED = {"reply": {"status": "done", "notes": "n", "tests": ["checks/check_greet.py"]},
            "merge": {"resolve": {"fixture/farewell.py": RESOLVED_TEXT}}}
UPSTREAM_IMPLEMENTED = {**IMPLEMENTED, "upstream": {"path": "fixture/farewell.py", "text": "OTHER = 1\n"}}
CONFLICTING_MAIN = {"path": "fixture/farewell.py", "text": "OTHER = 1\n"}
RED = [{"__typename": "CheckRun", "name": "Fixture Checks", "status": "COMPLETED",
        "conclusion": "FAILURE", "startedAt": "2026-11-06T10:00:00Z", "workflowName": "Fixture"}]


def lite_findings(**members) -> dict:
    return dict(CLEAN_LITE, verdict="findings", findings=[FINDING], **members)


def full_findings() -> dict:
    return dict(CLEAN_FULL, verdict="findings", findings=[FINDING])


def committing(path: str, text: str, **reply) -> dict:
    """A fix reply that commits `text` to `path`: the stub reports the commit it made."""
    return {"reply": {"status": "done", "notes": "n", "tests": [], "declines": [], **reply},
            "commit": {"path": path, "text": text}}


SCENARIO_FILE = "tests/engine_stubbed_scenario.py"


def direct_stubbed_runs(source: str, path: str) -> list[int]:
    """The lines of `source` (the file at repository-relative `path`) that build a `StubbedRun` by hand.

    The one place that may is `Scenario.stubbed` of `SCENARIO_FILE`; a method of another name or class, and one of the
    same name in any other file, builds a run that skips the shared fixture and the recording of the visited steps."""
    tree = ast.parse(source)
    allowed: set[int] = set()
    if path == SCENARIO_FILE:
        for scenario in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == "Scenario"):
            for function in (node for node in scenario.body if isinstance(node, ast.FunctionDef)
                             and node.name == "stubbed"):
                allowed |= {id(node) for node in ast.walk(function)}
    return [call.lineno for call in ast.walk(tree)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "StubbedRun"
            and id(call) not in allowed]


def model_of(launch: dict) -> str:
    return launch["argv"][launch["argv"].index("--model") + 1]


class Scenario(unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of the test's own module
        sys.modules[type(self).__module__].STEPS.select(self.id())
        return super().run(result)

    def stubbed(self, **members) -> StubbedRun:
        module = sys.modules[type(self).__module__]
        run = StubbedRun(test_case=self, fixtures=module.FIXTURES, **members)
        self.addCleanup(lambda: module.STEPS.record(run.visited_steps()))
        return run

    def branch_here(self, run: StubbedRun, path: Path) -> str:
        return run.world.git(path, "branch", "--show-current").strip()

    def branches(self, run: StubbedRun) -> str:
        return run.world.git(run.fixture.root, "branch", "--list", run.branch).strip()

    def stopped(self, run: StubbedRun, done: subprocess.CompletedProcess, end: str, need: str) -> dict:
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = run.line(done)
        self.assertEqual((line["end"], line["need"]), (end, need), line)
        return line

    def child(self, run: StubbedRun, procedure: str, last: bool = False) -> Path:
        """The child run of the root that runs `procedure` (the latest one with `last`)."""
        named = [child for child in run.children(run.runs()[0])
                 if json.loads((child / "run.json").read_text("utf-8"))["procedure"] == procedure]
        return named[-1] if last else named[0]

    def stored(self, run_dir: Path, step: str, visit: int = 1) -> dict:
        """The result the step's visit stored, read from the file its `result_stored` event names."""
        event = next(e for e in StubbedRun.events(run_dir)
                     if e["event"] == "result_stored" and (e["step"], e["visit"]) == (step, visit))
        return json.loads((run_dir / event["result"]).read_text("utf-8"))

    def live_owner_actions(self, run: StubbedRun) -> list:
        markers = [m for m in (forge_markers.parse(c) for c in run.forge.stored()) if m is not None]
        return forge_markers.contest(markers, "owner-action", {})

    def released_claims(self, run: StubbedRun) -> list:
        markers = (forge_markers.parse(comment) for comment in run.forge.stored())
        return [m for m in markers if m is not None and m.kind == "claim" and "released" in m.fields]

    def keys(self, run: StubbedRun) -> list[str]:
        return [launch["key"] for launch in run.launches()]

    def launch(self, run: StubbedRun, step: str) -> dict:
        return next(launch for launch in run.launches() if launch["key"] == step)

    def branch_commits(self, run: StubbedRun) -> list[str]:
        return run.world.git(run.worktree_path, "log", "--format=%H", f"origin/main..{run.branch}").split()

    def finish(self, run: StubbedRun, end: str, need: str | None = None) -> dict:
        """Run the delivery and check its end; an end that is a stop is checked with its need."""
        done = run.deliver()
        if need is None:
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(run.line(done)["end"], end)
            return run.line(done)
        return self.stopped(run, done, end, need)


class Landing(Scenario):
    def attempt(self, run: StubbedRun) -> Path:
        """The last child of the land run that runs `land-attempt`."""
        found = [child for child in run.children(self.child(run, "land"))
                 if json.loads((child / "run.json").read_text("utf-8"))["procedure"] == "land-attempt"]
        return found[-1]

    def land_transitions(self, run: StubbedRun) -> list[tuple[str, str]]:
        return run.transitions(self.attempt(run))

    def release_transitions(self, run: StubbedRun) -> list[tuple[str, str]]:
        return run.transitions(self.child(run, "land"))

    def prepared_head(self, run: StubbedRun) -> str:
        return self.stored(self.attempt(run), "prepare")["head"]

    def entered(self, run: StubbedRun) -> set[str]:
        return {e["step"] for e in run.events(self.attempt(run)) if e["event"] == "step_entered"}


def hold_comments(run: StubbedRun) -> list[dict]:
    """The stored comments of the issue that carry a verify fence."""
    return [comment for comment in run.forge.stored() if "```verify" in comment["body"]]


def held_label(run: StubbedRun) -> bool:
    return "needs-verification" in run.forge.issue()["labels"]
