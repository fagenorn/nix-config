"""Review rounds of the direct route in a stubbed run: a new finding is fixed in another round, a restated one stops.

The cases live here to keep tests/test_engine_stubbed_run.py under the size budget (rule B17). They run no
`deliver` procedure beyond the ones that module judges, so the module's coverage scope is empty and its runs take
their fixtures from its own `FIXTURES`.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, FINDING, Scenario, committing, lite_findings
from tests.engine_stubbed_world import (APPLIES, DEFAULT_BODY, EVIDENCE_CHECK, IMPLEMENTED, StubbedRun,
                                        drafted)
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_stubbed_close_out_continue import HUMAN_CHECK, SPLIT_BODY
from tests import test_engine_stubbed_run as lane_cases

TIER = "integration"  # every case builds a repository and runs the engine and the fake forge as child processes

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())

NEW = dict(FINDING, file="fixture/second.py:1", summary="new defect")


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class RoundsTest(Scenario):
    def two_rounds(self, second: dict, **more) -> StubbedRun:
        """A lite review with one finding, a fix, a re-review holding `NEW`, a second fix and `second`."""
        return self.stubbed(replies={
            "lite-review": lite_findings(),
            "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
            "lite-fix.2": committing("fixture/third.py", "THIRD = 3\n"),
            "lite-rereview.1": {"verdict": "findings", "findings": [NEW]},
            "lite-rereview.2": second, **more})

    def rounds_of(self, run: StubbedRun, child: Path) -> list[dict]:
        return [e for e in run.events(child) if e["event"] == "review_round"]

    def stops_named(self, run: StubbedRun, stop: str) -> list[dict]:
        return [e for path in run.run_dirs() for e in run.events(path)
                if e["event"] == "stop_reached" and e["stop"] == stop]

    def test_a_lite_re_review_holding_a_new_finding_is_fixed_again_and_lands(self):
        run = self.two_rounds(CLEAN_REREVIEW)

        self.finish(run, "done")

        self.assertEqual(self.keys(run).count("lite-fix"), 2)
        rounds = self.rounds_of(run, self.child(run, "direct"))
        self.assertEqual([(e["stop"], e["findings"]) for e in rounds], [("lite-round", [NEW])])
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])

    def test_a_restating_re_review_stops_direct_review_and_the_deliver_line_names_the_finding(self):
        run = self.two_rounds({"verdict": "findings", "findings": [dict(NEW, restates="round-1:1")]})

        done = run.deliver()

        line = self.stopped(run, done, "direct-review", "owner-decision")
        self.assertTrue(line["detail"].endswith("lite-rereview:1 restates round-1:1."), line["detail"])
        named = [{"finding": "lite-rereview:1", "restates": "round-1:1", "file": NEW["file"],
                  "summary": NEW["summary"]}]
        root = [e for e in run.events(run.runs()[0]) if e["event"] == "stop_reached"]
        direct = [e for e in run.events(self.child(run, "direct")) if e["event"] == "stop_reached"]
        self.assertEqual(root[-1]["named"], named)
        self.assertEqual(direct[-1]["named"], named)

    def test_a_kill_after_a_round_with_a_forward_reference_still_runs_the_next_fix(self):
        for name, restates in (("forward reference", {"restates": "round-1:1"}), ("no reference", {})):
            with self.subTest(name):
                run = self.stubbed(replies={
                    "lite-review": lite_findings(),
                    "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
                    "lite-fix.2": dict(committing("fixture/third.py", "THIRD = 3\n"), sleep=30),
                    "lite-rereview.1": {"verdict": "findings", "findings": [dict(NEW, **restates)]},
                    "lite-rereview.2": CLEAN_REREVIEW})

                run.deliver_until(lambda: self.second_fix_open(run))
                run.end_started()
                events = self.child(run, "direct") / "events.jsonl"
                lines = events.read_text("utf-8").splitlines(keepends=True)
                cut = next(i for i, line in enumerate(lines) if json.loads(line)["event"] == "review_round")
                events.write_text("".join(lines[:cut + 1]), encoding="utf-8")
                for left in (events.parent / "sessions").glob("lite-fix.2.*"):  # the open fix's launch files
                    left.unlink()
                run.answer("lite-fix.2", committing("fixture/third.py", "THIRD = 3\n"))

                self.finish(run, "done")

                self.assertEqual(len(self.rounds_of(run, self.child(run, "direct"))), 1)
                self.assertEqual(self.stops_named(run, "direct-review"), [])

    def test_a_replaced_runs_child_processes_are_ended_before_the_new_run_starts(self):
        run = self.two_rounds(CLEAN_REREVIEW, **{"lite-fix.2": dict(
            committing("fixture/third.py", "THIRD = 3\n"), sleep=120)})
        run.deliver_until(lambda: self.second_fix_open(run))
        with mock.patch.dict(os.environ, {"PATH": run.env["PATH"]}):  # the fake forge leaves `ps` off this PATH
            started = [(e["pid"], e["started"]) for path in run.run_dirs() for e in run.events(path)
                       if e["event"] == "process_started" and engine_stop.same_process(e["pid"], e["started"])]
            self.assertTrue(started)
            run.edit_issue(body=DEFAULT_BODY + "\nA later note.\n")
            run.answer("lite-rereview.1", CLEAN_REREVIEW)

            run.deliver()

            self.assertEqual([pid for pid, at in started if engine_stop.same_process(pid, at)], [])

    def second_fix_open(self, run: StubbedRun) -> bool:
        """Whether the direct child has entered `lite-fix` a second time and the stand-in's second fix is open."""
        try:
            return run.asleep("lite-fix.2") and any(
                e["event"] == "step_entered" and e["step"] == "lite-fix" and e["visit"] > 1
                for e in run.events(self.child(run, "direct")))
        except (FileNotFoundError, ValueError, IndexError):
            return False  # a run directory was being published or an event line was being written


class AnswerRouteTest(Scenario):
    two_rounds = RoundsTest.two_rounds

    def test_an_answer_naming_a_round_reaches_the_next_fix_with_the_stopped_finding(self):
        run = self.two_rounds({"verdict": "findings", "findings": [dict(NEW, restates="round-1:1")]})
        self.stopped(run, run.deliver(), "direct-review", "owner-decision")
        text = "Decline round-1:1: the contract requires the shell call."
        answer = run.tmp / "answer.txt"
        answer.write_text(text, encoding="utf-8")
        before = len(run.launches())
        # the new direct child runs its steps again: the effects of the first child's sessions cannot run twice
        run.answer("implement#2", {"reply": IMPLEMENTED["reply"], "same_head": {}})
        run.answer("lite-fix#3", {"reply": {"status": "done", "notes": "n", "tests": [], "declines": []},
                                  "same_head": {}})
        run.answer("lite-rereview#3", CLEAN_REREVIEW)

        done = run.deliver(answer=answer)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        (root,) = run.runs()
        continued = [e for e in run.events(root) if e["event"] == "run_continued"]
        self.assertEqual([e.get("answer") for e in continued], [text])
        self.assertEqual(len([c for c in run.children(root) if json.loads(
            (c / "run.json").read_text("utf-8"))["procedure"] == "direct"]), 2)
        fix = next(launch for launch in run.launches()[before:] if launch["key"] == "lite-fix")
        for word in (text, "round-1:1", NEW["summary"]):
            self.assertIn(word, fix["prompt"])


GONE = {"verdict": "no-longer-applies", "details": "d", "evidence": "greet() already returns the greeting."}
OVER_THE_RULE = lane_cases.LaneTest.OVER_THE_RULE


class IssueMovedTest(Scenario):
    def stopped_at_setup(self) -> StubbedRun:
        """A run of the direct-lane body that setup stopped before any claim, its issue then answering `APPLIES`."""
        run = self.stubbed(replies={**REFUSED_REPLIES, "applies": GONE})
        self.stopped(run, run.deliver(), "setup", "owner-decision")
        run.answer("applies", APPLIES)
        return run

    def superseded_once(self, run: StubbedRun) -> None:
        old = run.events(run.runs()[0])
        self.assertEqual([e for e in old if e["event"] == "stop_reached"][-1]["stop"], "superseded")
        self.assertEqual([e for e in old if e["event"] == "stop_reached"][-1]["need"], "nothing")

    def test_an_edited_issue_body_supersedes_the_open_run_and_the_new_run_reads_the_lane_again(self):
        run = self.stopped_at_setup()
        run.edit_issue(body=OVER_THE_RULE)

        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.assertEqual(len(run.runs()), 2)
        self.superseded_once(run)
        self.assertIn(("lane", "standard"), run.transitions(run.runs()[1]))
        first, second = (run.events(path)[0] for path in run.runs())
        self.assertEqual([(e["event"], e["state"]) for e in (first, second)], [("issue_read", "open")] * 2)
        self.assertNotEqual(first["digest"], second["digest"])

    def test_a_closed_issue_supersedes_the_open_run(self):
        run = self.stopped_at_setup()
        run.edit_issue(state="closed")

        self.stopped(run, run.deliver(), "setup", "owner-decision")

        self.assertEqual(len(run.runs()), 2)
        self.superseded_once(run)
        self.assertEqual(run.events(run.runs()[1])[0]["state"], "closed")

    def test_an_issue_edited_after_its_claim_ends_the_claim_and_the_new_run_delivers_under_its_own_holder(self):
        run = self.stubbed(body=OVER_THE_RULE, replies=REFUSED_REPLIES)
        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")
        (claimed,) = run.claims()
        run.edit_issue(body=DEFAULT_BODY)

        self.finish(run, "done")

        old, new = run.runs()
        holders = [json.loads((path / "run.json").read_text("utf-8"))["inputs"]["holder"] for path in (old, new)]
        self.assertEqual(holders[1].rsplit("/", 1)[-1], new.name)
        self.assertNotEqual(holders[0], holders[1])
        children = [c for c in run.children(new) if json.loads((c / "run.json").read_text("utf-8"))["procedure"] == "setup"]
        self.assertIn(("acquire", "acquired"), run.transitions(children[0]))
        self.assertIn(("lane", "direct"), run.transitions(new))
        self.assertEqual(claimed.fields["holder"], holders[0])
        self.assertEqual(run.claims(), [])

    def test_a_claim_release_that_fails_leaves_the_open_run_and_its_claim_for_the_next_deliver_to_retry(self):
        run = self.stubbed(body=OVER_THE_RULE, replies=REFUSED_REPLIES)
        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")
        (claimed,) = run.claims()
        before = [(path.name, run.events(path)) for path in run.run_dirs()]
        run.edit_issue(body=DEFAULT_BODY)
        path = run.forge.state / "store.json"
        store = json.loads(path.read_text("utf-8"))
        store["fail_once"] = ["post"] * 3  # every try of the release's end marker fails
        path.write_text(json.dumps(store), encoding="utf-8")

        refused = run.deliver()

        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertEqual([(p.name, run.events(p)) for p in run.run_dirs()], before)
        self.assertEqual([c.fields["holder"] for c in run.claims()], [claimed.fields["holder"]])

        self.finish(run, "done")  # the failure was one-shot: the retry ends the claim and the new run takes its own

        self.assertEqual(len(run.runs()), 2)
        self.superseded_once(run)
        self.assertEqual(run.claims(), [])

    def test_a_held_run_of_a_closed_issue_continues_its_closing(self):
        run = self.stubbed(body=SPLIT_BODY, blocks=(50,), fail_once=("add_label:needs-verification",),
                           replies={"hold-draft": drafted(EVIDENCE_CHECK, HUMAN_CHECK)})
        self.finish(run, "hold", "owner-decision")
        run.edit_issue(state="closed", body=SPLIT_BODY.replace("- [ ]", "- [x]", 1))

        self.finish(run, "done")

        (root,) = run.runs()
        events = run.events(root)
        self.assertEqual([e["step"] for e in events if e["event"] == "run_continued"], ["closing"])
        self.assertEqual([e for e in events if e["event"] == "stop_reached" and e["stop"] == "superseded"], [])

    def test_an_answer_is_refused_for_a_run_its_issue_moved_from(self):
        run = self.stubbed(replies={
            "lite-review": lite_findings(),
            "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
            "lite-rereview": {"verdict": "findings", "findings": [dict(FINDING, restates="lite-review:1")]}})
        self.finish(run, "direct-review", "owner-decision")
        before = run.events(run.runs()[0])
        run.edit_issue(body=DEFAULT_BODY + "\nA later note.\n")
        answer = run.tmp / "answer.txt"
        answer.write_text("Decline lite-review:1.", encoding="utf-8")

        done = run.deliver(answer=answer)

        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(run.events(run.runs()[0]), before)
        self.assertEqual(len(run.runs()), 1)


if __name__ == "__main__":
    unittest.main()
