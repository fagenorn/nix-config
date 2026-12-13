"""The ledger builder the land tests share: `LedgerMaker` makes runs, calls and step visits with `engine_ledger` under a
temporary `HOME`'s runs root, the state `land_tally` and the landing's tally commands read."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_ledger

from .engine_procedure_copies import PROCEDURES

NOW = datetime(2026, 11, 24, 9, 0, 0, tzinfo=timezone.utc)
AT = "2026-11-24T09:00:00Z"
ZERO_TOKENS = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}
OUTLINE_PROCEDURES = ("outline", "outline-build", "outline-slice")


class LedgerMaker:
    """Builds runs, calls and step visits with `engine_ledger` under `use_home`'s runs root."""

    def use_home(self, home: Path, *, outline: bool = False) -> None:
        """The land callers keep the `{}` procedure stubs; `outline` copies the shipped outline, outline-build and
        outline-slice procedure files, the copies `outline_record` reads a run's steps from."""
        self.home = home
        self.procedures = home / "procedures"
        self.procedures.mkdir(exist_ok=True)
        for name in ("deliver", "direct", "land", "land-attempt", "look", "verify"):
            (self.procedures / f"{name}.json").write_text("{}", encoding="utf-8")
        if outline:
            for name in OUTLINE_PROCEDURES:
                shutil.copyfile(PROCEDURES / f"{name}.json", self.procedures / f"{name}.json")
        self.token = iter([f"{letter}111" for letter in "abcdefghijklmnopqrstuvwxyz"]
                          + [f"{number:04d}" for number in range(10000)])

    def run_of(self, procedure: str, *, issue: int = 7, parent: Path | None = None,
               project: str = "example/project") -> Path:
        return engine_ledger.create_run(
            project=project, issue=issue, procedure=procedure, procedures_dir=self.procedures,
            platform_revision="0" * 40, host="host-a", inputs={"holder": "host-a/x"}, now=NOW,
            token=next(self.token), parent=None if parent is None else parent.name,
            root=self.home / ".agents" / "state" / "engine" / "runs")

    def call(self, parent: Path, child: Path, visit: int = 1) -> None:
        engine_ledger.append_event(parent, {"event": "call", "at": AT, "step": "call", "visit": visit,
                                            "child": child.name, "index": 0, "items": 1})

    def enter(self, run: Path, step: str, visit: int = 1) -> None:
        engine_ledger.append_event(run, {"event": "step_entered", "at": AT, "step": step, "visit": visit,
                                         "stage": "landing"})

    def visit(self, run: Path, step: str, visit: int, outcome: str, result: dict) -> None:
        self.enter(run, step, visit)
        engine_ledger.store_result(run, step=step, visit=visit, result=result, at=AT, wall_seconds=0,
                                   turns=0, tokens=dict(ZERO_TOKENS), spend_usd=0)
        engine_ledger.append_event(run, {"event": "outcome_graded", "at": AT, "step": step, "visit": visit,
                                         "outcome": outcome})
        engine_ledger.append_event(run, {"event": "transition_taken", "at": AT, "step": step, "visit": visit,
                                         "outcome": outcome, "to": "next"})

    def delivery(self) -> tuple[Path, Path, Path, Path, Path]:
        """The root `deliver` run, then `land` L1 with its attempt A1 and `land` L2 with its attempt A2."""
        root = self.run_of("deliver")
        l1 = self.run_of("land", parent=root)
        self.call(root, l1, 1)
        a1 = self.run_of("land-attempt", parent=l1)
        self.call(l1, a1)
        l2 = self.run_of("land", parent=root)
        self.call(root, l2, 2)
        a2 = self.run_of("land-attempt", parent=l2)
        self.call(l2, a2)
        return root, l1, a1, l2, a2
