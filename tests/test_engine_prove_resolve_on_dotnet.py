"""A build whose test proof is refused for files conflicting with main resolves main in once and proves again (issue 2339).

One whole stubbed `engine deliver --plan outline` on the fixture project (`tests/engine_stubbed_world.py`) replays
run 2204: the build commits a test file that main also adds with other text, the proof's own merge of `origin/main`
conflicts, the `prove-resolve` session merges main in keeping the issue's test and the proof runs again and passes.
The routes out of `prove`, `prove-failed`, `prove-resolve`, `prove-conflict` and `prove-refused` are replayed in this
process (`tests/engine_route_walk.py`)."""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

from agent_tools.delivery import engine_rounds
from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import edges_of
from tests.engine_outline_fixtures import holding
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ
from tests.test_engine_outline_route_steps import BUILD_INPUTS, BUILD_PROCEDURE, BUILT, to_the_implement

TIER = "integration"  # the stubbed delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("outline-build",), only=("prove-resolve", "prove-conflict", "prove-refused"))

NEW_TEST = "checks/check_farewell.py"
OWN_TEST = "def check_farewell():\n    return True\n"
MAIN_TEST = "def check_farewell():\n    return False\n"


def conflicting(*files: str) -> dict:
    """The proof's refusal for files that conflict with origin/main, in the shape of run 2204's `prove.1.json`."""
    return {"verdict": "error", "measured": False,
            "reason": f"the branch b conflicts with origin/main in {', '.join(files)}: merge origin/main into it in /w, "
                      "resolve those files, commit and continue",
            "tests": [], "passing": [], "files": list(files),
            "named": [{"finding": f, "restates": "a file that conflicts with origin/main"} for f in files]}


CONFLICTED = conflicting(".github/workflows/ci.yaml", "lib/agent-tools.nix")
CONFLICTED_AGAIN = conflicting("tests/test_docs_tree.py")
ERRORED = {"verdict": "error", "measured": False, "reason": "the run with the change wrote no readable results",
           "tests": [], "passing": [], "named": []}
PROVED = {"verdict": "proved", "measured": True, "reason": "", "passing": [],
          "tests": [{"name": NEW_TEST, "passes_with_change": True, "fails_without_change": True, "seconds": 0.5}]}
RESOLVED = {"status": "done", "notes": "resolved .github/workflows/ci.yaml and lib/agent-tools.nix"}
BLOCKED = {"status": "blocked", "notes": "n"}

RESOLVE_SHAPE = {
    "id": "prove-resolve", "stage": "building", "kind": "agent", "role": "implementer", "prompt": "prove-resolve.md",
    "reply": "restack-resolve.reply.json", "outcome_from": "status",
    "worktree": {"path": "preflight.worktree_path", "branch": "preflight.branch"}, "holds": "run", "mutates": True,
    "max_visits": 1,
    "in": ["run.issue", "preflight.worktree_path", "preflight.branch", "preflight.integration_branch", "prove.files"],
    "on": {"done": "prove", "blocked": "prove-conflict", "no-reply": "prove-refused", "out-of-bounds": "prove-refused",
           "exhausted": "prove-refused"}}
CONFLICT_SHAPE = {
    "id": "prove-conflict", "stage": "building", "kind": "decide", "grader": "prove-gate", "holds": "run",
    "in": ["run.stopped", "prove.named", "prove.verdict"],
    "on": {"stop": "slice-conflict", "answer": "slice-conflict", "resolve": "slice-conflict"}}
REFUSED_SHAPE = {
    "id": "prove-refused", "stage": "building", "kind": "decide", "grader": "prove-gate", "holds": "run",
    "in": ["run.stopped", "prove.named", "prove.verdict"],
    "on": {"stop": "task", "answer": "task", "resolve": "task"}}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Scenario, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Scenario, Replayed))


class ProveResolveRunTest(OutlineScenario):
    def test_a_build_whose_proof_main_conflicts_with_resolves_main_in_proves_again_and_is_delivered(self):
        build = holding({**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [NEW_TEST]},
                         "commit_again": {"path": NEW_TEST, "text": OWN_TEST},
                         "upstream": {"path": NEW_TEST, "text": MAIN_TEST}})
        resolve = {"reply": RESOLVED, "merge": {"resolve": {NEW_TEST: OWN_TEST}}}
        run = self.outlined({"build": build, "prove-resolve": resolve}, reads=True, tests="dependent")

        self.finish(run, "done")

        child = self.named(run, "outline-build")[-1]
        edges = run.transitions(child)
        wanted = [("prove", "error"), ("prove-failed", "resolve"), ("prove-resolve", "done"), ("prove", "proved")]
        self.assertIn(wanted, [edges[i:i + 4] for i in range(len(edges))])
        self.assertEqual(self.stored(child, "prove")["files"], [NEW_TEST])
        self.assertEqual(self.stored(child, "prove", 2)["verdict"], "proved")
        self.assertEqual(len(self.launched(run, "prove-resolve")), 1)
        prompt = (child / "sessions" / "prove-resolve.1.prompt.md").read_text(encoding="utf-8")
        self.assertIn(NEW_TEST, prompt)
        self.assertIn("origin/main", prompt)
        landed = subprocess.run([REAL_GIT, "--git-dir", str(run.bare), "show", f"main:{NEW_TEST}"],
                                capture_output=True, text=True)  # the delivered branch is gone: read what main holds
        self.assertEqual((landed.returncode, landed.stdout), (0, OWN_TEST), landed.stderr)


class ProveResolveRouteTests(Replayed):
    """The routes out of `prove` and `prove-failed` into the resolution steps of the outline build, replayed."""

    def walk(self, *events: list[dict], stopped: str | None = None, answered: str | None = None):
        return self.replay("outline-build", {**BUILD_INPUTS, "stopped": stopped, "answered": answered},
                           to_the_implement(), reported("implement", "built", BUILT), *events)

    def test_a_conflict_refusal_starts_prove_resolve_and_a_resolution_proves_again_and_goes_on(self):
        refused = reported("prove", "error", CONFLICTED)
        resolved = refused + reported("prove-resolve", "done", RESOLVED)

        first = self.walk(refused)
        again = self.walk(resolved)
        done = self.walk(resolved, reported("prove", "proved", PROVED))

        self.assertIsInstance(first.action, StartSession)
        self.assertEqual(first.action.step, "prove-resolve")
        args = dict(first.action.args)
        self.assertEqual((args["preflight.worktree_path"], args["preflight.branch"], args["preflight.integration_branch"]),
                         ("/w", "b", "main"))
        self.assertEqual(args["prove.files"], CONFLICTED["files"])
        self.assertIsInstance(again.action, RunCommand)
        self.assertEqual((again.action.step, again.action.visit), ("prove", 2))
        self.assertEqual(edges_of(done)[-5:], [("prove", "error"), ("prove-failed", "resolve"), ("prove-resolve", "done"),
                                               ("prove", "proved"), ("implemented", "lite")])

    def test_a_blocked_resolution_stops_at_slice_conflict_naming_the_files(self):
        replay = self.walk(reported("prove", "error", CONFLICTED), reported("prove-resolve", "blocked", BLOCKED))

        self.assertEqual(replay.action, Stop("slice-conflict", "owner-decision", "lanes"))
        self.assertEqual(edges_of(replay)[-2:], [("prove-resolve", "blocked"), ("prove-conflict", "resolve")])
        self.assertEqual(engine_rounds.stop_names(Path("/nonexistent"), [], replay.transitions[-1]), CONFLICTED["named"])
        self.assertIn("lib/agent-tools.nix", engine_rounds.named_sentence(CONFLICTED["named"]))

    def test_a_second_refusal_after_a_resolution_stops_at_task_naming_its_files_with_no_second_session(self):
        replay = self.walk(reported("prove", "error", CONFLICTED), reported("prove-resolve", "done", RESOLVED),
                           reported("prove", "error", CONFLICTED_AGAIN))

        self.assertEqual(replay.action, Stop("task", "owner-decision", "lanes"))
        edges = edges_of(replay)
        self.assertEqual(edges[-3:], [("prove-failed", "resolve"), ("prove-resolve", "exhausted"),
                                      ("prove-refused", "resolve")])
        self.assertEqual(list(replay.transitions[-1].named), CONFLICTED_AGAIN["named"])
        self.assertEqual([e for e in edges if e[0] == "prove-resolve"],
                         [("prove-resolve", "done"), ("prove-resolve", "exhausted")])

    def test_a_resolver_with_no_reply_or_out_of_bounds_stops_at_task_naming_the_files(self):
        for outcome in ("no-reply", "out-of-bounds"):
            with self.subTest(outcome=outcome):
                replay = self.walk(reported("prove", "error", CONFLICTED), reported("prove-resolve", outcome))

                self.assertEqual(replay.action, Stop("task", "owner-decision", "lanes"))
                self.assertEqual(edges_of(replay)[-1], ("prove-refused", "resolve"))
                self.assertEqual(list(replay.transitions[-1].named), CONFLICTED["named"])

    def test_a_proof_error_that_names_no_file_or_answers_a_task_stop_starts_no_resolution(self):
        plain = self.walk(reported("prove", "error", ERRORED))
        answered = self.walk(reported("prove", "error", CONFLICTED), stopped="task")
        standing = self.walk(reported("prove", "error", CONFLICTED), answered="task")

        self.assertEqual(plain.action, Stop("task", "owner-decision", "lanes"))
        self.assertEqual(edges_of(plain)[-2:], [("prove", "error"), ("prove-failed", "stop")])
        for replay in (answered, standing):
            self.assertIsInstance(replay.action, StartSession)
            self.assertEqual(replay.action.step, "prove-fix")
        for replay in (plain, answered, standing):
            self.assertEqual([e for e in edges_of(replay) if e[0] == "prove-resolve"], [])

    def test_the_resolution_steps_are_shaped_as_the_route_needs(self):
        steps = {s["id"]: s for s in BUILD_PROCEDURE["steps"]}

        self.assertEqual(steps["prove-resolve"], RESOLVE_SHAPE)
        self.assertEqual(steps["prove-conflict"], CONFLICT_SHAPE)
        self.assertEqual(steps["prove-refused"], REFUSED_SHAPE)
        self.assertEqual(steps["prove-failed"]["on"]["resolve"], "prove-resolve")
        self.assertIn("run.answered", steps["prove-failed"]["in"])  # a standing answer keeps the resolver away
        self.assertEqual(steps["prove-gate"]["on"]["resolve"], "test-passes")
        ids = [s["id"] for s in BUILD_PROCEDURE["steps"]]
        start = ids.index("prove-failed")
        self.assertEqual(ids[start:start + 5],
                         ["prove-failed", "prove-resolve", "prove-conflict", "prove-refused", "prove-fix"])
        self.assertIn("keep_alive", BUILD_PROCEDURE)
        self.assertLessEqual(len(BUILD_PROCEDURE["steps"]), 60)

    def test_the_resolve_prompt_merges_the_integration_branch_once_and_aborts_when_blocked(self):
        raw = (PROCEDURES / "prove-resolve.md").read_text(encoding="utf-8")
        text = re.sub(r"\s+", " ", raw)

        for needle in ("git -C <worktree> merge --no-ff origin/{{preflight.integration_branch}}",
                       "git -C <worktree> merge-base --is-ancestor origin/{{preflight.integration_branch}} HEAD",
                       "leave no merge in progress (git -C <worktree> merge --abort)",
                       "keep the issue's own intent", "{{prove.files}}", "Do not push."):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertLess(len(raw.encode("utf-8")), 8192)


if __name__ == "__main__":
    unittest.main()
