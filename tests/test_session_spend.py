"""What `agent_tools.delivery.session_spend.read` takes from a transcript a killed session left (issue 2154).

Each case writes a transcript under `<root>/<project>/<session>.jsonl` and reads it. The price is worked by hand from the
`claude-sonnet-5-5` row of `hosts/model_pricing.py` (input 2.00 dollars per million tokens).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import session_spend

TIER = "fast"

SESSION = "11111111-2222-3333-4444-555555555555"
MODEL = "claude-sonnet-5-5"


def assistant(identity: str, usage: dict) -> str:
    return json.dumps({"type": "assistant", "message": {"id": identity, "model": MODEL, "usage": usage}})


COMPLETE = assistant("msg_a", {"input_tokens": 1_000_000, "output_tokens": 0})
ZERO = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}


class SessionSpendTest(unittest.TestCase):
    def read(self, content: bytes):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "project").mkdir()
            (root / "project" / f"{SESSION}.jsonl").write_bytes(content)
            return session_spend.read(SESSION, [root])

    def test_a_transcript_cut_inside_a_multibyte_character_keeps_the_usage_of_its_complete_lines(self):
        euro = "€".encode("utf-8")
        content = (COMPLETE + "\n").encode("utf-8") + b'{"type": "user", "message": "' + euro[:2]

        spent = self.read(content)

        self.assertIsNotNone(spent)
        self.assertEqual(spent.tokens, {**ZERO, "input": 1_000_000})
        self.assertAlmostEqual(spent.spend_usd, 2.0, places=9)

    def test_an_assistant_record_with_an_empty_usage_is_not_a_reading(self):
        self.assertIsNone(self.read((assistant("msg_b", {}) + "\n").encode("utf-8")))

    def test_an_empty_usage_beside_a_real_one_adds_nothing(self):
        spent = self.read((COMPLETE + "\n" + assistant("msg_b", {}) + "\n").encode("utf-8"))

        self.assertEqual(spent.tokens, {**ZERO, "input": 1_000_000})
        self.assertAlmostEqual(spent.spend_usd, 2.0, places=9)


def tool_call(name: str, **given: object) -> str:
    return json.dumps({"type": "assistant", "message": {"id": "m", "content": [
        {"type": "tool_use", "id": "t", "name": name, "input": given}]}})


def text_only() -> str:
    return json.dumps({"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "done"}]}})


class LastToolCallTest(unittest.TestCase):
    def last(self, content: bytes | None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proj").mkdir()
            if content is not None:
                (root / "proj" / f"{SESSION}.jsonl").write_bytes(content)
            return session_spend.last_tool_call(SESSION, [root])

    def lines(self, *lines: str) -> bytes:
        return ("\n".join(lines) + "\n").encode("utf-8")

    def test_the_last_tool_call_of_the_transcript_is_named_with_its_command(self):
        content = self.lines(tool_call("Read", file_path="/a.py"),
                             tool_call("Bash", command="just test-files tests/x.py"), text_only())

        self.assertEqual(self.last(content), "Bash: just test-files tests/x.py")

    def test_a_call_with_no_known_input_key_is_its_name_and_whitespace_is_collapsed_and_cut(self):
        self.assertEqual(self.last(self.lines(tool_call("Bash", command="echo  a\n\tb"))), "Bash: echo a b")
        self.assertEqual(self.last(self.lines(tool_call("TodoWrite", todos=[]))), "TodoWrite")
        long = self.last(self.lines(tool_call("Bash", command="x" * 400)))
        self.assertEqual(len(long), 300)
        self.assertTrue(long.startswith("Bash: xxx"))

    def test_no_transcript_or_no_tool_call_is_none_and_a_bad_line_is_skipped(self):
        self.assertIsNone(self.last(None))
        self.assertIsNone(self.last(self.lines(text_only(), text_only())))
        content = b"\xff{\n" + self.lines(tool_call("Grep", pattern="foo"))
        self.assertEqual(self.last(content), "Grep: foo")


if __name__ == "__main__":
    unittest.main()
