"""The testing-standard section the engine shell appends to the briefs of the agents that write or review tests.

One whole blueprint delivery runs as a stubbed `engine deliver` child process on the fixture project
(`tests/engine_stubbed_world.py`), and the prompt each session stored (`sessions/<step>.<visit>.prompt.md`) is read
back: the planner's, the implementer's and the reviewer's."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_tools.delivery import brief_evidence, engine_standards
from tests.engine_fixture import AdoptedFixtures
from tests.engine_plan_fixtures import PLANNED_REPLIES
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the whole delivery runs the engine as a child process

FIXTURES = AdoptedFixtures()
BODY = ("Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n\n## Acceptance criteria\n\n"
        "- [ ] [code] greet() returns the greeting\n")
SECTION_HEAD = engine_standards.standards_section(["/x"]).splitlines()[0]


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def contract_path(run: StubbedRun) -> Path:
    return run.fixture.root / ".agents/project.json"


class BriefStandardsTest(unittest.TestCase):
    def delivered(self, standards: list[str] | None = None) -> tuple[StubbedRun, dict[str, str]]:
        """A finished blueprint delivery, with the contract's standards paths replaced by `standards` when given; the
        stored prompt of the planner, the implementer and the two reviewers (the plan's and the lite one's)."""
        run = StubbedRun(self, fixtures=FIXTURES, body=BODY, replies=PLANNED_REPLIES)
        if standards is not None:
            document = json.loads(contract_path(run).read_text("utf-8"))
            document["bindings"]["paths"]["standards"] = standards
            document["capabilities"]["knowledge.standards"]["support"] = "unsupported"  # a supported one needs a path
            contract_path(run).write_text(json.dumps(document, indent=2) + "\n", "utf-8")
            run.world.git(run.fixture.root, "commit", "--quiet", "-am", "no standards path")
            run.world.git(run.fixture.root, "push", "--quiet", "origin", "main")
        done = run.deliver()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        found = {path.name.split(".")[0]: path for directory in run.run_dirs()
                 for path in directory.glob("sessions/*.1.prompt.md")}
        return run, {step: found[step].read_text("utf-8") for step in ("plan", "plan-review", "implement", "lite-review")}

    def test_a_test_writing_or_reviewing_brief_carries_the_contracts_standards_paths_and_only_the_general_wording_without_them(self):
        run, prompts = self.delivered()

        paths = json.loads(contract_path(run).read_text("utf-8"))["bindings"]["paths"]["standards"]
        self.assertTrue(paths)
        for step, prompt in prompts.items():
            self.assertIn(engine_standards.standards_section([str(run.fixture.root / path) for path in paths]), prompt, step)

        _, plain = self.delivered(standards=[])

        for step, prompt in plain.items():
            self.assertNotIn(SECTION_HEAD, prompt, step)
        self.assertIn(brief_evidence.EVIDENCE, plain["implement"].splitlines())
        self.assertIn(brief_evidence.PLAN_FIELDS, plain["plan"].splitlines())
        self.assertIn(brief_evidence.COSTLY_TEST, plain["plan-review"].splitlines())


if __name__ == "__main__":
    unittest.main()
