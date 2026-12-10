"""Step tests of the continue of a run stopped at a checks stop: the stop re-enters `reverified`, which reports the real
`verify-rounds verified` answer over the delivery's done verify run, and the walk goes to the landing when the worktree's HEAD
is the head the verification passed at and back to the verification when a commit moved it. A checks stop the look raised
(`look-checks*`) differs: the look's retry stop `look-checks-pending` re-enters `look-reverified`, which sends the unchanged
head back to the look, never to the landing the look has not yet approved; its answerable checks stops re-enter `looking`.

`engine_core.reentry` says where the continue re-enters (`reverified` holds `run`, so it is never stale); the continued run is
replayed over the shipped `deliver`, `default` and `outline` procedures; the command is built from the step's own `in` list and
run as `verify_rounds.main` runs it, over the engine ledger and the fixture worktree of the delivery (`RoundCase`). The
verification the continue skips, and the walk of the verify run, are `tests/test_engine_verify_continue.py`'s."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest

from agent_tools.delivery import engine_core, engine_ledger, verify_rounds
from agent_tools.delivery.engine_core import RunCall, RunCommand
from tests.engine_look_support import edges_of, ended, events_of, step_argv
from tests.engine_outline_fixtures import DESIGN_PASS, OUTLINE
from tests.engine_plan_fixtures import PLAN_TASK
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_verify_rounds import RoundCase, document

TIER = "fast"  # the shipped procedures are replayed in this process over a fixture repository; no child runs

NAMES = ("deliver", "default", "outline")
STEPS = StepCoverage(PROCEDURES, NAMES, only=tuple(f"{name}.{step}" for name in NAMES
                                                   for step in ("reverified", "look-reverified")))
BODY = "title\n\n## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n"
START = ("start", "done", ended("done", merged_refs=[], branch="b", worktree_path="/w"))
PREFLIGHT = {"issue_text": BODY, "worktree_path": "/w", "branch": "b", "integration_branch": "main", "routed": None,
             "route_detail": None, "adopted": None}
SYNCED = ("stack-sync-verify", "free", {"verdict": "free"})  # a run that is not stacked
PLANNED = {"deliver": [("plan", "planned", {"task_numbers": [1], "tasks": [PLAN_TASK]}), ("plan-read", "read", {"text": "p", "digest": "d"}),
                       ("plan-review", "pass", {"verdict": "pass", "findings": []}), ("plan-note", "posted"),
                       ("stack-sync-build", "free", {"verdict": "free"}), ("review-arm", "off", {"verdict": "off", "arm": None, "reason": "r"}), ("direct-lane", "done", ended("done")), SYNCED]}
OUTLINED = [("outline", "planned", OUTLINE), ("outline-read", "read", {"text": "o", "digest": "d"}),
            ("design-review", "pass", DESIGN_PASS), ("outline-note", "posted")]
BUILT = [("build", "done", ended("done")), SYNCED]
PLANNED |= {"default": [*OUTLINED, ("stack-sync-route", "free", {"verdict": "free"}), *BUILT], "outline": [*OUTLINED, ("stack-sync-build", "free", {"verdict": "free"}), *BUILT]}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], ChecksContinueTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], ChecksContinueTest)


def stopped_delivery(name: str, marked: bool, look: str | None) -> list[dict]:
    """A delivery on the standard lane up to its checks stop: the look of a marked issue ended `look` (`done`, or a
    stop it raised); a look that is done is followed by a landing a red check stopped at `checks-fix`."""
    issue =("issue", "read", {"body": BODY, "marked": marked, "lane_paths": {}})
    opened = [START, issue] if name == "deliver" else [("criteria", "clear"), START, issue]
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    walked = [*opened, *synced, ("plan-preflight", "clear", PREFLIGHT), *PLANNED[name], ("verification", "done", ended("done"))]
    if look is not None:
        walked.append(("looking", look, ended(look)))
    if look in (None, "done"):
        walked += [("land-gate", "free", {"verdict": "free"}), ("landing", "checks-fix", ended("checks-fix"))]
    return events_of(walked)


class ChecksContinueTest(RoundCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on the coverage of this module
        return super().run(result)

    def verified_at_head(self) -> None:
        """The delivery's verify run passed at the worktree's HEAD and reached done."""
        run = self.verified(document("passed", head=self.git("rev-parse", "HEAD")))
        engine_ledger.append_event(run, {"event": "run_done", "at": "2026-11-24T09:00:00Z"})

    def continued_to(self, name: str, marked: bool, look: str | None, outcome: str | None = None) -> engine_core.Replay:
        """The replay after a continue of the checks stop of `name` (the look's own when `look` is a stop):
        `reverified`, or `look-reverified` for the look's, is run with the real
        `verify-rounds verified` answer for the worktree (or `outcome`, an outcome the shell grades with no answer),
        and the walk goes on over what it answers."""
        procedure = json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))
        inputs = {"holder": self.holder, "issue": "1", "repo": "o/r", "repo_root": "/r", "root_dir": "/runs/r", "answers": []}
        events = stopped_delivery(name, marked, look)
        in_look = look not in (None, "done")
        reverified = "look-reverified" if in_look else "reverified"
        stop = engine_core.replay(procedure, inputs, events).action
        self.assertEqual((stop.name, stop.reenter), (f"look-{look}" if in_look else "checks-fix", reverified))
        point = engine_core.reentry(procedure, inputs, events, None)
        self.assertEqual((point.step, point.visit, point.stale), (reverified, None, ()))
        events.append({"type": "continued", "step": point.step, "visit": point.visit})
        asked = engine_core.replay(procedure, inputs, events).action
        self.assertIsInstance(asked, RunCommand)
        self.assertEqual(asked.step, reverified)
        if outcome is None:
            argv = step_argv(procedure, reverified, {"run.holder": self.holder, "start.worktree_path": str(self.repo)})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(verify_rounds.main(argv), 0)
            answer = json.loads(out.getvalue())
            events += events_of([(reverified, answer["verdict"], answer)])
        else:
            events += events_of([(reverified, outcome)])
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({(name, step) for step, _ in edges_of(replay)}))
        return replay

    def assertCalls(self, replay: engine_core.Replay, step: str) -> None:
        self.assertIsInstance(replay.action, RunCall)
        self.assertEqual(replay.action.step, step)

    def test_a_continue_from_a_checks_stop_with_the_head_unchanged_enters_the_landing_gate(self):
        self.verified_at_head()

        for name in NAMES:
            for marked, look in ((False, None), (True, "done")):
                with self.subTest(procedure=name, marked=marked):
                    replay = self.continued_to(name, marked, look)

                    self.assertIn(("reverified", "current"), edges_of(replay))
                    self.assertIsInstance(replay.action, RunCommand)  # the gate that stands before the landing
                    self.assertEqual(replay.action.step, "land-gate")

    def test_a_continue_from_a_checks_stop_raised_in_the_look_enters_the_look(self):
        self.verified_at_head()

        for name in NAMES:
            with self.subTest(procedure=name):
                replay = self.continued_to(name, True, "checks-pending")

                self.assertIn(("look-reverified", "current"), edges_of(replay))
                self.assertCalls(replay, "looking")

    def test_an_answerable_checks_stop_raised_in_the_look_re_enters_the_look_call(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure = json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))
                inputs = {"holder": "h", "issue": "1", "repo": "o/r", "repo_root": "/r", "root_dir": "/runs/r", "answers": []}
                events = stopped_delivery(name, True, "checks-fix")

                stop = engine_core.replay(procedure, inputs, events).action

                self.assertEqual((stop.name, stop.reenter), ("look-checks-fix", "looking"))
                self.assertEqual(engine_core.reentry(procedure, inputs, events, None).step, "looking")

    def test_a_continue_from_a_checks_stop_after_a_commit_re_enters_verification(self):
        self.verified_at_head()
        (self.repo / "later.txt").write_text("a later commit\n")
        self.commit_all("a later commit")

        for name in NAMES:
            for marked, look in ((False, None), (True, "done"), (True, "checks-pending")):
                with self.subTest(procedure=name, marked=marked, look=look):
                    replay = self.continued_to(name, marked, look)

                    self.assertIn(("look-reverified" if look not in (None, "done") else "reverified", "moved"),
                                  edges_of(replay))
                    self.assertCalls(replay, "verification")

    def test_a_continue_whose_answer_is_cut_by_its_bound_re_enters_verification(self):
        for name in NAMES:
            for marked, look in ((False, None), (True, "checks-pending")):
                with self.subTest(procedure=name, look=look):
                    replay = self.continued_to(name, marked, look, outcome="out-of-bounds")

                    self.assertCalls(replay, "verification")


if __name__ == "__main__":
    unittest.main()
