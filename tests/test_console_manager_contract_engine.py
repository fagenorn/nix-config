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
        scope = _flat(self.after + self.live)
        self.assertEqual(scope.count("deliver-batch"), 1)
        sentence = next(s for s in scope.split(". ") if "deliver-batch" in s)
        for needle in ("fallback", "report", "lead", "reason"):
            with self.subTest(needle=needle):
                self.assertIn(needle, sentence)

    def test_a_look_issue_releases_the_engine_claim_before_any_fallback(self) -> None:
        step = _flat(self.after.partition("4. Report the new issues")[2].partition("\n5. ")[0])
        for needle in (
            "`look-not-on-engine`",
            "`forge-claim release --repo <slug> --issue <n> --holder <host>/<run>`",
            "`deliver-standard`",
            "`lane: direct`",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, step)
        self.assertLess(step.index("`forge-claim release"), step.index("`deliver-batch`"))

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

    def test_a_look_stop_puts_its_pictures_or_its_reason_on_the_card(self) -> None:
        look = self.text.partition("## A look before merge")[2].partition("\n## ")[0]
        step = _flat(look.partition("\n2. ")[2].partition("\n3. ")[0])
        for needle in (
            "`look.pictures`",
            "the before, the after and each unpaired one",
            "`look.reason`",
            "in place of pictures",
            "take none yourself",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, step)


if __name__ == "__main__":
    unittest.main()
