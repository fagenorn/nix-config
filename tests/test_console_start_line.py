"""The console writes one start line once it is two minutes old, with the seconds to each mark, its steps and the memory held (issue 2728).

Run: just agent-workflow-tests
"""
import contextlib
import http.client
import io
import itertools
import threading
from unittest import mock

from agent_tools.console import service, start_cost
from agent_tools.console.event_log import EventLog

from . import console_test_support as support
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log


class StartLineTest(Case):
    def test_one_start_line_carries_the_seconds_to_each_mark_the_steps_and_the_memory_held_at_each(self):
        support.write_registry(self.registry, support.entries(2))
        thread, jump, process = [0.0], [0.0], [8.0]  # boot: the process clock when construction begins
        calls = {"derive_view": 0}

        def monotonic():  # the thread's own seconds count as elapsed, and the test adds the rest
            return 1000.0 + thread[0] + jump[0]

        def stepped(owner, name, seconds):  # `name` of `owner` as it was, moving the thread clock by `seconds` first
            original = getattr(owner, name)

            def call(*args, **kwargs):
                calls[name] = calls.get(name, 0) + 1
                thread[0] += seconds
                return original(*args, **kwargs)
            return call

        readings = itertools.count(1)  # the resident bytes: 100, 200, ... in the order the reads happen
        reads = []

        def memory_reader():
            reads.append(None)
            return 100 * next(readings)

        spied = []
        close = start_cost.Start.close

        def spy(start, *args, **kwargs):
            spied.append(args)
            return close(start, *args, **kwargs)

        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(service, "derive_view", stepped(service, "derive_view", 2.0)), \
                mock.patch.object(start_cost.Start, "close", spy):
            with mock.patch.object(EventLog, "events", stepped(EventLog, "events", 4.0)), \
                    mock.patch.object(service.ConsoleService, "poll_sessions", stepped(service.ConsoleService, "poll_sessions", 3.0)):
                svc = self.start(monotonic=monotonic, thread_cpu_clock=lambda: thread[0], process_cpu_clock=lambda: process[0],
                                 memory_reader=memory_reader, session_poll_seconds=3600, verify_signature=False)
            built = calls["derive_view"]
            self.assertGreater(built, 0)
            self.assertEqual((calls["events"], calls["poll_sessions"], len(reads)), (1, 1, 1))  # the first view is the one mark so far
            jump[0] = 10.0
            answered = threading.Event()
            do_get = service.ConsoleHandler.do_GET

            def get_then_signal(handler):
                try:
                    do_get(handler)
                finally:
                    answered.set()

            with mock.patch.object(service.ConsoleHandler, "do_GET", get_then_signal):
                connection = http.client.HTTPConnection(*svc.address, timeout=5)
                try:
                    connection.request("GET", "/api/state")
                    response = connection.getresponse()
                    response.read()
                    self.assertEqual(response.status, 200)
                    self.assertTrue(answered.wait(5), "the handler returned")
                finally:
                    connection.close()
            drawn_by_read = calls["derive_view"]
            with mock.patch.object(svc, "_poll_spend", stepped(svc, "_poll_spend", 0.5)):
                svc._spend_step()
            self.assertEqual(calls["_poll_spend"], 1)
            drawn = calls["derive_view"]
            self.assertGreater(drawn, built)  # the spend read's publish drew a pass after the first view
            jump[0] = 119.0 - thread[0]
            process[0] = 40.0
            svc._poll_round()
            self.assertEqual(spied, [], "no line before two minutes")
            jump[0] = 120.0 - thread[0]
            svc._poll_round()
            jump[0] = 300.0 - thread[0]
            svc._poll_round()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: start ")]
        first_view, passes = 2.0 * built, 2.0 * (drawn - built)
        seen = 4.0 + 3.0  # the store and first polls, before the first view
        view = seen + first_view
        state_read = view + 2.0 * (drawn_by_read - built) + 10.0
        spend = seen + first_view + 2.0 * (drawn_by_read - built) + 10.0 + 0.5
        self.assertEqual(spied[0][:2], ("two_minutes", 40.0))
        self.assertEqual({name: seconds for name, seconds in spied[0][2].items() if seconds},
                         {"boot": 8.0, "store": 4.0, "first_polls": 3.0, "first_view": first_view, "passes": passes, "spend": 0.5})
        named = sorted({"boot": 8.0, "store": 4.0, "first_polls": 3.0, "first_view": first_view, "passes": passes}.items(),
                       key=lambda item: (-item[1], item[0]))[:4]
        rest = 40.0 - sum(seconds for _, seconds in named)
        steps = ",".join(f"{name}={seconds:.2f}" for name, seconds in named)
        self.assertEqual(lines, [
            f"console: start two_minutes at=120.00 state_read={state_read:.2f} view={view:.2f} spend={spend:.2f}"
            f" cpu process=40.00 {steps},rest={rest:.2f} held state_read=200 view=100 spend=300 end=400"
            f" meter 0.00 timings {spied[0][4]}"])
        self.assertGreater(spied[0][4], 0)
        self.assertEqual(len(reads), 4)

    def test_one_line_a_start_and_none_after_whether_it_reaches_two_minutes_or_closes_sooner(self):
        support.write_registry(self.registry, support.entries(2))
        now = [1000.0]

        def started():
            err = io.StringIO()
            svc = self.start(monotonic=lambda: now[0], session_poll_seconds=3600, verify_signature=False)
            return svc, err

        def lines_of(err):
            return [line for line in err.getvalue().splitlines() if line.startswith("console: start ")]

        # Case A: closed at 30 s, before the poll step is due: the close path writes the one line.
        now[0] = 1000.0
        svc, err = started()
        with contextlib.redirect_stderr(err):
            now[0] = 1030.0
            svc._poll_round()  # not yet two minutes old
            svc.close()
            svc.close()  # a second close writes nothing
            now[0] = 1300.0
            svc._poll_round()  # nor does a round after the close
        [line] = lines_of(err)
        self.assertRegex(line, r"^console: start closed at=30\.00 ")

        # Case B: the poll rounds at 120, 125 and 300 s write the one line, and the close after them none.
        now[0] = 2000.0
        svc, err = started()
        with contextlib.redirect_stderr(err):
            for age in (120.0, 125.0, 300.0):
                now[0] = 2000.0 + age
                svc._poll_round()
            svc.close()
        [line] = lines_of(err)
        self.assertRegex(line, r"^console: start two_minutes at=120\.00 ")
