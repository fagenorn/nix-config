"""The stack steps of the shipped entry procedures, replayed in this process (issue 2176, ADR-delivery-040).

A dropped blocker stops the dependent: the `stack-sync` step is run in process through `issue_setup.main` over a git
world whose blocker branch was reset past the head the dependent started from, and the shipped procedures are replayed
over what it printed (`engine_core.replay`). The blocker's readings themselves are `tests/test_stacked_branch.py`'s."""

from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, issue_setup, stacked_branch
from agent_tools.delivery.engine_core import Stop
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import CLOSE_OUT_INPUTS, Replayed, reported
from tests.engine_stubbed_world import DEFAULT_BODY
from tests.guard_policy_world import GuardPolicyWorld, install_platform_manifest_in_environ
from tests.outline_runs import RunTree
from tests.test_engine_check import load
from tests.test_engine_default_entry import read_issue
from tests.test_engine_outline_route_steps import INPUTS

TIER = "integration"  # the stack-sync step runs in process over a real git project with a local bare origin

setUpModule = install_platform_manifest_in_environ

SLUG = "example/setup"
BLOCKER, DEPENDENT = 41, 43
BRANCH, BLOCKER_BRANCH = "issue-43-the-dependent", "issue-41-the-blocker"
DROPPED = "blocker-dropped"
GATE, UNLANDED = "land-gate", "blocker-unlanded"
SYNCED_PROCEDURES = ("default", "deliver", "outline", "restack")


def sync_steps(document: dict) -> list[dict]:
    """The steps of `document` that run `issue-setup stack-sync`: its sync steps and the restack check."""
    return [step for step in document["steps"] if step.get("subcommand") == "stack-sync"]


class StackStepsTest(unittest.TestCase):
    def setUp(self):
        self.world = GuardPolicyWorld(self)
        self.root = self.world.project(SLUG, SLUG, register=False)
        self.base = self.git("rev-parse", "origin/main")
        first = self.git("commit-tree", f"{self.base}^{{tree}}", "-p", self.base, "-m", "blocker one")
        self.head = self.git("commit-tree", f"{first}^{{tree}}", "-p", first, "-m", "blocker two")
        self.git("branch", BLOCKER_BRANCH, self.head)
        self.worktree = Path(self.world.home) / "dependent"
        self.git("worktree", "add", "--no-track", "-b", BRANCH, str(self.worktree), self.head)
        runs = RunTree(self, Path(self.world.home) / ".agents" / "state" / "engine" / "runs")
        run = runs.run("default", [{"id": "start", "kind": "command"}], issue=DEPENDENT, inputs={})
        stacked_branch.write(run, stacked_branch.Stack(BLOCKER, "41-20261127T120000Z-0001", BLOCKER_BRANCH, self.head))
        self.holder = f"host-a/{run.name}"

    def git(self, *args: str) -> str:
        return self.world.git(self.root, *args).strip()

    def sync(self) -> tuple[int, dict]:
        """`issue-setup stack-sync` for the dependent, run in this process: (exit status, the document it printed)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.world.env, clear=True), contextlib.redirect_stdout(out):
            code = issue_setup.main(["stack-sync", "--holder", self.holder, "--issue", str(DEPENDENT),
                                     "--worktree-path", str(self.worktree)])
        return code, json.loads(out.getvalue())

    def gate(self) -> tuple[int, dict]:
        """`issue-setup stack-landed` for the dependent, run in this process: (exit status, the document it printed)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.world.env, clear=True), contextlib.redirect_stdout(out):
            code = issue_setup.main(["stack-landed", "--holder", self.holder, "--issue", str(DEPENDENT),
                                     "--worktree-path", str(self.worktree)])
        return code, json.loads(out.getvalue())

    def test_landing_waits_for_the_blocker_then_lands_on_the_integration_branch_that_holds_it(self):
        for name in sorted(path.stem for path in PROCEDURES.glob("*.json")):  # every entry that calls `land` is gated
            document = load(PROCEDURES, name)
            if not any(step.get("procedure") == "land" for step in document.get("steps", ())):
                continue
            with self.subTest(procedure=name):
                steps = {step["id"]: step for step in document["steps"]}
                into = {step["id"] for step in document["steps"] if "landing" in step.get("on", {}).values()}
                self.assertEqual(into, {GATE}, "only the landing gate goes on to the landing")
                self.assertEqual(steps[GATE]["on"]["free"], "landing")
                self.assertEqual(steps[GATE]["on"]["landed"], "landing")
                self.assertEqual(steps[GATE]["on"]["merged"], "verification")
                self.assertEqual(steps[GATE]["on"]["waiting"], UNLANDED)
                self.assertEqual(steps[GATE]["on"]["dropped"], DROPPED)
                self.assertEqual(steps[steps[GATE]["on"]["conflict"]]["procedure"], "restack")
                self.assertEqual(document["stops"][UNLANDED], {"need": "retry", "reenter": GATE})
                for stepping in ("look-gate", "looking", "reverified"):
                    self.assertIn(GATE, steps[stepping]["on"].values(), stepping)

        code, free = self.gate()
        self.assertEqual((code, free["verdict"]), (0, "waiting"), free)
        self.assertIn(f"#{BLOCKER}", free["detail"])

        built = reported("direct-lane", "done", Replayed.ended("done")) + reported("stack-sync-verify", "free", {"verdict": "free"}) \
            + reported("verification", "done", Replayed.ended("done"))
        default = read_issue(DEFAULT_BODY) + reported("stack-sync-route", "free", {"verdict": "free"}) + built
        deliver = Replayed.events_to_direct_lane() + built
        for name, inputs, events in (("default", INPUTS, default), ("deliver", CLOSE_OUT_INPUTS, deliver)):
            waiting = engine_core.replay(load(PROCEDURES, name), inputs, events + reported(GATE, "waiting", free))
            self.assertEqual(waiting.action, Stop(UNLANDED, "retry", GATE), name)

        self.git("-C", str(self.worktree), "commit", "--allow-empty", "-m", "the dependent's own work")
        merged_main = self.git("commit-tree", f"{self.head}^{{tree}}", "-p", self.base, "-p", self.head, "-m", "merge the blocker")
        self.git("push", "origin", f"{merged_main}:refs/heads/main")
        code, moved = self.gate()
        self.assertEqual((code, moved["verdict"]), (0, "merged"), moved)
        self.assertEqual(self.git("-C", str(self.worktree), "merge-base", "--is-ancestor", merged_main, "HEAD"), "")
        self.assertEqual(self.git("-C", str(self.worktree), "rev-parse", "HEAD"), moved["head"])
        for name, inputs, events in (("default", INPUTS, default), ("deliver", CLOSE_OUT_INPUTS, deliver)):
            again = engine_core.replay(load(PROCEDURES, name), inputs, events + reported(GATE, "merged", moved))
            self.assertEqual(again.action.step, "verification", name)
        code, landed = self.gate()
        self.assertEqual((code, landed["verdict"]), (0, "landed"), landed)

    def test_a_dropped_blocker_stops_the_dependent_at_blocker_dropped_naming_it(self):
        code, live = self.sync()
        self.assertEqual((code, live["verdict"]), (0, "current"), live)

        self.git("update-ref", f"refs/heads/{BLOCKER_BRANCH}", self.base)  # reset past the head the dependent started from
        code, reset = self.sync()
        self.assertEqual((code, reset["verdict"]), (0, "dropped"), reset)
        self.assertIn(f"#{BLOCKER}", reset["detail"])
        self.assertIn("reset", reset["detail"])

        events = [*read_issue(DEFAULT_BODY), *reported("stack-sync-route", "dropped", reset)]
        replay = engine_core.replay(load(PROCEDURES, "default"), INPUTS, events)
        self.assertEqual(replay.action, Stop(DROPPED, "owner-decision", "issue"))
        self.assertEqual(replay.transitions[-1].step, "stack-sync-route")
        stored = [e["result"] for e in events if e["type"] == "outcome" and e["step"] == "stack-sync-route"]
        self.assertIn(f"#{BLOCKER}", stored[0]["detail"])

        self.git("update-ref", "-d", f"refs/heads/{BLOCKER_BRANCH}")  # a deleted branch reads dropped too
        code, deleted = self.sync()
        self.assertEqual((code, deleted["verdict"]), (0, "dropped"), deleted)
        self.assertIn("absent", deleted["detail"])

        walked = (Replayed.events_to_direct_lane() + reported("direct-lane", "done", Replayed.ended("done"))
                  + reported("stack-sync-verify", "dropped", reset))
        self.assertEqual(engine_core.replay(load(PROCEDURES, "deliver"), CLOSE_OUT_INPUTS, walked).action,
                         Stop(DROPPED, "owner-decision", "stack-sync-verify"))

        for name in SYNCED_PROCEDURES:  # every sync step and the restack check, in every procedure that has one
            document = load(PROCEDURES, name)
            self.assertIn(DROPPED, document["stops"], name)
            for step in sync_steps(document):
                self.assertEqual(step["on"]["dropped"], DROPPED, f"{name}.{step['id']}")
            for step in document["steps"]:
                if step.get("procedure") == "restack":  # a child that stopped at it ends the parent there
                    self.assertEqual(step["on"][DROPPED], DROPPED, f"{name}.{step['id']}")


if __name__ == "__main__":
    unittest.main()
