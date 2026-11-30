"""Branch tests of the hand-back between the shipped `land` and `look` procedures: a base move after an approval hands
the new head back to `awaiting-look` with no lock held, the approval of the head land moved merges it and a changes
answer for that head is fixed. Each is replayed in this process.

`engine_core.replay` walks a shipped procedure (`land-attempt`, `land`, `deliver`, `look`) over prepared `entered` and
`outcome` events: the core grades each decide step with the real `GRADERS` itself, and the action it takes next, with
the transitions it took, is what each test reads. The module's coverage judges the `look` steps (`JUDGED`) from those
transitions: a step it names is walked here and run at step level elsewhere (`landing`'s commands in
`tests/test_landing.py`, the look-answer and look-reviewed graders in `tests/test_engine_graders.py`, the answer read in
`tests/test_look_approval.py`, the claim renewal in `tests/test_forge_claim.py`). The one command with no step-level
test of its branch, `landing held` over an approval of an earlier head, runs here through `landing.main` with the
argument list the shipped `recheck` step's own `in` names, over the fake forge and the real `look_approval.read_status`;
it needs no repository, so the module is `fast`. The route the engine's shell takes between the steps (result
storage, launch counting, the kept run) stays with the whole stubbed deliveries of `tests/test_engine_look.py` and
`tests/test_engine_look_moves.py`."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, look_marker
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_core import Done, RunCommand, StartSession, Stop
from agent_tools.system import forge_api
from agent_tools.system.siblings import sibling_argv
from tests.engine_look_support import ASKED, PLACED, WORKTREE, edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_landing import ISSUE, OTHER, SHA, SLUG, lock_main, register_lock
from tests.test_look_approval import CONSOLE, PAGE, cmp, comment

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "prepare", "expect", "pushed", "find-pull", "opened", "gate", "required", "probe",
          "answer", "reread", "reasked", "owner-fix", "owner-fixed", "owner-review", "owner-graded")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

H1, H2, H3 = SHA, OTHER, "3" * 40  # the approved head, the head land moved it to, the head the owner's fix made
BASE, FORK = "4" * 40, "e" * 40
PR = 12
WORDS = "greet in French too"
HOLDER = {"holder": "h", "issue": "1", "repo": "o/r", "repo_root": "/r"}
MARKED = ("## Acceptance criteria\n\n- [ ] [human] before merge: the settings page at 390 px"
          " — measured: the owner, on the console\n")
OPENED = ("opened", "open", {"pr": PR})
LOOKED = ("looked", "open", {**PLACED, "pr": PR, "head": H2})
FIXED = ("owner-fix", "done", {"status": "done", "start_head": H2, "commit": H3, "tests": ["checks/check_greet.py"],
                               "notes": "greeted in French"})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def ended(end: str, **returned) -> dict:
    """What a `call` step reports for one child that ended `end`."""
    return {"items": [{"end": end}], **returned}


def published(head: str) -> list[tuple]:
    """A run's steps from `expect` to the pull request it opened at `head`."""
    return [("expect", "clean", {"head": head}), ("push", "ok"), ("pushed", "pushed"),
            ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"), OPENED]


def read_at(head: str) -> list[tuple]:
    """The look's checks read of the published `head`, up to its answer."""
    return [*published(head), ("gate", "green"), ("required", "green"), ("probe", "clean")]


class Replayed(unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def walk(self, procedure: str, *steps: tuple) -> engine_core.Replay:
        """The shipped `procedure` replayed over `(step, outcome[, result])` triples, each an entered and an outcome
        event: the action the core takes next and the transitions it took. A decide step is no triple."""
        events: list[dict] = []
        for step, outcome, *result in steps:
            events += [{"type": "entered", "step": step},
                       {"type": "outcome", "step": step, "outcome": outcome,
                        **({"result": result[0]} if result else {})}]
        document = json.loads((PROCEDURES / f"{procedure}.json").read_text("utf-8"))
        result = engine_core.replay(document, HOLDER, events)
        if procedure == "look":
            reached = {step for step, _ in edges_of(result)}
            self.addCleanup(lambda: STEPS.record({("look", step) for step in reached}))
        return result

    def sessions(self, procedure: str, *steps: tuple) -> list[tuple[str, int]]:
        """The `StartSession` actions the core takes along `steps`: the action after each prefix of them."""
        actions = [self.walk(procedure, *steps[:length]).action for length in range(1, len(steps) + 1)]
        return [(action.step, action.visit) for action in actions if isinstance(action, StartSession)]


class LookLandTest(LedgerMaker, Replayed):
    def held(self, approved: str) -> tuple[int, dict]:
        """`landing held` at head h2 of a marked delivery, run as the shipped `recheck` step names it, over the fake
        forge: the issue carries a look marker, the owner's trusted approval is of `approved`, the pull request is at
        h2 and the look read is the real `look_approval.read_status`. Where it needs a carry read, a look file
        changed between h1 and h2."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        register_lock(forge, H2, {H2: PR})
        forge.comment_store(SLUG, ISSUE, [comment(5, look_marker.approval_body(ISSUE, PR, approved, "approved", "m1"))])
        forge.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], {"number": ISSUE, "body": MARKED})
        forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls/{PR}"],
                           {"number": PR, "base": {"ref": "main"}, "head": {"sha": H2}})
        forge.respond_json("gh", ["api", f"repos/{SLUG}/branches/main"], {"name": "main", "commit": {"sha": BASE}})
        for path, value in ((f"contents/.github/look-files.json?ref={BASE}", CONSOLE),
                            (f"compare/{BASE}...{H1}", cmp([PAGE], commits=[(H1, [FORK])])),
                            (f"compare/{H1}...{H2}", cmp([PAGE])),
                            (f"compare/{BASE}...{H2}", cmp(commits=[(H1, [FORK]), (H2, [H1])]))):
            forge.respond_json("gh", ["api", f"repos/{SLUG}/{path}"], value)
        root = self.run_of("deliver")
        self.call(root, self.run_of("look", parent=root), 1)  # the delivery has a look run: it is marked
        land = self.run_of("land", parent=root)
        self.call(root, land, 2)
        self.call(land, self.run_of("land-attempt", parent=land))
        return lock_main(self, *self.recheck_argv(f"host-a/{root.name}"))

    def recheck_argv(self, holder: str) -> list[str]:
        """The arguments of the shipped land-attempt `recheck` step, built from its `in` list."""
        spec = {step["id"]: step for step in json.loads(
            (PROCEDURES / "land-attempt.json").read_text("utf-8"))["steps"]}["recheck"]
        values = {"run.repo": SLUG, "prepare.integration_branch": "main", "expect.head": H2, "run.holder": holder,
                  "run.issue": ISSUE, "opened.pr": PR}
        table = CommandTable(PLATFORM_MODULES, {}, "unused")
        invocation = table.invocation(spec["command"], spec["subcommand"],
                                      [(path, values[path]) for path in spec["in"]])
        return list(invocation.argv[len(sibling_argv(PLATFORM_MODULES[spec["command"]])):])

    def test_a_base_move_after_the_approval_hands_the_new_head_back_to_awaiting_look_with_no_lock_held(self):
        status, answer = self.held(H1)  # the owner approved h1; the pull request is at h2

        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "look", PR, H2), answer)
        self.assertEqual(answer["lock"]["verdict"], "already_held")
        again = [*published(H2), ("probe", "clean"), ("gate", "green"), ("lock", "held")]
        attempt = [("renew", "renewed"), ("prepare", "ready", {**WORKTREE, "head": H1}), ("settled", "unmerged"),
                   *published(H1), ("probe", "clean"), ("gate", "green"), ("lock", "held"), ("fresh", "forced"),
                   ("lock-sync", "done"), ("merge-of", "clean"), *again, ("fresh", "clean"), ("head", "pushed"),
                   ("recheck", "look")]

        result = self.walk("land-attempt", *attempt)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "renew"))
        edges = edges_of(result)
        for edge in (("fresh", "forced"), ("lock-sync", "done"), ("merge-of", "clean"), ("fresh", "clean"),
                     ("recheck", "look")):
            self.assertIn(edge, edges)
        self.assertLess(edges.index(("fresh", "forced")), edges.index(("lock-sync", "done")))
        self.assertLess(edges.index(("lock-sync", "done")), edges.index(("recheck", "look")))
        self.assertNotIn("merge-pr", {step for step, _ in edges})
        self.assertEqual(self.sessions("land-attempt", *attempt), [("lock-sync", 1)])

        landed = [("attempt", "awaiting-look", ended("awaiting-look"))]
        released = self.walk("land", *landed)

        self.assertIsInstance(released.action, RunCommand)
        self.assertEqual(released.action.step, "release")
        self.assertEqual(dict(released.action.args)["attempt.items"], [{"end": "awaiting-look"}])
        stopped = self.walk("land", *landed, ("release", "awaiting-look"))
        self.assertEqual(stopped.action, Stop("awaiting-look", "owner-look", "attempt"))
        self.assertEqual(edges_of(stopped), [("attempt", "awaiting-look"), ("release", "awaiting-look")])

        delivery = [("start", "done", ended("done", details="d", merged_refs=[], branch="b", worktree_path="/w")),
                    ("issue", "read", {"body": MARKED, "marked": True, "lane_paths": {}}),
                    ("plan-preflight", "clear", {"issue_text": "t", "worktree_path": "/w", "branch": "b",
                                                 "integration_branch": "main", "routed": [], "route_detail": ""}),
                    ("plan", "planned", {"task_numbers": [1]}), ("plan-read", "read", {"text": "p", "digest": "d"}),
                    ("plan-review", "pass", {"verdict": "pass", "findings": []}),
                    ("plan-note", "posted"), ("direct-lane", "done", ended("done")),
                    ("verification", "done", ended("done")), ("looking", "done", ended("done")),
                    ("landing", "awaiting-look", ended("awaiting-look")),
                    ("looking", "awaiting-look", ended("awaiting-look"))]

        handed = self.walk("deliver", *delivery)

        self.assertEqual(handed.action, Stop("awaiting-look", "owner-look", "looking"))
        self.assertEqual(edges_of(handed)[-2:], [("landing", "awaiting-look"), ("looking", "awaiting-look")])
        self.assertEqual(self.walk("deliver", *delivery[:-1]).action.step, "looking")

        asked = [("renew", "renewed"), ("looked", "first", PLACED), ("prepare", "unverified"),
                 ("reverify", "done", ended("done")), ("prepare", "ready", WORKTREE), *read_at(H2)]

        answering = self.walk("look", *asked)

        self.assertEqual((answering.action.step, dict(answering.action.args)["expect.head"]), ("answer", H2))
        needed = [*asked, ("answer", "needed", {"verdict": "needed", "pr": PR, "head": H2})]
        result = self.walk("look", *needed)
        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "renew"))
        edges = edges_of(result)
        position = -1
        for edge in (("looked", "first"), ("prepare", "unverified"), ("reverify", "done"), ("prepare", "ready"),
                     ("gate", "green"), ("required", "green"), ("probe", "clean"), ("answer", "needed")):
            self.assertIn(edge, edges[position + 1:], f"{edge} not after position {position} of {edges}")
            position = edges.index(edge, position + 1)
        self.assertEqual(self.sessions("look", *needed), [])

        asking = [("renew", "renewed"), LOOKED, ("reread", "needed", {"answer": None, "words": None})]

        continued = self.walk("look", *asking)

        self.assertEqual(continued.action, Stop("awaiting-look", "owner-look", "renew"))
        self.assertEqual(edges_of(continued), ASKED)
        self.assertEqual(self.sessions("look", *asking), [])

    def test_held_merges_the_head_the_owner_approved_and_hands_back_one_nobody_approved(self):
        status, answer = self.held(H2)

        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "held", PR, H2), answer)

        status, answer = self.held(H1)

        self.assertEqual((status, answer["verdict"], answer["head"]), (0, "look", H2), answer)

    def test_approving_the_head_that_moved_in_land_merges_it_at_the_first_continue(self):
        approved = [("renew", "renewed"), LOOKED, ("reread", "approved", {"answer": "approved", "words": None})]

        result = self.walk("look", *approved)

        self.assertEqual(result.action, Done())
        self.assertEqual(edges_of(result), [("renew", "renewed"), ("looked", "open"), ("reread", "approved")])
        self.assertEqual(self.sessions("look", *approved), [])

    def test_a_changes_answer_for_the_head_that_moved_in_land_is_fixed_at_the_first_continue(self):
        fixing = [("renew", "renewed"), LOOKED, ("reread", "needed", {"answer": "changes", "words": WORDS}), FIXED,
                  ("owner-fixed", "committed"),
                  ("owner-review", "pass", {"verdict": "pass", "findings": []}),
                  ("prepare", "ready", WORKTREE), *read_at(H3)]
        asked = [*fixing, ("answer", "needed", {"verdict": "needed", "pr": PR, "head": H3})]

        result = self.walk("look", *asked)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges[:3], [("renew", "renewed"), ("looked", "open"), ("reread", "needed")])
        self.assertEqual(edges[3:7], [("reasked", "changes"), ("owner-fix", "done"), ("owner-fixed", "committed"),
                                      ("owner-review", "pass")])
        self.assertEqual(edges[7], ("owner-graded", "clear"))
        self.assertEqual(self.sessions("look", *asked), [("owner-fix", 1), ("owner-review", 1)])
        self.assertEqual(dict(self.walk("look", *fixing).action.args)["expect.head"], H3)


if __name__ == "__main__":
    unittest.main()
