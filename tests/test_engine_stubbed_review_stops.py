"""Branch tests of the stops of the review route of the shipped `deliver` procedure: the review that is ineligible,
unavailable or unusable and the fix that reports no commit. Each is replayed in this process.

`engine_core.replay` walks the shipped `direct` procedure over prepared `entered` and `outcome` events (`tests/
engine_route_walk.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes next,
with the transitions it took, is what each test reads. The module's coverage judges the `direct` steps it names
(`JUDGED`) from those transitions and the outcomes the events carry; a step it names is walked here and run at step level
elsewhere (the independent review's own answers, a usage limit twice and an unsupported review, in
`tests/test_independent_review.py`; the tallies in `tests/test_engine_graders.py`). The independent review's replies
are the ones `independent_review.reply` builds. No repository is built and no child runs, so the module is `fast`."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_ledger, engine_reply, engine_rounds, independent_review
from agent_tools.delivery.engine_core import Stop, Transition
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import (LITE_CLEAN, PREFLIGHT, SHA, DirectWalk, edges_of, fixed, preflighted, reported)
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("preflight", "implement", "implement-blocked", "implemented", "lite-group", "lite-review",
          "lite-independent", "lite-tally", "lite-fix", "lite-fixed")
STEPS = StepCoverage(PROCEDURES, ("direct",), only=JUDGED)

UNNAMED_LITE = dict(LITE_CLEAN, verdict="findings",
                    findings=[{"severity": "important", "file": "", "failing_input": "", "summary": "s",
                               "kind": "other"}])
LIMIT = independent_review.reply("unavailable", "runtime: You've hit your usage limit.")
UNSUPPORTED = independent_review.reply("none", "review.code is unsupported; no review was started")


class ReviewStopsTest(DirectWalk):
    def test_a_configured_independent_review_that_is_unavailable_stops_codex_unavailable(self):
        replay = self.direct(self.built(), self.lite_group(LITE_CLEAN, LIMIT))

        self.assertEqual(replay.action, Stop("codex-unavailable", "retry", "implemented"))
        self.assertIn(("lite-tally", "codex-unavailable"), edges_of(replay))
        delivered = self.deliver_through_direct_lane(replay)
        self.assertEqual(delivered.action, Stop("codex-unavailable", "retry", "direct-lane"))
        self.assertIn(("direct-lane", "codex-unavailable"), edges_of(delivered))

    def test_a_project_that_configures_no_independent_review_runs_the_review_alone(self):
        at_the_group = self.direct(self.built(), self.published("lite"))
        replay = self.direct(self.built(), self.lite_group(LITE_CLEAN, UNSUPPORTED))

        self.assertEqual(self.sessions(at_the_group), ["lite-review"])
        self.assertEqual(UNSUPPORTED["verdict"], "none")
        self.assertEqual(replay.action, engine_core.Done())
        self.assertIn(("lite-tally", "clean"), edges_of(replay))

    def test_an_unusable_review_is_asked_once_more_and_its_second_reply_is_used(self):
        once = self.direct(self.built(), self.lite_group(UNNAMED_LITE))

        self.assertEqual((type(once.action), once.action.step, once.action.visit),
                         (engine_core.RunGroup, "lite-group", 2))
        self.assertEqual(self.sessions(once), ["lite-review"])
        replay = self.direct(self.built(), self.lite_group(UNNAMED_LITE), self.lite_group(LITE_CLEAN, None))

        tallies = [edge for edge in edges_of(replay) if edge[0] == "lite-tally"]
        self.assertEqual(tallies, [("lite-tally", "unusable"), ("lite-tally", "clean")])
        self.assertEqual(replay.action, engine_core.Done())

    def test_a_second_unusable_review_stops_direct_review(self):
        replay = self.direct(self.built(), self.lite_group(UNNAMED_LITE), self.lite_group(UNNAMED_LITE, None))

        self.assertEqual(replay.action, Stop("direct-review", "owner-decision", "preflight"))
        self.assertEqual([edge for edge in edges_of(replay) if edge[0] == "lite-tally"],
                         [("lite-tally", "unusable"), ("lite-tally", "unusable")])
        self.assertNotIn("lite-fix", {step for step, _ in edges_of(replay)})

    def test_a_blocked_fix_stops_direct_fix_and_a_completed_one_with_no_commit_goes_on_to_the_brief_check(self):
        blocked = fixed(commit="", start_head=SHA, status="blocked")
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])

        replay = self.direct(self.built(), self.lite_group(findings), self.marked("lite"),
                             reported("lite-fix", "blocked", blocked))

        self.assertEqual(replay.action, Stop("direct-fix", "owner-decision", "preflight"))
        self.assertIn(("lite-fixed", "not-done"), edges_of(replay))
        self.assertNotIn("lite-rereview", {step for step, _ in edges_of(replay)})
        unfixed = self.direct(self.built(), self.lite_group(findings), self.marked("lite"),
                              reported("lite-fix", "done", fixed(commit="", start_head=SHA)))
        self.assertIn(("lite-fixed", "done"), edges_of(unfixed))
        self.assertEqual((type(unfixed.action), unfixed.action.step), (engine_core.RunCall, "lite-repush"))

    def blocked_runs(self, reply: dict, procedure: str = "direct", fixer: str = "lite-fix",
                     then: str | None = None) -> tuple[Path, Path]:
        """A `procedure` run whose `fixer` stored `reply` (then the command step `then` stored its own result, as
        `merge-fixed` and `ci-fixed` do), and a `default` run whose `build` call named it as child."""
        base = Path(tempfile.mkdtemp(prefix="blocked-stop-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        patch = mock.patch.object(engine_ledger, "runs_root", return_value=base)
        patch.start()
        self.addCleanup(patch.stop)
        inputs = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        child, root = (engine_ledger.create_run(
            project="project", issue=7, procedure=name, procedures_dir=PROCEDURES, platform_revision="revision",
            host="host", inputs=inputs, now=now, token=token, root=base, parent=parent)
            for name, token, parent in ((procedure, "cd34", None), ("default", "ab12", None)))
        stamp = "2026-12-02T00:00:0%dZ"
        engine_ledger.append_event(child, {"event": "step_entered", "at": stamp % 1, "step": fixer, "visit": 1,
                                           "stage": "final review"})
        engine_ledger.store_result(child, step=fixer, visit=1, result=reply, at=stamp % 2, wall_seconds=1.0,
                                   turns=1, tokens=dict.fromkeys(engine_ledger.TOKEN_COUNTS, 0), spend_usd=0.0,
                                   outcome="blocked")
        if then:
            engine_ledger.append_event(child, {"event": "step_entered", "at": stamp % 2, "step": then, "visit": 1,
                                               "stage": "final review"})
            engine_ledger.store_result(child, step=then, visit=1, result={"status": "not-done"}, at=stamp % 2,
                                       wall_seconds=0.0, turns=0, tokens=dict.fromkeys(engine_ledger.TOKEN_COUNTS, 0),
                                       spend_usd=0, outcome="not-done")
        engine_ledger.append_event(child, {"event": "stop_reached", "at": stamp % 3, "step": "lite-fixed",
                                           "stop": "direct-fix", "need": "owner-decision"})
        engine_ledger.append_event(root, {"event": "step_entered", "at": stamp % 3, "step": "build", "visit": 1,
                                          "stage": "building"})
        engine_ledger.append_event(root, {"event": "call", "at": stamp % 3, "step": "build", "visit": 1,
                                          "child": child.name, "index": 0, "items": 1})
        return child, root

    def test_a_fix_that_reports_the_rule_it_could_not_pass_without_changing_stops_direct_fix_naming_it(self):
        """A blocked fix reply that names the rule it could not pass without changing stops `direct-fix` for the
        owner, and the stop's detail, which `engine deliver` prints and `engine status` shows, names that rule."""
        reason = "size cap PACKAGE_LINES must rise: passing needs it raised, which a fixer never does"
        blocked = fixed(commit="", start_head=SHA, status="blocked", notes=reason)
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])
        schema = json.loads((PROCEDURES / "direct-fix.reply.json").read_text(encoding="utf-8"))

        replay = self.direct(self.built(), self.lite_group(findings), self.marked("lite"),
                             reported("lite-fix", "blocked", blocked))
        child, root = self.blocked_runs(blocked)
        direct = json.loads((PROCEDURES / "direct.json").read_text(encoding="utf-8"))
        default = json.loads((PROCEDURES / "default.json").read_text(encoding="utf-8"))
        # The walk builds the detail before the stop is recorded: the child's own ledger then ends at its last step.
        own = engine_rounds.blocked_sentence(child, engine_ledger.replay(child / "events.jsonl")[:-1], direct,
                                             replay.transitions[-1])
        called = engine_rounds.blocked_sentence(root, engine_ledger.replay(root / "events.jsonl"), default,
                                                Transition("build", "blocked", "direct-fix", 1))

        self.assertIsNone(engine_reply.reply_problem(schema, blocked))
        self.assertEqual(replay.action, Stop("direct-fix", "owner-decision", "preflight"))
        self.assertIn(("lite-fixed", "not-done"), edges_of(replay))
        self.assertNotIn("lite-rereview", {step for step, _ in edges_of(replay)})
        self.assertIn(reason, own)
        self.assertIn(reason, called)

    def test_a_blocked_builder_or_fixer_of_any_procedure_names_its_rule_through_the_command_step_after_it(self):
        """The landing and look fixers (`ci-fix` then the command step `ci-fixed`) and the verify and prove fixers (their
        own reply schemas) all name the rule in the stop's detail. The direct builder stops at `implement-blocked`
        itself: its own test is below."""
        reason = "size cap PACKAGE_LINES must rise"
        blocked = fixed(commit="", start_head=SHA, status="blocked", notes=reason)
        cases = (("land-attempt", "ci-fix", "ci-fixed"), ("land-attempt", "merge-fix", "merge-fixed"),
                 ("look", "owner-fix", "owner-fixed"), ("look", "answer-fix", "answer-fixed"),
                 ("verify", "fix", "fixed"), ("outline-build", "prove-fix", None))
        for name, fixer, then in cases:
            with self.subTest(procedure=name, fixer=fixer):
                child, _ = self.blocked_runs(blocked, name, fixer, then)
                document = json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))

                sentence = engine_rounds.blocked_sentence(child, engine_ledger.replay(child / "events.jsonl")[:-1],
                                                          document, Transition(then or fixer, "blocked", "stop", 1))

                self.assertEqual(sentence, f" The {fixer} step reported it is blocked: {reason}")

    def test_a_blocked_build_reply_stops_the_run_at_once_with_the_rule_it_names_and_runs_no_proof(self):
        reason = "size cap PACKAGE_LINES must rise"
        blocked = {"status": "blocked", "start_head": SHA, "commit": "", "notes": reason, "acceptance": [],
                   "sensitive": False, "ineligible": False, "tests": []}

        replay = self.direct(preflighted(PREFLIGHT), reported("implement", "blocked", blocked))
        child, _ = self.blocked_runs(blocked, "direct", "implement")
        direct = json.loads((PROCEDURES / "direct.json").read_text(encoding="utf-8"))
        sentence = engine_rounds.blocked_sentence(child, engine_ledger.replay(child / "events.jsonl")[:-1], direct,
                                                  replay.transitions[-1])

        self.assertEqual(replay.action, Stop("task", "owner-decision", "implement"))
        self.assertNotIn("prove", {step for step, _ in edges_of(replay)})
        self.assertEqual(sentence, f" The implement step reported it is blocked: {reason}")

    def test_a_blocked_fix_with_long_notes_puts_a_bounded_excerpt_in_the_stop_detail(self):
        notes = "size cap PACKAGE_LINES must rise " + "x" * 2000
        blocked = fixed(commit="", start_head=SHA, status="blocked", notes=notes)
        child, _ = self.blocked_runs(blocked)
        direct = json.loads((PROCEDURES / "direct.json").read_text(encoding="utf-8"))

        sentence = engine_rounds.blocked_sentence(child, engine_ledger.replay(child / "events.jsonl")[:-1], direct,
                                                  Transition("lite-fixed", "not-done", "direct-fix", 1))

        self.assertTrue(sentence.startswith(" The lite-fix step reported it is blocked: size cap PACKAGE_LINES must rise"))
        self.assertTrue(sentence.endswith("..."))
        self.assertLess(len(sentence), engine_rounds.NOTES_EXCERPT + 100)

    def test_a_stop_after_an_earlier_stops_blocked_fix_does_not_quote_that_fixs_notes(self):
        child, _ = self.blocked_runs(fixed(commit="", start_head=SHA, status="blocked", notes="size cap must rise"))
        for step in ("preflight", "lite-brief"):  # the owner's answer rewinds the run; the next stop has another cause
            engine_ledger.append_event(child, {"event": "step_entered", "at": "2026-12-02T00:00:04Z", "step": step,
                                               "visit": 1, "stage": "final review"})
        direct = json.loads((PROCEDURES / "direct.json").read_text(encoding="utf-8"))

        sentence = engine_rounds.blocked_sentence(child, engine_ledger.replay(child / "events.jsonl"), direct,
                                                  Transition("lite-brief", "unfillable", "direct-fix", 1))

        self.assertEqual(sentence, "")

    def test_a_stop_whose_child_run_cannot_be_read_still_carries_its_detail(self):
        blocked = fixed(commit="", start_head=SHA, status="blocked", notes="size cap must rise")
        child, root = self.blocked_runs(blocked)
        default = json.loads((PROCEDURES / "default.json").read_text(encoding="utf-8"))
        shutil.rmtree(child / "procedure")

        sentence = engine_rounds.blocked_sentence(root, engine_ledger.replay(root / "events.jsonl"), default,
                                                  Transition("build", "blocked", "direct-fix", 1))

        self.assertEqual(sentence, "")


if __name__ == "__main__":
    unittest.main()
