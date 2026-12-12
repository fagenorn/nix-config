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

        def stepped(owner, name, seconds, once=False):  # `name` of `owner` as it was, moving the thread clock by `seconds` first (with `once`, the first call only: the fold of the log, as later calls fold what was appended)
            original = getattr(owner, name)

            def call(*args, **kwargs):
                calls[name] = calls.get(name, 0) + 1
                thread[0] += 0.0 if once and calls[name] > 1 else seconds
                return original(*args, **kwargs)
            return call

        readings = itertools.count(1)  # the resident bytes: 100, 200, ... in the order the reads happen
        reads, under_ingest, box = [], [], []

        def memory_reader():
            reads.append(None)
            under_ingest.append(bool(box) and box[0]._ingest.held_here())  # a read of memory may run `ps`: never under the shared lock
            return 100 * next(readings)

        spied = []
        close = start_cost.Start.close

        def spy(start, *args, **kwargs):
            spied.append(args)
            return close(start, *args, **kwargs)

        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(service, "derive_view", stepped(service, "derive_view", 2.0)), \
                mock.patch.object(service, "project_states", stepped(service, "project_states", 1.5, once=True)), \
                mock.patch.object(start_cost.Start, "close", spy):
            with mock.patch.object(EventLog, "events", stepped(EventLog, "events", 4.0)), \
                    mock.patch.object(service.ConsoleService, "poll_sessions", stepped(service.ConsoleService, "poll_sessions", 3.0)):
                svc = self.start(monotonic=monotonic, thread_cpu_clock=lambda: thread[0], process_cpu_clock=lambda: process[0],
                                 memory_reader=memory_reader, session_poll_seconds=3600, verify_signature=False)
                box.append(svc)
            built = calls["derive_view"]
            self.assertGreater(built, 0)
            self.assertEqual((calls["events"], calls["poll_sessions"], calls["project_states"] > 0, len(reads)), (1, 1, True, 1))  # the first view is the one mark so far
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
            process[0] = 40.0
            self.assertEqual(spied, [], "no line before the writer runs")
            jump[0] = 120.0 - thread[0]
            svc._start.write("two_minutes", svc.process_cpu_clock, svc.cpu_meter.first)
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: start ")]
        first_view, passes = 2.0 * built, 2.0 * (drawn - built)
        seen = 4.0 + 1.5 + 3.0  # the store, the fold and the first polls, before the first view
        view = seen + first_view
        state_read = view + 2.0 * (drawn_by_read - built) + 10.0
        spend = state_read + 0.5
        self.assertEqual(spied[0][:2], ("two_minutes", 40.0))
        self.assertEqual({name: seconds for name, seconds in spied[0][2].items() if seconds},
                         {"boot": 8.0, "store": 4.0, "fold": 1.5, "first_polls": 3.0, "first_view": first_view, "passes": passes, "spend": 0.5})
        named = sorted({"boot": 8.0, "store": 4.0, "fold": 1.5, "first_polls": 3.0, "first_view": first_view, "passes": passes}.items(),
                       key=lambda item: (-item[1], item[0]))[:4]
        rest = 40.0 - sum(seconds for _, seconds in named)
        steps = ",".join(f"{name}={seconds:.2f}" for name, seconds in named)
        self.assertEqual(lines, [
            f"console: start two_minutes at=120.00 state_read={state_read:.2f} view={view:.2f} spend={spend:.2f}"
            f" cpu process=40.00 {steps},rest={rest:.2f} held state_read=200 view=100 spend=300 end=400"
            f" meter 0.00 timings {spied[0][4]}"])
        self.assertGreater(spied[0][4], 0)
        self.assertEqual(len(reads), 4)
        self.assertEqual(under_ingest, [False] * 4)

    def test_one_line_a_start_and_none_after_whether_it_reaches_two_minutes_or_closes_sooner(self):
        support.write_registry(self.registry, support.entries(2))
        now = [1000.0]

        def lines_of(err):
            return [line for line in err.getvalue().splitlines() if line.startswith("console: start ")]

        # Case A: closed at 30 s: the close path writes the one line, and a second close or a later write adds none.
        err = io.StringIO()
        svc = self.start(monotonic=lambda: now[0], session_poll_seconds=3600, verify_signature=False)
        with contextlib.redirect_stderr(err):
            now[0] = 1030.0
            svc.close()
            svc.close()
            now[0] = 1300.0
            svc._start.write("two_minutes", svc.process_cpu_clock, svc.cpu_meter.first)
        [line] = lines_of(err)
        self.assertRegex(line, r"^console: start closed at=30\.00 ")

        # Case B: the start thread writes the one line when the fake clock reaches two minutes, and neither a poll round at 125 s and
        # 300 s nor the close after them adds one. The thread's wait is real and short (an eighth of a second) and it looks at the fake clock after it.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc = self.start(monotonic=lambda: now[0], started=now[0] - 119.875, session_poll_seconds=3600, verify_signature=False)
            now[0] += 0.125
            svc._start._thread.join(10)
            self.assertFalse(svc._start._thread.is_alive(), "the thread wrote the line and ended")
            for age in (125.0, 300.0):
                now[0] = 1000.0 - 119.875 + age
                svc._poll_round()
            svc.close()
        [line] = lines_of(err)
        self.assertRegex(line, r"^console: start two_minutes at=120\.00 ")

    def test_a_start_slower_than_two_minutes_is_sampled_at_two_minutes_before_its_later_work(self):
        support.write_registry(self.registry, support.entries(2))
        now = [1000.0]
        armed, err = [], io.StringIO()
        events = EventLog.events

        def slow(log, *args, **kwargs):  # the replay of the store: the clock reaches two minutes inside it, and the line must be written there
            now[0] += 0.125
            threads = [thread for thread in threading.enumerate() if thread.name == start_cost.THREAD]
            armed.append(bool(threads))
            for thread in threads:
                thread.join(10)
            return events(log, *args, **kwargs)

        with contextlib.redirect_stderr(err), mock.patch.object(EventLog, "events", slow):
            self.start(monotonic=lambda: now[0], started=now[0] - 119.875, session_poll_seconds=3600, verify_signature=False)
        self.assertEqual(armed, [True])
        [line] = [line for line in err.getvalue().splitlines() if line.startswith("console: start ")]
        self.assertRegex(line, r"^console: start two_minutes at=120\.00 state_read=- view=- spend=- ")

    def test_a_spend_scan_open_at_the_sample_is_in_the_spend_step(self):
        support.write_registry(self.registry, support.entries(2))
        thread = [0.0]
        svc = self.start(thread_cpu_clock=lambda: thread[0], session_poll_seconds=3600, verify_signature=False)
        seen = []
        read = svc._spend.read

        def scan(*args, **kwargs):  # a scan that has run three seconds when it checks its stop, and is still running
            thread[0] += 3.0
            kwargs["stop"]()
            seen.append(svc.cpu_meter.first().totals.get("outside", {}).get("spend"))
            thread[0] += 2.0
            return read(*args, **kwargs)

        with mock.patch.object(svc._spend, "read", scan):
            svc._spend_step()
        self.assertEqual(seen, [3.0])
        self.assertEqual(svc.cpu_meter.take().totals["outside"]["spend"], 5.0)

    def test_a_stderr_that_cannot_be_written_does_not_stop_the_close(self):
        support.write_registry(self.registry, support.entries(2))

        class Broken(io.StringIO):
            def write(self, text):
                raise OSError("broken pipe")

        svc = self.start(session_poll_seconds=3600, verify_signature=False)
        with contextlib.redirect_stderr(Broken()):
            svc.close()
        self.assertTrue(svc._stop.is_set())
        self.assertTrue(svc._start._written)
