"""The manager contract asks the start needs together before the first build (#2175)."""

import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"
REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT = REPO_ROOT / "python/agent_tools/console/manager-contract.md"


def _flat(text: str) -> str:
    return " ".join(text.split())


class StartNeedsContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = CONTRACT.read_text(encoding="utf-8")
        self.after = _flat(self.text.partition("## After approval")[2].partition("\n## ")[0])
        self.questions = self.text.partition("\n## Questions")[2].partition("\n## ")[0]

    def item(self, number: int) -> str:
        return _flat(self.questions.partition(f"\n{number}. ")[2].partition("\n")[0])

    def test_the_start_instruction_reads_every_issue_for_outside_needs_and_asks_them_together_before_the_first_build(
            self) -> None:
        for needle in ("## Needs from a person", "--needs-file", "`issue`", "`text`", "`credential:`",
                       "`engine batch`", "`start_needs`", '"start": true', "Questions item 3",
                       "Holding work item 2"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.after)
        needs = self.after.index("--needs-file")
        for first in ("`engine deliver", "`engine batch <issues>"):
            self.assertLess(self.after.index("## Needs from a person"), self.after.index(first))
            self.assertLess(needs, self.after.index(first, self.after.index("Report the new issues")))
        self.assertIn("a round of questions is already open", self.item(3))

        # The instructions themselves, not only their field names: read every issue, before the first engine run,
        # and ask what is found together, as one round.
        reading = self.after[self.after.index("Before the first engine run, read"):]
        for phrase in ("read every issue of the sprint for what no builder can supply",
                       "which asks every need of the batch's issues together as one start round",
                       "Never ask for a key's text in an answer"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.after)
        self.assertLess(self.after.index("Before the first engine run, read"),
                        self.after.index("--needs-file", self.after.index("Report the new issues")))
        self.assertIn("start_needs: <JSON list>", reading)
        self.assertIn("as soon as the batch starts", reading)

        self.assertIn("`need`", self.item(4))
        self.assertIn("again", self.item(4))
        later = self.item(6)
        for needle in ("`need`", "`start`", "missed"):
            with self.subTest(later=needle):
                self.assertIn(needle, later)

    def test_a_sprint_of_one_issue_with_needs_starts_through_one_batch_and_never_a_direct_delivery_after_it(
            self) -> None:
        text = self.after
        one = text[text.index("and for a sprint of one issue when the sprint has any need"):]
        one = one[:one.index("each in the project's checkout")]
        self.assertIn("engine batch <issues> --needs-file <file>", text)
        self.assertIn("the one run asks the needs and starts the issue", one)
        self.assertIn("never run `engine deliver` for it as well", one)
        self.assertIn("`engine deliver <issue>` for one issue with no need", one)

    def test_the_deliver_batch_skill_passes_the_needs_file_and_asks_each_start_need_left_by_hand(self) -> None:
        skill = REPO_ROOT / "home/common/claude-code/skills/deliver-batch/SKILL.md"
        text = _flat(skill.read_text(encoding="utf-8"))
        fallback = text.index("deliver-batch.js")
        for needle in ("`--needs-file <file>`", "`start_needs`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
                self.assertLess(text.index(needle), fallback)
        self.assertIn("by hand", text)


if __name__ == "__main__":
    unittest.main()
