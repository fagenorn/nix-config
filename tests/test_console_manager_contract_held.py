"""The manager contract and the delivery skills raise a card for work held for someone."""

import re
import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"
REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT = REPO_ROOT / "python/agent_tools/console/manager-contract.md"


class HeldContractTest(unittest.TestCase):
    def test_the_contract_and_the_delivery_skills_raise_a_card_for_a_held_item(self) -> None:
        text = CONTRACT.read_text(encoding="utf-8")
        flat = " ".join(text.split())
        self.assertIn("## Holding work for someone", text)
        self.assertLess(text.index("## Questions"), text.index("## Holding work for someone"))
        self.assertLess(text.index("## Holding work for someone"), text.index("## A live fault"))
        for needle in (
            "raise a card for whoever it waits on at the moment you hold it",
            "names what is held, why it is held and the one action that releases it",
            "A status line, a report's `inbox` or `next`, or a reply is not an ask",
            "A merge the guard refuses is not such a hold",
            "Send the held question as its own round now, open questions untouched,"
            " a round still carrying at most ten",
            "and leave a card already open as it is.",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, flat)
        self.assertNotIn("each carried again with its `replaces`", flat)
        rule = (
            "A stop holding work raises a card at once for whoever it waits on:"
            " what is held, why and the action that releases it."
        )
        for skill in ("deliver-standard", "deliver-batch"):
            path = REPO_ROOT / "home/common/claude-code/skills" / skill / "SKILL.md"
            with self.subTest(skill=skill):
                self.assertIn(rule, " ".join(path.read_text(encoding="utf-8").split()))

    def test_a_command_or_a_manual_product_test_is_never_the_owners_check(self) -> None:
        text = CONTRACT.read_text(encoding="utf-8")
        section = text[text.index("## Holding work for someone") : text.index("## A live fault")]
        flat = " ".join(section.split())
        for rule, needle in (
            ("an owner's check is never a command, a path, a flag or an exit code",
             "never a command, a file path, a flag or an exit code"),
            ("a command check is the manager's to run and is not filed for the owner",
             "A check that is a command is yours to run, never filed for the owner"),
            ("a manual test of the product is never asked of the owner",
             "A manual check of the product is never the owner's: "
             "do it yourself or bring the lead one business question"),
            ("Home shows the checks that are no command (home.py _shown)", "Home shows only the checks that are no command"),
        ):
            with self.subTest(rule=rule):
                self.assertIn(needle, flat)

    def test_the_contract_resumes_a_pictures_stop_before_any_card(self) -> None:
        text = CONTRACT.read_text(encoding="utf-8")
        section = text[text.index("## A look before merge") : text.index("## Questions")]
        self.assertIn("`look-pictures`", section)
        self.assertLess(section.index("`look-pictures`"), section.index("\n1. "))

    def test_a_new_batch_runs_on_engine_batch_and_the_old_program_is_only_the_fallback(self) -> None:
        skill = REPO_ROOT / "home/common/claude-code/skills/deliver-batch/SKILL.md"
        for name, path in (("skill", skill), ("contract", CONTRACT)):
            text = path.read_text(encoding="utf-8")
            with self.subTest(document=name):
                for needle in ("engine batch", "engine status", "engine stop", "run_in_background: true"):
                    self.assertIn(needle, text)
                # The skill's fallback is a paragraph of its own; the contract states it once, in After approval
                # item 4 (a sentence, not a paragraph), so its needles are the same rule in that wording.
                program = "deliver-batch.js" if name == "skill" else "`deliver-batch`"  # the contract names the skill
                if name == "skill":
                    fallbacks = [paragraph for paragraph in re.split(r"\n\s*\n", text) if program in paragraph]
                else:
                    fallbacks = [sentence for sentence in " ".join(text.split()).split(". ") if program in sentence]
                self.assertEqual(len(fallbacks), 1, fallbacks)
                (fallback,) = fallbacks
                flat = " ".join(fallback.split())
                if name == "skill":
                    self.assertIn("Fallback", fallback)
                    self.assertIn("only when `engine batch` refuses", flat)
                    self.assertRegex(flat, r"(?i)report that you fell back")
                else:
                    self.assertIn("`engine batch` refuses", flat)
                    self.assertIn("only a fallback: use it only then", flat)
                    self.assertIn("report it to the lead in your next report's `status` line", flat)
                self.assertLess(text.index("engine batch"), text.index(fallback))
                self.assertEqual(text.count(program), fallback.count(program))


if __name__ == "__main__":
    unittest.main()
