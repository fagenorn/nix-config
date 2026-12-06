"""The picture run leaves the desk moments to their own command (#2303).

`console_screenshots.main` draws the sprint states only; `just console-screenshots` then runs
`console_screenshot_desk_moments` as a second command, and a failing run of either fails the recipe.
"""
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

TIER = "fast"

JUSTFILE = Path(__file__).resolve().parents[1] / "justfile"
STATES_RUN = '-m tests.console_screenshots --out "$dir" || code=$?'
MOMENTS_RUN = '-m tests.console_screenshot_desk_moments --out "$dir" || code=$?'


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


if __name__ == "__main__":
    unittest.main()
