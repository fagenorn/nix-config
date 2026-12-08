"""Branch tests of the verification a continued run skips after a clean sync, replayed in this process: the verify run of the
continue reads a verification that skipped every check and goes through the round to `done`, with no fix and no session, and
the delivery a `checks-fix` stop stopped re-enters its verification at the continue and lands.

`engine_core.replay` walks the shipped `verify` procedure over prepared `entered` and `outcome` events (`replayed` in
`tests/engine_verify_replay.py`); the round is the answer of the real `verify-rounds round-reviewed` command over the engine
ledger of the delivery's two verify runs (`Verification`): the first passed at its head, the second, the continue's, read
every check `skipped` with `synced_since` that head. The module's coverage judges the steps (`JUDGED`) from those transitions:
a step it names is walked here and run at step level elsewhere (the skip itself, `verified-tree run`'s sync skip, in
`tests/test_verified_tree.py`'s `SyncSkipTest`, which also holds that the skip runs no command and so takes no slot; the landing `prepare` that is ready for the synced tree the skip recorded is `tests/test_landing.py`'s `PrepareTest`); the
checks verify selects are `tests/test_engine_verify_selection.py`. The `deliver` replay of the second test walks no
`verify` step: its coverage is the verify replay's."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import Done, RunCall, RunCommand, Stop
from tests.engine_look_support import HOLDER, edges_of, events_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_verify_replay import PREFLIGHT, START, Verification, replayed_case
from tests.test_verify_rounds import LINT_PASS, document

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("preflight", "checks", "round")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)
Replayed = replayed_case(STEPS)

DELIVER = json.loads((PROCEDURES / "deliver.json").read_text("utf-8"))
BODY = "title\n\n## Acceptance criteria\n\n- [ ] [code] a\n"


def ended(end: str, **returned) -> dict:
    """What a `call` step reports for one child that ended `end`."""
    return {"items": [{"end": end}], **returned}


# a direct-lane delivery up to its landing, which a red check stopped at `checks-fix`
STOPPED = [("start", "done", ended("done", details="d", merged_refs=[], branch="b", worktree_path="/w")),
           ("issue", "read", {"body": BODY, "marked": False, "lane_paths": {"s": ["secrets/"]}}), ("direct-lane", "done", ended("done")),
           ("stack-sync-verify", "free", {"verdict": "free"}), ("verification", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}),
           ("land-held", "none", {"verdict": "none", "named": []}), ("landing", "checks-fix", ended("checks-fix"))]
SKIPPED = [{"id": "lint", "status": "skipped", "reason": "no change"}, {"id": "test", "status": "skipped", "reason": "no change"}]


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class VerifyTest(Verification, Replayed):
    def test_a_continued_run_after_a_clean_sync_that_changes_none_of_the_pull_requests_files_runs_no_verification(self):
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "passed", document("passed", results=[LINT_PASS]))
        self.assertEqual(self.read_round()["verdict"], "passed")
        self.again()
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "passed", {**document("passed", results=SKIPPED), "synced_since": START})

        answer = self.read_round()

        self.assertEqual((answer["verdict"], answer["problems"]), ("passed", []))
        self.assertEqual([r["status"] for r in answer["results"]], ["skipped", "skipped"])
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Done())
        self.assertEqual(edges_of(result), [("preflight", "clear"), ("early", "none"), ("checks", "passed"), ("round", "passed")])
        self.assertEqual(self.sessions(*self.walked), [])

    def test_a_continued_run_that_skips_verification_after_a_clean_sync_still_lands(self):
        stopped = engine_core.replay(DELIVER, HOLDER, events_of(STOPPED))
        self.assertEqual(stopped.action, Stop("checks-fix", "owner-decision", "reverified"))
        events = events_of(STOPPED)
        events.append({"type": "continued", "step": "reverified", "visit": None})

        continued = engine_core.replay(DELIVER, HOLDER, events)

        self.assertEqual(continued.action.step, "reverified")
        self.assertIsInstance(continued.action, RunCommand)
        moved = [("reverified", "moved", {"head": "a" * 40, "commit": "b" * 40})]  # the clean sync moved the head
        reverified = engine_core.replay(DELIVER, HOLDER, [*events, *events_of(moved)])
        self.assertEqual(reverified.action.step, "verification")
        self.assertIsInstance(reverified.action, RunCall)
        landing = [("verification", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}),
                   ("land-held", "none", {"verdict": "none", "named": []}), ("landing", "done", ended("done"))]
        landed = engine_core.replay(DELIVER, HOLDER, [*events, *events_of([*moved, *landing])])
        self.assertEqual(landed.action.step, "closing")
        self.assertEqual(edges_of(landed)[-6:], [("reverified", "moved"), ("verification", "done"), ("look-gate", "unmarked"),
                                                 ("land-gate", "free"), ("land-held", "none"), ("landing", "done")])


if __name__ == "__main__":
    unittest.main()
