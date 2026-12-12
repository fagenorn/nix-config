"""The shoot of the shipped `look` procedure (issue 2169): a marked delivery whose project declares
`workflow.screenshot` stops at `awaiting-look` with the pictures its stub screenshot command wrote, or the reason it
failed, on the stop; a project that declares none stops as before. Each is a whole `engine deliver` on the fixture
project (`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that sends a marked issue down the direct
lane, with the stub command a `python -c` entry of the fixture's contract (`tests/engine_fixture.py`). The module judges
the `look` steps that shoot (`JUDGED`); the shoot itself is `tests/test_look_shoot.py`'s."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import LookRun
from tests.engine_procedure_copies import PROCEDURES, marked_on_the_direct_lane
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, LOOK_STATES_BODY, Scenario
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("answer", "shoot", "reread", "reasked", "standing", "reshoot")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookShootTest(LookRun):
    def stop(self, run: StubbedRun, procedures: Path) -> tuple[dict, dict, Path, str]:
        """Deliver to the `awaiting-look` stop: its line, its `stop_reached` event (of step `looking`), the root run
        directory and the head the stop was shot at."""
        line = self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        (root,) = run.runs()
        event = [e for e in run.events(root) if e["event"] == "stop_reached"][-1]
        self.assertEqual((event["step"], event["stop"]), ("looking", "awaiting-look"))
        return line, event, root, run.origin_tip(run.branch)

    def test_a_declared_screenshot_command_puts_its_pictures_on_the_look_stop(self):
        run = self.stubbed(body=LOOK_STATES_BODY, screenshot="two")
        line, event, root, head = self.stop(run, self.procedures(run))
        shot = root.resolve() / "look" / head
        look = {"head": head, "pictures": [{"kind": "before", "path": str(shot / "before" / "a.png")},
                                           {"kind": "after", "path": str(shot / "after" / "a.png")},
                                           {"kind": "picture", "path": str(shot / "before" / "b.png")},
                                           {"kind": "picture", "path": str(shot / "after" / "b.png")}]}
        self.assertEqual((event["look"], line["look"]), (look, look))
        self.assertEqual(sorted(path.name for path in (shot / "before").iterdir()), ["a.png", "b.png"])
        self.assertEqual(self.stored(self.newest(run), "shoot")["verdict"], "shot")

    def test_a_failing_screenshot_command_puts_its_reason_on_the_stop_and_no_pictures(self):
        run = self.stubbed(body=LOOK_STATES_BODY, screenshot="fail")
        line, event, root, head = self.stop(run, self.procedures(run))
        look = {"head": head, "reason": "the before run exited 3: browser missing"}
        self.assertEqual((event["look"], line["look"]), (look, look))
        self.assertFalse((root / "look" / head).exists())
        self.assertEqual(self.stored(self.newest(run), "shoot")["verdict"], "failed")

    def test_a_project_with_no_screenshot_command_keeps_the_look_stop_it_had(self):
        run = self.stubbed(body=LOOK_BODY)
        line, event, root, _ = self.stop(run, self.procedures(run))
        self.assertNotIn("look", event)
        self.assertEqual(set(line), {"detail", "end", "need", "run"})
        self.assertFalse((root / "look").exists())
        self.assertEqual(self.stored(self.newest(run), "shoot")["verdict"], "none")

    def test_a_look_with_no_states_line_runs_no_screenshot_command(self):
        run = self.stubbed(body=LOOK_BODY, screenshot="states")
        line, event, root, _ = self.stop(run, self.procedures(run))
        self.assertNotIn("look", event)
        self.assertEqual(set(line), {"detail", "end", "need", "run"})
        self.assertFalse((root / "look").exists())
        self.assertEqual(self.stored(self.newest(run), "shoot")["verdict"], "none")

    def test_a_look_with_a_states_line_gives_both_runs_its_states(self):
        run = self.stubbed(body=LOOK_STATES_BODY, screenshot="states")
        line, event, root, head = self.stop(run, self.procedures(run))
        shot = root.resolve() / "look" / head
        names = ("desk-rows-w.png", "stopped-runs-w.png")
        look = {"head": head, "pictures": [{"kind": "before", "path": str(shot / "before" / names[0])},
                                           {"kind": "after", "path": str(shot / "after" / names[0])},
                                           {"kind": "picture", "path": str(shot / "before" / names[1])},
                                           {"kind": "picture", "path": str(shot / "after" / names[1])}]}
        self.assertEqual((event["look"], line["look"]), (look, look))
        for run_name in ("before", "after"):
            self.assertEqual(sorted(path.name for path in (shot / run_name).iterdir()), list(names))
            for path in (shot / run_name).iterdir():
                self.assertIn(b"note\0desk-rows,stopped-runs", path.read_bytes())
        self.assertEqual(self.stored(self.newest(run), "shoot")["verdict"], "shot")

    def test_a_picture_already_in_output_is_not_among_the_stop_items(self):
        run = self.stubbed(body=LOOK_STATES_BODY, screenshot="one")
        procedures = self.procedures(run)
        _, _, root, head = self.stop(run, procedures)
        # what a killed shoot left: a registered-looking checkout holding an older picture in `output`, and an
        # older copy of this head's pictures; the unanswered look is asked again and shoots again
        look = root.resolve() / "look"
        for older in (look / f"checkout-{head}" / "shots", look / head / "before"):
            older.mkdir(parents=True, exist_ok=True)
            (older / "old.png").write_bytes(b"old")
        line, event, _, _ = self.stop(run, procedures)
        shot = look / head
        expected = {"head": head, "pictures": [{"kind": "before", "path": str(shot / "before" / "new.png")},
                                               {"kind": "after", "path": str(shot / "after" / "new.png")}]}
        self.assertEqual((event["look"], line["look"]), (expected, expected))
        self.assertEqual(sorted(path.name for path in (shot / "before").iterdir()), ["new.png"])
        self.assertEqual([path.name for path in look.iterdir()], [head])
        self.assertEqual(self.stored(self.newest(run), "reshoot")["verdict"], "shot")

    def procedures(self, run: StubbedRun) -> Path:
        return marked_on_the_direct_lane(run.tmp)


if __name__ == "__main__":
    unittest.main()
