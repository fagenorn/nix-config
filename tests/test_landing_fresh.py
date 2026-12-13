"""Contract tests for the `fresh` and `forced-wait` readings of `landing`, split from `tests/test_landing.py`.

Their world (`LandingWorld`) and helpers stay in `tests/test_landing.py`.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from agent_tools.delivery import engine_ledger

from .land_ledger_support import ZERO_TOKENS, LedgerMaker
from .test_landing import SLUG, LandingWorld, commit_text, publish

TIER = "integration"
# Every `forced-wait` answer reports the minutes the landing waited (issue 1999); these ledgers hold no visit times.
NONE_WAITED = {"verdict": "none", "waits": [], "gate_minutes": 0.0, "lock_minutes": 0.0,
               "report": "This landing waited 0.0 minutes for checks and 0.0 minutes for the land lock."}


class FreshTest(LedgerMaker, unittest.TestCase):
    """`fresh` is `probe`, then for a branch behind with no conflict `forced` under GitHub's `BEHIND` and `disjoint` else."""

    VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"]

    def world(self) -> tuple[LandingWorld, Path, str]:
        """A world whose branch changed `fixture/greet.py`, the worktree, and the delivery's holder."""
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        worktree = land.worktree()
        commit_text(land, worktree, "fixture/greet.py", "GREET = 1\n")
        root = self.delivery()[0]
        return land, worktree, f"host-a/{root.name}"

    def fresh(self, land: LandingWorld, worktree: Path, holder: str) -> tuple[int, dict]:
        return land.call("fresh", "--worktree-path", str(worktree), "--integration-branch", "main", "--repo", SLUG,
                         "--pr", "7", "--holder", holder)

    def test_fresh_answers_probes_clean_and_conflicted_verdicts_and_never_reads_the_merge_state(self):
        land, worktree, holder = self.world()
        self.assertEqual(self.fresh(land, worktree, holder), (0, {"verdict": "clean", "files": []}))
        commit_text(land, worktree, "fixture/farewell.py", "one\n")
        publish(land, "fixture/farewell.py", "two\n")
        self.assertEqual(self.fresh(land, worktree, holder),
                         (0, {"verdict": "conflicted", "files": ["fixture/farewell.py"]}))

    def test_a_behind_branch_with_no_conflict_is_forced_under_behind_and_disjoint_under_any_other_state(self):
        land, worktree, holder = self.world()
        publish(land, "notes.txt", "x\n")
        for state, want in (("BEHIND", "forced"), ("CLEAN", "disjoint"), ("UNSTABLE", "disjoint"),
                            ("HAS_HOOKS", "disjoint"), ("BLOCKED", "disjoint"), ("UNKNOWN", "disjoint")):
            with self.subTest(state):
                land.forge.respond_json("gh", self.VIEW, {"mergeStateStatus": state})
                status, answer = self.fresh(land, worktree, holder)
                self.assertEqual((status, answer["verdict"]), (0, want), answer)
        land.forge.respond_json("gh", self.VIEW, {"mergeStateStatus": "BEHIND"})
        self.assertEqual(self.fresh(land, worktree, holder)[1]["rule"], "required_status_checks.strict")

    def test_main_and_the_change_editing_one_file_apart_are_disjoint_and_forced_under_behind(self):
        land, worktree, holder = self.world()
        lines = [f"line {number}\n" for number in range(1, 11)]
        publish(land, "shared.txt", "".join(lines))
        land.world.git(worktree, "fetch", "--quiet", "origin")
        land.world.git(worktree, "merge", "--quiet", "origin/main")
        commit_text(land, worktree, "shared.txt", "".join(["first, edited by the change\n", *lines[1:]]))
        publish(land, "shared.txt", "".join([*lines[:-1], "last, edited by main\n"]))  # the same file, ten lines away
        for state, want in (("CLEAN", "disjoint"), ("BEHIND", "forced")):
            with self.subTest(state):
                land.forge.respond_json("gh", self.VIEW, {"mergeStateStatus": state})
                status, answer = self.fresh(land, worktree, holder)
                self.assertEqual((status, answer["verdict"]), (0, want), answer)

    def test_a_merge_state_that_is_not_a_string_is_an_error(self):
        land, worktree, holder = self.world()
        publish(land, "notes.txt", "x\n")
        land.forge.respond_json("gh", self.VIEW, {})
        status, answer = self.fresh(land, worktree, holder)
        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


class ForcedWaitTest(LedgerMaker, unittest.TestCase):
    """`forced-wait` pairs each forced `fresh` result with the first green check stored after it."""

    def world(self) -> tuple[LandingWorld, str, Path]:
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        root, _, a1, _, a2 = self.delivery()
        self.attempts = (a1, a2)
        return land, f"host-a/{root.name}", a1

    def stamp(self, run: Path, step: str, visit: int, outcome: str, at: str, result: dict | None = None) -> None:
        self.enter(run, step, visit)
        engine_ledger.store_result(run, step=step, visit=visit, result=result or {"verdict": outcome}, at=at,
                                   wall_seconds=0, turns=0, tokens=dict(ZERO_TOKENS), spend_usd=0)
        engine_ledger.append_event(run, {"event": "outcome_graded", "at": at, "step": step, "visit": visit,
                                         "outcome": outcome})

    def test_a_forced_fresh_result_is_paired_with_the_next_green_check_across_attempts(self):
        land, holder, first = self.world()
        second = self.attempts[1]
        self.stamp(first, "gate", 1, "green", "2026-11-24T09:00:00Z")
        self.stamp(first, "fresh", 1, "forced", "2026-11-24T09:01:00Z",
                   {"verdict": "forced", "rule": "required_status_checks.strict"})
        self.stamp(first, "gate", 2, "pending", "2026-11-24T09:02:00Z")
        self.stamp(second, "retake", 1, "green", "2026-11-24T09:04:30Z")
        status, got = land.call("forced-wait", "--holder", holder)
        self.assertEqual((status, got["verdict"]), (0, "forced"), got)
        self.assertEqual(got["waits"], [{"rule": "required_status_checks.strict", "minutes": 3.5,
                                         "since": "2026-11-24T09:01:00Z", "until": "2026-11-24T09:04:30Z"}])
        for part in ("up-to-date rule", "required_status_checks.strict", "3.5 minutes", "merge queue",
                     "project lead and owner"):
            self.assertIn(part, got["report"])

    def test_a_green_check_of_the_head_the_forced_result_was_read_at_does_not_close_the_wait(self):
        land, holder, first = self.world()
        second = self.attempts[1]
        self.stamp(first, "expect", 1, "clean", "2026-11-24T09:00:00Z", {"verdict": "clean", "head": "a" * 40})
        self.stamp(first, "fresh", 1, "forced", "2026-11-24T09:01:00Z",
                   {"verdict": "forced", "rule": "required_status_checks.strict"})
        self.stamp(second, "expect", 1, "clean", "2026-11-24T09:02:00Z", {"verdict": "clean", "head": "a" * 40})
        self.stamp(second, "gate", 1, "green", "2026-11-24T09:03:00Z", {"verdict": "green", "head": "a" * 40})
        self.stamp(second, "expect", 2, "clean", "2026-11-24T09:08:00Z", {"verdict": "clean", "head": "b" * 40})
        self.stamp(second, "gate", 2, "green", "2026-11-24T09:10:00Z", {"verdict": "green", "head": "b" * 40})
        status, got = land.call("forced-wait", "--holder", holder)
        self.assertEqual((status, got["verdict"]), (0, "forced"), got)
        self.assertEqual(got["waits"], [{"rule": "required_status_checks.strict", "minutes": 9.0,
                                         "since": "2026-11-24T09:01:00Z", "until": "2026-11-24T09:10:00Z"}])

    def test_a_merge_refused_for_being_behind_after_a_fresh_that_let_it_through_is_a_forced_wait(self):
        land, holder, first = self.world()
        self.stamp(first, "fresh", 1, "disjoint", "2026-11-24T09:00:00Z")
        self.stamp(first, "merge-state", 1, "behind", "2026-11-24T09:01:00Z", {"verdict": "behind", "state": "BEHIND"})
        self.stamp(first, "gate", 2, "green", "2026-11-24T09:06:00Z")
        status, got = land.call("forced-wait", "--holder", holder)
        self.assertEqual((status, got["verdict"]), (0, "forced"), got)
        self.assertEqual(got["waits"], [{"rule": "required_status_checks.strict", "minutes": 5.0,
                                         "since": "2026-11-24T09:01:00Z", "until": "2026-11-24T09:06:00Z"}])

    def test_no_forced_result_or_one_with_no_green_check_after_it_is_none(self):
        land, holder, first = self.world()
        self.stamp(first, "fresh", 1, "disjoint", "2026-11-24T09:01:00Z")
        self.stamp(first, "gate", 1, "green", "2026-11-24T09:02:00Z")
        self.assertEqual(land.call("forced-wait", "--holder", holder), (0, NONE_WAITED))
        self.stamp(first, "fresh", 2, "forced", "2026-11-24T09:03:00Z")
        self.stamp(first, "gate", 2, "red", "2026-11-24T09:04:00Z")
        self.assertEqual(land.call("forced-wait", "--holder", holder), (0, NONE_WAITED))

    def test_a_holder_with_no_run_is_an_error(self):
        land, _, _ = self.world()
        status, got = land.call("forced-wait", "--holder", "host-a/missing")
        self.assertEqual((status, got["verdict"]), (1, "error"), got)
