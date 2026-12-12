"""The console's start line keeps each mark's first age and memory and the four largest steps with the rest (issue 2728).

Run: just agent-workflow-tests
"""
import ast
import contextlib
import io
import unittest
from pathlib import Path

from agent_tools.console import console, cpu_parts, start_cost, start_stamp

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


class WriteTest(unittest.TestCase):
    def test_a_second_writer_arriving_while_the_first_takes_the_tally_leaves_the_one_line_whole(self):
        start = start_cost.Start(0.0, Clock(5.0), None, Clock())
        taken = cpu_parts.Taken({"start": {"store": 3.0}, "outside": {"spend": 2.0}}, 0.5, 4)
        meter_calls = []

        def first():  # the meter's one tally: the close path arrives while the timer's writer holds it
            meter_calls.append(1)
            if len(meter_calls) == 1:
                start.write("closed", lambda: 9.0, first)
                return taken
            return cpu_parts.Taken({}, 0.0, 0)  # what a second `first()` gives

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            start.write("two_minutes", lambda: 9.0, first)
        [line] = err.getvalue().splitlines()
        self.assertEqual(len(meter_calls), 1)
        self.assertIn("console: start two_minutes at=5.00 ", line)
        self.assertIn("cpu process=9.00 store=3.00,spend=2.00,boot=0.00,first_view=0.00,rest=4.00 ", line)
        self.assertTrue(line.endswith("timings 4"))


class StampTest(unittest.TestCase):
    def test_the_console_takes_its_stamp_from_the_first_import_of_its_module(self):
        tree = ast.parse(Path(console.__file__).read_text(encoding="utf-8"))
        imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
        first = next(node for node in imports if not (isinstance(node, ast.ImportFrom) and node.module == "__future__"))
        self.assertEqual((first.module, [alias.name for alias in first.names]), ("agent_tools.console.start_stamp", ["STARTED"]))
        self.assertIs(console.STARTED, start_stamp.STARTED)
