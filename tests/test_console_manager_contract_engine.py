"""The manager contract tells a manager of every project to deliver on the engine (#2137)."""

import unittest
from pathlib import Path

from agent_tools.console import sprints

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"
REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT = REPO_ROOT / "python/agent_tools/console/manager-contract.md"


def _flat(text: str) -> str:
    return " ".join(text.split())


class EngineDeliveryContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = CONTRACT.read_text(encoding="utf-8")
        self.after = self.text.partition("## After approval")[2].partition("\n## ")[0]
        self.live = self.text.partition("## A live fault")[2].partition("\n## ")[0]

    def test_the_manager_delivers_on_the_engine_in_every_project(self) -> None:
        step = _flat(self.after.partition("4. Report the new issues")[2].partition("\n5. ")[0])
        step = step.partition(" When the engine cannot run")[0]
        for needle in (
            "`engine deliver <issue>`",
            "`engine deliver <issue> --plan outline`",
            "at most three",
            "every registered project",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, step)
        self.assertNotIn("deliver-batch", step)

    def test_the_old_program_is_named_once_as_a_reported_fallback(self) -> None:
        scope = _flat(self.after + self.live)
        self.assertEqual(scope.count("deliver-batch"), 1)
        sentence = next(s for s in scope.split(". ") if "deliver-batch" in s)
        for needle in ("fallback", "report", "lead", "reason"):
            with self.subTest(needle=needle):
                self.assertIn(needle, sentence)

    def test_a_look_issue_stays_on_the_engine_and_is_handled_at_its_awaiting_look_stop(self) -> None:
        step = _flat(self.after.partition("4. Report the new issues")[2].partition("\n5. ")[0])
        for needle in ("stays on the engine", "stops at `awaiting-look`", "A look before merge"):
            with self.subTest(needle=needle):
                self.assertIn(needle, step)
        self.assertNotIn("look-not-on-engine", self.text)
        self.assertNotIn("lane: direct", step)

    def test_a_stop_that_takes_no_answer_is_never_put_to_the_owner_in_a_single_run_either(self) -> None:
        step = _flat(self.after.partition("4. Report the new issues")[2].partition("\n5. ")[0])
        _, _, after = step.partition("follow the `deliver-direct` skill's Session paragraph")
        self.assertTrue(after, "the single-run delegation to the Session paragraph is gone")
        sentence = after.partition(" A stopped row continues")[0]
        for needle in ("`answerable: false`", "never put to the owner", "single run or a batch", "plain `engine deliver <n>`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, sentence)

    def test_the_manager_never_starts_the_engine_on_a_declared_issue(self) -> None:
        step = _flat(self.after.partition("4. Report the new issues")[2].partition("\n5. ")[0])
        self.assertIn("Check `sprint recap` before each start and never start `engine deliver` for an issue listed under `live_faults`", step)
        live = _flat(self.live.partition("\n6. ")[2].partition("\n\n")[0])
        self.assertIn("Never start `engine deliver` for a declared issue", live)
        self.assertNotIn("An engine delivery leaves a declared issue out", live)

    def test_approval_and_reports_are_tied_to_each_engine_run(self) -> None:
        self.assertNotIn("each batch", self.after)
        self.assertNotIn("first batch", self.after)
        self.assertIn("before each engine run, run `sprint status`", self.after)
        self.assertIn("after each engine run ends", self.after)

    def test_a_live_fault_says_the_engine_has_no_live_lane_and_names_the_gap_issue(self) -> None:
        live = _flat(self.live.partition("\n6. ")[2].partition("\n\n")[0])
        for needle in (
            "The engine has no live lane yet",
            "stays on the old program",
            "deliver-standard",
            "`lane: live`",
            "issue 2141",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, live)
        self.assertNotIn("deliver-batch", live)

    def look_step(self) -> str:
        look = self.text.partition("## A look before merge")[2].partition("\n## ")[0]
        return _flat(look.partition("\n2. ")[2].partition("\n3. ")[0])

    def test_a_look_card_names_its_fix_and_changes_options_and_the_console_records_them(self) -> None:
        """The card's `look` names the exact texts of its fix and changes options (#2754), and the console records
        those answers itself, so the manager does not post them again."""
        look = self.text.partition("## A look before merge")[2].partition("\n## ")[0]
        card = _flat(look.partition("\n3. ")[2].partition("\n4. ")[0])
        for needle in ("`fix`", "`changes`", "the exact text of the option"):
            with self.subTest(card=needle):
                self.assertIn(needle, card)
        self.assertIn("the only one in `needs_words`", card)
        self.assertNotIn("the last two in `needs_words`", card)
        give = _flat(look.partition("\n4. ")[2].partition("\n\n")[0])
        for needle in ("`fix` or `changes`", "records it itself", "never post it again", "only for a card without them",
                       "`approve`, `fix` and `changes`",
                       "that carries no words is recorded by you with the lead's own words through `look-approval post` "
                       "before the run continues, a clarification and never a repost"):
            with self.subTest(give=needle):
                self.assertIn(needle, give)

    def test_a_look_is_kept_across_a_main_sync_and_asked_again_in_seven_cases(self) -> None:
        """Issue 2781, ADR-delivery-048: after a main sync the manager reads `look-approval status` at the new head and
        asks the lead only when it says needed; a kept approval is named in the status or reply; seven cases ask again."""
        look = _flat(self.text.partition("## A look before merge")[2].partition("\n## ")[0])
        for needle in (
            "After a main sync, read `look-approval status` at the new head first, and send the lead a card only when it says needed.",
            "say `kept_from` and the comment id in the status or the reply, not on a card",
        ):
            with self.subTest(line=needle):
                self.assertIn(needle, look)
        again = look.partition("A look is asked again only when: ")[2].partition(". ")[0]
        self.assertNotEqual(again, "")
        for case in (
            "the change itself touched a look file after the approval",
            "a clash in a look file was resolved by hand",
            "a look file was renamed",
            "a later answer said changes",
            "more than 10 commits passed",
            "the answer was approve with one fix",
            "the pictures show the page differently",
        ):
            with self.subTest(case=case):
                self.assertIn(case, again)

    def test_a_green_change_is_one_line_to_the_lead_and_is_not_synced_because_main_moved(self) -> None:
        """Issue 2843 (lead 1016153, 1025543): a change green at its head that merges cleanly into main is one line
        to the lead and the lead merges it; the manager neither syncs it because main moved nor sends a card."""
        after = _flat(self.after)
        for needle in (
            "A change green at its head that merges cleanly into main is one line to the lead naming the pull request and head",
            "the lead merges it, but never one awaiting its look",
            "not synced only because main moved",
            "no card is sent for it",
        ):
            with self.subTest(rule=needle):
                self.assertIn(needle, after)

    def test_a_look_stop_puts_its_pictures_on_the_card_and_is_read_from_the_engine_status(self) -> None:
        step = self.look_step()
        for needle in (
            "`engine status <issue>`",
            "a batch row carries no `look`",
            "`look.pictures`",
            "the before, the after and each unpaired one",
            "`look.head`",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, step)

    def test_a_look_stop_with_a_reason_or_none_has_the_manager_take_the_pictures_and_name_the_reason(self) -> None:
        """The card the contract tells the manager to send is one `sprint ask` takes: a look card needs both its
        pictures, so a reason travels in `context`, and a look card with no pictures is refused."""
        step = self.look_step()
        for needle in ("`reason`", "take them yourself", "in the card's `context`", "has none to give"):
            with self.subTest(needle=needle):
                self.assertIn(needle, step)
        self.assertNotIn("in place of pictures", step)
        self.assertNotIn("take none yourself", step)
        reason = "the before run exited 3: browser missing"
        look = {"issue": 7, "pr": 12, "head": "a" * 40, "approve": "Approve this version"}
        pair = [{"picture": "1" * 64, "line": "before", "pair": "before"},
                {"picture": "2" * 64, "line": "after", "pair": "after"}]
        card = {"question": "Does the settings page look right?", "context": f"The project's screenshot command failed: {reason}",
                "blocks": "the settings slice", "options": ["Approve this version", "Ask for changes"],
                "recommended": "Approve this version", "look": look}
        kept = sprints.checked_round({"questions": [{**card, "pictures": pair}]})["questions"][0]
        self.assertEqual((kept["context"], kept["look"]["head"]), (card["context"], "a" * 40))
        with self.assertRaises(sprints.Refused) as caught:
            sprints.checked_round({"questions": [card]})
        self.assertEqual(str(caught.exception), sprints.LOOK_PAIR.format(n=1))


if __name__ == "__main__":
    unittest.main()
