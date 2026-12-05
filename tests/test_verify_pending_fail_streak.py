"""A failing unattended check counts as failed only after three passes agree.

Runner passes over a held issue against ForgeWorld, the check's command answering a scripted sequence: the
first two failing runs are only noted, the third records the failure; a pass in between settles the check
and no later failure counts; a pass that could not run neither counts toward the streak nor clears it.
Run: just agent-workflow-tests
"""
import json
from datetime import datetime
from email.utils import format_datetime
from unittest import mock

from agent_tools.claims import forge_markers as fm
from agent_tools.system.forge_api import ForgeError

from .test_verify_pending import ISSUE, SLUG, PassBase, check, line

TIER = "integration"  # its pass cases run PassBase passes against ForgeWorld and spawn real children

RATE_LIMITED = "gh: API rate limit exceeded for user ID 1 (HTTP 429)\n"


class FailStreakTest(PassBase):
    def hold_bad(self):
        """A failing check beside one that never settles, so a pass of the first leaves the issue open."""
        self.hold(check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-later"}))

    def script(self, outcome):
        """Make the command of AC1 answer `outcome`: fail, pass or limited."""
        exit_code, stderr = {"fail": (1, ""), "pass": (0, ""), "limited": (1, RATE_LIMITED)}[outcome]
        self.world.respond("verify-bad", [], exit=exit_code, stderr=stderr)

    def ac1(self, outcome):
        """One pass with AC1 answering `outcome`: the line of AC1."""
        self.script(outcome)
        return self.run_pass()[0]

    def recorded(self):
        return [m.fields["state"] for m in self.markers("verify-result")]

    def advance(self, at):
        """Move the forge's clock after the store exists: the Date header and new comments' time."""
        stamp = datetime.fromisoformat(at.replace("Z", "+00:00"))
        self.world.respond("gh", ["api", "--include", "rate_limit"],
                           stdout=f"HTTP/2.0 200 OK\r\nDate: {format_datetime(stamp, usegmt=True)}\r\n\r\n{{}}")
        path = self.world.state / "store.json"
        store = json.loads(path.read_text("utf-8"))
        store["clock"] = at
        path.write_text(json.dumps(store), encoding="utf-8")

    def failed(self):
        return "verification-failed" in self.world.issue()["labels"]

    def test_three_failing_passes_in_a_row_count_as_failed(self):
        self.hold_bad()
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_2_of_3"))
        self.assertEqual((self.recorded(), self.failed()), ([], False))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "fail", "changed"))
        self.assertEqual((self.recorded(), self.failed()), (["fail"], True))

    def test_a_pass_in_between_clears_the_streak(self):
        self.hold_bad()
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        self.assertEqual(self.ac1("pass"), line(0, "AC1", "pass", "changed"))
        for _ in range(2):
            self.assertEqual(self.ac1("fail"), line(0, "AC1", "pass", "resolved"))
        self.assertEqual((self.recorded(), self.failed()), (["pass"], False))

    def test_a_run_that_could_not_run_neither_counts_nor_clears(self):
        self.hold_bad()
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        self.assertEqual(self.ac1("limited"), line(0, "AC1", "could_not_run", "rate_limited"))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_2_of_3"))
        self.assertEqual(self.ac1("limited"), line(0, "AC1", "could_not_run", "rate_limited"))
        self.assertEqual((self.recorded(), self.failed()), ([], False))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "fail", "changed"))
        self.assertEqual((self.recorded(), self.failed()), (["fail"], True))

    def test_the_streak_of_one_check_is_not_the_streak_of_another(self):
        self.hold(check(run={"command": "check-bad"}), check(run={"command": "check-bad"}))
        for seen in ("fail_1_of_3", "fail_2_of_3", "changed"):
            self.assertEqual([(entry["check"], entry["reason"]) for entry in self.run_pass()],
                             [(0, seen), (1, seen)])

    def test_ending_a_pass_result_does_not_revive_the_failures_before_it(self):
        self.hold_bad()
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_2_of_3"))
        self.assertEqual(self.ac1("pass"), line(0, "AC1", "pass", "changed"))
        passed, = self.markers("verify-result")
        fm.end(SLUG, ISSUE, passed.comment_id, "retracted")
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))

    def test_a_pass_whose_result_never_reached_the_forge_still_clears_the_streak(self):
        self.hold_bad()
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        post = fm.post

        def refuse_results(slug, issue, body):
            if "agent:verify-result" in body:
                raise ForgeError("gh_failed", "result refused")
            return post(slug, issue, body)

        with mock.patch.object(fm, "post", refuse_results):
            self.assertEqual(self.ac1("pass"), line(None, None, "skipped", "forge_error"))
        self.assertEqual(self.recorded(), [])
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_2_of_3"))
        self.assertEqual((self.recorded(), self.failed()), ([], False))

    def test_a_pass_clears_the_streak_in_one_write_even_when_a_forge_end_is_refused(self):
        self.hold_bad()
        for seen in ("fail_1_of_3", "fail_2_of_3"):
            self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", seen))
        ended = []
        end = fm.end

        def refuse_second_end(slug, issue, comment_id, reason):
            ended.append(comment_id)
            if len(ended) > 1:
                raise ForgeError("gh_failed", "end refused")
            return end(slug, issue, comment_id, reason)

        post = fm.post

        def refuse_results(slug, issue, body):
            if "agent:verify-result" in body:
                raise ForgeError("gh_failed", "result refused")
            return post(slug, issue, body)

        with mock.patch.object(fm, "end", refuse_second_end), mock.patch.object(fm, "post", refuse_results):
            self.assertEqual(self.ac1("pass"), line(None, None, "skipped", "forge_error"))
        self.assertEqual(self.recorded(), [])
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_2_of_3"))
        self.assertEqual((self.recorded(), self.failed()), ([], False))

    def test_the_first_failing_run_starts_the_expiry_clock(self):
        self.hold(check(run={"command": "check-bad"}, expires_after_days=1),
                  check(ac="AC2", run={"command": "check-later"}))
        self.assertEqual(self.ac1("fail"), line(0, "AC1", "pending", "fail_1_of_3"))
        self.advance("2026-11-08T10:00:00Z")
        self.assertEqual(self.ac1("pass"), line(0, "AC1", "expired", "changed"))
        self.assertEqual(self.recorded(), ["expired"])
