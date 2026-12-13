"""A manager's request records what it waited for, and a slow one is named on stderr (#2473).

Run: just agent-workflow-tests
"""
import ast
import contextlib
import dataclasses
import io
import json
import os
import pathlib
import queue
import re
import threading
import time
import unittest
from unittest import mock

from agent_tools.console import prompt_card, request_timing, service

from . import console_test_support as support
from .test_console_briefs import GOAL_TEXT, JSON, PARTS
from .test_console_notices import HEADS_UP
from .test_console_reports import REPORT, REPORT_PATH
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log
HOOK_MS = 1_794_000_000_000
RESET = 4_000_000_000
READING = {"http_status": 200, "status": "allowed", "reset": RESET, "binding": "7d", "claim": "seven_day",
           "account": "acc-1", "session_id": "ses-1",
           "windows": {"7d": {"status": "allowed", "utilization": 0.42, "reset": RESET}}}
WAITED = 2.5  # the seconds a held request's clock moves on while it waits; over the 2 s threshold
CALLER_CHECK = 0.25  # the seconds the peer reader stand-in takes; exact in binary
SLOW_LINE = re.compile(
    r"^console: slow_request (?P<path>\S+) wait=(?P<wait>[0-9.]+) held=(?P<held>[0-9.]+) "
    r"peer=(?P<peer>[0-9.]+)$", re.MULTILINE)


class SteppingClock:
    """A request clock a test moves by hand: it stands still until `advance` or the peer reader stand-in moves it."""

    def __init__(self):
        self.now = 0.0
        self._step = threading.Lock()
        self._readers: set[int] = set()

    def __call__(self):
        with self._step:
            self._readers.add(threading.get_ident())
            return self.now

    def advance(self, seconds):
        with self._step:
            self.now += seconds

    def has_read(self):
        with self._step:
            return threading.get_ident() in self._readers

    def forget_readers(self):
        with self._step:
            self._readers.clear()

    def peer_reader(self, client, server):
        """The caller check takes `CALLER_CHECK` seconds of this clock and finds the owner."""
        self.advance(CALLER_CHECK)
        return support.OWNER_PEER(client, server)


class SlowLineWatch(io.StringIO):
    """Stderr for a test that reads what the service wrote: the handler writes its slow line after the answer is sent.

    `collect` hands over the event for that line, and `collecting` is set once the test reads (`getvalue`) or waits for it.
    """

    def __init__(self):
        super().__init__()
        self.logged, self.collecting = threading.Event(), threading.Event()

    def write(self, text):
        written = super().write(text)
        if "slow_request" in text:
            self.logged.set()
        return written

    def getvalue(self):
        self.collecting.set()
        return super().getvalue()

    def collect(self):
        """The event that is set when the slow line is written, after marking that the test now waits for it."""
        self.collecting.set()
        return self.logged


class LockWatchedBy:
    """The service's `_ingest` seen through a proxy that sets `waiting` when a request thread finds it held.

    Every call goes to the same lock, so the service's `Condition`s on it and its other threads still exclude each other.
    """

    def __init__(self, lock, clock, waiting):
        self._lock, self._clock, self._waiting = lock, clock, waiting

    def acquire(self, blocking=True, timeout=-1):
        if self._lock.locked() and self._clock.has_read():
            self._waiting.set()
        return self._lock.acquire(blocking, timeout)

    def release(self):
        self._lock.release()

    def locked(self):
        return self._lock.locked()

    def __enter__(self):
        self.acquire()
        return True

    def __exit__(self, *exc):
        self.release()


class RequestTimingTest(Case):
    def test_the_request_clock_defaults_to_the_monotonic_clock(self):
        support.write_registry(self.registry, support.entries(1))
        svc = self.start()
        self.assertIs(svc.request_clock, time.monotonic)
        stand_in = lambda: 0.0  # noqa: E731 -- a clock nothing reads
        self.assertIs(self.start(request_clock=stand_in).request_clock, stand_in)

    def test_this_file_never_sleeps_or_waits_real_seconds_to_make_a_request_slow(self):
        tree = ast.parse(pathlib.Path(__file__).read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        clock_reads = {"sleep", "monotonic", "time", "perf_counter"}

        def asserted(call):
            above = parents.get(call)
            return (isinstance(above, ast.Call) and isinstance(above.func, ast.Attribute)
                    and above.func.attr.startswith("assert"))

        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "time":
                found.append(f"line {node.lineno}: from time import")
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            func = node.func
            if (isinstance(func.value, ast.Name) and func.value.id == "time"
                    and func.attr in clock_reads):
                found.append(f"line {node.lineno}: time.{func.attr}()")
            elif func.attr in ("wait", "join") and (node.args or node.keywords) and not asserted(node):
                found.append(f"line {node.lineno}: .{func.attr}() with a timeout not under an assert")
        self.assertEqual(found, [])

    def started(self, svc):
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        return sid, secret

    def test_a_manager_write_held_behind_the_lock_logs_its_wait_hold_and_caller_check(self):
        support.write_registry(self.registry, support.entries(2))
        clock = SteppingClock()
        svc = self.start(request_clock=clock, peer_reader=clock.peer_reader)
        sid, secret = self.started(svc)
        body = json.dumps({"sprint_id": sid, "secret": secret, "report": REPORT}).encode()
        status, answer, errors = self.post_behind_the_lock(svc, clock, REPORT_PATH, body)
        self.assertEqual(status, 200, answer)
        lines = [m for m in SLOW_LINE.finditer(errors)]
        self.assertEqual([m["path"] for m in lines], [REPORT_PATH], errors)
        self.assertEqual(float(lines[0]["wait"]), WAITED)
        self.assertGreaterEqual(float(lines[0]["wait"]), 2.0)
        self.assertLess(float(lines[0]["held"]), 1.0)
        self.assertEqual(float(lines[0]["peer"]), CALLER_CHECK)

    def test_a_manager_write_that_is_not_held_and_runs_under_the_threshold_logs_no_slow_line(self):
        support.write_registry(self.registry, support.entries(2))
        clock = SteppingClock()
        svc = self.start(request_clock=clock, peer_reader=clock.peer_reader)
        sid, secret = self.started(svc)
        body = json.dumps({"sprint_id": sid, "secret": secret, "report": REPORT}).encode()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            status, _, answer = support.post_page(svc.address, REPORT_PATH, JSON, body)
        self.assertEqual(status, 200, answer)
        self.assertNotIn("slow_request", errors.getvalue())

    def test_a_brief_a_permit_and_a_prompt_held_behind_the_lock_log_their_wait(self):
        support.write_registry(self.registry, support.entries(2))
        clock = SteppingClock()
        svc = self.start(request_clock=clock, peer_reader=clock.peer_reader)
        sid, secret = self.started(svc)
        prompt = {"sprint_id": sid, "phase": "wait", "session_id": "s-1", "prompt": 1,
                  "nonce": "a" * 32}
        prompt["auth"] = prompt_card.request_auth(secret, prompt_card.signed_bytes(prompt))
        requests = {
            service.BRIEF_PATH: {"sprint_id": sid, "secret": secret, "brief": PARTS},
            service.PERMIT_PATH: {"sprint_id": sid, "secret": secret, "phase": "judge",
                                  "session_id": "s-1", "tool_use_id": "t-1",
                                  "command": "git status"},
            service.PROMPT_PATH: prompt}
        for path, body in requests.items():
            with self.subTest(path=path):
                clock.forget_readers()
                status, answer, errors = self.post_behind_the_lock(
                    svc, clock, path, json.dumps(body).encode())
                self.assertIn(status, (200, 409), answer)  # the wait is what is measured, not the verdict
                lines = [m for m in SLOW_LINE.finditer(errors)]
                self.assertEqual([m["path"] for m in lines], [path], errors)
                self.assertEqual(float(lines[0]["wait"]), WAITED)
                self.assertGreaterEqual(float(lines[0]["wait"]), 2.0)
                self.assertLess(float(lines[0]["held"]), 1.0)
                self.assertEqual(float(lines[0]["peer"]), CALLER_CHECK)

    def test_a_slow_line_written_after_the_answer_reaches_the_stderr_the_test_reads(self):
        support.write_registry(self.registry, support.entries(2))
        clock = SteppingClock()
        svc = self.start(request_clock=clock, peer_reader=clock.peer_reader)
        sid, secret = self.started(svc)
        body = json.dumps({"sprint_id": sid, "secret": secret, "report": REPORT}).encode()
        watch, real_end = SlowLineWatch(), request_timing.end

        def end_once_the_test_reads_stderr():
            watch.collecting.wait()  # the handler ends its request only after the test reads or waits for stderr
            return real_end()

        with mock.patch.object(request_timing, "end", end_once_the_test_reads_stderr):
            status, answer, errors = self.post_behind_the_lock(svc, clock, REPORT_PATH, body, watch)
        self.assertEqual(status, 200, answer)
        self.assertEqual([m["path"] for m in SLOW_LINE.finditer(errors)], [REPORT_PATH], errors)

    def post_behind_the_lock(self, svc, clock, path, body, errors=None):
        """POST while another thread holds `_ingest`; the clock moves on only once the request waits for it.

        Returns the status, the answer and what the service wrote on stderr. The holder waits on an event
        with no timeout and the test lets it go in a `finally`; `waiting` is set by the lock stand-in when
        a thread that has read the clock finds the lock held, so the request is truly behind the lock.
        """
        real = svc._ingest
        holding, waiting, release = threading.Event(), threading.Event(), threading.Event()
        svc._ingest = LockWatchedBy(real, clock, waiting)
        self.addCleanup(setattr, svc, "_ingest", real)

        def hold():
            with real:
                holding.set()
                release.wait()

        answered = {}

        def post():
            answered["answer"] = support.post_page(svc.address, path, JSON, body)

        holder, poster = threading.Thread(target=hold), threading.Thread(target=post)
        errors = SlowLineWatch() if errors is None else errors
        with contextlib.redirect_stderr(errors):
            holder.start()
            try:
                self.assertTrue(holding.wait(5))
                poster.start()
                self.assertTrue(waiting.wait(5))
                clock.advance(WAITED)
            finally:
                release.set()
                holder.join()
                if poster.ident is not None:
                    poster.join()
            self.assertTrue(errors.collect().wait(5), "the slow line was never written")
        status, _, answer = answered["answer"]
        return status, answer, errors.getvalue()

    def test_a_write_a_hook_and_a_poll_step_rebuild_the_view_with_the_lock_free(self):
        support.write_registry(self.registry, support.entries(2))
        now = [4_000_000_000.0]  # after the goal's stated time, which the log takes from its own clock
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600)
        sid, secret = self.started(svc)
        held = []  # `_ingest.locked()` as each derive starts
        real_derive = service.derive_view

        def watched(**kwargs):
            held.append(svc._ingest.locked())
            return real_derive(**kwargs)

        def seen(text):
            return text in json.dumps(support.published_view(svc))

        with mock.patch.object(service, "derive_view", watched):
            svc.post_notice(sid, secret, HEADS_UP)
            self.assertTrue(held)
            self.assertTrue(seen(HEADS_UP["text"]))
            self.assertEqual(held, [False] * len(held))
            self.assertEqual(svc._drawn, svc._marked)
            held.clear()
            before = svc.view_bytes
            svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
            self.assertTrue(held)
            self.assertNotEqual(svc.view_bytes, before)
            self.assertEqual(held, [False] * len(held))
            self.assertEqual(svc._drawn, svc._marked)
            held.clear()
            before = svc.view_bytes
            now[0] += 60
            svc.poll_due()
            self.assertTrue(held)
            self.assertNotEqual(svc.view_bytes, before)
            self.assertEqual(held, [False] * len(held))
            self.assertEqual(svc._drawn, svc._marked)

    def test_a_managers_notice_reply_report_and_inbox_confirm_answer_within_two_seconds_behind_thirty_queued_writes(self):
        support.write_registry(self.registry, support.entries(2))
        root = self.store.parents[2]
        work = root / "accounts/profiles/work"
        support.write_session(work / "sessions", pid=os.getpid(), session_id="ses-1", cwd=str(root), status="busy")
        (work / ".credentials.json").write_text("cred-secret")
        clock = SteppingClock()
        svc = self.start(request_clock=clock, peer_reader=clock.peer_reader, rebuild_dispatch=None,
                         session_dirs=[work / "sessions"], profile_dirs=[work], session_poll_seconds=3600)
        sid, secret = self.started(svc)
        text = svc.send_message("owner/p01", sid, "leave the importer's schema alone")
        ids = [message["id"] for message in svc.read_inbox(sid, secret, confirms=True)]
        withdrawn = svc.post_notice(sid, secret, HEADS_UP)
        with svc._ingest:  # the live shape: 26 sprints carry 52 frozensets, which a `fast` pickler's key cannot hold (ADR-console-126)
            mine = svc._sprints[sid]
            svc._sprints = {**svc._sprints, **{f"live{number:02d}": dataclasses.replace(  # replaced, as a fold does: the pass compares inputs by identity
                mine, sprint_id=f"live{number:02d}", pictures=frozenset({f"pic-{number}"}), delivered=frozenset({number}))
                for number in range(26)}}
            svc._publish()
        self.drawn(svc)
        entered, release = threading.Event(), threading.Event()
        real_derive = service.derive_view

        def slow(**kwargs):
            clock.advance(1.6)  # one rebuild takes 1.6 s of the request clock, as on the live console
            entered.set()
            self.assertTrue(release.wait(5), "the manager's calls never ended")
            return real_derive(**kwargs)

        totals = queue.Queue()
        real_end = request_timing.end

        def recording():
            ended = real_end()
            if ended is not None:
                totals.put(ended[1])
            return ended

        errors = io.StringIO()
        self.addCleanup(release.set)  # a rebuild held in the seam never outlives the test
        with (contextlib.redirect_stderr(errors), mock.patch.object(service, "derive_view", slow),
              mock.patch.object(request_timing, "end", recording)):
            def reading_write(number):
                reading = {**READING, "windows": {"7d": {**READING["windows"]["7d"], "utilization": number / 100}}}
                svc.ingest_reading(json.dumps(reading).encode())

            reading_write(0)
            self.assertTrue(entered.wait(5), "no rebuild ran")
            queued = [threading.Thread(target=reading_write, args=(number,)) for number in range(1, 15)]
            queued += [threading.Thread(target=svc.ingest_hook, args=(support.hook_body("session start"),),
                                        kwargs={"received_ms": HOOK_MS + number}) for number in range(16)]
            for thread in queued:  # thirty writes contend for `_ingest` while the rebuild is held
                thread.start()
            for thread in queued:
                self.assertIsNone(thread.join(5))
                self.assertFalse(thread.is_alive(), "a write waited for the held rebuild")
            body = {"sprint_id": sid, "secret": secret}
            for path, extra in ((service.NOTICE_PATH, {"notice": HEADS_UP}),
                                (service.WITHDRAW_NOTICE_PATH, {"notice": withdrawn}),
                                (service.MESSAGE_REPLY_PATH, {"message": text, "reply": "kept the schema"}),
                                (REPORT_PATH, {"report": REPORT}),
                                (service.INBOX_CONFIRM_PATH, {"through": ids[-1]})):
                status, _, answer = support.post_page(svc.address, path, JSON, json.dumps({**body, **extra}).encode())
                self.assertEqual(status, 200, (path, answer))
                self.assertLess(totals.get(timeout=5), 2.0, path)
            self.assertNotIn("slow_request", errors.getvalue())
            release.set()
            self.drawn(svc)
        self.assertIn(HEADS_UP["text"], json.dumps(support.published_view(svc)))
        self.assertEqual(len(svc._last_rebuild[0]), 32)  # the key is kept as a SHA-256 digest

    def test_a_withdraw_of_an_ended_notice_is_refused_while_the_ingest_lock_is_held(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start()
        sid, secret = self.started(svc)
        withdrawn = svc.post_notice(sid, secret, HEADS_UP)
        svc.withdraw_notice(sid, secret, withdrawn)
        self.drawn(svc)
        body = json.dumps({"sprint_id": sid, "secret": secret, "notice": withdrawn}).encode()
        answered, answer = threading.Event(), {}

        def post():
            answer["answer"] = support.post_page(svc.address, service.WITHDRAW_NOTICE_PATH, JSON, body)
            answered.set()

        poster = threading.Thread(target=post)
        with contextlib.redirect_stderr(io.StringIO()):
            with svc._ingest:  # held by this thread until the refusal has come back (ADR-console-126)
                poster.start()
                self.assertTrue(answered.wait(5), "the refusal waited for the ingest lock")
            self.assertIsNone(poster.join(5))
        status, _, text = answer["answer"]
        self.assertEqual((status, text.decode()), (409, "this notice has ended\n"))

    def test_writes_arriving_during_one_rebuild_cause_one_further_rebuild_that_shows_them_all(self):
        support.write_registry(self.registry, support.entries(2))
        mono, waits = [0.0], []
        svc = self.start(rebuild_dispatch=None, rebuild_interval=1.0, monotonic=lambda: mono[0],
                         rebuild_wait=waits.append, session_poll_seconds=3600)
        sid, secret = self.started(svc)
        self.drawn(svc)
        self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertFalse(svc._rebuild_thread.is_alive())  # the setup's passes are over
        mono[0] += 10.0
        waits.clear()
        entered, release = threading.Event(), threading.Event()
        held = []  # `_ingest.locked()` as each derive starts
        real_derive = service.derive_view

        def seam(**kwargs):
            held.append(svc._ingest.locked())
            entered.set()
            self.assertTrue(release.wait(5), "the held pass was never released")
            return real_derive(**kwargs)

        def seen(text):
            return text in json.dumps(support.published_view(svc))

        self.addCleanup(release.set)  # a pass held in the seam never outlives the test
        before = sum(count for count, _ in svc._rebuild_tally.values())
        writes = [{**HEADS_UP, "text": f"queued note {number}"} for number in range(3)]  # the sprint holds at most five open notices
        with mock.patch.object(service, "derive_view", seam):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "the note that starts the held pass"})
            self.assertTrue(entered.wait(5), "no rebuild ran")
            mono[0] += 0.25
            for note in writes:
                svc.post_notice(sid, secret, note)
            svc.ingest_hook(support.hook_body("session start", session_id="hooked-ses"), received_ms=HOOK_MS)
            self.assertEqual(waits, [])
            first = svc._rebuild_thread
            release.set()
            self.assertIsNone(first.join(5))  # the thread ends once no stale mark is left
            self.assertFalse(first.is_alive())
            self.assertEqual(waits, [1.0])  # the full interval, counted from the end of the pass that was held
            self.assertEqual(sum(count for count, _ in svc._rebuild_tally.values()) - before, 2)
            self.assertEqual(held, [False] * len(held))
            self.assertEqual(svc._drawn, svc._marked)
            for note in writes:
                self.assertTrue(seen(note["text"]), note)
            self.assertTrue(seen("hooked-ses"))
            mono[0] += 5.0
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note after a quiet spell"})
            last = svc._rebuild_thread
            self.assertIsNone(last.join(5))
            self.assertFalse(last.is_alive())
            self.assertEqual(len(waits), 1)
            self.assertEqual(sum(count for count, _ in svc._rebuild_tally.values()) - before, 3)
            self.assertTrue(seen("a note after a quiet spell"))

    def test_a_pass_that_fails_after_its_plan_leaves_the_cancel_unwaiting_and_the_view_stale_for_a_retry(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(rebuild_dispatch=None, session_poll_seconds=3600)
        sid, secret = self.started(svc)
        self.drawn(svc)
        self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertFalse(svc._rebuild_thread.is_alive())
        real_derive, died = service.derive_view, []

        def failing(**kwargs):
            raise OSError("derive failed")

        errors = io.StringIO()
        with (contextlib.redirect_stderr(errors), mock.patch.object(threading, "excepthook", died.append),
              mock.patch.object(service, "derive_view", failing)):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note whose pass fails"})
            self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertFalse(svc._rebuild_thread.is_alive())
        self.assertEqual([type(found.exc_value) for found in died], [OSError])
        self.assertGreaterEqual(svc._drawn, svc._marked)  # nothing waits on a pass that is gone
        self.assertFalse(svc._rebuilding)
        self.assertIsNone(svc._stale)  # no mark hands the failing thread another pass
        self.assertIsNotNone(svc._failed_guests)  # the next mark retries
        cancelled = []

        def cancel():
            try:
                svc.cancel_registration("owner/p00")
            except Exception as error:  # a refusal is an answer; hanging is the fault
                cancelled.append(error)

        canceller = threading.Thread(target=cancel, daemon=True)
        canceller.start()
        self.assertIsNone(canceller.join(5))
        self.assertFalse(canceller.is_alive(), "the cancel waited for a pass that failed")
        with mock.patch.object(service, "derive_view", real_derive):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note after the failure"})
            self.drawn(svc)
            self.assertIsNone(svc._rebuild_thread.join(5))
        view = json.dumps(support.published_view(svc))
        self.assertIn("a note whose pass fails", view)
        self.assertIn("a note after the failure", view)

    def failing_service(self):
        """A service whose rebuild thread has ended its setup passes, a stepped monotonic clock and a wait seam.

        `waits` collects the seconds each pass asked to wait out. A test that appends a `(waiting, tick)` pair of
        events to `hold` has the seam set `waiting` and block until `tick`; otherwise the seam moves the clock on
        by the wait. Either way the interval is stepped and nothing sleeps.
        """
        support.write_registry(self.registry, support.entries(2))
        mono, waits, hold = [0.0], [], []

        def wait(seconds):
            waits.append(seconds)
            if hold:
                waiting, tick = hold[0]
                waiting.set()
                self.assertTrue(tick.wait(5), "the interval was never ticked")
            else:
                mono[0] += seconds

        svc = self.start(rebuild_dispatch=None, rebuild_interval=1.0, monotonic=lambda: mono[0],
                         rebuild_wait=wait, session_poll_seconds=3600)
        sid, secret = self.started(svc)
        self.drawn(svc)
        self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertFalse(svc._rebuild_thread.is_alive())  # the setup's passes are over
        mono[0] += 10.0
        waits.clear()
        return svc, sid, secret, mono, waits, hold

    def test_a_write_landing_while_a_failing_derive_is_held_is_covered_by_a_later_pass_without_a_further_mark(self):
        svc, sid, secret, mono, waits, _ = self.failing_service()
        entered, release, died, calls = threading.Event(), threading.Event(), [], []
        real_derive = service.derive_view

        def seam(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                entered.set()
                self.assertTrue(release.wait(5), "the held pass was never released")
                raise OSError("derive failed")
            return real_derive(**kwargs)

        self.addCleanup(release.set)  # a pass held in the seam never outlives the test
        errors = io.StringIO()
        with (contextlib.redirect_stderr(errors), mock.patch.object(threading, "excepthook", died.append),
              mock.patch.object(service, "derive_view", seam)):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "the note whose pass fails"})
            self.assertTrue(entered.wait(5), "no rebuild ran")
            first = svc._rebuild_thread
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "the note that lands during the failing pass"})
            marked = svc._marked
            release.set()
            self.assertIsNone(first.join(5))
            self.assertFalse(first.is_alive())
        self.assertEqual(died, [])  # the pass that followed succeeded, so the thread ended cleanly
        self.assertEqual(svc._marked, marked)  # no further mark
        self.assertEqual(svc._drawn, svc._marked)
        self.assertFalse(svc._rebuilding)
        self.assertEqual(len(waits), 1)  # the leftover pass waited out the interval
        self.assertEqual(errors.getvalue().count("rebuild_failed OSError"), 1)  # the failed pass is logged once
        view = json.dumps(support.published_view(svc))
        self.assertIn("the note whose pass fails", view)
        self.assertIn("the note that lands during the failing pass", view)

    def test_a_cancel_waiting_on_a_write_that_landed_during_a_failing_derive_returns_within_one_interval(self):
        svc, sid, secret, mono, waits, hold = self.failing_service()
        waiting, tick = threading.Event(), threading.Event()
        hold.append((waiting, tick))
        self.addCleanup(tick.set)
        entered, release, died = threading.Event(), threading.Event(), []

        def failing(**kwargs):
            entered.set()
            self.assertTrue(release.wait(5), "the held pass was never released")
            raise OSError("derive failed")

        self.addCleanup(release.set)
        cancelled, errors = [], io.StringIO()

        def cancel():
            try:
                svc.cancel_registration("owner/p00")
            except Exception as error:  # a refusal is an answer; hanging is the fault
                cancelled.append(error)
            else:
                cancelled.append(None)

        with (contextlib.redirect_stderr(errors), mock.patch.object(threading, "excepthook", died.append),
              mock.patch.object(service, "derive_view", failing)):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "the note whose pass fails"})
            self.assertTrue(entered.wait(5), "no rebuild ran")
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "the note that lands during the failing pass"})
            canceller = threading.Thread(target=cancel, daemon=True)
            canceller.start()  # its mark is the write that landed, which the held pass does not cover
            release.set()
            self.assertTrue(waiting.wait(5), "the failed pass was not followed by another for the leftover write")
            self.assertEqual(cancelled, [])  # the held pass failed without covering the write; the cancel still waits
            self.assertEqual(len(waits), 1)
            self.assertLessEqual(waits[0], 1.0)  # the next pass runs within one interval of the failed one
            tick.set()
            self.assertIsNone(canceller.join(5))
            self.assertFalse(canceller.is_alive(), "the cancel waited for a rebuild that nothing runs")
            self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertEqual(len(cancelled), 1)  # the cancel answered, from the stored rows
        self.assertEqual([type(found.exc_value) for found in died], [OSError])  # the last failed pass: no mark left
        self.assertEqual(errors.getvalue().count("rebuild_failed OSError"), 1)  # the first, logged once

    def test_a_persistent_derive_error_causes_at_most_one_pass_per_interval(self):
        svc, sid, secret, mono, waits, _ = self.failing_service()
        starts, died = [], []

        def failing(**kwargs):
            starts.append(mono[0])
            if len(starts) < 4:
                svc._publish()  # a write lands during each of the first three passes
            raise OSError("derive failed")

        errors = io.StringIO()
        with (contextlib.redirect_stderr(errors), mock.patch.object(threading, "excepthook", died.append),
              mock.patch.object(service, "derive_view", failing)):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note whose pass keeps failing"})
            self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertEqual(len(starts), 4)  # each leftover write got a pass, and the last ran out of marks
        self.assertEqual([later - earlier >= 1.0 for earlier, later in zip(starts, starts[1:])], [True] * 3)
        self.assertEqual(len(waits), 3)
        self.assertEqual(errors.getvalue().count("rebuild_failed OSError"), 3)
        self.assertEqual([type(found.exc_value) for found in died], [OSError])
        self.assertEqual(svc._drawn, svc._marked)
        self.assertFalse(svc._rebuilding)

    def test_a_rebuild_thread_that_cannot_start_runs_the_pass_on_the_writer(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(rebuild_dispatch=None, session_poll_seconds=3600)
        sid, secret = self.started(svc)
        self.drawn(svc)
        self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertFalse(svc._rebuild_thread.is_alive())
        real_thread = threading.Thread

        class Unstartable:
            def start(self):
                raise RuntimeError("can't start new thread")

        def factory(*args, **kwargs):
            return Unstartable() if kwargs.get("name") == service.REBUILD_THREAD else real_thread(*args, **kwargs)

        with mock.patch.object(threading, "Thread", factory):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note with no thread to rebuild it"})
        self.assertIn("a note with no thread to rebuild it", json.dumps(support.published_view(svc)))
        self.assertEqual(svc._drawn, svc._marked)
        self.assertFalse(svc._rebuilding)

    def test_a_rebuild_thread_that_cannot_start_and_a_failing_derive_do_not_fail_the_write_that_released_the_lock(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(rebuild_dispatch=None, session_poll_seconds=3600)
        sid, secret = self.started(svc)
        self.drawn(svc)
        self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertFalse(svc._rebuild_thread.is_alive())
        real_thread = threading.Thread

        class Unstartable:
            def start(self):
                raise RuntimeError("can't start new thread")

        def factory(*args, **kwargs):
            return Unstartable() if kwargs.get("name") == service.REBUILD_THREAD else real_thread(*args, **kwargs)

        def failing(**kwargs):
            raise OSError("derive failed")

        errors = io.StringIO()
        with (contextlib.redirect_stderr(errors), mock.patch.object(threading, "Thread", factory),
              mock.patch.object(service, "derive_view", failing)):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note whose inline pass fails"})  # answers, no raise
        self.assertEqual(errors.getvalue().count("rebuild_failed OSError"), 1)
        self.assertFalse(svc._rebuilding)
        self.assertGreaterEqual(svc._drawn, svc._marked)

    def test_a_service_hands_out_no_request_an_empty_view_while_its_first_pass_is_deferred(self):
        deferred = []
        svc = self.start(rebuild_dispatch=deferred.append)
        self.assertEqual(deferred, [])  # the first view is built before the service answers, not handed to a thread
        self.assertNotEqual(svc.view_bytes, b"")
        self.assertGreaterEqual(svc.version, 1)
        self.assertGreaterEqual(svc._drawn, 1)
        json.loads(svc.view_bytes)

    def drawn(self, svc):
        """Wait until the published view covers every write marked so far."""
        support.wait_drawn(svc, 5)

    def test_recap_notices_and_an_empty_inbox_answer_within_a_second_while_the_view_rebuilds(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start()
        sid, secret = self.started(svc)
        notice_id = svc.post_notice(sid, secret, HEADS_UP)
        for message in svc.read_inbox(sid, secret, confirms=True):  # the brief's approval is unread until it is read
            svc.confirm_read(sid, secret, message["id"])
        body = json.dumps({"sprint_id": sid, "secret": secret}).encode()
        rebuilding, answered, stop = threading.Event(), threading.Event(), threading.Event()
        derived = threading.Event()  # set once the patched derive has returned

        def slow(**kwargs):
            rebuilding.set()
            answered.wait()  # the rebuild lasts until the three reads have been answered
            try:
                return real_derive(**kwargs)
            finally:
                derived.set()

        def publish():
            while not stop.is_set():
                with svc._ingest:
                    svc._publish(cause="due")

        real_derive = service.derive_view
        with mock.patch.object(service, "derive_view", slow):
            publisher = threading.Thread(target=publish)
            publisher.start()
            try:
                self.assertTrue(rebuilding.wait(5))
                answers = {}
                for path in (service.RECAP_PATH, service.NOTICES_PATH, service.INBOX_PATH):
                    status, _, answer = support.post_page(svc.address, path, JSON, body)
                    # answered with the rebuild still deriving, outside `_ingest` (ADR-console-125)
                    answers[path] = (status, json.loads(answer), svc._ingest.locked(), derived.is_set())
            finally:
                stop.set()
                answered.set()
                publisher.join()
        for path, (status, _, locked, returned) in answers.items():
            self.assertEqual(status, 200, path)
            self.assertFalse(locked, path)
            self.assertFalse(returned, path)
        self.assertEqual(answers[service.RECAP_PATH][1]["sprint_id"], sid)
        self.assertEqual(answers[service.RECAP_PATH][1]["unread"], 0)
        self.assertEqual([entry["id"] for entry in answers[service.NOTICES_PATH][1]["notices"]],
                         [notice_id])
        self.assertEqual(answers[service.INBOX_PATH][1], {"messages": []})


class PassPartsLineTest(unittest.TestCase):
    def test_a_group_with_no_parts_reads_dash_at_zero_and_its_rest_when_seconds_are_left(self):
        line = request_timing.pass_parts_line(10, {}, 0.0, {"plan": 1.0}, 1.5, {}, 3.25, 0.0, 0)
        # A dash for the outside group here would hide its 3.25 processor seconds (AC3).
        self.assertEqual(line, "console: passes_cpu 1970-01-01T10 draw - plan plan=1.00,rest=0.50 outside rest=3.25 meter 0.00 timings 0")


class PlanCpuLineTest(unittest.TestCase):
    def test_the_plan_line_names_halves_keys_endings_and_its_cost(self):
        tally = request_timing.PlanTally()
        tally.add_plan("first", 1.0, 0.5, meter=0.01, timings=4)
        tally.add_plan("first", 0.25, 0.25, meter=0.02, timings=4)
        tally.add_plan("second", 2.0, 1.0, meter=0.03, timings=4)
        for ending in ("signature", "first_key", "drew"):
            tally.end(ending)
        self.assertEqual(request_timing.plan_cpu_line(10, tally),
                         "console: plan_cpu 1970-01-01T10 gather=3.25 pack=1.75 first=2.00/2 second=3.00/1"
                         " drew=1 first_key=1 signature=1 meter 0.06 timings 12")
        # Merging a pass's tally into the hour's adds every figure; the merged-in tally is left as it was.
        hour = request_timing.PlanTally()
        hour.merge(tally)
        hour.merge(tally)
        self.assertEqual(request_timing.plan_cpu_line(10, hour),
                         "console: plan_cpu 1970-01-01T10 gather=6.50 pack=3.50 first=4.00/4 second=6.00/2"
                         " drew=2 first_key=2 signature=2 meter 0.12 timings 24")
        self.assertEqual(request_timing.plan_cpu_line(10, request_timing.PlanTally()),
                         "console: plan_cpu 1970-01-01T10 gather=0.00 pack=0.00 first=0.00/0 second=0.00/0"
                         " drew=0 first_key=0 signature=0 meter 0.00 timings 0")
