"""The `land-attempt` route of a red check that failed outside the change (issue 2166): the delivery reruns the failed runs
once and gates again, and sends every other red to the CI fix as before.

`engine_core.replay` walks the shipped `land-attempt` procedure; this module drives the walk to the end of the route in
process (`Replayed.drive`): the action the core takes next is answered with what the shipped step would answer. `unrelated`
is run through `landing.main` with the arguments of the shipped step's own `in` list, over a `LedgerMaker` ledger of the
steps walked so far and a stand-in forge that answers the Actions reads (the check runs, their jobs and the jobs' logs) and
records every call. `ci-rerun` is run through `engine_commands.run` with the lifecycle id `run-rerun` supplied by name
(`INJECTED`), so no `gh` process starts; the arguments the walk gave it are what the tests read. The other steps answer from
a script of the verdicts `tests/test_landing_on_dotnet.py` proves at step level. The module's coverage judges the three steps of the
route (`JUDGED`)."""

from __future__ import annotations

import json
import re
import sys
import unittest
from unittest import mock

from agent_tools.delivery import engine_commands, touched_tests
from agent_tools.delivery.engine_actions import RunCommand, StartSession
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable, Injection
from agent_tools.system import forge_api
from tests.engine_land_replay import H1, PR, RED, LandReplay, published
from tests.engine_look_support import HOLDER, edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("unrelated", "ci-rerun", "rerun-unlock")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)

MEMBERS = {201: "tests/test_a.py", 202: "tests/test_b.py"}  # the failed run of each workflow, and the member it failed
GREEN_GATE = {"verdict": "green", "head": H1}
RED_FIX = {"verdict": "fix", "failing": ["Fixture Checks"], "behind": False}
REFUSED = Injection(1, json.dumps({"verdict": "refused", "reason": "the guard refused"}).encode())


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class Forge:
    """The Actions reads of the pull request at its head; every call is recorded and none is a write."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    @staticmethod
    def run(run_id: int, workflow: int) -> dict:
        return {"id": run_id, "workflow_id": workflow, "run_attempt": 1, "conclusion": "failure",
                "event": "pull_request", "head_sha": H1, "created_at": f"2026-11-24T09:0{run_id % 10}:00Z",
                "pull_requests": [{"number": PR}]}

    def pages(self, path: str) -> list:
        self.calls.append(("api_pages", path))
        if re.search(r"/actions/runs\?", path):
            return [{"workflow_runs": [self.run(201, 1), self.run(202, 2)]}]
        found = re.search(r"/actions/runs/(\d+)/jobs", path)
        assert found, path
        job = int(found[1]) * 10
        return [{"jobs": [{"id": job, "name": "suite", "conclusion": "failure"},
                          {"id": job + 1, "name": "gate", "conclusion": "failure"}]}]  # the aggregate job names no member

    def run_gh(self, argv, allow=(), cancelled=None, cli="gh"):
        self.calls.append(("run_gh", tuple(argv)))
        found = re.search(r"/actions/jobs/(\d+)/logs$", argv[1]) if argv[0] == "api" and len(argv) == 2 else None
        assert found, argv
        job = int(found[1])
        if job % 10:
            return 0, "suite-timing: shard failed: 1 of 3 members failed\n"
        return 0, f"2026-11-24T09:00:00Z suite-runner: failed {MEMBERS[job // 10]}\n"


class Replayed(LandReplay):
    steps = STEPS

    def setUp(self) -> None:
        self.forge_reads = Forge()
        self.touched = ["README.md"]
        for target, replacement in ((forge_api, {"api_pages": self.forge_reads.pages,
                                                 "run_gh": self.forge_reads.run_gh}),
                                    (touched_tests, {"changed_paths": lambda root, base, **kw: self.touched})):
            for name, value in replacement.items():
                self.enterContext(mock.patch.object(target, name, value))
        self.table = CommandTable(PLATFORM_MODULES, {}, "/root")
        self.reran: list[tuple] = []

    def drive(self, script: dict, *, injection: Injection = Injection(0, b""), stop: str) -> tuple[list, object]:
        """Walk `land-attempt` from its first red read to the action that starts `stop`, and return the steps walked
        with the replay. `unrelated` and `ci-rerun` answer as the shipped steps do; each other step answers the next
        outcome of its `script` entry, `(outcome[, result])`."""
        steps = [*published(), ("probe", "clean"), RED, ("red", "fix", RED_FIX)]
        script = {name: list(answers) for name, answers in script.items()}
        for _ in range(60):
            result = self.attempt(*steps)
            action = result.action
            if getattr(action, "step", None) == stop:
                return steps, result
            self.assertIsInstance(action, (RunCommand, StartSession), (action, edges_of(result)))
            if action.step == "unrelated":
                answer = self.command("land-attempt", "unrelated", self.ledger(steps))
                steps.append(("unrelated", answer["verdict"], answer))
            elif action.step == "ci-rerun":
                with mock.patch.dict(engine_commands.INJECTED, {"run-rerun": injection}):
                    ran = engine_commands.run(self.table, action.command, action.subcommand, action.args, guard=None,
                                              on_start=lambda pid: None)
                self.reran.append(action.args)
                steps.append(("ci-rerun", ran.outcome, ran.result))
            else:
                self.assertTrue(script.get(action.step), f"no answer scripted for {action.step}: {edges_of(result)}")
                steps.append((action.step, *script[action.step].pop(0)))
        self.fail(f"the walk did not reach {stop}: {steps[-6:]}")

    def assert_read_only(self) -> None:
        for kind, call in self.forge_reads.calls:
            words = call.split("?")[0].split("/") if kind == "api_pages" else list(call)
            self.assertFalse({"-X", "--method", "-f", "-F", "--field", "rerun", "POST", "PATCH"} & set(words), call)


class UnrelatedRerunTest(Replayed):
    LANDING = {"rerun-unlock": [("released",)], "gate": [("green", GREEN_GATE)], "main": [("green",)],
               "lock": [("held", {"verdict": "held", "lock": {"lock_sha": H1}})], "fresh": [("clean",)],
               "head": [("pushed",)], "recheck": [("held",)]}
    FIXING = {"fix-unlock": [("released",)]}

    def test_red_check_failing_outside_the_change_is_rerun_once_and_lands(self):
        steps, result = self.drive(self.LANDING, stop="merge-pr")

        self.assert_in_order(edges_of(result), ("red", "fix"), ("unrelated", "rerun"), ("ci-rerun", "ok"),
                             ("unrelated", "rerun"), ("ci-rerun", "ok"), ("unrelated", "rerun-done"),
                             ("rerun-unlock", "released"), ("gate", "green"))
        self.assertEqual(self.reran, [(("unrelated.run", 201), ("run.repo", HOLDER["repo"])),
                                      (("unrelated.run", 202), ("run.repo", HOLDER["repo"]))])
        self.assertEqual(sum(1 for step, *_ in steps if step == "ci-rerun"), 2)
        self.assertNotIn("ci-fix", [step for step, _ in edges_of(result)])
        self.assertEqual(result.action.step, "merge-pr")
        self.assertTrue(self.forge_reads.calls)
        self.assert_read_only()

    def test_red_check_failing_in_a_touched_file_goes_to_the_ci_fix(self):
        self.touched = ["tests/test_b.py"]

        steps, result = self.drive(self.FIXING, stop="ci-fix")

        self.assert_in_order(edges_of(result), ("red", "fix"), ("unrelated", "related"), ("fix-unlock", "released"))
        self.assertEqual(self.reran, [])
        self.assertNotIn("ci-rerun", [step for step, *_ in steps])
        self.assertIsInstance(result.action, StartSession)

    def test_a_refused_rerun_goes_to_the_ci_fix(self):
        steps, result = self.drive(self.FIXING, injection=REFUSED, stop="ci-fix")

        self.assert_in_order(edges_of(result), ("red", "fix"), ("unrelated", "rerun"), ("ci-rerun", "refused"),
                             ("fix-unlock", "released"))
        self.assertEqual(len(self.reran), 1)
        self.assertIsInstance(result.action, StartSession)

    def test_a_rerun_that_overran_its_wall_bound_goes_to_the_ci_fix(self):
        steps, _ = self.drive(self.FIXING, stop="ci-rerun")

        result = self.attempt(*steps, ("ci-rerun", "out-of-bounds", {"bound": "wall-time"}), ("fix-unlock", "released"))

        self.assertEqual((result.action.step, type(result.action)), ("ci-fix", StartSession), edges_of(result))

    def test_a_second_red_after_the_rerun_goes_to_the_ci_fix(self):
        script = {**self.LANDING, "gate": [("red", {"verdict": "red", "failing": ["Fixture Checks"]})],
                  "red": [("fix", RED_FIX)], **self.FIXING}

        steps, result = self.drive(script, stop="ci-fix")

        self.assert_in_order(edges_of(result), ("unrelated", "rerun-done"), ("rerun-unlock", "released"),
                             ("gate", "red"), ("red", "fix"), ("unrelated", "spent"), ("fix-unlock", "released"))
        self.assertEqual(len(self.reran), 2)
        self.assertIsInstance(result.action, StartSession)


if __name__ == "__main__":
    unittest.main()
