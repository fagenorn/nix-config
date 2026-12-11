"""Every shipped review reply schema anchors a finding's `file` and `failing_input` (issue 2481).

A finding item that carries both members requires them as the non-empty string form the reply subset admits
(`{"type": "string", "minLength": 1}`), so a reply with a blank one is refused by the reply check and the shell asks
the reviewer again on the same session instead of running the step once more. A finding with no single file or
input writes `none` there, and every review prompt says so.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_tools.delivery import engine_reply, engine_session
from tests.test_engine_check import PROCEDURES

TIER = "fast"

NON_EMPTY = {"type": "string", "minLength": 1}
MEMBERS = ("file", "failing_input")


def shipped_review_schemas() -> dict[str, dict]:
    """The shipped reply schemas whose finding items carry `file` and `failing_input`, by file name."""
    found = {}
    for path in sorted(PROCEDURES.glob("*.reply.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        item = finding_item(schema)
        if item is not None and all(member in item["properties"] for member in MEMBERS):
            found[path.name] = schema
    return found


def finding_item(schema: dict) -> dict | None:
    findings = schema["properties"].get("findings")
    return findings["items"] if findings else None


def sample(node: dict) -> object:
    if "enum" in node:
        return node["enum"][0]
    kind = node["type"]
    if kind == "string":
        return "x"
    if kind == "integer":
        return 1
    if kind == "boolean":
        return True
    if kind == "array":
        return [sample(node["items"])]
    return {name: sample(child) for name, child in node["properties"].items()}


def reply_with(schema: dict, **members: str) -> dict:
    reply = sample(schema)
    reply["findings"][0].update(members)
    return reply


class ReviewSchemaAnchorTest(unittest.TestCase):
    def test_every_review_schema_refuses_a_blank_file_or_failing_input(self):
        schemas = shipped_review_schemas()
        self.assertEqual(sorted(schemas), [
            "direct-rereview.reply.json", "direct-review-lite.reply.json", "direct-review.reply.json",
            "plan-review.reply.json", "verify-fix-review.reply.json"])
        for name, schema in schemas.items():
            item = finding_item(schema)
            for member in MEMBERS:
                with self.subTest(schema=name, member=member):
                    self.assertEqual(item["properties"][member], NON_EMPTY)
                    self.assertIn(member, item["required"])
                for blank_value in ("", " ", "\t\n"):
                    with self.subTest(schema=name, member=member, value=blank_value):
                        blank = reply_with(schema, **{member: blank_value})
                        self.assertIn(f"{member} is", engine_reply.reply_problem(schema, blank) or "")
                        reading = engine_session.Reading(
                            reply=blank, prose=None, denials=[], subtype="success", wall_seconds=None, turns=1,
                            tokens={}, spend_usd=0, is_result=True)
                        self.assertTrue(engine_session.is_miss(reading))
                        self.assertIsNotNone(engine_session.reading_problem(schema, reading))
            with self.subTest(schema=name, reply="filled"):
                self.assertIsNone(engine_reply.reply_problem(
                    schema, reply_with(schema, file="a.py", failing_input="f(1)")))

    def test_every_review_prompt_names_the_value_for_a_finding_with_no_single_file_or_input(self):
        """A finding with no single file or failing input has one accepted value, so no reviewer invents one."""
        prompts = review_prompts()
        self.assertGreaterEqual(len(prompts), 16)
        for name in prompts:
            with self.subTest(prompt=name):
                text = (PROCEDURES / name).read_text(encoding="utf-8")
                self.assertIn("writes `none` for the member it lacks", text)
                self.assertNotIn("names neither", text)


def review_prompts() -> set[str]:
    """The prompt files of every procedure step whose reply schema is one of the shipped review schemas."""
    schemas = set(shipped_review_schemas())
    found = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if node.get("reply") in schemas and "prompt" in node:
                found.add(node["prompt"])
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    for path in PROCEDURES.glob("*.json"):
        if not path.name.endswith(".reply.json"):
            walk(json.loads(path.read_text(encoding="utf-8")))
    return found


class MinLengthSubsetTest(unittest.TestCase):
    def test_the_subset_admits_min_length_one_on_a_string_and_refuses_an_empty_string(self):
        schema = {"type": "object", "properties": {"s": NON_EMPTY}, "required": ["s"], "additionalProperties": False}
        self.assertIsNone(engine_reply.schema_problem(schema))
        self.assertIsNone(engine_reply.reply_problem(schema, {"s": "a"}))
        self.assertIn("reply.s", engine_reply.reply_problem(schema, {"s": ""}))
        self.assertIn("reply.s", engine_reply.reply_problem(schema, {"s": " \t"}))


if __name__ == "__main__":
    unittest.main()
