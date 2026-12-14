"""Branch tests of the stops of the shipped `look` procedure the owner's fix, the marker and the pull request cause: a pass
verdict that carries an important finding, a marker removed while waiting, a fix of two commits and a pull request
gone when the look reads it back or closed while waiting. Each is replayed in this process.

`engine_core.replay` walks the shipped `look` (and `deliver`) procedure over prepared `entered` and `outcome` events
(`Replayed` in `tests/engine_look_support.py`): the core grades each decide step with the real `GRADERS` itself, and the
action it takes next, with the transitions it took, is what each test reads. The module's coverage judges the steps
(`JUDGED`) from those transitions: a step it names is walked here and run at step level elsewhere (`landing`'s commands
in `tests/test_landing.py`, the look-reviewed grader in `tests/test_engine_graders.py`, the answer read in
`tests/test_look_approval.py`, the claim renewal in `dotnet/Claims.Tests`). The verdicts the replays are given
are the ones those step-level tests show each command answers: `landing fixed` answers `not-done` for a fix that is
not one commit on the head (`FixedOneCommitTest`), `landing pull` answers `closed` for a pull request that is no
longer open (`command_verdicts.json`), `landing pr-open` answers `closed` for a pull request that is not open
(`PrOpenTest`), `landing looked` answers `closed` for a recorded pull request that is not open
(`LookedTest`) and `look-approval status` answers `unmarked` for an issue whose marker is gone
(`tests/test_look_approval.py`)."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery.engine_core import Stop
from agent_tools.system import forge_api
from tests.engine_look_support import (DELIVERED, FIRST_READ, HEAD, LOOK, PICTURELESS, PLACED, Replayed, edges_of, ended,
    step_argv)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.forge_world import ForgeWorld
from tests.test_landing import PULL_LIST, SLUG, lock_main

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "prepare", "expect", "pushed", "find-pull", "opened", "published", "reread",
          "reasked", "owner-fix", "owner-fixed", "owner-review", "owner-graded")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

PR = 7
WORDS = "greet in French too"
LOOKED = ("looked", "open", {**PLACED, "pr": PR, "head": HEAD})
FIXED = ("owner-fix", "done", {"status": "done", "start_head": HEAD, "commit": "b" * 40,
                               "tests": ["checks/check_greet.py"], "notes": "greeted in French"})
FINDING = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
CHANGES = ("reread", "needed", {"answer": "changes", "words": WORDS})
REKEEP = ("rekeep", "needed", PICTURELESS)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class LookClosedTest(Replayed):
    steps = STEPS

    def test_a_pass_verdict_with_an_important_finding_stops_look_fix_review(self):
        reviewed = [("renew", "renewed"), LOOKED, CHANGES, REKEEP, FIXED, ("owner-fixed", "committed"),
                    ("owner-review", "pass", {"verdict": "pass", "findings": [FINDING]})]

        result = self.walk("look", *reviewed)

        self.assertEqual(result.action, Stop("look-fix-review", "owner-decision", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges[-2:], [("owner-review", "pass"), ("owner-graded", "findings")])
        self.assertNotIn("push", {step for step, _ in edges})  # the fix is not published
        self.assertEqual(self.sessions("look", *reviewed), [("owner-fix", 1), ("owner-review", 1)])

    def test_an_owner_fix_of_two_commits_stops_at_look_fix_and_publishes_nothing(self):
        twice = [("renew", "renewed"), LOOKED, CHANGES, REKEEP, FIXED, ("owner-fixed", "not-done")]

        result = self.walk("look", *twice)

        self.assertEqual(result.action, Stop("look-fix", "owner-decision", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges[-2:], [("owner-fix", "done"), ("owner-fixed", "not-done")])
        self.assertNotIn("owner-review", {step for step, _ in edges})
        self.assertNotIn("push", {step for step, _ in edges})
        self.assertEqual(self.sessions("look", *twice), [("owner-fix", 1)])

    def test_a_pull_request_gone_when_the_look_reads_it_back_stops_at_look_and_asks_no_one(self):
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.respond_json("gh", PULL_LIST, [])  # the pull request is no longer listed after the refresh
        values = {"run.repo": SLUG, "prepare.branch": "issue-41-x", "prepare.integration_branch": "main"}

        # the shipped `opened` step names no holder, so the real command answers `absent`, never `closed`
        verdict = lock_main(self, *step_argv(LOOK, "opened", values))[1]["verdict"]
        result = self.walk("look", *FIRST_READ[:-2], ("opened", verdict))

        self.assertEqual(verdict, "absent")
        self.assertEqual(result.action, Stop("look", "owner-decision", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges[-2:], [("refresh", "unchanged"), ("opened", "absent")])
        self.assertNotIn("answer", {step for step, _ in edges})

    def test_a_pull_request_closed_after_it_was_found_with_its_head_unchanged_stops_at_look_approve(self):
        result = self.walk("look", *FIRST_READ[:-1], ("published", "closed"))

        self.assertEqual(result.action, Stop("look-approve", "owner-decision", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges[-2:], [("opened", "open"), ("published", "closed")])
        self.assertNotIn("answer", {step for step, _ in edges})

    def test_a_marker_removed_while_waiting_stops_at_look_then_a_closed_pull_request_stops_at_look_approve(self):
        unmarked = [("renew", "renewed"), LOOKED, ("reread", "unmarked", {"answer": None, "words": None})]

        result = self.walk("look", *unmarked)

        self.assertEqual(result.action, Stop("look", "owner-decision", "look-answered"))
        self.assertEqual(edges_of(result)[-1], ("reread", "unmarked"))
        self.assertEqual(self.sessions("look", *unmarked), [])
        stopped = self.walk("deliver", *DELIVERED, ("looking", "look", ended("look")))

        self.assertEqual(stopped.action, Stop("look", "owner-decision", "looking"))  # not on to landing
        self.assertNotIn("landing", {step for step, _ in edges_of(stopped)})

        closed = self.walk("look", ("renew", "renewed"), ("looked", "closed"))

        self.assertEqual(closed.action, Stop("look-approve", "owner-decision", "look-answered"))
        self.assertEqual(edges_of(closed), [("look-answered", "unanswered"), ("renew", "renewed"), ("looked", "closed")])


if __name__ == "__main__":
    unittest.main()
