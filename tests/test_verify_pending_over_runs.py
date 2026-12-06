"""A check over the next N runs of a workflow is counted by the runner and judged by its command (#2277).

Runner passes over a held issue against ForgeWorld, with a stand-in judge script run as a real child: the runner
lists the workflow's runs created after the hold (or after a Run it again answer), waits until the first N have
finished, hands them to the judge as `VERIFY_PENDING_RUNS`, and takes the judge's exit as the verdict, with no
sprint or engine state read. A paid check asks for approval once its window is complete; a long wait for runs is
bounded by its expiry, never by the stale-check waiver.
Run: just agent-workflow-tests
"""
import dataclasses
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from unittest import mock

from agent_tools.verification import verify_card

from .test_verify_pending import ISSUE, SLUG, check, line, ok_check
from .test_verify_pending_owner import OwnerBase

TIER = "integration"  # its cases run PassBase passes against ForgeWorld and spawn real children

JUDGE = f"""#!{sys.executable}
import json, os, sys
path = os.environ.get("VERIFY_PENDING_RUNS")
if path is None:
    print("null")
    sys.exit(0)
with open(path, encoding="utf-8") as handle:
    runs = json.load(handle)
failed = sum(1 for r in runs if r["conclusion"] != "success")
seconds = [r["seconds"] for r in runs if r["seconds"] is not None]
longest = max(seconds) if seconds else None
print(json.dumps({{"ids": [r["id"] for r in runs], "failed": failed, "longest": longest}}))
sys.exit(1 if failed or (longest is not None and longest > 120) else 0)
"""


def listing(since_z, branch="main"):
    """The argv of the per-workflow run listing created at or after `since_z` (already quoted)."""
    return ["api", "--paginate", "--slurp", f"repos/{SLUG}/actions/workflows/ci.yaml/runs?per_page=100"
            f"&branch={branch}&created=%3E%3D{since_z}"]


LISTING = listing("2026-11-06T10%3A00%3A00Z")
OVER_MEMBER = {"runs": 3, "workflow": "ci.yaml", "branch": "main"}
OVER = check(run={"script": "checks/judge.py"}, over=OVER_MEMBER, expires_after_days=30)
COUNT_AFTER_HOLD = "Counted 3 runs of ci.yaml on main after 2026-11-06T10:00:00+00:00: 3 succeeded, 0 did not, longest 60 s."


def run(id, created_at, status="completed", conclusion="success", seconds=60):
    """One workflow run item of the forge's listing."""
    started = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    ended = started + timedelta(seconds=seconds)
    return {"id": id, "created_at": created_at, "run_started_at": created_at,
            "updated_at": ended.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "status": status,
            "conclusion": conclusion, "head_sha": "d" * 40}


AFTER_HOLD = (run(101, "2026-11-06T10:05:00Z"), run(102, "2026-11-06T10:10:00Z"), run(103, "2026-11-06T10:15:00Z"))
REJECTED = (run(101, "2026-11-06T10:05:00Z"), run(102, "2026-11-06T10:10:00Z", seconds=300),
            run(103, "2026-11-06T10:15:00Z"))


class OverRunsTest(OwnerBase):
    def setUp(self):
        super().setUp()
        home = self.enterContext(tempfile.TemporaryDirectory())  # empty: no sprint or engine state to read
        patch = mock.patch.dict(os.environ, {"HOME": home, "VERIFY_PENDING_RUNS": "/nonexistent/stale.json"})
        patch.start()
        self.addCleanup(patch.stop)
        checks = self.world.checkout / "checks"
        checks.mkdir()
        judge = checks / "judge.py"
        judge.write_text(JUDGE, encoding="utf-8")
        judge.chmod(0o755)

    def answer(self, *items, argv=LISTING, total=None):
        self.world.respond_json("gh", argv, [{"total_count": len(items) if total is None else total,
                                              "workflow_runs": list(items)}])

    def output(self, state, line_at=0):
        marker = [m for m in self.markers("verify-result") if m.fields["state"] == state][-1]
        return verify_card.unfenced(marker.body)[1].splitlines()[line_at]

    def test_a_check_over_the_next_three_runs_is_counted_and_judged_with_no_sprint_state(self):
        self.hold(OVER)
        self.answer(run(99, "2026-11-06T09:00:00Z"), run(100, "2026-11-06T10:00:00Z"),
                    run(101, "2026-11-06T10:05:00Z"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.results(), [])
        self.assertEqual(self.prompts(), [])
        same = "2026-11-06T10:10:00Z"
        self.answer(run(104, same), run(103, same), run(102, same), run(100, "2026-11-06T10:00:00Z"),
                    run(101, "2026-11-06T10:05:00Z"), run(99, "2026-11-06T09:00:00Z"))
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(self.world.issue()["state"], "closed")
        passed = [m for m in self.markers("verify-result") if m.fields["state"] == "pass"][-1]
        self.assertIn('"ids": [101, 102, 103]', passed.body)
        self.assertEqual(self.output("pass", -1), COUNT_AFTER_HOLD)

    def test_a_run_still_in_progress_among_the_first_three_waits(self):
        self.hold(OVER)
        self.answer(run(101, "2026-11-06T10:05:00Z"), run(102, "2026-11-06T10:10:00Z", status="in_progress"),
                    run(103, "2026-11-06T10:15:00Z"), run(104, "2026-11-06T10:20:00Z"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.results(), [])

    def test_a_judge_that_rejects_three_successful_runs_raises_the_failure_card_with_the_numbers(self):
        self.hold(OVER)
        self.answer(*REJECTED)
        self.earlier_fails()
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "fail", "changed"))
        card, = self.prompts("verify-failure")
        self.assertIn("Counted 3 runs of ci.yaml on main after 2026-11-06T10:00:00+00:00: "
                      "3 succeeded, 0 did not, longest 300 s.", card.body)
        self.assertIn('"longest": 300', card.body)

    def test_failing_runs_raise_the_failure_card_with_the_numbers(self):
        self.hold(OVER)
        self.answer(*(run(i, f"2026-11-06T10:{i - 96:02d}:00Z", conclusion="failure") for i in (101, 102, 103)))
        self.earlier_fails()
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "fail", "changed"))
        self.assertEqual(self.results(), ["fail"])
        card, = self.prompts("verify-failure")
        self.assertIn("Counted 3 runs of ci.yaml on main after 2026-11-06T10:00:00+00:00: "
                      "0 succeeded, 3 did not, longest 60 s.", card.body)
        self.assertIn('"failed": 3', card.body)

    def test_a_run_listed_on_two_pages_counts_once(self):
        self.hold(OVER)
        self.answer(run(101, "2026-11-06T10:05:00Z"), run(101, "2026-11-06T10:05:00Z"),
                    run(102, "2026-11-06T10:10:00Z"), total=3)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.results(), [])
        self.answer(*AFTER_HOLD, run(103, "2026-11-06T10:15:00Z"), total=4)
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        passed = [m for m in self.markers("verify-result") if m.fields["state"] == "pass"][-1]
        self.assertIn('"ids": [101, 102, 103]', passed.body)

    def test_a_run_listed_twice_with_different_content_refuses_the_listing(self):
        self.hold(OVER)
        self.answer(run(101, "2026-11-06T10:05:00Z", status="in_progress"), run(101, "2026-11-06T10:05:00Z"),
                    run(102, "2026-11-06T10:10:00Z"), run(103, "2026-11-06T10:15:00Z"))
        self.assertIn(line(None, None, "skipped", "forge_error"), self.run_pass())
        self.assertEqual(self.results(), [])

    def test_an_expired_window_keeps_its_count_in_the_result_and_the_card(self):
        self.hold(OVER)
        self.answer(run(101, "2026-11-06T10:05:00Z"), run(102, "2026-11-06T10:10:00Z"),
                    run(103, "2026-11-06T10:15:00Z", status="in_progress"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.advance("2026-12-07T10:00:00Z")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "expired", "changed"))
        counted = "Counted 2 of 3 runs of ci.yaml on main after 2026-11-06T10:00:00+00:00; waiting for the rest."
        self.assertEqual(self.output("expired"), counted)
        card, = self.prompts("verify-failure")
        self.assertIn(counted, card.body)

    def test_run_again_counts_the_runs_after_the_answer(self):
        self.hold(OVER)
        self.answer(*REJECTED)
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        self.advance("2026-11-07T10:00:00Z")
        self.tick(card.comment_id, "Run it again")
        self.advance("2026-11-07T12:00:00Z")
        after = listing("2026-11-07T10%3A00%3A00Z")
        self.answer(*REJECTED, run(201, "2026-11-07T10:30:00Z"), run(202, "2026-11-07T10:40:00Z"),
                    run(203, "2026-11-07T10:50:00Z"), argv=after)
        mark = len(self.world.argvs("gh"))
        self.run_pass()
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        passed = [m for m in self.markers("verify-result") if m.fields["state"] == "pass"][-1]
        self.assertIn('"ids": [201, 202, 203]', passed.body)
        self.assertIn("after 2026-11-07T10:00:00+00:00: 3 succeeded, 0 did not, longest 60 s.", passed.body)
        self.assertIn(after, self.world.argvs("gh")[mark:])
        self.assertNotIn(LISTING, self.world.argvs("gh")[mark:])

    def test_a_check_without_over_gets_no_runs_file(self):
        self.hold(check(run={"script": "checks/judge.py"}))
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(self.output("pass"), "null")

    def test_a_truncated_run_listing_records_nothing(self):
        self.hold(OVER)
        self.answer(run(101, "2026-11-06T10:05:00Z"), total=150)
        self.assertIn(line(None, None, "skipped", "forge_error"), self.run_pass())
        self.assertEqual(self.results(), [])

    def test_a_run_listing_refused_by_the_forge_is_could_not_run_and_the_next_check_runs(self):
        for stderr, cause in (("gh: API rate limit exceeded (HTTP 429)", "rate_limited"),
                              ("gh: Bad credentials (HTTP 401)", "unauthorized")):
            with self.subTest(cause):
                self.world.respond("gh", LISTING, exit=1, stderr=stderr + "\n")
                self.hold(OVER, ok_check(ac="AC2"))
                self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", cause),
                                                   line(1, "AC2", "pass", "changed")])
                dues = [m for m in self.markers("verify-due") if m.fields["check"] == "0"]
                self.assertEqual(len(dues), 1)
                self.assertEqual([m.fields["ac"] for m in self.markers("verify-result")], ["AC2"])

    def test_an_over_check_with_a_command_outside_verification_is_never_asked_and_never_closes(self):
        for effects in ("none", "paid"):
            with self.subTest(effects):
                self.hold(check(effects=effects, run={"command": "nix-activate"}, over=OVER_MEMBER,
                                expires_after_days=30))
                self.answer(*AFTER_HOLD)
                for _ in range(2):
                    self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "command_not_verification")])
                self.assertEqual(self.prompts(), [])
                self.assertEqual(self.results(), [])
                self.assertEqual(self.world.issue()["state"], "open")

    def test_an_over_check_naming_a_parameterized_command_counts_the_runs_and_runs_it_with_its_arguments(self):
        bindings = {**self.project.bindings, "commands": {**self.project.bindings["commands"], "readonly-query": {
            "argv": ["verify-ok"], "cwd": str(self.world.checkout), "env": [],
            "parameters": [{"name": "query", "kind": "choice", "values": ["relay-outcomes"]},
                           {"name": "hours", "kind": "integer", "min": 1, "max": 168}]}}}
        self.project = dataclasses.replace(self.project, bindings=bindings)
        self.world.respond("verify-ok", ["relay-outcomes", "24"], exit=0, stdout="verify-ok ran\n")
        self.hold(check(run={"command": "readonly-query", "args": ["relay-outcomes", "24"]}, over=OVER_MEMBER,
                        expires_after_days=30))
        self.answer(run(101, "2026-11-06T10:05:00Z"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.answer(*AFTER_HOLD)
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(self.world.argvs("verify-ok"), [["relay-outcomes", "24"]])

    def test_a_paid_check_over_the_next_runs_asks_for_approval_only_once_its_window_is_complete(self):
        self.hold(check(effects="paid", run={"script": "checks/judge.py"}, over=OVER_MEMBER, expires_after_days=30))
        self.answer(run(101, "2026-11-06T10:05:00Z"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.prompts("verify-approve"), [])
        self.answer(*AFTER_HOLD)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        prompt, = self.prompts("verify-approve")
        self.assertEqual(self.results(), [])
        self.tick(prompt.comment_id, "Run it")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(len(self.prompts("verify-approve")), 1)

    def test_a_long_wait_for_runs_gets_no_waiver_and_expires_into_the_card(self):
        self.hold(OVER)
        self.answer(run(101, "2026-11-06T10:05:00Z"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.advance("2026-11-14T10:00:00Z")  # past the seven-day stale age, before the 30-day expiry
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.prompts("verify-stale-check"), [])
        self.advance("2026-12-07T10:00:00Z")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "expired", "changed"))
        self.assertEqual(len(self.prompts("verify-failure")), 1)

    def test_a_branch_with_a_plus_reaches_the_forge_encoded(self):
        self.hold(check(run={"script": "checks/judge.py"},
                        over={"runs": 3, "workflow": "ci.yaml", "branch": "release+fix"}, expires_after_days=30))
        encoded = listing("2026-11-06T10%3A00%3A00Z", branch="release%2Bfix")
        self.answer(*AFTER_HOLD, argv=encoded)
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertIn(encoded, self.world.argvs("gh"))
