"""Step tests of the continue of a run stopped at a checks stop: the stop re-enters `reverified`, which reports the real
`verify-rounds verified` answer over the delivery's done verify run, and the walk goes to the landing when the worktree's HEAD
is the head the verification passed at and back to the verification when a commit moved it.

`engine_core.reentry` says where the continue re-enters (`reverified` holds `run`, so it is never stale); the continued run is
replayed over the shipped `deliver` and `default` procedures; the command is built from the step's own `in` list and run as
`verify_rounds.main` runs it, over the engine ledger and the fixture worktree of the delivery (`RoundCase`). The verification
the continue skips, and the walk of the verify run, are `tests/test_engine_verify_continue.py`'s."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest

from agent_tools.delivery import engine_core, engine_ledger, verify_rounds
from agent_tools.delivery.engine_core import RunCall, RunCommand
from tests.engine_look_support import edges_of, ended, events_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_verify_rounds import RoundCase, document

TIER = "fast"  # the shipped procedures are replayed in this process over a fixture repository; no child runs

STEPS = StepCoverage(PROCEDURES, ("deliver", "default"), only=("deliver.reverified", "default.reverified"))
BODY = "title\n\n## Acceptance criteria\n\n- [ ] [code] a\n"
ISSUE = ("issue", "read", {"body": BODY, "marked": False, "lane_paths": {"s": ["secrets/"]}})
START = ("start", "done", ended("done", details="d", merged_refs=[], branch="b", worktree_path="/w"))
# a direct-lane delivery up to its landing, which a red check stopped at `checks-fix`
LANDING = [("direct-lane", "done", ended("done")), ("verification", "done", ended("done")),
           ("landing", "checks-fix", ended("checks-fix"))]
STOPPED = {"deliver": [START, ISSUE, *LANDING], "default": [("criteria", "clear"), START, ISSUE, *LANDING]}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], ChecksContinueTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], ChecksContinueTest)


class ChecksContinueTest(RoundCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on the coverage of this module
        return super().run(result)

    def verified_at_head(self) -> None:
        """The delivery's verify run passed at the worktree's HEAD and reached done."""
        run = self.verified(document("passed", head=self.git("rev-parse", "HEAD")))
        engine_ledger.append_event(run, {"event": "run_done", "at": "2026-11-24T09:00:00Z"})

    def continued_to(self, name: str) -> RunCall:
        """The action after a continue of the `checks-fix` stop of `name`: `reverified` is run with the real
        `verify-rounds verified` answer for the worktree, and the walk goes on over what it answers."""
        procedure = json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))
        inputs = {"holder": self.holder, "issue": "1", "repo": "o/r", "repo_root": "/r"}
        events = events_of(STOPPED[name])
        stop = engine_core.replay(procedure, inputs, events).action
        self.assertEqual((stop.name, stop.reenter), ("checks-fix", "reverified"))
        point = engine_core.reentry(procedure, inputs, events, None)
        self.assertEqual((point.step, point.visit, point.stale), ("reverified", None, ()))
        events.append({"type": "continued", "step": point.step, "visit": point.visit})
        asked = engine_core.replay(procedure, inputs, events).action
        self.assertIsInstance(asked, RunCommand)
        self.assertEqual(asked.step, "reverified")
        argv = step_argv(procedure, "reverified", {"run.holder": self.holder, "start.worktree_path": str(self.repo)})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(verify_rounds.main(argv), 0)
        answer = json.loads(out.getvalue())
        events += events_of([("reverified", answer["verdict"], answer)])
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({(name, step) for step, _ in edges_of(replay)}))
        self.assertIn(("reverified", answer["verdict"]), edges_of(replay))
        return replay.action

    def test_a_continue_from_a_checks_stop_with_the_head_unchanged_enters_landing(self):
        self.verified_at_head()

        for name in ("deliver", "default"):
            with self.subTest(procedure=name):
                action = self.continued_to(name)

                self.assertIsInstance(action, RunCall)
                self.assertEqual(action.step, "landing")

    def test_a_continue_from_a_checks_stop_after_a_commit_re_enters_verification(self):
        self.verified_at_head()
        (self.repo / "later.txt").write_text("a later commit\n")
        self.commit_all("a later commit")

        for name in ("deliver", "default"):
            with self.subTest(procedure=name):
                action = self.continued_to(name)

                self.assertIsInstance(action, RunCall)
                self.assertEqual(action.step, "verification")


if __name__ == "__main__":
    unittest.main()
