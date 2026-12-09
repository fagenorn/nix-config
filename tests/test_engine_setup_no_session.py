"""An issue that no longer applies is answered by the first working agent, never by a session of setup (#2478).

The engine reply rule `nonblank` (`procedure_check`, `engine_session.reading_problem`) makes an answer whose evidence is
blank an answer the engine cannot use: asked once more on the same session, then the step's `no-reply`.
"""

from __future__ import annotations

import json
import unittest

from agent_tools.delivery import engine_shell
from tests.test_engine_deliver_on_dotnet import EngineProject, step
from tests.test_engine_session import (
    after, agent_step, canned_result, copy_roles, install_stub, write_procedures,
)

TIER = "integration"

GONE_REPLY = {"type": "object",
              "properties": {"status": {"enum": ["done-work", "no-longer-applies"]},
                             "obsolete_facts": {"type": "string"}},
              "required": ["status", "obsolete_facts"],
              "additionalProperties": False}


class BlankEvidenceTest(unittest.TestCase):
    def test_a_no_longer_applies_answer_with_blank_facts_is_asked_once_more_then_ends_no_reply_and_posts_no_note(self):
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer")
        blank = canned_result(structured_output={"status": "no-longer-applies", "obsolete_facts": "  "})
        log = install_stub(project, blank, resumed=blank)
        first = agent_step("draft", "implementer",
                           {"done-work": "done", "no-longer-applies": "gone-note"},
                           nonblank={"no-longer-applies": ["obsolete_facts"]})
        procedures = write_procedures(
            project, [first, step("gone-note", "standin-record", "done")],
            files={"draft.md": "Draft issue {{run.issue}}.\n", "draft.reply.json": json.dumps(GONE_REPLY)})
        with project.inside():
            code, line = engine_shell.deliver(2478, procedures)
        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "step-failed"))
        launches = [json.loads(text) for text in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(launches), 2)
        self.assertEqual(after(launches[1]["argv"], "--resume"), after(launches[0]["argv"], "--session-id"))
        (run,) = project.runs()
        events = project.events(run)
        (graded,) = [e for e in events if e["event"] == "outcome_graded"]
        self.assertEqual((graded["step"], graded["outcome"]), ("draft", "no-reply"))
        self.assertEqual(json.loads((run / "results/draft.1.json").read_text(encoding="utf-8")), {})
        self.assertNotIn("gone-note", {e.get("step") for e in events})


if __name__ == "__main__":
    unittest.main()
