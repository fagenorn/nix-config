"""When Home reads caught up (issue 2837): the page served at Home's address, fed the console's fixture views through the page
harness, says "You're caught up." only when nothing is waiting on the owner and nothing may be stuck.

Run: just test-files tests/test_console_home_caught_up.py
"""
import json
import unittest

from agent_tools.console.view import encode_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_home_fixtures import home_stuck
from .test_console_home_answers import HOME_START, render_home
from .test_console_page import has_class, nodes, full

TIER = "fast"  # the page harness under node and the standard library

CAUGHT_UP = "You're caught up."
STUCK = "nix-config may be stuck. Work has stopped progressing."


def home_lines(view: dict) -> list:
    """The words of each line Home draws above its cards, over `view` framed as the console frames it."""
    framed = json.loads(encode_view(view))
    (snap,) = render_home([HOME_START, {"frame": framed}, {"snapshot": "page"}])
    return [full(n).strip() for page in snap["page"]["children"] for n in nodes(page) if has_class(n, "home-line")]


class HomeCaughtUpRuleTest(unittest.TestCase):
    def test_a_stuck_project_with_no_decision_keeps_home_from_reading_caught_up(self):
        self.assertEqual(home_lines(home_stuck()), [STUCK])
