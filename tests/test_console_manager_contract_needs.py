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
                       "`engine batch`", "`start_needs`", '"start": true', '"late": true', "Questions item 3",
                       "Questions item 6", "Holding work item 2", "start_needs: <JSON list>", "`sprint ask`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.after)
        needs = self.after.index("--needs-file")
        for first in ("`engine deliver", "`engine batch <issues>"):
            self.assertLess(self.after.index("## Needs from a person"), self.after.index(first))
            self.assertLess(needs, self.after.index(first, self.after.index("Report the new issues")))
        # The fields and their order, not the wording: the needs file and its tag come before the first engine run.
        self.assertLess(self.after.index("--needs-file", self.after.index("Report the new issues")),
                        self.after.index("`engine batch <issues>"))
        self.assertLess(self.after.index("`start_needs`"), self.after.index('"start": true'))

        self.assertIn("`need`", self.item(4))
        later = self.item(6)
        for needle in ("`need`", "`start`", '"credential": true'):
            with self.subTest(later=needle):
                self.assertIn(needle, later)

    def test_a_plan_outline_issue_sends_its_needs_first_marked_as_asked_at_the_start(self) -> None:
        clause = self.after.partition("--plan outline`")[2].partition(", and follow")[0]
        self.assertIn("`sprint ask`", clause)
        self.assertIn('"start": true', clause)

    def test_a_sprint_of_one_issue_with_needs_starts_through_one_batch_and_never_a_direct_delivery_after_it(
            self) -> None:
        text = self.after
        for command in ("engine batch <issues> --needs-file <file>", "`engine deliver <issue>`"):
            with self.subTest(command=command):
                self.assertIn(command, text)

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
