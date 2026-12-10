"""The picture run's action question state: two owner-only action questions with long commands.

Run: just agent-workflow-tests
"""
import re
import tempfile
import time
import unittest
from pathlib import Path

from agent_tools.console import action_card

from . import console_screenshot_actions as actions
from . import console_screenshots as shots
from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # every case builds the picture-run fixture and starts its console


class ActionShotTest(unittest.TestCase):
    def test_the_action_question_state_offers_a_lead_and_a_row_with_their_exact_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now_s = time.time()
            fixture = shots.build_fixture(Path(tmp), actions.ACTION_STATE, now_s)
            svc = shots.start_service(fixture, now_s)
            try:
                view = support.published_view(svc)
            finally:
                svc.close()
        commands = sorted(i["action"]["command"] for i in view["inbox"]["open"] if "action" in i)
        self.assertEqual(commands, sorted([actions.ACTION_LEAD_COMMAND, actions.ACTION_ROW_COMMAND]))
        self.assertEqual(view["statement"]["inbox_items"], 2)

    def test_each_command_holds_a_hyphenated_word_and_a_flag_and_passes_the_card_check(self) -> None:
        for command in (actions.ACTION_LEAD_COMMAND, actions.ACTION_ROW_COMMAND):
            with self.subTest(command=command):
                question = actions.action_question("q?", command)
                self.assertIsNotNone(re.search(r"\w-\w", command))
                self.assertIsNotNone(re.search(r"(^| )--\w", command))
                self.assertIsNone(action_card.refusal(1, question, actions.ACTION_OPTIONS, []))


if __name__ == "__main__":
    unittest.main()
