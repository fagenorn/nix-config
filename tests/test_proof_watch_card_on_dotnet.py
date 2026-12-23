"""A proof watch card raised twice is one decision item in the console inbox (#2257).

The card's issue calls are answered by the restart card's `FakeForge`; its decision marker is posted by the real
`forge-claim owner-action post` child against the `ForgeWorld` fake `gh`. Run: just test-files tests/test_proof_watch_card_on_dotnet.py
"""
import threading
import unittest
from datetime import date
from unittest import mock

from agent_tools.console import inbox
from agent_tools.delivery import proof_watch
from agent_tools.system import forge_api

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_inbox import PROJECT, SLUG
from .test_console_inbox_restart_card_on_dotnet import RestartCardWorld
from .test_proof_watch import DAYS_NOW, FIXTURE, TZ, greens

TIER = "nightly"  # quarantined retired legacy daemon / console browser test


class ProofCardInboxTest(unittest.TestCase):
    def test_a_card_raised_twice_is_one_decision_item_in_the_inbox(self):
        world = RestartCardWorld(self)
        found = proof_watch.days(greens(date(2026, 12, 5)), fixture=FIXTURE, now=DAYS_NOW,
                                 since=date(2026, 12, 4), tz=TZ)
        (card,) = proof_watch.cards(found, fixture=FIXTURE)
        self.assertEqual(card.key, "missing/2026-12-04")
        forge = proof_watch.CardForge(SLUG, timeout=30)

        with mock.patch.object(forge_api, "run_gh", world.forge.run_gh):
            first, second = forge.issue(card), forge.issue(card)
            posted = [forge.post(first, card, threading.Event()) for _ in range(2)]
            items = inbox.read_items(PROJECT, SLUG, call=world.graphql)

        self.assertEqual(first, second)
        self.assertEqual(posted, [True, True])
        (number,) = world.forge.issues
        self.assertEqual(number, first)
        marker = proof_watch.MARKER.format(key="missing/2026-12-04")
        self.assertIn(marker, world.forge.issues[number]["body"].splitlines())
        (item,) = items
        self.assertEqual((item["issue"], item["reason"]), (number, "decision"))
        (question,) = item["questions"]
        self.assertEqual(question["question"], card.question)
        self.assertEqual(question["options"], list(card.options))
        comments = [c for c in world.world.argvs("gh")
                    if c[:4] == ["api", "-X", "POST", f"repos/{SLUG}/issues/{number}/comments"]]
        self.assertEqual(len(comments), 1)


if __name__ == "__main__":
    unittest.main()
