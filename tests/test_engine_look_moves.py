"""Branch tests of the shipped `look` and `deliver` procedures around the owner's first look: a marked delivery goes
from its verification through the look gate to the look and stops at `awaiting-look`, a changes answer after a failure
was fixed verifies the owner's fix afresh, and the bound of the look and land loop: four base moves after approvals each
stop at `awaiting-look` (the pictures re-shot differ) and the last head still merges, and a base move after an approval
whose pictures re-shoot identical lands with no second stop. Each is replayed in this process.

`engine_core.replay` walks a shipped procedure over prepared `entered` and `outcome` events (`Replayed` in
`tests/engine_look_support.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads. A continue is the `continued` event of the step
`engine_core.reentry` names. The module's coverage judges the `look` steps (`JUDGED`) from those transitions: a step it
names is walked here and run at step level elsewhere (`landing`'s commands in `tests/test_landing.py`, the look-answer and
look-reviewed graders in `tests/test_engine_graders.py`, the answer read in `tests/test_look_approval.py`, the claim
renewal in `dotnet/Claims.Tests`). The look's own verification is `verify_rounds`' window, which starts after a look
run that made an owner fix (`tests/test_verify_rounds.py`); a continue that finds the base moved reads the same published
head as one that finds it still (`LookedTest`). One case runs the look's `answer` step (`look-approval status`) and the
land attempt's `recheck` step (`landing held`) as the shipped steps name them, over one fake forge, with the real
`look_approval.read_status`: an approval kept over clean merges of main holds at the merge for both."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, landing, look_approval, look_marker
from agent_tools.delivery.engine_core import Done, RunCall, RunCommand, Stop
from agent_tools.system import forge_api
from tests.engine_look_support import (DELIVERED, FIRST_READ, HEAD, HOLDER, LOOK, PICTURELESS, PLACED, PUBLISHED, WORKTREE,
    Replayed, command_argv, edges_of, ended, events_of)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.land_lock_child import ScriptedChild, install
from tests.test_landing import ISSUE, OTHER, SHA, SLUG, lock_line
from tests.test_look_approval import CONSOLE, PAGE, cmp, comment

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "prepare", "expect", "pushed", "find-pull", "opened", "published", "probe",
          "answer", "keep", "reread", "rekeep", "reasked", "standing", "reshoot", "rematched", "kept", "owner-fix",
          "owner-fixed", "owner-review", "owner-graded", "rematch")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

DELIVER = json.loads((PROCEDURES / "deliver.json").read_text("utf-8"))
PR = 7
H2 = "b" * 40
WORDS = "greet in French too"
AWAITING = Stop("awaiting-look", "owner-look", "looking")
PROBED = [("probe", "clean")]  # the branch is current with its base: the look is asked for next, with no check read before it
FIXED = ("owner-fix", "done", {"status": "done", "start_head": HEAD, "commit": H2, "tests": ["checks/check_greet.py"],
                               "notes": "greeted in French"})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class LookMovesTest(LedgerMaker, Replayed):
    steps = STEPS

    def test_a_marked_delivery_goes_through_the_look_gate_to_the_look_and_stops_at_awaiting_look(self):
        walked = self.walk("deliver", *DELIVERED)

        self.assertEqual((walked.action.step, walked.action.procedure), ("looking", "look"))
        self.assertEqual(edges_of(walked)[-2:], [("verification", "done"), ("look-gate", "marked")])
        stopped = self.walk("deliver", *DELIVERED, ("looking", "awaiting-look", ended("awaiting-look")))
        self.assertEqual(stopped.action, AWAITING)
        asked = [*FIRST_READ[:6], ("find-pull", "absent"), ("create", "ok"), ("opened", "open", {"pr": PR}), PUBLISHED, *PROBED]

        answering = self.walk("look", *asked)

        self.assertEqual((answering.action.step, dict(answering.action.args)["expect.head"]), ("answer", HEAD))
        result = self.walk("look", *asked, ("answer", "needed", {"verdict": "needed", "pr": PR, "head": HEAD}),
                           ("keep", "needed", PICTURELESS), ("shoot-ready", "none"))
        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "look-answered"))
        self.assertEqual({step for step, _ in edges_of(result)},
                         {"look-answered", "renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened",
                          "published", "probe", "answer", "keep", "shoot-ready"})
        self.assertEqual(self.sessions("look", *asked), [])
        # the look has no `landing lock` step; that it takes no lock at all is asserted over the forge by
        # `lock_refs() == {}` in `test_engine_look_on_dotnet`
        self.assertNotIn(("landing", "lock"), {(step.get("command"), step.get("subcommand")) for step in LOOK["steps"]})

    def test_a_first_look_whose_pictures_are_shot_is_rematched_and_asked_again_at_awaiting_look(self):
        first = [*FIRST_READ[:6], ("find-pull", "absent"), ("create", "ok"), ("opened", "open", {"pr": PR}), PUBLISHED, *PROBED,
                 ("answer", "needed", {"verdict": "needed", "pr": PR, "head": HEAD}),
                 ("keep", "needed", {"states": "stopped-runs,desk-rows"}), ("shoot-ready", "ready")]
        shot = {"look": {"head": HEAD, "pictures": [{"kind": "before", "path": "/run/look/b.png"}]}}

        shooting = self.walk("look", *first)
        rematching = self.walk("look", *first, ("shoot", "shot", shot))
        walked = self.walk("look", *first, ("shoot", "shot", shot), ("rematch", "asked", {"verdict": "asked", **shot}))

        self.assertEqual((shooting.action.step, dict(shooting.action.args)["keep.states"]),
                         ("shoot", "stopped-runs,desk-rows"))
        self.assertEqual(rematching.action.step, "rematch")
        self.assertEqual(walked.action, Stop("awaiting-look", "owner-look", "look-answered"))
        self.in_order(edges_of(walked), ("keep", "needed"), ("shoot-ready", "ready"), ("shoot", "shot"), ("rematch", "asked"))

    def test_a_changes_answer_after_verify_rounds_fixed_a_failure_verifies_the_look_fix_afresh(self):
        looked = ("looked", "open", {**PLACED, "pr": PR, "head": HEAD})
        fixing = [("renew", "renewed"), looked, ("reread", "needed", {"answer": "changes", "words": WORDS}),
                  ("rekeep", "needed", PICTURELESS), FIXED,
                  ("owner-fixed", "committed"), ("owner-review", "pass", {"verdict": "pass", "findings": []}),
                  ("prepare", "unverified"), ("reverify", "done", ended("done")),
                  ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": H2}), ("push", "ok"),
                  ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
                  ("opened", "open", {"pr": PR}), PUBLISHED, *PROBED,
                  ("answer", "needed", {"verdict": "needed", "pr": PR, "head": H2}), ("keep", "needed", PICTURELESS), ("shoot-ready", "none")]

        result = self.walk("look", *fixing)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "look-answered"))
        edges = edges_of(result)
        self.in_order(edges, ("owner-fixed", "committed"), ("owner-graded", "clear"), ("prepare", "unverified"),
                      ("reverify", "done"), ("prepare", "ready"), ("push", "ok"), ("answer", "needed"))
        self.assertEqual(self.sessions("look", *fixing), [("owner-fix", 1), ("owner-review", 1)])

    def test_a_base_move_after_an_approval_whose_pictures_reshoot_identical_lands_with_no_second_stop(self):
        events = events_of([*DELIVERED, ("looking", "awaiting-look", ended("awaiting-look"))])
        events = self.continued(events)
        events += events_of([("looking", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}),
                             ("landing", "awaiting-look", ended("awaiting-look"))])
        # the sync changed a picture fixture, so `held` could not carry the approval: the look runs again, no stop
        self.assertEqual(self.replayed(events).action.step, "looking")
        looked = ("looked", "open", {**PLACED, "pr": PR, "head": H2})
        shot = {"look": {"head": H2, "pictures": [{"kind": "before", "path": "/run/look/b.png"}]}}
        rematch = [("renew", "renewed"), looked, ("reread", "needed", {"answer": None, "words": None}),
                   ("rekeep", "needed", {"states": "stopped-runs,desk-rows"}), ("standing", "clear"),
                   ("reshoot-ready", "ready"), ("reshoot", "shot", shot), ("rematched", "carried", {"verdict": "carried", **shot}), ("kept", "clear")]

        reshooting = self.walk("look", *rematch[:6])
        self.assertEqual((reshooting.action.step, dict(reshooting.action.args)["rekeep.states"]),
                         ("reshoot", "stopped-runs,desk-rows"))
        walked = self.walk("look", *rematch)

        self.assertEqual(walked.action, Done())
        self.in_order(edges_of(walked), ("reread", "needed"), ("rekeep", "needed"), ("reasked", "unanswered"),
                      ("standing", "clear"), ("reshoot-ready", "ready"), ("reshoot", "shot"), ("rematched", "carried"), ("kept", "clear"))
        self.assertNotIn("awaiting-look", {step for step, _ in edges_of(walked)})
        events += events_of([("looking", "done", ended("done"))])
        self.assertEqual(self.replayed(events).action.step, "land-gate")
        events += events_of([("land-gate", "free", {"verdict": "free"})])
        self.assertEqual(self.replayed(events).action.step, "landing")
        events += events_of([("landing", "done", ended("done"))])
        self.assertEqual(self.replayed(events).action.step, "closing")
        events += events_of([("closing", "done", ended("done"))])
        result = self.replayed(events)
        self.assertEqual(result.action, Done())
        with self.subTest("the pictures differ"):
            asked = self.walk("look", *rematch[:-2], ("rematched", "asked", {"verdict": "asked", **shot}))
            self.assertEqual(asked.action, Stop("awaiting-look", "owner-look", "look-answered"))

    def test_a_kept_approval_over_clean_merges_of_main_reaches_the_merge_with_no_look_stop(self):
        h1, h2, main_commit, base, fork = SHA, OTHER, "7" * 40, "4" * 40, "e" * 40
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        install(self, ScriptedChild({"acquire": lock_line("already_held", h2, pr=PR)}))  # the lock child is a .NET row
        # the owner approved h1 and no carry line was written; the pull request is at h2, a merge of main into h1
        forge.comment_store(SLUG, ISSUE, [comment(5, look_marker.approval_body(ISSUE, PR, h1, "approved", "m1"))],
                            labels=[])
        marked = "## Acceptance criteria\n\n- [ ] [human] before merge: the page at 390 px \u2014 measured: the owner\n"
        forge.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], {"number": ISSUE, "body": marked})
        forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls/{PR}"],
                           {"number": PR, "state": "open", "base": {"ref": "main"}, "head": {"sha": h2}})
        forge.respond_json("gh", ["api", f"repos/{SLUG}/branches/main"], {"name": "main", "commit": {"sha": base}})
        other = "python/agent_tools/console/other.html"  # a look file that main changed, not one of the pull request's own
        served = {f"contents/.github/look-files.json?ref={base}": CONSOLE,
                  f"compare/{base}...{h1}": cmp([PAGE], commits=[(h1, [fork])]),
                  f"compare/{h1}...{h2}": cmp([other]), f"compare/{h1}...{main_commit}": cmp([other]),
                  f"compare/{base}...{h2}": cmp(commits=[(h1, [fork]), (h2, [h1, main_commit])]),
                  f"compare/{main_commit}...{h2}": cmp([PAGE]), f"compare/{main_commit}...{h1}": cmp([PAGE])}
        for path, value in served.items():
            forge.respond_json("gh", ["api", f"repos/{SLUG}/{path}"], value)
        root = self.run_of("deliver")
        self.call(root, self.run_of("look", parent=root), 1)  # the delivery has a look run: it is marked
        land = self.run_of("land", parent=root)
        self.call(root, land, 2)
        attempt = self.run_of("land-attempt", parent=land)
        self.call(land, attempt)
        for visit, sha in enumerate((h1, h2), 1):
            self.visit(attempt, "lock", visit, "held", {"verdict": "held", "lock": {"lock_sha": sha}})
        holder = {**HOLDER, "holder": f"host-a/{root.name}", "repo": SLUG, "issue": str(ISSUE)}

        asked = [FIRST_READ[0], FIRST_READ[1], FIRST_READ[2], ("expect", "clean", {"head": h2}), *FIRST_READ[4:6],
                 ("find-pull", "absent"), ("create", "ok"), ("opened", "open", {"pr": PR}), PUBLISHED, *PROBED]
        reading = self.walk("look", *asked, holder=holder).action
        self.assertEqual(reading.step, "answer")
        status, read = self.ran(look_approval.main, reading)
        self.assertEqual((status, read["verdict"], read["answer"], read["kept_from"]), (0, "approved", "approved", h1), read)
        looked = self.walk("look", *asked, ("answer", read["verdict"], read), holder=holder)
        self.assertEqual(looked.action, Done())
        self.assertNotIn("awaiting-look", {step for step, _ in edges_of(looked)})

        again = [("expect", "clean", {"head": h2}), ("push", "ok"), ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}),
                 ("refresh", "unchanged"), ("opened", "open", {"pr": PR})]
        walked = [("renew", "renewed"), ("prepare", "ready", {**WORKTREE, "head": h1}), ("settled", "unmerged"), *again,
                  ("undraft", "already"), ("probe", "clean"), ("gate", "green"), ("main", "green"), ("lock", "held"),
                  ("fresh", "forced"), ("sync-unlock", "released"), ("lock-sync", "done"), ("merge-of", "clean"), *again,
                  ("undraft", "already"), ("probe", "clean"), ("gate", "green"), ("main", "green"), ("lock", "held"),
                  ("fresh", "clean"), ("head", "pushed")]
        rechecking = engine_core.replay(self.document("land-attempt"), holder, events_of(walked)).action
        self.assertEqual(rechecking.step, "recheck")
        status, held = self.ran(landing.main, rechecking)
        self.assertEqual((status, held["verdict"], held["pr"], held["head"]), (0, "held", PR, h2), held)
        merging = engine_core.replay(self.document("land-attempt"), holder,
                                     events_of([*walked, ("recheck", held["verdict"], held)]))

        self.assertEqual(merging.action.step, "merge-pr")
        self.assertEqual(dict(merging.action.args)["expect.head"], h2)
        self.assertIn(("recheck", "held"), edges_of(merging))
        self.assertNotIn("awaiting-look", {step for step, _ in edges_of(merging)})

    def ran(self, main, action: RunCommand) -> tuple[int, dict]:
        """`main` run with the arguments the replay's `action` builds, as the engine would run its command: its exit
        status and the one JSON line it prints."""
        out = StringIO()
        with redirect_stdout(out):
            status = main(command_argv(action))
        return status, json.loads(out.getvalue())

    def test_four_base_moves_after_approvals_each_stop_at_awaiting_look_and_the_last_head_still_merges(self):
        """The look the land hands back asks again each time its pictures differ: the bound on the look and land loop
        is spent at the third move, and its stop asks the owner at awaiting-look; a continue starts the look again, so
        a busy base never leaves the delivery at a stop that cannot merge."""
        events = events_of([*DELIVERED, ("looking", "awaiting-look", ended("awaiting-look"))])
        self.assertEqual(engine_core.replay(DELIVER, HOLDER, events).action, AWAITING)
        bounds = []

        for _ in range(4):  # an approval of the head, then a base move: the land hands the new head back
            events = self.continued(events)
            self.assertEqual(self.replayed(events).action.step, "looking")
            events += events_of([("looking", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}),
                                 ("landing", "awaiting-look", ended("awaiting-look"))])
            if isinstance(self.replayed(events).action, RunCall):  # the look asks the owner about the new head
                self.assertEqual(self.replayed(events).action.step, "looking")
                events += events_of([("looking", "awaiting-look", ended("awaiting-look"))])
            result = self.replayed(events)
            self.assertEqual(result.action, AWAITING)
            bounds.append(edges_of(result)[-1])

        self.assertEqual(bounds, [("looking", "awaiting-look"), ("looking", "awaiting-look"),
                                  ("looking", "exhausted"), ("looking", "exhausted")])
        events = self.continued(events)  # the owner approves the last head and the base has not moved again
        events += events_of([("looking", "done", ended("done"))])
        self.assertEqual(self.replayed(events).action.step, "land-gate")
        events += events_of([("land-gate", "free", {"verdict": "free"})])
        self.assertEqual(self.replayed(events).action.step, "landing")
        events += events_of([("landing", "done", ended("done"))])
        self.assertEqual(self.replayed(events).action.step, "closing")
        events += events_of([("closing", "done", ended("done"))])
        self.assertEqual(self.replayed(events).action, Done())

    def replayed(self, events: list[dict]) -> engine_core.Replay:
        return engine_core.replay(DELIVER, HOLDER, events)

    def continued(self, events: list[dict]) -> list[dict]:
        """`events` and the `continued` event of the step the delivery re-enters at its stop."""
        where = engine_core.reentry(DELIVER, HOLDER, events)
        self.assertEqual(where.step, "looking")
        return [*events, {"type": "continued", "step": where.step, "visit": where.visit}]


if __name__ == "__main__":
    unittest.main()
