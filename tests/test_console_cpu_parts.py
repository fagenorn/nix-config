"""The console's processor-time meter charges nested parts their own seconds and clears on take (issue 2723).

Run: just agent-workflow-tests
"""
import unittest

from agent_tools.console import cpu_parts

TIER = "fast"


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class MeterTest(unittest.TestCase):
    def test_nested_parts_charge_their_own_seconds_and_an_inside_frame_is_left_out(self):
        clock = FakeClock()
        meter = cpu_parts.Meter(clock)
        with meter.part("draw", "outer"):
            clock.advance(1.0)
            with meter.part("draw", "inner"):
                clock.advance(1.0)
            clock.advance(0.5)
            with meter.part("draw", "inside"):
                clock.advance(0.5)
        # Without the stack the outer part would read 3.0.
        taken = meter.take()
        self.assertEqual(taken.totals, {"draw": {"outer": 1.5, "inner": 1.0}})
        self.assertEqual((taken.cost, taken.count), (0.0, 2))
        # Without the clear the second take would repeat the first.
        again = meter.take()
        self.assertEqual((again.totals, again.cost, again.count), ({}, 0.0, 0))
        # A lap with no active meter on the thread records nothing.
        lap = cpu_parts.laps("draw")
        clock.advance(2.0)
        lap("held")
        self.assertEqual(meter.take().totals, {})
