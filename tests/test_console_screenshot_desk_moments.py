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


if __name__ == "__main__":
    unittest.main()
