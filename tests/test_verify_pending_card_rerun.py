"""Run it again on a failed or expired held check's card runs the carded checks again (#2290).

Runner passes over a held issue against ForgeWorld.
Run: just agent-workflow-tests
"""
from agent_tools.claims import forge_markers as fm
from agent_tools.verification import verify_answer, verify_card, verify_owner

from .test_verify_pending import ISSUE, RETIRED, SLUG, bkey, check, line, marker, ok_check, result, stored_comment
from .test_verify_pending_failure_card import SENTENCE_TAIL, due_long_ago
from .test_verify_pending_owner import OwnerBase, ask_check, post_end

TIER = "integration"  # its cases run PassBase passes against ForgeWorld and spawn real children


class RunAgainTest(OwnerBase):
    def expired_card(self):
        """An expired `check-later` and its card, after one pass."""
        c = check(run={"command": "check-later"})
        self.hold(c, extra=due_long_ago(c))
        self.run_pass()
        card, = self.prompts("verify-failure")
        return c, card

    def counting_card(self, *checks):
        """Failing `checks` held and a pass that counts the failure and posts the card."""
        self.hold(*checks)
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        return card

    def live_ids(self):
        return [p.comment_id for p in self.live_prompts()]

    def test_run_again_on_an_expired_check_runs_it_in_the_same_pass(self):
        _, card = self.expired_card()
        self.tick(card.comment_id, "Run it again")
        self.world.respond("verify-later", [], exit=0, stdout="verify-later ran\n")
        lines = self.run_pass()
        self.assertEqual(lines[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(self.results(), ["expired", "rerun", "pass"])
        self.assertEqual(self.spawned("verify-later"), 1)
        self.assertEqual(self.world.issue()["state"], "closed")
        self.assertIn(post_end(card.comment_id, "answered"), self.world.argvs("gh"))

    def test_run_again_on_a_failed_check_counts_its_next_failure_at_once(self):
        card = self.counting_card(check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-later"}))
        self.tick(card.comment_id, "Run it again")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "fail", "changed"))
        self.assertEqual(self.results(), ["fail", "rerun", "fail"])
        cards = self.prompts("verify-failure")  # the same pass that recorded the failure raised its card
        self.assertEqual(len(cards), 2)
        live, = [p for p in self.live_prompts() if p.fields["reason"] == "verify-failure"]
        self.assertEqual(live.fields["round"], "2")
        self.assertIn(post_end(card.comment_id, "answered"), self.world.argvs("gh"))

    def test_run_again_restarts_the_expiry_clock(self):
        _, card = self.expired_card()
        self.tick(card.comment_id, "Run it again")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertIn(post_end(11, "rerun"), self.world.argvs("gh"))
        stored = [m for m in (fm.parse(c) for c in self.world.stored()) if m]
        dues = [m for m in stored if m.kind == "verify-due" and fm.is_live(m, stored)]
        self.assertEqual(len(dues), 1)
        self.assertNotEqual(dues[0].comment_id, 11)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet")])

    def test_run_again_on_an_expired_ask_asks_it_afresh(self):
        self.hold(ask_check(expires_after_days=7))
        self.run_pass()
        self.advance("2026-11-20T10:00:00Z")
        self.run_pass()
        card, = self.prompts("verify-failure")
        self.tick(card.comment_id, "Run it again")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pending", "owner_asked"))
        self.assertEqual(len(self.prompts("verify-ask")), 2)
        self.assertEqual(len([p for p in self.live_prompts() if p.fields["reason"] == "verify-ask"]), 1)

    def test_run_again_on_a_failed_act_check_ends_the_old_act_prompt(self):
        self.hold(check(kind="human", reason="hands", run={"act": "Plug the dock in", "then": {"command": "check-bad"}}))
        self.run_pass()
        self.run_pass()
        card, = self.prompts("verify-failure")
        old_act, = self.prompts("verify-act")
        self.tick(card.comment_id, "Run it again")
        self.run_pass()
        self.run_pass()
        acts = [p.comment_id for p in self.live_prompts() if p.fields["reason"] == "verify-act"]
        self.assertEqual(len(self.prompts("verify-act")), 2)
        self.assertNotIn(old_act.comment_id, acts)
        self.assertEqual(len(acts), 1)

    def test_run_again_sent_from_the_console_is_honoured(self):
        _, card = self.expired_card()
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], {"number": ISSUE, "state": "open"})
        verify_answer.answer_prompt(SLUG, ISSUE, card.comment_id, "rerun", version=verify_answer.content_version(card))
        self.world.respond("verify-later", [], exit=0, stdout="verify-later ran\n")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(self.results(), ["expired", "rerun", "pass"])
        self.assertIn(post_end(card.comment_id, "answered"), self.world.argvs("gh"))

    def test_run_again_with_accept_also_ticked_records_nothing(self):
        _, card = self.expired_card()
        self.tick(card.comment_id, "Run it again")
        self.tick(card.comment_id, "Accept as it is")
        self.assertIn(line(0, "AC1", "pending", "owner_ambiguous"), self.run_pass())
        self.assertEqual(self.results(), ["expired"])
        self.assertIn(card.comment_id, self.live_ids())

    def test_a_lost_lease_on_the_second_check_finishes_on_a_later_pass(self):
        first, second = check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-bad"})
        card = self.counting_card(first, second)
        self.assertEqual(card.fields["checks"], "0+1")
        self.tick(card.comment_id, "Run it again")
        taken = max(c["id"] for c in self.world.stored()) + 1
        self.world.append_comment(stored_comment(taken, marker(
            "verify-run", {"block": bkey(first, second), "check": "1", "host": "eleven-m5"})))
        lines = self.run_pass()
        self.assertIn(line(1, "AC2", "pending", "lost_contest"), lines)
        self.assertEqual([m.fields["check"] for m in self.markers("verify-result") if m.fields["state"] == "rerun"],
                         ["0"])
        self.assertIn(card.comment_id, self.live_ids())
        self.advance("2026-11-06T10:31:00Z")  # past the lease of the claim that was taken at 10:00
        self.run_pass()
        reruns = [m for m in self.markers("verify-result") if m.fields["state"] == "rerun"]
        self.assertEqual(sorted(m.fields["check"] for m in reruns), ["0", "1"])
        self.assertEqual({m.fields["owner"] for m in reruns}, {str(card.comment_id)})
        self.assertIn(post_end(card.comment_id, "answered"), self.world.argvs("gh"))


class RunAgainOnARetiredHostTest(OwnerBase):
    """A card that offered Run it again while its host was live, answered or answerable after the host retired."""

    def live_cards(self):
        return [p for p in self.live_prompts() if p.fields["reason"] == "verify-failure"]

    def assert_replaced(self, old_card_id):
        card, = self.live_cards()
        self.assertEqual(card.fields["round"], "2")
        self.assertNotEqual(card.comment_id, old_card_id)
        self.assertEqual(verify_card.box_labels(card.body), (verify_owner.FIX, verify_owner.ACCEPT_AS_IS))

    def test_run_again_ticked_after_the_host_retired_is_not_recorded_and_the_card_is_replaced(self):
        c = ok_check(host="old-box", effects="live")
        self.hold(c, extra=[stored_comment(11, result(bkey(c), 0, "fail", host="old-box"))])
        self.run_pass("mbp")
        old, = self.live_cards()
        self.assertIn(verify_owner.RERUN, verify_card.box_labels(old.body))
        self.tick(old.comment_id, "Run it again")
        self.assertEqual(self.run_pass("mbp", retired=RETIRED), [line(0, "AC1", "pending", "host_retired")])
        self.assertEqual(self.results(), ["fail"])
        self.assert_replaced(old.comment_id)

    def test_a_rerun_recorded_before_the_host_retired_gets_a_new_card(self):
        c = ok_check(host="old-box", effects="live")
        key = bkey(c)
        card = fm.render("owner-action", {"reason": "verify-failure", "block": key, "check": "0", "checks": "0",
                                          "round": "1"}, "A check failed" + SENTENCE_TAIL,
                         verify_card.boxes(ticked=(verify_owner.RERUN,)))
        self.hold(c, extra=[stored_comment(11, result(key, 0, "fail", host="old-box")), stored_comment(12, card),
                            stored_comment(13, result(key, 0, "rerun", host="mbp", owner="12"))])
        self.assertEqual(self.run_pass("mbp", retired=RETIRED), [line(0, "AC1", "pending", "host_retired")])
        self.assertEqual(self.results(), ["fail", "rerun"])
        self.assert_replaced(12)
        new, = self.live_cards()
        self.run_pass("mbp", retired=RETIRED)
        self.assertEqual([p.comment_id for p in self.live_cards()], [new.comment_id])
