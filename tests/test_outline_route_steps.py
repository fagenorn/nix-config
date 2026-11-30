"""Branch tests of the shipped `outline` procedure's revision steps, each replayed in this process.

`engine_core.replay` walks the shipped `outline` procedure over prepared `entered` and `outcome` events, in the shape of
`replayed` in `tests/engine_look_support.py`: the core grades each decide step with the real `GRADERS` itself, so the
mapped, proven and settled steps are executed, and the transitions it took name the steps reached. The module's
coverage judges the revision steps (`JUDGED`) from those transitions; the whole stubbed delivery of
`tests/test_engine_outline.py` keeps the one walk of the route.

The command steps (`outline-read`, `outline-reread`, `outline-note`, `outline-revised-note`) run in this process through
`issue_setup.main`, with the arguments the shipped step's own `in` list names, the forge answered by
`ForgeWorld.answer_in_process` and the run a `LedgerMaker` outline run under a temporary `HOME`; the claim renewal before
a note is the shell's generic `keep_alive`, so the shape test names the procedure's `keep_alive`, its claim-lost stop and
its two mutating note steps.

The module's later slices add the prompts and the `outline-build` review half."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, issue_setup, outline_record
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_core import RunCall, Stop
from agent_tools.system import forge_api
from agent_tools.system.siblings import sibling_argv
from tests.engine_outline_fixtures import (CARRIES_FINDINGS, DESIGN_FINDINGS, DESIGN_PASS, OUTLINE, STATED, UNPROVEN,
                                           UNSTATED)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_engine_check import load
from tests.test_landing import SLUG

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("outline.outline-revise", "outline.revise-mapped", "outline.revise-proven", "outline.outline-reread",
          "outline.design-rereview", "outline.design-regraded", "outline.outline-revised-note")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build"), only=JUDGED)

OUTLINE_PROCEDURE = load(PROCEDURES, "outline")
INPUTS = {"holder": "h", "issue": "41", "repo": "o/r", "repo_root": "/r"}
BODY = "title\n\nAdd greet().\n\n## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n"
START = {"items": [{"end": "done"}], "details": "", "merged_refs": [], "branch": "b", "worktree_path": "/w"}
PREFLIGHT = {"issue_text": BODY, "worktree_path": "/w", "branch": "b", "integration_branch": "main",
             "routed": None, "route_detail": None}
FIRST_READ = {"text": "FIRST", "digest": "d1"}
REREAD = {"text": "REVISED", "digest": "d2"}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def reported(step: str, outcome: str, result: dict | None = None) -> list[dict]:
    return [{"type": "entered", "step": step},
            {"type": "outcome", "step": step, "outcome": outcome, **({"result": result} if result is not None else {})}]


def planned(outline: dict) -> list[dict]:
    return reported("outline", "planned", outline)


def to_the_design_review(outline: dict, fixed: dict | None = None) -> list[dict]:
    """The events up to the first outline read: the outline, and `fixed` when the core refused it once."""
    events = (reported("start", "done", START) + reported("issue", "read", {"marked": False})
              + reported("plan-preflight", "clear", PREFLIGHT) + planned(outline))
    if fixed is not None:
        events += reported("outline-fix", "planned", fixed)
    return events + reported("outline-read", "read", FIRST_READ)


def reviewed(review: dict) -> list[dict]:
    return reported("design-review", review["verdict"], review)


def revised(outline: dict) -> list[dict]:
    return reported("outline-revise", "planned", outline) + reported("outline-reread", "read", REREAD)


def rereviewed(review: dict) -> list[dict]:
    return reported("design-rereview", review["verdict"], review)


class Replayed(unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def replay(self, *events: list[dict]) -> engine_core.Replay:
        replay = engine_core.replay(OUTLINE_PROCEDURE, INPUTS, [event for part in events for event in part])
        self.addCleanup(lambda: STEPS.record({("outline", taken.step) for taken in replay.transitions}))
        return replay

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]


class OutlineRouteTest(Replayed):
    def test_one_revision_with_findings_again_ends_at_plan_refused(self):
        replay = self.replay(to_the_design_review(UNPROVEN, fixed=OUTLINE), reviewed(DESIGN_FINDINGS),
                             revised(OUTLINE), rereviewed(DESIGN_FINDINGS))

        edges = self.edges(replay)
        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "plan-preflight"))
        self.assertEqual(self.entries(edges, "design-review"), 1)
        self.assertEqual(self.entries(edges, "design-rereview"), 1)
        self.assertEqual(edges[-2:], [("design-rereview", "findings"), ("design-regraded", "findings")])
        self.assertNotIsInstance(replay.action, RunCall)

    def test_a_revision_the_rereview_passes_is_posted_and_built(self):
        replay = self.replay(to_the_design_review(OUTLINE), reviewed(DESIGN_FINDINGS), revised(OUTLINE),
                             rereviewed(DESIGN_PASS), reported("outline-revised-note", "posted"))

        self.assertEqual(self.edges(replay)[-3:], [("design-rereview", "pass"), ("design-regraded", "clean"),
                                                   ("outline-revised-note", "posted")])
        self.assertEqual(replay.action.step, "build")
        self.assertIsInstance(replay.action, RunCall)
        self.assertEqual(replay.action.procedure, "outline-build")

    def test_a_design_review_flagging_a_slice_that_persists_state_with_empty_carries_goes_to_the_revise_and_rereview(
            self):
        replay = self.replay(to_the_design_review(UNSTATED), reviewed(CARRIES_FINDINGS), revised(STATED),
                             rereviewed(DESIGN_PASS), reported("outline-revised-note", "posted"))

        edges = self.edges(replay)
        self.assertIn(("design-review", "findings"), edges)
        self.assertEqual(edges[edges.index(("design-graded", "findings")):][:3],
                         [("design-graded", "findings"), ("outline-revise", "planned"), ("revise-mapped", "mapped")])
        self.assertIn(("design-rereview", "pass"), edges)
        self.assertEqual(replay.action.step, "build")

    def entries(self, edges: list[tuple[str, str]], step: str) -> int:
        return sum(1 for name, _ in edges if name == step)


class OutlineCommandStepTest(LedgerMaker, unittest.TestCase):
    """The four command steps of the shipped `outline` procedure over an outline run of a `LedgerMaker`. The ledger, with
    the procedure copies the run reads, lives under the test's temporary `HOME` and is removed with it at cleanup."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": tmp}))
        self.use_home(Path(tmp), outline=True)
        self.run_dir = self.run_of("outline")
        self.holder = f"host-a/{self.run_dir.name}"
        self.forge = ForgeWorld(self)
        self.forge.answer_in_process(forge_api)
        self.forge.comment_store(SLUG, 7, labels=[])
        self.visit(self.run_dir, "start", 1, "done", {k: START[k] for k in ("details", "merged_refs")})
        self.visit(self.run_dir, "plan-preflight", 1, "clear",
                   {k: PREFLIGHT[k] for k in ("branch", "worktree_path", "integration_branch", "issue_text", "routed",
                                              "route_detail")})
        self.visit(self.run_dir, "outline", 1, "planned", OUTLINE)

    def revise(self) -> None:
        self.visit(self.run_dir, "outline-revise", 1, "planned", dict(OUTLINE, approach="REVISED APPROACH"))

    def spec(self, step: str) -> dict:
        return {s["id"]: s for s in json.loads((PROCEDURES / "outline.json").read_text("utf-8"))["steps"]}[step]

    def run_step(self, step: str, **values) -> tuple[int, dict]:
        """The step's command through `issue_setup.main`, its arguments built from the shipped step's `in` list."""
        spec = self.spec(step)
        known = {"run.repo": SLUG, "run.issue": 7, "run.holder": self.holder, **values}
        table = CommandTable(PLATFORM_MODULES, {}, "unused")
        invocation = table.invocation(spec["command"], spec["subcommand"], [(path, known[path]) for path in spec["in"]])
        argv = list(invocation.argv[len(sibling_argv(PLATFORM_MODULES[spec["command"]])):])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = issue_setup.main(argv)
        return status, json.loads(out.getvalue())

    def marked(self, digest: str, text: str) -> str:
        return f"<!-- engine-plan:{digest} run:{self.holder} -->\n\n{text}"

    def test_the_read_and_the_reread_render_and_digest_the_latest_outline(self):
        first = self.run_step("outline-read")
        self.revise()
        reread = self.run_step("outline-reread")
        stale = self.run_step("outline-read")

        revised = outline_record.render(7, dict(OUTLINE, approach="REVISED APPROACH"))
        self.assertEqual(first, (0, {"verdict": "read", "text": outline_record.render(7, OUTLINE),
                                     "digest": issue_setup.plan_digest(outline_record.render(7, OUTLINE))}))
        self.assertEqual(reread, (0, {"verdict": "read", "text": revised, "digest": issue_setup.plan_digest(revised)}))
        self.assertEqual(stale, reread)
        self.assertNotEqual(first[1]["digest"], reread[1]["digest"])

    def test_the_note_posts_the_read_outline_and_answers_posted(self):
        read = self.run_step("outline-read")[1]

        status, answer = self.run_step("outline-note", **{"outline-read.digest": read["digest"]})

        self.assertEqual((status, answer["verdict"], answer["text"]), (0, "posted", read["text"]), answer)
        self.assertEqual([c["body"] for c in self.forge.stored()], [self.marked(read["digest"], read["text"])])

    def test_the_revised_note_posts_the_reread_outline_and_answers_posted(self):
        self.revise()
        reread = self.run_step("outline-reread")[1]

        status, answer = self.run_step("outline-revised-note", **{"outline-reread.digest": reread["digest"]})

        self.assertEqual((status, answer["verdict"], answer["text"]), (0, "posted", reread["text"]), answer)
        self.assertIn("REVISED APPROACH", reread["text"])
        self.assertEqual([c["body"] for c in self.forge.stored()], [self.marked(reread["digest"], reread["text"])])

    def test_the_revised_note_given_the_first_read_digest_of_a_revised_outline_posts_nothing(self):
        first = self.run_step("outline-read")[1]
        self.revise()

        status, answer = self.run_step("outline-revised-note", **{"outline-reread.digest": first["digest"]})

        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "plan_changed"), answer)
        self.assertEqual(self.forge.stored(), [])


class OutlineShapeTest(unittest.TestCase):
    def test_the_outline_renews_the_claim_and_stops_when_it_is_lost_and_its_notes_mutate(self):
        document = json.loads((PROCEDURES / "outline.json").read_text("utf-8"))
        steps = {step["id"]: step for step in document["steps"]}

        self.assertEqual(document["keep_alive"]["subcommand"], "renew")
        self.assertIn("claim-lost", document["stops"])
        for note in ("outline-note", "outline-revised-note"):
            self.assertIs(steps[note]["mutates"], True, note)


if __name__ == "__main__":
    unittest.main()
