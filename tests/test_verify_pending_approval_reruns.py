"""One approval of a live or paid check covers its reruns while the check and its command stay the same (#2277).

Runner passes over a held issue against ForgeWorld prove that a consumed approval runs later passes with no new
prompt, that a changed command, a replaced block, another check or an untrusted record gets no cover, and that the
owner's wait list reads a check with a standing approval as prompted.
Run: just agent-workflow-tests
"""
import dataclasses
import unittest

from agent_tools.claims import forge_markers as fm
from agent_tools.claims import forge_owner_action as foa
from agent_tools.verification import verify_issues as vi
from agent_tools.verification import verify_run as vr
from agent_tools.verification import verify_wait

from .test_verify_pending import NOW, SLUG, Refs, block, check, gnode, hold, line, marker, stored_comment
from .test_verify_pending_owner import OwnerBase, post_end

TIER = "integration"  # its cases run PassBase passes against ForgeWorld and spawn real children


def paid_later(**over):
    return check(effects="paid", run={"command": "check-later"}, **over)


class ApprovalCoversRerunsTest(OwnerBase):
    def consumptions(self):
        return [m for m in self.markers("verify-run") if "consumed" in m.fields]

    def approved_then_not_yet(self, *checks):
        """Hold `checks` (the paid `check-later` by default), ask, tick the first prompt, and run once: not yet."""
        self.hold(*(checks or (paid_later(),)))
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pending", "owner_asked"))
        first, = [p for p in self.prompts("verify-approve") if p.fields["check"] == "0"]
        self.tick(first.comment_id, "Run it")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "could_not_run", "not_yet"))
        return first

    def swap_command_to_ok(self):
        commands = {**self.project.bindings["commands"],
                    "check-later": {**self.project.bindings["commands"]["check-later"], "argv": ["verify-ok"]}}
        self.project = dataclasses.replace(self.project, bindings={**self.project.bindings, "commands": commands})

    def test_one_approval_of_a_paid_command_covers_three_runs(self):
        self.hold(paid_later())
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        prompt, = self.prompts("verify-approve")
        self.tick(prompt.comment_id, "Run it")
        self.assertEqual(self.run_pass("mbp"), [line(0, "AC1", "could_not_run", "not_yet")])
        self.assertEqual(self.run_pass("eleven-m5"), [line(0, "AC1", "pending", "not_this_host")])
        self.assertEqual(self.run_pass("mbp"), [line(0, "AC1", "could_not_run", "not_yet")])
        self.world.respond("verify-later", [], exit=0, stdout="verify-later ran\n")
        self.assertEqual(self.run_pass("mbp")[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual(self.spawned("verify-later"), 3)
        self.assertEqual(len(self.prompts("verify-approve")), 1)
        self.assertEqual(len(self.consumptions()), 1)
        self.assertEqual(self.world.issue()["state"], "closed")

    def test_run_again_on_the_card_of_a_paid_check_needs_no_new_tick(self):
        self.hold(check(effects="paid", run={"command": "check-bad"}))
        self.run_pass()
        prompt, = self.prompts("verify-approve")
        self.tick(prompt.comment_id, "Run it")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "fail", "changed"))
        card, = self.prompts("verify-failure")
        self.world.respond("verify-bad", [], exit=0, stdout="verify-bad ran\n")
        self.tick(card.comment_id, "Run it again")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "pass", "changed"))
        self.assertEqual([p.fields["round"] for p in self.prompts("verify-approve")], ["1"])
        self.assertEqual(self.results(), ["fail", "rerun", "pass"])
        self.assertEqual(self.world.issue()["state"], "closed")

    def test_a_rerun_under_the_approval_that_fails_counts_at_once(self):
        self.approved_then_not_yet()
        self.world.respond("verify-later", [], exit=1, stdout="verify-later failed\n")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "fail", "changed"))
        self.assertEqual(self.results(), ["fail"])
        self.assertEqual(self.markers("verify-fail-run"), [])

    def test_a_standing_approval_for_a_block_replaced_since_the_listing_never_runs(self):
        self.approved_then_not_yet()
        self.assertEqual(self.spawned("verify-later"), 1)
        self.assertEqual(len(self.consumptions()), 1)
        old, = vr.list_held(SLUG)
        results = len(self.markers("verify-result"))
        fm.edit(SLUG, 10, hold(block(paid_later(ac="AC2"))))  # the owner replaces the held block
        vr.pass_issue(self.project, "mbp", old, Refs())
        self.assertEqual(self.spawned("verify-later"), 1)
        self.assertEqual(len(self.consumptions()), 1)
        self.assertEqual(len(self.markers("verify-result")), results)

    def test_a_changed_command_after_a_consumed_approval_asks_again(self):
        self.approved_then_not_yet()
        self.swap_command_to_ok()
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        rounds = self.prompts("verify-approve")
        self.assertEqual([p.fields["round"] for p in rounds], ["1", "2"])
        self.assertNotEqual(rounds[0].fields["run"], rounds[1].fields["run"])
        self.assertEqual(self.spawned("verify-ok"), 0)

    def test_restoring_a_command_after_a_fresh_prompt_for_another_asks_again(self):
        self.approved_then_not_yet()
        original = self.project
        self.swap_command_to_ok()
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        self.project = original  # the old command comes back: its old approval was spent when the change was seen
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        self.assertEqual([p.fields["round"] for p in self.prompts("verify-approve")], ["1", "2", "3"])
        self.assertEqual(self.spawned("verify-later"), 1)

    def test_restoring_an_edited_block_after_a_fresh_prompt_for_the_edit_asks_again(self):
        self.approved_then_not_yet()
        fm.edit(SLUG, 10, hold(block(paid_later(expires_after_days=30))))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        fm.edit(SLUG, 10, hold(block(paid_later())))  # the first version comes back
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        self.assertEqual(self.prompts("verify-approve")[-1].fields["round"], "2")
        self.assertEqual(self.spawned("verify-later"), 1)

    def test_a_tick_of_a_prompt_that_promised_one_run_covers_that_run_only(self):
        self.hold(paid_later())
        self.run_pass()
        prompt, = self.prompts("verify-approve")
        body = next(c["body"] for c in self.world.stored() if c["id"] == prompt.comment_id)
        fm.edit(SLUG, prompt.comment_id, body.replace(" covers=reruns", ""))  # the shape an earlier runner posted
        self.tick(prompt.comment_id, "Run it")
        self.assertEqual(self.run_pass()[0], line(0, "AC1", "could_not_run", "not_yet"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        self.assertEqual(self.spawned("verify-later"), 1)
        self.assertEqual(self.prompts("verify-approve")[-1].fields["covers"], "reruns")

    def test_a_prompt_edited_to_the_new_digest_after_its_consumption_approves_nothing(self):
        self.approved_then_not_yet()
        self.swap_command_to_ok()
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        round1, round2 = self.prompts("verify-approve")
        old, new = round1.fields["run"], round2.fields["run"]
        body = next(c["body"] for c in self.world.stored() if c["id"] == round1.comment_id)
        fm.edit(SLUG, round1.comment_id, body.replace(old, new))  # an owner's edit of a comment stays trusted
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_waiting")])
        self.assertEqual(self.spawned("verify-ok"), 0)

    def test_a_new_block_version_needs_its_own_approval(self):
        self.approved_then_not_yet()
        fm.edit(SLUG, 10, hold(block(paid_later(expires_after_days=30))))
        new_key = vi.block_key(10, block(paid_later(expires_after_days=30)))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        self.assertEqual(self.spawned("verify-later"), 1)
        self.assertEqual(self.prompts("verify-approve")[-1].fields["block"], new_key)

    def test_an_approval_covers_only_its_own_check(self):
        self.hold(paid_later(), paid_later(ac="AC2"))
        self.run_pass()
        zero, one = self.prompts("verify-approve")
        self.assertEqual((zero.fields["check"], one.fields["check"]), ("0", "1"))
        self.tick(zero.comment_id, "Run it")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet"),
                                           line(1, "AC2", "pending", "owner_waiting")])
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "not_yet"),
                                           line(1, "AC2", "pending", "owner_waiting")])
        self.assertEqual(self.spawned("verify-later"), 2)

    def edit_prompt(self, prompt, old, new):
        body = next(c["body"] for c in self.world.stored() if c["id"] == prompt.comment_id)
        edited = body.replace(old, new)
        self.assertNotEqual(edited, body)
        fm.edit(SLUG, prompt.comment_id, edited)  # an owner's edit of a comment stays trusted

    def test_a_prompt_edited_to_name_another_check_moves_its_approval_nowhere(self):
        self.hold(paid_later(), paid_later(ac="AC2"))
        self.run_pass()
        zero, one = self.prompts("verify-approve")
        self.tick(zero.comment_id, "Run it")
        self.run_pass()
        self.assertEqual(self.spawned("verify-later"), 1)
        self.edit_prompt(zero, " check=0 ", " check=1 ")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked"),
                                           line(1, "AC2", "pending", "owner_waiting")])
        self.assertEqual(self.spawned("verify-later"), 1)
        self.assertIn(one.comment_id, [p.comment_id for p in self.live_prompts()])

    def test_a_prompt_edited_to_name_a_new_block_version_approves_nothing(self):
        self.approved_then_not_yet()
        first, = self.prompts("verify-approve")
        fm.edit(SLUG, 10, hold(block(paid_later(expires_after_days=30))))
        new_key = vi.block_key(10, block(paid_later(expires_after_days=30)))
        self.edit_prompt(first, first.fields["block"], new_key)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])
        self.assertEqual(self.spawned("verify-later"), 1)

    def test_an_untrusted_consumption_marker_approves_nothing(self):
        self.hold(paid_later())
        self.run_pass()
        prompt, = self.prompts("verify-approve")
        self.world.append_comment(stored_comment(300, marker(
            "verify-run", {"consumed": str(prompt.comment_id), "host": "mbp", "run": prompt.fields["run"]}), "NONE"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_waiting")])
        self.assertEqual(self.spawned("verify-later"), 0)

    def test_a_waiting_round_beside_a_consumed_approval_ends_covered_and_the_check_runs(self):
        first = self.approved_then_not_yet()
        waiting = fm.render("owner-action", {
            "reason": "verify-approve", "block": first.fields["block"], "check": "0", "host": "mbp",
            "effects": "paid", "round": "2", "run": first.fields["run"]},
            "AC1 has paid effects: tick the box to run it on mbp.", "- [ ] Run it")
        self.world.append_comment(stored_comment(301, waiting))
        self.run_pass()
        self.assertEqual(self.spawned("verify-later"), 2)
        self.assertIn(post_end(301, "covered"), self.world.argvs("gh"))
        self.assertNotIn(301, [p.comment_id for p in self.live_prompts()])

    def test_the_approval_prompt_says_one_tick_covers_its_reruns(self):
        self.hold(paid_later())
        self.run_pass()
        prompt, = self.prompts("verify-approve")
        self.assertEqual(foa.marker_sentence(prompt),
                         "AC1 has paid effects: tick the box to run it on mbp. "
                         "One tick covers its reruns until the check or its command changes.")


class ApprovalWaitTest(unittest.TestCase):
    """The owner's wait list between two runs under a standing approval (S5)."""

    def waits(self, run):
        blk = block(paid_later())
        key = vi.block_key(10, blk)
        nodes = [gnode(10, hold(blk)),
                 gnode(20, marker("owner-action", {"reason": "verify-approve", "block": key, "check": "0",
                                                   "host": "mbp", "effects": "paid", "round": "1", "run": "d1",
                                                   "covers": "reruns"})),
                 gnode(21, marker("verify-run", {"consumed": "20", "host": "mbp", "run": run,
                                                 "of_block": key, "of_check": "0"})),
                 gnode(22, fm.end_body(20, "consumed"))]
        return verify_wait.held_waits(nodes, SLUG, "main", lambda: NOW)[1]

    def test_a_check_whose_approval_was_consumed_is_not_an_owner_wait(self):
        self.assertEqual(self.waits("d1"), [])

    def test_a_consumption_of_another_digest_still_waits_on_the_owner(self):
        self.assertEqual([(w.reason, w.prompted) for w in self.waits("d0")], [("due_command", False)])
