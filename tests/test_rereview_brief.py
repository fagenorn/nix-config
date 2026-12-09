"""Contract tests for the re-review brief judge (`agent_tools.delivery.rereview_brief`) and its subcommand.

The judge reads a real git project with a bare origin; the subcommand runs as a child process
(`python -m agent_tools.delivery.issue_setup rereview-brief`). `ContinuedFixTest` replays the shipped `direct` and
`outline-build` procedures in this process and hands each re-review brief's arguments to the real judge.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core, engine_resume
from agent_tools.delivery.rereview_brief import (END, MARK, NOTES, PLACEHOLDER_TEXT, REVIEWED_RANGE, START, UNMARKED,
                                                 UNMARKED_RANGE, Unreadable, abbreviates, branch_head, is_placeholder,
                                                 judge)
from tests import engine_route_walk as walk
from tests import test_engine_outline_route_steps as outline
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_stubbed_scenario import full_findings
from tests.test_engine_check import SHIPPED_INPUTS, load

from .guard_policy_world import GuardPolicyWorld, install_platform_manifest_in_environ

TIER = "integration"

setUpModule = install_platform_manifest_in_environ

BRANCH = "issue-9-x"
NOTES_TEXT = "Fixed farewell('') with a regression test."
UNFILLABLE = "The re-review brief cannot be filled: "


class BriefWorld(unittest.TestCase):
    def setUp(self):
        self.world = GuardPolicyWorld(self)
        self.root = self.world.project("example/brief", "example/brief", register=False)
        self.world.git(self.root, "switch", "-c", BRANCH)
        self.reviewed = self.commit("a.txt")
        self.world.git(self.root, "push", "--quiet", "origin", BRANCH)
        self.counter = 0

    def commit(self, name: str) -> str:
        (self.root / name).write_text(f"{name}\n", encoding="utf-8")
        self.world.git(self.root, "add", name)
        self.world.git(self.root, "commit", "--quiet", "-m", f"add {name}")
        return self.world.git(self.root, "rev-parse", "HEAD").strip()

    def judge(self, start, end, notes=NOTES_TEXT, began=None) -> dict:
        return judge(str(self.root), BRANCH, self.reviewed if began is None else began, start, end, notes)


class JudgeTest(BriefWorld):
    def test_a_fix_of_two_commits_is_filled_with_the_range_from_the_reviewed_head(self):
        first = self.commit("b.txt")
        second = self.commit("c.txt")

        result = self.judge(self.reviewed, second)

        self.assertEqual(result, {"verdict": "filled", "diff": f"git diff {self.reviewed}..{second}",
                                  "start_head": self.reviewed, "commit": second, "detail": result["detail"]})
        self.assertEqual(self.world.git(self.root, "rev-list", "--reverse", f"{self.reviewed}..{second}").split(),
                         [first, second])

    def test_an_end_or_start_that_names_no_commit_is_unfillable_and_named(self):
        self.commit("b.txt")
        second = self.commit("c.txt")
        invented = second[:9] + "d3e8e2a2d6e5f8c3a1b4c0f5e7a9d21"
        rows = [(self.reviewed, invented, END, invented), (self.reviewed, second[:9], END, second[:9]),
                (self.reviewed, "0" * 40, END, "0" * 40), ("f" * 40, second, START, "f" * 40)]
        for start, end, finding, shown in rows:
            with self.subTest(start=start, end=end):
                result = self.judge(start, end)

                self.assertEqual(result["verdict"], "unfillable")
                self.assertEqual(result["named"], [{"finding": finding,
                                                    "restates": f"a revision that names no commit ({shown[:80]})"}])
                self.assertNotIn("diff", result)

    def test_a_commit_that_is_the_short_sha_of_the_live_head_padded_with_zeros_is_filled_with_the_head_the_engine_read(self):
        self.commit("b.txt")
        head = self.commit("c.txt")
        padded = head[:9].ljust(40, "0")

        result = self.judge(self.reviewed, padded)

        self.assertEqual(result["verdict"], "filled")
        self.assertEqual(result["commit"], head)
        self.assertEqual(result["diff"], f"git diff {self.reviewed}..{head}")
        self.assertNotIn(padded, result["detail"])

    def test_a_commit_padded_with_zeros_from_another_commit_or_too_short_a_prefix_is_unfillable(self):
        first = self.commit("b.txt")
        head = self.commit("c.txt")
        for padded in (first[:9].ljust(40, "0"), head[:3].ljust(40, "0"), "0" * 40):
            with self.subTest(padded=padded):
                result = self.judge(self.reviewed, padded)

                self.assertEqual(result["verdict"], "unfillable")
                self.assertEqual(result["named"], [{"finding": END,
                                                    "restates": f"a revision that names no commit ({padded})"}])

    def test_a_short_sha_whose_own_last_digits_are_zeros_is_still_the_live_head_it_abbreviates(self):
        live = "abcdef0123456789abcdef0123456789abcdef01"
        for digits in (7, 9):
            with self.subTest(digits=digits):
                self.assertTrue(abbreviates(live[:digits].ljust(40, "0"), live))
        zeros = "1234567000" + "a" * 30  # the head itself has zeros after its seventh digit
        self.assertTrue(abbreviates("1234567".ljust(40, "0"), zeros))
        self.assertTrue(abbreviates(zeros[:9].ljust(40, "0"), zeros))
        self.assertFalse(abbreviates("123456".ljust(40, "0"), zeros))
        self.assertFalse(abbreviates("1234568".ljust(40, "0"), zeros))

    def test_a_commit_naming_a_different_real_commit_than_the_live_head_is_unfillable_and_names_both(self):
        first = self.commit("b.txt")
        head = self.commit("c.txt")

        result = self.judge(self.reviewed, first)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": END, "restates":
                                            f"a commit that is not the branch's live head ({first}; {BRANCH} is at {head})"}])
        self.assertIn(first, result["detail"])
        self.assertIn(head, result["detail"])

    def test_a_start_that_is_not_the_head_the_fix_began_from_is_unfillable(self):
        c1 = self.commit("b.txt")
        self.world.git(self.root, "push", "--quiet", "origin", BRANCH)
        c2 = self.commit("c.txt")

        result = self.judge(self.reviewed, c2, began=c1)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": START, "restates":
                                            f"a commit the fix did not begin from ({self.reviewed}; it began from {c1})"}])

    def test_a_start_the_end_does_not_descend_from_is_unfillable_even_when_it_descends_from_the_head_the_fix_began_from(self):
        began = self.reviewed
        self.world.git(self.root, "switch", "--quiet", "-c", "side")
        side = self.commit("side.txt")
        self.world.git(self.root, "switch", "--quiet", BRANCH)
        end = self.commit("c.txt")

        result = self.judge(side, end)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": START, "restates":
                                            f"a commit the fix did not begin from ({side}; it began from {began})"}])

    def test_a_start_equal_to_the_end_that_is_not_the_head_the_fix_began_from_is_filled_over_the_range_from_the_head_the_fix_began_from(self):
        began = self.reviewed
        first = self.commit("b.txt")

        result = self.judge(first, first)

        self.assertEqual(result["verdict"], "filled")
        self.assertEqual((result["start_head"], result["commit"], result["diff"]),
                         (began, first, f"git diff {began}..{first}"))

    def test_a_fix_that_began_ahead_of_origin_is_filled_over_its_own_commits_or_empty_when_it_committed_nothing(self):
        timings = self.commit("timings.txt")  # the review group's checks commit after the publish push
        self.assertNotEqual(timings, self.world.git(self.root, "rev-parse", f"origin/{BRANCH}").strip())

        nothing = self.judge(timings, timings, began=timings)
        fix = self.commit("b.txt")
        filled = self.judge(timings, fix, began=timings)

        self.assertEqual(nothing["verdict"], "empty")
        self.assertEqual((nothing["start_head"], nothing["commit"]), (timings, timings))
        self.assertEqual(filled["verdict"], "filled")
        self.assertEqual(filled["diff"], f"git diff {timings}..{fix}")
        self.assertEqual(self.world.git(self.root, "rev-list", f"{timings}..{fix}").split(), [fix])

    def test_a_branch_rewound_during_the_fix_is_unfillable_even_when_both_ends_are_reported_correctly(self):
        parent = self.world.git(self.root, "rev-parse", f"{self.reviewed}~1").strip()
        self.world.git(self.root, "reset", "--hard", "--quiet", parent)

        result = self.judge(self.reviewed, parent)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": END, "restates":
                                            f"a commit that does not descend from the head the fix began from "
                                            f"({parent}; it began from {self.reviewed})"}])
        self.assertNotIn("diff", result)

    def test_a_head_the_fix_began_from_that_names_no_commit_is_unreadable(self):
        with self.assertRaises(Unreadable):
            self.judge(self.reviewed, self.reviewed, began="f" * 40)

    def test_a_fix_with_no_recorded_mark_is_filled_from_the_start_head_it_reported(self):
        first = self.commit("b.txt")
        second = self.commit("c.txt")

        for began_from in ("", None, "  "):
            with self.subTest(began_from=began_from):
                result = judge(str(self.root), BRANCH, began_from, first, second, NOTES_TEXT)

                self.assertEqual(result, {"verdict": "filled", "diff": UNMARKED_RANGE + f"git diff {first}..{second}",
                                          "start_head": first, "commit": second,
                                          "detail": UNMARKED_RANGE + f"The fix ran from {first} to {second}, "
                                                                     f"the live head of {BRANCH}."})
        marked = self.judge(first, second, began=first)
        self.assertEqual(marked["diff"], f"git diff {first}..{second}")
        self.assertFalse(marked["detail"].startswith(UNMARKED_RANGE))

    def test_a_fix_with_no_recorded_mark_that_committed_nothing_is_empty_and_says_what_its_range_leaves_out(self):
        result = judge(str(self.root), BRANCH, "", self.reviewed, self.reviewed, NOTES_TEXT)

        self.assertEqual(result, {
            "verdict": "empty", "start_head": self.reviewed, "commit": self.reviewed,
            "diff": UNMARKED_RANGE + f"no diff: the fix committed nothing, and its start head and its commit are both "
                                     f"{self.reviewed}, the branch's live head",
            "detail": UNMARKED_RANGE + f"The fix committed nothing: its start head and its commit are both "
                                       f"{self.reviewed}, the live head of {BRANCH}."})

    def test_no_mark_and_no_start_head_is_unfillable_naming_the_missing_mark(self):
        second = self.commit("b.txt")

        result = judge(str(self.root), BRANCH, "", "", second, NOTES_TEXT)

        self.assertEqual(result, {"verdict": "unfillable", "named": [{"finding": MARK, "restates": UNMARKED}],
                                  "detail": UNFILLABLE + f"{MARK}: {UNMARKED}"})

    def test_no_mark_and_no_start_head_is_filled_from_the_head_the_review_checked(self):
        first = self.commit("b.txt")
        second = self.commit("c.txt")

        filled = judge(str(self.root), BRANCH, "", "", second, NOTES_TEXT, self.reviewed)
        invalid = judge(str(self.root), BRANCH, None, "f" * 40, second, NOTES_TEXT, self.reviewed)

        self.assertEqual(filled, {"verdict": "filled", "diff": REVIEWED_RANGE + f"git diff {self.reviewed}..{second}",
                                  "start_head": self.reviewed, "commit": second,
                                  "detail": REVIEWED_RANGE + f"The fix ran from {self.reviewed} to {second}, "
                                                             f"the live head of {BRANCH}."})
        self.assertEqual(invalid, filled)
        self.assertEqual(self.world.git(self.root, "rev-list", "--reverse", f"{self.reviewed}..{second}").split(),
                         [first, second])

    def test_a_head_the_review_checked_is_used_only_when_no_start_head_names_a_commit_and_no_mark_was_recorded(self):
        first = self.commit("b.txt")
        second = self.commit("c.txt")

        unmarked = judge(str(self.root), BRANCH, "", first, second, NOTES_TEXT, self.reviewed)
        marked = judge(str(self.root), BRANCH, self.reviewed, "", second, NOTES_TEXT, first)

        self.assertEqual((unmarked["verdict"], unmarked["start_head"]), ("filled", first))
        self.assertTrue(unmarked["diff"].startswith(UNMARKED_RANGE))
        self.assertEqual((marked["verdict"], marked["named"][0]["finding"]), ("unfillable", START))

    def test_a_fix_that_committed_nothing_with_no_mark_and_no_start_head_is_empty_over_the_head_the_review_checked(self):
        result = judge(str(self.root), BRANCH, "", "", self.reviewed, NOTES_TEXT, self.reviewed)

        self.assertEqual(result, {
            "verdict": "empty", "start_head": self.reviewed, "commit": self.reviewed,
            "diff": REVIEWED_RANGE + f"no diff: the fix committed nothing, and its start head and its commit are both "
                                     f"{self.reviewed}, the branch's live head",
            "detail": REVIEWED_RANGE + f"The fix committed nothing: its start head and its commit are both "
                                       f"{self.reviewed}, the live head of {BRANCH}."})

    def test_no_mark_no_start_head_and_a_checked_head_that_names_no_commit_is_unfillable_naming_the_missing_mark(self):
        second = self.commit("b.txt")

        for checked in ("", None, "f" * 40, second[:9]):
            with self.subTest(checked=checked):
                result = judge(str(self.root), BRANCH, "", "", second, NOTES_TEXT, checked)

                self.assertEqual(result, {"verdict": "unfillable", "named": [{"finding": MARK, "restates": UNMARKED}],
                                          "detail": UNFILLABLE + f"{MARK}: {UNMARKED}"})

    def test_a_checked_head_the_fix_end_does_not_descend_from_is_unfillable_at_the_end(self):
        self.world.git(self.root, "switch", "--quiet", "-c", "side")
        side = self.commit("side.txt")
        self.world.git(self.root, "switch", "--quiet", BRANCH)
        end = self.commit("c.txt")

        result = judge(str(self.root), BRANCH, "", "", end, NOTES_TEXT, side)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": END, "restates": f"a commit that does not descend from the head "
                                                                        f"the fix began from ({end}; it began from {side})"}])

    def test_no_mark_no_start_no_end_and_placeholder_notes_name_the_mark_the_end_and_the_notes_in_order(self):
        result = judge(str(self.root), BRANCH, "", "", "", "TBD")

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual([entry["finding"] for entry in result["named"]], [MARK, END, NOTES])

    def test_an_end_that_is_not_the_branch_live_head_is_unfillable_even_when_start_equals_end(self):
        c1 = self.commit("b.txt")
        c2 = self.commit("c.txt")
        for start, end, live in ((self.reviewed, c1, c2), (self.reviewed, self.reviewed, c2)):
            with self.subTest(end=end):
                result = self.judge(start, end)

                self.assertEqual(result["verdict"], "unfillable")
                self.assertEqual(result["named"], [{"finding": END, "restates":
                                                    f"a commit that is not the branch's live head ({end}; {BRANCH} is at {live})"}])

    def integration_moves_and_is_merged_in(self) -> str:
        """The integration branch gains a commit and the proof's sync merges it into the branch: the merge commit."""
        self.world.git(self.root, "switch", "--quiet", "main")
        self.commit("integration.txt")
        self.world.git(self.root, "switch", "--quiet", BRANCH)
        self.world.git(self.root, "merge", "--no-ff", "--commit", "--quiet", "-m", f"Merge origin/main into {BRANCH}",
                       "main")
        return self.world.git(self.root, "rev-parse", "HEAD").strip()

    def test_a_fix_reported_correctly_is_filled_over_its_own_commits_when_the_proof_then_merged_the_integration_branch_in(self):
        fix = self.commit("b.txt")
        merge = self.integration_moves_and_is_merged_in()
        self.assertNotEqual(merge, fix)

        result = self.judge(self.reviewed, fix)

        self.assertEqual(result["verdict"], "filled")
        self.assertEqual((result["start_head"], result["commit"], result["diff"]),
                         (self.reviewed, fix, f"git diff {self.reviewed}..{fix}"))
        self.assertIn(merge, result["detail"])

    def test_a_fix_that_committed_nothing_is_empty_when_the_proof_then_merged_the_integration_branch_in(self):
        merge = self.integration_moves_and_is_merged_in()

        result = self.judge(self.reviewed, self.reviewed)

        self.assertEqual(result["verdict"], "empty")
        self.assertEqual((result["start_head"], result["commit"]), (self.reviewed, self.reviewed))
        self.assertNotIn("the branch's live head", result["diff"])
        self.assertIn(merge, result["detail"])

    def test_a_commit_made_after_the_reported_end_is_unfillable_even_when_a_merge_follows_it(self):
        fix = self.commit("b.txt")
        later = self.commit("c.txt")
        merge = self.integration_moves_and_is_merged_in()

        result = self.judge(self.reviewed, fix)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": END, "restates":
                                            f"a commit that is not the branch's live head ({fix}; {BRANCH} is at {merge})"}])
        self.assertEqual(self.judge(self.reviewed, later)["verdict"], "filled")

    def test_a_live_head_that_only_has_the_end_as_a_merged_in_parent_is_unfillable(self):
        fix = self.commit("b.txt")
        self.world.git(self.root, "switch", "--quiet", "-c", "other", self.reviewed)
        self.commit("other.txt")
        self.world.git(self.root, "switch", "--quiet", BRANCH)
        self.world.git(self.root, "reset", "--hard", "--quiet", "other")
        self.world.git(self.root, "merge", "--no-ff", "--commit", "--quiet", "-m", "Merge the fix", fix)
        live = self.world.git(self.root, "rev-parse", "HEAD").strip()

        result = self.judge(self.reviewed, fix)

        self.assertEqual(result["verdict"], "unfillable")
        self.assertEqual(result["named"], [{"finding": END, "restates":
                                            f"a commit that is not the branch's live head ({fix}; {BRANCH} is at {live})"}])

    def test_blank_or_placeholder_notes_are_unfillable_but_prose_that_mentions_the_word_is_not(self):
        second = self.commit("b.txt")
        for notes in ("", "  \n", "PLACEHOLDER", "TBD", "<notes>", "{{lite-fix.notes}}", None):
            with self.subTest(notes=notes):
                result = self.judge(self.reviewed, second, notes)

                self.assertTrue(is_placeholder(notes))
                self.assertEqual(result["verdict"], "unfillable")
                self.assertEqual(result["named"], [{"finding": NOTES, "restates": PLACEHOLDER_TEXT}])
        for notes in ("{{summary}} {{tests}}", "<a> <b>", "<notes> TBD", "{{lite-fix.notes}}\n<tests>"):
            with self.subTest(notes=notes):
                result = self.judge(self.reviewed, second, notes)

                self.assertTrue(is_placeholder(notes))
                self.assertEqual(result["named"], [{"finding": NOTES, "restates": PLACEHOLDER_TEXT}])
        for notes in ("The brief's notes were a PLACEHOLDER last round; nothing changed.", "n",
                      "{{summary}} was left unfilled in the old brief"):
            with self.subTest(notes=notes):
                self.assertFalse(is_placeholder(notes))
                self.assertEqual(self.judge(self.reviewed, second, notes)["verdict"], "filled")

    def test_every_missing_part_of_the_2288_brief_is_named_in_one_result(self):
        second = self.commit("b.txt")

        result = self.judge(self.reviewed, second[:9] + "d3e8e2a2d6e5f8c3a1b4c0f5e7a9d21", "PLACEHOLDER")

        self.assertEqual([entry["finding"] for entry in result["named"]], [END, NOTES])
        self.assertTrue(result["detail"].startswith(UNFILLABLE))

    def test_a_fix_that_committed_nothing_on_the_live_head_is_empty_and_names_that_one_commit(self):
        result = self.judge(self.reviewed, self.reviewed)

        self.assertEqual(result["verdict"], "empty")
        self.assertEqual(result["diff"], f"no diff: the fix committed nothing, and its start head and its commit are "
                                         f"both {self.reviewed}, the branch's live head")
        self.assertEqual((result["start_head"], result["commit"]), (self.reviewed, self.reviewed))


def markless(procedure: dict) -> dict:
    """`procedure` as a run began under it before its mark steps: each tally goes on to the fix, the round stops
    re-enter the fix, and the brief reads neither a mark nor the head the review's checks ran on."""
    marks = {step["id"]: step["on"]["read"] for step in procedure["steps"] if step.get("subcommand") == "branch-head"}
    steps = []
    for step in procedure["steps"]:
        if step["id"] in marks:
            continue
        step = {**step, "on": {outcome: marks.get(to, to) for outcome, to in step["on"].items()}} if "on" in step else step
        if step.get("subcommand") == "rereview-brief":
            step = {**step, "in": [path for path in step["in"] if not path.endswith((".began_from", "-checks.head"))]}
        steps.append(step)
    stops = {name: {**stop, "reenter": marks.get(stop["reenter"], stop["reenter"])}
             for name, stop in procedure["stops"].items()}
    return {**procedure, "steps": steps, "stops": stops}


class ContinuedFixTest(BriefWorld):
    def review_events(self, procedure: str, route: str, *, checked: bool = True) -> tuple[dict, dict, list[dict]]:
        """The shipped `procedure`, its inputs and the events up to the route's mark (the review's findings); the
        review's checks ran on `self.reviewed` and record it as their `head` when `checked`."""
        finding = dict(walk.FULL_CLEAN, verdict="findings", findings=[walk.FINDING])
        if procedure == "direct":
            inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": []}
            parts = {"lite": walk.DirectWalk.built() + walk.DirectWalk.lite_group(
                         dict(walk.LITE_CLEAN, verdict="findings", findings=[walk.FINDING])),
                     "escalated": (walk.DirectWalk.built()
                                   + walk.DirectWalk.lite_group(dict(walk.LITE_CLEAN, escalate=True))
                                   + walk.reported("escalated", "findings", finding)),
                     "full": walk.DirectWalk.built(sensitive=True) + walk.DirectWalk.full_group(finding)}
        else:
            inputs = outline.BUILD_INPUTS
            lite_group = outline.group(("lite-review", outline.review("pass", [], escalate=True)),
                                       ("lite-independent", outline.INDEPENDENT))
            parts = {"lite": outline.to_the_review() + outline.group(
                         ("lite-review", outline.review("findings", [outline.FINDING])),
                         ("lite-independent", outline.INDEPENDENT)),
                     "escalated": (outline.to_the_review() + lite_group
                                   + walk.reported("escalated", "findings", full_findings())),
                     "full": outline.to_the_review(dict(outline.BUILT, sensitive=True)) + outline.group(
                         ("full-review", full_findings()), ("full-independent", outline.INDEPENDENT))}
        events = [self.preflighted(event) for event in parts[route]]
        return load(PROCEDURES, procedure), inputs, [self.checked(event, checked) for event in events]

    def preflighted(self, event: dict) -> dict:
        """The preflight's outcome event naming this test's checkout and branch, any other event as it is."""
        if event["type"] != "outcome" or event["step"] != "preflight":
            return event
        return {**event, "result": {**event["result"], "worktree_path": str(self.root), "branch": BRANCH}}

    def checked(self, event: dict, head: bool) -> dict:
        """A checks step's outcome event carrying the head the checks ran on (`self.reviewed`) when `head`."""
        if not head or event["type"] != "outcome" or not event["step"].endswith("-checks"):
            return event
        return {**event, "result": {**event["result"], "head": self.reviewed}}

    def fix_and_judge(self, route: str, events: list[dict], reply: dict, *, procedure: dict, inputs: dict):
        """A fix's reply, its repush and reprove, then the brief the replay asks for run through the real judge."""
        events += (walk.reported(f"{route}-fix", "done", reply) + walk.reported(f"{route}-repush", "done",
                                                                                 walk.Replayed.ended("done"))
                   + walk.reported(f"{route}-reprove", "unmeasured", walk.UNMEASURED))
        action = engine_core.replay(procedure, inputs, events).action
        self.assertIsInstance(action, engine_core.RunCommand)
        self.assertEqual(action.step, f"{route}-brief")
        args = dict(action.args)
        checks = "full-checks" if route == "full" else "lite-checks"
        result = judge(args["preflight.worktree_path"], args["preflight.branch"], args[f"{route}-mark.began_from"],
                       args[f"{route}-fix.start_head"], args[f"{route}-fix.commit"], args[f"{route}-fix.notes"],
                       args[f"{checks}.head"])
        events += walk.reported(f"{route}-brief", result["verdict"], result)
        return args, result

    def test_a_continue_at_direct_fix_after_a_committed_first_attempt_re_reviews_from_the_mark_on_every_route(self):
        for name in ("direct", "outline-build"):
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    procedure, inputs, events = self.review_events(name, route)
                    began = branch_head(str(self.root), BRANCH)["began_from"]
                    events += walk.reported(f"{route}-mark", "read", branch_head(str(self.root), BRANCH))
                    first = self.commit(f"{name}-{route}-first.txt")

                    _, stopped = self.fix_and_judge(
                        route, events, {"status": "done", "start_head": began, "commit": first, "notes": "TBD",
                                        "tests": [], "declines": []}, procedure=procedure, inputs=inputs)
                    self.assertEqual(stopped["verdict"], "unfillable")
                    self.assertEqual(stopped["named"], [{"finding": NOTES, "restates": PLACEHOLDER_TEXT}])
                    self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                     engine_core.Stop("direct-fix", "owner-decision", "preflight"))

                    point = engine_core.again(procedure, inputs, events)
                    self.assertEqual(point, engine_core.Reentry(f"{route}-fix", 1, ()))
                    events.append({"type": "continued", "step": point.step, "visit": point.visit})
                    action = engine_core.next_action(procedure, inputs, events)
                    self.assertIsInstance(action, engine_core.StartSession)
                    self.assertEqual((action.step, action.visit), (f"{route}-fix", 2))

                    second = self.commit(f"{name}-{route}-second.txt")
                    args, result = self.fix_and_judge(
                        route, events, {"status": "done", "start_head": first, "commit": second,
                                        "notes": "Fixed the finding with a regression test.", "tests": [],
                                        "declines": []}, procedure=procedure, inputs=inputs)

                    self.assertEqual((args[f"{route}-mark.began_from"], args[f"{route}-fix.start_head"],
                                      args[f"{route}-fix.commit"]), (began, first, second))
                    self.assertEqual(result, {"verdict": "filled", "diff": f"git diff {began}..{second}",
                                              "start_head": began, "commit": second, "detail": result["detail"]})
                    after = engine_core.replay(procedure, inputs, events).action
                    self.assertIsInstance(after, engine_core.StartSession)
                    self.assertEqual(after.step, f"{route}-rereview")

    def test_a_continue_whose_second_attempt_commits_nothing_re_reviews_from_the_mark_on_every_route(self):
        for name in ("direct", "outline-build"):
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    procedure, inputs, events = self.review_events(name, route)
                    began = branch_head(str(self.root), BRANCH)["began_from"]
                    events += walk.reported(f"{route}-mark", "read", branch_head(str(self.root), BRANCH))
                    first = self.commit(f"{name}-{route}-first.txt")

                    _, stopped = self.fix_and_judge(
                        route, events, {"status": "done", "start_head": began, "commit": first, "notes": "TBD",
                                        "tests": [], "declines": []}, procedure=procedure, inputs=inputs)
                    self.assertEqual(stopped["verdict"], "unfillable")
                    point = engine_core.again(procedure, inputs, events)
                    self.assertEqual(point, engine_core.Reentry(f"{route}-fix", 1, ()))
                    events.append({"type": "continued", "step": point.step, "visit": point.visit})

                    args, result = self.fix_and_judge(
                        route, events, {"status": "done", "start_head": first, "commit": first,
                                        "notes": "The work was already committed; wrote the real notes.",
                                        "tests": [], "declines": []}, procedure=procedure, inputs=inputs)

                    self.assertEqual((args[f"{route}-mark.began_from"], args[f"{route}-fix.start_head"],
                                      args[f"{route}-fix.commit"]), (began, first, first))
                    self.assertEqual(result, {"verdict": "filled", "diff": f"git diff {began}..{first}",
                                              "start_head": began, "commit": first, "detail": result["detail"]})
                    after = engine_core.replay(procedure, inputs, events).action
                    self.assertIsInstance(after, engine_core.StartSession)
                    self.assertEqual(after.step, f"{route}-rereview")


    def unmarked_fix(self, name: str, route: str, procedure: str, *, checked: bool = True):
        """The shipped `procedure` at `route` after a first fix attempt a copy with no mark steps stopped `direct-fix`
        on (placeholder notes), the run's reload onto the shipped copy at the re-entry point that stop gives, and the
        continue that follows: the route's mark never ran, and the walk is at the fix's second attempt."""
        proc, inputs, events = self.review_events(name, route, checked=checked)
        old = markless(proc)
        first = self.commit(f"{name}-{route}-first.txt")
        events += (walk.reported(f"{route}-fix", "done", {"status": "done", "start_head": self.reviewed,
                                                          "commit": first, "notes": "TBD", "tests": [],
                                                          "declines": []})
                   + walk.reported(f"{route}-repush", "done", walk.Replayed.ended("done"))
                   + walk.reported(f"{route}-reprove", "unmeasured", walk.UNMEASURED))
        action = engine_core.replay(old, inputs, events).action
        self.assertIsInstance(action, engine_core.RunCommand)
        self.assertEqual(action.step, f"{route}-brief")
        args = dict(action.args)
        self.assertNotIn(f"{route}-mark.began_from", args)
        stopped = judge(args["preflight.worktree_path"], args["preflight.branch"], "", args[f"{route}-fix.start_head"],
                        args[f"{route}-fix.commit"], args[f"{route}-fix.notes"])
        self.assertEqual(stopped["verdict"], "unfillable")
        events += walk.reported(f"{route}-brief", "unfillable", stopped)
        self.assertEqual(engine_core.replay(old, inputs, events).action,
                         engine_core.Stop("direct-fix", "owner-decision", "preflight"))

        point = engine_core.again(old, inputs, events)
        self.assertEqual(point, engine_core.Reentry(f"{route}-fix", 1, ()))
        visits = {step: sum(1 for e in events if e["type"] == "entered" and e["step"] == step)
                  for step in {e["step"] for e in events if e["type"] == "entered"}}
        events.append({"type": "reentered", "step": point.step, "visits": visits})
        pending = engine_core.replay(proc, inputs, events).action
        self.assertIsInstance(pending, engine_core.StartSession)
        self.assertEqual((pending.step, pending.visit), (point.step, point.visit + 1))
        events.append({"type": "continued", "step": pending.step, "visit": pending.visit})
        return proc, inputs, events, first

    def test_a_fix_re_entered_past_a_mark_it_never_ran_whose_continued_attempt_committed_nothing_goes_on_to_the_re_review_on_every_route(self):
        for name in ("direct", "outline-build"):
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    procedure, inputs, events, first = self.unmarked_fix(name, route, name)

                    args, result = self.fix_and_judge(
                        route, events, {"status": "done", "start_head": first, "commit": first,
                                        "notes": "No code change and no commit: the first attempt's commits stand.",
                                        "tests": [], "declines": []}, procedure=procedure, inputs=inputs)
                    after = engine_core.replay(procedure, inputs, events).action

                    self.assertEqual(args[f"{route}-mark.began_from"], "")
                    self.assertEqual(result, {
                        "verdict": "empty", "start_head": first, "commit": first,
                        "diff": UNMARKED_RANGE + f"no diff: the fix committed nothing, and its start head and its "
                                                 f"commit are both {first}, the branch's live head",
                        "detail": UNMARKED_RANGE + f"The fix committed nothing: its start head and its commit are "
                                                   f"both {first}, the live head of {BRANCH}."})
                    self.assertIsInstance(after, engine_core.StartSession)
                    self.assertEqual(after.step, f"{route}-rereview")

    def test_a_fix_re_entered_past_a_mark_it_never_ran_whose_continued_attempt_committed_is_re_reviewed_from_its_reported_start_on_every_route(self):
        for name in ("direct", "outline-build"):
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    procedure, inputs, events, first = self.unmarked_fix(name, route, name)
                    second = self.commit(f"{name}-{route}-second.txt")

                    args, result = self.fix_and_judge(
                        route, events, {"status": "done", "start_head": first, "commit": second,
                                        "notes": "Fixed the finding with a regression test.", "tests": [],
                                        "declines": []}, procedure=procedure, inputs=inputs)
                    after = engine_core.replay(procedure, inputs, events).action

                    self.assertEqual(args[f"{route}-mark.began_from"], "")
                    self.assertEqual(result, {
                        "verdict": "filled", "diff": UNMARKED_RANGE + f"git diff {first}..{second}",
                        "start_head": first, "commit": second,
                        "detail": UNMARKED_RANGE + f"The fix ran from {first} to {second}, the live head of "
                                                   f"{BRANCH}."})
                    self.assertIsInstance(after, engine_core.StartSession)
                    self.assertEqual(after.step, f"{route}-rereview")

    def test_a_fix_re_entered_past_its_mark_with_no_start_head_is_re_reviewed_from_the_head_the_review_checked_on_every_route(self):
        for name in ("direct", "outline-build"):
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    procedure, inputs, events, _ = self.unmarked_fix(name, route, name)
                    second = self.commit(f"{name}-{route}-second.txt")

                    args, result = self.fix_and_judge(
                        route, events, {"status": "done", "start_head": "", "commit": second,
                                        "notes": "Fixed the finding with a regression test.", "tests": [],
                                        "declines": []}, procedure=procedure, inputs=inputs)
                    after = engine_core.replay(procedure, inputs, events).action

                    self.assertEqual((args[f"{route}-mark.began_from"], args[f"{route}-fix.start_head"]), ("", ""))
                    self.assertEqual(args["full-checks.head" if route == "full" else "lite-checks.head"],
                                     self.reviewed)
                    self.assertEqual(result, {
                        "verdict": "filled", "diff": REVIEWED_RANGE + f"git diff {self.reviewed}..{second}",
                        "start_head": self.reviewed, "commit": second,
                        "detail": REVIEWED_RANGE + f"The fix ran from {self.reviewed} to {second}, the live head of "
                                                   f"{BRANCH}."})
                    self.assertIsInstance(after, engine_core.StartSession)
                    self.assertEqual(after.step, f"{route}-rereview")

    def test_a_fix_re_entered_past_its_mark_with_no_start_head_and_no_checked_head_stops_direct_fix_naming_the_missing_mark(self):
        for name in ("direct", "outline-build"):
            with self.subTest(procedure=name):
                procedure, inputs, events, _ = self.unmarked_fix(name, "full", name, checked=False)
                second = self.commit(f"{name}-full-second.txt")

                args, result = self.fix_and_judge(
                    "full", events, {"status": "done", "start_head": "", "commit": second,
                                     "notes": "Fixed the finding with a regression test.", "tests": [],
                                     "declines": []}, procedure=procedure, inputs=inputs)

                self.assertEqual(args["full-checks.head"], "")
                self.assertEqual(result, {"verdict": "unfillable", "named": [{"finding": MARK, "restates": UNMARKED}],
                                          "detail": UNFILLABLE + f"{MARK}: {UNMARKED}"})
                self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                 engine_core.Stop("direct-fix", "owner-decision", "preflight"))

    def test_a_run_left_on_the_transition_into_the_brief_resumes_on_a_plain_continue(self):
        for name in ("direct", "outline-build"):
            with self.subTest(procedure=name):
                procedure, inputs, events, first = self.unmarked_fix(name, "full", name)
                events += walk.reported("full-fix", "done", {
                    "status": "done", "start_head": first, "commit": first,
                    "notes": "No code change and no commit: the first attempt's commits stand.", "tests": [],
                    "declines": []})
                events += walk.reported("full-repush", "done", walk.Replayed.ended("done"))
                events += walk.reported("full-reprove", "unmeasured", walk.UNMEASURED)

                action = engine_core.replay(procedure, inputs, events).action
                self.assertIsInstance(action, engine_core.RunCommand)
                self.assertEqual((action.step, action.visit), ("full-brief", 2))
                self.assertEqual(dict(action.args)["full-mark.began_from"], "")

                # a plain continue: `engine_shell._continue_at` asks `reentry`, whose stale reads it checks first
                # (`engine_resume.unchanged`), and with them unchanged leaves the brief, never entered, in place
                steps = {step["id"]: step for step in procedure["steps"]}
                point = engine_core.reentry(procedure, inputs, events, None)
                self.assertEqual(bool(point.stale), steps["preflight"]["holds"] == "read")
                self.assertEqual({steps[stale]["holds"] for stale in point.stale} - {"read"}, set())
                self.assertEqual((point.step, point.visit) == (action.step, action.visit), not point.stale)
                visits: dict[str, int] = {}
                ledger = []
                for event in events:
                    if event["type"] == "entered":
                        visits[event["step"]] = visits.get(event["step"], 0) + 1
                        ledger.append({"event": "step_entered", "step": event["step"], "visit": visits[event["step"]]})
                self.assertIsNone(engine_resume.pending_reentry(action, ledger))
                self.assertEqual(engine_core.replay(procedure, inputs, events).action, action)

                args = dict(action.args)
                result = judge(args["preflight.worktree_path"], args["preflight.branch"], args["full-mark.began_from"],
                               args["full-fix.start_head"], args["full-fix.commit"], args["full-fix.notes"],
                               args["full-checks.head"])
                self.assertEqual((result["verdict"], result["start_head"], result["commit"]), ("empty", first, first))
                self.assertTrue(result["diff"].startswith(UNMARKED_RANGE))
                events += walk.reported("full-brief", result["verdict"], result)
                after = engine_core.replay(procedure, inputs, events).action
                self.assertIsInstance(after, engine_core.StartSession)
                self.assertEqual(after.step, "full-rereview")


class BranchHeadTest(BriefWorld):
    def test_the_head_read_before_a_fix_is_the_local_branch_even_when_ahead_of_origin(self):
        local = self.commit("timings.txt")

        self.assertEqual(branch_head(str(self.root), BRANCH), {"verdict": "read", "began_from": local})
        with self.assertRaises(Unreadable):
            branch_head(str(self.root), "no-such-branch")


class SubcommandTest(BriefWorld):
    def run_it(self, *args: str, stdin: str | None = None, command: str = "rereview-brief"):
        done = subprocess.run([sys.executable, "-m", "agent_tools.delivery.issue_setup", command, *args],
                              capture_output=True, text=True, timeout=120, env=self.world.env,
                              cwd=self.world.home, input=stdin)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 1, (done.stdout, done.stderr))
        return done.returncode, json.loads(lines[0])

    def pairs(self, path, second) -> list[list[str]]:
        return [["--worktree-path", str(path)], ["--branch", BRANCH], ["--began-from", self.reviewed],
                ["--start-head", self.reviewed], ["--commit", second], ["--notes", NOTES_TEXT]]

    def argv(self, path, second) -> list[str]:
        return [word for pair in self.pairs(path, second) for word in pair]

    def test_the_branch_head_subcommand_prints_the_local_head_and_reports_a_missing_branch_as_an_error(self):
        local = self.commit("timings.txt")

        code, printed = self.run_it("--worktree-path", str(self.root), "--branch", BRANCH, command="branch-head")
        self.assertEqual((code, printed), (0, {"verdict": "read", "began_from": local}))

        code, failed = self.run_it("--worktree-path", str(self.root), "--branch", "missing", command="branch-head")
        self.assertEqual((code, failed["verdict"], failed["error"]), (1, "error", "git_failed"))

    def test_a_blank_began_from_is_filled_from_the_start_head_on_the_command_line_and_through_stdin_args(self):
        second = self.commit("b.txt")
        pairs = [["--began-from", ""] if pair[0] == "--began-from" else pair for pair in self.pairs(self.root, second)]
        argv = [word for pair in pairs for word in pair]

        code, printed = self.run_it(*argv)
        through_code, through_stdin = self.run_it("--stdin-args", stdin=json.dumps(pairs))

        self.assertEqual((code, through_code), (0, 0))
        self.assertEqual((printed["verdict"], printed["start_head"], printed["commit"]),
                         ("filled", self.reviewed, second))
        self.assertEqual(through_stdin, printed)

    def test_a_blank_began_from_and_start_head_are_filled_from_the_head_flag_on_the_command_line_and_through_stdin_args(self):
        second = self.commit("b.txt")
        pairs = [["--began-from", ""] if pair[0] == "--began-from" else ["--start-head", ""] if pair[0] == "--start-head"
                 else pair for pair in self.pairs(self.root, second)] + [["--head", self.reviewed]]
        argv = [word for pair in pairs for word in pair]

        code, printed = self.run_it(*argv)
        through_code, through_stdin = self.run_it("--stdin-args", stdin=json.dumps(pairs))
        no_head_code, no_head = self.run_it(*argv[:-2])

        self.assertEqual((code, through_code, no_head_code), (0, 0, 0))
        self.assertEqual((printed["verdict"], printed["start_head"], printed["commit"]),
                         ("filled", self.reviewed, second))
        self.assertTrue(printed["diff"].startswith(REVIEWED_RANGE))
        self.assertEqual(through_stdin, printed)
        self.assertEqual((no_head["verdict"], no_head["named"]), ("unfillable", [{"finding": MARK, "restates": UNMARKED}]))

    def test_the_subcommand_prints_the_verdict_and_reports_an_unreadable_worktree_as_an_error(self):
        second = self.commit("b.txt")

        code, printed = self.run_it(*self.argv(self.root, second))
        self.assertEqual((code, printed["verdict"]), (0, "filled"))

        code, through_stdin = self.run_it("--stdin-args", stdin=json.dumps(self.pairs(self.root, second)))
        self.assertEqual((code, through_stdin), (0, printed))

        with tempfile.TemporaryDirectory() as empty:
            code, failed = self.run_it(*self.argv(Path(empty).resolve(), second))
        self.assertEqual(code, 1)
        self.assertEqual({key: failed[key] for key in ("verdict", "error", "transient")},
                         {"verdict": "error", "error": "git_failed", "transient": False})


if __name__ == "__main__":
    unittest.main()
