"""The manager contract tells a manager of every project to deliver on the engine (#2137)."""

import unittest
from pathlib import Path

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
        flat = _flat(self.text)
        self.assertEqual(self.text.count("deliver-batch"), 1)
        sentence = next(s for s in flat.split(". ") if "deliver-batch" in s)
        for needle in ("fallback", "report", "lead", "reason"):
            with self.subTest(needle=needle):
                self.assertIn(needle, sentence)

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


if __name__ == "__main__":
    unittest.main()
