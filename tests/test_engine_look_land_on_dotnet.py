"""Branch tests of the hand-back between the shipped `land` and `look` procedures: a base move after an approval hands
the new head back to `awaiting-look` with no lock held, the approval of the head land moved merges it and a changes
answer for that head is fixed. Each is replayed in this process.

`engine_core.replay` walks a shipped procedure (`land-attempt`, `land`, `deliver`, `look`) over prepared `entered` and
`outcome` events: the core grades each decide step with the real `GRADERS` itself, and the action it takes next, with
the transitions it took, is what each test reads. The module's coverage judges the `look` steps (`JUDGED`) from those
transitions: a step it names is walked here and run at step level elsewhere (`landing`'s commands in
`tests/test_landing.py`, the look-answer and look-reviewed graders in `tests/test_engine_graders.py`, the answer read in
`tests/test_look_approval.py`, the claim renewal in `dotnet/Claims.Tests`). The two commands with no step-level
test of their branch run here through `landing.main` with the argument list the shipped step's own `in` names, over the
fake forge: `landing held` over an approval of an earlier head (and over an approval of the head itself), with the real
`look_approval.read_status`, where `held` carries the approval over a merge of main only under the picture-match line a rematch wrote
for that head, and asks the owner again otherwise, and `landing release` over a two-head lock
ledger; neither needs a repository, so the module is `fast`. The route the engine's shell takes between the steps (result
storage, launch counting, the kept run) stays with the whole stubbed deliveries of `tests/test_engine_look_on_dotnet.py` and
`tests/test_engine_look_moves.py`."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import landing, look_marker
from agent_tools.delivery.engine_core import Done, RunCommand, Stop
from agent_tools.system import forge_api
from tests.engine_look_support import (ASKED, HOLDER, PICTURELESS, PLACED, WORKTREE, Replayed, edges_of, ended,
                                       step_argv)
from tests.engine_plan_fixtures import PLAN_TASK
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_landing import ISSUE, LOCK_REF, OTHER, SHA, SLUG, lock_main, register_lock
from tests.test_look_approval import CONSOLE, PAGE, cmp, comment

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "prepare", "expect", "pushed", "find-pull", "opened", "gate", "required", "probe",
          "answer", "reread", "reasked", "owner-fix", "owner-fixed", "owner-review", "owner-graded")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

H1, H2, H3 = SHA, OTHER, "3" * 40  # the approved head, the head land moved it to, the head the owner's fix made
BASE, FORK = "4" * 40, "e" * 40
PR = 12
WORDS = "greet in French too"
MARKED = ("## Acceptance criteria\n\n- [ ] [human] before merge: the settings page at 390 px"
          " — measured: the owner, on the console\n")
OPENED = ("opened", "open", {"pr": PR})
UNDRAFTED = ("undraft", "already")  # a land attempt finds the pull request open and no draft
LOOKED = ("looked", "open", {**PLACED, "pr": PR, "head": H2})
FIXED = ("owner-fix", "done", {"status": "done", "start_head": H2, "commit": H3, "tests": ["checks/check_greet.py"],
                               "notes": "greeted in French"})


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def published(head: str) -> list[tuple]:
    """A run's steps from `expect` to the pull request it opened at `head`."""
    return [("expect", "clean", {"head": head}), ("push", "ok"), ("pushed", "pushed"),
            ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"), OPENED]


def read_at(head: str) -> list[tuple]:
    """The look's checks read of the published `head`, up to its answer."""
    return [*published(head), ("gate", "green"), ("required", "green"), ("probe", "clean")]


class LookLandTest(LedgerMaker, Replayed):
    steps = STEPS

    def held(self, approved: str, compares: dict | None = None, matched: str | None = None) -> tuple[int, dict]:
        """`landing held` at head h2 of a marked delivery, run as the shipped `recheck` step names it, over the fake
        forge: the issue carries a look marker, the owner's trusted approval is of `approved`, the pull request is at
        h2 and the look read is the real `look_approval.read_status`. Where it needs a carry read, a look file
        changed between h1 and h2. The pull request is open, so a carry is refused by its own rule and never as
        `moved`; `compares` replaces compare answers by their path. `matched` is a picture digest: the approval then
        carries it and a picture-match line of that digest names h1 and h2, as a `rematch` writes it."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(tmp)}))
        self.use_home(tmp)
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        register_lock(forge, H2, {H2: PR})
        seeded = [comment(5, look_marker.approval_body(ISSUE, PR, approved, "approved", "m1", pictures=matched))]
        if matched is not None:
            seeded.append(comment(6, look_marker.carry_body(ISSUE, PR, approved, H2, matched,
                                                            rule=look_marker.PICTURE_MATCH_RULE)))
        forge.comment_store(SLUG, ISSUE, seeded, labels=[])  # the fake forge then posts a comment as a trusted author
        forge.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], {"number": ISSUE, "body": MARKED})
        forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls/{PR}"],
                           {"number": PR, "state": "open", "base": {"ref": "main"}, "head": {"sha": H2}})
        forge.respond_json("gh", ["api", f"repos/{SLUG}/branches/main"], {"name": "main", "commit": {"sha": BASE}})
        served = {f"contents/.github/look-files.json?ref={BASE}": CONSOLE,
                  f"compare/{BASE}...{H1}": cmp([PAGE], commits=[(H1, [FORK])]),
                  f"compare/{H1}...{H2}": cmp([PAGE]),
                  f"compare/{BASE}...{H2}": cmp(commits=[(H1, [FORK]), (H2, [H1])]), **(compares or {})}
        for path, value in served.items():
            forge.respond_json("gh", ["api", f"repos/{SLUG}/{path}"], value)
        root = self.run_of("deliver")
        self.call(root, self.run_of("look", parent=root), 1)  # the delivery has a look run: it is marked
        land = self.run_of("land", parent=root)
        self.call(root, land, 2)
        attempt = self.run_of("land-attempt", parent=land)
        self.call(land, attempt)
        for visit, sha in enumerate((H1, H2), 1):  # the attempt held the lock at h1, then retook it at h2 after the sync
            self.visit(attempt, "lock", visit, "held", {"verdict": "held", "lock": {"lock_sha": sha}})
        self.forge, self.holder = forge, f"host-a/{root.name}"
        return lock_main(self, *step_argv(self.document("land-attempt"), "recheck", {
            "run.repo": SLUG, "prepare.integration_branch": "main", "expect.head": H2, "run.holder": self.holder,
            "run.issue": ISSUE, "opened.pr": PR}))

    def release(self, items: list) -> tuple[int, dict]:
        """`landing release` as the shipped `land` `release` step names it, for the delivery `held` built."""
        self.enterContext(mock.patch.object(landing, "placement", return_value=PLACED))
        return lock_main(self, *step_argv(self.document("land"), "release", {
            "run.repo_root": HOLDER["repo_root"], "run.issue": ISSUE, "run.repo": SLUG, "run.holder": self.holder,
            "attempt.items": json.dumps(items)}))

    def test_a_base_move_after_the_approval_hands_the_new_head_back_to_awaiting_look_with_no_lock_held(self):
        status, answer = self.held(H2)  # the owner approved the head the pull request is at: merge it

        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "held", PR, H2), answer)

        status, answer = self.held(H1)  # the owner approved h1; the pull request is at h2

        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "look", PR, H2), answer)
        self.assertEqual(answer["lock"]["verdict"], "already_held")
        again = [*published(H2), UNDRAFTED, ("probe", "clean"), ("gate", "green"), ("main", "green"), ("lock", "held")]
        attempt = [("renew", "renewed"), ("prepare", "ready", {**WORKTREE, "head": H1}), ("settled", "unmerged"),
                   *published(H1), UNDRAFTED, ("probe", "clean"), ("gate", "green"), ("main", "green"), ("lock", "held"),
                   ("fresh", "forced"),
                   ("sync-unlock", "released"), ("lock-sync", "done"), ("merge-of", "clean"), *again, ("fresh", "clean"), ("head", "pushed"),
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
        items = dict(released.action.args)["attempt.items"]
        self.assertEqual(items, [{"end": "awaiting-look"}])
        self.assertEqual(self.forge.refs()[LOCK_REF], H2)  # the lock the attempt retook at h2 is still held

        status, freed = self.release(items)

        self.assertEqual((status, freed["verdict"]), (0, "awaiting-look"), freed)
        self.assertNotIn(LOCK_REF, self.forge.refs())
        stopped = self.walk("land", *landed, ("release", "awaiting-look"))
        self.assertEqual(stopped.action, Stop("awaiting-look", "owner-look", "attempt"))
        self.assertEqual(edges_of(stopped), [("attempt", "awaiting-look"), ("release", "awaiting-look")])

        delivery = [("start", "done", ended("done", merged_refs=[], branch="b", worktree_path="/w")),
                    ("issue", "read", {"body": MARKED, "marked": True, "lane_paths": {}}),
                    ("plan-preflight", "clear", {"issue_text": "t", "worktree_path": "/w", "branch": "b",
                                                 "integration_branch": "main", "routed": [], "route_detail": ""}),
                    ("plan", "planned", {"task_numbers": [1], "tasks": [PLAN_TASK]}), ("plan-read", "read", {"text": "p", "digest": "d"}),
                    ("plan-review", "pass", {"verdict": "pass", "findings": []}),
                    ("plan-note", "posted"), ("stack-sync-build", "free", {"verdict": "free"}),
                    ("direct-lane", "done", ended("done")),
                    ("stack-sync-verify", "free", {"verdict": "free"}), ("verification", "done", ended("done")), ("looking", "done", ended("done")),
                    ("land-gate", "free", {"verdict": "free"}), ("landing", "awaiting-look", ended("awaiting-look")),
                    ("looking", "awaiting-look", ended("awaiting-look"))]

        handed = self.walk("deliver", *delivery)

        self.assertEqual(handed.action, Stop("awaiting-look", "owner-look", "looking"))
        self.assertEqual(edges_of(handed)[-2:], [("landing", "awaiting-look"), ("looking", "awaiting-look")])
        self.assertEqual(self.walk("deliver", *delivery[:-1]).action.step, "looking")

        asked = [("renew", "renewed"), ("looked", "first", PLACED), ("prepare", "unverified"),
                 ("reverify", "done", ended("done")), ("prepare", "ready", WORKTREE), *read_at(H2)]

        answering = self.walk("look", *asked)

        self.assertEqual((answering.action.step, dict(answering.action.args)["expect.head"]), ("answer", H2))
        needed = [*asked, ("answer", "needed", {"verdict": "needed", "pr": PR, "head": H2}), ("keep", "needed", PICTURELESS),
                  ("shoot-ready", "none")]
        result = self.walk("look", *needed)
        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "look-answered"))
        edges = edges_of(result)
        position = -1
        for edge in (("looked", "first"), ("prepare", "unverified"), ("reverify", "done"), ("prepare", "ready"),
                     ("gate", "green"), ("required", "green"), ("probe", "clean"), ("answer", "needed"), ("keep", "needed"), ("shoot-ready", "none")):
            self.assertIn(edge, edges[position + 1:], f"{edge} not after position {position} of {edges}")
            position = edges.index(edge, position + 1)
        self.assertEqual(self.sessions("look", *needed), [])

        asking = [("renew", "renewed"), LOOKED, ("reread", "needed", {"answer": None, "words": None}),
                  ("rekeep", "needed", PICTURELESS)]

        self.assertEqual(self.walk("look", *asking).action.step, "standing")  # the conflict read, before the stop
        asking.append(("standing", "clear"))
        self.assertEqual(self.walk("look", *asking).action.step, "reshoot-ready")  # asked whether there is anything to shoot, before the stop
        asking.append(("reshoot-ready", "none"))

        continued = self.walk("look", *asking)

        self.assertEqual(continued.action, Stop("awaiting-look", "owner-look", "look-answered"))
        self.assertEqual(edges_of(continued), [*ASKED, ("standing", "clear"), ("reshoot-ready", "none")])
        self.assertEqual(self.sessions("look", *asking), [])

    def test_recheck_asks_again_over_a_merge_of_main_unless_a_picture_match_line_names_the_head(self):
        main_commit = "7" * 40
        other = "python/agent_tools/console/other.html"
        docs = "docs/own.md"  # an own file of the pull request outside every look glob
        owned = {f"compare/{BASE}...{H1}": cmp([PAGE, docs], commits=[(H1, [FORK])])}
        merged = {f"compare/{BASE}...{H2}": cmp(commits=[(H1, [FORK]), (H2, [H1, main_commit])]),
                  f"compare/{H1}...{main_commit}": cmp(), f"compare/{main_commit}...{H1}": cmp(),
                  f"compare/{main_commit}...{H2}": cmp()}  # the look-files rule's reads of the merged-in commit
        cases = {
            # a merge that left every own file alone no longer carries the approval: the owner is asked
            "merge": ({**merged, f"compare/{H1}...{H2}": cmp([other]), f"compare/{H1}...{main_commit}": cmp([other]),
                       f"compare/{main_commit}...{H2}": cmp([PAGE]), f"compare/{main_commit}...{H1}": cmp([PAGE])},
                      None, "look"),
            "fix": ({f"compare/{H1}...{H2}": cmp([PAGE])}, None, "look"),
            "fix of a test file": ({f"compare/{H1}...{H2}": cmp(["tests/test_greet.py"])}, None, "look"),
            "resolution": ({**merged, f"compare/{H1}...{H2}": cmp([PAGE])}, None, "look"),
            # the merge changed an own file but no file that can change the page: still no ground but the pictures
            "resolution outside the look files": ({**owned, **merged, f"compare/{H1}...{H2}": cmp([docs]),
                                                   f"compare/{H1}...{main_commit}": cmp(),
                                                   f"compare/{main_commit}...{H2}": cmp([docs]),
                                                   f"compare/{main_commit}...{H1}": cmp()}, None, "look"),
            # a rematch of the shot pictures wrote its line for h2: the approval holds over the merge
            "merge under a picture-match line": ({**merged, f"compare/{H1}...{H2}": cmp([other])}, "d" * 64, "held"),
            "fix under a picture-match line": ({f"compare/{H1}...{H2}": cmp([PAGE])}, "d" * 64, "look"),
        }
        for name, (compares, digest, verdict) in cases.items():
            with self.subTest(name):
                status, answer = self.held(H1, compares, digest)

                self.assertEqual((status, answer["verdict"], answer.get("pr"), answer.get("head")),
                                 (0, verdict, PR, H2), answer)
                carried = [c["body"].splitlines()[0] for c in self.forge.stored()
                           if c["body"].startswith("<!-- agent:look-carry")]
                self.assertEqual(len(carried), 0 if digest is None else 1, carried)

    def test_approving_the_head_that_moved_in_land_merges_it_at_the_first_continue(self):
        approved = [("renew", "renewed"), LOOKED, ("reread", "approved", {"answer": "approved", "words": None}),
                    ("kept", "clear")]

        result = self.walk("look", *approved)

        self.assertEqual(result.action, Done())
        self.assertEqual(edges_of(result), [("look-answered", "unanswered"), ("renew", "renewed"), ("looked", "open"),
                                            ("reread", "approved"), ("kept", "clear")])
        self.assertEqual(self.sessions("look", *approved), [])

    def test_a_changes_answer_for_the_head_that_moved_in_land_is_fixed_at_the_first_continue(self):
        fixing = [("renew", "renewed"), LOOKED, ("reread", "needed", {"answer": "changes", "words": WORDS}), ("rekeep", "needed", PICTURELESS), FIXED,
                  ("owner-fixed", "committed"),
                  ("owner-review", "pass", {"verdict": "pass", "findings": []}),
                  ("prepare", "ready", WORKTREE), *read_at(H3)]
        asked = [*fixing, ("answer", "needed", {"verdict": "needed", "pr": PR, "head": H3}), ("keep", "needed", PICTURELESS),
                  ("shoot-ready", "none")]

        result = self.walk("look", *asked)

        self.assertEqual(result.action, Stop("awaiting-look", "owner-look", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges[:4], [("look-answered", "unanswered"), ("renew", "renewed"), ("looked", "open"),
                                     ("reread", "needed")])
        self.assertEqual(edges[4:9], [("rekeep", "needed"), ("reasked", "changes"), ("owner-fix", "done"),
                                      ("owner-fixed", "committed"), ("owner-review", "pass")])
        self.assertEqual(edges[9], ("owner-graded", "clear"))
        self.assertEqual(self.sessions("look", *asked), [("owner-fix", 1), ("owner-review", 1)])
        self.assertEqual(dict(self.walk("look", *fixing).action.args)["expect.head"], H3)


if __name__ == "__main__":
    unittest.main()
