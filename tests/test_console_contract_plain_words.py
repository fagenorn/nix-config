"""The manager contract sends what a manager writes for the owner to the plain-words rule.

Run: just agent-workflow-tests
"""
import json
import re
import unittest

from agent_tools.console import sprint

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_sprint_command import run_sprint

TIER = "fast"


class ContractPlainWordsTest(unittest.TestCase):
    def test_the_contract_says_status_lines_cards_and_questions_follow_the_plain_words_rule(self):
        text = run_sprint("contract").stdout
        section = text.partition("\n## Writing for the owner\n")[2].partition("\n## ")[0]
        self.assertNotEqual(section, "")
        flat = " ".join(section.split())
        self.assertIn("every status line, card and question you write follows the plain-words rule", flat)
        self.assertIn("`docs/guides/write-for-the-owner.md`", flat)
        self.assertIn("`docs/guides/owner-words.md`", flat)

    def test_the_contract_states_the_one_rule(self):
        text = run_sprint("contract").stdout
        section = text.partition("\n## Writing for the owner\n")[2].partition("\n## ")[0]
        flat = " ".join(section.split())
        self.assertIn("a person who has never seen this system understands each sentence on its own", flat)
        self.assertIn("Never lean on a list of terms", flat)
        self.assertIn("rewrite that sentence with the words the warning gives", flat)
        self.assertIsNone(re.search(r"(?i)\bgloss", flat))

    def test_the_contract_forbids_a_foreground_wait_and_a_failed_read_counted_as_not_yet(self):
        text = run_sprint("contract").stdout
        section = text.partition("\n## Contract\n")[2].partition("\n## ")[0]
        items = [" ".join(item.split()) for item in re.split(r"\n(?=- )", section) if "foreground" in item]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertIn("Never wait in a foreground step", item)
        self.assertIn("the wait tool with an `until`", item)
        self.assertIn("a background task", item)
        self.assertIn("report a read that fails and never count it as not yet", item)
        self.assertEqual([f.word for f in sprint.words_found(item)], [])

    def test_the_printed_examples_of_owner_copy_use_no_internal_word(self):
        text = run_sprint("contract").stdout
        blocks = re.findall(r"```json\n(.*?)\n\s*```", text, re.S)
        self.assertEqual(len(blocks), 2)
        report, closing = (json.loads(block) for block in blocks)
        copy = [report["status"], report["next"], closing["summary"], closing["differently"]]
        copy += re.findall(r"for example `([^`]*)`", text)
        self.assertGreaterEqual(len(copy), 5)
        for line in copy:
            with self.subTest(line=line):
                self.assertEqual([f.word for f in sprint.words_found(line)], [])

    def test_the_sprint_line_rule_states_its_limits_and_both_examples(self):
        text = run_sprint("contract").stdout
        section = text.partition("\n## Reporting\n")[2].partition("\n## ")[0]
        self.assertNotEqual(section, "")
        flat = " ".join(section.split())
        for needle in ("at most 100 characters",
                       "8 to 14 words",
                       "everyday words that stand alone",
                       "Identifiers, inner procedures, lists and evidence stay in the report",
                       "Decisions and waiting states are left to the console"):
            with self.subTest(needle=needle):
                self.assertIn(needle, flat)
        # Each example sits under its own label: swapped labels would teach the opposite.
        good, _, bad_example = flat.partition(" Good: ")[2].partition(" Bad: ")
        self.assertEqual(good.strip(), '"Reports are working again, and future updates can install automatically."')
        self.assertTrue(bad_example.startswith(
            '"Two landings in line, both with the lead\'s word, waiting for the landing lock since 05:06."'))
        bad = "Two landings in line, both with the lead's word"
        for span in re.findall(r"for example `([^`]*)`", text):
            self.assertNotIn(bad, span)

    def test_the_decision_card_rule_states_each_limit_and_both_examples(self):
        text = run_sprint("contract").stdout
        section = text.partition("\n## Questions\n")[2].partition("\n## ")[0]
        self.assertNotEqual(section, "")
        flat = " ".join(section.split())
        limits = (
            "under 70 characters",
            "at most two short sentences, about 35 words",
            "costs, continuing commitments, access, customer impact and irreversible consequences up front",
            "two or three distinct actions, under five words each",
            "never preselect a consequential approval",
            "Details",
            "never ask the owner for technical setup or a check you can do",
        )
        for needle in limits:
            with self.subTest(limit=needle):
                self.assertIn(needle, flat)
        # Each example piece sits under its own label: swapped labels would teach the opposite.
        _, _, labelled = flat.partition(" Good: ")
        good, _, bad = labelled.partition(" Bad: ")
        for example in (
            "Should Nodo offer businesses their own email addresses?",
            "Businesses could receive email at their own address. "
            "We would run the service separately to protect Nodo's existing email.",
            "$10–15/year for the domain",
            "€5–7/month for hosting",
            "Customer email stays off until you approve the launch.",
            "Approve the budget",
            "Not now",
        ):
            with self.subTest(good=example):
                self.assertIn(example, good)
                self.assertNotIn(example, bad)
        bad_example = ("May Nodo buy one mail-only domain and rent one small mail server at Hetzner, "
                       "and will you create its three Cloudflare keys?")
        with self.subTest(bad=bad_example):
            self.assertTrue(bad.lstrip('"').startswith(bad_example))
            self.assertNotIn(bad_example, good)
        self.assertEqual(len(re.findall(r"```json\n", text)), 2)
        for span in re.findall(r"for example `([^`]*)`", text):
            self.assertNotIn("May Nodo buy", span)

    def test_the_card_and_round_rules_keep_the_limits_the_console_enforces(self):
        text = run_sprint("contract").stdout
        section = text.partition("\n## Questions\n")[2].partition("\n## ")[0]
        flat = " ".join(section.split())
        for needle in (
            # A repeated round needs the same blocker and pictures too: changing either is a new round (sprints.repeated_round).
            "(the same questions in the same order, blocker and pictures)",
            # what, why_you and after are single lines: a multiline value is refused (sprints.CARD_PARTS).
            "each one line of at most 140, 200 and 200 characters",
        ):
            with self.subTest(rule=needle):
                self.assertIn(needle, flat)
        notices = " ".join(text.partition("\n## Notices\n")[2].partition("\n## ")[0].split())
        self.assertIn("withdrawn and posted again for the same issue keeps that start", notices)
        self.assertEqual(notices.count("as one line"), 1)


if __name__ == "__main__":
    unittest.main()
