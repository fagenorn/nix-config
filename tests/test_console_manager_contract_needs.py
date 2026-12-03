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

        self.assertIn("`need`", self.item(4))
        self.assertIn("again", self.item(4))
        later = self.item(6)
        for needle in ("`need`", "`start`", "missed"):
            with self.subTest(later=needle):
                self.assertIn(needle, later)


if __name__ == "__main__":
    unittest.main()
