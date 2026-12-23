"""The picture run leaves the desk moments to their own command (#2303).

`console_screenshots.main` draws the sprint states only; `just console-screenshots` then runs
`console_screenshot_desk_moments` as a second command, and a failing run of either fails the recipe.
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import agent_tools.console
from agent_tools.console import pictures

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshots as shots
from . import console_screenshot_desk_moments as moments
from . import console_screenshot_not_up_to_date as not_up_to_date
from .console_browser import chromium_or_skip

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

JUSTFILE = Path(__file__).resolve().parents[1] / "justfile"
STATES_RUN = '-m tests.console_screenshots --out "$dir" || code=$?'
MOMENTS_RUN = '-m tests.console_screenshot_desk_moments --out "$dir" || code=$?'
PHONE_RUN = ('-m tests.console_screenshots --out "$dir" --states desk-rows,desk-row-open,stopped-runs --widths 390 || code=$?')
LANES_RUN = '-m tests.console_screenshots --out "$dir" --states desk-lanes,desk-busy-idle,desk-lane-pauses,desk-paused-delivery,desk-many-rows,desk-many-rows-open --widths 1440,390 || code=$?'
ACTIVATION_RUN = '-m tests.console_screenshots --out "$dir" --states activation-cards-open,activation-cards --widths 1440,390 || code=$?'
STEP_RUN = '-m tests.console_screenshots --out "$dir" --states manager-in-step,manager-step-read --widths 1440,390 || code=$?'
GUEST_RUN = '-m tests.console_screenshots --out "$dir" --states guest-page,guest-steer,guest-project,guest-sprint --widths 1440,390 || code=$?'
UP_TO_DATE_RUN = '-m tests.console_screenshot_not_up_to_date --out "$dir" || code=$?'
FIT_RUN = ('CONSOLE_REQUIRE_CHROMIUM=1 PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" '
           '"$py/bin/python3" -m unittest tests.test_console_screenshots_desk_rows tests.test_console_screenshots_desk_lanes '
           'tests.test_console_issue_link_touch || code=$?')


def recipe_block() -> list[str]:
    lines = JUSTFILE.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith('console-screenshots out=""'))
    end = next((i for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
    return lines[start:end]


class DeskMomentsCommandTest(unittest.TestCase):
    def test_a_full_screenshot_run_leaves_the_desk_moments_to_their_own_command(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(shots, "capture", return_value=[]), \
                mock.patch.object(moments, "shoot_desk_moments",
                                  side_effect=AssertionError("the screenshot run drew the desk moments")) as drawn, \
                redirect_stdout(StringIO()):
            code = shots.main(["--out", tmp])
        self.assertEqual(code, 0)
        drawn.assert_not_called()

    def test_the_recipe_draws_the_desk_moments_after_the_states_and_fails_when_either_fails(self):
        block = recipe_block()
        text = "\n".join(block)
        self.assertIn(STATES_RUN, text)
        self.assertIn(MOMENTS_RUN, text)
        self.assertLess(text.index(STATES_RUN), text.index(MOMENTS_RUN))
        self.assertEqual(block[-1].strip(), 'exit "$code"')

    def test_the_recipe_shoots_the_desk_rows_the_opened_row_and_the_stopped_runs_at_390_after_the_moments(self):
        text = "\n".join(recipe_block())
        self.assertIn(PHONE_RUN, text)
        self.assertLess(text.index(MOMENTS_RUN), text.index(PHONE_RUN))
        self.assertLess(text.index(PHONE_RUN), text.index(LANES_RUN))
        self.assertLess(text.index(LANES_RUN), text.index(ACTIVATION_RUN))
        self.assertLess(text.index(ACTIVATION_RUN), text.index(STEP_RUN))
        self.assertLess(text.index(STEP_RUN), text.index(GUEST_RUN))
        self.assertLess(text.index(GUEST_RUN), text.index(FIT_RUN))

    def test_the_recipe_shoots_the_desk_not_up_to_date_and_back_at_1440_and_390(self):
        block = recipe_block()
        text = "\n".join(block)
        self.assertIn(UP_TO_DATE_RUN, text)
        self.assertLess(text.index(STATES_RUN), text.index(UP_TO_DATE_RUN))
        self.assertLess(text.index(UP_TO_DATE_RUN), text.index(FIT_RUN))
        lines = JUSTFILE.read_text().splitlines()
        doc = lines[next(n for n, line in enumerate(lines) if line.startswith('console-screenshots out=""')) - 1]
        self.assertIn("not up to date", doc)
        self.assertEqual(not_up_to_date.WIDTHS, (1440, 390))
        self.assertEqual(self.run_recipe(uptodate=6)[0], 6, "a miss of this command fails the recipe")
        self.assertIn("tests.console_screenshot_not_up_to_date", self.run_recipe()[1])
        shown = {"offline": {"hidden": False, "text": "Not up to date since 09:50. Trying again."}, "scroll_width": 390}
        gone = {"offline": {"hidden": True, "text": "Not up to date since 09:50. Trying again."}, "scroll_width": 390}
        misses = not_up_to_date.shot_misses
        self.assertEqual(misses("a", shown, True, 390, 1000), [])
        self.assertEqual(misses("b", gone, False, 390, 1000), [])
        self.assertEqual(misses("a", gone, True, 390, 1000), ["a: the line says nothing while the view is not up to date"])
        self.assertEqual(misses("b", shown, False, 390, 1000), ["b: the line still shows after the fresh view"])
        self.assertEqual(misses("a", {**shown, "scroll_width": 420}, True, 390, 1000), ["a: scrolls sideways (420 > 390)"])
        over = pictures.MAX_BYTES + 1
        self.assertEqual(misses("a", shown, True, 390, over), [f"a: {over} bytes, over the {pictures.MAX_BYTES} a picture may be"])

    def test_the_recipe_shoots_the_desk_lanes_at_1440_and_390_for_the_look_card(self):
        self.assertIn(LANES_RUN, "\n".join(recipe_block()))

    def test_the_recipe_runs_the_desk_rows_fit_and_the_lane_colours_with_a_chromium_required_after_the_moments(self):
        text = "\n".join(recipe_block())
        self.assertIn(FIT_RUN, text)
        self.assertLess(text.index(MOMENTS_RUN), text.index(FIT_RUN))

    def run_recipe(self, **codes: int) -> tuple[int, list[str]]:
        """Run the recipe's own lines from its `dir=` line on, the interpreter replaced by a stub that exits with the
        status its module is given (`states`, `moments`, `rows`), and return the recipe's status and the commands it ran."""
        block = recipe_block()
        start = next(i for i, line in enumerate(block) if line.strip().startswith('dir="{{out}}"'))
        body = [line.strip().replace("{{out}}", "").replace("{{agent_tools_path}}", "unused") for line in block[start:]]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            stub = root / "bin" / "python3"
            stub.write_text('#!/bin/sh\ncase "$2" in tests.console_screenshots) echo "$2${5:+ $6 $8}" >> "$CALLS"; exit "$STATES_CODE";;\n'
                            'tests.console_screenshot_desk_moments) echo "$2" >> "$CALLS"; exit "$MOMENTS_CODE";;\n'
                            'tests.console_screenshot_not_up_to_date) echo "$2" >> "$CALLS"; exit "$UPTODATE_CODE";;\n'
                            'unittest) echo "$2 $3 $4 chromium_required=${CONSOLE_REQUIRE_CHROMIUM:-}" >> "$CALLS";'
                            ' exit "$ROWS_CODE";; esac\nexit 99\n')
            stub.chmod(0o755)
            script = root / "recipe.sh"
            script.write_text("\n".join(["set -euo pipefail", f'py="{root}"', 'browsers="unused"', *body]) + "\n")
            done = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30, env={
                "PATH": os.environ["PATH"], "HOME": tmp, "CALLS": str(root / "calls"),
                "STATES_CODE": str(codes.get("states", 0)), "MOMENTS_CODE": str(codes.get("moments", 0)),
                "UPTODATE_CODE": str(codes.get("uptodate", 0)),
                "ROWS_CODE": str(codes.get("rows", 0))})
            calls = (root / "calls").read_text().splitlines()
        return done.returncode, calls

    def test_the_recipe_exits_with_the_status_of_whichever_command_failed_and_runs_every_command(self):
        ran = ["tests.console_screenshots", "tests.console_screenshot_desk_moments",
               "tests.console_screenshots desk-rows,desk-row-open,stopped-runs 390", "tests.console_screenshots desk-lanes,desk-busy-idle,desk-lane-pauses,desk-paused-delivery,desk-many-rows,desk-many-rows-open 1440,390",
               "tests.console_screenshots activation-cards-open,activation-cards 1440,390",
               "tests.console_screenshots manager-in-step,manager-step-read 1440,390",
               "tests.console_screenshots guest-page,guest-steer,guest-project,guest-sprint 1440,390",
               "tests.console_screenshot_not_up_to_date",
               "unittest tests.test_console_screenshots_desk_rows tests.test_console_screenshots_desk_lanes chromium_required=1"]
        self.assertEqual(self.run_recipe(), (0, ran))
        self.assertEqual(self.run_recipe(states=3), (3, ran), "the states failing still lets the moments be drawn")
        self.assertEqual(self.run_recipe(moments=4), (4, ran))
        self.assertEqual(self.run_recipe(rows=5), (5, ran), "a fit that fails (no Chromium included) fails the recipe")
        self.assertNotEqual(self.run_recipe(states=3, moments=4)[0], 0)


class RequiredChromiumTest(unittest.TestCase):
    def without_playwright(self) -> None:
        patch = mock.patch.dict(sys.modules, {"playwright.sync_api": None})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_missing_browser_skips_the_test_unless_the_run_requires_one(self):
        self.without_playwright()
        fit = next(line for line in recipe_block() if "tests.test_console_screenshots_desk_rows" in line)
        (variable,) = re.findall(r"\b([A-Z][A-Z_]*)=1\b", fit)  # the one switch the recipe sets on the fit run
        with mock.patch.dict(os.environ):
            os.environ.pop(variable, None)
            with self.assertRaises(unittest.SkipTest):
                chromium_or_skip(self)
            os.environ[variable] = "1"
            with self.assertRaises(AssertionError) as caught:
                chromium_or_skip(self)
        self.assertNotIsInstance(caught.exception, unittest.SkipTest)


class DeskMomentsJudgeTest(unittest.TestCase):
    def test_a_base_run_judges_only_the_layout_and_a_branch_run_judges_the_text_too(self):
        reading = {"headline": ["64 things need you"], "rows": [["paused until", "waiting until"]], "scroll_width": 390}
        rows = [("waits on you", "nothing is running")]
        self.assertEqual(moments.reading_misses("m-390", reading, "5 cards need you", rows, 390, 1000, branch=False), [])
        branch = moments.reading_misses("m-390", reading, "5 cards need you", rows, 390, 1000, branch=True)
        self.assertEqual(len(branch), 2)
        self.assertTrue(branch[0].startswith("m-390: the headline reads"))
        self.assertTrue(branch[1].startswith("m-390: no row reads"))
        wide = {**reading, "scroll_width": 420}
        self.assertEqual(moments.reading_misses("m-390", wide, "5 cards need you", rows, 390, 1000, branch=False),
                         ["m-390: scrolls sideways (420 > 390)"])
        over = pictures.MAX_BYTES + 1
        self.assertEqual(moments.reading_misses("m-390", reading, "5 cards need you", rows, 390, over, branch=False),
                         [f"m-390: {over} bytes, over the {pictures.MAX_BYTES} a picture may be"])

    def test_the_run_is_a_branch_run_only_beside_its_own_console_package(self):
        self.assertTrue(moments.branch_run())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(moments.branch_run(Path(tmp)))
        self.assertTrue(moments.branch_run(Path(agent_tools.console.__file__).parent / ".." / "console"))

    def test_a_run_serves_the_page_of_the_console_package_it_imports(self):
        self.assertEqual(moments.console_dir().resolve(), Path(agent_tools.console.__file__).parent.resolve())
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "page.html").write_bytes(b"<html>base</html>")
            with mock.patch.object(moments, "console_dir", return_value=Path(tmp)):
                self.assertEqual(moments.served_page(), b"<html>base</html>")

    def test_moment_misses_names_a_wrong_headline_a_missing_row_and_a_wrong_row_count(self):
        reading = {"headline": ["2 cards need you"], "rows": [["waits on you", "B"]], "scroll_width": 1440}
        self.assertEqual(moments.moment_misses("m", reading, "2 cards need you", [("waits on you", "B")]), [])
        wrong = moments.moment_misses("m", reading, "5 cards need you", [("waits on you", "B")])
        self.assertEqual(len(wrong), 1)
        self.assertTrue(wrong[0].startswith("m: the headline reads"))
        missing = moments.moment_misses("m", reading, "2 cards need you", [("moving on its own", "B")])
        self.assertEqual(len(missing), 1)
        self.assertTrue(missing[0].startswith("m: no row reads"))
        count = moments.moment_misses("m", reading, "2 cards need you", [])
        self.assertEqual(len(count), 1)
        self.assertTrue(count[0].endswith("1 rows are drawn, not 0"))

    def test_a_typed_wait_s_helper_line_must_be_drawn_whole_inside_the_page_or_the_moment_misses(self):
        line = {"text": "the check: it has ended, and the manager has still waited 12 min", "left": 16, "right": 370, "height": 18}
        reading = {"headline": ["h"], "rows": [["waits on you", "B"]], "helpers": [line], "scroll_width": 390}
        rows = [("waits on you", "B")]
        self.assertEqual(moments.moment_misses("m", reading, "h", rows, line["text"], 390), [])
        for label, drawn, helper, width in (
                ("the line is absent", {**reading, "helpers": []}, line["text"], 390),
                ("a line where none is expected", reading, None, 390),
                ("the wrong text", reading, "the check: still running, waited 12 min", 390),
                ("no height", {**reading, "helpers": [{**line, "height": 0}]}, line["text"], 390),
                ("past the right edge at 390 px", {**reading, "helpers": [{**line, "right": 430}]}, line["text"], 390)):
            with self.subTest(label):
                (miss,) = moments.moment_misses("m", drawn, "h", rows, helper, width)
                self.assertTrue(miss.startswith("m: the helper line"))
        self.assertEqual(moments.HELPER_LINES[9][-len("still running, waited 12 min"):], "still running, waited 12 min")


if __name__ == "__main__":
    unittest.main()
