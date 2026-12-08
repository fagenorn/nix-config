"""The shared base of the outline scenario modules (`tests/test_engine_outline*.py`): the `OutlineScenario` case, which
runs `engine deliver --plan outline` on the fixture project and reads the runs it leaves, and the replies and readers
two or more of them use."""

from __future__ import annotations

import json
import unittest
from collections.abc import Iterator
from pathlib import Path

from tests.engine_outline_fixtures import DESIGN_PASS, OUTLINE, TWO_SLICES, holding, lane_building, with_reads
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_stubbed_scenario import SHA, Scenario
from tests.engine_stubbed_world import IMPLEMENTED, StubbedRun

STANDARD = ("Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n\n"
            "## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n")

BLOCKED_BUILD = {"status": "blocked", "start_head": SHA, "commit": SHA, "notes": "n", "acceptance": [],
                 "sensitive": False, "ineligible": False, "tests": [], "holds": SHA}

ROOT_ORDER = ["start", "plan-preflight", "outline", "outline-read", "design-review", "outline-note", "stack-sync-build",
              "build", "stack-sync-verify", "verification", "land-gate", "land-held", "landing", "closing"]


def building(path: str, text: str) -> dict:
    """An implementer entry that commits `text` to `path` and reports the default acceptance."""
    return holding({"reply": dict(IMPLEMENTED["reply"]), "commit": {"path": path, "text": text}})


def procedure_of(run_dir: Path) -> str:
    return json.loads((run_dir / "run.json").read_text("utf-8"))["procedure"]


def session_of(launch: dict) -> str:
    argv = launch["argv"]
    return argv[argv.index("--resume" if "--resume" in argv else "--session-id") + 1]


def procedure_document(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))


class OutlineScenario(Scenario):
    def outlined(self, replies: dict | None = None, body: str = STANDARD, reads: bool = False, **members) -> StubbedRun:
        """A run on a standard-lane body: the outline passes its design review and the implementer commits."""
        given = {"outline": OUTLINE, "design-review": DESIGN_PASS, "build": holding(IMPLEMENTED), **(replies or {})}
        run = self.stubbed(body=body, replies=given, **members)
        if reads:
            run.answer("outline", with_reads(given["outline"], run.worktree_path))
        return run

    def two_slices(self, **replies) -> StubbedRun:
        return self.outlined({"outline": TWO_SLICES, "build#1": building("fixture/one.txt", "ONE\n"),
                              "build#2": building("fixture/two.txt", "TWO\n"), **replies}, reads=True)

    def in_lanes(self, outline: dict, *written: str, sleep: float = 0) -> StubbedRun:
        """A run of `outline` whose k-th implementer session (in launch order) commits the file `written[k - 1]`, in the
        worktree its own session runs in; each session stays open `sleep` seconds first."""
        entries = {f"build#{k}": lane_building(IMPLEMENTED["reply"], path, f"{path}\n", sleep)
                   for k, path in enumerate(written, 1)}
        return self.outlined({"outline": outline, **entries}, reads=True)

    def finish(self, run: StubbedRun, end: str, need: str | None = None) -> dict:
        done = run.deliver(plan="outline")
        if need is None:
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(run.line(done)["end"], end)
            return run.line(done)
        return self.stopped(run, done, end, need)

    def descendants(self, run: StubbedRun, parent: Path) -> Iterator[Path]:
        for child in run.children(parent):
            yield child
            yield from self.descendants(run, child)

    def named(self, run: StubbedRun, procedure: str) -> list[Path]:
        return [child for child in self.descendants(run, run.runs()[0]) if procedure_of(child) == procedure]

    def entered(self, run: StubbedRun, run_dir: Path) -> list[str]:
        return [e["step"] for e in run.events(run_dir) if e["event"] == "step_entered"]

    def launched(self, run: StubbedRun, key: str) -> list[dict]:
        return [launch for launch in run.launches() if launch["key"] == key]

    def committed(self, run: StubbedRun, path: str) -> list[str]:
        """The non-merge commits on the origin's `main` that touch `path`."""
        return run.world.git(run.fixture.root, "--git-dir", run.bare, "log", "--no-merges", "--format=%H", "main",
                             "--", path).split()

    def sessions(self, run: StubbedRun, run_dir: Path, step: str) -> int:
        return len([e for e in run.events(run_dir) if e["event"] == "session_starting" and e["step"] == step])


if __name__ == "__main__":
    unittest.main()
