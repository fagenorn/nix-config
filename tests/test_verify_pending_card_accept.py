"""Accept as it is, with a reason, on a failed or expired held check's card closes the issue (#2290).

Runner passes over a held issue against ForgeWorld.
Run: just agent-workflow-tests
"""
from agent_tools.verification import verify_answer

from .test_verify_pending import ISSUE, SLUG, bkey, check, line, marker, result, stored_comment
from .test_verify_pending_failure_card import due_long_ago
from .test_verify_pending_owner import OwnerBase

TIER = "integration"  # its cases run PassBase passes against ForgeWorld and spawn real children

WORDS = "Slow host.\nKnown since May."


class AcceptTest(OwnerBase):
    def counting_card(self, *checks):
        """Failing `checks` held and a pass that counts the failure and posts the card."""
        self.hold(*checks)
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        return card

    def accept(self, card, note=WORDS):
        """The console's accept answer, with the issue read as open."""
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], {"number": ISSUE, "state": "open"})
        verify_answer.answer_prompt(SLUG, ISSUE, card.comment_id, "accept",
                                    version=verify_answer.content_version(card), note=note)

    def closed(self):
        return self.markers("verify-closed")[0]

    def live_ids(self):
        return [p.comment_id for p in self.live_prompts()]

    def test_accept_with_a_reason_closes_the_held_issue_with_the_words_recorded(self):
        card = self.counting_card(check(run={"command": "check-bad"}))
        self.accept(card, "Slow host.\nKnown since May.")
        lines = self.run_pass()
        self.assertEqual(self.results(), ["fail", "accepted"])
        accepted = self.markers("verify-result")[1]
        self.assertIn("Reason given when accepting:\n> Slow host.\n> Known since May.", accepted.body)
        self.assertEqual(accepted.fields["owner"], str(card.comment_id))
        self.assertEqual(self.closed().fields["outcome"], "accepted")
        self.assertIn("Accepted as it is: AC1.", self.closed().body)
        issue = self.world.issue()
        self.assertEqual((issue["state"], issue["state_reason"], issue["labels"]), ("closed", "completed", []))
        self.assertEqual(lines[-1], line(None, None, "closed", "accepted"))

    def test_an_accepted_check_beside_a_legacy_rejected_one_closes_the_issue_completed(self):
        first, second = check(run={"command": "check-ok"}), check(ac="AC2", run={"command": "check-ok"})
        key = bkey(first, second)
        self.hold(first, second, extra=[stored_comment(11, result(key, 0, "rejected")),
                                        stored_comment(12, result(key, 1, "accepted", ac="AC2"))])
        self.run_pass()
        self.assertEqual(self.closed().fields["outcome"], "accepted")
        issue = self.world.issue()
        self.assertEqual((issue["state"], issue["state_reason"]), ("closed", "completed"))

    def test_an_accept_ticked_without_words_is_not_an_answer(self):
        card = self.counting_card(check(run={"command": "check-bad"}))
        self.tick(card.comment_id, "Accept as it is")
        self.assertIn(line(0, "AC1", "pending", "reason_missing"), self.run_pass())
        self.assertEqual(self.results(), ["fail"])
        self.assertEqual(self.world.issue()["state"], "open")
        self.assertIn(card.comment_id, self.live_ids())

    def test_accepting_an_expired_check_closes_it_completed(self):
        c = check(run={"command": "check-later"})
        self.hold(c, extra=due_long_ago(c))
        self.run_pass()
        card, = self.prompts("verify-failure")
        self.accept(card)
        self.run_pass()
        self.assertEqual(self.results(), ["expired", "accepted"])
        self.assertEqual(self.closed().fields["outcome"], "accepted")
        self.assertEqual(self.world.issue()["state_reason"], "completed")

    def test_accepting_one_check_closes_the_issue_and_keeps_the_others_results(self):
        card = self.counting_card(check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-later"}))
        self.accept(card)
        self.run_pass()
        issue = self.world.issue()
        self.assertEqual((issue["state"], issue["state_reason"]), ("closed", "completed"))
        self.assertEqual(self.closed().fields["outcome"], "accepted")
        self.assertIn("Accepted as it is: AC1. Not checked: AC2.", self.closed().body)
        self.assertEqual([(m.fields["check"], m.fields["state"]) for m in self.markers("verify-result")],
                         [("0", "fail"), ("0", "accepted")])

    def test_a_criterion_with_an_accepted_check_is_not_listed_as_verified_beside_its_passing_check(self):
        card = self.counting_card(check(run={"command": "check-bad"}), check(run={"command": "check-ok"}))
        self.accept(card)
        self.run_pass()
        self.assertEqual(self.closed().body.split("\n")[1], "Accepted as it is: AC1.")

    def test_a_criterion_with_a_check_not_run_is_not_listed_as_verified(self):
        card = self.counting_card(check(run={"command": "check-bad"}), check(run={"command": "check-later"}),
                                  check(ac="AC2", run={"command": "check-ok"}))
        self.accept(card)
        self.run_pass()
        self.assertEqual(self.closed().body.split("\n")[1], "Accepted as it is: AC1. Verified: AC2. Not checked: AC1.")

    def test_the_words_reach_every_carded_check_before_the_issue_closes(self):
        first, second = check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-bad"})
        card = self.counting_card(first, second)
        self.assertEqual(card.fields["checks"], "0+1")
        self.accept(card)
        taken = max(c["id"] for c in self.world.stored()) + 1
        self.world.append_comment(stored_comment(taken, marker(
            "verify-run", {"block": bkey(first, second), "check": "1", "host": "eleven-m5"})))
        self.run_pass()
        self.assertEqual([(m.fields["check"], m.fields["state"]) for m in self.markers("verify-result")
                          if m.fields["state"] == "accepted"], [("0", "accepted")])
        self.assertEqual(self.world.issue()["state"], "open")
        self.assertIn(card.comment_id, self.live_ids())
        self.advance("2026-11-06T10:31:00Z")  # past the lease of the claim that was taken at 10:00
        self.run_pass()
        accepted = [m for m in self.markers("verify-result") if m.fields["state"] == "accepted"]
        self.assertEqual(sorted(m.fields["check"] for m in accepted), ["0", "1"])
        for m in accepted:
            self.assertIn("Reason given when accepting:\n> Slow host.\n> Known since May.", m.body)
        self.assertEqual(len(self.markers("verify-closed")), 1)
        self.assertEqual(self.world.issue()["state"], "closed")
        self.assertEqual(self.world.issue()["state_reason"], "completed")
