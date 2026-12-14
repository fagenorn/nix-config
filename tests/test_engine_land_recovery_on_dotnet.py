"""Branch tests of the land procedures' recovery under the lock (the sync of a branch that is behind, and the third sync
that stops), each replayed in this process, plus the shape of `land.json` and `land-attempt.json` read as data.

`engine_core.replay` walks the shipped `land-attempt` and `land` procedures over prepared `entered` and `outcome` events
(`LandReplay` in `tests/engine_land_replay.py`): the action the core takes next, with the transitions it took, is what
each test reads. The module's coverage judges the `land-attempt` steps (`JUDGED`: the spine of an attempt) from those
transitions; the conflict, red-check, lock and sweep modules judge the rest. `landing release` runs here through
`landing.main` with the arguments the shipped `release` step's own `in` list names, over a `LedgerMaker` ledger of the
attempt's lock steps and the fake forge, so the lock the attempt held at its head is freed by the command itself
(`landing`'s other commands in `tests/test_landing.py` and `tests/test_landing_fresh.py`). The route the engine's shell
takes between the steps stays with the whole stubbed deliveries of `tests/test_engine_stubbed_landing_on_dotnet.py`."""

from __future__ import annotations

import json
import sys
import unittest
from unittest import mock

from agent_tools.delivery import land_tally, landing
from agent_tools.delivery.engine_core import Done, Stop
from tests.engine_land_replay import (H1, H2, H3, SYNCED, WORKTREE, LandReplay, lock_held, merged, published, read, republished)
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage, test_ids

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "refresh", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "lock-sync", "merge-of")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


STOPS = ["land", "claim-lost", "claim", "head-moved", "checks", "checks-fix", "checks-fix-review",
         "checks-pending", "sync", "sync-contention", "sync-review", "sync-fix", "land-contended", "merge",
         "unreleased-lock", "awaiting-look", "main-red"]

RETRY = ("claim", "land-contended", "sync-contention", "checks-pending", "main-red")
ENDED = ("claim-lost",)  # a lost claim ends the run and asks no one
NOT_ANSWERABLE = ("land", "head-moved", "merge", "unreleased-lock")


def need_of(stop: str) -> str:
    return "nothing" if stop in ENDED else "retry" if stop in RETRY else "owner-look" if stop == "awaiting-look" else "owner-decision"


PROMPTS = ("land-sync", "land-resolve", "land-sync-review", "land-sync-fix", "land-sync-rereview",
           "land-ci-fix", "land-ci-review", "land-stale", "look-fix", "look-review")


def procedure(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))


def steps_of(name: str) -> dict[str, dict]:
    return {step["id"]: step for step in procedure(name)["steps"]}


def ended(end: str) -> dict:
    """What a `call` step reports for one attempt that ended `end`."""
    return {"items": [{"end": end}]}


class Replayed(LandReplay):
    steps = STEPS


class SyncTest(Replayed):
    def cycle(self, held: str = H1) -> list[tuple]:
        """The lock taken at `held` on a branch that is behind, the sync under it and the pull request published again."""
        return [lock_held(held), ("fresh", "forced"), ("sync-unlock", "released"), ("lock-sync", "done"), SYNCED,
                *republished(H2), *read(H2)]

    def released(self, steps: list[tuple], end: str) -> dict:
        """`landing release` of the attempt that ran `steps`, over a forge whose lock is the head the attempt last
        published: the command frees it only when the ledger carries that lock."""
        holder = self.ledger(steps)
        forge = self.forge(H2)
        answer = self.command("land", "release", holder, **{"attempt.items": [
            {"end": end, "item": None, "run": self.current.name}]})
        self.assertEqual(forge.refs(), {})
        return answer

    def test_a_branch_behind_at_the_lock_is_synced_pushed_and_merged(self):
        steps = [*published(), *read(), *self.cycle(), *merged(H2)]

        result = self.attempt(*steps)

        self.assertEqual(result.action, Done())
        self.assert_in_order(edges_of(result), ("gate", "green"), ("lock", "held"), ("fresh", "forced"),
                             ("sync-unlock", "released"), ("lock-sync", "done"), ("merge-of", "clean"), ("gate", "green"),
                             ("merge-pr", "ok"))
        self.assertEqual(self.sessions(*steps), [("lock-sync", 1)])
        landed = self.landed(("attempt", "done", ended("done")), ("waited", "forced"), ("release", "done"))
        self.assertEqual(landed.action, Done())
        self.assertEqual(edges_of(landed)[-1], ("release", "done"))
        self.assertEqual(self.released(steps, "done")["verdict"], "done")

    def test_an_attempt_whose_prepare_reads_a_refused_merge_stops_sync_review_and_never_merges(self):
        result = self.attempt(("renew", "renewed"),
                              ("prepare", "unreviewed", {**WORKTREE, "head": H1, "verdict": "unreviewed",
                                                         "merge_commit": H3}))

        self.assertEqual(result.action, Stop("sync-review", "owner-decision", "renew"))
        self.assertEqual(edges_of(result)[-1], ("prepare", "unreviewed"))
        self.assertNotIn("merge-pr", {step for step, _ in edges_of(result)})

    def test_an_attempt_whose_expect_reads_a_refused_merge_stops_sync_review_before_any_push_or_merge(self):
        result = self.attempt(("renew", "renewed"), ("prepare", "ready", {**WORKTREE, "head": H1}),
                              ("settled", "unmerged"),
                              ("expect", "unreviewed", {"head": H1, "verdict": "unreviewed", "merge_commit": H3}))

        self.assertEqual(result.action, Stop("sync-review", "owner-decision", "renew"))
        self.assertEqual(edges_of(result)[-1], ("expect", "unreviewed"))
        self.assertFalse({"push", "merge-pr"} & {step for step, _ in edges_of(result)})

    def test_a_third_sync_at_the_lock_stops_sync_contention_with_the_lock_released(self):
        steps = [*published(), *read(), *self.cycle(H1), *self.cycle(H2), lock_held(H2), ("fresh", "forced"),
                 ("sync-unlock", "released")]

        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("sync-contention", "retry", "renew"))
        self.assertEqual(edges_of(result)[-3:], [("fresh", "forced"), ("sync-unlock", "released"), ("lock-sync", "exhausted")])
        self.assertEqual(self.sessions(*steps), [("lock-sync", 1), ("lock-sync", 2)])
        landed = self.landed(("attempt", "sync-contention", ended("sync-contention")),
                             ("release", "sync-contention"))
        self.assertEqual(landed.action, Stop("sync-contention", "retry", "attempt"))
        self.assertEqual(edges_of(landed)[-1], ("release", "sync-contention"))
        self.assertEqual(self.released(steps, "sync-contention")["verdict"], "sync-contention")
        self.assertNotIn("merge-pr", {step for step, _ in edges_of(result)})


class CoverageWiringTest(Replayed):
    def test_the_module_teardown_fails_naming_a_land_attempt_step_no_run_visited(self):
        module = sys.modules[__name__]
        scope = {procedure for procedure, _ in module.STEPS.declared()}
        self.assertEqual(scope, {"land-attempt"})
        coverage = StepCoverage(PROCEDURES, tuple(sorted(scope)), only=module.JUDGED)
        for test_id in test_ids(module, Replayed):
            coverage.select(test_id)
        coverage.record(coverage.declared() - {("land-attempt", "lock-sync")})

        with mock.patch.object(module, "STEPS", coverage), self.assertRaises(AssertionError) as raised:
            module.tearDownModule()

        self.assertIn("land-attempt.lock-sync", str(raised.exception))

    def test_this_test_is_selected_on_the_land_recovery_coverage(self):
        self.assertIn(self.id(), sys.modules[__name__].STEPS.selected_ids())




BOUNDS = {
    "expect": (12, "land"), "push": (12, "land"), "pushed": (12, "land"), "find-pull": (12, "land"),
    "create": (2, "land"), "opened": (12, "land"), "probe": (12, "land"), "gate": (12, "land"),
    "lock": (12, "land"), "fresh": (12, "land"), "head": (12, "land"), "recheck": (12, "land"),
    "merge-pr": (6, "merge"), "merged": (6, "merge"), "lock-sync": (2, "sync-contention"),
    "resolve-unlock": (6, "sync"), "resolve": (4, "sync"), "merge-of": (8, "sync"),
    "move-budget": (4, "sync-contention"), "remerge": (3, "sync-contention"),
    "merge-review": (4, "sync-review"), "merge-fixes": (4, "sync-review"), "merge-fix": (1, "sync-review"),
    "merge-fixed": (1, "sync-fix"), "merge-rereview": (1, "sync-review"),
    "pending": (12, "checks-pending"), "red": (12, "checks"), "stale": (1, "checks"),
    "presync": (2, "sync-contention"), "unrelated": (12, "checks"), "ci-rerun": (12, "checks"),
    "rerun-unlock": (2, "checks"), "fix-unlock": (2, "checks"), "ci-fix": (1, "checks"),
    "ci-fixed": (1, "checks-fix"), "ci-review": (1, "checks-fix-review"),
    "lock-wait": (12, "land-contended"), "relock": (3, "land-contended"), "retake": (1, "land-contended"),
    "merge-state": (6, "merge"), "policy": (1, "merge"), "resync": (2, "merge"),
    "sync-unlock": (12, "sync"), "resync-unlock": (6, "sync"), "main": (22, "main-red"), "main-wait": (22, "main-red"),
    "retake-unlock": (1, "land-contended"), "policy-unlock": (1, "merge"), "main-unlock": (12, "unreleased-lock"),
}

STOP_TARGETS = {
    "renew": ("claim-lost", "claim"), "prepare": ("land", "sync-review"), "settled": (), "expect": ("land", "sync-review"),
    "pushed": ("head-moved", "land"), "find-pull": ("land",), "opened": ("land",),
    "probe": ("land",), "gate": ("head-moved", "land"),
    "lock": ("land",), "fresh": ("land",), "head": ("head-moved", "land"),
    "recheck": ("land",), "merge-pr": ("merge",), "merged": ("merge",),
    "lock-sync": ("sync", "sync-contention"), "resolve-unlock": ("unreleased-lock", "sync"),
    "resolve": ("sync",), "merge-of": ("sync", "land"),
    "move-budget": ("sync-contention", "land"), "remerge": ("sync", "sync-contention"), "merge-review": ("sync-review",),
    "merge-fixes": ("sync-review", "land"), "merge-fix": ("sync-fix", "sync-review"),
    "merge-fixed": ("sync-fix",), "merge-rereview": ("sync-review",),
    "pending": ("checks-pending", "land"), "red": ("checks", "land"), "stale": ("checks",),
    "presync": ("sync", "sync-contention"), "unrelated": ("checks",), "ci-rerun": ("checks",),
    "rerun-unlock": ("unreleased-lock", "checks"), "fix-unlock": ("unreleased-lock", "checks"),
    "ci-fix": ("checks-fix", "checks"), "ci-fixed": ("checks-fix", "land"),
    "ci-review": ("checks-fix-review",),
    "lock-wait": ("land-contended", "land"), "relock": ("land-contended", "land"),
    "retake": ("head-moved", "land-contended", "land"), "merge-state": ("merge",),
    "policy": ("head-moved", "merge", "land"), "resync": ("sync", "merge"),
    "sync-unlock": ("unreleased-lock", "sync"), "resync-unlock": ("unreleased-lock", "sync"),
    "main": ("land", "main-red"), "main-wait": ("land", "main-red"),
    "retake-unlock": ("unreleased-lock", "land-contended"), "policy-unlock": ("unreleased-lock", "merge"),
    "main-unlock": ("unreleased-lock",),
}


class ShapeTest(unittest.TestCase):
    def test_each_bound_of_the_attempt_is_the_programs(self):
        steps = steps_of("land-attempt")
        for step, (bound, stop) in BOUNDS.items():
            with self.subTest(step):
                self.assertEqual(steps[step].get("max_visits"), bound)
                self.assertEqual(steps[step]["on"]["exhausted"], stop)

    def test_prepare_maps_unreviewed_to_sync_review_in_the_attempt_and_the_look_and_to_push_in_publish(self):
        want = {
            "land-attempt": {"ready": "settled", "synced": "settled", "unreviewed": "sync-review", "unverified": "land",
                             "error": "land", "refused": "land"},
            "look": {"ready": "expect", "synced": "reverify", "unreviewed": "sync-review", "unverified": "reverify",
                     "error": "look", "refused": "look", "exhausted": "look"},
            "publish": {"ready": "push", "synced": "push", "unreviewed": "push", "unverified": "push", "error": "done",
                        "refused": "done"}}
        for name, on in want.items():
            with self.subTest(name):
                self.assertEqual(steps_of(name)["prepare"]["on"], on)
        for name in ("land-attempt", "look"):  # the head merge-pr receives is read by `expect`, which checks it too
            with self.subTest(name=name, step="expect"):
                expect = steps_of(name)["expect"]
                self.assertEqual(expect["on"]["unreviewed"], "sync-review")
                self.assertEqual(expect["in"], ["prepare.worktree_path", "run.holder"])

    def test_checks_read_green_after_the_lock_was_retaken_are_followed_by_main_and_the_lock_again(self):
        steps = steps_of("land-attempt")
        self.assertEqual(steps["retake"]["on"]["green"], "main")
        self.assertEqual(steps["policy"]["on"]["green"], "main")
        self.assertEqual(steps["main"]["on"]["green"], "lock")

    def test_every_counted_step_is_a_step_of_the_attempt(self):
        look_only = {land_tally.ATTEMPT, "required"}
        self.assertLessEqual(set(land_tally.COUNTED_STEPS) - look_only, set(steps_of("land-attempt")))

    def test_a_red_check_fix_is_entered_only_through_the_release(self):
        steps = steps_of("land-attempt")
        into = [(step, outcome) for step, body in steps.items() for outcome, target in body["on"].items()
                if target == "ci-fix"]
        self.assertEqual(into, [("fix-unlock", "released")])
        self.assertEqual(steps["red"]["on"]["fix"], "unrelated")  # the delivery reads the failure before a fix (2166)
        for outcome in ("related", "unread", "rerun-seen", "spent"):
            self.assertEqual(steps["unrelated"]["on"][outcome], "fix-unlock")

    def test_every_end_of_the_attempt_is_released_by_the_wrapper(self):
        wrapper, attempt = procedure("land"), procedure("land-attempt")
        self.assertEqual(sorted(wrapper["stops"]), sorted(STOPS))
        self.assertEqual(sorted(attempt["stops"]), sorted(STOPS))
        self.assertEqual(sorted(landing.RELEASE_ENDS), sorted(["done", *STOPS]))
        steps = steps_of("land")
        self.assertEqual(list(steps), ["attempt", "waited", "release"])
        self.assertEqual(steps["attempt"]["kind"], "call")
        self.assertEqual(steps["attempt"]["procedure"], "land-attempt")
        self.assertEqual(steps["attempt"]["on"], {"done": "waited", **{name: "release" for name in STOPS}})
        self.assertEqual(steps["waited"]["subcommand"], "forced-wait")
        self.assertEqual(steps["waited"]["on"], {name: "release" for name in ("forced", "none", "error", "refused")})
        want = {name: name for name in landing.RELEASE_ENDS if name != "done"}
        want.update({"done": "done", "unreleased": "unreleased-lock", "refused": "unreleased-lock"})
        self.assertEqual(steps["release"]["on"], want)
        self.assertEqual(steps["release"]["in"], ["run.repo_root", "run.issue", "run.repo", "run.holder",
                                                  "attempt.items"])
        for name in STOPS:
            state = {"answerable": False} if name in NOT_ANSWERABLE else {}
            need = need_of(name)
            self.assertEqual(wrapper["stops"][name], {"need": need, "reenter": "attempt", **state}, name)
            self.assertEqual(attempt["stops"][name], {"need": need, "reenter": "renew", **state}, name)

    def test_no_step_is_named_as_a_stop_and_each_stop_target_is_a_stop(self):
        for name in ("land", "land-attempt"):
            document = procedure(name)
            self.assertFalse(set(steps_of(name)) & set(document["stops"]), name)
        steps, stops = steps_of("land-attempt"), procedure("land-attempt")["stops"]
        for step, targets in STOP_TARGETS.items():
            on = steps[step]["on"]
            for target in targets:
                with self.subTest(step=step, target=target):
                    self.assertIn(target, on.values())
                    self.assertIn(target, stops)
                    self.assertNotIn(target, steps)

    def test_the_landing_step_maps_every_land_stop_to_the_deliver_stop_of_the_same_name(self):
        deliver = procedure("deliver")
        landing_step = next(step for step in deliver["steps"] if step["id"] == "landing")
        # `exhausted` is mapped because `landing` and `looking` are on a cycle: land hands a head it moved to the look;
        # its stop asks the owner about the head and a continue starts the look again.
        self.assertEqual(landing_step["on"], {"done": "closing", "exhausted": "awaiting-look",
                                              **{name: name for name in STOPS}, "awaiting-look": "looking"})
        for name in STOPS:
            stop = deliver["stops"][name]
            # a stop after a merge-less change is verified again, a checks stop only when the head moved (`reverified`
            # reads that); a refused merge review's stop is re-entered at the re-entry sync, which takes main in
            # like any other branch's (issues 2389, 2759); a pinned one follows an effect nothing may redo
            wanted = ("start" if name in ("claim", "claim-lost") else
                      "looking" if name == "awaiting-look" else
                      "landing" if stop.get("pinned") else
                      "reverified" if name.startswith("checks") else
                      "continue-sync" if name in ("sync-review", "sync-fix") else "verification")
            self.assertEqual(stop["reenter"], wanted, name)
            self.assertEqual(stop["need"], need_of(name), name)
        for name in ("merge", "unreleased-lock", "awaiting-look"):
            self.assertTrue(deliver["stops"][name]["pinned"], name)
        for gone in ("checks-not-green", "merge-not-landed"):
            self.assertNotIn(gone, landing_step["on"])

    def test_the_lifecycle_steps_hold_run_and_the_readings_hold_live(self):
        for name in ("land", "land-attempt"):
            for step in steps_of(name).values():
                with self.subTest(procedure=name, step=step["id"]):
                    if step["kind"] == "agent":
                        self.assertEqual(step["holds"], "run")
                    elif step.get("command") in ("git-push", "pr-create", "pr-merge", "run-rerun"):
                        self.assertEqual(step["holds"], "run")
                    else:
                        self.assertEqual(step["holds"], "live")

    def test_no_land_or_look_prompt_names_a_lifecycle_or_lock_command(self):
        for name in PROMPTS:
            text = (PROCEDURES / f"{name}.md").read_text("utf-8")
            for word in ("git push", "gh pr create", "gh pr merge", "forge-claim"):
                with self.subTest(prompt=name, word=word):
                    self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
