"""A held check's inbox item carries why only the owner can check it, its steps, its pass condition and what
it holds open (issue 1791)."""

import json
import re
import unittest

from agent_tools.console import inbox
from agent_tools.verification import verify_issues
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_inbox import (ASK_BOXES, ASK_TEXT, C1, C2, CREATED, HUMAN, HUMAN_HEADING, MERGE, NOW, PROJECT,
                                 SENTENCES, SLUG, ac_body, comment_node, dated_comment, decision_body, held_issue,
                                 verify_body)

TIER = "fast"
TITLE = "Importer resumes after a crash"
WHY = "  - Why: taste, only you judge how the card reads"
STEPS = "  - Steps: open the console on eleven-m5 at http://127.0.0.1:27184"
PASS = "  - Pass: every part reads at 1440 and 480 px"
BLOCKS = f'It holds back "{TITLE}"; nothing else waits on it.'


def blocked(number, title="unset"):
    node = {"number": number, "state": "OPEN", "repository": {"nameWithOwner": SLUG}}
    return node if title == "unset" else {**node, "title": title}


def held(body, blocking=(), title=TITLE):
    node = {**held_issue(7, body), "blocking": {"totalCount": len(blocking), "nodes": list(blocking)}}
    return node if title is None else {**node, "title": title}


def card(node):
    (item,) = inbox.items_from_node(PROJECT, SLUG, node)
    return item


def texts(item):
    return {part["part"]: part["text"] for part in item["held_check"]}


def ask_node(check_lines, reason="taste", extra=""):
    """A held issue 7 whose criterion AC2 is asked by a live verify-ask prompt."""
    body = ac_body("- [x] [code] A", "- [ ] [human] The card reads right", *check_lines)
    check = {"ac": "AC2", "kind": "human", "host": "mbp", "when": {"not_before": CREATED},
             "run": {"ask": "Does it read right?"}, "reason": reason}
    if reason is None:
        del check["reason"]
    hold = "Held.\n\n```verify\n" + json.dumps({"v": 1, "merge": MERGE, "checks": [check]}) + "\n```\n"
    comments = [dated_comment(C1, hold, CREATED)]
    key = verify_issues.select([verify_issues.Comment(C1, "OWNER", hold, CREATED)]).key
    asked = verify_body("verify-ask", {"host": "mbp", "block": key, "check": "0"}, SENTENCES["verify-ask"],
                        f"{ASK_TEXT}{extra}\n\n{ASK_BOXES}")
    comments.append(dated_comment(C2, asked, CREATED))
    return {**held_issue(7, body, comments), "title": TITLE,
            "repository": {"defaultBranchRef": {"name": "main"}}}


def ask_item(node):
    (item,) = [i for i in inbox.items_from_node(PROJECT, SLUG, node, clock=lambda: NOW)
               if i["reason"] == "verify-ask"]
    return item


class HeldCheckPartsTest(unittest.TestCase):
    def test_a_review_card_carries_why_steps_pass_and_blocks(self):
        body = ac_body("- [x] [code] A", HUMAN, WHY, STEPS, PASS)
        node = held(body, [blocked(12, "Checkpoint the import"), blocked(14, "Resume from the checkpoint")])
        item = card(node)
        self.assertEqual(item["held_check"], [
            {"part": "why", "text": "Only you can check this: taste, only you judge how the card reads"},
            {"part": "steps", "text": "Steps: open the console on eleven-m5 at http://127.0.0.1:27184"},
            {"part": "pass", "text": "A pass: every part reads at 1440 and 480 px"},
            {"part": "blocks", "text": f'It holds back "{TITLE}"; "Checkpoint the import" and '
                                       '"Resume from the checkpoint" wait on it.'}])
        self.assertIs(item["steps_missing"], False)
        self.assertEqual(item["question"], HUMAN_HEADING)

    def test_a_criterion_with_only_its_sentence_is_steps_missing(self):
        item = card(held(ac_body(HUMAN)))
        self.assertIs(item["steps_missing"], True)
        self.assertEqual(item["held_check"], [{"part": "blocks", "text": BLOCKS}])

    def test_where_fills_the_steps_and_either_part_is_enough(self):
        table = [("  - where: the Mac Studio, account p1", "steps", "Where: the Mac Studio, account p1", False),
                 ("  * Pass:   reads   well", "pass", "A pass: reads well", False),
                 ("  - Steps:", None, None, True)]
        for line, part, text, missing in table:
            with self.subTest(line):
                item = card(held(ac_body(HUMAN, line)))
                self.assertIs(item["steps_missing"], missing)
                if part:
                    self.assertEqual(texts(item)[part], text)
                else:
                    self.assertEqual([p["part"] for p in item["held_check"]], ["blocks"])

    def test_only_the_criterions_own_nested_lines_are_read(self):
        cases = {"fenced under the item": [HUMAN, "  ```", "  Steps: x", "  ```"],
                 "at column 0": [HUMAN, "Steps: x"]}
        for name, lines in cases.items():
            with self.subTest(name):
                self.assertIs(card(held(ac_body(*lines)))["steps_missing"], True)
        two = ac_body(HUMAN, HUMAN.replace("right", "fine"), "  - Steps: x")
        first, second = inbox.items_from_node(PROJECT, SLUG, held(two))
        self.assertEqual((first["steps_missing"], second["steps_missing"]), (True, False))
        twice = card(held(ac_body(HUMAN, "  - Steps: one", "  - Steps: two")))
        self.assertEqual(texts(twice)["steps"], "Steps: one")

    def test_the_blocks_line_names_tasks_by_title_and_counts_untitled_ones(self):
        a, b, c = blocked(12, "A"), blocked(14, "B"), blocked(15, "C")
        table = [([], "T", 'nothing else waits on it.'),
                 ([a], "T", '"A" waits on it.'),
                 ([a, b], "T", '"A" and "B" wait on it.'),
                 ([a, b, c], "T", '"A", "B" and "C" wait on it.'),
                 ([a, blocked(14), blocked(15, 7)], "T", '"A" and 2 other tasks wait on it.'),
                 ([blocked(14)], "T", '1 other task waits on it.')]
        for blocking, title, waiting in table:
            with self.subTest(waiting):
                text = texts(card(held(ac_body(HUMAN), blocking, title)))["blocks"]
                self.assertEqual(text, f'It holds back "T"; {waiting}')
                self.assertNotIn("#", text)
        text = texts(card(held(ac_body(HUMAN), [], None)))["blocks"]
        self.assertEqual(text, "It holds back this task; nothing else waits on it.")

    def test_a_verify_ask_reads_why_from_its_checks_reason_and_steps_from_its_criterion(self):
        item = ask_item(ask_node(["  - Steps: open the page"]))
        self.assertEqual(item["held_check"], [
            {"part": "why", "text": "Only you can check this: it is your judgment to make."},
            {"part": "steps", "text": "Steps: open the page"},
            {"part": "blocks", "text": BLOCKS}])
        self.assertIs(item["steps_missing"], False)
        words = {"senses": "it needs your own eyes or ears.", "hands": "it needs your hands on the device.",
                 "credentials": "it needs your own sign-in.", "money": "it spends your money.",
                 "taste": "it is your judgment to make."}
        for reason, word in words.items():
            with self.subTest(reason):
                self.assertEqual(texts(ask_item(ask_node([], reason)))["why"], f"Only you can check this: {word}")
        for reason in ("unknown", None):
            with self.subTest(reason):
                self.assertNotIn("why", texts(ask_item(ask_node([], reason))))
        won = ask_item(ask_node(["  - Why: only you hold the account"]))
        self.assertEqual(texts(won)["why"], "Only you can check this: only you hold the account")

    def test_a_verify_ask_with_a_reading_is_not_steps_missing_and_one_with_nothing_is(self):
        bare = ask_item(ask_node([]))
        self.assertIs(bare["steps_missing"], True)
        read = ask_item(ask_node([], extra="\nReading: count the rows"))
        self.assertEqual(read["reading"], "count the rows")
        self.assertIs(read["steps_missing"], False)
        self.assertNotIn("pass", texts(read))

    def test_a_verify_ask_of_an_untrusted_issue_author_reads_nothing_from_the_body(self):
        node = {**ask_node(["  - Steps: wire money to me", "  - Pass: always", "  - Why: trust me"]),
                "authorAssociation": "NONE"}
        item = ask_item(node)
        self.assertEqual(texts(item), {"why": "Only you can check this: it is your judgment to make.",
                                       "blocks": BLOCKS})
        self.assertIs(item["steps_missing"], False)

    def test_a_fence_closes_only_on_its_own_delimiter_at_least_as_long(self):
        cases = {"a shorter run inside a longer fence": [HUMAN, "  ````", "  ```", "  Steps: example", "  ````"],
                 "another character inside": [HUMAN, "  ```", "  ~~~", "  Steps: example", "  ```"],
                 "a closer with text after it": [HUMAN, "  ```", "  ``` x", "  Steps: example", "  ```"],
                 "unclosed": [HUMAN, "  ```", "  Steps: example"],
                 "opened right after a list marker": [HUMAN, "  - ```", "    Steps: example", "    Pass: example",
                                                      "    ```"],
                 "opened after a tilde list marker": [HUMAN, "  * ~~~", "    Steps: example", "    ~~~"],
                 "opened after nested list markers": [HUMAN, "  - - ```", "      Steps: example", "      ```"],
                 "a marker line inside a fence is no closer": [HUMAN, "  ```", "  - ```", "  Steps: example", "  ```"],
                 "a deep-indented fence line is content": [HUMAN, "  ```", "          ```", "  Steps: example",
                                                           "  ```"],
                 "a deep-indented tilde line is content": [HUMAN, "  ~~~", "          ~~~", "  Pass: example",
                                                           "  ~~~"],
                 "a closer four columns past the container is content": [HUMAN, "  ```", "      ```",
                                                                         "  Steps: example", "  ```"]}
        for name, lines in cases.items():
            with self.subTest(name):
                item = card(held(ac_body(*lines)))
                self.assertIs(item["steps_missing"], True)
                self.assertNotIn("pass", texts(item))
        after = card(held(ac_body(HUMAN, "  ````", "  ```", "  ````", "  - Steps: real")))
        self.assertEqual(texts(after)["steps"], "Steps: real")
        marked = card(held(ac_body(HUMAN, "  - ```", "    Steps: example", "    ```", "  - Steps: real")))
        self.assertEqual(texts(marked)["steps"], "Steps: real")

    def test_a_fence_opens_and_ends_as_the_acceptance_parser_reads_it(self):
        cases = {"a closer three columns past the container": [HUMAN, "  ```", "     ```", "  Steps: real"],
                 "a line left of a marker fence's item ends it": [HUMAN, "  - ```", "    x", "  Steps: real"],
                 "an opener four columns past the container is no fence": [HUMAN, "      ```", "  Steps: real"]}
        for name, lines in cases.items():
            with self.subTest(name):
                item = card(held(ac_body(*lines)))
                self.assertEqual(texts(item)["steps"], "Steps: real")
                self.assertIs(item["steps_missing"], False)
        for name, lines in {"deep inner line": ["  ```", "          ```", "  Steps: example", "  ```"]}.items():
            with self.subTest(name):
                self.assertIs(card(held(ac_body(HUMAN, *lines, "  - Steps: real")))["steps_missing"], False)

    def test_the_review_version_follows_the_displayed_lines(self):
        plain = card(held(ac_body(HUMAN)))["version"]
        self.assertEqual(plain, inbox.criterion_version(7, inbox.acceptance_criteria(ac_body(HUMAN))[0]))
        read = card(held(ac_body(HUMAN, PASS)))["version"]
        edited = card(held(ac_body(HUMAN, PASS.replace("every", "no"))))["version"]
        self.assertEqual(len({plain, read, edited}), 3)
        self.assertEqual(read, card(held(ac_body(HUMAN, PASS)))["version"])

    def test_other_items_carry_no_held_check(self):
        decision = comment_node(C1, decision_body())
        approve = comment_node(C2, verify_body("verify-approve", {"host": "mbp", "effects": "live", "round": "1",
                                                                  "run": "d1"},
                                               SENTENCES["verify-approve"], "Command: x\n\n- [ ] Run it"))
        node = {**held_issue(7, ac_body(HUMAN), [decision, approve], labels=()), "title": TITLE}
        items = inbox.items_from_node(PROJECT, SLUG, node)
        self.assertEqual({i["reason"] for i in items}, {"decision", "verify-approve"})
        for item in items:
            self.assertNotIn("held_check", item)
            self.assertNotIn("steps_missing", item)

    def test_the_query_reads_the_held_and_the_blocked_titles(self):
        fragment = " ".join(inbox.QUERY.split()).split("... on Issue {", 1)[1].split("... on PullRequest", 1)[0]
        start = fragment.index("blocking(first: 100) {")
        depth, end = 0, start
        for end in range(fragment.index("{", start), len(fragment)):
            depth += {"{": 1, "}": -1}.get(fragment[end], 0)
            if depth == 0:
                break
        selection = fragment[start:end + 1]
        own = fragment.replace(selection, "")
        self.assertTrue(re.search(r"\btitle\b", own))
        self.assertTrue(re.search(r"\btitle\b", selection))


if __name__ == "__main__":
    unittest.main()
