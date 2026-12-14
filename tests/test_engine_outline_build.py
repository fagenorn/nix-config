"""Branch tests of the build of the shipped outline route, each replayed in this process: a marked issue stops the route
at its look, each slice is a fresh implementer session, a blocked slice stops the build and a stopped or cut run builds
again from the slice that stopped.

`engine_core.replay` walks the shipped `outline`, `outline-build` and `outline-slice` procedures over prepared `entered`
and `outcome` events (`tests/engine_route_walk.py`): the core grades each decide step with the real `GRADERS` itself, so
the look gate and the slice-built decision are executed, and the action it takes next, with the transitions it took, is
what a case reads. The module's coverage judges the steps of the outline procedures it judges (`JUDGED`) from those
walks. The prompt each slice's implementer is given is the shipped `outline-slice.md` rendered with the arguments of the
`StartSession` action the walk reaches. The slice command itself (a built slice answered built, a slice built under
another outline or stopped built again, the slices summed with the commit that holds each) is `tests/test_issue_setup.py`'s
`outline-slice` and `outline-built`; the session id of a launch and the resume of a cut session are
`tests/test_engine_session.py`'s and `tests/test_engine_resume.py`'s, and a sequential call that admits no item after a
child that stops is `tests/test_engine_fanout.py`'s. The whole delivery of the outline route is the one of
`tests/test_engine_default_entry_on_dotnet.py`."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import engine_core, engine_session, outline_record
from agent_tools.delivery.engine_core import Done, RunCall, StartSession, Stop
from tests.engine_outline_fixtures import DESIGN_PASS, OUTLINE, READS, SLICE_ONE, SLICE_TWO, TWO_SLICES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import UNMEASURED, Replayed, placed, reported
from tests.engine_step_coverage import StepCoverage
from tests.test_engine_check import load
from tests.test_engine_outline_route_steps import (BUILD_INPUTS, BUILD_PREFLIGHT, BUILT, CRITERIA, FIRST_READ, INDEPENDENT,
                                                   INPUTS, PREFLIGHT, SLICE_INPUTS, START, called, group, review,
                                                   synced)

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

JUDGED = ("outline.start", "outline.issue", "outline.look-gate", "outline.looking", "outline.plan-preflight",
          "outline.outline", "outline.outline-mapped", "outline.outline-proven", "outline.outline-tested", "outline.outline-read",
          "outline.design-review", "outline.design-graded", "outline.outline-note", "outline.build",
          "outline.verification", "outline.land-gate", "outline.landing", "outline.closing", "outline-build.preflight",
          "outline-build.lanes", "outline-build.build-slices", "outline-build.implement", "outline-build.implemented",
          "outline-build.lite-group", "outline-build.lite-review", "outline-build.lite-independent",
          "outline-build.lite-tally", "outline-slice.slice", "outline-slice.build", "outline-slice.slice-built",
          "outline-together.read", "outline-together.build-all")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build", "outline-slice", "outline-together"), only=JUDGED)

SLICES_PREFLIGHT = dict(BUILD_PREFLIGHT, slices=[1, 2])
ADOPTED = "c" * 40
HELD = ("d" * 40, "e" * 40)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def designed(marked: bool) -> list[dict]:
    """The events of the outline route from its start to the posted note of an outline its design review passed."""
    return (reported("criteria", "clear", CRITERIA) + reported("start", "done", START)
            + reported("issue", "read", {"marked": marked, "lane_paths": None}) + reported("plan-preflight", "clear", PREFLIGHT)
            + reported("outline", "planned", OUTLINE) + reported("outline-read", "read", FIRST_READ)
            + reported("design-review", "pass", DESIGN_PASS) + reported("outline-note", "posted")
            + reported("stack-sync-build", "free", {"verdict": "free"}))


def slice_read(slice_: dict, diff: str = "") -> dict:
    """What `issue-setup outline-slice` answers for `slice_` of the two-slice outline: the approved record's facts."""
    return {"verdict": "read", "digest": "d1", "worktree_path": "/w", "branch": "b", "integration_branch": "main",
            "slice": slice_, "outline": outline_record.render(41, TWO_SLICES),
            "merged_refs": [{"closes": False, "number": 5}], "routed": None, "route_detail": None,
            "reads": [path.replace("<worktree>", "/w") for path in READS], "diff": diff, "commits": [],
            "fail_proof": "builder"}


def slice_reply(**members) -> dict:
    """An implementer's reply that built a slice at `ADOPTED`, `members` overriding it."""
    return {"status": "done", "start_head": ADOPTED, "commit": HELD[0], "notes": "n", "tests": [], "ineligible": False,
            "acceptance": [], "sensitive": False, "holds": HELD[0], **members}


class OutlineBuildWalk(Replayed):
    def outline(self, *events: list[dict]) -> engine_core.Replay:
        return self.replay("outline", INPUTS, *events)

    def build(self, *events: list[dict]) -> engine_core.Replay:
        """The build replayed over `events`, the first of which is its preflight: the default placement follows it."""
        return self.replay("outline-build", BUILD_INPUTS, events[0], placed(), *events[1:])

    def slice_of(self, item: int, *events: list[dict]) -> engine_core.Replay:
        return self.replay("outline-slice", {**SLICE_INPUTS, "item": item}, *events)

    def together(self, *events: list[dict]) -> engine_core.Replay:
        return self.replay("outline-together", {k: v for k, v in SLICE_INPUTS.items() if k != "item"}, *events)

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]

    def prompt_of(self, replay: engine_core.Replay) -> str:
        action = replay.action
        self.assertIsInstance(action, StartSession)
        return engine_session.render_prompt((PROCEDURES / action.prompt).read_text("utf-8"), action.args)


class OutlineLookTest(OutlineBuildWalk):
    def test_a_marked_issue_on_the_outline_route_stops_at_awaiting_look_before_the_landing(self):
        replay = self.outline(designed(marked=True), called("build", "done"), synced(), called("verification", "done"),
                              called("looking", "awaiting-look"))

        edges = self.edges(replay)
        self.assertIn(("look-gate", "marked"), edges)
        self.assertEqual(replay.action, Stop("awaiting-look", "owner-look", "looking"))
        self.assertNotIn("landing", [step for step, _ in edges])

    def test_an_unmarked_issue_goes_from_the_verification_through_the_landing_and_the_closing_to_done(self):
        replay = self.outline(designed(marked=False), called("build", "done"), synced(), called("verification", "done"),
                              called("land-gate", "free"), called("landing", "done"), called("closing", "done"))

        self.assertEqual(self.edges(replay)[-7:], [("build", "done"), ("stack-sync-verify", "free"), ("verification", "done"),
                                                   ("look-gate", "unmarked"), ("land-gate", "free"), ("landing", "done"),
                                                   ("closing", "done")])
        self.assertEqual(replay.action, Done())


class OutlineSlicesTest(OutlineBuildWalk):
    def test_the_build_runs_the_slice_procedure_once_per_slice_in_order_and_reviews_the_built_change(self):
        asked = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "one"))
        steps = {step["id"]: step for step in load(PROCEDURES, "outline-build")["steps"]}
        ends = [{"end": "done", "item": item, "run": "/r"} for item in (1, 2)]

        built = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "one"),
                           reported("build-slices", "done", {"items": ends}), reported("implement", "built", BUILT),
                           reported("prove", "unmeasured", UNMEASURED),
                           group(("lite-review", review("pass", [])), ("lite-independent", INDEPENDENT)))

        self.assertIsInstance(asked.action, RunCall)
        self.assertEqual((asked.action.step, asked.action.procedure, asked.action.items, asked.action.parallel),
                         ("build-slices", "outline-slice", (1, 2), 1))
        self.assertIs(steps["build-slices"]["sequential"], True)
        self.assertEqual(self.edges(built)[-4:], [("implemented", "lite"), ("lite-publish", "done"),
                                                  ("lite-group", "pass"), ("lite-tally", "clean")])
        self.assertEqual(built.action, Done())

    def test_several_lanes_build_in_parallel_at_most_three_at_once_and_implement_merges_them_before_the_review(self):
        lanes = {"lanes": [1, 2, 3, 4]}
        asked = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "several", lanes))
        ends = [{"end": "done", "item": item, "run": "/r"} for item in (1, 2, 3, 4)]

        merged = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "several", lanes),
                            reported("build-lanes", "done", {"items": ends}), reported("implement", "built", BUILT),
                            reported("prove", "unmeasured", UNMEASURED))

        self.assertIsInstance(asked.action, RunCall)
        self.assertEqual((asked.action.step, asked.action.procedure, asked.action.items, asked.action.parallel),
                         ("build-lanes", "outline-lane", (1, 2, 3, 4), 3))
        self.assertEqual(self.edges(merged)[-4:], [("build-lanes", "done"), ("implement", "built"),
                                                   ("prove", "unmeasured"), ("implemented", "lite")])

    def test_an_implement_that_errors_or_is_refused_stops_the_build_at_task_to_re_enter_the_lanes(self):
        lanes = {"lanes": [1, 2]}
        ends = [{"end": "done", "item": item, "run": "/r"} for item in (1, 2)]
        for outcome in ("error", "refused"):
            with self.subTest(outcome):
                stopped = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "several", lanes),
                                     reported("build-lanes", "done", {"items": ends}), reported("implement", outcome))

                self.assertEqual(stopped.action, Stop("task", "owner-decision", "preflight"))
                self.assertEqual(self.edges(stopped)[-1], ("implement", outcome))
                self.assertNotIn("prove", [step for step, _ in self.edges(stopped)])

    def test_an_implement_that_conflicts_stops_the_build_at_slice_conflict_to_re_enter_the_lanes(self):
        lanes = {"lanes": [1, 2]}
        ends = [{"end": "done", "item": item, "run": "/r"} for item in (1, 2)]

        stopped = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "several", lanes),
                             reported("build-lanes", "done", {"items": ends}),
                             reported("implement", "conflict", {"slice": 2, "lane": [2], "files": ["a.py"]}))

        self.assertEqual(stopped.action, Stop("slice-conflict", "owner-decision", "lanes"))
        self.assertEqual(self.edges(stopped)[-1], ("implement", "conflict"))
        self.assertNotIn("prove", [step for step, _ in self.edges(stopped)])

    def test_each_slice_implementer_is_asked_in_its_own_run_given_the_outline_facts_and_planner_reads(self):
        first = self.slice_of(1, reported("slice", "read", slice_read(SLICE_ONE)))
        second = self.slice_of(2, reported("slice", "read", slice_read(SLICE_TWO, "diff --git a/fixture/one.txt b/fixture/one.txt")))

        prompts = [self.prompt_of(first), self.prompt_of(second)]

        for action in (first.action, second.action):
            self.assertEqual((action.step, action.visit, action.role), ("build", 1, "implementer"))
        for prompt in prompts:
            self.assertIn("# Outline of issue #41", prompt)
            self.assertNotIn("SETUP FACT", prompt)
            self.assertIn('[{"closes":false,"number":5}]', prompt)
            for path in READS:
                self.assertIn(path.replace("<worktree>", "/w"), prompt)
        selected = [next(line for line in prompt.splitlines() if "Build only this slice" in line) for prompt in prompts]
        self.assertIn(SLICE_ONE["change"], selected[0])
        self.assertNotIn(SLICE_TWO["change"], selected[0])
        self.assertIn(SLICE_TWO["change"], selected[1])
        self.assertNotIn(SLICE_ONE["change"], selected[1])
        self.assertNotIn("diff --git a/fixture/one.txt", prompts[0])
        self.assertIn("diff --git a/fixture/one.txt", prompts[1])

    def test_a_one_builder_session_whose_reply_records_every_part_is_read_as_built_and_the_route_leaves_the_build(self):
        # A guard, not a regression test: it passes without this change, because the walk takes the `read` step's
        # reported `built` as given and the change is in the command that reads it. It stays to hold the route:
        # `built` after `build-all` ends the build.
        both = [dict(SLICE_ONE), dict(SLICE_TWO)]
        reply = {"status": "done", "notes": "n", "slices": [slice_reply(n=1), slice_reply(n=2)]}

        replay = self.together(reported("read", "read", {**slice_read(SLICE_ONE), "slices": both}),
                               reported("build-all", "done", reply), reported("read", "built"))

        self.assertEqual(self.edges(replay), [("read", "read"), ("build-all", "done"), ("read", "built")])
        self.assertEqual(replay.action, Done())

    def test_a_blocked_slice_stops_its_run_and_the_build_at_task_before_the_next_slice_is_asked(self):
        slice_ = self.slice_of(1, reported("slice", "read", slice_read(SLICE_ONE)), reported("build", "blocked", slice_reply(status="blocked")))
        build = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "one"),
                           called("build-slices", "task"))
        root = self.outline(designed(marked=False), called("build", "task"))

        self.assertEqual(slice_.action, Stop("task", "owner-decision", "build"))
        self.assertEqual(build.action, Stop("task", "owner-decision", "preflight"))
        self.assertNotIn("implement", [step for step, _ in self.edges(build)])
        self.assertEqual(root.action, Stop("task", "owner-decision", "build"))

    def test_a_stopped_build_continued_builds_again_from_the_slice_that_stopped(self):
        built = self.slice_of(1, reported("slice", "built"))
        stopped = self.slice_of(2, reported("slice", "read", slice_read(SLICE_TWO)))

        self.assertEqual(built.action, Done())
        self.assertEqual(self.edges(built), [("slice", "built")])
        self.assertNotIn("build", [step for step, _ in self.edges(built)])
        self.assertIsInstance(stopped.action, StartSession)
        self.assertEqual(stopped.action.step, "build")
        self.assertEqual(load(PROCEDURES, "outline-slice")["stops"]["task"]["reenter"], "build")
        self.assertEqual(load(PROCEDURES, "outline-build")["stops"]["task"]["reenter"], "preflight")
        self.assertEqual(load(PROCEDURES, "outline-build")["stops"]["slice-conflict"]["reenter"], "lanes")

    def test_a_slice_reply_with_no_commit_or_no_holding_commit_is_not_built_and_stops_at_task(self):
        for blank in ({"commit": ""}, {"holds": ""}, {"start_head": ""}):
            with self.subTest(blank=blank):
                replay = self.slice_of(1, reported("slice", "read", slice_read(SLICE_ONE)),
                                       reported("build", "done", slice_reply(**blank)))

                self.assertEqual(self.edges(replay)[-1], ("slice-built", "not-done"))
                self.assertEqual(replay.action, Stop("task", "owner-decision", "build"))

    def test_a_branch_that_holds_every_slice_answers_each_built_with_its_existing_commit_and_reaches_the_review(self):
        replays = [self.slice_of(item, reported("slice", "read", slice_read(slice_)),
                                 reported("build", "done", slice_reply(commit=ADOPTED, holds=held)))
                   for item, slice_, held in ((1, SLICE_ONE, HELD[0]), (2, SLICE_TWO, HELD[1]))]
        built = self.build(reported("preflight", "clear", SLICES_PREFLIGHT), reported("lanes", "one"),
                           reported("build-slices", "done", {"items": [{"end": "done", "item": 1, "run": "/r"},
                                                                      {"end": "done", "item": 2, "run": "/r"}]}),
                           reported("implement", "built", dict(BUILT, start_head=ADOPTED, commit=ADOPTED)),
                           reported("prove", "unmeasured", UNMEASURED), called("lite-publish", "done"))

        for replay in replays:
            self.assertEqual(self.edges(replay)[-1], ("slice-built", "done"))
            self.assertEqual(replay.action, Done())
        self.assertEqual(self.edges(built)[-4:], [("implement", "built"), ("prove", "unmeasured"), ("implemented", "lite"),
                                                  ("lite-publish", "done")])
        self.assertEqual(self.sessions(built), ["lite-review"])

    def test_implement_merges_and_so_renews_the_claim_first_and_rechecks_by_asking_the_merge_again(self):
        document = json.loads((PROCEDURES / "outline-build.json").read_text("utf-8"))
        implement = next(step for step in document["steps"] if step["id"] == "implement")

        self.assertIn("keep_alive", document)
        self.assertIs(implement.get("mutates"), True)  # the merges and the removal of the lanes follow a renewed claim
        self.assertEqual(implement.get("check"), {"command": implement["command"], "subcommand": implement["subcommand"]})

    @staticmethod
    def sessions(replay: engine_core.Replay) -> list[str]:
        action = replay.action
        members = action.members if isinstance(action, engine_core.RunGroup) else (action,)
        return [member.step for member in members if isinstance(member, StartSession)]


if __name__ == "__main__":
    unittest.main()
