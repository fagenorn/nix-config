"""Contract tests for the limits line every agent step's prompt carries (#2477).

Kept apart from tests/test_engine_session.py, which is past the 1,500-line rule (B17): the helpers and the stand-in
launcher are the ones that file defines.
"""

from __future__ import annotations

import json
import re
import unittest
from unittest import mock

from agent_tools.delivery import engine_session, engine_shell
from agent_tools.delivery.procedure_terms import PLACEHOLDER_RE
from tests.test_engine_deliver_on_dotnet import EngineProject
from tests.test_engine_session import (
    RESULT_NORMAL, ROLE_NAMES, REPO_ROOT, agent_step, copy_roles, install_stub, write_procedures,
)

TIER = "integration"

SHIPPED = REPO_ROOT / "python/agent_tools/delivery/procedures"
# What the platform's role table ships: (wall minutes, turns, USD spend), written here as literals.
SHIPPED_LIMITS = {"planner": ("30 minutes", "150 turns", "15 USD"),
                  "implementer": ("60 minutes", "300 turns", "20 USD"),
                  "reviewer": ("30 minutes", "150 turns", "15 USD"),
                  "reviewer-lite": ("15 minutes", "80 turns", "3 USD")}


_UNITS = "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth " \
         "sixteenth seventeenth eighteenth nineteenth twentieth thirtieth fortieth fiftieth sixtieth seventieth eightieth " \
         "ninetieth hundredth"
_CARDINALS = "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen " \
             "nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred"
_ORDINAL = rf"(?:{'|'.join(_UNITS.split())}|\d+(?:st|nd|rd|th))"
_CARDINAL = rf"(?:{'|'.join(_CARDINALS.split())}|\d+)"
# A message-count pacing hint: an ordinal (word, or numeral such as 12th) before "message", up to two words between
# ("first lookup message"), or a cardinal count before the plural ("two follow-up lookup messages"). "one message" is
# batching advice, not a count, and stays allowed.
ORDINAL_MESSAGE_RE = re.compile(rf"\b(?:{_ORDINAL}\s+(?:[\w-]+\s+){{0,2}}messages?|{_CARDINAL}\s+(?:[\w-]+\s+){{0,2}}messages)\b",
                                re.IGNORECASE)

def limits_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Limits:")]


def shipped_agent_steps() -> list[tuple[str, dict]]:
    found = []
    for path in sorted(SHIPPED.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        found += [(path.name, step) for step in document.get("steps", []) if step["kind"] == "agent"]
    return found


class StepLimitsTest(unittest.TestCase):
    def test_a_delivered_agent_step_stores_and_sends_its_roles_limits_line(self):
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, *ROLE_NAMES)
        log = install_stub(project, RESULT_NORMAL)
        steps = [agent_step(name[0] if name != "reviewer-lite" else "l", name,
                            {"drafted": nxt, "stuck": "needs-owner"})
                 for name, nxt in zip(ROLE_NAMES, ("i", "r", "l", "done"))]
        procedures = write_procedures(project, steps)
        bounds = {**engine_session.ROLE_BOUNDS, "implementer": engine_session.Bounds(2400, 123, 7.5)}
        with project.inside(), mock.patch.object(engine_session, "ROLE_BOUNDS", bounds):
            code, line = engine_shell.deliver(2477, procedures)
        self.assertEqual((code, line["end"]), (0, "done"), line)
        (run,) = project.runs()
        sent = [json.loads(text)["stdin"] for text in log.read_text(encoding="utf-8").splitlines()]
        expected = {**SHIPPED_LIMITS, "implementer": ("40 minutes", "123 turns", "7.5 USD")}
        self.assertEqual(len(sent), 4)
        for step, role, stdin in zip(("p", "i", "r", "l"), ROLE_NAMES, sent):
            with self.subTest(role=role):
                stored = (run / "sessions" / f"{step}.1.prompt.md").read_text(encoding="utf-8")
                self.assertEqual(stdin, stored)
                (limits,) = limits_lines(stored)
                for words in (*expected[role], "600 seconds"):
                    self.assertIn(words, limits)
        (implementer,) = limits_lines(sent[1])
        for shipped in SHIPPED_LIMITS["implementer"]:
            self.assertNotIn(shipped, implementer)

    def test_every_shipped_agent_step_carries_its_role_limits_line(self):
        steps = shipped_agent_steps()
        self.assertGreater(len(steps), 50)
        patched = {**engine_session.ROLE_BOUNDS, "reviewer-lite": engine_session.Bounds(900, 77, 3.0)}
        for name, step in steps:
            with self.subTest(procedure=name, step=step["id"]):
                template = (SHIPPED / step["prompt"]).read_text(encoding="utf-8")
                args = [(path, "stand-in") for path in PLACEHOLDER_RE.findall(template)]
                (limits,) = limits_lines(engine_session.step_prompt(template, args, step["role"]))
                for words in (*SHIPPED_LIMITS[step["role"]], "600 seconds"):
                    self.assertIn(words, limits)
                with mock.patch.object(engine_session, "ROLE_BOUNDS", patched):
                    (changed,) = limits_lines(engine_session.step_prompt(template, args, step["role"]))
                if step["role"] == "reviewer-lite":
                    self.assertIn("77 turns", changed)
                    self.assertNotIn("80 turns", changed)
                else:
                    self.assertEqual(changed, limits)

    def test_no_shipped_prompt_carries_an_ordinal_message_count(self):
        prompts = sorted(SHIPPED.glob("*.md"))
        self.assertGreater(len(prompts), 20)
        self.assertEqual(ORDINAL_MESSAGE_RE.findall("by your twelfth message, or the 3rd Message"), ["twelfth message", "3rd Message"])
        self.assertEqual(ORDINAL_MESSAGE_RE.findall("in the first lookup message, then at most two follow-up lookup messages, within 12 messages"),
                         ["first lookup message", "two follow-up lookup messages", "12 messages"])
        self.assertEqual(ORDINAL_MESSAGE_RE.findall("as parallel Read calls in one message, then in the same message"), [])
        for path in prompts:
            with self.subTest(prompt=path.name):
                self.assertEqual(ORDINAL_MESSAGE_RE.findall(path.read_text(encoding="utf-8")), [])
