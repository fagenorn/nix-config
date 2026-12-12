"""The console's start line keeps each mark's first age and memory and the four largest steps with the rest (issue 2728).

Run: just agent-workflow-tests
"""
import unittest

from agent_tools.console import start_cost

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"


class Clock:
    def __init__(self, now=0.0):
        self.now = now

    def __call__(self):
        return self.now


class Reader:
    """A memory reader answering `readings` in turn and spending a quarter second of thread time on each call."""

    def __init__(self, readings, thread):
        self.readings, self.thread, self.calls = list(readings), thread, 0

    def __call__(self):
        self.calls += 1
        self.thread.now += 0.25
        return self.readings.pop(0)


class StartTest(unittest.TestCase):
    def test_the_line_keeps_each_first_mark_its_memory_and_the_four_largest_steps_with_the_rest(self):
        monotonic, thread = Clock(100.0), Clock()
        reader = Reader([1000, 2000, 3000], thread)
        start = start_cost.Start(100.0, monotonic, reader, thread)
        monotonic.now = 101.5
        start.mark("state_read")
        monotonic.now = 102.25
        start.mark("view")
        monotonic.now = 109.0
        start.mark("view")  # a repeat keeps the first age and bytes, and reads no memory
        start.mark("state_read")
        self.assertEqual(reader.calls, 2)
        monotonic.now = 220.0
        steps = {"boot": 4.0, "store": 3.0, "fold": 2.0, "first_polls": 1.0, "first_view": 1.0, "passes": 0.25}
        line = start.close("two_minutes", 12.0, steps, 0.5, 7)
        self.assertEqual(
            line,
            "console: start two_minutes at=120.00 state_read=1.50 view=2.25 spend=- cpu process=12.00"
            " boot=4.00,store=3.00,fold=2.00,first_polls=1.00,rest=2.00"
            " held state_read=1000 view=2000 spend=- end=3000 meter 1.25 timings 7")
        self.assertIsNone(start.close("closed", 12.0, steps, 0.5, 7))
        start.mark("spend")  # after the line is written a mark does nothing and reads no memory
        self.assertEqual(reader.calls, 3)
