"""Every card kind carries what it is, why the owner, the steps and what follows, in that order (#1798).

Run: just agent-workflow-tests
"""
import unittest
from dataclasses import replace

from agent_tools.console import card_parts, prompt_card, sprints, view
from agent_tools.console.action_card import QuestionAction

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_prompt_card import SPRINT, asked as prompt_asked, sprint as card_sprint
from .test_console_sprints import QUESTION, SID, asked, question_state

TIER = "fast"

ORDER = ["what", "why", "steps", "after"]
PARTS = {"what": "The store for the resume slice", "why_you": "Only you pick the disk",
         "steps": "1. Read both options\n2. Pick one", "after": "The slice starts"}
NO_STEPS = {"part": "steps", "text": "Your steps: No steps given: ask the manager"}


def entry_of(round_question, **changes):
    state = question_state([asked(4, SID, [round_question])])
    question = replace(state.questions[0], **changes)
    return view._question_entry(state, question)


def names(entry):
    return [p["part"] for p in entry["card_parts"]]


class CardPartsTest(unittest.TestCase):
    def test_lacking_names_the_parts_a_checked_question_row_leaves_unwritten_and_the_console_does_not_fill(self):
        row = {"question": "Q?", "blocks": "b", "options": ["a", "b"], "recommended": "a"}
        look = {**row, "look": {"issue": 7, "pr": 9, "head": "a" * 40, "approve": "a"},
                "pictures": [{"picture": "1" * 64, "line": "before", "pair": "before"},
                             {"picture": "2" * 64, "line": "after", "pair": "after"}]}
        action = {**row, "owner_only": True, "action": {"command": "just x", "approve": "a"}}
        for name, given, want in (
                ("nothing written", row, ("steps", "what", "why_you")),
                ("owner only", {**row, "owner_only": True}, ("steps", "what")),
                ("an action, owner only by rule", action, ("steps", "what")),
                ("a look card, whose parts the console fills", look, ()),
                ("steps written", {**row, "steps": "1. Pick one"}, ("what", "why_you")),
                ("every part written", {**row, **PARTS}, ())):
            with self.subTest(name):
                (checked,) = sprints.checked_round({"questions": [given]})["questions"]
                self.assertEqual(card_parts.lacking(checked), want)

    def test_every_card_kind_carries_what_why_steps_and_after_in_order(self):
        given = entry_of({**QUESTION, **PARTS})
        self.assertEqual(given["card_parts"], [
            {"part": "what", "text": "What this is: The store for the resume slice"},
            {"part": "why", "text": "Why you: Only you pick the disk"},
            {"part": "steps", "text": "Your steps: 1. Read both options\n2. Pick one"},
            {"part": "after", "text": "After you answer: The slice starts"}])
        self.assertIs(given["steps_missing"], False)

        bare = entry_of(QUESTION)
        self.assertEqual(bare["card_parts"], [
            NO_STEPS,
            {"part": "after", "text": "After you answer: Your answer goes to the manager of the sprint"}])
        self.assertIs(bare["steps_missing"], True)

        only = entry_of(QUESTION, owner_only=True)
        self.assertEqual(names(only), ["why", "steps", "after"])
        self.assertEqual(only["card_parts"][0]["text"],
                         "Why you: The manager marked this for you alone")

        look = sprints.QuestionLook(7, 9, "a" * 40, "sqlite")
        looked = entry_of(QUESTION, look=look)
        self.assertEqual(names(looked), ORDER)
        self.assertEqual(looked["card_parts"][2]["text"],
                         "Your steps: Compare the before and after, then approve this version, "
                         "approve with one fix, or ask for changes")
        self.assertEqual(looked["card_parts"][3]["text"],
                         "After you answer: The change merges once you approve this version")
        self.assertIs(looked["steps_missing"], False)

        action = entry_of(QUESTION, action=QuestionAction("just deploy", "sqlite"))
        self.assertEqual(action["card_parts"][-1]["text"],
                         "After you answer: Only the approve option with no words beside it lets the manager run the one command, once; any other answer does not")
        self.assertIs(action["steps_missing"], True)

        sprint = question_state([asked(4, SID, [QUESTION])])
        brief = view._brief_entry(sprint)
        self.assertEqual(names(brief), ORDER)
        self.assertEqual([p["text"] for p in brief["card_parts"]], [
            "What this is: The plan for " + sprints.sprint_title(sprint),
            "Why you: You approve a plan before the manager starts any work",
            "Your steps: Read the brief, then approve it or ask for changes",
            "After you answer: Approve and the manager cuts the work into issues and starts it; ask for changes and it revises the brief first"])
        self.assertIs(brief["steps_missing"], False)

        prompt = prompt_card.prompts([prompt_asked(5, description="Make the worktree")])[5]
        (card,) = prompt_card.inbox_entries([prompt], {SPRINT: card_sprint()}, {})
        self.assertEqual(names(card), ORDER)
        self.assertEqual(card["card_parts"][3]["text"],
                         "After you answer: Allow runs the command once; refuse tells the manager "
                         "no, and so does no answer within 10 minutes")
        self.assertIs(card["steps_missing"], False)


if __name__ == "__main__":
    unittest.main()
