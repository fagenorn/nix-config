"""The desk page's card for an owner-approved action: its line and its exact command."""

import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import PAGE, Q0, START, frame, full, has_class, nodes, question, render

TIER = "fast"


ACTION_COMMAND = "curl -sS -X POST http://127.0.0.1:27999/api/plan-approve --data '<b>x</b>'"
ACTION_LINE = ("Choosing \"Run it once\" lets the manager run exactly this command once, "
               "within 60 minutes of your answer:")


class PageActionTest(unittest.TestCase):
    def test_an_action_card_shows_the_exact_command_under_its_line(self) -> None:
        asked = {**question(0, "May the manager run this one Apply?", ["Run it once", "Do not run it"],
                            "Run it once"),
                 "owner_only": True, "consequential": True,
                 "action": {"command": ACTION_COMMAND, "approve_index": 0, "line": ACTION_LINE}}
        (snap,) = render([START, {"frame": frame([asked])}, {"snapshot": True}])
        (lead,) = [n for n in nodes(snap["inbox"]) if has_class(n, "lead")]
        (line,) = [n for n in nodes(lead) if has_class(n, "action-line")]
        (command,) = [n for n in nodes(lead) if has_class(n, "action-command")]
        self.assertEqual(line["tag"], "p")
        self.assertEqual(full(line), ACTION_LINE)
        self.assertEqual(command["tag"], "pre")
        self.assertEqual(full(command), ACTION_COMMAND)
        kids = lead["children"]
        self.assertLess(kids.index(line), kids.index(command))

    def test_the_command_is_drawn_in_logical_order_whatever_letters_it_holds(self) -> None:
        # Right-to-left letters are legitimate text, so the card cannot refuse them; without a bidi
        # override the browser would reorder and mirror the characters between two of them, and the
        # owner would read other than the bytes that run (e.g. "echo hi \u05d0#" then ">\u05d0 rm").
        (rule,) = re.findall(r"^\.action-command \{([^}]*)\}", PAGE.read_text(encoding="utf-8"), re.M)
        declarations = {key.strip(): value.strip()
                        for key, value in (part.split(":", 1) for part in rule.split(";") if part.strip())}
        self.assertEqual(declarations["direction"], "ltr")
        self.assertEqual(declarations["unicode-bidi"], "bidi-override")

    def test_an_inbox_row_command_is_covered_by_the_same_unscoped_override(self) -> None:
        # The override must not hang off `.card`: a second open question renders as a `li.row`, and
        # the owner approves from that row too.
        hebrew = "echo hi \u05d0# ;>\u05d0 rm -rf ~"
        def action_question(index: int, command: str) -> dict:
            return {**question(index, f"May the manager run Apply {index}?", ["Run it once", "Do not run it"],
                               "Run it once"),
                    "owner_only": True, "consequential": True,
                    "action": {"command": command, "approve_index": 0, "line": ACTION_LINE}}
        (snap,) = render([START, {"frame": frame([action_question(0, ACTION_COMMAND),
                                                  action_question(1, hebrew)])}, {"snapshot": True}])
        (row,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "li" and has_class(n, "row")]
        (command,) = [n for n in nodes(row) if has_class(n, "action-command")]
        self.assertEqual(full(command), hebrew)
        css = PAGE.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^[^\n{]*action-command[^\n{]*\{", css, re.M), [".action-command {"])

    def test_the_command_is_one_unbreakable_span_per_word_with_plain_gaps(self) -> None:
        command = "journalctl --unit upload-worker.service  --since today"
        def asked(index: int) -> dict:
            return {**question(index, f"May the manager run Apply {index}?", ["Run it once", "Do not run it"],
                               "Run it once"),
                    "owner_only": True, "consequential": True,
                    "action": {"command": command, "approve_index": 0, "line": ACTION_LINE}}
        (snap,) = render([START, {"frame": frame([asked(0), asked(1)])}, {"snapshot": True}])
        (lead,) = [n for n in nodes(snap["inbox"]) if has_class(n, "lead")]
        (row,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "li" and has_class(n, "row")]
        for surface, card in (("lead", lead), ("row", row)):
            with self.subTest(surface=surface):
                (pre,) = [n for n in nodes(card) if has_class(n, "action-command")]
                kids = pre["children"]
                self.assertEqual([c["tag"] for c in kids], ["span"] * 9)
                self.assertEqual([full(c) for c in kids], ["journalctl", " ", "--unit", " ", "upload-worker.service",
                                                          "  ", "--since", " ", "today"])
                self.assertEqual([c["cls"] for c in kids], ["action-word", "", "action-word", "", "action-word", "",
                                                            "action-word", "", "action-word"])
                self.assertEqual(full(pre), command)

    def test_the_command_rule_wraps_only_at_spaces_and_hangs_its_continued_lines(self) -> None:
        css = PAGE.read_text(encoding="utf-8")

        def declarations(rule: str) -> dict[str, str]:
            return {key.strip(): value.strip()
                    for key, value in (part.split(":", 1) for part in rule.split(";") if part.strip())}
        (command_rule,) = re.findall(r"^\.action-command \{([^}]*)\}", css, re.M)
        # The word rule must hang off no ancestor (`.card .action-word` would leave an inbox row's words free
        # to break at hyphens), so its selector list is exactly the bare class.
        rules = re.findall(r"([^{}]*action-word[^{}]*)\{([^}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S))
        self.assertEqual([selector.strip() for selector, _ in rules], [".action-word"])
        ((_, word_rule),) = rules
        command, word = declarations(command_rule), declarations(word_rule)
        self.assertEqual({key: command[key] for key in ("padding-left", "text-indent", "overflow-x", "white-space",
                                                        "overflow-wrap", "direction", "unicode-bidi")},
                         {"padding-left": "2ch", "text-indent": "-2ch", "overflow-x": "auto",
                          "white-space": "pre-wrap", "overflow-wrap": "normal", "direction": "ltr",
                          "unicode-bidi": "bidi-override"})
        self.assertEqual(word["white-space"], "nowrap")
        self.assertNotIn("display", word)
        self.assertNotIn("unicode-bidi", word)

    def test_a_question_with_no_action_shows_no_action_nodes(self) -> None:
        (snap,) = render([START, {"frame": frame([Q0])}, {"snapshot": True}])
        found = [n for n in nodes(snap["inbox"])
                 if has_class(n, "action-line") or has_class(n, "action-command")]
        self.assertEqual(found, [])
