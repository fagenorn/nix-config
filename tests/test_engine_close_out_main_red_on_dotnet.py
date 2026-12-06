"""The close-out's `main-run` step (issue 1999, ADR-delivery-033): a red push run of the merge commit is reported at once.

The first case is one whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`): `main`'s
check runs are given per read, green for the landing's own reading of `main` and red for the read of the merge commit's
push run after the merge, and the delivery ends at stop `close-main-red`, which names the failing check and the merge
commit and re-enters `closing`, with the close-out stopped before it removed the worktree or released the claim. A second whole delivery stops there too, is refused an `--answer` at that declared stop (issue 2365) and closes out on a plain continue. The other cases walk the shipped
`close-out` procedure in this process over prepared outcomes (`tests/engine_route_walk.py`), with the step's answers
run at step level over a fake forge: a green push run, and one still pending at the bound, continue to `measures`.
"""

from __future__ import annotations

import argparse
import json
import sys
import unittest
from unittest import mock

from agent_tools.delivery import closing, engine_rounds, landing
from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import Done, Stop
from agent_tools.system import forge_api
from tests.engine_close_out_support import CloseOut
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_moved_support import MAIN_GREEN, MAIN_RED
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import CLOSE_OUT_INPUTS, HEAD, MERGE, READ, CloseOutWalk, edges_of, reported
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_check import load
from tests.test_landing import SLUG

TIER = "integration"  # the first case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=("main-run",))
CHECK = "Fixture Checks"
PUSH_RUNS = ["api", "--paginate", "--slurp", f"repos/{SLUG}/commits/{MERGE}/check-runs?per_page=100"]


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


class MainRedAfterMergeTest(CloseOut):
    def test_a_merge_whose_push_run_on_main_is_red_stops_the_merging_run_main_red_naming_the_failing_checks(self):
        run = self.stubbed(main_runs=[MAIN_GREEN, MAIN_RED])

        self.finish(run, "close-main-red", "owner-decision")

        merge = run.pulls()[0]["mergeCommit"]["oid"]
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        child = self.child(run, "close-out")
        walk = run.transitions(child)
        self.assertEqual(walk[:2], [("read", "merged"), ("main-run", "red")])
        self.assertEqual(walk[-1], ("main-run", "red"))
        stored = self.stored(child, "main-run")
        self.assertEqual((stored["verdict"], stored["failing"], stored["commit"]), ("red", [CHECK], merge))
        reached = [e for e in run.events(child) if e["event"] == "stop_reached"][-1]
        self.assertEqual((reached["step"], reached["stop"]), ("main-run", "main-red"))
        sentence = engine_rounds.named_sentence(reached["named"])
        self.assertIn(CHECK, sentence)
        self.assertIn(merge, sentence)
        self.assertTrue(run.worktree_path.exists())  # the close-out stopped before it removed anything
        self.assertEqual(len(run.claims()), 1)

    def test_an_answer_at_the_close_main_red_stop_is_refused_and_a_plain_continue_closes_out(self):
        reads = 5  # a whole delivery reads main 5 times before it stops there: 1 by the landing, 4 by the close-out's main-run
        run = self.stubbed(main_runs=[MAIN_GREEN] + [MAIN_RED] * (reads - 1) + [MAIN_GREEN])

        line = self.finish(run, "close-main-red", "owner-decision")

        root = run.runs()[0]
        self.assertEqual(
            json.loads(run.pulls_state.read_text("utf-8"))["main_reads"],
            reads,
            "main_runs must stay red through every read before close-main-red",
        )
        self.assertIs(line.get("answerable"), False)
        reached = [e for e in run.events(root) if e["event"] == "stop_reached"][-1]
        self.assertEqual(reached["stop"], "close-main-red")
        self.assertIs(reached["answerable"], False)
        before = (root / "events.jsonl").read_bytes()
        (run.tmp / "answer.txt").write_text("Merge it anyway.\n", encoding="utf-8")

        refused = run.deliver(answer=run.tmp / "answer.txt")

        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("takes no answer", refused.stderr)
        self.assertEqual((root / "events.jsonl").read_bytes(), before)

        self.finish(run, "done")

        self.assertEqual(json.loads(run.pulls_state.read_text("utf-8"))["main_reads"], reads + 1)
        events = run.events(root)
        continued = [e for e in events if e["event"] == "run_continued"]
        self.assertEqual([e["step"] for e in continued], ["closing"])
        self.assertFalse(any("answer" in e for e in continued))
        self.assertFalse(any(e["event"] == "answer_unread" for e in events))
        self.assertEqual(run.transitions(root)[-1], ("closing", "done"))
        walk = run.transitions(self.child(run, "close-out", last=True))
        self.assertEqual(walk[:2], [("read", "merged"), ("main-run", "green")])
        self.assertEqual(run.forge.issue()["state"], "closed")
        self.assertEqual(run.claims(), [])
        self.assertFalse(run.worktree_path.exists())


class MainRunStepsTest(CloseOutWalk):
    def setUp(self):
        self.forge = ForgeWorld(self)
        self.forge.answer_in_process(forge_api)
        self.enterContext(mock.patch.object(landing, "_resolve", return_value={
            "bindings": {"vcs": {"merge": {"required_checks": [CHECK]}}}}))
        self.sleeps: list[float] = []
        self.enterContext(mock.patch.object(landing, "sleep", self.sleeps.append))
        # no commit after the merge commit has a run: the reading of `main` the red answer consults stays red
        self.enterContext(mock.patch.object(landing, "main_red", return_value={"verdict": "red"}))

    def answer(self, *runs: dict) -> dict:
        """What `closing main-run` answers over a forge that lists `runs` as the merge commit's check runs."""
        self.forge.respond_json("gh", PUSH_RUNS, [{"total_count": len(runs), "check_runs": list(runs)}])
        return closing.main_run(argparse.Namespace(repo_root="/r", repo=SLUG, integration_branch="main",
                                                   merge_commit=MERGE))

    def test_a_red_push_run_names_the_failing_checks_and_the_merge_commit_and_stops_main_red(self):
        red = self.answer(*MAIN_RED)

        self.assertEqual((red["verdict"], red["failing"], red["commit"]), ("red", [CHECK], MERGE))
        replay = self.close_out(reported("read", "merged", READ), reported("main-run", "red", red))

        self.assertEqual(replay.action, Stop("main-red", "owner-decision", "read"))
        self.assertEqual(edges_of(replay), [("read", "merged"), ("main-run", "red")])

    def test_a_post_merge_main_red_stop_of_every_delivery_procedure_re_enters_at_closing_not_at_verification(self):
        for name in ("deliver", "default", "outline"):
            with self.subTest(name):
                procedure = load(PROCEDURES, name)
                closing_step = next(step for step in procedure["steps"] if step["id"] == "closing")
                stop = closing_step["on"]["main-red"]
                self.assertEqual(procedure["stops"][stop]["reenter"], "closing")
                self.assertNotEqual(stop, "main-red")  # the landing's own stop re-enters at verification

    def test_the_continue_of_a_post_merge_main_red_stop_runs_the_close_out_again_and_ends_done_once_main_is_green(self):
        stopped = self.deliver_to_closing(reported("closing", "main-red", self.ended("main-red")))
        self.assertEqual((stopped.action.need, stopped.action.reenter), ("owner-decision", "closing"))
        entry = engine_core.reentry(load(PROCEDURES, "deliver"), CLOSE_OUT_INPUTS,
                                    self.events_to_closing() + reported("closing", "main-red", self.ended("main-red")),
                                    HEAD)
        self.assertEqual((entry.step, entry.visit), ("closing", 1))
        cut = [reported("closing", "main-red", self.ended("main-red")),
               [{"type": "continued", "step": entry.step, "visit": entry.visit}]]
        continued = self.deliver_to_closing(*cut, reported("closing", "done", self.ended("done")))
        self.assertEqual(continued.action, Done())
        self.assertNotIn("verification", [step for step, _ in edges_of(continued)[-3:]])

    def test_a_green_push_run_and_one_still_pending_at_the_bound_go_on_to_measures(self):
        green = self.answer(*MAIN_GREEN)
        self.assertEqual((green["verdict"], self.sleeps), ("green", []))

        running = {**MAIN_GREEN[0], "status": "in_progress", "conclusion": None, "completed_at": None}
        with mock.patch.object(landing, "monotonic", side_effect=[0.0, 1.0, closing.MAIN_RUN_BOUND_SECONDS]):
            pending = self.answer(running)
        self.assertEqual((pending["verdict"], self.sleeps), ("pending", [landing.CHECK_POLL_SECONDS]))

        for outcome, result in (("green", green), ("pending", pending)):
            with self.subTest(outcome):
                replay = self.close_out(reported("read", "merged", READ), reported("main-run", outcome, result),
                                        reported("measures", "none", {"verdict": "none", "asked": []}))
                self.assertEqual(edges_of(replay)[:3], [("read", "merged"), ("main-run", outcome), ("measures", "none")])


if __name__ == "__main__":
    unittest.main()
