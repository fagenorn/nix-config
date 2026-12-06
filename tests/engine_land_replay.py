"""The shared base of the in-process land branch modules (`tests/test_engine_land_*.py`): the `LandReplay` case replays
the shipped `land-attempt` and `land` procedures over prepared steps, and runs the `landing` command of a shipped step
in this process over a `LedgerMaker` ledger and the fake forge, and the steps and results two or more of them use.

`engine_core.replay` walks a shipped procedure over prepared `entered` and `outcome` events (`events_of` in
`tests/engine_look_support.py`): the action the core takes next, with the transitions it took, is what a test reads. A
command step the module replays is also run through `landing.main` with the arguments the shipped step's own `in` list
names where its verdict decides the branch under test (`command`); the steps whose branches `tests/test_landing_on_dotnet.py` and
`tests/test_land_attempt_lock_steps_on_dotnet.py` run at step level are replayed with the verdict those tests prove."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, landing
from agent_tools.system import forge_api
from tests.engine_look_support import HOLDER, WORKTREE, edges_of, events_of, sessions_along, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_landing_on_dotnet import ISSUE, OTHER, SHA, SLUG, lock_main, register_lock

H1, H2, H3 = SHA, OTHER, "3" * 40  # the head the attempt publishes, the head a sync or a fix makes of it
PR = 7
FINDING = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
FINDINGS = {"verdict": "findings", "findings": [FINDING]}
PASS = {"verdict": "pass", "findings": []}
TESTS = ["checks/check_greet.py"]
RED = ("gate", "red", {"verdict": "red", "failing": ["Fixture Checks"]})
SYNCED = ("merge-of", "clean", {"verdict": "clean", "head": H2})
REVIEW = ("merge-of", "review", {"verdict": "review", "merge_commit": H3, "head": H2})
RESOLVED = [("resolve", "done"), REVIEW]  # a conflict resolved, then the merge it made read back for review
CONFLICTED = [("probe", "conflicted", {"verdict": "conflicted", "files": ["fixture/farewell.py"]})]
FIXING = [("merge-review", "findings", FINDINGS), ("merge-fixes", "fix")]
BASE = {"run.repo": SLUG, "run.issue": ISSUE, "run.repo_root": "/r", "prepare.worktree_path": "/w",
        "prepare.integration_branch": "main", "expect.head": H1, "opened.pr": PR}


UNDRAFTED = ("undraft", "already")  # the pull request found open is no draft


def document(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))


def fix_reply(start: str, commit: str, tests: list | None = None, notes: str = "n", **more) -> dict:
    """The members of a fix session's reply as its step stores them."""
    return {"status": "done", "start_head": start, "commit": commit, "tests": TESTS if tests is None else tests,
            "notes": notes, "declines": [], **more}


def published(head: str = H1, *, created: bool = False) -> list[tuple]:
    """An attempt's steps from its claim renewal to the pull request it found or opened at `head`."""
    found = [("find-pull", "absent"), ("create", "ok")] if created else [("find-pull", "open", {"pr": PR}),
                                                                         ("refresh", "unchanged")]
    return [("renew", "renewed"), ("prepare", "ready", {**WORKTREE, "head": head}), ("settled", "unmerged"),
            *pushed(head), *found, ("opened", "open", {"pr": PR}), UNDRAFTED]


def pushed(head: str) -> list[tuple]:
    return [("expect", "clean", {"head": head}), ("push", "ok"), ("pushed", "pushed")]


def republished(head: str = H1) -> list[tuple]:
    """The steps after a sync or a fix: the attempt goes back through `expect` to the pull request it already has."""
    return [*pushed(head), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"), ("opened", "open", {"pr": PR}),
            UNDRAFTED]


def read(head: str = H1, probe: str = "clean") -> list[tuple]:
    """The probe and the checks read before the lock, and the reading of `main` after them (issue 1999)."""
    return [("probe", probe), ("gate", "green", {"verdict": "green", "head": head}), ("main", "green")]


def merged(held: str | None = None) -> list[tuple]:
    """From the lock to the merge read back; the lock is taken at `held` when that is named."""
    return [lock_held(held) if held else ("lock", "held"), ("fresh", "clean"), ("head", "pushed"),
            ("recheck", "held"), ("merge-pr", "ok"), ("merged", "merged")]


class LandReplay(LedgerMaker, unittest.TestCase):
    """The shipped land procedures replayed over prepared steps, and the `landing` commands of their steps run here."""

    steps: StepCoverage  # the coverage of the module: each module names its own

    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of the module
        self.steps.select(self.id())
        return super().run(result)

    def attempt(self, *steps: tuple) -> engine_core.Replay:
        """`land-attempt` replayed over `(step, outcome[, result])` triples; the steps it reached are the module's."""
        result = engine_core.replay(document("land-attempt"), HOLDER, events_of(steps))
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: self.steps.record({("land-attempt", step) for step in reached}))
        return result

    def assert_in_order(self, walk: list, *edges: tuple[str, str]) -> None:
        """Each edge occurs in `walk`, each after the one before it."""
        at = 0
        for edge in edges:
            self.assertIn(edge, walk[at:], f"{edge} not after position {at} of {walk}")
            at = walk.index(edge, at) + 1

    def landed(self, *steps: tuple) -> engine_core.Replay:
        """`land` replayed over its `attempt`, `waited` and `release` steps."""
        return engine_core.replay(document("land"), HOLDER, events_of(steps))

    def sessions(self, *steps: tuple) -> list[tuple[str, int]]:
        """The `StartSession` actions the attempt takes along `steps`: the action after each prefix of them."""
        return sessions_along(lambda *prefix: engine_core.replay(document("land-attempt"), HOLDER, events_of(prefix)),
                              *steps)

    def count(self, steps: tuple, name: str) -> int:
        return sum(1 for step in self.sessions(*steps) if step[0] == name)

    def ledger(self, steps: tuple = (), earlier: tuple = ()) -> str:
        """The holder of a delivery whose current attempt ran `steps` and whose earlier attempt ran `earlier`, in a
        ledger under a temporary `HOME`."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        root, _, first, _, attempt = self.delivery()
        self.current, self.earlier = attempt, first
        for run, ran in ((first, earlier), (attempt, steps)):
            seen: dict[str, int] = {}
            for step, outcome, *result in ran:
                seen[step] = seen.get(step, 0) + 1
                self.visit(run, step, seen[step], outcome, result[0] if result else {"verdict": outcome})
        return f"host-a/{root.name}"

    def forge(self, lock: str | None) -> ForgeWorld:
        """The fake forge answered in this process, with the land lock at `lock` and the pull requests of both heads."""
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        register_lock(forge, lock, {H1: PR, H2: 8})
        self.enterContext(mock.patch.object(landing, "_resolve",
                                            return_value={"bindings": {"vcs": {"merge": {}}}}))
        self.enterContext(mock.patch.object(landing, "placement", return_value={"integration_branch": "main"}))
        return forge

    def command(self, procedure: str, step: str, holder: str, **values) -> dict:
        """The `landing` command of the shipped `step` run through `landing.main` with the arguments its own `in`
        list names, over `BASE` and `values`."""
        argv = step_argv(document(procedure), step, {**BASE, "run.holder": holder, **values})
        status, answer = lock_main(self, *argv)
        self.assertEqual(status, 0, answer)
        return answer

    def released(self, holder: str, end: str) -> dict:
        """The `land` procedure's `release` step for the attempt of `ledger` that stopped at `end`."""
        items = [{"end": end, "item": None, "run": self.current.name}]
        return self.command("land", "release", holder, **{"attempt.items": items})


def lock_held(head: str = H1) -> tuple:
    """A `lock` step that held the land lock at `head`, as the ledger carries it."""
    return "lock", "held", {"verdict": "held", "lock": {"lock_sha": head}}
