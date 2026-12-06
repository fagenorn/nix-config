"""Branch tests of the stops of the shipped `land` procedure (a head that moved, a red check with no fix, a lock that
cannot be freed, an unreadable rollup), each run in this process.

A stop is three parts. `engine_core.replay` walks the shipped `land-attempt` procedure over prepared `entered` and
`outcome` events to the attempt's end, and the test reads that the attempt reached neither `recheck` nor `merge-pr`
(the unreleased lock's attempt, which merged, reached both). `landing release` runs as the shipped `land` procedure's
`release` step names it: `step_argv` builds the arguments from the step's own `in` list over the `attempt.items` the
`land` replay hands the step, and `landing.main` runs them against the fake forge (`ForgeWorld.answer_in_process`) over a
`LedgerMaker` delivery whose attempt took the steps replayed, under a temporary `HOME`. The `land` replay of `attempt`
then `release` ends at the stop the verdict names, with its need. The module's coverage judges the `land` steps
`attempt` and `release` (`JUDGED`) from those replays.

Where the branch of each command decides the route:
- run here: `landing checks` over a rollup holding a check with no name (`error`, the gate's own step arguments),
  `landing lock` (`no-pull` for a head that moved, `held`), `landing pr-head` (`head-moved`, `pushed`), `landing held`
  (`held`), `landing merged` (`open` before the merge, `merged` after it) and `landing release` for every verdict the
  four stops end on (`head-moved`, `checks-fix`, `land`, `unreleased` with the lock the forge refuses to free left in
  place); `pr-merge` runs as the step names it, over a fake forge whose pull request reads merged only after the merge
  call;
- named at step level in `tests/test_landing_on_dotnet.py` and `tests/test_land_attempt_lock_steps_on_dotnet.py`: `checks` (green, red,
  pending, moved), `red` (`fix`), `free` (`released`), `fixed`, the other verdicts of `lock` and `merged`, the lock
  another pull request holds (`contended`, the `lock-budget` waits `again` until `spent`, the `land-contended` stop
  with that lock left in place) and the release over a lock a landing held;
- the agent steps (`ci-fix`'s `no-reply`), the decide steps and `fresh` (a worktree read) are the core's or another
  command's: each is an outcome the replay is given, and the route from it is the shipped procedure's.

The whole stubbed delivery of `tests/test_engine_stubbed_landing_on_dotnet.py` keeps the route the engine's shell takes between
the steps (result storage, the `wait` rule, launch counting)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_commands, engine_core, landing
from agent_tools.delivery.engine_core import Done, RunCommand, Stop
from agent_tools.system import forge_api
from tests.engine_look_support import HOLDER, edges_of, events_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_landing_on_dotnet import CHECKS_VIEW, ISSUE, LOCK_REF, OTHER, PULL_VIEW, SHA, SLUG, lock_main, register_lock

TIER = "fast"  # the shipped procedures are replayed in this process, over the fake forge; no repository, no child

JUDGED = ("attempt", "release")
STEPS = StepCoverage(PROCEDURES, ("land",), only=JUDGED)

PR = 7
UNNAMED = [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}]
WORKTREE = {"worktree_path": "/w", "branch": "b", "integration_branch": "main", "title": "t", "body": "b", "head": SHA}
# a run's steps from the first renewal to the checks of its published head
PUBLISHED = [("renew", "renewed"), ("prepare", "ready", WORKTREE), ("settled", "unmerged"),
             ("expect", "clean", {"head": SHA}), ("push", "ok"), ("pushed", "pushed"),
             ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"), ("opened", "open", {"pr": PR}),
             ("undraft", "already"), ("probe", "clean")]
HELD = ("lock", "held", {"verdict": "held", "lock": {"lock_sha": SHA}})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], LandStopTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], LandStopTest)


def shipped(procedure: str) -> dict:
    return json.loads((PROCEDURES / f"{procedure}.json").read_text("utf-8"))


ATTEMPT, LAND = shipped("land-attempt"), shipped("land")


def ended(end: str) -> dict:
    """What the `attempt` call step reports for one attempt that ended `end`."""
    return {"items": [{"end": end, "item": None, "run": "a"}]}


class LandStopTest(LedgerMaker, unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": tmp}))
        os.environ.pop("LANDING_BOUND_SECONDS", None)  # restored with the patched environment
        self.use_home(Path(tmp))
        self.root, _, _, _, self.attempt_run = self.delivery()
        self.holder = f"host-a/{self.root.name}"
        self.forge = ForgeWorld(self)
        self.forge.answer_in_process(forge_api)
        self.enterContext(mock.patch.object(landing, "_resolve",
                                            return_value={"bindings": {"vcs": {"merge": {}}}}))
        self.enterContext(mock.patch.object(landing, "placement", return_value={"integration_branch": "main"}))
        self.visits: dict[str, int] = {}

    def command(self, document: dict, step: str, **values) -> tuple[int, dict]:
        """`landing` as the shipped `step` of `document` names it, over the fake forge."""
        return lock_main(self, *step_argv(document, step, {
            "run.repo_root": "/r", "run.issue": ISSUE, "run.repo": SLUG, "run.holder": self.holder,
            "prepare.integration_branch": "main", "opened.pr": PR, "expect.head": SHA,
            "attempt.items": "[]", **values}))

    def record(self, *steps: tuple) -> None:
        """The visits of `steps` in the attempt run's ledger, as the engine would have written them."""
        for step, outcome, *result in steps:
            self.visits[step] = self.visits.get(step, 0) + 1
            self.visit(self.attempt_run, step, self.visits[step], outcome, result[0] if result else {})

    def attempt(self, *steps: tuple) -> engine_core.Replay:
        """The shipped `land-attempt` replayed over `steps`; the ledger's attempt run takes the same visits."""
        self.record(*steps)
        return engine_core.replay(ATTEMPT, HOLDER, events_of(steps))

    def handed(self, step: str, *steps: tuple) -> None:
        """The core hands `step` after `steps`: the command run next is the one the shipped procedure names."""
        action = engine_core.replay(ATTEMPT, HOLDER, events_of(steps)).action
        self.assertEqual((type(action), action.step), (RunCommand, step))

    def land(self, *steps: tuple) -> engine_core.Replay:
        """The shipped `land` procedure replayed over `steps`, and the `land` steps it reached recorded."""
        result = engine_core.replay(LAND, HOLDER, events_of(steps))
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: STEPS.record({("land", step) for step in reached}))
        return result

    def stop(self, end: str, *middle: tuple) -> engine_core.Replay:
        """The `land` replay of an attempt that ended `end`, then `middle`, then `release` run as the step names it:
        the replay with the verdict `landing release` answered."""
        handed = self.land(("attempt", end, ended(end)), *middle)
        self.assertEqual((handed.action.step, type(handed.action)), ("release", RunCommand))
        status, answer = self.command(LAND, "release", **{"attempt.items": dict(handed.action.args)["attempt.items"]})
        self.assertEqual(status, 0, answer)
        self.verdict = answer["verdict"]
        return self.land(("attempt", end, ended(end)), *middle, ("release", answer["verdict"], answer))

    def unreached(self, result: engine_core.Replay, *steps: str) -> None:
        self.assertFalse(set(steps) & {step for step, _ in edges_of(result)}, edges_of(result))

    def merges(self) -> list[list[str]]:
        """The `gh pr merge` calls the fake forge has answered."""
        return [argv for argv in self.forge.argvs("gh") if argv[:2] == ["pr", "merge"]]

    def test_a_head_that_moves_after_the_check_poll_stops_head_moved_and_merges_nothing(self):
        register_lock(self.forge, None, {OTHER: PR})  # the pull request now heads at OTHER: no open pull at SHA
        self.forge.respond_json("gh", ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid"],
                                {"headRefOid": OTHER})
        self.handed("lock", *PUBLISHED, ("gate", "green"), ("main", "green"))
        status, locked = self.command(ATTEMPT, "lock")
        self.assertEqual((status, locked["verdict"]), (0, "no-pull"), locked)
        self.handed("head", *PUBLISHED, ("gate", "green"), ("main", "green"), ("lock", locked["verdict"], locked))
        status, moved = self.command(ATTEMPT, "head")  # the lock answered no-pull, then the head is read again
        self.assertEqual((status, moved["verdict"], moved["remote"]), (0, "head-moved", OTHER), moved)

        attempt = self.attempt(*PUBLISHED, ("gate", "green"), ("main", "green"), ("lock", locked["verdict"], locked),
                               ("head", moved["verdict"], moved))

        self.assertEqual(attempt.action, Stop("head-moved", "owner-decision", "renew"))
        self.assertEqual(edges_of(attempt)[-3:], [("main", "green"), ("lock", "no-pull"), ("head", "head-moved")])
        self.unreached(attempt, "recheck", "merge-pr")

        result = self.stop("head-moved")

        self.assertEqual(self.verdict, "head-moved")
        self.assertEqual(result.action, Stop("head-moved", "owner-decision", "attempt"))
        self.assertEqual(edges_of(result), [("attempt", "head-moved"), ("release", "head-moved")])
        self.assertEqual(self.forge.refs(), {})
        self.assertEqual(self.merges(), [])  # the pull request stays open: nothing was merged

    def test_a_red_required_check_with_no_fix_answer_stops_checks_fix_with_the_lock_free(self):
        register_lock(self.forge, None, {SHA: PR, OTHER: 8})

        failing = {"failing": ["Fixture Checks"]}

        attempt = self.attempt(*PUBLISHED, ("gate", "red", {"verdict": "red", **failing}),
                               ("red", "fix", {"verdict": "fix", **failing}), ("unrelated", "related"),
                               ("fix-unlock", "released"),
                               ("ci-fix", "no-reply"))

        self.assertEqual(attempt.action, Stop("checks-fix", "owner-decision", "renew"))
        self.assertEqual(edges_of(attempt)[-5:], [("gate", "red"), ("red", "fix"), ("unrelated", "related"),
                                                  ("fix-unlock", "released"), ("ci-fix", "no-reply")])
        self.unreached(attempt, "recheck", "merge-pr")

        result = self.stop("checks-fix")

        self.assertEqual(self.verdict, "checks-fix")
        self.assertEqual(result.action, Stop("checks-fix", "owner-decision", "attempt"))
        self.assertEqual(edges_of(result), [("attempt", "checks-fix"), ("release", "checks-fix")])
        self.assertEqual(self.forge.refs(), {})
        self.assertEqual(self.merges(), [])

    def merge_pull(self) -> subprocess.CompletedProcess:
        """The `pr-merge` step as the shipped procedure names it, run over the fake forge, and the pull request's state
        after it: the fake answers `MERGED` once a `gh pr merge` of the pull request at its head has been called."""
        spec = {step["id"]: step for step in ATTEMPT["steps"]}["merge-pr"]
        values = {"opened.pr": PR, "run.repo": SLUG, "expect.head": SHA}
        argv = [word.format(*(engine_commands.argument(values[path]) for path in spec["in"]))
                for word in engine_commands.LIFECYCLE_ARGV[spec["command"]]]
        self.forge.respond("gh", argv[1:])
        done = self.forge.answer(argv, env=self.forge.env())  # no token reaches the child, as in the engine
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(argv[1:], self.forge.argvs("gh"))
        self.forge.respond_json("gh", PULL_VIEW, {"state": "MERGED", "headRefOid": SHA,
                                                  "mergeCommit": {"oid": OTHER}})
        return done

    def test_a_failed_release_stops_unreleased_lock(self):
        register_lock(self.forge, None, {SHA: PR, OTHER: 8}, refuse_to=["0" * 40])  # the forge refuses to free it
        self.forge.respond_json("gh", ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid"],
                                {"headRefOid": SHA})
        self.forge.respond_json("gh", PULL_VIEW, {"state": "OPEN", "headRefOid": SHA, "mergeCommit": None})
        steps = [*PUBLISHED, ("gate", "green"), ("main", "green")]
        # the commands the landing's steps name run in order, each over the steps before it; `fresh`, which reads a
        # worktree, is the one the replay supplies, and `merge-pr` runs the merge, the one that changes the pull request
        for step, outcome in (("lock", "held"), ("fresh", "clean"), ("head", "pushed"), ("recheck", "held"),
                              ("merge-pr", "ok"), ("merged", "merged")):
            if step == "fresh":
                steps.append((step, outcome))
                continue
            if step == "merge-pr":
                self.handed(step, *steps)
                status, still = self.command(ATTEMPT, "merged")  # the pull request is open until the merge runs
                self.assertEqual((status, still["verdict"]), (0, "open"), still)
                self.merge_pull()
                steps.append((step, outcome))
                continue
            self.handed(step, *steps)
            status, answer = self.command(ATTEMPT, step)
            self.assertEqual((status, answer["verdict"]), (0, outcome), answer)
            steps.append((step, outcome, answer))
        self.assertEqual(self.forge.refs(), {LOCK_REF: SHA})  # the lock `lock` took
        self.assertEqual(len(self.merges()), 1)  # the one merge the `merge-pr` step ran
        attempt = self.attempt(*steps)

        self.assertEqual(attempt.action, Done())
        self.assertIn(("merge-pr", "ok"), edges_of(attempt))
        self.assertEqual(steps[-1][:2], ("merged", "merged"))  # the pull request read merged only after the merge ran

        result = self.stop("done", ("waited", "none"))

        self.assertEqual(self.verdict, "unreleased")
        self.assertEqual(result.action, Stop("unreleased-lock", "owner-decision", "attempt"))
        self.assertEqual(edges_of(result), [("attempt", "done"), ("waited", "none"), ("release", "unreleased")])
        self.assertEqual(self.forge.refs(), {LOCK_REF: SHA})

    def test_an_unreadable_rollup_stops_land_with_the_lock_released(self):
        register_lock(self.forge, None, {SHA: PR, OTHER: 8})
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": UNNAMED})
        status, unread = self.command(ATTEMPT, "gate")
        self.assertEqual((status, unread["verdict"], unread["error"]), (1, "error", "payload_invalid"), unread)

        attempt = self.attempt(*PUBLISHED, ("gate", unread["verdict"], unread))

        self.assertEqual(attempt.action, Stop("land", "owner-decision", "renew"))
        self.assertEqual(edges_of(attempt)[-2:], [("probe", "clean"), ("gate", "error")])
        self.unreached(attempt, "lock", "recheck", "merge-pr")

        result = self.stop("land")

        self.assertEqual(self.verdict, "land")
        self.assertEqual(result.action, Stop("land", "owner-decision", "attempt"))
        self.assertEqual(edges_of(result), [("attempt", "land"), ("release", "land")])
        self.assertEqual(self.forge.refs(), {})
        self.assertEqual(self.merges(), [])


if __name__ == "__main__":
    unittest.main()
