"""A root run whose walk ends at `verify-unrelated` is continued once by the same `engine deliver` call.

The retry is the shell continuing a whole walk and parking only after the second stop, so it runs against the stand-in
command world of tests/test_engine_deliver_on_dotnet.py, as test_engine_continue.py does.
"""

from __future__ import annotations

import unittest
from unittest import mock

from agent_tools.delivery import engine_runs, engine_shell
from tests.test_engine_deliver_on_dotnet import EngineProject, run_continued, step

TIER = "integration"  # the call runs a real run directory against the stand-in command

UNRELATED = {"needs-owner": {"need": "owner-decision", "reenter": "a"},
             "verify-unrelated": {"need": "owner-decision", "reenter": "a"}}


class UnrelatedRetryTest(unittest.TestCase):
    def test_a_first_verify_unrelated_stop_is_continued_once_and_a_repeat_stands(self):
        project = EngineProject(self)
        procedures = project.procedures(
            [step("a", "count-a", "b"), step("b", "standin-fail", "done", failed="verify-unrelated", refused="verify-unrelated")], stops=UNRELATED)
        with project.inside(), mock.patch.object(engine_runs, "park_claim") as park:
            code, line = engine_shell.deliver(1512, procedures)
        (root,) = project.runs()
        events = project.events(root)
        stops = [i for i, e in enumerate(events) if e["event"] == "stop_reached"]
        self.assertEqual((code, line["end"], line["need"]), (3, "verify-unrelated", "owner-decision"), line)
        self.assertEqual([events[i]["stop"] for i in stops], ["verify-unrelated"] * 2)
        between = events[stops[0] + 1:stops[1]]
        continued = run_continued(between)
        self.assertEqual([(e["step"], e.get("answer")) for e in continued], [("a", None)])
        self.assertEqual(len(run_continued(events)), 1)
        self.assertEqual(project.calls("a"), 2)
        self.assertEqual([call.args[-1] for call in park.call_args_list], ["verify-unrelated"])


    def test_a_plain_continue_of_the_standing_stop_is_not_retried_and_an_answered_one_is(self):
        project = EngineProject(self)
        reading = {**step("a", "count-a", "b"), "in": ["run.issue", "run.answers"]}  # a step that reads an answer
        procedures = project.procedures(
            [reading, step("b", "standin-fail", "done", failed="verify-unrelated", refused="verify-unrelated")],
            inputs=("issue", "answers"), stops=UNRELATED)
        answer = project.tmp / "answer.md"
        answer.write_text("try again", encoding="utf-8")
        with project.inside(), mock.patch.object(engine_runs, "park_claim"):
            engine_shell.deliver(1512, procedures)
            (root,) = project.runs()
            seen = len(project.events(root))
            engine_shell.deliver(1512, procedures)
            plain = project.events(root)[seen:]
            seen = len(project.events(root))
            engine_shell.deliver(1512, procedures, answer=str(answer))
            answered = project.events(root)[seen:]

        self.assertEqual([e["stop"] for e in plain if e["event"] == "stop_reached"], ["verify-unrelated"])
        self.assertEqual([e.get("answer") for e in run_continued(plain)], [None])
        self.assertEqual([e["stop"] for e in answered if e["event"] == "stop_reached"], ["verify-unrelated"] * 2)
        self.assertEqual([e.get("answer") for e in run_continued(answered)], [str(answer), None])


if __name__ == "__main__":
    unittest.main()
