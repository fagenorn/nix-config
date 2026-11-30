"""Branch tests of the `look` procedure's recovery from a branch behind its base: the sync outside any lock, the wait on
a pending read of a behind branch, a third behind pending read, a conflict and a changes answer after the base moved.
Each is replayed in this process.

`engine_core.replay` walks the shipped `look` procedure over prepared `entered` and `outcome` events (`events_of` in
`tests/engine_look_support.py`): the core grades each decide step with the real `GRADERS` itself (`look-answer` grades
the changes answer here), and the action it takes next, with the transitions it took, is what each test reads. The
module's coverage judges the steps (`JUDGED`) from those transitions, so the replays walk every step it names (`create`
in the first replay, which finds no pull request).

The tallies that decide the branches run here through `landing.main` with the argument list the shipped step's own `in`
names (`step_argv`), over a `LedgerMaker` look run under a temporary `HOME`: `landing pending` under `unsettled` and
`pending` (the verdicts `wait`, `wait`, `spent` of a pending read that stalled behind and of two that stalled clean, and
of three that stalled behind) and `landing sync-fixes` under `merge-fixes` (`fix`). The `wait: checks` the shipped
`gate` step names is what the engine shell emits a `wait_started` event for at each visit (`engine_shell._visit`): the replay
shows the three gate visits, and the whole stubbed delivery of `tests/test_engine_stubbed_landing.py` keeps the event
itself. The owner-fix prompt is rendered by `engine_session.render_prompt` from the `StartSession` the replay hands.

Commands whose branch has a step-level test elsewhere are not run again: `probe`, `merge-of` and `fixed` in
`tests/test_landing.py`, the look-answer grader in `tests/test_engine_graders.py`, the answer read in
`tests/test_look_approval.py`, the claim renewal in `tests/test_forge_claim.py`. The route the engine's shell takes
between the steps (result storage, launch counting) stays with the whole stubbed deliveries of
`tests/test_engine_look.py` and `tests/test_engine_look_moves.py`."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_session
from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from tests.engine_look_support import FIRST_READ, HEAD, LOOK, PLACED, WORKTREE, edges_of, events_of, replayed, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.land_ledger_support import LedgerMaker
from tests.test_landing import ISSUE, SLUG, lock_main

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "presync", "merge-of", "resolve", "merge-review", "merge-fixes", "merge-fix",
          "merge-fixed", "merge-rereview", "unsettled", "stalled", "pending", "reverify")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

PR = 7
H2, H3 = "b" * 40, "c" * 40  # the head of the owner's fix, then the head after the sync that followed it
WORDS = "greet in French too"
FINDING = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
NEEDED = ("answer", "needed", {"verdict": "needed", "pr": PR, "head": HEAD})
MERGED = {"merge_commit": "d" * 40, "head": HEAD}  # what `merge-of` reports for a merge that needs a review
CALLED = {"items": [{"end": "done"}]}  # what the `reverify` call step reports for its one child
# a look run's steps from the prepare of a worktree to its pull request: the base of a sync, then the published head
PUBLISH = FIRST_READ[2:]
READ = [("gate", "green"), ("required", "green")]
SYNCED = [("presync", "done"), ("merge-of", "clean")]
LOOKED = ("looked", "open", {**PLACED, "pr": PR, "head": HEAD})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], LookSyncTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], LookSyncTest)


def in_order(edges: list[tuple[str, str]], *expected: tuple[str, str]) -> None:
    at = 0
    for edge in expected:
        assert edge in edges[at:], f"{edge} not after position {at} of {edges}"
        at = edges.index(edge, at) + 1


class LookSyncTest(LedgerMaker, unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        self.root = self.run_of("deliver")
        self.look = self.run_of("look", parent=self.root)
        self.call(self.root, self.look)
        self.seen: dict[str, int] = {}

    def replay(self, *steps: tuple) -> engine_core.Replay:
        result = replayed(*steps)
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: STEPS.record({("look", step) for step in reached}))
        return result

    def sessions(self, *steps: tuple) -> list[tuple[str, int]]:
        return [(action.step, action.visit) for action in self.actions(*steps) if isinstance(action, StartSession)]

    def actions(self, *steps: tuple) -> list[engine_core.Action]:
        """The action the core takes after each prefix of `steps`."""
        return [replayed(*steps[:length]).action for length in range(1, len(steps) + 1)]

    def command(self, step: str) -> tuple[int, dict]:
        """`landing` as the shipped `step` of the look procedure names it, over the delivery's ledger."""
        return lock_main(self, *step_argv(LOOK, step, {
            "run.repo_root": "/r", "run.issue": ISSUE, "run.repo": SLUG, "run.holder": f"host-a/{self.root.name}"}))

    def recorded(self, *steps: tuple) -> None:
        """The visits of `steps` in the look run's ledger, as the engine would have written them."""
        for step, outcome, *result in steps:
            self.seen[step] = self.seen.get(step, 0) + 1
            self.visit(self.look, step, self.seen[step], outcome, result[0] if result else {})

    def pending_reads(self, *stalls: tuple[str, str]) -> list[str]:
        """The verdicts `landing pending` answers to the look run after each read of `stalls`, the `(probe outcome,
        step)` of each: a pending gate, the stall probe's outcome, and the pending step the probe's edge names."""
        verdicts = []
        for probe, step in stalls:
            self.recorded(("gate", "pending"), ("stalled", probe))
            status, answer = self.command(step)
            self.assertEqual((status, answer.keys()), (0, {"verdict"}), answer)
            verdicts.append(answer["verdict"])
            self.recorded((step, answer["verdict"]))
        return verdicts

    def test_a_branch_behind_in_the_look_is_synced_outside_any_lock_and_reverified(self):
        steps = [FIRST_READ[0], FIRST_READ[1], *PUBLISH[:4], ("find-pull", "absent"), ("create", "ok"),
                 ("opened", "open", {"pr": PR}), *READ, ("probe", "behind"), *SYNCED,
                 ("prepare", "unverified"), ("reverify", "done", CALLED), *PUBLISH, *READ, ("probe", "clean"), NEEDED]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "renew"))
        edges = edges_of(result)
        in_order(edges, ("find-pull", "absent"), ("create", "ok"), ("opened", "open"), ("probe", "behind"),
                 ("presync", "done"), ("merge-of", "clean"), ("prepare", "unverified"), ("reverify", "done"),
                 ("probe", "clean"), ("answer", "needed"))
        self.assertNotIn("lock", {step for step, _ in edges})
        self.assertEqual(self.sessions(*steps), [("presync", 1)])

    def test_a_pending_read_on_a_behind_branch_spends_a_wait_before_the_sync(self):
        verdicts = self.pending_reads(("behind", "unsettled"), ("clean", "pending"), ("clean", "pending"))

        self.assertEqual(verdicts, ["wait", "wait", "spent"])
        read = [("gate", "pending"), ("stalled", "clean")]
        steps = [*FIRST_READ, ("gate", "pending"), ("stalled", "behind"), ("unsettled", verdicts[0]), *SYNCED,
                 *PUBLISH, *read, ("pending", verdicts[1]), *read,
                 ("pending", verdicts[2])]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("checks-pending", "retry", "renew"))
        edges = edges_of(result)
        in_order(edges, ("gate", "pending"), ("stalled", "behind"), ("unsettled", "wait"), ("presync", "done"),
                 ("pending", "wait"), ("pending", "spent"))
        self.assertEqual((edges.count(("stalled", "clean")), edges.count(("gate", "pending"))), (2, 3))
        self.assertEqual({step["id"]: step.get("wait") for step in LOOK["steps"]}["gate"], "checks")
        gates = [action.visit for action in self.actions(*steps)
                 if isinstance(action, RunCommand) and action.step == "gate"]
        self.assertEqual(sorted(set(gates)), [1, 2, 3])  # each visit of the gate emits one `wait_started` event
        self.assertEqual(self.sessions(*steps), [("presync", 1)])

    def test_a_third_pending_read_of_a_behind_branch_spends_the_bound_and_stops_with_no_third_sync(self):
        verdicts = self.pending_reads(("behind", "unsettled"), ("behind", "unsettled"), ("behind", "unsettled"))

        self.assertEqual(verdicts, ["wait", "wait", "spent"])
        sync = [("gate", "pending"), ("stalled", "behind")]
        resynced = [*SYNCED, *PUBLISH]
        steps = [*FIRST_READ, *sync, ("unsettled", verdicts[0]), *resynced, *sync, ("unsettled", verdicts[1]),
                 *resynced, *sync, ("unsettled", verdicts[2])]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("checks-pending", "retry", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges.count(("gate", "pending")), 3)
        self.assertEqual(edges.count(("stalled", "behind")), 3)
        self.assertEqual(edges[-3:], [("gate", "pending"), ("stalled", "behind"), ("unsettled", "spent")])
        self.assertEqual(self.sessions(*steps), [("presync", 1), ("presync", 2)])

    def test_a_conflict_in_the_look_is_resolved_reviewed_fixed_and_rereviewed(self):
        up_to_fixes = [FIRST_READ[0], FIRST_READ[1], *PUBLISH, *READ, ("probe", "conflicted"),
                       ("presync", "conflicted"), ("resolve", "done"), ("merge-of", "review", MERGED),
                       ("merge-review", "findings", {"verdict": "findings", "findings": [FINDING]})]
        self.recorded(*up_to_fixes[2:])
        status, answer = self.command("merge-fixes")
        self.assertEqual((status, answer), (0, {"verdict": "fix"}))
        committed = {"status": "done", "start_head": HEAD, "commit": H2, "tests": ["checks/check_greet.py"],
                     "notes": "fixed", "declines": []}
        steps = [*up_to_fixes, ("merge-fixes", answer["verdict"]), ("merge-fix", "done", committed),
                 ("merge-fixed", "committed"), ("merge-rereview", "pass", {"verdict": "pass", "findings": []}),
                 ("prepare", "unverified"), ("reverify", "done", CALLED)]

        result = self.replay(*steps)

        self.assertEqual((result.action.step, type(result.action)), ("prepare", RunCommand))
        in_order(edges_of(result), ("probe", "conflicted"), ("presync", "conflicted"), ("resolve", "done"),
                 ("merge-of", "review"), ("merge-review", "findings"), ("merge-fixes", "fix"),
                 ("merge-fix", "done"), ("merge-fixed", "committed"), ("merge-rereview", "pass"),
                 ("reverify", "done"))
        self.assertEqual(self.sessions(*steps), [("presync", 1), ("resolve", 1), ("merge-review", 1),
                                                 ("merge-fix", 1), ("merge-rereview", 1)])

    def test_a_changes_answer_after_the_base_moved_is_fixed_before_any_sync(self):
        fixed = ("owner-fix", "done", {"status": "done", "start_head": HEAD, "commit": H2,
                                       "tests": ["checks/check_greet.py"], "notes": "greeted in French"})
        asked = [("renew", "renewed"), LOOKED, ("reread", "needed", {"answer": "changes", "words": WORDS})]
        published = [("prepare", "ready", WORKTREE), ("expect", "clean", {"head": H2}), ("push", "ok"),
                     ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
                     ("opened", "open", {"pr": PR}), *READ]
        resynced = [("probe", "behind"), ("presync", "done"), ("merge-of", "clean"),
                    ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": H3}), ("push", "ok"),
                    ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
                    ("opened", "open", {"pr": PR}), *READ, ("probe", "clean")]
        steps = [*asked, fixed, ("owner-fixed", "committed"),
                 ("owner-review", "pass", {"verdict": "pass", "findings": []}), *published, *resynced, NEEDED]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "renew"))
        edges = edges_of(result)
        in_order(edges, ("reread", "needed"), ("reasked", "changes"), ("owner-fix", "done"), ("probe", "behind"),
                 ("presync", "done"))
        self.assertNotIn("create", {step for step, _ in edges})
        self.assertIn(("find-pull", "open"), edges)
        sessions = self.sessions(*steps)
        self.assertEqual([key for key, _ in sessions].count("presync"), 1)
        self.assertLess([key for key, _ in sessions].index("owner-fix"),
                        [key for key, _ in sessions].index("presync"))
        owner_fix = [action for action in self.actions(*asked) if isinstance(action, StartSession)][0]
        self.assertEqual(owner_fix.step, "owner-fix")
        prompt = engine_session.render_prompt((PROCEDURES / owner_fix.prompt).read_text("utf-8"), owner_fix.args)
        self.assertIn(WORDS, prompt)
        answering = self.replay(*steps[:-1]).action
        self.assertEqual((answering.step, dict(answering.args)["expect.head"]), ("answer", H3))


if __name__ == "__main__":
    unittest.main()
