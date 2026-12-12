"""The console's processor-time meter charges nested parts their own seconds and clears on take (issue 2723).

Run: just agent-workflow-tests
"""
import unittest

from agent_tools.console import cpu_parts

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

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

    def test_the_first_tally_keeps_every_part_since_the_meter_began_across_takes_until_read(self):
        clock = TickClock()
        meter = cpu_parts.Meter(clock)
        with meter.part("start", "direct"):  # a second of its own, two of cost
            pass
        meter.take()  # the hourly clear: without the tally, "direct" is gone from the first figures
        with cpu_parts.active(meter) as batch:
            with meter.part("start", "batched"):
                pass
        meter.commit(batch)
        meter.take()
        with meter.part("start", "later"):
            pass
        first = meter.first()
        self.assertEqual(
            (first.totals, first.cost, first.count),
            ({"start": {"direct": 1.0, "batched": 1.0, "later": 1.0}}, 6.0, 3),
        )
        # After first() the tally is closed: records reach the hourly totals only, and the tally never reopens.
        with meter.part("start", "after"):
            pass
        again = meter.first()
        self.assertEqual((again.totals, again.cost, again.count), ({}, 0.0, 0))
        self.assertEqual(meter.take().totals, {"start": {"later": 1.0, "after": 1.0}})


class CheckpointTest(unittest.TestCase):
    def test_a_part_still_open_is_in_the_first_tally_and_its_total_is_the_same_whole(self):
        clock = FakeClock()
        meter = cpu_parts.Meter(clock)
        with meter.part("outside", "outer"):
            clock.advance(1.0)
            with meter.part("outside", "spend"):
                clock.advance(3.0)
                meter.checkpoint()
                # The scan is open: without the checkpoint its three seconds are missing from the first tally.
                self.assertEqual(meter.first().totals, {"outside": {"spend": 3.0}})
                clock.advance(2.0)
            clock.advance(1.0)
        # The checkpoint moved seconds between charges, none out of the total: the parent leaves out all five of the child's.
        self.assertEqual(meter.take().totals, {"outside": {"spend": 5.0, "outer": 2.0}})

    def test_a_checkpoint_with_no_open_part_does_nothing(self):
        meter = cpu_parts.Meter(FakeClock())
        meter.checkpoint()
        self.assertEqual((meter.take().totals, meter.first().totals), ({}, {}))


class TickClock:
    """A clock that moves one second on every read, so each read between two points is a second of cost."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


class MeasuringCostTest(unittest.TestCase):
    def test_a_part_costs_the_reads_of_its_opening_and_closing(self):
        meter = cpu_parts.Meter(TickClock())
        with meter.part("draw", "held"):
            pass
        taken = meter.take()
        # Reads 1-2 open the frame (one second), 3 ends it, 4 closes the bookkeeping (one second). Without the opening the cost is 1.0.
        self.assertEqual((taken.totals, taken.cost, taken.count), ({"draw": {"held": 1.0}}, 2.0, 1))

    def test_a_lap_costs_the_read_after_its_mark(self):
        clock = TickClock()
        meter = cpu_parts.Meter(clock)
        with cpu_parts.active(meter) as batch:
            lap = cpu_parts.laps("draw")  # read 1
            lap("held")  # read 2 ends the lap, read 3 closes the bookkeeping
        meter.commit(batch)
        taken = meter.take()
        self.assertEqual((taken.totals, taken.cost, taken.count), ({"draw": {"held": 1.0}}, 1.0, 1))


class BatchTest(unittest.TestCase):
    def test_what_a_thread_records_under_active_reaches_the_meter_only_on_commit(self):
        clock = FakeClock()
        meter = cpu_parts.Meter(clock)
        with cpu_parts.active(meter) as batch:
            lap = cpu_parts.laps("draw")
            clock.advance(1.0)
            lap("held")
            with meter.part("draw", "guest"):
                clock.advance(2.0)
            self.assertEqual(meter.take().totals, {}, "nothing is the meter's before the commit")
        meter.commit(batch)
        # A commit that left the batch's figures behind would make a second commit repeat them.
        meter.commit(batch)
        taken = meter.take()
        self.assertEqual((taken.totals, taken.count), ({"draw": {"held": 1.0, "guest": 2.0}}, 2))

    def test_a_part_outside_active_records_at_once(self):
        clock = FakeClock()
        meter = cpu_parts.Meter(clock)
        with cpu_parts.active(meter):
            pass
        with meter.part("outside", "peer"):
            clock.advance(1.0)
        self.assertEqual(meter.take().totals, {"outside": {"peer": 1.0}})
