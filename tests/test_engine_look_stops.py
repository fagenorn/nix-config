"""Branch tests of the stops of the shipped `look` procedure before and around the owner's first answer: a third sync,
three pending waits, a forge-required check that never reported, a head moved on the pull request, a wordless answer, a
fix that commits nothing and a fix whose review finds something. Each is replayed in this process.

`engine_core.replay` walks the shipped `look` procedure over prepared `entered` and `outcome` events (`replayed` in
`tests/engine_look_support.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads. The module's coverage judges the steps (`JUDGED`) from those
transitions: a step it names is walked here and run at step level elsewhere (`landing`'s commands in
`tests/test_landing.py`, the look-answer grader in `tests/test_engine_graders.py`, the answer read in
`tests/test_look_approval.py`, the claim renewal in `dotnet/Claims.Tests`). The one command with no step-level
test of its branch, `landing pending` over a look run of a required check that never reported, runs here through
`landing.main` with the argument list the shipped step's own `in` names, over a `LedgerMaker` run; the whole stubbed
delivery of `tests/test_engine_look_on_dotnet.py` keeps the one walk of the route."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, landing
from agent_tools.delivery.engine_core import StartSession, Stop
from agent_tools.system import forge_api
from tests.engine_land_replay import H1, document, published
from tests.engine_look_support import (FIRST_READ, HEAD, HOLDER, LOOK, PICTURELESS, PLACED, WORKTREE, edges_of,
    events_of, replayed, sessions_along, step_argv)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_landing import CHECKS_VIEW, SLUG, lock_main

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "prepare", "expect", "pushed", "find-pull", "opened", "gate", "required", "probe",
          "stalled", "pending", "presync", "merge-of", "reread", "reasked", "owner-fix", "owner-fixed")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

PR = 7
LOOKED = ("looked", "open", {**PLACED, "pr": PR, "head": HEAD})
WORDS = "greet in French too"
FINDING = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
UNCHANGED = ("owner-fix", "done", {"status": "done", "start_head": HEAD, "commit": HEAD, "tests": [],
                                   "notes": "nothing to change"})
COMMITTED = ("owner-fix", "done", {"status": "done", "start_head": HEAD, "commit": "b" * 40,
                                   "tests": ["checks/check_greet.py"], "notes": "greeted in French"})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def reread(answer: str, words: str | None) -> tuple:
    return "reread", "needed", {"answer": answer, "words": words}


REKEEP = ("rekeep", "needed", PICTURELESS)


class Replayed(unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def replay(self, *steps: tuple) -> engine_core.Replay:
        result = replayed(*steps)
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: STEPS.record({("look", step) for step in reached}))
        return result

    def sessions(self, *steps: tuple) -> list[tuple[str, int]]:
        return sessions_along(replayed, *steps)


class LookStopsTest(LedgerMaker, Replayed):
    def test_a_third_sync_in_the_look_stops_sync_contention(self):
        again = [*FIRST_READ[2:], ("gate", "green"), ("required", "green"), ("probe", "behind")]
        synced = [("presync", "done"), ("merge-of", "clean")]
        steps = [*FIRST_READ[:2], *again, *synced, *again, *synced, *again]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("sync-contention", "retry", "look-answered"))
        self.assertEqual(self.sessions(*steps), [("presync", 1), ("presync", 2)])
        self.assertEqual(edges_of(result).count(("probe", "behind")), 3)
        self.assertEqual(edges_of(result)[-2:], [("probe", "behind"), ("presync", "exhausted")])

    def test_three_pending_reads_spend_the_bound_and_stop_checks_pending_before_any_answer(self):
        """The `spent` of `pending` is the verdict of the `landing pending` command that
        `test_a_forge_required_check_that_never_reported_keeps_the_look_pending` runs for its third read, and the three
        waits of a pending rollup are counted by `test_engine_look_sync`'s replay of a pending read on a behind branch
        (over a look ledger, where `landing pending` answers them); the route from the verdict is the look
        procedure's."""
        read = [("gate", "pending"), ("stalled", "clean")]

        result = self.replay(*FIRST_READ, *read, ("pending", "wait"), *read, ("pending", "wait"), *read,
                             ("pending", "spent"))

        self.assertEqual(result.action, Stop("checks-pending", "retry", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges.count(("gate", "pending")), 3)
        self.assertEqual(edges.count(("stalled", "clean")), 3)
        self.assertEqual(edges.count(("pending", "spent")), 1)
        self.assertNotIn("answer", {step for step, _ in edges})

    def test_a_forge_required_check_that_never_reported_keeps_the_look_pending(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        root = self.run_of("deliver")
        run = self.run_of("look", parent=root)
        self.call(root, run)
        read = [("gate", "green"), ("required", "pending"), ("stalled", "clean")]
        verdicts = []

        for round_ in range(3):
            for step, outcome in read:
                self.visit(run, step, round_ + 1, outcome, {"verdict": outcome})
            status, answer = lock_main(self, *step_argv(LOOK, "pending", {"run.holder": f"host-a/{root.name}"}))
            self.assertEqual((status, answer.keys()), (0, {"verdict"}), answer)
            verdicts.append(answer["verdict"])

        self.assertEqual(verdicts, ["wait", "wait", "spent"])
        result = self.replay(*FIRST_READ, *read, ("pending", verdicts[0]), *read, ("pending", verdicts[1]), *read,
                             ("pending", verdicts[2]))
        self.assertEqual(result.action, Stop("checks-pending", "retry", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges.count(("gate", "green")), 3)
        self.assertEqual(edges.count(("required", "pending")), 3)
        self.assertEqual(edges.count(("stalled", "clean")), 3)
        self.assertEqual(edges.count(("pending", "spent")), 1)
        self.assertNotIn("answer", {step for step, _ in edges})

    def test_a_head_moved_on_the_pull_request_stops_head_moved(self):
        result = self.replay(*FIRST_READ, ("gate", "moved"))

        self.assertEqual(result.action, Stop("head-moved", "owner-decision", "look-answered"))
        self.assertEqual(edges_of(result)[-2:], [("opened", "open"), ("gate", "moved")])

    def test_a_wordless_changes_answer_stops_at_look_with_no_fix_then_a_fix_with_no_commit_stops_at_look_fix(self):
        wordless = [("renew", "renewed"), LOOKED, reread("changes", None), REKEEP]

        result = self.replay(*wordless)

        self.assertEqual(result.action, Stop("look", "owner-decision", "look-answered"))
        self.assertEqual(edges_of(result)[-2:], [("rekeep", "needed"), ("reasked", "wordless")])
        self.assertEqual(self.sessions(*wordless), [])

        fixing = [("renew", "renewed"), LOOKED, reread("changes", WORDS), REKEEP, UNCHANGED, ("owner-fixed", "unchanged")]

        result = self.replay(*fixing)

        self.assertEqual(result.action, Stop("look-fix", "owner-decision", "look-answered"))
        self.assertEqual(edges_of(result)[-3:], [("reasked", "changes"), ("owner-fix", "done"),
                                                 ("owner-fixed", "unchanged")])
        self.assertEqual(self.sessions(*fixing), [("owner-fix", 1)])

    def test_review_findings_on_the_owner_fix_stop_look_fix_review_and_a_continue_publishes_nothing(self):
        findings = ("owner-review", "findings", {"verdict": "findings", "findings": [FINDING]})
        reviewed = [("renew", "renewed"), LOOKED, reread("changes", WORDS), REKEEP, COMMITTED,
                    ("owner-fixed", "committed"), findings]

        result = self.replay(*reviewed)

        self.assertEqual(result.action, Stop("look-fix-review", "owner-decision", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges[-2:], [("owner-fixed", "committed"), ("owner-review", "findings")])
        self.assertNotIn("push", {step for step, _ in edges})
        self.assertEqual(self.sessions(*reviewed), [("owner-fix", 1), ("owner-review", 1)])

        holder = self.rejected_fix_ledger(reviewed)

        status, answer = lock_main(self, *step_argv(LOOK, "looked", {
            "run.repo_root": "/r", "run.issue": 1, "run.repo": SLUG, "run.holder": holder}))

        self.assertEqual((status, answer["verdict"], answer["head"], answer["worktree"], answer["remote"]),
                         (0, "moved", HEAD, COMMITTED[2]["commit"], HEAD), answer)
        moved = self.replay(("renew", "renewed"), ("looked", answer["verdict"], answer))

        self.assertEqual(moved.action, Stop("head-moved", "owner-decision", "look-answered"))
        self.assertEqual(edges_of(moved), [("look-answered", "unanswered"), ("renew", "renewed"), ("looked", "moved")])
        self.assertNotIn("push", {step for step, _ in edges_of(moved)})

    def test_an_owner_answer_over_a_rejected_owner_fix_reviews_it_and_publishes_it_without_head_moved(self):
        h2 = COMMITTED[2]["commit"]
        findings = ("owner-review", "findings", {"verdict": "findings", "findings": [FINDING]})
        holder = self.rejected_fix_ledger([("renew", "renewed"), LOOKED, reread("changes", WORDS), REKEEP, COMMITTED,
                                           ("owner-fixed", "committed"), findings])
        placed = ("answer-placed", "placed", {**PLACED, "head": h2, "base": HEAD, "read": False})
        nothing = ("answer-fix", "done", {"status": "done", "start_head": h2, "commit": h2, "tests": [],
                                          "notes": "the owner's answer needs no change"})
        self.visit_all([placed, nothing])

        status, fixed = lock_main(self, *step_argv(LOOK, "answer-fixed", {
            "run.holder": holder, "answer-placed.worktree_path": "/w", "answer-placed.head": h2,
            "answer-placed.base": HEAD, "answer-placed.integration_branch": "main"}))

        self.assertEqual((status, fixed["verdict"], fixed["commit"]), (0, "committed", h2), fixed)
        self.visit_all([("answer-fixed", "committed", fixed), ("answer-review", "pass", {"verdict": "pass", "findings": []}),
                        ("answer-graded", "clear")])
        status, relooked = lock_main(self, *step_argv(LOOK, "relooked", {
            "run.repo_root": "/r", "run.issue": 1, "run.repo": SLUG, "run.holder": holder,
            "answer-fixed.commit": fixed["commit"]}))

        self.assertEqual((status, relooked["verdict"]), (0, "first"), relooked)
        along = [placed, nothing, ("answer-fixed", "committed", fixed),
                 ("answer-review", "pass", {"verdict": "pass", "findings": []}), ("relooked", "first", relooked),
                 ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": h2}), ("push", "ok")]
        answered = {**HOLDER, "answered": "look-fix-review"}
        publishing = engine_core.replay(LOOK, answered, events_of(along))
        self.assertEqual((publishing.action.step, dict(publishing.action.args)["expect.head"]), ("pushed", h2))

        replay = engine_core.replay(LOOK, answered, events_of([*along, ("pushed", "pushed")]))

        self.assertEqual(replay.action.step, "find-pull")
        self.assertNotIn("head-moved", {outcome for _, outcome in edges_of(replay)})

    def test_a_continue_of_a_run_stopped_at_the_gate_or_a_look_with_a_conflicting_pull_request_reaches_sync(self):
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": H1, "mergeable": "CONFLICTING", "statusCheckRollup": []})
        self.enterContext(mock.patch.object(landing, "_resolve", return_value={"bindings": {"vcs": {"merge": {}}}}))
        self.enterContext(mock.patch.object(landing, "sleep", side_effect=AssertionError("slept")))
        attempt, looked = document("land-attempt"), {"run.repo": SLUG, "looked.pr": PR, "looked.head": H1}
        gate = {"run.repo_root": "/r", "run.repo": SLUG, "opened.pr": PR, "expect.head": H1}

        # both reads, run in process at the shipped steps' arguments, answer conflicted
        answers = [lock_main(self, *step_argv(attempt, "gate", gate)), lock_main(self, *step_argv(LOOK, "gate", gate)),
                   lock_main(self, *step_argv(LOOK, "standing", looked))]
        self.assertEqual(answers, [(0, {"verdict": "conflicted"})] * 3)

        pending = [*published(), ("probe", "clean"), ("gate", "pending")]
        chain = [("prepare", "ready", WORKTREE), ("expect", "clean", {"head": H1}), ("push", "ok"), ("pushed", "pushed"),
                 ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"), ("opened", "open", {"pr": PR}),
                 ("gate", "conflicted")]
        carried = [("renew", "renewed"), ("looked", "open", {**PLACED, "pr": PR, "head": H1}),
                   ("reread", "needed", {"answer": None, "words": None}), REKEEP, ("standing", "conflicted")]
        stopped = {
            "land-attempt at checks-pending": (attempt, [*pending, ("pending", "spent")], "checks-pending",
                                               [*published(), ("probe", "clean"), ("gate", "conflicted")]),
            "land-attempt at a request stop": (attempt, [*pending, ("pending", "error")], "land",
                                               [*published(), ("probe", "clean"), ("gate", "conflicted")]),
            "look at awaiting-look": (LOOK, [("renew", "renewed"), ("looked", "open", {**PLACED, "pr": PR, "head": H1}),
                                             ("reread", "needed", {"answer": None, "words": None}),
                                             REKEEP, ("standing", "clear"), ("reshoot-ready", "none")], "awaiting-look",
                                             [*carried, *chain]),
        }
        for name, (procedure, before, stop, again) in stopped.items():
            with self.subTest(name):
                events = events_of(before)
                earlier = engine_core.replay(procedure, HOLDER, events)
                reenter = "look-answered" if procedure is LOOK else "renew"  # the look's stops re-enter its answer gate
                self.assertEqual(earlier.action, Stop(stop, earlier.action.need, reenter))
                where = engine_core.reentry(procedure, HOLDER, events)
                self.assertEqual(where.step, "renew")  # the claim renewal is the earliest result a continue finds stale
                continued = [*events, {"type": "continued", "step": where.step, "visit": where.visit}]

                result = engine_core.replay(procedure, HOLDER, [*continued, *events_of(again)])

                reached = {step for step, _ in edges_of(result)}
                if procedure is LOOK:
                    self.addCleanup(lambda reached=reached: STEPS.record({("look", step) for step in reached}))
                self.assertIsInstance(result.action, StartSession)
                self.assertEqual((result.action.step, result.action.visit), ("presync", 1))
                self.assertEqual(edges_of(result)[-1], ("gate", "conflicted"))
                self.assertNotEqual(result.action, earlier.action)

    def rejected_fix_ledger(self, reviewed: list[tuple]) -> str:
        """The holder of a delivery whose look run published the pull request at h1, read the look and then ran the
        `reviewed` steps (an owner fix whose review found something), over a fake forge that still has the pull request
        at h1 and a worktree at the fix's commit: the state a continue meets."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.respond_json("gh", ["pr", "view", str(PR), "--repo", SLUG, "--json", "state,headRefOid"],
                           {"state": "OPEN", "headRefOid": HEAD})
        place = {"worktree_path": "/w", "branch": "b", "integration_branch": "main"}
        self.enterContext(mock.patch.object(landing, "placement", return_value=place))
        local = COMMITTED[2]["commit"]
        self.seen: dict[str, int] = {}
        self.enterContext(mock.patch.object(
            landing, "_git", side_effect=lambda root, *args: f"{local}\n" if args[0] == "rev-parse" else ""))
        root = self.run_of("deliver")
        self.look_run = self.run_of("look", parent=root)
        self.call(root, self.look_run)
        read = {"verdict": "needed", "pr": PR, "head": HEAD}
        self.visit_all([("opened", "open", {"pr": PR, "head": HEAD}), ("answer", "needed", read), *reviewed])
        return f"host-a/{root.name}"

    def visit_all(self, steps: list[tuple]) -> None:
        """Append `steps` to the ledger of the look run `rejected_fix_ledger` made, each at its next visit."""
        for step, outcome, *result in steps:
            self.seen[step] = self.seen.get(step, 0) + 1
            self.visit(self.look_run, step, self.seen[step], outcome, result[0] if result else {})


if __name__ == "__main__":
    unittest.main()
