"""The shared base of the look scenario modules (`tests/test_engine_look*.py`): the `LookRun` case, which runs a marked
delivery to its `awaiting-look` stop on a copy of the shipped procedures and reads the look runs it leaves, the
`LookRecovery` case that adds the readers of the recovery steps, and the replies two or more of them use."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from agent_tools.delivery import engine_core, look_marker
from tests.engine_procedure_copies import PROCEDURES, marked_on_the_direct_lane
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario, committing
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import REAL_GIT

ASKED = [("renew", "renewed"), ("looked", "open"), ("reread", "needed"), ("reasked", "unanswered")]
FIXED = committing("fixture/greet_fr.py", "GREETING = 'Bonjour'\n", tests=["checks/check_greet.py"])
PASSING = {"verdict": "pass", "findings": []}
FIXING = {"owner-fix": FIXED, "owner-review": PASSING}
CI_FIXED = committing("fixture/fix.py", "FIXED = 1\n", tests=["checks/check_greet.py"])
CI_FIXING = {"ci-fix": CI_FIXED, "ci-review": PASSING}


LOOK = json.loads((PROCEDURES / "look.json").read_text("utf-8"))
HEAD = "a" * 40
WORKTREE = {"worktree_path": "/w", "branch": "b", "integration_branch": "main", "title": "t", "body": "b"}
OPENED = ("opened", "open", {"pr": 7})
# a look run's steps up to its first checks read, and the steps a head that was pushed again goes through to it
FIRST_READ = [("renew", "renewed"), ("looked", "first", {"pr": 7, "head": HEAD, "worktree_path": "/w"}),
              ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": HEAD}), ("push", "ok"),
              ("pushed", "pushed"), ("find-pull", "open"), OPENED]
PUSHED_AGAIN = [("prepare", "ready", WORKTREE), ("expect", "clean", {"head": HEAD}), ("push", "ok"),
                ("pushed", "pushed"), ("find-pull", "open"), OPENED]
# a continue's look run up to its read of the owner's answer
REREAD = [("renew", "renewed"), ("looked", "open", {"pr": 7, "head": HEAD, "worktree_path": "/w"})]


def replayed(*steps: tuple) -> engine_core.Replay:
    """The shipped look procedure replayed over `(step, outcome[, result])` triples, each as an entered and an outcome
    event, with no delivery: the action the core takes next and the transitions it took. A decide step is no triple,
    the core grades it itself."""
    events: list[dict] = []
    for step, outcome, *result in steps:
        events += [{"type": "entered", "step": step},
                   {"type": "outcome", "step": step, "outcome": outcome, **({"result": result[0]} if result else {})}]
    return engine_core.replay(LOOK, {"holder": "h", "issue": "1", "repo": "o/r", "repo_root": "/r"}, events)


def edges_of(replay: engine_core.Replay) -> list[tuple[str, str]]:
    return [(taken.step, taken.outcome) for taken in replay.transitions]


class LookRun(Scenario):
    def asked(self, run: StubbedRun) -> tuple[Path, int, str]:
        """Run the delivery to its first `awaiting-look` stop; the copy it ran on, the pull request and its head."""
        procedures = marked_on_the_direct_lane(run.tmp)
        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        return procedures, run.pulls()[0]["number"], run.origin_tip(run.branch)

    def newest(self, run: StubbedRun) -> Path:
        return self.child(run, "look", last=True)

    def entered(self, run: StubbedRun, directory: Path) -> list[str]:
        return [e["step"] for e in run.events(directory) if e["event"] == "step_entered"]

    def merged(self, run: StubbedRun, sha: str) -> bool:
        return subprocess.run([REAL_GIT, "-C", run.bare, "merge-base", "--is-ancestor", sha, "main"],
                              check=False).returncode == 0

    def changes(self, run: StubbedRun, pr: int, head: str, answer: str = "changes",
                words: str | None = "greet in French too") -> None:
        run.post_comment(look_marker.approval_body(run.issue, pr, head, answer, "m2", words=words))


class LookRecovery(LookRun):
    def walk(self, run: StubbedRun) -> list[tuple[str, str]]:
        return run.transitions(self.newest(run))

    def in_order(self, walk: list, *edges: tuple[str, str]) -> None:
        at = 0
        for edge in edges:
            self.assertIn(edge, walk[at:], f"{edge} not after position {at} of {walk}")
            at = walk.index(edge, at) + 1

    def count(self, run: StubbedRun, step: str) -> int:
        return self.keys(run).count(step)

    def asked_run(self, **members) -> tuple[StubbedRun, Path]:
        run = self.stubbed(body=LOOK_BODY, **members)
        return run, marked_on_the_direct_lane(run.tmp)
