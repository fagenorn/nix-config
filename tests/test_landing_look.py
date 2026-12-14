"""Contract tests of the `landing fixed` reading of a red-check fix: over the `ci-fix` result of the delivery's land attempt
(the look runs no red-check fix since issue 2828). `fixed` is called with the arguments the shipped `land-attempt`
procedure's `ci-fixed` step builds from its `in` list, so an input that step drops is a failure here."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_tools.delivery import landing

from .engine_look_support import step_argv
from .engine_procedure_copies import PROCEDURES
from .land_ledger_support import LedgerMaker
from .test_landing import LandingWorld

TIER = "integration"


class FixedHolderTest(LedgerMaker, unittest.TestCase):
    """The shipped `ci-fixed` step's `fixed` reads the latest `ci-fix` result of the delivery's land attempt, or its
    absence for a session a wall bound cut: the cut session's one commit on the head is `committed`, any other tree
    is `not-done`."""

    def setUp(self):
        self.land = LandingWorld(self)
        self.use_home(Path(self.land.env["HOME"]))
        self.worktree = self.land.worktree()
        self.head = self.land.world.git(self.worktree, "rev-parse", "HEAD").strip()
        root = self.run_of("deliver")
        land = self.run_of("land", parent=root)
        self.call(root, land, 1)
        self.attempt = self.run_of("land-attempt", parent=land)  # the run whose ledger holds the red-check fix
        self.call(land, self.attempt)
        self.holder = f"host-a/{root.name}"

    def fixed(self) -> tuple[int, dict]:
        argv = step_argv(json.loads((PROCEDURES / "land-attempt.json").read_text("utf-8")), "ci-fixed", {"run.holder": self.holder, "prepare.worktree_path": str(self.worktree),
                                            "expect.head": self.head})
        self.assertEqual(argv[0], "fixed")
        return self.land.call(*argv)

    def test_a_session_cut_after_its_one_clean_commit_is_committed_with_the_cut_notes(self):
        self.visit(self.attempt, "ci-fix", 1, "out-of-bounds", {"bound": "wall-time"})
        commit = self.land.commit(self.worktree, "fix.txt")

        status, answer = self.fixed()

        self.assertEqual((status, answer), (0, {"verdict": "committed", "start_head": self.head, "commit": commit,
                                                "notes": landing.CUT_FIX_NOTES}))

    def test_a_session_cut_with_no_commit_or_a_dirty_tree_is_not_done(self):
        self.visit(self.attempt, "ci-fix", 1, "out-of-bounds", {"bound": "wall-time"})

        self.assertEqual(self.fixed()[1]["verdict"], "not-done")  # no commit on the head

        (self.worktree / "left.txt").write_text("x\n", encoding="utf-8")
        self.land.world.git(self.worktree, "add", "left.txt")
        self.land.world.git(self.worktree, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                            "commit", "--quiet", "-m", "left")
        (self.worktree / "dirty.txt").write_text("y\n", encoding="utf-8")

        status, answer = self.fixed()

        self.assertEqual((status, answer["verdict"], answer["commit"]), (0, "not-done", ""))

    def test_a_reply_is_read_with_its_own_members(self):
        commit = self.land.commit(self.worktree, "fix.txt")
        reply = {"status": "done", "start_head": self.head, "commit": commit, "tests": ["checks/check_greet.py"],
                 "notes": "greeted in French"}
        self.visit(self.attempt, "ci-fix", 1, "done", reply)

        status, answer = self.fixed()

        self.assertEqual((status, answer), (0, {"verdict": "committed", "start_head": self.head, "commit": commit,
                                                "notes": "greeted in French"}))


if __name__ == "__main__":
    unittest.main()
