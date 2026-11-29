"""Scenario tests for the `look` procedure: a marked delivery stops at `awaiting-look` with an open pull
request, and a continue reads the owner's answer first. Each run is a whole stubbed `engine deliver` on the
fixture project (`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that sends a marked
issue down the direct lane (`marked_on_the_direct_lane`), plus the shape of `look.json` and `deliver.json`
read as data. The module checks `look` coverage from its own runs, and its runs take their fixtures from its
own `FIXTURES`."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from agent_tools.delivery import look_marker
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import marked_on_the_direct_lane
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ
from tests.test_engine_stubbed_run import (
    CONFLICTED, FINDING, LOOK_BODY, PROCEDURES, RED, RESOLVED, SYNCED, UPSTREAM_IMPLEMENTED, Scenario, committing)
from tests.engine_stubbed_world import GREEN

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("look",))


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


UNMARKED = LOOK_BODY.replace(LOOK_BODY.splitlines(keepends=True)[-1], "- [ ] [code] greet() exists — measured: a test\n")
ASKED = [("renew", "renewed"), ("looked", "open"), ("reread", "needed"), ("reasked", "unanswered")]
FIXED = committing("fixture/greet_fr.py", "GREETING = 'Bonjour'\n", tests=["checks/check_greet.py"])
PASSING = {"verdict": "pass", "findings": []}
FIXING = {"owner-fix": FIXED, "owner-review": PASSING}
LOOK_STOPS = ("setup", "claim-lost", "verify", "verify-unrelated", "verify-fix", "verify-fix-review", "head-moved",
              "checks", "sync", "look", "look-approve", "look-fix", "look-fix-review", "awaiting-look", "claim",
              "checks-pending")


def procedure(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))


def steps_of(name: str) -> dict[str, dict]:
    return {step["id"]: step for step in procedure(name)["steps"]}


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


class LookTest(LookRun):
    def test_a_marked_issue_stops_at_awaiting_look_with_an_open_pull_request_and_nothing_merged(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures = marked_on_the_direct_lane(run.tmp)

        done = run.deliver(procedures)

        self.stopped(run, done, "awaiting-look", "owner-look")
        look = self.child(run, "look")
        seen = self.stored(look, "answer")
        pull = run.pulls()[0]
        self.assertEqual((seen["verdict"], seen["pr"], seen["head"]),
                         ("needed", pull["number"], run.origin_tip(run.branch)))
        self.assertEqual(pull["state"], "OPEN")
        self.assertFalse(self.merged(run, seen["head"]))
        transitions = run.transitions(look)
        for edge in (("looked", "first"), ("gate", "green"), ("required", "green")):
            self.assertIn(edge, transitions)
        self.assertIn(("look-gate", "marked"), run.transitions(run.runs()[0]))
        self.assertEqual(set(self.entered(run, look)),
                         {"renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened",
                          "gate", "required", "probe", "answer"})
        self.assertEqual(run.lock_refs(), {})

    def test_a_continue_with_no_approval_starts_no_session_and_one_after_an_approval_merges(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures, pr, h1 = self.asked(run)
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(len(run.launches()), launched)
        self.assertEqual(run.transitions(self.newest(run)), ASKED)
        self.assertEqual(len(run.runs()), 1)
        self.assertEqual(self.entered(run, run.runs()[0]).count("verification"), 1)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        run.post_comment(look_marker.approval_body(run.issue, pr, h1, "approved", "m1"))

        done = run.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        pull = run.pulls()[0]
        self.assertEqual(pull["state"], "MERGED")
        self.assertEqual(pull["headRefOid"], h1)
        self.assertTrue(self.merged(run, h1))
        transitions = run.transitions(run.runs()[0])
        self.assertIn(("looking", "done"), transitions)
        self.assertIn(("landing", "done"), transitions)

    def test_a_continue_with_the_base_moved_and_no_answer_starts_no_session(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures, _, h1 = self.asked(run)
        run.commit_to_main("fixture/elsewhere.txt", "x\n")
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(len(run.launches()), launched)
        self.assertEqual(run.transitions(self.newest(run)), ASKED)
        self.assertEqual(run.origin_tip(run.branch), h1)

    def test_a_changes_answer_makes_one_fix_one_review_and_a_second_awaiting_look_at_the_new_head(self):
        run = self.stubbed(body=LOOK_BODY, replies=FIXING)
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(self.keys(run).count("owner-fix"), 1)
        self.assertEqual(self.keys(run).count("owner-review"), 1)
        self.assertIn("greet in French too", self.launch(run, "owner-fix")["prompt"])
        h2 = run.origin_tip(run.branch)
        self.assertNotEqual(h2, h1)
        look = self.newest(run)
        seen = self.stored(look, "answer")
        self.assertEqual(seen["head"], h2)
        self.assertIsNone(seen["answer"])
        fix = self.stored(look, "owner-fix")
        listed = subprocess.run([REAL_GIT, "-C", run.bare, "log", "--format=%H", f"{h1}..{h2}"],
                                capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(listed, [fix["commit"]])
        self.assertEqual(len(run.pulls()), 1)
        pull = run.pulls()[0]
        self.assertEqual((pull["number"], pull["state"]), (pr, "OPEN"))
        transitions = run.transitions(look)
        walk = [("reread", "needed"), ("reasked", "changes"), ("owner-fixed", "committed"), ("owner-review", "pass"),
                ("owner-graded", "clear"), ("prepare", "unverified"), ("reverify", "done"), ("push", "ok"),
                ("answer", "needed")]
        cursor = 0
        for edge in transitions:
            if cursor < len(walk) and edge == walk[cursor]:
                cursor += 1
        self.assertEqual(cursor, len(walk), transitions)

    def test_a_fix_answer_runs_one_fix_and_the_helpers_verdict_decides_the_moved_head(self):
        run = self.stubbed(body=LOOK_BODY, replies=FIXING)
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1, answer="fix", words="make it bold")

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(self.keys(run).count("owner-fix"), 1)
        self.assertEqual(self.keys(run).count("owner-review"), 1)
        h2 = run.origin_tip(run.branch)
        self.assertNotEqual(h2, h1)
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], h2)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        self.assertFalse(self.merged(run, h2))

    def test_three_pending_waits_stop_checks_pending_and_no_fourth_starts(self):
        run = self.stubbed(body=LOOK_BODY, rollup=[])
        procedures = marked_on_the_direct_lane(run.tmp)

        self.stopped(run, run.deliver(procedures), "checks-pending", "retry")

        look = self.child(run, "look")
        transitions = run.transitions(look)
        self.assertEqual(transitions.count(("gate", "pending")), 3)
        self.assertEqual(transitions.count(("stalled", "clean")), 3)
        self.assertEqual(transitions.count(("pending", "spent")), 1)
        waits = [e for e in run.events(look) if e["event"] == "wait_started"]
        self.assertEqual(len(waits), 3)
        self.assertNotIn("answer", self.entered(run, look))

    def test_a_forge_required_check_that_never_reported_keeps_the_look_pending(self):
        run = self.stubbed(body=LOOK_BODY, forge_required=[{"context": "Nix Eval"}])
        procedures = marked_on_the_direct_lane(run.tmp)

        self.stopped(run, run.deliver(procedures), "checks-pending", "retry")

        look = self.child(run, "look")
        transitions = run.transitions(look)
        self.assertEqual(transitions.count(("gate", "green")), 3)
        self.assertEqual(transitions.count(("required", "pending")), 3)
        self.assertNotIn("answer", self.entered(run, look))

    def test_a_head_moved_on_the_pull_request_stops_head_moved(self):
        run = self.stubbed(body=LOOK_BODY, rollup=[], forge_events=("move-head",))
        procedures = marked_on_the_direct_lane(run.tmp)

        self.stopped(run, run.deliver(procedures), "head-moved", "owner-decision")

        self.assertIn(("gate", "moved"), run.transitions(self.child(run, "look")))

    def test_a_changes_answer_with_no_words_stops_at_look_and_starts_no_fix(self):
        run = self.stubbed(body=LOOK_BODY, replies=FIXING)
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1, words=None)

        self.stopped(run, run.deliver(procedures), "look", "owner-decision")

        self.assertIn(("reasked", "wordless"), run.transitions(self.newest(run)))
        self.assertNotIn("owner-fix", self.keys(run))

    def test_a_fix_with_no_commit_stops_at_look_fix(self):
        nothing = {"reply": {"status": "done", "notes": "nothing to change", "tests": [], "declines": []},
                   "same_head": {}}
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": nothing, "owner-review": PASSING})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "look-fix", "owner-decision")

        self.assertIn(("owner-fixed", "unchanged"), run.transitions(self.newest(run)))
        self.assertNotIn("owner-review", self.keys(run))

    def test_review_findings_on_the_owner_fix_stop_look_fix_review_and_a_continue_publishes_nothing(self):
        findings = {"verdict": "findings", "findings": [FINDING]}
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": FIXED, "owner-review": findings})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)
        self.stopped(run, run.deliver(procedures), "look-fix-review", "owner-decision")
        self.assertEqual(run.origin_tip(run.branch), h1)

        self.stopped(run, run.deliver(procedures), "head-moved", "owner-decision")

        look = self.newest(run)
        self.assertIn(("looked", "moved"), run.transitions(look))
        self.assertNotIn("push", self.entered(run, look))
        self.assertEqual(run.origin_tip(run.branch), h1)
        self.assertEqual(run.pulls()[0]["headRefOid"], h1)

    def test_a_pass_verdict_with_an_important_finding_stops_look_fix_review(self):
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": FIXED,
                                                    "owner-review": {"verdict": "pass", "findings": [FINDING]}})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "look-fix-review", "owner-decision")

        transitions = run.transitions(self.newest(run))
        self.assertIn(("owner-review", "pass"), transitions)
        self.assertIn(("owner-graded", "findings"), transitions)
        self.assertEqual(run.origin_tip(run.branch), h1)

    def test_a_marker_removed_while_waiting_stops_at_look_and_merges_nothing(self):
        self.assertIs(look_marker.read_look(UNMARKED).marked, False)
        run = self.stubbed(body=LOOK_BODY)
        procedures, _, h1 = self.asked(run)
        run.set_body(UNMARKED)

        self.stopped(run, run.deliver(procedures), "look", "owner-decision")

        self.assertIn(("reread", "unmarked"), run.transitions(self.newest(run)))
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        self.assertFalse(self.merged(run, h1))
        self.assertNotIn(("deliver", "landing"), run.visited_steps())

    def test_an_owner_fix_of_two_commits_stops_at_look_fix_and_publishes_nothing(self):
        twice = {**FIXED, "commit_again": {"path": "fixture/greet_de.py", "text": "GREETING = 'Hallo'\n"}}
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": twice, "owner-review": PASSING})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "look-fix", "owner-decision")

        self.assertIn(("owner-fixed", "not-done"), run.transitions(self.newest(run)))
        self.assertNotIn("owner-review", self.keys(run))
        self.assertEqual(run.origin_tip(run.branch), h1)

    def test_a_pull_request_closed_after_a_green_rollup_stops_at_look_approve_and_asks_no_one(self):
        run = self.stubbed(body=LOOK_BODY, forge_events=("close-pull",))
        procedures = marked_on_the_direct_lane(run.tmp)

        self.stopped(run, run.deliver(procedures), "look-approve", "owner-decision")

        look = self.child(run, "look")
        transitions = run.transitions(look)
        self.assertIn(("gate", "green"), transitions)
        self.assertIn(("required", "closed"), transitions)
        self.assertNotIn("answer", self.entered(run, look))
        self.assertEqual(len(run.pulls()), 1)

    def test_a_pull_request_closed_while_waiting_stops_at_look_approve_and_opens_no_other(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures, pr, _ = self.asked(run)
        run.close_pull(pr)

        self.stopped(run, run.deliver(procedures), "look-approve", "owner-decision")

        look = self.newest(run)
        self.assertIn(("looked", "closed"), run.transitions(look))
        self.assertEqual(len(run.pulls()), 1)
        self.assertNotIn("create", self.entered(run, look))


CI_FIXED = committing("fixture/fix.py", "FIXED = 1\n", tests=["checks/check_greet.py"])
CI_FIXING = {"ci-fix": CI_FIXED, "ci-review": PASSING}
RERAN = {"reply": {"status": "done", "notes": "runner lost", "tests": [], "declines": []}, "same_head": {}}


class LookRecoveryTest(LookRun):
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

    def test_one_red_check_in_the_look_gets_one_fix_its_review_and_a_reverified_head(self):
        run, procedures = self.asked_run(rollups=[RED, GREEN], replies=CI_FIXING)

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.in_order(self.walk(run), ("gate", "red"), ("red", "fix"), ("ci-fixed", "committed"),
                      ("ci-review", "pass"), ("prepare", "unverified"), ("reverify", "done"), ("gate", "green"),
                      ("required", "green"))
        self.assertEqual(self.count(run, "ci-fix"), 1)
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], run.origin_tip(run.branch))
        self.assertEqual(run.lock_refs(), {})

    def test_a_reviewed_ci_fix_kept_from_the_push_by_a_verify_stop_is_published_at_the_continue(self):
        broken = committing("fixture/greet.py", "def greet(name: str) -> str:\n    return 'nope'\n",
                            tests=["checks/check_greet.py"])
        run, procedures = self.asked_run(rollups=[RED, GREEN, GREEN, GREEN],
                                         replies={"ci-fix": broken, "ci-review": PASSING})
        self.stopped(run, run.deliver(procedures), "verify-fix", "owner-decision")
        self.in_order(self.walk(run), ("ci-fixed", "committed"), ("ci-review", "pass"), ("prepare", "unverified"),
                      ("reverify", "verify-fix"))
        published = run.origin_tip(run.branch)
        # the owner settles the verify stop: the fix is repaired by a commit of the worktree and retested
        original = run.world.git(run.worktree_path, "show", f"{published}:fixture/greet.py")
        (run.worktree_path / "fixture/greet.py").write_text(original, "utf-8")
        run.world.git(run.worktree_path, "commit", "-qam", "owner repair")
        repaired = run.world.git(run.worktree_path, "rev-parse", "HEAD").strip()
        run.answer("retest", {"reply": {"status": "done", "notes": "n", "tests": ["checks/check_greet.py"],
                                        "clean": True}, "same_head": {}})

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(run.origin_tip(run.branch), repaired)
        self.assertNotEqual(repaired, published)
        self.in_order(self.walk(run), ("looked", "first"), ("push", "ok"), ("answer", "needed"))
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], repaired)

    def test_a_second_red_read_in_the_look_stops_checks_after_the_one_fix(self):
        run, procedures = self.asked_run(rollups=[RED, RED], replies=CI_FIXING)

        self.stopped(run, run.deliver(procedures), "checks", "owner-decision")

        self.assertIn(("red", "checks"), self.walk(run))
        self.assertEqual(self.count(run, "ci-fix"), 1)

    def test_a_stale_red_after_a_rerun_in_the_look_polls_once_more(self):
        run, procedures = self.asked_run(rollups=[RED], replies={
            "ci-fix": RERAN, "stale": {"verdict": "stale", "reran": [1], "notes": "n"}})

        self.stopped(run, run.deliver(procedures), "checks", "owner-decision")

        self.in_order(self.walk(run), ("ci-fixed", "unchanged"), ("red", "stale"), ("stale", "stale"))
        self.assertEqual(self.count(run, "stale"), 1)

    def test_a_branch_behind_in_the_look_is_synced_outside_any_lock_and_reverified(self):
        run, procedures = self.asked_run(advance_main=1, replies={"presync": SYNCED})

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.in_order(self.walk(run), ("probe", "behind"), ("presync", "done"), ("merge-of", "clean"),
                      ("prepare", "unverified"), ("reverify", "done"), ("probe", "clean"))
        self.assertNotIn("lock", {step for _, step in run.visited_steps()})
        self.assertEqual(run.lock_refs(), {})

    def test_a_pending_read_on_a_behind_branch_spends_a_wait_before_the_sync(self):
        run, procedures = self.asked_run(rollup=[], advance_main=1, replies={"presync": SYNCED})

        self.stopped(run, run.deliver(procedures), "checks-pending", "retry")

        look = self.newest(run)
        walk = self.walk(run)
        self.in_order(walk, ("gate", "pending"), ("stalled", "behind"), ("unsettled", "wait"), ("presync", "done"),
                      ("pending", "wait"))
        self.assertEqual((walk.count(("stalled", "clean")), walk.count(("gate", "pending"))), (2, 3))
        self.assertEqual(len([e for e in run.events(look) if e["event"] == "wait_started"]), 3)
        self.assertEqual(self.count(run, "presync"), 1)

    def test_a_third_pending_read_on_a_behind_branch_stops_checks_pending_before_a_sync_or_a_fourth_wait(self):
        run, procedures = self.asked_run(rollup=[], advance_main=3, replies={"presync": SYNCED})

        self.stopped(run, run.deliver(procedures), "checks-pending", "retry")

        walk = self.walk(run)
        self.in_order(walk, ("gate", "pending"), ("stalled", "behind"), ("unsettled", "wait"), ("presync", "done"),
                      ("gate", "pending"), ("stalled", "behind"), ("unsettled", "wait"), ("presync", "done"),
                      ("gate", "pending"), ("stalled", "behind"), ("unsettled", "spent"))
        self.assertEqual(walk.count(("gate", "pending")), 3)
        self.assertEqual(len([e for e in run.events(self.newest(run)) if e["event"] == "wait_started"]), 3)
        self.assertEqual(self.count(run, "presync"), 2)

    def test_a_third_sync_in_the_look_stops_sync_contention(self):
        run, procedures = self.asked_run(advance_main=3, replies={"presync": SYNCED})

        self.stopped(run, run.deliver(procedures), "sync-contention", "retry")

        self.assertEqual(self.count(run, "presync"), 2)

    def test_a_conflict_in_the_look_is_resolved_reviewed_fixed_and_rereviewed(self):
        run, procedures = self.asked_run(replies={
            "implement": UPSTREAM_IMPLEMENTED, "presync": CONFLICTED, "resolve": RESOLVED,
            "merge-review": {"verdict": "findings", "findings": [FINDING]},
            "merge-fix": committing("fixture/fix.py", "FIXED = 1\n", tests=["checks/check_greet.py"]),
            "merge-rereview": PASSING})

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.in_order(self.walk(run), ("probe", "conflicted"), ("presync", "conflicted"), ("resolve", "done"),
                      ("merge-of", "review"), ("merge-review", "findings"), ("merge-fixes", "fix"),
                      ("merge-fixed", "committed"), ("merge-rereview", "pass"), ("reverify", "done"))

    def test_a_changes_answer_after_the_base_moved_is_fixed_before_any_sync(self):
        run, procedures = self.asked_run(replies={**FIXING, "presync": SYNCED})
        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        pr, h1 = run.pulls()[0]["number"], run.origin_tip(run.branch)
        run.commit_to_main("fixture/elsewhere.txt", "x\n")
        self.changes(run, pr, h1, words="greet in French too")
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        after = run.launches()[launched:]
        self.assertEqual(after[0]["key"], "owner-fix")
        self.assertIn("greet in French too", after[0]["prompt"])
        self.in_order(self.walk(run), ("reread", "needed"), ("owner-fix", "done"), ("probe", "behind"),
                      ("presync", "done"))
        self.assertEqual([launch["key"] for launch in after].count("presync"), 1)
        self.assertLess([launch["key"] for launch in after].index("owner-fix"),
                        [launch["key"] for launch in after].index("presync"))
        self.assertNotEqual(run.origin_tip(run.branch), h1)
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], run.origin_tip(run.branch))
        self.assertEqual(len(run.pulls()), 1)

    def test_a_pull_request_closed_between_two_pushes_stops_at_look_approve(self):
        run, procedures = self.asked_run(rollups=[RED, GREEN], forge_events=("close-pull",), replies=CI_FIXING)

        self.stopped(run, run.deliver(procedures), "look-approve", "owner-decision")

        self.assertIn(("find-pull", "closed"), self.walk(run))
        self.assertEqual(len(run.pulls()), 1)
        self.assertEqual(self.entered(run, self.newest(run)).count("create"), 1)


class LookLandTest(LookRun):
    def moved_in_land(self, run: StubbedRun) -> tuple[Path, int, str, str]:
        """Approve h1, move the base, and run to the `awaiting-look` stop land hands back: the copy, the pull
        request, h1 and the new head h2."""
        procedures, pr, h1 = self.asked(run)
        run.post_comment(look_marker.approval_body(run.issue, pr, h1, "approved", "m4"))
        run.commit_to_main("fixture/elsewhere.txt", "x\n")
        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        return procedures, pr, h1, run.origin_tip(run.branch)

    def test_approving_the_head_that_moved_in_land_merges_it_at_the_first_continue(self):
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED})
        procedures, pr, h1, h2 = self.moved_in_land(run)
        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        run.post_comment(look_marker.approval_body(run.issue, pr, h2, "approved", "m5"))

        done = run.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertTrue(self.merged(run, h2))
        self.assertEqual(run.lock_refs(), {})

    def test_a_base_move_after_the_approval_hands_the_new_head_back_to_awaiting_look_with_no_lock_held(self):
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED})
        procedures, pr, h1 = self.asked(run)
        run.post_comment(look_marker.approval_body(run.issue, pr, h1, "approved", "m4"))
        run.commit_to_main("fixture/elsewhere.txt", "x\n")

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        land = self.child(run, "land", last=True)
        attempt = run.children(land)[-1]
        walk = run.transitions(attempt)
        for edge in (("fresh", "behind"), ("lock-sync", "done"), ("recheck", "look")):
            self.assertIn(edge, walk)
        self.assertIn(("release", "awaiting-look"), run.transitions(land))
        h2 = run.origin_tip(run.branch)
        self.assertNotEqual(h2, h1)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")  # the fake forge's head of a pull is its branch's tip, h2
        self.assertFalse(self.merged(run, h2))
        self.assertEqual(run.lock_refs(), {})
        # the stop is the look run's, after it verified h2 and read its checks: land asked no one about h2
        root = run.transitions(run.runs()[0])
        self.assertEqual(root[-2:], [("landing", "awaiting-look"), ("looking", "awaiting-look")])
        newest = self.newest(run)
        walk = run.transitions(newest)
        at = 0
        for edge in (("looked", "first"), ("prepare", "unverified"), ("reverify", "done"), ("prepare", "ready"),
                     ("gate", "green"), ("required", "green"), ("answer", "needed")):
            self.assertIn(edge, walk[at:], f"{edge} not after position {at} of {walk}")
            at = walk.index(edge, at) + 1
        self.assertEqual(self.stored(newest, "answer")["head"], h2)
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(len(run.launches()), launched)
        self.assertEqual(run.transitions(self.newest(run)), ASKED)

    def test_four_base_moves_after_approvals_each_stop_at_awaiting_look_and_the_last_head_still_merges(self):
        """The bound on the look and land loop is spent at the third move: its stop asks the owner at awaiting-look
        and a continue starts the look again, so a busy base never leaves the delivery at a stop that cannot merge."""
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED, "presync": SYNCED})
        procedures, pr, head = self.asked(run)
        for move in range(4):
            run.post_comment(look_marker.approval_body(run.issue, pr, head, "approved", f"m{10 + move}"))
            run.commit_to_main(f"fixture/elsewhere{move}.txt", f"{move}\n")
            self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
            head = run.origin_tip(run.branch)
            self.assertEqual(run.pulls()[0]["state"], "OPEN")
        run.post_comment(look_marker.approval_body(run.issue, pr, head, "approved", "m20"))

        done = run.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertTrue(self.merged(run, head))

    def test_a_changes_answer_for_the_head_that_moved_in_land_is_fixed_at_the_first_continue(self):
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED, **FIXING})
        procedures, pr, _, h2 = self.moved_in_land(run)
        self.changes(run, pr, h2)
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        after = [launch["key"] for launch in run.launches()[launched:]]
        self.assertEqual((after.count("owner-fix"), after.count("owner-review")), (1, 1))
        h3 = run.origin_tip(run.branch)
        self.assertNotEqual(h3, h2)
        newest = self.newest(run)
        self.assertEqual(run.transitions(newest)[:3], [("renew", "renewed"), ("looked", "open"), ("reread", "needed")])
        self.assertIn(("reasked", "changes"), run.transitions(newest))
        self.assertEqual(self.stored(newest, "answer")["head"], h3)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        self.assertFalse(self.merged(run, h3))


class LookShapeTest(unittest.TestCase):
    def test_land_hands_a_head_needing_a_look_to_awaiting_look(self):
        attempt, land = procedure("land-attempt"), procedure("land")
        recheck = steps_of("land-attempt")["recheck"]
        self.assertEqual((recheck["on"]["look"], recheck["on"]["look-refused"]), ("awaiting-look", "land"))
        self.assertEqual(recheck["in"], ["run.repo", "prepare.integration_branch", "expect.head", "run.holder",
                                         "run.issue", "opened.pr"])
        self.assertEqual(attempt["stops"]["awaiting-look"], {"need": "owner-look", "reenter": "renew"})
        self.assertEqual(len(attempt["steps"]), 40)
        self.assertEqual(steps_of("land")["release"]["on"]["awaiting-look"], "awaiting-look")
        self.assertEqual(steps_of("land")["attempt"]["on"]["awaiting-look"], "release")
        self.assertEqual(land["stops"]["awaiting-look"], {"need": "owner-look", "reenter": "attempt"})
        deliver = steps_of("deliver")
        # a head land hands back is looked at again by the look run, which verifies it and reads its required checks
        # before it stops at awaiting-look, so the owner is never asked about it from land
        self.assertEqual(deliver["landing"]["on"]["awaiting-look"], "looking")
        self.assertEqual((deliver["looking"]["max_visits"], deliver["landing"]["max_visits"]), (3, 3))
        # a spent bound asks the owner about the head: its stop re-enters the look, and a continue rewinds the
        # visit counts, so a base move after an approval never leaves the owner at a stop that cannot merge
        self.assertEqual((deliver["looking"]["on"]["exhausted"], deliver["landing"]["on"]["exhausted"]),
                         ("awaiting-look", "awaiting-look"))
        self.assertEqual(deliver["looking"]["on"]["awaiting-look"], "awaiting-look")
        self.assertEqual(deliver["look-gate"]["on"], {"marked": "looking", "unmarked": "landing"})
        self.assertNotIn("look-not-on-engine", procedure("deliver")["stops"])

    def test_the_look_stops_and_stages_are_the_programs(self):
        look = procedure("look")
        for step in look["steps"]:
            with self.subTest(step=step["id"]):
                self.assertEqual(step["stage"], "awaiting look")
        self.assertEqual(look["stops"]["awaiting-look"], {"need": "owner-look", "reenter": "renew"})
        for name in ("claim", "checks-pending"):
            self.assertEqual(look["stops"][name]["need"], "retry")
        self.assertEqual(procedure("deliver")["stops"]["awaiting-look"],
                         {"need": "owner-look", "reenter": "looking", "pinned": True})
        self.assertEqual(steps_of("deliver")["looking"]["holds"], "run")
        for name in ("look", "look-approve", "look-fix", "look-fix-review"):
            self.assertEqual(procedure("deliver")["stops"][name], {"need": "owner-decision", "reenter": "verification"})

    def test_the_look_bounds_and_answer_routes_are_the_programs(self):
        steps = steps_of("look")
        for name in ("owner-fix", "owner-fixed", "owner-review", "owner-graded", "create"):
            self.assertEqual(steps[name]["max_visits"], 1, name)
        self.assertEqual({key: steps["looked"]["on"][key] for key in ("first", "open", "closed", "moved")},
                         {"first": "prepare", "open": "reread", "closed": "look-approve", "moved": "head-moved"})
        for name in ("reread", "answer"):
            self.assertEqual((steps[name]["on"]["unmarked"], steps[name]["on"]["error"], steps[name]["on"]["approved"]),
                             ("look", "look", "done"), name)
        self.assertEqual(steps["reasked"]["on"]["unanswered"], "awaiting-look")
        self.assertEqual(steps["answer"]["on"]["needed"], "awaiting-look")
        self.assertEqual(steps["gate"]["on"]["green"], "required")
        self.assertEqual(steps["gate"]["on"]["pending"], "stalled")
        self.assertEqual(steps["required"]["on"]["pending"], "stalled")
        self.assertEqual((steps["required"]["on"]["closed"], steps["required"].get("wait")),
                         ("look-approve", "checks"))
        self.assertIn("looked.worktree_path", steps["owner-fixed"]["in"])
        for name in ("push", "create"):
            self.assertEqual(steps[name]["holds"], "run")
        self.assertEqual((steps["presync"]["max_visits"], steps["ci-fix"]["max_visits"]), (2, 1))
        self.assertEqual((steps["gate"]["on"]["red"], steps["required"]["on"]["red"]), ("red", "red"))
        self.assertEqual((steps["stalled"]["on"]["behind"], steps["stalled"]["on"]["conflicted"],
                          steps["probe"]["on"]["behind"]), ("unsettled", "unsettled", "presync"))
        # a pending read that found the branch behind counts as a wait before it syncs
        self.assertEqual((steps["unsettled"]["subcommand"], steps["unsettled"]["on"]["wait"],
                          steps["unsettled"]["on"]["spent"]), ("pending", "presync", "checks-pending"))

    def test_every_look_stop_maps_to_the_deliver_stop_of_the_same_name(self):
        looking = steps_of("deliver")["looking"]
        deliver_stops = procedure("deliver")["stops"]
        for name in procedure("look")["stops"]:
            with self.subTest(stop=name):
                self.assertEqual(looking["on"][name], name)
                self.assertIn(name, deliver_stops)
