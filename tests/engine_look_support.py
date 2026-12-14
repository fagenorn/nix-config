"""The shared base of the look scenario modules (`tests/test_engine_look*.py`): the `LookRun` case, which runs a marked
delivery to its `awaiting-look` stop on a copy of the shipped procedures and reads the look runs it leaves, the
`LookRecovery` case that adds the readers of the recovery steps, the `Replayed` case of the modules that replay the
shipped procedures in process (with `DELIVERED`, a marked delivery's steps up to its verification, and `ended`, what a
`call` step reports), and the replies two or more of them use."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, look_marker, stdin_args
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable, Invocation
from agent_tools.delivery.engine_core import StartSession
from agent_tools.system.siblings import sibling_argv
from tests.engine_plan_fixtures import PLAN_TASK
from tests.engine_procedure_copies import PROCEDURES, marked_on_the_direct_lane
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario, committing
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import REAL_GIT

# what `look-approval keep` reports of an issue with no `look states:` line: it names no state, so a shoot gives `none`
PICTURELESS = {"states": ""}
ASKED = [("look-answered", "unanswered"), ("renew", "renewed"), ("looked", "open"), ("reread", "needed"), ("rekeep", "needed"), ("reasked", "unanswered")]
FIXED = committing("fixture/greet_fr.py", "GREETING = 'Bonjour'\n", tests=["checks/check_greet.py"])
PASSING = {"verdict": "pass", "findings": []}
FIXING = {"owner-fix": FIXED, "owner-review": PASSING}


LOOK = json.loads((PROCEDURES / "look.json").read_text("utf-8"))
HEAD = "a" * 40
WORKTREE = {"worktree_path": "/w", "branch": "b", "integration_branch": "main", "title": "t", "body": "b"}
PLACED = {"worktree_path": "/w", "branch": "b", "integration_branch": "main"}  # what `landing looked` returns first
OPENED = ("opened", "open", {"pr": 7})
PUBLISHED = ("published", "pushed")  # the pull request's head is the one the look published
# a look run's steps up to the pull request it opened and found at the published head:
# the next step is the `probe` of the branch against its base
FIRST_READ = [("renew", "renewed"), ("looked", "first", PLACED),
              ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": HEAD}), ("push", "ok"),
              ("pushed", "pushed"), ("find-pull", "open", {"pr": 7}),
              ("refresh", "unchanged"), OPENED, PUBLISHED]


HOLDER = {"answered": None, "holder": "h", "issue": "1", "repo": "o/r", "repo_root": "/r", "root_dir": "/run"}


def assert_in_order(test: unittest.TestCase, walk: list, *edges: tuple[str, str]) -> None:
    """Assert `edges` occur in `walk` in the order given, each after the one before."""
    at = 0
    for edge in edges:
        test.assertIn(edge, walk[at:], f"{edge} not after position {at} of {walk}")
        at = walk.index(edge, at) + 1


def events_of(steps: tuple) -> list[dict]:
    """`(step, outcome[, result])` triples as the replay's events, each an entered and an outcome event."""
    events: list[dict] = []
    for step, outcome, *result in steps:
        events += [{"type": "entered", "step": step},
                   {"type": "outcome", "step": step, "outcome": outcome, **({"result": result[0]} if result else {})}]
    return events


def replayed(*steps: tuple) -> engine_core.Replay:
    """The shipped look procedure replayed over `(step, outcome[, result])` triples, with no delivery: the action the
    core takes next and the transitions it took. A decide step is no triple, the core grades it itself."""
    return engine_core.replay(LOOK, HOLDER, events_of(steps))


def sessions_along(replay_of: Callable[..., engine_core.Replay], *steps: tuple) -> list[tuple[str, int]]:
    """The `StartSession` actions `replay_of` takes along `steps`: the action after each prefix of them."""
    actions = [replay_of(*steps[:length]).action for length in range(1, len(steps) + 1)]
    return [(action.step, action.visit) for action in actions if isinstance(action, StartSession)]


def read_argv(invocation: Invocation, command: str) -> list[str]:
    """The arguments the platform `command` reads from `invocation`: its argv after the module's words, with the
    arguments the engine hands over on standard input expanded as the command's own `stdin_args.expand` reads them."""
    argv = list(invocation.argv[len(sibling_argv(PLATFORM_MODULES[command])):])
    with mock.patch("sys.stdin", io.StringIO((invocation.stdin or b"").decode("utf-8"))):
        return stdin_args.expand(argv, argparse.ArgumentParser())


def step_argv(document: dict, step: str, values: dict) -> list[str]:
    """The arguments of the shipped `step` of a procedure `document`, built from its `in` list over `values`."""
    spec = {each["id"]: each for each in document["steps"]}[step]
    table = CommandTable(PLATFORM_MODULES, {}, "unused")
    invocation = table.invocation(spec["command"], spec["subcommand"], [(path, values[path]) for path in spec["in"]])
    return read_argv(invocation, spec["command"])


def command_argv(action: engine_core.RunCommand) -> list[str]:
    """The arguments the platform command of a replay's `action` runs with, built from the inputs the replay resolved."""
    table = CommandTable(PLATFORM_MODULES, {}, "unused")
    return read_argv(table.invocation(action.command, action.subcommand, list(action.args)), action.command)


def edges_of(replay: engine_core.Replay) -> list[tuple[str, str]]:
    return [(taken.step, taken.outcome) for taken in replay.transitions]


def ended(end: str, **returned) -> dict:
    """What a `call` step reports for one child that ended `end`."""
    return {"items": [{"end": end}], **returned}


MARKED = ("## Acceptance criteria\n\n- [ ] [human] before merge: the settings page at 390 px"
          " \u2014 measured: the owner, on the console\n")
# a delivery of a look-marked issue on the standard lane, replayed from its start to the end of its verification
DELIVERED = [("start", "done", ended("done", merged_refs=[], branch="b", worktree_path="/w")),
             ("issue", "read", {"body": MARKED, "marked": True, "lane_paths": {}}),
             ("plan-preflight", "clear", {"issue_text": "t", "worktree_path": "/w", "branch": "b",
                                          "integration_branch": "main", "routed": [], "route_detail": ""}),
             ("plan", "planned", {"task_numbers": [1], "tasks": [PLAN_TASK]}), ("plan-read", "read", {"text": "p", "digest": "d"}),
             ("plan-review", "pass", {"verdict": "pass", "findings": []}), ("plan-note", "posted"),
             ("stack-sync-build", "free", {"verdict": "free"}), ("direct-lane", "done", ended("done")), ("stack-sync-verify", "free", {"verdict": "free"}),
             ("verification", "done", ended("done"))]


class Replayed(unittest.TestCase):
    """A case of a module that replays the shipped procedures in this process. The module sets `steps`, its
    `StepCoverage`: the case selects each test it runs on it and records the `look` steps each replay reached."""

    steps: StepCoverage

    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        self.steps.select(self.id())
        return super().run(result)

    def document(self, procedure: str) -> dict:
        """The shipped `procedure`'s document."""
        return json.loads((PROCEDURES / f"{procedure}.json").read_text("utf-8"))

    def in_order(self, walk: list, *edges: tuple[str, str]) -> None:
        assert_in_order(self, walk, *edges)

    def walk(self, procedure: str, *steps: tuple, events: list[dict] | None = None,
             holder: dict | None = None) -> engine_core.Replay:
        """The shipped `procedure` replayed over `(step, outcome[, result])` triples, each an entered and an outcome
        event, or over the `events` given: the action the core takes next and the transitions it took. A decide step
        is no triple, the core grades it itself. `holder` is the run's binding, `HOLDER` by default."""
        result = engine_core.replay(self.document(procedure), holder or HOLDER, events_of(steps) if events is None else events)
        if procedure == "look":
            reached = {step for step, _ in edges_of(result)}
            self.addCleanup(lambda: self.steps.record({("look", step) for step in reached}))
        return result

    def sessions(self, procedure: str, *steps: tuple) -> list[tuple[str, int]]:
        """The `StartSession` actions the core takes along `steps`: the action after each prefix of them."""
        return sessions_along(lambda *prefix: self.walk(procedure, *prefix), *steps)


def in_order(walk: list, *edges: tuple[str, str]) -> None:
    """Every edge of `edges` is in `walk`, each after the one before it."""
    at = 0
    for edge in edges:
        if edge not in walk[at:]:
            raise AssertionError(f"{edge} not after position {at} of {walk}")
        at = walk.index(edge, at) + 1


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
        assert_in_order(self, walk, *edges)

    def count(self, run: StubbedRun, step: str) -> int:
        return self.keys(run).count(step)

    def asked_run(self, **members) -> tuple[StubbedRun, Path]:
        run = self.stubbed(body=LOOK_BODY, **members)
        return run, marked_on_the_direct_lane(run.tmp)
