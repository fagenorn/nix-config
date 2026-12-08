"""Contract tests for the pure start-needs parser (`agent_tools.delivery.engine_needs`, #2175)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.console import card_parts, sprints
from agent_tools.delivery import engine_batch, engine_needs
from agent_tools.delivery.engine_runs import Refused

TIER = "fast"  # the pure parser and round builder: a temp file at most, no process, no repository

BODY = """Build the importer.

## Needs from a person

- credential: the registrar API key for example.org
- Decide whether the export may drop the legacy column
  (the old reports read it)

```
## Needs from a person
- not an entry, it is inside a fence
```

## Notes

- not an entry, it is under another heading
"""


def written(directory: str, content: object) -> Path:
    path = Path(directory) / "needs.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


LONG_FENCE = """## Needs from a person

- Decide the cut

````markdown
```
- not an entry, the three backticks do not close the four
```
- still not an entry
````

- Name the owner
"""


class EngineNeedsTest(unittest.TestCase):
    def test_a_fence_closes_only_on_a_run_as_long_as_its_opener(self) -> None:
        self.assertEqual([e.text for e in engine_needs.parse(LONG_FENCE, 12)],
                         ["Decide the cut", "Name the owner"])

    def test_each_entry_under_the_heading_becomes_one_start_question_and_a_credential_one_offers_only_in_place(self) -> None:
        entries = engine_needs.parse(BODY, 12)
        self.assertEqual(
            [(e.issue, e.credential, e.text) for e in entries],
            [(12, True, "the registrar API key for example.org"),
             (12, False, "Decide whether the export may drop the legacy column (the old reports read it)")])

        start = engine_needs.start_round(entries)
        self.assertEqual(start.overflow, [])
        self.assertNotIn("blocker", start.round)
        checked = sprints.checked_round(start.round)
        key, decision = checked["questions"]
        for question in (key, decision):
            self.assertIn("#12", question["question"])
            self.assertEqual(question["blocks"].count("#12"), 1)
            self.assertIn("step", question["blocks"])
        self.assertEqual(key["need"], {"issue": 12, "credential": True, "start": True})
        self.assertEqual(decision["need"], {"issue": 12, "start": True})
        self.assertEqual(key["options"], ["It is in place"])
        self.assertNotIn("needs_words", key)
        self.assertIn("registrar API key", key["context"])
        self.assertIn("sops", key["context"])
        self.assertIn("never type", key["context"].lower())
        self.assertEqual(decision["options"][0], "It is done")
        self.assertEqual(len(decision["options"]), 2)
        self.assertEqual(decision["needs_words"], decision["options"][1:])

        self.assertEqual(engine_needs.parse("Build it.\n\n## Notes\n\n- a bullet\n", 12), [])

        with tempfile.TemporaryDirectory() as directory:
            read = engine_needs.read_needs_file(
                written(directory, [{"issue": 13, "text": "credential: the DNS token"},
                                    {"issue": 12, "text": "Decide the cut"}]), {12, 13})
            self.assertEqual([(e.issue, e.credential, e.text) for e in read],
                             [(13, True, "the DNS token"), (12, False, "Decide the cut")])
            for bad in ([{"issue": 99, "text": "outside the batch"}], [{"issue": 12, "text": "  "}],
                        [{"issue": True, "text": "x"}], [{"issue": 12, "text": "credential:"}],
                        {"issue": 12, "text": "x"}, [{"issue": 12, "text": "x", "extra": 1}]):
                with self.assertRaises(Refused):
                    engine_needs.read_needs_file(written(directory, bad), {12, 13})

        many = [engine_needs.Entry(12, f"Thing {n}", False) for n in range(11)]
        start = engine_needs.start_round(many)
        self.assertEqual(len(start.round["questions"]), sprints.MAX_ROUND_QUESTIONS)
        self.assertEqual(start.overflow, many[-1:])
        sprints.checked_round(start.round)

        indented = "## Needs from a person\n\n  - Decide the cut\n   * credential: the DNS token\n      deeper text\n"
        self.assertEqual([(e.credential, e.text) for e in engine_needs.parse(indented, 12)],
                         [(False, "Decide the cut"), (True, "the DNS token deeper text")])

        nested = ("## Needs from a person\n\n- credential: Google OAuth client for sign-in\n  - client id\n"
                  "  - client secret\n    deeper text\n- Decide the cut\n  * the wording\n")
        entries = engine_needs.parse(nested, 12)
        self.assertEqual([(e.credential, e.text) for e in entries],
                         [(True, "Google OAuth client for sign-in client id client secret deeper text"),
                          (False, "Decide the cut the wording")])
        (question,) = sprints.checked_round(engine_needs.start_round(entries[:1]).round)["questions"]
        self.assertEqual((question["options"], "needs_words" in question), ([engine_needs.IN_PLACE], False))

        child_tag = ("## Needs from a person\n\n- Set up Cloudflare for the site\n  - credential: the DNS API token\n"
                     "- Decide the cut\n  - the wording\n")
        entries = engine_needs.parse(child_tag, 12)
        self.assertEqual([(e.credential, e.text) for e in entries],
                         [(True, "Set up Cloudflare for the site the DNS API token"),
                          (False, "Decide the cut the wording")])
        (question,) = sprints.checked_round(engine_needs.start_round(entries[:1]).round)["questions"]
        self.assertEqual((question["options"], "needs_words" in question), ([engine_needs.IN_PLACE], False))

        long = engine_needs.Entry(12, "word " * 200, True)
        (question,) = sprints.checked_round(engine_needs.start_round([long]).round)["questions"]
        self.assertLessEqual(len(question["question"]), sprints.MAX_ASK_CHARS)
        self.assertIn("sops", question["context"])

    def test_a_credential_child_at_any_indent_or_marker_still_makes_a_credential_card(self) -> None:
        head = "## Needs from a person\n\n- Set up Cloudflare for the site\n"
        for name, children, text in (
                ("four spaces", "    - credential: the DNS API token\n", "the DNS API token"),
                ("tab", "\t- credential: the DNS API token\n", "the DNS API token"),
                ("grandchild", "  - for the site\n      - credential: the DNS API token\n",
                 "for the site the DNS API token"),
                ("ordered", "  1. credential: the DNS API token\n", "the DNS API token"),
                ("ordered paren, four spaces", "    2) credential: the DNS API token\n", "the DNS API token"),
                ("tab grandchild", "\t- for the site\n\t\t- credential: the DNS API token\n",
                 "for the site the DNS API token"),
                ("empty marker", "  -\n    credential: the DNS API token\n", "the DNS API token"),
                ("empty ordered marker", "  1.\n     credential: the DNS API token\n", "the DNS API token"),
                ("empty marker, trailing space", "  - \n    credential: the DNS API token\n", "the DNS API token"),
                ("empty tab marker", "\t-\n\t\tcredential: the DNS API token\n", "the DNS API token"),
                ("checkbox on the continuation line", "  -\n    [ ] credential: the DNS API token\n",
                 "the DNS API token"),
                ("checked box on the continuation line", "  -\n    [x] credential: the DNS API token\n",
                 "the DNS API token"),
                ("empty grandchild on the marker line", "  - -\n      credential: the DNS API token\n",
                 "the DNS API token"),
                ("empty ordered grandchild", "  - 1.\n       credential: the DNS API token\n", "the DNS API token")):
            with self.subTest(name):
                entries = engine_needs.parse(head + children + "- Decide the cut\n", 12)
                self.assertEqual([(e.credential, e.text) for e in entries],
                                 [(True, "Set up Cloudflare for the site " + text), (False, "Decide the cut")])
                (question,) = sprints.checked_round(engine_needs.start_round(entries[:1]).round)["questions"]
                self.assertEqual((question["options"], "needs_words" in question), ([engine_needs.IN_PLACE], False))

    def test_a_credential_tag_off_the_content_column_or_past_a_blank_line_stays_literal_text(self) -> None:
        head = "## Needs from a person\n\n- Set up Cloudflare for the site\n"
        for name, children in (
                ("one column short", "  -\n   credential: the DNS API token\n"),
                ("blank line between", "  -\n\n    credential: the DNS API token\n"),
                ("grandchild one column short", "  - -\n     credential: the DNS API token\n")):
            with self.subTest(name):
                entries = engine_needs.parse(head + children + "- Decide the cut\n", 12)
                self.assertEqual([(e.credential, e.text) for e in entries],
                                 [(False, "Set up Cloudflare for the site credential: the DNS API token"),
                                  (False, "Decide the cut")])

    def test_an_entry_naming_a_picture_file_or_screenshots_still_makes_a_card_the_console_accepts(self) -> None:
        entries = [engine_needs.Entry(12, "Supply logo.png", False),
                   engine_needs.Entry(12, "credential: the Screenshots/ bucket key, as in a screen shot", True)]
        checked = sprints.checked_round(engine_needs.start_round(entries).round)
        for question in checked["questions"]:
            for part in (question["question"], question["context"]):
                self.assertIsNone(sprints.LOOK_WORDS.search(part), part)
        self.assertIn("logo png", checked["questions"][0]["question"])
        self.assertEqual(entries[0].text, "Supply logo.png")

    def test_every_start_question_carries_steps_so_the_console_warns_of_none(self) -> None:
        entries = [engine_needs.Entry(12, "the registrar API key", True),
                   engine_needs.Entry(12, "Decide the cut", False),
                   engine_needs.Entry(13, "the DNS token", True, late=True),
                   engine_needs.Entry(13, "Supply the logo", False, late=True),
                   engine_needs.Entry(12, "credential: " + "word " * 200, True)]
        checked = sprints.checked_round(engine_needs.start_round(entries).round)
        for entry, question in zip(entries, checked["questions"], strict=True):
            with self.subTest(entry.text[:20]):
                self.assertTrue(question["steps"].strip())
                self.assertLessEqual(len(question["steps"]), sprints.MAX_STEPS_CHARS)
                self.assertNotIn("steps", card_parts.lacking(question))
                want = engine_needs.IN_PLACE if entry.credential else engine_needs.DONE
                self.assertIn(want, question["steps"])
                if not entry.credential:
                    self.assertIn(engine_needs.ANSWER, question["steps"])

    @staticmethod
    def request_bytes(questions: list[dict]) -> int:
        """The bytes of the request `sprint ask` sends for `questions`, a 16-character id and a 43-character secret."""
        return len(json.dumps({"sprint_id": "0123456789abcdef", "secret": "s" * 43,
                               "round": {"questions": questions}}).encode())

    def test_a_round_asks_every_question_that_fits_one_request_and_names_only_the_rest_unsent(self) -> None:
        # 389 four-byte characters per need, twelve bytes each as JSON: all ten questions fit by 370 bytes, 400 do not.
        for width, want in ((389, 10), (400, None)):
            with self.subTest(width=width):
                entries = [engine_needs.Entry(10 + n, "\U0001F600" * width, False) for n in range(10)]
                start = engine_needs.start_round(entries)
                asked = len(start.round["questions"])
                self.assertEqual(start.overflow, entries[asked:])
                self.assertLessEqual(self.request_bytes(start.round["questions"]), 65536)
                if want is not None:
                    self.assertEqual(asked, want)
                else:
                    self.assertLess(asked, 10)
                    everything = [engine_needs._question(e) for e in entries]
                    self.assertGreater(self.request_bytes(everything[:asked + 1]), 65536)

    def test_the_unsent_entries_of_a_needs_event_come_from_its_recorded_sent_count_else_the_old_ten(self) -> None:
        rows = [{"credential": False, "issue": 10 + n, "source": "body", "text": "x"} for n in range(12)]
        for name, event, first in (("recorded", {"sent": 9}, 9), ("recorded none", {"sent": 0}, 0),
                                   ("older event", {}, 10)):
            with self.subTest(name):
                unsent = engine_batch._start_needs([{"event": "needs", "error": None, "entries": rows, **event}])
                self.assertEqual(unsent, [{**row, "reason": engine_batch.OVERFLOW} for row in rows[first:]])

    def test_the_needs_event_records_how_many_questions_were_sent(self) -> None:
        wide = "\U0001F600" * 400
        entries = [{"credential": False, "issue": 10 + n, "source": "body", "text": wide} for n in range(10)]
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            (directory / "events.jsonl").write_text("")
            ledger = engine_batch.Ledger(directory)
            sent = []
            engine_batch._ask_needs(ledger, entries, lambda round_: (sent.append(round_) or 7, None))
            (needs,) = [e for e in engine_batch._events(directory) if e["event"] == "needs"]
        self.assertEqual(needs["sent"], len(sent[0]["questions"]))
        self.assertLess(needs["sent"], 10)

    def test_a_late_entry_is_asked_without_the_start_mark(self) -> None:
        late = engine_needs.Entry(12, "the DNS token", True, late=True)
        (question,) = sprints.checked_round(engine_needs.start_round([late]).round)["questions"]
        self.assertEqual(question["need"], {"issue": 12, "credential": True})


if __name__ == "__main__":
    unittest.main()
