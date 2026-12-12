"""Branch tests of the `look` procedure's recovery from a branch behind its base: the sync outside any lock, the wait on
a pending read of a behind branch, a third behind pending read, a conflict and a changes answer after the base moved.
Each is replayed in this process.

`engine_core.replay` walks the shipped `look` procedure over prepared `entered` and `outcome` events (`events_of` in
`tests/engine_look_support.py`): the core grades each decide step with the real `GRADERS` itself (`look-answer` grades
the changes answer here), and the action it takes next, with the transitions it took, is what each test reads. The
module's coverage judges the steps (`JUDGED`) from those transitions, so the replays walk every step it names (`create`
in the first replay, which finds no pull request).

The commands that decide the branches run here, each over everything the replay has walked so far: `landing pending` and
`landing sync-fixes` through `landing.main` with the argument list the shipped step's own `in` names (`step_argv`), over
a `LedgerMaker` look run under a temporary `HOME` that holds every step of the walk, the sync and the publication
between two reads included (`landing pending` under `unsettled` and `pending`: the verdicts `wait`, `wait`, `spent` of a
pending read that stalled behind and of two that stalled clean, and of three that stalled behind; `landing sync-fixes`
under `merge-fixes`: `fix`), and `look-approval status` as the `answer` step names it, over the fake forge and the head
the sync produced (the `changes` answer was posted at the head before it, so the answer for the new head is `needed`
with no answer). The `wait: checks` the shipped `gate` step names is what the engine shell emits a `wait_started` event
for at each visit: `engine_shell._visit` runs here for each gate visit the replay hands, and the events it wrote are
counted. The owner-fix prompt is rendered by `engine_session.render_prompt` from the `StartSession` the replay hands.

Commands whose branch has a step-level test elsewhere are not run again: `probe`, `merge-of` and `fixed` in
`tests/test_landing.py`, the look-answer grader in `tests/test_engine_graders.py`, the answer read in
`tests/test_look_approval.py`, the claim renewal in `dotnet/Claims.Tests`. The route the engine's shell takes
between the steps (result storage, launch counting) stays with the whole stubbed deliveries of
`tests/test_engine_look_on_dotnet.py` and `tests/test_engine_look_moves.py`."""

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

from agent_tools.delivery import engine_commands, engine_core, engine_ledger, engine_session, engine_shell, look_approval
from agent_tools.delivery import look_marker
from agent_tools.delivery.engine_core import RunCommand, StartSession, Stop
from agent_tools.delivery import landing
from agent_tools.system import forge_api
from tests.engine_look_support import (FIRST_READ, HEAD, LOOK, PICTURELESS, PLACED, WORKTREE, edges_of, in_order,
    replayed, sessions_along, step_argv)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_landing import CHECKS_VIEW, ISSUE, SLUG, lock_main
from tests.test_look_approval import BODY, comment

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "reread", "reasked", "standing", "kept", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "presync", "merge-of", "resolve", "merge-review", "merge-fixes", "merge-fix",
          "merge-fixed", "merge-rereview", "unsettled", "stalled", "pending", "reverify")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

PR = 7
H2, H3 = "b" * 40, "c" * 40  # the head of the owner's fix, then the head after the sync that followed it
WORDS = "greet in French too"
FINDING = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
SHOT = ("shoot-ready", "none")  # the look shot at the stop: this project declares no screenshot
NEEDED = ("answer", "needed", {"verdict": "needed", "pr": PR, "head": HEAD})
KEEP = ("keep", "needed", PICTURELESS)  # the carry that finds nothing to keep before the shoot
REKEEP = ("rekeep", "needed", PICTURELESS)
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
        self.walked: list[tuple] = []

    def replay(self, *steps: tuple) -> engine_core.Replay:
        result = replayed(*steps)
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: STEPS.record({("look", step) for step in reached}))
        return result

    def actions(self, *steps: tuple) -> list[engine_core.Action]:
        """The action the core takes after each prefix of `steps`."""
        return [replayed(*steps[:length]).action for length in range(1, len(steps) + 1)]

    def command(self, step: str) -> tuple[int, dict]:
        """`landing` as the shipped `step` of the look procedure names it, over the delivery's ledger."""
        return lock_main(self, *step_argv(LOOK, step, {
            "run.repo_root": "/r", "run.issue": ISSUE, "run.repo": SLUG, "run.holder": f"host-a/{self.root.name}"}))

    def recorded(self, *steps: tuple) -> None:
        """The visits of `steps` in the look run's ledger, as the engine would have written them; `walked` keeps them,
        the steps the replay is given."""
        self.walked += steps
        for step, outcome, *result in steps:
            self.seen[step] = self.seen.get(step, 0) + 1
            self.visit(self.look, step, self.seen[step], outcome, result[0] if result else {})

    def verdict(self, step: str) -> str:
        """The verdict the tally command `step` answers over everything walked so far, recorded as its visit: the core
        hands that step next after the whole of the run's steps (the sync and the publication between two reads
        included), and the ledger holds all of them."""
        handed = replayed(*self.walked).action
        self.assertEqual((type(handed), handed.step), (RunCommand, step))
        status, answer = self.command(step)
        self.assertEqual((status, answer.keys()), (0, {"verdict"}), answer)
        self.recorded((step, answer["verdict"]))
        return answer["verdict"]

    def announced_waits(self, *steps: tuple) -> int:
        """The `wait_started` events the engine's shell (`engine_shell._visit`) writes for every visit of a step that
        declares a `wait`, along the visits the core hands over `steps`; the command it runs answers `pending`."""
        specs = {step["id"]: step for step in LOOK["steps"]}
        shell = self.run_of("look", parent=self.root)
        ran = engine_commands.Ran("pending", {}, 0, 0.0)
        with (mock.patch.object(engine_commands, "run", return_value=ran),
              mock.patch.object(engine_shell, "_guard", return_value=object()),
              mock.patch.object(engine_shell, "_forward")):
            for action in self.actions(*steps):
                if isinstance(action, RunCommand) and specs[action.step].get("wait"):
                    engine_shell._visit(shell, mock.Mock(), specs[action.step], action, lambda: False)
        return [event["event"] for event in engine_ledger.replay(shell / "events.jsonl")].count("wait_started")

    def test_a_branch_behind_in_the_look_is_synced_outside_any_lock_and_reverified(self):
        steps = [FIRST_READ[0], FIRST_READ[1], *PUBLISH[:4], ("find-pull", "absent"), ("create", "ok"),
                 ("opened", "open", {"pr": PR}), *READ, ("probe", "behind"), *SYNCED,
                 ("prepare", "unverified"), ("reverify", "done", CALLED), *PUBLISH, *READ, ("probe", "clean"), NEEDED, KEEP, SHOT]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "look-answered"))
        edges = edges_of(result)
        in_order(edges, ("find-pull", "absent"), ("create", "ok"), ("opened", "open"), ("probe", "behind"),
                 ("presync", "done"), ("merge-of", "clean"), ("prepare", "unverified"), ("reverify", "done"),
                 ("probe", "clean"), ("answer", "needed"), ("keep", "needed"), ("shoot-ready", "none"))
        self.assertNotIn("lock", {step for step, _ in edges})
        # no lock ref is left: no look step runs `landing lock`, the one command that takes the land lock
        self.assertEqual([step["id"] for step in LOOK["steps"] if step.get("subcommand") in ("lock", "relock")], [])
        self.assertEqual(sessions_along(replayed, *steps), [("presync", 1)])

    def test_a_conflicting_pull_request_is_synced_before_the_look_is_asked_for_or_carried(self):
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": HEAD, "mergeable": "CONFLICTING", "statusCheckRollup": []})
        self.enterContext(mock.patch.object(landing, "_resolve", return_value={"bindings": {"vcs": {"merge": {}}}}))
        self.enterContext(mock.patch.object(landing, "sleep", side_effect=AssertionError("slept")))
        gate = step_argv(LOOK, "gate", {"run.repo_root": "/r", "run.repo": SLUG, "opened.pr": PR, "expect.head": HEAD})
        standing = step_argv(LOOK, "standing", {"run.repo": SLUG, "looked.pr": PR, "looked.head": HEAD})
        kept = step_argv(LOOK, "kept", {"run.repo": SLUG, "looked.pr": PR, "looked.head": HEAD})

        # both reads, run in process at the shipped steps' arguments, answer conflicted
        self.assertEqual(lock_main(self, *gate), (0, {"verdict": "conflicted"}))
        self.assertEqual(lock_main(self, *standing), (0, {"verdict": "conflicted"}))
        self.assertEqual(lock_main(self, *kept), (0, {"verdict": "conflicted"}))

        # a first look: the gate hands the sync before any `answer` visit
        first = self.replay(*FIRST_READ, ("gate", "conflicted"))
        self.assertEqual((type(first.action), first.action.step, first.action.visit), (StartSession, "presync", 1))
        self.assertNotIn("answer", {step for step, _ in edges_of(first)})

        # a carried look is handed the first look's chain, not the stop
        asked = [("renew", "renewed"), LOOKED, ("reread", "needed", {"answer": None, "words": None}),
                 REKEEP, ("standing", "conflicted")]
        carried = self.replay(*asked)
        in_order(edges_of(carried), ("reread", "needed"), ("reasked", "unanswered"), ("standing", "conflicted"))
        self.assertEqual((type(carried.action), carried.action.step), (RunCommand, "prepare"))

        # a carried approval is held to the same read: the approved look goes to sync, not to done
        approved = self.replay(("renew", "renewed"), LOOKED, ("reread", "approved", {"answer": "approved", "words": None}),
                               ("kept", "conflicted"))
        in_order(edges_of(approved), ("reread", "approved"), ("kept", "conflicted"))
        self.assertEqual((type(approved.action), approved.action.step), (RunCommand, "prepare"))

        # walked on, it reaches the sync with every input the core needs
        walk = [*asked, ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": HEAD}), ("push", "ok"),
                ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
                ("opened", "open", {"pr": PR}), ("gate", "conflicted")]
        result = self.replay(*walk)
        self.assertEqual((type(result.action), result.action.step, result.action.visit), (StartSession, "presync", 1))
        self.assertEqual(sessions_along(replayed, *walk), [("presync", 1)])

    def test_a_pending_read_on_a_behind_branch_spends_a_wait_before_the_sync(self):
        read = [("gate", "pending"), ("stalled", "clean")]
        self.recorded(*FIRST_READ, ("gate", "pending"), ("stalled", "behind"))
        verdicts = [self.verdict("unsettled")]
        self.recorded(*SYNCED, *PUBLISH, *read)
        verdicts.append(self.verdict("pending"))
        self.recorded(*read)
        verdicts.append(self.verdict("pending"))
        steps = self.walked

        self.assertEqual(verdicts, ["wait", "wait", "spent"])
        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("checks-pending", "retry", "look-answered"))
        edges = edges_of(result)
        in_order(edges, ("gate", "pending"), ("stalled", "behind"), ("unsettled", "wait"), ("presync", "done"),
                 ("pending", "wait"), ("pending", "spent"))
        self.assertEqual((edges.count(("stalled", "clean")), edges.count(("gate", "pending"))), (2, 3))
        self.assertEqual({step["id"]: step.get("wait") for step in LOOK["steps"]}["gate"], "checks")
        self.assertEqual(self.announced_waits(*steps), 3)  # one `wait_started` for each of the gate's three visits
        self.assertEqual(sessions_along(replayed, *steps), [("presync", 1)])

    def test_a_third_pending_read_of_a_behind_branch_spends_the_bound_and_stops_with_no_third_sync(self):
        sync = [("gate", "pending"), ("stalled", "behind")]
        resynced = [*SYNCED, *PUBLISH]
        self.recorded(*FIRST_READ, *sync)
        verdicts = [self.verdict("unsettled")]
        self.recorded(*resynced, *sync)
        verdicts.append(self.verdict("unsettled"))
        self.recorded(*resynced, *sync)
        verdicts.append(self.verdict("unsettled"))
        steps = self.walked

        self.assertEqual(verdicts, ["wait", "wait", "spent"])
        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("checks-pending", "retry", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges.count(("gate", "pending")), 3)
        self.assertEqual(edges.count(("stalled", "behind")), 3)
        self.assertEqual(edges[-3:], [("gate", "pending"), ("stalled", "behind"), ("unsettled", "spent")])
        self.assertEqual(self.announced_waits(*steps), 3)
        self.assertEqual(sessions_along(replayed, *steps), [("presync", 1), ("presync", 2)])

    def test_a_conflict_in_the_look_is_resolved_reviewed_fixed_and_rereviewed(self):
        self.recorded(FIRST_READ[0], FIRST_READ[1], *PUBLISH, *READ, ("probe", "conflicted"),
                      ("presync", "conflicted"), ("resolve", "done"), ("merge-of", "review", MERGED),
                      ("merge-review", "findings", {"verdict": "findings", "findings": [FINDING]}))
        self.assertEqual(self.verdict("merge-fixes"), "fix")
        committed = {"status": "done", "start_head": HEAD, "commit": H2, "tests": ["checks/check_greet.py"],
                     "notes": "fixed", "declines": []}
        steps = [*self.walked, ("merge-fix", "done", committed),
                 ("merge-fixed", "committed"), ("merge-rereview", "pass", {"verdict": "pass", "findings": []}),
                 ("prepare", "unverified"), ("reverify", "done", CALLED), *PUBLISH, *READ, ("probe", "clean"), NEEDED, KEEP, SHOT]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "look-answered"))
        in_order(edges_of(result), ("probe", "conflicted"), ("presync", "conflicted"), ("resolve", "done"),
                 ("merge-of", "review"), ("merge-review", "findings"), ("merge-fixes", "fix"),
                 ("merge-fix", "done"), ("merge-fixed", "committed"), ("merge-rereview", "pass"),
                 ("reverify", "done"), ("push", "ok"), ("pushed", "pushed"), ("probe", "clean"), ("answer", "needed"), ("keep", "needed"), ("shoot-ready", "none"))
        self.assertEqual(sessions_along(replayed, *steps), [("presync", 1), ("resolve", 1), ("merge-review", 1),
                                                            ("merge-fix", 1), ("merge-rereview", 1)])

    def answered(self, handed: engine_core.Action, **posted) -> dict:
        """What `look-approval status` answers as the shipped `answer` step names it, over a fake forge whose issue is
        marked and holds one `changes` answer posted at `HEAD`."""
        args = dict(handed.args)
        repo, issue = args["run.repo"], int(args["run.issue"])
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        asked = look_marker.approval_body(issue, PR, HEAD, "changes", "m2", words=WORDS)
        forge.comment_store(repo, issue, [comment(5, asked)])
        forge.respond_json("gh", ["api", f"repos/{repo}/issues/{issue}"], {"number": issue, "body": BODY})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = look_approval.main(step_argv(LOOK, "answer", args))
        self.assertEqual(status, 0, out.getvalue())
        return json.loads(out.getvalue())

    def test_a_changes_answer_after_the_base_moved_is_fixed_before_any_sync(self):
        fixed = ("owner-fix", "done", {"status": "done", "start_head": HEAD, "commit": H2,
                                       "tests": ["checks/check_greet.py"], "notes": "greeted in French"})
        asked = [("renew", "renewed"), LOOKED, ("reread", "needed", {"answer": "changes", "words": WORDS}), REKEEP]
        published = [("prepare", "ready", WORKTREE), ("expect", "clean", {"head": H2}), ("push", "ok"),
                     ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
                     ("opened", "open", {"pr": PR}), *READ]
        resynced = [("probe", "behind"), ("presync", "done"), ("merge-of", "clean"),
                    ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": H3}), ("push", "ok"),
                    ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
                    ("opened", "open", {"pr": PR}), *READ, ("probe", "clean")]
        before_answer = [*asked, fixed, ("owner-fixed", "committed"),
                         ("owner-review", "pass", {"verdict": "pass", "findings": []}), *published, *resynced]
        answering = self.replay(*before_answer).action
        self.assertEqual((type(answering), answering.step, dict(answering.args)["expect.head"]),
                         (RunCommand, "answer", H3))
        answer = self.answered(answering)  # the real command, over the head the sync produced, not the one asked at
        steps = [*before_answer, ("answer", answer["verdict"], answer), KEEP, SHOT]

        result = self.replay(*steps)

        self.assertEqual((answer["verdict"], answer["head"], answer["answer"]), ("needed", H3, None))
        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "look-answered"))
        edges = edges_of(result)
        in_order(edges, ("reread", "needed"), ("reasked", "changes"), ("owner-fix", "done"), ("probe", "behind"),
                 ("presync", "done"), ("answer", "needed"), ("keep", "needed"), ("shoot-ready", "none"))
        self.assertNotIn("create", {step for step, _ in edges})  # the one pull request is found, never opened again
        self.assertEqual(edges.count(("find-pull", "open")), 2)
        # each publication checks the new head against the remote: the owner's fix, then the sync's merge, neither the
        # head the answer was asked at
        published_heads = [dict(action.args)["expect.head"] for action in self.actions(*before_answer)
                           if isinstance(action, RunCommand) and action.step == "pushed"]
        self.assertEqual(published_heads, [H2, H3])
        sessions = sessions_along(replayed, *steps)
        self.assertEqual([key for key, _ in sessions].count("presync"), 1)
        self.assertLess([key for key, _ in sessions].index("owner-fix"),
                        [key for key, _ in sessions].index("presync"))
        owner_fix = [action for action in self.actions(*asked) if isinstance(action, StartSession)][0]
        self.assertEqual(owner_fix.step, "owner-fix")
        prompt = engine_session.render_prompt((PROCEDURES / owner_fix.prompt).read_text("utf-8"), owner_fix.args)
        self.assertIn(WORDS, prompt)


if __name__ == "__main__":
    unittest.main()
