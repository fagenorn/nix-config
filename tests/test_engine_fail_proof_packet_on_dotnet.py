"""The review packet carries the fail proof (issue 2139): every review and re-review step of the shipped `direct` and
`outline-build` procedures takes the `prove` step's `tests`, `measured` and `reason`, and its prompt renders them.

One whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) whose contract declares
`workflow.tests` with an adapter that passes a test only while the change's non-test file exists: the implementer adds that
file and a new test, the engine proves the test fails without the change, and the reviewer's stored prompt carries that
row with its seconds. A second run, whose contract declares no tests, shows the prompt's not-measured reason. The
re-review prompts and the shipped steps are read from the procedure files.
"""

from __future__ import annotations

import json
import re
import sys
import unittest

from agent_tools.delivery import engine_session
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Landing
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_check import load

TIER = "integration"  # the stubbed delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("direct",), only=())  # judges no step: the steps are `test_engine_fail_proof_on_dotnet`'s

REVIEWS = {"direct-review.md", "direct-review-lite.md", "direct-rereview-full.md", "direct-rereview-lite.md",
           "direct-rereview-escalated.md"}
PROVED_MEMBERS = ["tests", "measured", "reason"]
NEW_TEST = "checks/check_farewell.py"
BUILT = {**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [NEW_TEST]},
         "commit_again": {"path": NEW_TEST, "text": "def check_farewell():\n    return True\n"}}
ROW = {"fails_without_change": True, "name": NEW_TEST, "passes_with_change": True, "seconds": 0.1}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Landing,))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Landing,))


def proof_step(step: dict) -> str:
    """The step whose result a review step reads: the build's `prove`, and for a re-review the `<tier>-reprove` that proved the fix."""
    return step["id"].removesuffix("rereview") + "reprove" if step["id"].endswith("-rereview") else "prove"


def review_steps(name: str) -> list[dict]:
    return [step for step in load(PROCEDURES, name)["steps"] if step.get("prompt") in REVIEWS]


class FailProofPacketTests(Landing):
    def reviewer_prompt(self, run) -> str:
        direct = self.child(run, "direct")
        return (direct / "sessions" / "lite-review.1.prompt.md").read_text(encoding="utf-8")

    def proof_line(self, prompt: str) -> str:
        (line,) = [line for line in prompt.splitlines() if line.startswith("The proof of the tests")]
        return line

    def test_review_packet_carries_each_tests_proof_and_seconds(self):
        run = self.stubbed(tests="dependent", replies={"implement": BUILT})

        self.finish(run, "done")

        proof = self.proof_line(self.reviewer_prompt(run))
        self.assertIn("measured true", proof)
        self.assertIn(json.dumps([ROW], sort_keys=True, separators=(",", ":")), proof)
        self.assertEqual(self.stored(self.child(run, "direct"), "prove")["verdict"], "proved")

    def test_a_project_without_tests_gives_the_reason_the_proof_is_missing(self):
        run = self.stubbed()

        self.finish(run, "done")

        proof = self.proof_line(self.reviewer_prompt(run))
        self.assertIn("measured false", proof)
        self.assertIn("no tests declaration", proof)
        self.assertIn("[]", proof)

    def test_every_review_and_rereview_step_takes_the_proof_and_its_prompt_renders_it(self):
        for name in ("direct", "outline-build"):
            steps = review_steps(name)
            self.assertEqual(len(steps), 6, name)
            for step in steps:
                with self.subTest(procedure=name, step=step["id"]):
                    source = proof_step(step)
                    proved = [f"{source}.{member}" for member in PROVED_MEMBERS]
                    self.assertEqual([word for word in step["in"] if word.split(".")[0] == source], proved)
                    text = (PROCEDURES / step["prompt"]).read_text(encoding="utf-8")
                    args = [(word, {proved[0]: [ROW], proved[1]: True, proved[2]: ""}.get(word, "x"))
                            for word in step["in"]]
                    rendered = engine_session.render_prompt(text, args)
                    self.assertEqual(len(re.findall("The proof of the tests", rendered)), 1)
                    self.assertNotIn("{{", rendered)
                    self.assertIn('"seconds":0.1', rendered)


if __name__ == "__main__":
    unittest.main()
