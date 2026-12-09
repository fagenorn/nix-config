"""A counted failure or an expiry of a held check raises one failure card per held issue (#2290).

Runner passes over a held issue against ForgeWorld; the card is read back by the console's own inbox reader.
Run: just agent-workflow-tests
"""
import json
import unittest
from unittest import mock

from agent_tools.claims import forge_markers as fm
from agent_tools.verification import verify_card, verify_exec as vx, verify_owner, verify_run as vr

from .test_console_inbox import comment_node, held_issue, page, read
from .test_verify_pending import ISSUE, RETIRED, REV, SLUG, T0, TIP, bkey, check, line, marker, ok_check, result, stored_comment
from .test_verify_pending_owner import OwnerBase, post_end

TIER = "integration"  # its cases run PassBase passes against ForgeWorld and spawn real children

SENTENCE_TAIL = ": file a fix, run it again, or accept it as it is with a reason."


def due_long_ago(c):
    """A `verify-due` marker 22 days before the forge's clock: the check has waited past its 21 days."""
    due = marker("verify-due", {"block": bkey(c), "check": "0", "host": "mbp"})
    return [stored_comment(11, due, at="2026-10-15T10:00:00Z")]


class FailureCardBase(OwnerBase):
    def inbox_items(self):
        """The console inbox items the issue's stored comments read as."""
        node = held_issue(ISSUE, "", [{**comment_node(c["id"], c["body"]), "createdAt": c["created_at"]}
                                      for c in self.world.stored()])
        return read(page([{**node, "repository": {"defaultBranchRef": {"name": "main"}}}]))

    def cards(self):
        return self.prompts("verify-failure")

    def append(self, make):
        """Land one comment of `make(id)` between two passes, with an id no other comment takes."""
        path = self.world.state / "store.json"
        store = json.loads(path.read_text("utf-8"))
        store["comments"].append(make(store["next_id"]))
        store["next_id"] += 1
        path.write_text(json.dumps(store), encoding="utf-8")

    def two_checks_one_failing(self):
        """AC1 fails (counting on the third pass), AC2 cannot judge yet; the card of AC1 is posted."""
        self.world.respond("verify-ok", [], exit=75)
        first, second = check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-ok"})
        self.hold(first, second)
        self.earlier_fails()
        self.run_pass()
        return first, second

    def ac2_fails(self):
        self.world.respond("verify-ok", [], exit=1, stdout="verify-ok ran\n")
        for _ in range(3):
            self.run_pass()


class FailureCardTest(FailureCardBase):
    def test_the_third_failing_pass_raises_one_card_with_the_output(self):
        first = check(run={"command": "check-bad"})
        later = check(ac="AC2", run={"command": "check-later"})
        self.hold(first, later)
        self.earlier_fails()
        self.run_pass()
        card, = self.cards()
        fail, = self.markers("verify-result")
        self.assertEqual(card.fields, {"reason": "verify-failure", "block": bkey(first, later), "check": "0",
                                       "checks": "0", "round": "1"})
        lines = card.body.split("\n")
        self.assertEqual(lines[1], "A check failed" + SENTENCE_TAIL)
        self.assertIn("AC1 failed on mbp.", lines)
        self.assertIn(f"Full result: https://github.com/{SLUG}/issues/{ISSUE}#issuecomment-{fail.comment_id}", lines)
        self.assertIn("verify-bad ran", card.body)
        self.assertTrue(card.body.endswith(verify_card.boxes()))
        self.assertIn("owner-action", self.world.issue()["labels"])

    def test_one_held_issue_shows_one_inbox_card_with_its_output(self):
        self.hold(check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-later"}))
        self.earlier_fails()
        self.run_pass()
        item, = self.inbox_items()
        self.assertEqual((item["kind"], item["answers"]), ("failed-check", ["fix", "rerun", "accept"]))
        self.assertIn("verify-bad ran", item["detail"])

    def test_a_later_pass_posts_no_second_card(self):
        self.hold(check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-later"}))
        self.earlier_fails()
        self.run_pass()
        mark = len(self.world.argvs("gh"))
        self.run_pass()
        self.run_pass()
        self.assertEqual(self.prompt_posts(mark), [])
        self.assertEqual(len(self.cards()), 1)

    def test_an_expiry_raises_one_card_and_leaves_the_issue_open(self):
        c = check(run={"command": "check-later"})
        self.hold(c, extra=due_long_ago(c))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "expired", "changed")])
        card, = self.cards()
        self.assertEqual(card.body.split("\n")[1], "A check ran out of time" + SENTENCE_TAIL)
        self.assertIn("AC1 ran out of time: no result in 21 days.", card.body)
        self.assertIn("Recorded.", card.body)
        self.assertEqual(self.world.issue()["state"], "open")
        self.assertEqual(self.markers("verify-closed"), [])
        self.assertEqual(self.run_pass(), [line(0, "AC1", "expired", "resolved")])
        self.assertEqual(len(self.cards()), 1)

    def test_a_rejected_check_alone_closes_the_issue_as_not_verified(self):
        c = ok_check()
        self.hold(c, extra=[stored_comment(11, result(bkey(c), 0, "rejected"))])
        self.run_pass()
        self.assertEqual(self.markers("verify-closed")[0].body.split("\n")[1], "Not verified: AC1 rejected.")
        self.assertEqual(self.world.issue()["state_reason"], "not_planned")
        self.assertEqual(self.cards(), [])

    def test_a_rejected_check_beside_an_expired_one_leaves_the_issue_open_for_the_card(self):
        first, second = ok_check(), ok_check(ac="AC2")
        self.hold(first, second, extra=[stored_comment(11, result(bkey(first, second), 0, "rejected")),
                                        stored_comment(12, result(bkey(first, second), 1, "expired", ac="AC2"))])
        self.run_pass()
        self.assertEqual(self.markers("verify-closed"), [])
        self.assertEqual(self.world.issue()["state"], "open")
        card, = self.cards()
        self.assertEqual(card.fields["checks"], "1")

    def test_on_fail_ask_raises_the_card_not_a_decision(self):
        self.hold(check(run={"command": "check-bad"}, on_fail="ask"))
        self.earlier_fails()
        self.assertEqual(self.run_pass(), [line(0, "AC1", "fail", "fail_ask")])
        self.assertEqual((self.prompts("verify-decision"), len(self.cards())), ([], 1))
        self.assertNotIn("verification-failed", self.world.issue()["labels"])

    def test_on_expire_ask_raises_the_card_not_a_decision(self):
        c = check(run={"command": "check-later"}, on_expire="ask")
        self.hold(c, extra=due_long_ago(c))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "expired", "changed")])
        self.assertEqual((self.prompts("verify-decision"), len(self.cards())), ([], 1))
        self.assertEqual(self.world.issue()["state"], "open")

    def test_a_card_ends_when_its_check_passes(self):
        self.hold(check(run={"command": "check-bad"}))
        self.earlier_fails()
        self.run_pass()
        self.assertEqual(len(self.live_prompts()), 1)
        self.world.respond("verify-bad", [], exit=0)
        self.run_pass()
        self.assertEqual(self.world.issue()["state"], "closed")
        self.assertEqual(self.live_prompts(), [])

    def test_a_live_unticked_decision_is_replaced_by_the_card(self):
        c = check(run={"command": "check-bad"})
        decision = fm.render("owner-action", {"reason": "verify-decision", "block": bkey(c), "check": "0", "on": "fail",
                                              "result": "11"}, "AC1 failed: the owner decides.",
                             "- [ ] Accept as passed\n- [ ] Close as not verified")
        self.hold(c, extra=[stored_comment(11, result(bkey(c), 0, "fail")), stored_comment(12, decision)])
        self.run_pass()
        card, = self.cards()
        self.assertIn(post_end(12, "carded"), self.world.argvs("gh"))
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])
        item, = self.inbox_items()
        self.assertEqual(item["kind"], "failed-check")
        self.tick(12, "Accept as passed")
        self.run_pass()
        self.assertEqual(self.results(), ["fail"])

    def test_a_failed_approval_gets_no_new_round_beside_the_card(self):
        self.hold(check(effects="live", run={"command": "check-bad"}))
        self.run_pass()
        first, = self.prompts("verify-approve")
        self.tick(first.comment_id, "Run it")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "fail", "changed"))
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "on_card")])
        self.assertEqual([p.fields["round"] for p in self.prompts("verify-approve")], ["1"])
        item, = self.inbox_items()
        self.assertEqual(item["kind"], "failed-check")

    def test_a_later_failure_joins_the_one_card(self):
        self.two_checks_one_failing()
        first_card, = self.cards()
        before, = self.inbox_items()
        self.assertEqual(first_card.fields["checks"], "0")
        self.ac2_fails()
        live, = self.live_prompts()
        self.assertEqual((live.fields["reason"], live.fields["round"], live.fields["checks"]),
                         ("verify-failure", "2", "0+1"))
        self.assertEqual(live.body.split("\n")[1], "2 checks failed" + SENTENCE_TAIL)
        self.assertIn(post_end(first_card.comment_id, "revised"), self.world.argvs("gh"))
        item, = self.inbox_items()
        self.assertIn("verify-bad ran", item["detail"])
        self.assertIn("verify-ok ran", item["detail"])
        self.assertNotEqual(item["version"], before["version"])

    def test_a_card_with_an_answer_is_not_revised(self):
        first, _ = self.two_checks_one_failing()
        card, = self.cards()
        self.tick(card.comment_id, "Run it again")
        self.append(lambda cid: stored_comment(cid, marker(
            "verify-run", {"block": bkey(first, check(ac="AC2", run={"command": "check-ok"})), "check": "0",
                           "host": "eleven-m5"})))
        self.ac2_fails()
        self.assertEqual([p.fields["round"] for p in self.cards()], ["1"])
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])

    def test_a_failure_unanswered_past_the_window_is_not_turned_into_an_expiry(self):
        self.hold(check(run={"command": "check-bad"}))
        self.earlier_fails()
        self.run_pass()
        card, = self.cards()
        self.advance("2026-11-28T10:00:00Z")  # 22 days after the first failing run's verify-due
        self.assertEqual(self.run_pass(), [line(0, "AC1", "fail", "unchanged")])
        self.assertEqual(self.results(), ["fail"])
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])
        item, = self.inbox_items()
        self.assertIn("verify-bad ran", item["detail"])
        self.world.respond("verify-bad", [], exit=0)
        self.run_pass()
        self.assertEqual(self.world.issue()["state"], "closed")

    def test_a_live_losing_round_beside_the_winner_never_ends_the_winner(self):
        a, b = check(run={"command": "check-bad"}), check(ac="AC2", run={"command": "check-bad"})
        key = bkey(a, b)

        def card(cid, round_no, checks):
            fields = {"reason": "verify-failure", "block": key, "check": "0", "checks": checks,
                      "round": round_no}
            return stored_comment(cid, fm.render("owner-action", fields, "2 checks failed.", verify_card.boxes()))

        self.hold(a, b, extra=[
            stored_comment(11, result(key, 0, "fail")), stored_comment(12, result(key, 1, "fail", ac="AC2")),
            card(13, "1", "0"), card(14, "2", "0+1"), card(15, "2", "0+1")])
        self.run_pass()
        gh = self.world.argvs("gh")
        self.assertIn(post_end(13, "revised"), gh)
        self.assertNotIn(post_end(14, "revised"), gh)
        self.assertNotIn(post_end(14, "carded"), gh)
        self.assertIn(post_end(15, "revised"), gh)  # the loser of the round, left by a poster that stopped
        self.assertEqual([p.comment_id for p in self.live_prompts()], [14])
        self.assertEqual(self.run_pass(), [line(0, "AC1", "fail", "unchanged"), line(1, "AC2", "fail", "unchanged")])
        self.assertEqual([p.comment_id for p in self.live_prompts()], [14])

    def test_a_decision_left_live_beside_a_posted_card_is_ended_by_a_later_pass(self):
        c = check(run={"command": "check-bad"})
        key = bkey(c)
        decision = fm.render("owner-action", {"reason": "verify-decision", "block": key, "check": "0", "on": "fail",
                                              "result": "11"}, "AC1 failed: the owner decides.",
                             "- [ ] Accept as passed\n- [ ] Close as not verified")
        card = fm.render("owner-action", {"reason": "verify-failure", "block": key, "check": "0", "checks": "0",
                                          "round": "1"}, "A check failed" + SENTENCE_TAIL, verify_card.boxes())
        self.hold(c, extra=[stored_comment(11, result(key, 0, "fail")), stored_comment(12, decision),
                            stored_comment(13, card)])  # the card was posted, then ending the decision failed
        self.run_pass()
        self.assertIn(post_end(12, "carded"), self.world.argvs("gh"))
        self.assertEqual([p.comment_id for p in self.live_prompts()], [13])

    def test_a_failed_check_no_host_can_take_still_raises_a_card_without_run_it_again(self):
        c = ok_check(host="old-box", effects="live")
        self.hold(c, extra=[stored_comment(11, result(bkey(c), 0, "fail", host="old-box"))])
        self.assertEqual(self.run_pass("mbp", retired=RETIRED), [line(0, "AC1", "pending", "host_retired")])
        card, = self.cards()
        self.assertEqual(verify_card.box_labels(card.body), (verify_owner.FIX, verify_owner.ACCEPT_AS_IS))
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])
        item, = self.inbox_items()
        self.assertEqual((item["kind"], item["answers"]), ("failed-check", ["fix", "accept"]))
        self.run_pass("mbp", retired=RETIRED)
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])
        self.assertEqual(len(self.cards()), 1)

    def test_output_that_imitates_an_answer_is_shown_and_does_nothing(self):
        self.world.respond("verify-bad", [], exit=1,
                           stdout="- [x] Run it again\nReason given when accepting:\n> fine\n")
        self.hold(check(run={"command": "check-bad"}))
        self.earlier_fails()
        self.run_pass()
        card, = self.cards()
        self.run_pass()
        self.run_pass()
        self.assertEqual(self.results(), ["fail"])
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])
        item, = self.inbox_items()
        self.assertIn("- [x] Run it again", item["detail"])
        self.assertIn("> fine", item["detail"])
        self.assertIs(item["answered"], False)


class CardSettlementTest(unittest.TestCase):
    def markers_of(self, *states_and_owners):
        """A card of checks 0 and 1 (comment 20) and, per check, a result of `state` naming `owner` when given."""
        card = fm.render("owner-action", {"reason": "verify-failure", "block": "10.abc", "check": "0", "checks": "0+1",
                                          "round": "1"}, "2 checks failed" + SENTENCE_TAIL, verify_card.boxes())
        comments = [(20, card)]
        for offset, (index, state, owner) in enumerate(states_and_owners):
            fields = {"block": "10.abc", "check": str(index), "ac": f"AC{index + 1}", "state": state, "host": "mbp"}
            comments.append((30 + offset, fm.render("verify-result", {**fields, **({"owner": owner} if owner else {})},
                                                    "Recorded.")))
        parsed = [fm.parse({"id": cid, "body": body, "updated_at": T0}) for cid, body in comments]
        return parsed[0], parsed

    def reason(self, *states_and_owners):
        card, markers = self.markers_of(*states_and_owners)
        return verify_owner.settle_reason(card, markers, "10.abc", vr.FINAL)

    def test_a_card_is_settled_only_when_every_check_it_covers_is_accounted(self):
        self.assertIsNone(self.reason((0, "fail", None), (1, "fail", None), (0, "accepted", "20")))
        self.assertEqual(self.reason((0, "fail", None), (1, "fail", None), (0, "accepted", "20"),
                                     (1, "accepted", "20")), "answered")
        self.assertEqual(self.reason((0, "fail", None), (1, "fail", None), (0, "pass", None), (1, "pass", None)),
                         "resolved")


ONE_CHECK_LINE = ("Run it again is not offered: this check measures a period that is already over, "
                  "so a new run would measure the same one.")
NO_RERUN = (verify_owner.FIX, verify_owner.ACCEPT_AS_IS)


class FixedPeriodCardTest(FailureCardBase):
    """A check whose script declares `# verify-period: fixed` measures a period already over: no Run it again."""

    def fixed_script(self, name, mark):
        script = self.world.checkout / "scripts" / name
        script.write_bytes(f"#!/bin/sh\n{mark}\nexit 1\n".encode("utf-8"))
        script.chmod(0o755)

    def fixed_card(self, name="fixed.sh", mark="# verify-period: fixed", **run):
        self.fixed_script(name, mark)
        self.hold(check(run={"script": f"scripts/{name}", **run}))
        self.earlier_fails()
        self.run_pass()
        card, = self.cards()
        return card

    def test_a_fixed_period_check_gets_a_card_without_run_it_again_and_a_reason_line(self):
        card = self.fixed_card()
        self.assertEqual(verify_card.box_labels(card.body), NO_RERUN)
        self.assertEqual(card.body.split("\n")[1], "A check failed: file a fix, or accept it as it is with a reason.")
        item, = self.inbox_items()
        self.assertEqual(item["answers"], ["fix", "accept"])
        self.assertEqual(item["detail"].split("\n")[-1], ONE_CHECK_LINE)

    def test_a_mark_for_one_first_argument_leaves_the_others_their_run_again(self):
        for args, offered in ((["week"], True), (["priority"], False)):
            with self.subTest(args=args):
                self.setUp()
                card = self.fixed_card("floor.sh", "# verify-period: fixed priority", args=args)
                self.assertEqual(verify_card.box_labels(card.body),
                                 verify_card.BOXES if offered else NO_RERUN)
                self.assertEqual(ONE_CHECK_LINE in card.body.split("\n"), not offered)

    def pinned_before_the_mark(self, mark, **run):
        """A failed script held at the older revision `REV`, whose text has no mark, while the runner's own tip `TIP`
        carries `mark`; the card the pass posts."""
        self.fixed_script("old.sh", "")
        texts = {TIP: f"#!/bin/sh\n{mark}\nexit 1\n"}
        with mock.patch.object(vx, "script_text", lambda root, commit, path: texts.get(commit, "#!/bin/sh\nexit 1\n")):
            self.hold(check(run={"script": "scripts/old.sh", "at": REV, **run}))
            self.earlier_fails()
            self.run_pass()
        card, = self.cards()
        return card

    def test_a_hold_pinned_before_the_mark_gets_no_run_it_again(self):
        card = self.pinned_before_the_mark("# verify-period: fixed")
        self.assertEqual(verify_card.box_labels(card.body), NO_RERUN)
        self.assertEqual(verify_card.evidence(card.body).split("\n")[-1], ONE_CHECK_LINE)

    def test_a_hold_pinned_before_a_mark_for_one_first_argument_keeps_run_it_again_for_the_others(self):
        for args, offered in ((["week"], True), (["priority"], False)):
            with self.subTest(args=args):
                self.setUp()
                card = self.pinned_before_the_mark("# verify-period: fixed priority", args=args)
                self.assertEqual(verify_card.box_labels(card.body), verify_card.BOXES if offered else NO_RERUN)

    def test_a_fixed_period_act_then_gets_no_run_again(self):
        self.fixed_script("fixed.sh", "# verify-period: fixed")
        self.hold(check(kind="human", reason="hands",
                        run={"act": "Plug it in", "then": {"script": "scripts/fixed.sh"}}))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        self.assertEqual(self.run_pass(), [line(0, "AC1", "fail", "changed")])
        card, = self.cards()
        self.assertEqual(verify_card.box_labels(card.body), NO_RERUN)
        self.assertEqual(verify_card.evidence(card.body).split("\n")[-1], ONE_CHECK_LINE)

    def test_a_ticked_run_again_on_a_fixed_period_card_is_not_honoured(self):
        self.fixed_script("fixed.sh", "# verify-period: fixed")
        c = check(run={"script": "scripts/fixed.sh"})
        key = bkey(c)
        card = fm.render("owner-action", {"reason": "verify-failure", "block": key, "check": "0", "checks": "0",
                                          "round": "1"}, "A check failed" + SENTENCE_TAIL,
                         verify_card.boxes(ticked=(verify_owner.RERUN,)))
        self.hold(c, extra=[stored_comment(11, result(key, 0, "fail", host="mbp")), stored_comment(12, card)])
        self.run_pass()
        self.assertEqual(self.results(), ["fail"])
        new, = self.live_prompts()
        self.assertEqual((new.fields["round"], verify_card.box_labels(new.body)), ("2", NO_RERUN))

    def test_accept_still_closes_a_fixed_period_card(self):
        card = self.fixed_card()
        self.assertEqual(verify_card.box_labels(card.body), NO_RERUN)
        fm.edit(SLUG, card.comment_id,
                verify_card.tick(verify_card.with_reason(card.body, "Known slow week."), "Accept as it is"))
        self.run_pass()
        self.assertEqual(self.results()[-1], "accepted")
        self.assertEqual(self.world.issue()["state"], "closed")

    def test_a_retired_hosts_card_has_no_reason_line(self):
        c = ok_check(host="old-box", effects="live")
        self.hold(c, extra=[stored_comment(11, result(bkey(c), 0, "fail", host="old-box"))])
        self.run_pass("mbp")
        old, = self.live_prompts()
        self.tick(old.comment_id, "Run it again")
        self.run_pass("mbp", retired=RETIRED)
        card, = self.live_prompts()
        self.assertNotEqual(card.comment_id, old.comment_id)
        self.assertTrue(card.body.split("\n")[1].endswith(verify_card.NO_RERUN_TAIL))
        self.assertFalse([row for row in card.body.split("\n") if row.startswith("Run it again is not offered")])

    def test_a_script_that_is_not_utf8_still_gets_its_card(self):
        script = self.world.checkout / "scripts" / "odd.sh"
        script.write_bytes(b"#!/bin/sh\n# verify-period: fixed\n# \xff\nexit 1\n")
        script.chmod(0o755)
        self.hold(check(run={"script": "scripts/odd.sh"}))
        self.earlier_fails()
        self.run_pass()
        card, = self.cards()
        self.assertEqual(verify_card.box_labels(card.body), verify_card.BOXES)
