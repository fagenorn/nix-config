"""An issue that moved under an open run of the direct route in a stubbed run: an edited or closed issue supersedes
the run, a claim release that fails is retried, and an answer for a moved run is refused.

Split from tests/test_engine_stubbed_rounds_on_dotnet.py so that each module records at most 180 s (issue 2124). The cases run no
`deliver` procedure beyond the ones tests/test_engine_stubbed_run_on_dotnet.py judges, so the module's coverage scope is empty and
its runs take their fixtures from its own `FIXTURES`.
"""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING, Scenario, committing, lite_findings
from tests.engine_stubbed_world import DEFAULT_BODY, EVIDENCE_CHECK, IMPLEMENTED, StubbedRun, drafted
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_stubbed_close_out_continue_on_dotnet import HUMAN_CHECK, SPLIT_BODY
from tests import test_engine_stubbed_run_on_dotnet as lane_cases

TIER = "integration"  # every case builds a repository and runs the engine and the fake forge as child processes

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


GONE = {"reply": {"status": "no-longer-applies", "start_head": "", "commit": "", "notes": "", "acceptance": [],
                  "sensitive": False, "ineligible": False, "tests": [],
                  "obsolete_facts": "fixture/greet.py already returns the greeting."}}
OVER_THE_RULE = lane_cases.LaneTest.OVER_THE_RULE


class IssueMovedTest(Scenario):
    def stopped_at_gone(self) -> StubbedRun:
        """A run of the direct-lane body whose implementer answered `GONE` and stopped it for the owner, its issue then
        answering `IMPLEMENTED`."""
        run = self.stubbed(replies={**REFUSED_REPLIES, "implement": GONE})
        self.stopped(run, run.deliver(), "gone", "owner-decision")
        run.answer("implement", IMPLEMENTED)
        return run

    def superseded_once(self, run: StubbedRun) -> None:
        old = run.events(run.runs()[0])
        self.assertEqual([e for e in old if e["event"] == "stop_reached"][-1]["stop"], "superseded")
        self.assertEqual([e for e in old if e["event"] == "stop_reached"][-1]["need"], "nothing")

    def test_an_it_does_apply_answer_at_the_gone_stop_of_a_direct_run_runs_implement_again_with_it_and_goes_on(self):
        run = self.stubbed(replies={**REFUSED_REPLIES, "implement": GONE})
        self.stopped(run, run.deliver(), "gone", "owner-decision")
        run.answer("implement", IMPLEMENTED)
        run.answer("answer-apply", {"reply": {"status": "done", "notes": "already in the worktree", "tests": [],
                                              "declines": []}, "same_head": {}})
        answer = run.tmp / "answer.txt"
        answer.write_text("it does apply", encoding="utf-8")

        done = run.deliver(answer=answer)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.keys(run)[:3], ["implement", "answer-apply", "implement"])  # and on to the review
        first, applied, second = run.launches()[:3]
        self.assertNotIn("BEGIN OWNER ANSWER", first["prompt"])
        self.assertIn("it does apply", applied["prompt"])
        self.assertIn("it does apply", second["prompt"])
        # each launch records the worktree's `HEAD` and `git status --porcelain` before its effects: answer-apply, run at
        # a gone answer, made no commit (the second implement starts at the first's head) and changed no file
        self.assertEqual((applied["head"], applied["status"]), (first["head"], first["status"]))
        self.assertEqual((second["head"], second["status"]), (first["head"], first["status"]))

    def test_an_edited_issue_body_supersedes_the_open_run_and_the_new_run_reads_the_lane_again(self):
        run = self.stopped_at_gone()
        run.edit_issue(body=OVER_THE_RULE)

        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.assertEqual(len(run.runs()), 2)
        self.superseded_once(run)
        self.assertIn(("lane", "standard"), run.transitions(run.runs()[1]))
        first, second = (run.events(path)[1] for path in run.runs())  # behind `run_started`
        self.assertEqual([(e["event"], e["state"]) for e in (first, second)], [("issue_read", "open")] * 2)
        self.assertNotEqual(first["digest"], second["digest"])

    def test_a_closed_issue_supersedes_the_open_run(self):
        run = self.stopped_at_gone()
        run.edit_issue(state="closed")

        self.stopped(run, run.deliver(), "setup", "owner-decision")

        self.assertEqual(len(run.runs()), 2)
        self.superseded_once(run)
        self.assertEqual(run.events(run.runs()[1])[1]["state"], "closed")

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
