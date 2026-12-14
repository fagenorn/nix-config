"""Branch tests of the `land-attempt` lock, merge-refusal and tally steps, each run in this process.

A step is the shipped procedure's own step (`python/agent_tools/delivery/procedures/land-attempt.json`, and the `land`
procedure's `waited` and `release`): `Walk.go` runs its `landing` command through `landing.COMMANDS` (`main`) against
the fake forge (`ForgeWorld.answer_in_process`), records the visit in a ledger made by `LedgerMaker` under a temporary
`HOME`, and answers the step's outcome and the step the procedure's `on` maps it to. A step that is not a lock or tally
step (`fresh`, `merge-pr`, `resync`) is `Walk.stub`bed with the outcome its test needs. `max_visits` is the engine's own
rule: entry `max_visits + 1` of a step takes `exhausted` with no command run. The land lock is scripted (`Walk.lock`
is the sha it names): each `forge-claim land` child prints the one JSON line the lock would, so what a step does with
the lock's answer is run, not the lock's own waits, refs or keeper (the .NET tool's: its ForgeLand tests).

The whole stubbed deliveries of `tests/test_engine_land_lock_on_dotnet.py` and `tests/test_engine_land_lock_wait_on_dotnet.py` keep one run
of each kind of stop (a merge stop, a `land-contended` stop); these cases hold the branches the others took."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, land_tally, landing
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.system import forge_api

from .engine_look_support import read_argv
from .engine_procedure_copies import PROCEDURES
from .forge_world import ForgeWorld
from .land_ledger_support import LedgerMaker
from .land_lock_child import ScriptedChild, install
from .test_landing import CHECKS_VIEW, ISSUE, OTHER, PULL_VIEW, SHA, SLUG, lock_main, register_lock

TIER = "fast"  # the forge is the fake gh answered in this process; no repository is built and the lock child is scripted

HEAD_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid"]
STATE_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"]
GREEN = [{"__typename": "CheckRun", "name": "Fixture Checks", "status": "COMPLETED", "conclusion": "SUCCESS"}]
MERGED_VIEW = {"state": "MERGED", "headRefOid": SHA, "mergeCommit": {"oid": OTHER}}
OPEN_VIEW = {"state": "OPEN", "headRefOid": SHA, "mergeCommit": None}
UNIT = "land-attempt"
SINCE = 1000  # the place in the lock's queue a scripted acquire answers (the first place, kept across a release)


def steps(procedure: str) -> dict[str, dict]:
    return {step["id"]: step for step in json.loads((PROCEDURES / f"{procedure}.json").read_text("utf-8"))["steps"]}


class Walk(LedgerMaker, unittest.TestCase):
    """The shared world: an attempt run in a ledger, the fake forge with two open pull requests, the project reads the
    landing commands make, and the scripted land lock, free at the start."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": tmp}))
        os.environ.pop("LANDING_BOUND_SECONDS", None)  # restored with the patched environment
        self.use_home(Path(tmp))
        self.root, _, _, self.land, self.attempt = self.delivery()
        self.head = SHA
        self.holder = f"host-a/{self.root.name}"
        self.forge = ForgeWorld(self)
        self.forge.answer_in_process(forge_api)
        register_lock(self.forge, None, {SHA: 7, OTHER: 8})
        self.forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls/8"], {"state": "open"})
        self.lock: str | None = None  # the sha the scripted land lock names; none is free
        self.child = ScriptedChild({"acquire": self.acquire, "status": self.status, "release": self.give,
                                    "forget": {"verdict": "forgotten"}})
        install(self, self.child)
        # The project contract is read where `checks` names its declared checks and `release` its integration branch.
        self.enterContext(mock.patch.object(landing, "_resolve",
                                            return_value={"bindings": {"vcs": {"merge": {}}}}))
        self.enterContext(mock.patch.object(landing, "placement", return_value={"integration_branch": "main"}))
        self.visits: Counter = Counter()
        self.taken: list[tuple[str, str]] = []

    @staticmethod
    def sha_of(argv: list[str]) -> str:
        return argv[argv.index("--sha") + 1]

    def acquire(self, argv: list[str]) -> dict:
        """Free: taken at the sha. At the sha: held. Another's: after a wait the budgeted `land-contended`, else `held_by`."""
        sha = self.sha_of(argv)
        if self.lock is None:
            self.lock = sha
            return {"verdict": "acquired", "lock_sha": sha, "pr": 7, "by": None, "since": SINCE}
        if self.lock == sha:
            return {"verdict": "already_held", "lock_sha": sha, "pr": 7, "by": None, "since": SINCE}
        if "--wait" in argv:
            return {"verdict": "land-contended", "lock_sha": self.lock, "pr": 8, "by": None, "since": SINCE,
                    "waited_s": 3000, "position": 1}
        return {"verdict": "held_by", "lock_sha": self.lock, "pr": 8, "by": None}

    def status(self, argv: list[str]) -> dict:
        if self.lock is None:
            return {"verdict": "free", "lock_sha": None, "pr": None, "by": None}
        return {"verdict": "held_by", "lock_sha": self.lock, "pr": 7, "by": None}

    def give(self, argv: list[str]) -> dict:
        if self.lock != self.sha_of(argv):
            return {"verdict": "not_held", "lock_sha": self.lock, "pr": None, "by": None}
        self.lock = None
        return {"verdict": "released", "lock_sha": None, "pr": None, "by": None}

    def releases(self) -> list[list[str]]:
        """The `land release` children asked for so far."""
        return [argv for argv in self.child.argvs if "release" in argv]

    def argv(self, spec: dict, **extra: str) -> list[str]:
        """The `landing` arguments of a step: the engine's own resolver turns each path of the step's `in` list into its
        `--flag value`, so a path the step drops (or adds) changes the arguments the command is run with."""
        values = {"run.repo": SLUG, "run.issue": ISSUE, "run.holder": self.holder, "run.repo_root": "unused",
                  "prepare.integration_branch": "main", "answer-placed.integration_branch": "main", "expect.head": self.head, "opened.pr": 7,
                  "attempt.items": json.loads(extra.get("items", "[]"))}
        table = CommandTable(PLATFORM_MODULES, {}, "unused")
        invocation = table.invocation(spec["command"], spec["subcommand"],
                                      [(path, values[path]) for path in spec["in"]])
        return read_argv(invocation, spec["command"])

    def run_command(self, spec: dict, **extra: str) -> dict:
        status, answer = lock_main(self, *self.argv(spec, **extra))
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
            result = self.run_command(spec, **extra)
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
        if outcome != "exhausted":  # a `land` step's result is stored in the `land` run, an attempt's in its own
            self.visit(self.attempt if procedure == UNIT else self.land, step, self.visits[(procedure, step)],
                       outcome, result)
        if procedure == UNIT:
            self.taken.append((step, outcome))
        if procedure == UNIT and step == "expect" and isinstance(result.get("head"), str):
            self.head = result["head"]  # the head the later steps are bound to (`expect.head`)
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
        self.forge.respond_json("gh", HEAD_VIEW, {"headRefOid": self.head})
        self.assertEqual(self.go("head"), ("pushed", "recheck"))
        self.assertEqual(self.lock, self.head)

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
        """The merge lands: `merge-pr` merges, and the forge reads the pull request merged and closed at the head."""
        self.assertEqual(self.stub("merge-pr", "ok"), ("ok", "merged"))
        self.forge.respond_json("gh", PULL_VIEW, {**MERGED_VIEW, "headRefOid": self.head})
        repo = {"full_name": SLUG}
        self.forge.respond_json("gh", ["api", f"repos/{SLUG}/commits/{self.head}/pulls?per_page=100"], [
            {"number": 7, "state": "closed", "merged_at": "2026-11-06T10:00:00Z", "base": {"ref": "main", "repo": repo},
             "head": {"ref": "issue-7-add-a-greeting", "sha": self.head, "repo": repo}}])

    def resynced_to(self, head: str) -> None:
        """The resync pushed `head`: the forge reads pull request 7 open at it, for the old head (now an ancestor of it)
        as for the new."""
        repo = {"full_name": SLUG}
        pull = {"number": 7, "state": "open", "merged_at": None, "base": {"ref": "main", "repo": repo},
                "head": {"ref": "issue-7-add-a-greeting", "sha": head, "repo": repo}}
        for sha in (self.head, head):
            self.forge.respond_json("gh", ["api", f"repos/{SLUG}/commits/{sha}/pulls?per_page=100"], [pull])
        # nothing is headed at the old head, so the listings that look for such a pull request are empty
        for listing in ("state=closed&base=main&sort=updated&direction=desc&per_page=100&page=1",
                        "state=all&head=example:main&sort=updated&direction=desc&per_page=100"):
            self.forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls?{listing}"], [])

    def finish(self) -> None:
        """The merge lands, `merged` reads it, no wait was forced and `release` frees the lock of the merged head."""
        self.merge_lands()
        self.assertEqual(self.go("merged"), ("merged", "done"))
        self.assertEqual(self.go("waited", "land"), ("none", "release"))
        self.assertEqual(self.release("done"), ("done", "done"))
        self.assertIsNone(self.lock)

    def merging(self) -> None:
        """Past the lock: `merge-pr` fails and the pull request reads open, so `merge-state` is read next."""
        self.assertEqual(self.stub("merge-pr", "failed"), ("failed", "merged"))
        self.forge.respond_json("gh", PULL_VIEW, OPEN_VIEW)
        self.assertEqual(self.go("merged"), ("open", "merge-state"))


class MergeRefusalStepsTest(Walk):
    def test_three_merge_refusals_for_being_behind_stop_merge_and_free_the_lock(self):
        self.stub("opened", "open", result={"verdict": "open", "pr": 7})
        self.lock_held_at_head()
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BEHIND"})
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))

        for resynced in (("done", "merge-of"), ("done", "merge-of"), ("exhausted", "merge")):
            self.merging()  # `resync` allows two entries: the third behind is past them
            self.assertEqual(self.go("merge-state"), ("behind", "resync-unlock"))
            self.assertEqual(self.go("resync-unlock"), ("released", "resync"))  # the sync is made with the lock free
            self.assertEqual(self.stub("resync", "done"), resynced)

        self.assertEqual(self.count(("merge-state", "behind")), 3)
        self.assertEqual(self.release("merge"), ("merge", "merge"))
        self.assertIsNone(self.lock)

    def test_a_merge_refused_for_being_behind_is_resynced_and_merged_after_a_forced_wait(self):
        self.assertEqual(self.stub("expect", "clean", result={"verdict": "clean", "head": SHA}), ("clean", "push"))
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.merging()
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BEHIND"})
        self.assertEqual(self.go("merge-state"), ("behind", "resync-unlock"))
        self.assertEqual(self.go("resync-unlock"), ("released", "resync"))
        self.assertEqual(self.stub("resync", "done"), ("done", "merge-of"))

        self.resynced_to(OTHER)
        self.assertEqual(self.stub("expect", "clean", result={"verdict": "clean", "head": OTHER}), ("clean", "push"))
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": OTHER, "statusCheckRollup": GREEN})
        self.assertEqual(self.go("gate"), ("green", "main"))
        self.assertEqual(self.stub("main", "green"), ("green", "lock"))
        self.lock_held_at_head()  # the lock, the fresh and head steps and the re-check run at the resynced head
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.merge_lands()
        self.assertEqual(self.go("merged"), ("merged", "done"))
        self.assertEqual(self.go("waited", "land"), ("forced", "release"))
        minutes = self.run_command(steps("land")["waited"])
        self.assertEqual((minutes["gate_minutes"], minutes["lock_minutes"]), (0.0, 0.0))
        self.assertEqual(engine_ledger.reports(self.root, lambda path: json.loads(path.read_text("utf-8"))), [
            f"Branch protection's up-to-date rule ({land_tally.FORCED_RULE}) made this landing wait 0.0 minutes for "
            "a second green check after main moved; a merge queue would replace that wait, a decision for the "
            "project lead and owner. This landing waited 0.0 minutes for checks and 0.0 minutes for the land lock."])
        self.assertEqual([wait["rule"] for wait in land_tally.forced_waits(self.holder)], [land_tally.FORCED_RULE])
        self.assertEqual(self.release("done"), ("done", "done"))
        self.assertIsNone(self.lock)

    def test_an_ordinary_landing_reports_its_gate_and_lock_minutes_to_the_engines_summary(self):
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.merge_lands()
        self.assertEqual(self.go("merged"), ("merged", "done"))

        self.assertEqual(self.go("waited", "land"), ("none", "release"))

        self.assertEqual(engine_ledger.reports(self.root, lambda path: json.loads(path.read_text("utf-8"))),
                         ["This landing waited 0.0 minutes for checks and 0.0 minutes for the land lock."])

    def test_a_policy_refusal_is_polled_once_more_and_then_merges(self):
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.merging()
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BLOCKED"})
        self.assertEqual(self.go("merge-state"), ("blocked", "policy-unlock"))
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.assertEqual(self.go("policy-unlock"), ("released", "policy"))
        self.assertIsNone(self.lock)  # the checks are polled with the lock free
        self.assertEqual(self.go("policy"), ("green", "main"))

        self.assertEqual(self.stub("main", "green"), ("green", "lock"))
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.finish()

    def test_a_second_policy_refusal_stops_merge_and_frees_the_lock(self):
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.forge.respond_json("gh", STATE_VIEW, {"mergeStateStatus": "BLOCKED"})
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.merging()
        self.assertEqual(self.go("merge-state"), ("blocked", "policy-unlock"))
        self.assertEqual(self.go("policy-unlock"), ("released", "policy"))
        self.assertEqual(self.go("policy"), ("green", "main"))
        self.assertEqual(self.stub("main", "green"), ("green", "lock"))
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))

        self.merging()
        self.assertEqual(self.go("merge-state"), ("blocked", "policy-unlock"))
        self.assertEqual(self.go("policy-unlock"), ("exhausted", "merge"))  # the policy poll allows one entry

        self.assertEqual(self.count(("policy", "green")), 1)
        self.assertEqual(self.count(("merge-state", "blocked")), 2)
        self.assertEqual(self.release("merge"), ("merge", "merge"))
        self.assertIsNone(self.lock)


class LockWaitStepsTest(Walk):
    def test_a_lock_another_pull_request_holds_is_waited_for_within_the_budget_and_stops_land_contended(self):
        self.lock = OTHER
        self.assertEqual(self.go("lock"), ("contended", "lock-wait"))

        waits = self.wait_out()

        self.assertEqual(waits, ["again"] * 6 + ["spent"])
        self.assertEqual(self.taken[-1], ("lock-wait", "spent"))
        answers = land_tally.lock_answers(self.attempt)
        self.assertIs(land_tally.lock_budget(answers), False)
        self.assertIs(land_tally.lock_budget(answers[:-1] + [answers[-1][:-1]]), True)
        self.assertEqual(steps(UNIT)["lock-wait"]["on"]["spent"], "land-contended")
        self.assertEqual(self.release("land-contended"), ("land-contended", "land-contended"))
        self.assertEqual(self.lock, OTHER)

    def test_a_lock_lost_at_the_re_check_is_waited_for_again(self):
        self.lock_held_at_head()
        self.lock = OTHER

        self.assertEqual(self.go("recheck"), ("contended", "relock"))
        self.assertEqual(self.go("relock"), ("contended", "lock-wait"))
        waits = self.wait_out()

        self.assertEqual(waits[0], "again")
        self.assertEqual(waits[-1], "spent")
        self.assertEqual(self.release("land-contended"), ("land-contended", "land-contended"))
        self.assertEqual(self.lock, OTHER)

    def test_a_re_check_that_took_the_lock_again_polls_once_more_and_merges(self):
        self.lock_held_at_head()
        self.lock = None

        self.assertEqual(self.go("recheck"), ("retaken", "retake-unlock"))
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.assertEqual(self.go("retake-unlock"), ("released", "retake"))
        self.assertIsNone(self.lock)  # the checks are polled with the lock free
        self.assertEqual(self.go("retake"), ("green", "main"))
        self.assertEqual(self.stub("main", "green"), ("green", "lock"))
        self.lock_held_at_head()
        self.assertEqual(self.go("recheck"), ("held", "merge-pr"))
        self.assertEqual(self.lock, SHA)
        self.finish()

    def test_a_second_retake_stops_land_contended_and_frees_the_lock(self):
        self.lock_held_at_head()
        self.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": GREEN})
        self.lock = None
        self.assertEqual(self.go("recheck"), ("retaken", "retake-unlock"))
        self.assertEqual(self.go("retake-unlock"), ("released", "retake"))
        self.assertEqual(self.go("retake"), ("green", "main"))
        self.assertEqual(self.stub("main", "green"), ("green", "lock"))
        self.assertEqual(self.go("lock"), ("held", "fresh"))
        self.assertEqual(self.stub("fresh", "clean"), ("clean", "head"))
        self.assertEqual(self.go("head"), ("pushed", "recheck"))
        self.lock = None

        self.assertEqual(self.go("recheck"), ("retaken", "retake-unlock"))
        self.assertEqual(self.go("retake-unlock"), ("exhausted", "land-contended"))  # the retake allows one entry

        self.assertEqual(self.count(("retake", "green")), 1)
        self.assertEqual(self.release("land-contended"), ("land-contended", "land-contended"))
        self.assertIsNone(self.lock)


class MainRedUnderTheLockStepsTest(Walk):
    """ADR-delivery-033: a landing reads `main` again once it holds the lock; a red one frees the lock, keeping the place,
    and waits as at the first reading."""

    def test_a_main_gone_red_while_the_landing_waited_for_the_lock_frees_it_and_waits_for_main_again(self):
        self.assertEqual(self.go("lock"), ("held", "fresh"))
        self.assertEqual(self.lock, self.head)

        self.assertEqual(self.stub("fresh", "red", result={"verdict": "red", "failing": ["Fixture Checks"],
                                                           "commit": OTHER}), ("red", "main-unlock"))
        self.assertEqual(self.go("main-unlock"), ("released", "main-wait"))

        self.assertIsNone(self.lock)
        self.assertEqual(steps(UNIT)["main-wait"]["on"]["again"], "main")
        self.assertEqual(steps(UNIT)["main"]["on"]["green"], "lock")
        self.assertEqual(self.release("main-red"), ("main-red", "main-red"))
        self.assertIsNone(self.lock)

    def test_only_an_unlock_leads_to_the_polls_of_the_checks_a_landing_makes_while_it_holds_the_lock(self):
        """`retake` and `policy` poll the pull request's checks for minutes: each is entered from an unlock, never under
        the lock `recheck` and `merge-state` were read under."""
        table = steps(UNIT)
        for waiting, unlock in (("retake", "retake-unlock"), ("policy", "policy-unlock")):
            with self.subTest(waiting):
                before = {step["id"] for step in table.values() if waiting in step["on"].values()}
                self.assertEqual(before, {unlock})
                self.assertEqual(table[unlock]["subcommand"], "unlock")
                self.assertEqual(table[waiting]["on"]["green"], "main")  # and the lock is taken again after the green


class SyncUnlockStepsTest(Walk):
    """ADR-claims-013, ADR-delivery-033: every unlock before a sync or a fix keeps the delivery's place in the land
    lock's queue, and the lock it takes again is first in line. The child is told to keep the place (`--keep-place
    --since <its first since> --from-step`); its registrations and keeper are the .NET tool's."""

    def kept(self) -> list[tuple[bool, bool, str | None]]:
        """For each `land release` child: whether it keeps the place, follows the step's session, and its `--since`."""
        return [("--keep-place" in argv, "--from-step" in argv,
                 argv[argv.index("--since") + 1] if "--since" in argv else None) for argv in self.releases()]

    def test_a_landing_conflicted_at_the_lock_frees_it_with_its_place_kept_and_takes_it_again_first(self):
        self.assertEqual(self.go("lock"), ("held", "fresh"))
        since = land_tally.first_since(self.holder)
        self.assertIsInstance(since, int)
        self.assertEqual(self.stub("fresh", "conflicted"), ("conflicted", "sync-unlock"))

        self.assertEqual(self.go("sync-unlock"), ("released", "lock-sync"))

        self.assertIsNone(self.lock)
        # the child's parent is this short-lived step, so the keeper is told to follow the session above it
        self.assertEqual(self.kept(), [(True, True, str(since))])
        self.assertEqual(self.go("lock"), ("held", "fresh"))  # after the sync and the unlocked gate
        self.assertEqual(land_tally.first_since(self.holder), since)  # the ledger's first place is the one kept
        self.assertEqual(land_tally.stored(self.attempt, "lock", 2)["lock"]["since"], since)

    def test_each_unlock_before_a_sync_or_a_fix_keeps_the_place_and_the_final_release_deletes_what_is_left(self):
        self.stub("opened", "open", result={"verdict": "open", "pr": 7})
        since = None
        for step, after in (("sync-unlock", "lock-sync"), ("resync-unlock", "resync"), ("resolve-unlock", "resolve"),
                            ("fix-unlock", "ci-fix")):
            with self.subTest(step):
                self.assertEqual(self.go("lock")[0], "held")
                since = since or str(land_tally.first_since(self.holder))
                self.assertEqual(self.go(step), ("released", after))
        self.assertEqual(self.kept(), [(True, True, since)] * 4)  # each unlock keeps the place anew
        self.assertEqual(self.release("sync"), ("sync", "sync"))
        self.assertEqual(len(self.kept()), 4)  # the last unlock freed the lock: the final release has none to free
        forgets = [argv for argv in self.child.argvs if "forget" in argv]  # and ends the registration of pull request 7
        self.assertEqual([argv[argv.index("--pr") + 1] for argv in forgets], ["7"])
        self.assertEqual(self.child.argvs[-1], forgets[0])
        self.assertIsNone(self.lock)

    def test_the_unlock_steps_are_reached_from_every_sync_and_fix_route(self):
        attempt = steps(UNIT)
        for step, outcome, target in (("fresh", "forced", "sync-unlock"),
                                      ("fresh", "conflicted", "sync-unlock"), ("red", "sync", "sync-unlock"),
                                      ("red", "fix", "unrelated"), ("unrelated", "related", "fix-unlock"),
                                      ("unrelated", "rerun-done", "rerun-unlock"), ("rerun-unlock", "released", "gate"), ("merge-state", "behind", "resync-unlock"),
                                      ("lock-sync", "conflicted", "resolve-unlock"),
                                      ("resync", "conflicted", "resolve-unlock"),
                                      ("sync-unlock", "released", "lock-sync"),
                                      ("resync-unlock", "released", "resync")):
            with self.subTest(step=step, outcome=outcome):
                self.assertEqual(attempt[step]["on"][outcome], target)
        # a behind branch with no conflict merges at its checked head
        self.assertNotIn("behind", attempt["fresh"]["on"])
        for step in ("sync-unlock", "resync-unlock", "resolve-unlock", "fix-unlock", "rerun-unlock"):
            self.assertEqual(attempt[step]["subcommand"], "unlock")
            self.assertEqual(attempt[step]["on"]["unreleased"], "unreleased-lock")
        self.assertEqual(attempt["gate"]["on"]["green"], "main")  # the checks after a sync are awaited with the lock free
        self.assertEqual(attempt["main"]["on"]["green"], "lock")


class MainStepsTest(Walk):
    """ADR-delivery-033 (issue 1999): a red `main` holds a landing at `main` and `main-wait`, with no lock taken, within the
    attempt's `main-wait` budget; a head that is the fix goes to the lock. The `main` reading itself is the unit cases of
    `tests/test_landing_main.py`: here its answers are stubbed and the budget step is run."""

    RED = {"verdict": "red", "failing": ["Fixture Checks"], "commit": OTHER}

    def setUp(self):
        super().setUp()
        self.sleeps: list[float] = []
        self.enterContext(mock.patch.object(landing, "sleep", self.sleeps.append))

    def test_a_red_main_that_outlasts_the_main_wait_budget_stops_main_red_with_no_lock_taken(self):
        self.assertEqual(self.stub("gate", "green"), ("green", "main"))
        answers = []
        while True:
            self.assertEqual(self.stub("main", "red", result=self.RED), ("red", "main-wait"))
            outcome, target = self.go("main-wait")
            answers.append(outcome)
            if outcome != "again":
                break
            self.assertEqual(target, "main")

        self.assertEqual(answers, ["again"] * land_tally.MAIN_WAITS + ["spent"])
        self.assertEqual(target, "main-red")
        self.assertEqual(self.sleeps, [landing.MAIN_POLL_SECONDS] * land_tally.MAIN_WAITS)
        self.assertEqual(land_tally.main_waits(self.attempt), land_tally.MAIN_WAITS)
        self.assertNotIn("lock", [step for step, _ in self.taken])
        self.assertEqual(self.release("main-red"), ("main-red", "main-red"))
        self.assertIsNone(self.lock)
        self.assertIn("main-red", steps(UNIT)["main-wait"]["on"].values())
        self.assertEqual(steps("land")["attempt"]["on"]["main-red"], "release")
        self.assertEqual(steps("land")["release"]["on"]["main-red"], "main-red")
        self.assertEqual(json.loads((PROCEDURES / "land.json").read_text("utf-8"))["stops"]["main-red"],
                         {"need": "retry", "reenter": "attempt"})
        self.assertEqual(json.loads((PROCEDURES / f"{UNIT}.json").read_text("utf-8"))["stops"]["main-red"],
                         {"need": "retry", "reenter": "renew"})

    def test_a_new_attempt_counts_the_main_wait_budget_from_zero(self):
        for _ in range(land_tally.MAIN_WAITS):
            self.assertEqual(self.go("main-wait"), ("again", "main"))
        self.assertEqual(self.go("main-wait"), ("spent", "main-red"))
        land = self.run_of("land", parent=self.root)  # a new attempt of the delivery: another land call
        self.call(self.root, land, 3)
        self.attempt = self.run_of("land-attempt", parent=land)
        self.call(land, self.attempt)
        self.visits.clear()

        self.assertEqual(self.go("main-wait"), ("again", "main"))

    def test_a_head_that_is_the_fix_of_a_red_main_and_a_green_main_go_to_the_lock(self):
        for verdict in ("green", "fixing"):
            with self.subTest(verdict):
                self.assertEqual(self.stub("main", verdict, result={**self.RED, "verdict": verdict}), (verdict, "lock"))
        self.assertEqual(self.go("lock"), ("held", "fresh"))

    def test_a_main_that_cannot_be_read_stops_the_landing_with_no_lock_taken(self):
        self.assertEqual(self.stub("main", "error"), ("error", "land"))
        self.assertNotIn("lock", [step for step, _ in self.taken])


if __name__ == "__main__":
    unittest.main()
