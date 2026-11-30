"""Branch tests of the `land-attempt` lock, merge-refusal and tally steps, each run in this process.

A step is the shipped procedure's own step (`python/agent_tools/delivery/procedures/land-attempt.json`, and the `land`
procedure's `waited` and `release`): `Walk.go` runs its `landing` command through `landing.COMMANDS` (`main`) against
the fake forge (`ForgeWorld.answer_in_process`), records the visit in a ledger made by `LedgerMaker` under a temporary
`HOME`, and answers the step's outcome and the step the procedure's `on` maps it to. A step that is not a lock or tally
step (`fresh`, `merge-pr`, `resync`) is `Walk.stub`bed with the outcome its test needs. `max_visits` is the engine's own
rule: entry `max_visits + 1` of a step takes `exhausted` with no command run. `forge_land_lock`'s `sleep`,
`monotonic` and `BOUND` are patched, so a wait of 3000 seconds takes none.

The whole stubbed deliveries of `tests/test_engine_land_lock.py` and `tests/test_engine_land_lock_wait.py` keep one run
of each kind of stop (a merge stop, a `land-contended` stop); these cases hold the branches the others took."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_land_lock
from agent_tools.delivery import land_tally, landing
from agent_tools.system import forge_api

from .engine_procedure_copies import PROCEDURES
from .forge_world import ForgeWorld
from .land_ledger_support import LedgerMaker
from .test_landing import (CHECKS_VIEW, ISSUE, LOCK_REF, OTHER, PULL_VIEW, SHA, SLUG, FakeClock,
                           register_lock)

TIER = "fast"  # the forge is the fake gh answered in this process; no repository is built and no child runs

HEAD_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid"]
STATE_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"]
GREEN = [{"__typename": "CheckRun", "name": "Fixture Checks", "status": "COMPLETED", "conclusion": "SUCCESS"}]
MERGED_VIEW = {"state": "MERGED", "headRefOid": SHA, "mergeCommit": {"oid": OTHER}}
OPEN_VIEW = {"state": "OPEN", "headRefOid": SHA, "mergeCommit": None}
UNIT = "land-attempt"


def steps(procedure: str) -> dict[str, dict]:
    return {step["id"]: step for step in json.loads((PROCEDURES / f"{procedure}.json").read_text("utf-8"))["steps"]}


class Walk(LedgerMaker, unittest.TestCase):
    """The shared world: an attempt run in a ledger, the fake forge with the land lock free and two open pull requests,
    the project reads the landing commands make, and the clock of the lock wait."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": tmp}))
        os.environ.pop("LANDING_BOUND_SECONDS", None)  # restored with the patched environment
        self.use_home(Path(tmp))
        root, _, _, _, self.attempt = self.delivery()
        self.holder = f"host-a/{root.name}"
        self.forge = ForgeWorld(self)
        self.forge.answer_in_process(forge_api)
        register_lock(self.forge, None, {SHA: 7, OTHER: 8})
        self.forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls/8"], {"state": "open"})
        self.beats = iter(range(1, 10_000))
        self.clock = FakeClock(lambda elapsed: self.forge.set_ref(forge_land_lock.beat_ref("main"),
                                                                  f"{next(self.beats):040x}"))
        for name, value in (("BOUND", 3000), ("FAST_POLL", forge_land_lock.POLL), ("monotonic", self.clock.monotonic),
                            ("sleep", self.clock.sleep)):
            self.enterContext(mock.patch.object(forge_land_lock, name, value))
        # The project contract is read where `checks` names its declared checks and `release` its integration branch.
        self.enterContext(mock.patch.object(landing, "_resolve",
                                            return_value={"bindings": {"vcs": {"merge": {}}}}))
        self.enterContext(mock.patch.object(landing, "placement", return_value={"integration_branch": "main"}))
        self.visits: Counter = Counter()
        self.taken: list[tuple[str, str]] = []

    def argv(self, subcommand: str, **extra: str) -> list[str]:
        lock = ["--repo", SLUG, "--integration-branch", "main", "--head", SHA]
        argv = {"lock": lock, "held": [*lock, "--holder", self.holder, "--issue", str(ISSUE), "--pr", "7"],
                "checks": ["--repo-root", "unused", "--repo", SLUG, "--pr", "7", "--head", extra.get("head", SHA)],
                "merged": ["--repo", SLUG, "--pr", "7", "--head", SHA],
                "merge-state": ["--repo", SLUG, "--pr", "7"],
                "pr-head": ["--repo", SLUG, "--pr", "7", "--head", SHA],
                "lock-budget": ["--holder", self.holder], "forced-wait": ["--holder", self.holder],
                "release": ["--repo-root", "unused", "--issue", str(ISSUE), "--repo", SLUG,
                            "--holder", self.holder, "--items", extra.get("items", "[]")]}
        return [subcommand, *argv[subcommand]]

    def run_command(self, subcommand: str, **extra: str) -> dict:
        out = StringIO()
        with redirect_stdout(out):
            status = landing.main(self.argv(subcommand, **extra))
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1, out.getvalue())
        answer = json.loads(lines[0])
        self.assertEqual(status, 0, answer)
        return answer

    def go(self, step: str, procedure: str = UNIT, **extra: str) -> tuple[str, str]:
        """Run `step`: its (outcome, the step `on` maps it to). A step past its `max_visits` is `exhausted`."""
        spec = steps(procedure)[step]
        key = (procedure, step)
        self.visits[key] += 1
        if self.visits[key] > spec.get("max_visits", 1):
            outcome, result = "exhausted", {}
        else:
            result = self.run_command(spec["subcommand"], **extra)
            outcome = result["verdict"]
        return self.record(spec, procedure, step, outcome, result)

    def stub(self, step: str, outcome: str, procedure: str = UNIT, result: dict | None = None) -> tuple[str, str]:
        """Visit a step this module does not run, with the outcome its test needs."""
        key = (procedure, step)
        self.visits[key] += 1
        spec = steps(procedure)[step]
        if self.visits[key] > spec.get("max_visits", 1):
            outcome, result = "exhausted", {}
        return self.record(spec, procedure, step, outcome, result or {"verdict": outcome})

    def record(self, spec: dict, procedure: str, step: str, outcome: str, result: dict) -> tuple[str, str]:
        if outcome != "exhausted" and procedure == UNIT:
            self.visit(self.attempt, step, self.visits[(procedure, step)], outcome, result)
        if procedure == UNIT:
            self.taken.append((step, outcome))
        return outcome, spec["on"][outcome]

    def release(self, end: str) -> tuple[str, str]:
        """The `land` procedure's `release` step for an attempt that stopped at `end`, then the step it maps to."""
        items = json.dumps([{"end": end, "item": None, "run": self.attempt.name}])
        return self.go("release", "land", items=items)

    def count(self, edge: tuple[str, str]) -> int:
        return self.taken.count(edge)

    def lock_held_at_head(self) -> None:
        """The `lock` step takes the free land lock at the head and the `fresh` and `head` steps pass."""
        self.assertEqual(self.go("lock"), ("held", "fresh"))
        self.assertEqual(self.stub("fresh", "clean"), ("clean", "head"))
        self.forge.respond_json("gh", HEAD_VIEW, {"headRefOid": SHA})
        self.assertEqual(self.go("head"), ("pushed", "recheck"))
        self.assertEqual(self.forge.refs()[LOCK_REF], SHA)

    def wait_out(self) -> list[str]:
        """The `lock-wait` step's answers, each `again` followed by the `lock` step, until the budget is spent."""
        answers = []
        while True:
            outcome, target = self.go("lock-wait")
            answers.append(outcome)
            if outcome != "again":
                return answers
            self.assertEqual(target, "lock")
            self.assertEqual(self.go("lock"), ("contended", "lock-wait"))

    def merge_lands(self) -> None:
        """The merge lands: `merge-pr` merges, and the forge reads the pull request merged and closed."""
        self.assertEqual(self.stub("merge-pr", "ok"), ("ok", "merged"))
        self.forge.respond_json("gh", PULL_VIEW, MERGED_VIEW)
        repo = {"full_name": SLUG}
        self.forge.respond_json("gh", ["api", f"repos/{SLUG}/commits/{SHA}/pulls?per_page=100"], [
            {"number": 7, "state": "closed", "merged_at": "2026-11-06T10:00:00Z", "base": {"ref": "main", "repo": repo},
             "head": {"ref": "issue-7-add-a-greeting", "sha": SHA, "repo": repo}}])

    def finish(self) -> None:
        """The merge lands, `merged` reads it, no wait was forced and `release` frees the lock of the merged head."""
        self.merge_lands()
        self.assertEqual(self.go("merged"), ("merged", "done"))
        self.assertEqual(self.go("waited", "land"), ("none", "release"))
        self.assertEqual(self.release("done"), ("done", "done"))
        self.assertEqual(self.forge.refs(), {})

    def merging(self) -> None:
        """Past the lock: `merge-pr` fails and the pull request reads open, so `merge-state` is read next."""
        self.assertEqual(self.stub("merge-pr", "failed"), ("failed", "merged"))
        self.forge.respond_json("gh", PULL_VIEW, OPEN_VIEW)
        self.assertEqual(self.go("merged"), ("open", "merge-state"))


class MergeRefusalStepsTest(Walk):
    def test_three_merge_refusals_for_being_behind_stop_merge_and_free_the_lock(self):
        self.lock_held_at_head()
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BEHIND"})
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))

        for resynced in (("done", "merge-of"), ("done", "merge-of"), ("exhausted", "merge")):
            self.merging()  # `resync` allows two entries: the third behind is past them
            self.assertEqual(self.go("merge-state"), ("behind", "resync"))
            self.assertEqual(self.stub("resync", "done"), resynced)

        self.assertEqual(self.count(("merge-state", "behind")), 3)
        self.assertEqual(self.release("merge"), ("merge", "merge"))
        self.assertEqual(self.forge.refs(), {})

    def test_a_merge_refused_for_being_behind_is_resynced_and_merged_after_a_forced_wait(self):
        self.assertEqual(self.stub("expect", "clean", result={"verdict": "clean", "head": SHA}), ("clean", "push"))
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.merging()
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BEHIND"})
        self.assertEqual(self.go("merge-state"), ("behind", "resync"))
        self.assertEqual(self.stub("resync", "done"), ("done", "merge-of"))

        self.assertEqual(self.stub("expect", "clean", result={"verdict": "clean", "head": OTHER}), ("clean", "push"))
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": OTHER, "statusCheckRollup": GREEN})
        self.assertEqual(self.go("gate", head=OTHER), ("green", "lock"))
        self.merge_lands()
        self.assertEqual(self.go("merged"), ("merged", "done"))
        self.assertEqual(self.go("waited", "land"), ("forced", "release"))
        self.assertEqual([wait["rule"] for wait in land_tally.forced_waits(self.holder)], [land_tally.FORCED_RULE])
        self.assertEqual(self.release("done"), ("done", "done"))
        self.assertEqual(self.forge.refs(), {})

    def test_a_policy_refusal_is_polled_once_more_and_then_merges(self):
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.merging()
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BLOCKED"})
        self.assertEqual(self.go("merge-state"), ("blocked", "policy"))
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.assertEqual(self.go("policy"), ("green", "head"))

        self.assertEqual(self.go("head"), ("pushed", "recheck"))
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.finish()

    def test_a_second_policy_refusal_stops_merge_and_frees_the_lock(self):
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BLOCKED"})
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.merging()
        self.assertEqual(self.go("merge-state"), ("blocked", "policy"))
        self.assertEqual(self.go("policy"), ("green", "head"))
        self.assertEqual(self.go("head"), ("pushed", "recheck"))
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))

        self.merging()
        self.assertEqual(self.go("merge-state"), ("blocked", "policy"))
        self.assertEqual(self.go("policy"), ("exhausted", "merge"))  # `policy` allows one entry

        self.assertEqual(self.count(("policy", "green")), 1)
        self.assertEqual(self.count(("merge-state", "blocked")), 2)
        self.assertEqual(self.release("merge"), ("merge", "merge"))
        self.assertEqual(self.forge.refs(), {})


class LockWaitStepsTest(Walk):
    def test_a_lock_another_pull_request_holds_is_waited_for_within_the_budget_and_stops_land_contended(self):
        self.forge.set_ref(LOCK_REF, OTHER)
        self.assertEqual(self.go("lock"), ("contended", "lock-wait"))

        waits = self.wait_out()

        self.assertEqual(waits, ["again"] * 6 + ["spent"])
        self.assertEqual(self.taken[-1], ("lock-wait", "spent"))
        answers = land_tally.lock_answers(self.attempt)
        self.assertIs(land_tally.lock_budget(answers), False)
        self.assertIs(land_tally.lock_budget(answers[:-1] + [answers[-1][:-1]]), True)
        self.assertEqual(steps(UNIT)["lock-wait"]["on"]["spent"], "land-contended")
        self.assertEqual(self.release("land-contended"), ("land-contended", "land-contended"))
        self.assertEqual(self.forge.refs()[LOCK_REF], OTHER)

    def test_a_lock_lost_at_the_re_check_is_waited_for_again(self):
        self.lock_held_at_head()
        self.forge.set_ref(LOCK_REF, OTHER)

        self.assertEqual(self.go("recheck"), ("contended", "relock"))
        self.assertEqual(self.go("relock"), ("contended", "lock-wait"))
        waits = self.wait_out()

        self.assertEqual(waits[0], "again")
        self.assertEqual(waits[-1], "spent")
        self.assertEqual(self.release("land-contended"), ("land-contended", "land-contended"))
        self.assertEqual(self.forge.refs()[LOCK_REF], OTHER)

    def test_a_re_check_that_took_the_lock_again_polls_once_more_and_merges(self):
        self.lock_held_at_head()
        self.forge.set_ref(LOCK_REF, None)

        self.assertEqual(self.go("recheck"), ("retaken", "retake"))
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.assertEqual(self.go("retake"), ("green", "fresh"))
        self.assertEqual(self.stub("fresh", "clean"), ("clean", "head"))
        self.assertEqual(self.go("head"), ("pushed", "recheck"))
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.assertEqual(self.forge.refs()[LOCK_REF], SHA)
        self.finish()

    def test_a_second_retake_stops_land_contended_and_frees_the_lock(self):
        self.lock_held_at_head()
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.forge.set_ref(LOCK_REF, None)
        self.assertEqual(self.go("recheck"), ("retaken", "retake"))
        self.assertEqual(self.go("retake"), ("green", "fresh"))
        self.assertEqual(self.stub("fresh", "clean"), ("clean", "head"))
        self.assertEqual(self.go("head"), ("pushed", "recheck"))
        self.forge.set_ref(LOCK_REF, None)

        self.assertEqual(self.go("recheck"), ("retaken", "retake"))
        self.assertEqual(self.go("retake"), ("exhausted", "land-contended"))  # `retake` allows one entry

        self.assertEqual(self.count(("retake", "green")), 1)
        self.assertEqual(self.release("land-contended"), ("land-contended", "land-contended"))
        self.assertEqual(self.forge.refs(), {})


if __name__ == "__main__":
    unittest.main()
