"""The console rebuilds the page only when its inputs changed, and once a poll round for its clock texts (#2473).

Run: just agent-workflow-tests
"""
import contextlib
import dataclasses
import datetime
import hashlib
import http.client
import io
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from agent_tools.console import card_entries, engine_runs, guest, held_checks, hours_keep, movement, peer, service, signin, spend, suite_time, view
from agent_tools.console.event_log import (
    GOAL_STATED, PROJECT_QUESTION_ANSWERED, PROJECT_QUESTION_ASKED, SHARING_COLLEAGUE, SHARING_TAILNET, EventLog)

from . import console_test_support as support
from . import test_console_engine_runs as engine_runs_test
from .test_console_briefs import GOAL_TEXT
from .test_console_sprints import HEADS_UP, PARTS
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log
ROUNDS = 3
MINUTE = 60
HOOK_MS = 1_794_000_000_000
IDLE_STEPS = ("poll_sessions", "poll_deliveries", "poll_engine_runs")
CAUSES = (*IDLE_STEPS, "hook", "due")
RESET = 4_000_000_000
COLLEAGUE = "colleague@example.invalid"
# Read by a plan and no input: set once at construction (the guest server's presence is a member of the signature itself),
# or the pass's own bookkeeping that releasing `_ingest` reads.
FIXED = frozenset({"_guest_server", "_guest_socket_path", "_holding", "_host_name", "_launcher", "_nudger", "_revive_since_ms",
                   "_ingest", "_stale", "_marked", "_drawn"})


class MovingHealth(dict):
    """A health map whose membership test moves the processor clock `thread` by `seconds`, counting the tests in `tested`.

    `derive_view` tests it for each registered project, in its `progress` section and nowhere else."""

    thread, seconds, tested = [0.0], 0.0, [0]

    def __contains__(self, key):
        self.tested[0] += 1
        self.thread[0] += self.seconds
        return super().__contains__(key)


def without_held(lines):
    """The lines with the trailing ` held <digits>` and the ` cpu ...` fields after it removed; each must end in them (the byte
    count and the processor seconds depend on the interpreter and the machine)."""
    stripped = [re.fullmatch(r"(.*) held \d+(?: cpu process=\d+\.\d\d inside=\d+\.\d\d plan=\d+\.\d\d draw=\d+\.\d\d write=\d+\.\d\d rest=\d+\.\d\d reads=\d+ at_bound=\d+ read_cpu=\d+\.\d\d)?", line)
                for line in lines]
    assert all(stripped), lines
    return [match.group(1) for match in stripped]


def reading(utilization, session_id="ses-1"):
    return json.dumps({"http_status": 200, "status": "allowed", "reset": RESET, "binding": "7d", "claim": "seven_day",
                       "account": "acc-1", "session_id": session_id,
                       "windows": {"7d": {"status": "allowed", "utilization": utilization, "reset": RESET}}}).encode()


def rebuilt(svc):
    return {cause: svc._rebuild_tally.get(cause, [0, 0.0])[0] for cause in CAUSES}


SHARED_STATUS = {"Self": {"DNSName": "desk.invented-tailnet.ts.net.", "TailscaleIPs": ["100.64.0.1"]}}


def shared_rows(sessions):
    """The log rows of a shared service with `COLLEAGUE` listed for owner/p01 and two answered threads there, the owner's `q-owner` and
    the colleague's `q-guest`, each on the session `sessions` names for its question id."""
    rows = [(SHARING_TAILNET, None, {"shared": True}),  # a shared service, so the plan builds its guests' members
            (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": ["owner/p01"]})]
    for question_id, by in (("q-owner", None), ("q-guest", COLLEAGUE)):
        rows += [(PROJECT_QUESTION_ASKED, "owner/p01", {
                     "question_id": question_id, "question": f"what does {question_id} ask?", "session_id": sessions[question_id],
                     **({"by": by} if by else {})}),
                 (PROJECT_QUESTION_ANSWERED, "owner/p01", {
                     "question_id": question_id, "outcome": "answered", "answer": f"Answer: {question_id} says it builds."})]
    return rows


class IdleRebuildTest(Case):
    def shared_service(self, **kwargs):
        """A shared service with `COLLEAGUE` listed for owner/p01 and two answered threads there in its log: the owner's and the colleague's (#2625).

        The colleague's asked row carries `by`; both rows name a session whose spend the service reads, so the owner's thread
        carries a `spend_text` and the colleague's must not.
        """
        support.write_registry(self.registry, support.entries(2))
        self.store.parent.mkdir(parents=True, exist_ok=True)
        log = EventLog(self.store)
        rows = shared_rows({"q-owner": "s-owner", "q-guest": "s-guest"})
        log.append(rows)
        log.close()
        status = SHARED_STATUS
        svc = self.start(guest_socket=support.guest_socket_path(self), status_reader=lambda: status,
                         serve_seconds=3600, session_poll_seconds=3600, prober=lambda probe: None, **kwargs)
        svc.poll_serve()
        tokens = spend.Tokens(input=1000).wire() | {"dollars": 0.5}
        svc._spend_view = {"approximate": False, "days": [
            {"day": "2026-01-01", "session": {"s-owner": tokens, "s-guest": tokens}, "project": {}, "project_items": {}}]}
        return svc

    def guests_threads(self, svc):
        """The question threads of owner/p01 in the owner's view and in the colleague's published view, by first question id."""
        def of(document):
            entries = [project for entry in document["entries"]
                       for project in (entry["projects"] if entry["type"] == "quiet_group" else [entry])]
            (found,) = [entry for entry in entries if entry.get("project_id") == "owner/p01"]
            threads = (found.get("questions") or {}).get("threads", [])
            return {thread["questions"][0]["id"]: thread["questions"][0] for thread in threads}
        support.wait_drawn(svc)
        return of(json.loads(svc.view_bytes)), of(json.loads(svc.guest_view_bytes(COLLEAGUE)))

    def test_idle_poll_rounds_and_an_unchanged_hook_do_not_rebuild_the_view(self):
        support.write_registry(self.registry, support.entries(2))
        now = [time.time() + 5]  # after the goal's stated time, which the log takes from its own clock
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600)
        svc.state_goal("owner/p01", GOAL_TEXT)
        for _ in range(2):  # the first readings are changes, and a choice noted after one is seen by the next
            for step in IDLE_STEPS:
                getattr(svc, step)()
        version, before = svc.version, rebuilt(svc)
        for _ in range(ROUNDS):
            for step in IDLE_STEPS:
                getattr(svc, step)()
            svc.poll_due()  # the clock is short of the view's due: the round marks nothing
        with mock.patch.object(svc, "_fold"):  # a hook whose row changes nothing the view is derived from
            svc.ingest_hook(support.hook_body("other notification"), received_ms=HOOK_MS)
        after = rebuilt(svc)
        self.assertEqual({cause: after[cause] - before[cause] for cause in CAUSES},
                         dict.fromkeys(CAUSES, 0))
        self.assertEqual(svc.version, version)
        self.assertIn("goal set just now", json.dumps(support.published_view(svc)))
        now[0] += MINUTE
        svc.poll_due()
        self.assertIn("goal set 1 min ago", json.dumps(support.published_view(svc)))
        self.assertEqual((svc.version, rebuilt(svc)["due"]), (version + 1, 1))
        svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
        self.assertEqual(rebuilt(svc)["hook"], after["hook"] + 1)  # a hook that changes a session still rebuilds

    def test_with_a_reader_connected_and_no_write_no_pass_runs_over_a_stretch_of_clock_until_the_view_is_due(self):
        support.write_registry(self.registry, support.entries(2))
        now = [time.time() + 5]  # after the goal's stated time, which the log takes from its own clock
        poll = 30
        svc = self.start(clock=lambda: now[0], session_poll_seconds=poll, verify_signature=False)
        svc.open_reader()
        svc.state_goal("owner/p01", GOAL_TEXT)
        for _ in range(2):  # the first readings are changes, and a choice noted after one is seen by the next
            for step in IDLE_STEPS:
                getattr(svc, step)()
        passes = lambda: sum(count for count, _ in svc._rebuild_tally.values())  # noqa: E731
        due, start = svc._due_ms, now[0]
        self.assertTrue(start * 1000 < due <= (start + MINUTE) * 1000, "the goal's age text names the minute it changes at")
        version, before = svc.version, passes()
        self.assertIn("goal set just now", json.dumps(support.published_view(svc)))
        with mock.patch.object(service, "derive_view", wraps=service.derive_view) as derives:
            for round_ in range(1, 21):  # twenty poll rounds that end before the view is due
                now[0] = start + (due / 1000 - start) * round_ / 21
                for step in (*IDLE_STEPS, "poll_due"):
                    getattr(svc, step)()
                self.assertEqual((passes(), derives.call_count, svc.version), (before, 0, version), f"round {round_}")
            now[0] = (due + 0.5) / 1000  # the clock reaches the due instant
            for step in (*IDLE_STEPS, "poll_due"):
                getattr(svc, step)()
            self.assertEqual((passes(), svc.version), (before + 1, version + 1))
            self.assertEqual(svc._rebuild_tally["due"][0], 1)
            self.assertGreater(derives.call_count, 0)
            self.assertIn("goal set 1 min ago", json.dumps(support.published_view(svc)))
            self.assertEqual(svc._drawn, svc._marked)
            after, version, derived = passes(), svc.version, derives.call_count
            later = svc._due_ms
            self.assertGreater(later, due)
            now[0] = (later + 0.5) / 1000  # the next reading is due, and its pass fails
            with mock.patch.object(service, "derive_view", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
                svc.poll_due()
            self.assertEqual(svc.version, version)
            failed = svc._due_ms
            self.assertEqual(failed, int(now[0] * 1000) + poll * 1000)  # retried one poll period later, with no write
            for step in range(1, poll):
                now[0] += 1
                svc.poll_due()
                self.assertEqual(svc.version, version, f"{step} s after the failure")
            now[0] += 1
            svc.poll_due()
            self.assertEqual(svc.version, version + 1)
            self.assertIn("goal set 2 min ago", json.dumps(support.published_view(svc)))
            self.assertEqual(svc._drawn, svc._marked)

    def test_with_equal_inputs_a_full_pass_runs_once_the_floor_has_passed_and_not_before(self):
        support.write_registry(self.registry, support.entries(2))
        now = [1_800_000_000.0]  # no sprint: the view names no instant of its own within the floor
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False)
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._host_name = "renamed-host"  # an input the compare misses (set once at construction, no member of VIEW_INPUTS): the floor draws it
        planned = svc._last_rebuild[1]  # the clock of the last pass that planned
        floor = planned + service.FULL_PASS_FLOOR_SECONDS
        version = svc.version
        with mock.patch.object(service, "derive_view", wraps=service.derive_view) as derives:
            for at in (planned + 1, floor - 1, floor - 0.001):  # rounds just before the floor
                now[0] = at
                for step in (*IDLE_STEPS, "poll_due"):
                    getattr(svc, step)()
                self.assertEqual((derives.call_count, svc.version), (0, version), f"at {at - planned} s")
            now[0] = floor  # the round at the floor
            for step in (*IDLE_STEPS, "poll_due"):
                getattr(svc, step)()
            self.assertGreater(derives.call_count, 0)
            self.assertEqual((svc.version, svc._rebuild_tally["due"][0]), (version + 1, 1))
            self.assertEqual(svc._drawn, svc._marked)

    def test_repeated_passes_over_equal_inputs_read_and_derive_nothing(self):
        now = [time.time() + 5]
        svc = self.shared_service(clock=lambda: now[0], verify_signature=False)  # verifying plans too
        svc.open_reader()
        svc.state_goal("owner/p01", GOAL_TEXT)
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        owner, colleague = self.guests_threads(svc)  # a guest's view carries their own thread, not the owner's (#2625, ADR-console-107)
        self.assertEqual(sorted(owner), ["q-guest", "q-owner"])
        self.assertIsNotNone(owner["q-owner"]["spend_text"])
        self.assertEqual(sorted(colleague), ["q-guest"])
        self.assertIsNone(colleague["q-guest"]["spend_text"])
        self.assertNotIn("q-owner", json.dumps(json.loads(svc.guest_view_bytes(COLLEAGUE))))
        version, marked = svc.version, svc._marked
        with mock.patch.object(svc, "_view_inputs", wraps=svc._view_inputs) as inputs, \
                mock.patch.object(service, "derive_view", wraps=service.derive_view) as derives:
            for _ in range(ROUNDS):
                for step in IDLE_STEPS:
                    getattr(svc, step)()
            self.assertGreater(svc._marked, marked)  # every round marked the view, and each pass was drawn
            self.assertEqual(svc._drawn, svc._marked)
            self.assertEqual((inputs.call_count, derives.call_count, svc.version), (0, 0, version))
            svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)  # a changed reading derives once
            pass_derives = 2  # one pass derives the owner's view and the one listed colleague's
            self.assertEqual(derives.call_count, pass_derives)
            self.assertGreater(inputs.call_count, 0)
            derived = derives.call_count
            with svc._ingest:  # a new answered question of the colleague's derives once and shows in their view
                svc._apply(svc.log.append([
                    (PROJECT_QUESTION_ASKED, "owner/p01", {"question_id": "q-new", "question": "and now?", "by": COLLEAGUE}),
                    (PROJECT_QUESTION_ANSWERED, "owner/p01", {"question_id": "q-new", "outcome": "answered", "answer": "Answer: now."})]))
            support.wait_drawn(svc)
            self.assertEqual(derives.call_count, derived + pass_derives)
        self.assertGreater(svc.version, version)
        self.assertEqual(sorted(self.guests_threads(svc)[1]), ["q-guest", "q-new"])

    def test_a_verifying_service_raises_when_an_input_changed_in_place_and_the_signature_missed_it(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(session_poll_seconds=3600)
        svc.open_reader()
        sprint_id = svc.state_goal("owner/p01", GOAL_TEXT)
        for step in IDLE_STEPS:
            getattr(svc, step)()
        svc._sprints[sprint_id] = dataclasses.replace(svc._sprints[sprint_id], goal="a goal changed in place")  # the same dict object
        with self.assertRaises(service.SignatureMissed):
            svc.poll_deliveries()
        self.assertEqual(len(svc.signature_misses), 1)
        svc.signature_misses.clear()  # this test is the miss the cleanup would fail on

    def test_a_change_of_only_the_spend_state_is_a_pass_that_shows_it(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(session_poll_seconds=3600)  # verifying: a pass the signature skips is compared with the full key
        svc.open_reader()
        svc.state_goal("owner/p01", GOAL_TEXT)
        for step in IDLE_STEPS:
            getattr(svc, step)()
        self.assertEqual(support.published_view(svc)["spend_state"], "reading")
        version = svc.version
        svc._spend_state = "unreadable"  # no other input changes (#2606)
        svc.poll_deliveries()
        self.assertEqual(support.published_view(svc)["spend_state"], "unreadable")
        self.assertGreater(svc.version, version)
        self.assertEqual(svc.signature_misses, [])

    def test_every_attribute_the_plan_reads_is_a_declared_view_input(self):
        svc = self.shared_service()  # with the colleague's own thread in the log, so the guest's scoping runs in the plan (#2625)
        svc.state_goal("owner/p01", GOAL_TEXT)
        read, tracing = set(), [False]
        real = service.ConsoleService.__getattribute__

        def trace(self, name):
            if tracing[0]:
                read.add(name)
            return real(self, name)

        with mock.patch.object(service.ConsoleService, "__getattribute__", trace):
            tracing[0] = True
            try:
                with svc._ingest:
                    plan = svc._plan(True, time.time())
            finally:
                tracing[0] = False
        self.assertEqual([login for login, *_ in plan.guests], [COLLEAGUE])
        (guest_inputs,) = [inputs for login, inputs, *_ in plan.guests if login == COLLEAGUE]
        self.assertEqual([q.question_id for q in guest_inputs["project_questions"]["owner/p01"]], ["q-guest"])
        state = {name for name in read if name in vars(svc) and not callable(vars(svc)[name])}
        self.assertEqual(sorted(state - set(service.VIEW_INPUTS) - FIXED), [])

    def test_under_continuous_writes_each_pass_starts_no_sooner_than_the_interval_after_the_last_one_ended(self):
        support.write_registry(self.registry, support.entries(2))
        mono, waits, starts, ends = [0.0], [], [], []
        pass_seconds = 1.7  # the measured pass cost (ADR-console-126)

        def wait(seconds):
            waits.append(seconds)
            mono[0] += seconds

        svc = self.start(rebuild_dispatch=None, rebuild_interval=service.REBUILD_INTERVAL_SECONDS,
                         monotonic=lambda: mono[0], rebuild_wait=wait, session_poll_seconds=3600)
        mono[0] += 10.0  # long after the startup passes, so the first pass is due at once
        waits.clear()
        real_derive = service.derive_view

        def seam(**kwargs):
            starts.append(mono[0])
            mono[0] += pass_seconds
            ends.append(mono[0])
            if len(starts) < 4:  # a write lands during each of the first three passes
                svc.ingest_hook(support.hook_body("session start", session_id=f"ses-{len(starts)}"), received_ms=HOOK_MS)
            return real_derive(**kwargs)

        with mock.patch.object(service, "derive_view", seam):
            svc.ingest_hook(support.hook_body("session start", session_id="ses-0"), received_ms=HOOK_MS)
            self.assertIsNone(svc._rebuild_thread.join(5))
        self.assertEqual(service.REBUILD_INTERVAL_SECONDS, 1.5)
        self.assertEqual(len(starts), 4)
        self.assertEqual(waits, [service.REBUILD_INTERVAL_SECONDS] * 3)  # the full interval after each pass's end
        gaps = [later - earlier for earlier, later in zip(ends, starts[1:])]
        self.assertTrue(all(gap >= service.REBUILD_INTERVAL_SECONDS - 1e-9 for gap in gaps), gaps)
        self.assertEqual(svc._drawn, svc._marked)

    def test_a_repeated_account_reading_does_not_rebuild_and_a_changed_one_does(self):
        support.write_registry(self.registry, support.entries(2))
        work = self.store.parents[2] / "accounts/profiles/work"
        support.write_session(work / "sessions", pid=os.getpid(), session_id="ses-1",
                              cwd=str(self.store.parents[2]), status="busy")
        (work / ".credentials.json").write_text("cred-secret")
        svc = self.start(session_dirs=[work / "sessions"], profile_dirs=[work], session_poll_seconds=3600)
        self.assertEqual(len(svc.ingest_reading(reading(0.42))), 1)
        self.assertEqual(support.published_view(svc)["capacity"]["profiles"][0]["week_left"], 58)
        held = svc._capacity.readings["work"]
        version, marked, writes = svc.version, svc._marked, rebuilt_writes(svc)
        self.assertEqual(len(svc.ingest_reading(reading(0.42))), 1)  # stored and folded, not drawn again
        self.assertGreater(svc._capacity.readings["work"].seq, held.seq)
        self.assertEqual((svc.version, svc._marked, rebuilt_writes(svc)), (version, marked, writes))
        self.assertEqual(svc._drawn, svc._marked)
        for session_id in ("ses-2", "ses-1"):  # one account's sessions alternate equal readings (#2553)
            held = svc._capacity.readings["work"]
            self.assertEqual(len(svc.ingest_reading(reading(0.42, session_id))), 1)
            self.assertGreater(svc._capacity.readings["work"].seq, held.seq)  # still stored and folded
            self.assertEqual(svc._capacity.readings["work"].session_id, session_id)
            self.assertEqual((svc.version, svc._marked, rebuilt_writes(svc)), (version, marked, writes))
        svc.ingest_reading(reading(0.43))
        self.assertEqual((svc._marked, rebuilt_writes(svc)), (marked + 1, writes + 1))
        self.assertEqual(svc._drawn, svc._marked)
        self.assertGreater(svc.version, version)
        self.assertEqual(support.published_view(svc)["capacity"]["profiles"][0]["week_left"], 57)

    def work_profile(self):
        support.write_registry(self.registry, support.entries(2))
        work = self.store.parents[2] / "accounts/profiles/work"
        support.write_session(work / "sessions", pid=os.getpid(), session_id="ses-1",
                              cwd=str(self.store.parents[2]), status="busy")
        (work / ".credentials.json").write_text("cred-secret")
        return work

    def test_a_reading_with_the_same_figures_a_later_time_and_another_session_asks_for_no_pass_and_the_floor_draws_its_age(self):
        work = self.work_profile()
        now, logged = [time.time()], ["2026-12-10T10:00:00.000000+00:00"]  # only the log's time moves, until the floor
        svc = self.start(clock=lambda: now[0], log_clock=lambda: logged[0], session_dirs=[work / "sessions"],
                         profile_dirs=[work], session_poll_seconds=3600)  # verify_signature stays on
        svc.ingest_reading(reading(0.42))
        for step in IDLE_STEPS:
            getattr(svc, step)()
        read_at = lambda: [p for p in support.published_view(svc)["capacity"]["profiles"] if p["profile"] == "work"][0]["read_at"]  # noqa: E731
        self.assertEqual(read_at(), "2026-12-10T10:00:00.000000+00:00")
        version, marked = svc.version, svc._marked
        logged[0] = "2026-12-10T10:00:07.000000+00:00"
        svc.ingest_reading(reading(0.42, "ses-2"))  # the same figures, later in time, from another session
        self.assertEqual((svc.version, svc._marked), (version, marked))
        with mock.patch.object(svc, "_plan", wraps=svc._plan) as plans, \
                mock.patch.object(svc, "_check_signature", wraps=svc._check_signature) as checks, \
                mock.patch.object(service, "derive_view", wraps=service.derive_view) as derives:
            svc.poll_sessions()  # an unforced mark
            # verify_signature plans once itself, in the check; the pass plans for no key compare and no derive
            self.assertEqual((checks.call_count, plans.call_count - checks.call_count, derives.call_count), (1, 0, 0))
        self.assertEqual((svc.version, svc.signature_misses), (version, []))
        self.assertEqual(read_at(), "2026-12-10T10:00:00.000000+00:00")
        self.assertEqual(svc._drawn, svc._marked)
        now[0] += service.FULL_PASS_FLOOR_SECONDS + 1
        svc.poll_due()  # the poll round at the floor
        self.assertEqual(read_at(), "2026-12-10T10:00:07.000000+00:00")
        self.assertGreater(svc.version, version)

    def test_a_repeat_reading_taken_after_a_sign_in_boundary_is_drawn_at_once_not_at_the_floor(self):
        """The quiet compare keeps every seq comparison the page makes: a reading below the profile's `account_seq` is not
        counted, a repeat of its figures above it is, and the row must not wait for the floor to say so (#2701)."""
        work = self.work_profile()
        svc = self.start(clock=lambda: time.time(), session_dirs=[work / "sessions"], profile_dirs=[work],
                         session_poll_seconds=3600)  # verify_signature stays on
        entry = lambda: [p for p in support.published_view(svc)["capacity"]["profiles"] if p["profile"] == "work"][0]  # noqa: E731
        svc.ingest_reading(reading(0.42))
        for step in IDLE_STEPS:
            getattr(svc, step)()
        self.assertEqual((entry()["state"], entry()["week_left"]), ("ok", 58))
        held = svc._capacity.readings["work"].seq
        with svc._ingest:  # the profile signs out and in to the same account: the reading held is below the new boundary
            svc._signins = {"work": signin.SignIn("signed_in", None, "2026-12-10T10:00:00+00:00", True, "acc-1", account_seq=held)}
        svc._publish(cause="poll_sessions")
        self.assertEqual(entry()["state"], "unknown")
        svc.ingest_reading(reading(0.42, "ses-2"))  # the same figures, above the boundary
        self.assertGreater(svc._capacity.readings["work"].seq, held)
        svc.poll_sessions()  # an unforced mark, no floor
        self.assertEqual((entry()["state"], entry()["week_left"]), ("ok", 58))
        self.assertEqual(svc.signature_misses, [])

    def test_a_reading_whose_figure_changes_by_one_step_asks_for_a_pass_at_once(self):
        work = self.work_profile()
        logged = ["2026-12-10T10:00:00.000000+00:00"]
        now = time.time()
        svc = self.start(clock=lambda: now, log_clock=lambda: logged[0], session_dirs=[work / "sessions"],
                         profile_dirs=[work], session_poll_seconds=3600)
        base = {"http_status": 200, "status": "allowed", "reset": RESET, "binding": "7d", "claim": "seven_day",
                "account": "acc-1", "session_id": "ses-1",
                "windows": {"5h": {"status": "allowed", "utilization": 0.30, "reset": RESET - 1000},
                            "7d": {"status": "allowed", "utilization": 0.42, "reset": RESET}}}

        def with_window(name, **change):
            return {"windows": {**base["windows"], name: {**base["windows"][name], **change}}}

        def entry():
            return [p for p in support.published_view(svc)["capacity"]["profiles"] if p["profile"] == "work"][0]

        iso = lambda seconds: datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat()  # noqa: E731
        steps = {  # figure: (the report with it one step on, what the page shows of it; {} where it shows nothing)
            "account": ({"account": "acc-2"}, {}),
            "http_status": ({"http_status": 201}, {}),
            "status": ({"status": "rejected"}, {"state": "out"}),
            "reset": ({"reset": RESET - 1}, {"next_reset": iso(RESET - 1000)}),
            "binding": ({"binding": "5h"}, {}),
            "claim": ({"claim": "five_hour"}, {}),
            "5h status": (with_window("5h", status="rejected"), {"state": "out"}),
            "5h utilization": (with_window("5h", utilization=0.31), {"five_hour_left": 69}),
            "5h reset": (with_window("5h", reset=RESET - 999), {"five_hour_reset": iso(RESET - 999)}),
            "7d status": (with_window("7d", status="rejected"), {"state": "out"}),
            "7d utilization": (with_window("7d", utilization=0.43), {"week_left": 57}),
            "7d reset": (with_window("7d", reset=RESET + 1), {"week_reset": iso(RESET + 1)}),
        }
        logged[0] = "2026-12-10T10:00:01.000000+00:00"
        svc.ingest_reading(json.dumps(base).encode())
        self.assertEqual((entry()["week_left"], entry()["five_hour_left"]), (58, 70))
        for figure, (change, shown) in steps.items():
            with self.subTest(figure):
                logged[0] = f"2026-12-10T10:00:{10 + list(steps).index(figure):02d}.000000+00:00"
                before = svc.version
                svc.ingest_reading(json.dumps({**base, **change}).encode())  # the mark the reading makes, unforced
                self.assertGreater(svc.version, before)  # a pass ran and published
                self.assertEqual(svc._drawn, svc._marked)
                self.assertEqual(entry()["read_at"], logged[0])  # the page is drawn from this reading
                self.assertEqual({name: entry()[name] for name in shown}, shown)
                logged[0] = "2026-12-10T10:00:09.000000+00:00"
                svc.ingest_reading(json.dumps(base).encode())  # back to the base figures for the next one
                self.assertEqual((entry()["week_left"], entry()["five_hour_left"], entry()["state"]), (58, 70, "ok"))

    def test_with_no_reader_stored_changes_cause_no_pass_and_the_first_reader_gets_one_rebuilt_for_it(self):
        support.write_registry(self.registry, support.entries(2))
        work = self.store.parents[2] / "accounts/profiles/work"
        support.write_session(work / "sessions", pid=os.getpid(), session_id="ses-1",
                              cwd=str(self.store.parents[2]), status="busy")
        (work / ".credentials.json").write_text("cred-secret")
        now = [time.time()]
        svc = self.start(standing_reader=False, rebuild_dispatch=lambda job: job(), clock=lambda: now[0],  # no `settle_writes`: it is a waiter and would ask
                         session_dirs=[work / "sessions"], profile_dirs=[work], session_poll_seconds=3600)
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        svc.need_view()  # one pass for the sprint, which names the instant its age text next changes
        passes = lambda: sum(count for count, _ in svc._rebuild_tally.values())  # noqa: E731
        before, version, marked = passes(), svc.version, svc._marked
        svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note nobody has looked at"})
        svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
        svc.ingest_reading(reading(0.42))
        for step in IDLE_STEPS:
            getattr(svc, step)()
        self.assertIsNotNone(svc._due_ms)
        now[0] = svc._due_ms / 1000 + 1  # the clock reaches the view's due: the mark is forced, and still waits for a reader
        svc.poll_due()
        self.assertGreater(svc._marked, marked)
        self.assertEqual((passes(), svc.version), (before, version))
        self.assertLess(svc._drawn, svc._marked)
        status, _, body = support.get_page(svc.address, "/api/state")  # the first reader gets one pass, with every change
        self.assertEqual(status, 200)
        self.assertEqual(passes(), before + 1)
        self.assertEqual(svc._drawn, svc._marked)
        view = json.loads(body)
        self.assertIn("a note nobody has looked at", json.dumps(view))
        self.assertEqual(view["capacity"]["profiles"][0]["week_left"], 58)
        marked = svc._marked
        svc.post_notice(sid, secret, {**HEADS_UP, "text": "a second note nobody has looked at"})
        self.assertEqual((passes(), svc._drawn < svc._marked), (before + 1, True))  # a read does not stay a reader
        connection = http.client.HTTPConnection(*svc.address, timeout=5)
        connection.request("GET", "/api/stream")
        response = connection.getresponse()
        self.assertEqual(passes(), before + 2)  # the stream's first frame is drawn from every stored change
        self.assertIn("a second note nobody has looked at", response.fp.readline().decode() + response.fp.readline().decode())
        self.assertEqual(svc._readers, 1)
        for number in range(3):  # with a stream open, each change causes a pass again
            svc.ingest_hook(support.hook_body("session start", session_id=f"open-{number}"), received_ms=HOOK_MS)
            support.wait_drawn(svc)
            self.assertEqual(passes(), before + 3 + number)
        response.close()
        connection.close()
        for number in range(10):  # the stream's count is released once a write to the closed connection fails
            if svc._readers == 0:
                break
            svc.ingest_hook(support.hook_body("session start", session_id=f"closed-{number}"), received_ms=HOOK_MS)
            support.wait_until(lambda: svc._drawn >= svc._marked or svc._readers == 0)  # the stream may leave before the pass
        self.assertEqual(svc._readers, 0)
        settled = passes()
        svc.ingest_hook(support.hook_body("session start", session_id="after"), received_ms=HOOK_MS)
        self.assertEqual(passes(), settled)
        self.assertLess(svc._drawn, svc._marked)

    def test_a_state_read_answers_within_its_bound_from_the_published_view_when_the_pass_it_asked_for_is_held(self):
        support.write_registry(self.registry, support.entries(2))
        held = []
        svc = self.start(standing_reader=False, rebuild_dispatch=held.append, state_wait=0.2, session_poll_seconds=3600)
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        held.clear()
        svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note the pass has not drawn"})
        started, errors = time.monotonic(), io.StringIO()
        with contextlib.redirect_stderr(errors):
            status, _, body = support.get_page(svc.address, "/api/state")  # the pass is handed out and never runs
        self.assertEqual(status, 200)
        self.assertLess(time.monotonic() - started, 4)  # the callers of this route time out at 5 s
        self.assertIn("console: view_wait_expired 0.2", errors.getvalue())  # the bound passing is said, not silent
        self.assertEqual(len(held), 1)
        self.assertNotIn("a note the pass has not drawn", body.decode())
        self.assertLess(svc._drawn, svc._marked)
        held[0]()  # the pass the read asked for runs on, and the next read has it
        status, _, body = support.get_page(svc.address, "/api/state")
        self.assertIn("a note the pass has not drawn", body.decode())

    def test_with_no_reader_a_registration_cancel_asks_for_the_page_and_a_failed_pass_does_not_hold_a_state_read(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(standing_reader=False, rebuild_dispatch=None, session_poll_seconds=3600)
        passes = lambda: sum(count for count, _ in svc._rebuild_tally.values())  # noqa: E731
        before = passes()
        svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
        self.assertEqual((passes(), svc._drawn < svc._marked), (before, True))
        with self.assertRaises(service.sprints.Refused):  # nothing is registering, and the answer is read from a drawn page
            svc.cancel_registration("owner/p00")
        self.assertEqual(svc._drawn, svc._marked)
        support.wait_until(lambda: passes() == before + 1)
        svc.ingest_hook(support.hook_body("session start", session_id="again"), received_ms=HOOK_MS)
        with mock.patch.object(service, "derive_view", side_effect=RuntimeError("derive broke")), \
                mock.patch("threading.excepthook"):
            status, _, _ = support.get_page(svc.address, "/api/state")  # the failed pass releases the read
            self.assertEqual(status, 200)
            svc._rebuild_thread.join(5)
        self.assertEqual(svc._drawn, svc._marked)

    def test_a_stream_and_a_registration_cancel_whose_pass_does_not_come_end_their_wait_at_the_bound_and_say_so(self):
        support.write_registry(self.registry, support.entries(2))
        held = []
        svc = self.start(standing_reader=False, rebuild_dispatch=held.append, view_wait=0.1, session_poll_seconds=3600)
        svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
        held.clear()
        svc.ingest_hook(support.hook_body("session start", session_id="again"), received_ms=HOOK_MS)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            with self.assertRaises(service.sprints.Refused) as refused:  # the card it would read is not drawn from the writes
                svc.cancel_registration("owner/p00")
            self.assertEqual(str(refused.exception), service.VIEW_NOT_DRAWN)
            connection = http.client.HTTPConnection(*svc.address, timeout=5)
            self.addCleanup(connection.close)
            connection.request("GET", "/api/stream")
            response = connection.getresponse()
            self.assertTrue(response.fp.readline().startswith(b"event: view"))  # the first frame is the published view
        self.assertEqual(errors.getvalue().count("console: view_wait_expired 0.1"), 2)
        self.assertEqual(svc._readers, 1)  # only the stream is a reader, and only while it is open
        response.close()

    def test_the_test_helpers_ask_for_their_pass_with_no_reader_and_fail_at_their_bound_naming_the_write(self):
        support.write_registry(self.registry, support.entries(2))
        passes = lambda svc: sum(count for count, _ in svc._rebuild_tally.values())  # noqa: E731
        svc = self.start(standing_reader=False, rebuild_dispatch=lambda job: job())
        before = passes(svc)
        svc.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
        self.assertEqual((passes(svc), svc._drawn < svc._marked), (before, True))  # no reader, no waiter: no pass
        support.published_view(svc)  # the helper is a waiter, so it asks for the pass with no reader connected
        self.assertEqual((passes(svc), svc._drawn), (before + 1, svc._marked))
        held = []
        waiting = self.start(standing_reader=False, rebuild_dispatch=held.append)
        with self.assertRaises(AssertionError) as failed:  # a pass that does not come fails at the bound, plainly
            waiting.ingest_hook(support.hook_body("session start"), received_ms=HOOK_MS)
            support.wait_drawn(waiting, 0)
        self.assertIn("wait_drawn: the view was not drawn from the", str(failed.exception))
        self.assertEqual(len(held), 1)  # the helper's ask handed the pass out; the seam never ran it
        settling = self.start(standing_reader=False, rebuild_dispatch=held.append)
        support.settle_writes(settling, bound=0)
        with self.assertRaises(AssertionError) as unsettled:
            settling.ingest_hook(support.hook_body("session start", session_id="again"), received_ms=HOOK_MS)
        self.assertIn("settle_writes: the write", str(unsettled.exception))
        self.assertIn("(marked by hook) was not drawn within 0 s", str(unsettled.exception))
        self.assertEqual(settling.unsettled_writes, [str(unsettled.exception)])


class InputCompareTest(Case):
    """Each input the signature compares asks for a plan when it changes alone (ADR-console-130, #2647).

    `verify_signature` is off: verifying plans on an equal signature too, which would hide a member taken out of `VIEW_INPUTS`."""

    def plans_after(self, change, verify_signature=False):
        """The `_plan` calls of the next unforced pass over equal inputs, then of the next one after `change` (made under `_ingest`).

        The service is kept as `self.svc`."""
        support.write_registry(self.registry, support.entries(2))
        svc = self.svc = self.start(clock=lambda: 1_800_000_000.0, session_poll_seconds=3600,
                                    verify_signature=verify_signature)  # the clock stays still
        svc.open_reader()
        for _ in range(2):  # the first readings are changes, and a choice noted after one is seen by the next
            for step in IDLE_STEPS:
                getattr(svc, step)()
        with mock.patch.object(svc, "_plan", wraps=svc._plan) as plan:
            svc._publish(cause="poll_sessions")  # an unforced mark with nothing changed
            unchanged = plan.call_count
            with svc._ingest:
                change(svc)
            svc._publish(cause="poll_sessions")
            return unchanged, plan.call_count

    def test_changing_account_numbers_alone_plans_a_pass(self):
        self.assertEqual(self.plans_after(lambda svc: setattr(svc, "_account_numbers", {**svc._account_numbers, "work": 7})), (0, 1))

    def test_changing_numbers_established_alone_plans_a_pass(self):
        self.assertEqual(self.plans_after(lambda svc: setattr(svc, "_numbers_established", {**svc._numbers_established, "work": "acc-1"})), (0, 1))

    def test_changing_retired_numbers_alone_plans_a_pass(self):
        self.assertEqual(self.plans_after(lambda svc: setattr(svc, "_retired_numbers", {**svc._retired_numbers, "sprint-1": (3, "a", "b")})), (0, 1))

    def test_changing_profiles_read_alone_plans_a_pass(self):
        self.assertEqual(self.plans_after(lambda svc: setattr(svc, "_profiles_read", not svc._profiles_read)), (0, 1))

    def test_changing_suite_time_alone_plans_a_pass(self):
        def set_in_place(svc):  # as `poll_suite_time` does: a key of the same dict
            svc._suite_time["owner/p00"] = suite_time.SuiteTime((111.0,), "Suite time 2 min")
        # The reading is in the derive's arguments, so the key differs: the pass makes its one plan and derives from it (#2794).
        self.assertEqual(self.plans_after(set_in_place), (0, 1))

    def test_changing_last_listed_alone_plans_no_pass_and_with_another_input_it_does(self):
        def listed_later(svc):  # as `_manager_listed` does: a key of the same dict, to a later time
            svc._last_listed["sprint-1"] = svc._last_listed.get("sprint-1", 0) + 60_000

        def listed_later_and_timed(svc):  # a suite time is in the derive's key, so this pass runs and is counted
            listed_later(svc)
            svc._suite_time["owner/p00"] = suite_time.SuiteTime((111.0,), "Suite time 2 min")

        self.assertEqual(self.plans_after(listed_later), (0, 0))
        self.assertEqual(self.plans_after(listed_later_and_timed), (0, 1))
        counted = self.svc._pass_reasons  # before the next call replaces the service
        self.assertEqual({name: count for name, count in counted.items() if name in ("suite_time", "last_listed")},
                         {"suite_time": 1}, "the pass is counted for the input that asked for it, not for last_listed")
        # verify_signature plans in its check, so the plans are not counted here: the quiet skip must raise no SignatureMissed
        self.plans_after(listed_later, verify_signature=True)
        self.assertEqual(self.svc.signature_misses, [])


class PassCountTest(Case):
    """Each UTC hour the log carries one line with the passes skipped and run in it (#2647)."""

    HOUR = 3600
    START = 1_796_898_000.0  # 2026-12-10T10:20:00Z

    def test_each_hour_the_log_carries_one_line_with_the_skipped_and_run_passes(self):
        support.write_registry(self.registry, support.entries(2))
        now = [self.START]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False)
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._passes_skipped = svc._passes_run = 0  # the passes that set the service up are not the ones under test
        svc._pass_reasons.clear()
        skipped = lambda: svc._publish(cause="poll_sessions")  # noqa: E731 -- equal inputs, no force: drawn with no derive
        run = lambda: svc._publish(cause="due")  # noqa: E731 -- forced: plans and derives

        def fail():
            with mock.patch.object(service, "derive_view", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
                run()

        def lines():
            return [line for line in err.getvalue().splitlines() if line.startswith("console: passes ")]

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            skipped(), run(), skipped(), skipped()  # 10:20 to 10:59: three skipped, one run
            svc.poll_pass_counts()
            now[0] = self.START + 30 * MINUTE
            svc.poll_pass_counts()
            self.assertEqual(lines(), [], "no line within the hour")
            now[0] = self.START + 45 * MINUTE  # 11:05: past a boundary, with no step to say so
            self.assertEqual(lines(), [], "no line without the step")
            svc.poll_pass_counts()
            self.assertEqual(without_held(lines()), ["console: passes 2026-12-10T10 skipped 3 run 1 by floor=1 quiet capacity=0 last_listed=0 both=0 writes 0 median - worst - peer unreadable=0 not_found=0 other_user=0 rescued=0"])
            skipped(), fail(), run(), skipped()  # 11:05: a failed pass is a run, and so is its retry
            now[0] = self.START + 2 * self.HOUR  # 12:20: past the second boundary
            svc.poll_pass_counts()
            svc.poll_pass_counts()
        self.assertEqual(without_held(lines()), [
            "console: passes 2026-12-10T10 skipped 3 run 1 by floor=1 quiet capacity=0 last_listed=0 both=0 writes 0 median - worst - peer unreadable=0 not_found=0 other_user=0 rescued=0",
            "console: passes 2026-12-10T11 skipped 2 run 2 by floor=1,retry=1 quiet capacity=0 last_listed=0 both=0 writes 0 median - worst - peer unreadable=0 not_found=0 other_user=0 rescued=0"])

    def test_the_hourly_line_carries_the_processor_seconds_inside_passes_by_part_and_of_the_process(self):
        support.write_registry(self.registry, support.entries(2))
        now, thread, process = [self.START], [0.0], [0.0]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False,
                         thread_cpu_clock=lambda: thread[0], process_cpu_clock=lambda: process[0])
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()  # the thread clock stands still here: the passes that set the service up add nothing
        svc._passes_skipped = svc._passes_run = 0
        svc._pass_reasons.clear()

        def stepped(owner, name, seconds):  # `name` of `owner` as it was, moving the thread clock by `seconds` first
            original = getattr(owner, name)

            def call(*args, **kwargs):
                thread[0] += seconds
                return original(*args, **kwargs)
            return call

        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(svc, "_input_signature", stepped(svc, "_input_signature", 0.5)), \
                mock.patch.object(svc, "_publish_derived", stepped(svc, "_publish_derived", 0.25)), \
                mock.patch.object(service, "derive_view", stepped(service, "derive_view", 1.0)), \
                mock.patch.object(service, "encode_view", stepped(service, "encode_view", 2.0)):
            svc._publish(cause="poll_sessions")  # skipped: one signature
            svc._publish(cause="due")  # run: one signature, one derive, one encode, one publish
            svc._publish(cause="poll_sessions")
            svc._publish(cause="poll_sessions")
            process[0] = 7.25
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes ")]
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r" skipped 3 run 1 .* held \d+ cpu process=7\.25 inside=5\.25 plan=2\.00 draw=1\.00 write=2\.00 rest=0\.25 reads=0 at_bound=0 read_cpu=0\.00$")

    def test_the_hourly_parts_line_splits_drawing_by_named_part_summing_to_the_draw_figure(self):
        support.write_registry(self.registry, support.entries(2))
        self.store.parent.mkdir(parents=True, exist_ok=True)
        log = EventLog(self.store)
        log.append([(SHARING_TAILNET, None, {"shared": True}),  # a shared service: a run pass derives a guest's view too
                    (SHARING_COLLEAGUE, None, {"login": COLLEAGUE, "projects": ["owner/p01"]})])
        log.close()
        status = {"Self": {"DNSName": "desk.invented-tailnet.ts.net.", "TailscaleIPs": ["100.64.0.1"]}}
        now, thread = [self.START], [0.0]
        svc = self.start(guest_socket=support.guest_socket_path(self), status_reader=lambda: status, serve_seconds=3600,
                         session_poll_seconds=3600, prober=lambda probe: None, verify_signature=False, clock=lambda: now[0],
                         thread_cpu_clock=lambda: thread[0], process_cpu_clock=lambda: thread[0])  # every second is a pass's: nothing is left outside
        MovingHealth.thread, MovingHealth.seconds = thread, 0.0  # in place for the set-up passes: a new health reading is an input
        svc._health = MovingHealth({"owner/p00": view.ReadState(True, "2026-12-10T10:00:00Z")})
        svc.poll_serve()
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._passes_skipped = svc._passes_run = 0
        svc._pass_reasons.clear()
        svc.cpu_meter.take()  # what the set-up passes charged is not the hour under test
        MovingHealth.seconds, MovingHealth.tested = 0.03125, [0]
        calls = {}

        def stepped(owner, name, seconds):  # `name` of `owner` as it was, moving the thread clock by `seconds` first, counting its calls
            original = getattr(owner, name)

            def call(*args, **kwargs):
                calls[name] = calls.get(name, 0) + 1
                thread[0] += seconds
                return original(*args, **kwargs)
            return call

        def lines():
            return [line for line in err.getvalue().splitlines() if line.startswith("console: passes")]

        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(view, "lanes", stepped(view, "lanes", 0.5)), \
                mock.patch.object(view, "host_time", stepped(view, "host_time", 0.25)), \
                mock.patch.object(view, "_project_entry", stepped(view, "_project_entry", 1.0)), \
                mock.patch.object(guest, "scrub", stepped(guest, "scrub", 2.0)), \
                mock.patch.object(held_checks, "daily_cards", stepped(held_checks, "daily_cards", 0.125)), \
                mock.patch.object(card_entries, "approved_pictures", stepped(card_entries, "approved_pictures", 4.0)), \
                mock.patch.object(engine_runs, "project_lines", stepped(engine_runs, "project_lines", 8.0)), \
                mock.patch.object(view, "count_line", stepped(view, "count_line", 16.0)), \
                mock.patch.object(service, "derive_view", stepped(service, "derive_view", 32.0)):  # before the first section: no part's
            svc._publish(cause="poll_sessions")  # skipped
            svc._publish(cause="due")  # run: the owner's derive and one guest's
            svc._publish(cause="poll_sessions")
            svc._publish(cause="poll_sessions")
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
            svc.poll_pass_counts()
            first = lines()
            now[0] = self.START + 2 * self.HOUR  # an hour with no pass
            svc.poll_pass_counts()
        self.assertEqual(calls["scrub"], 1)
        # Each section's amount is its own power of two, so a label on the wrong section changes its line.
        amounts = {"guest": 2.0 * calls["scrub"], "entries": 1.0 * calls["_project_entry"], "lanes": 0.5 * calls["lanes"],
                   "host_time": 0.25 * calls["host_time"], "held_checks": 0.125 * calls["daily_cards"],
                   "progress": 0.03125 * MovingHealth.tested[0], "cards": 4.0 * calls["approved_pictures"],
                   "engine_lines": 8.0 * calls["project_lines"], "statement": 16.0 * calls["count_line"]}
        remainder = 32.0 * calls["derive_view"]  # drawing's seconds in no part
        self.assertEqual(calls["derive_view"], 2)  # the owner's and the guest's
        self.assertGreater(MovingHealth.tested[0], 0)
        drawn = sum(amounts.values()) + remainder
        expected = ",".join(f"{name}={seconds:.2f}" for name, seconds in sorted(amounts.items(), key=lambda item: (-item[1], item[0])))
        self.assertEqual(len(first), 2, "one passes line and one passes_cpu line")
        self.assertEqual(len([line for line in first if line.startswith("console: passes ")]), 1)
        self.assertEqual(without_held(first[:1]), ["console: passes 2026-12-10T10 skipped 3 run 1 by floor=1 quiet capacity=0 last_listed=0 both=0 writes 0 median - worst - peer unreadable=0 not_found=0 other_user=0 rescued=0"])
        self.assertRegex(first[0], rf" draw={drawn:.2f} write=0\.00 ")
        self.assertEqual(re.fullmatch(r"console: passes_cpu 2026-12-10T10 draw (\S+) plan (\S+) outside (\S+) meter 0\.00 timings [1-9]\d*", first[1]).group(1, 2, 3),
                         (f"{expected},rest={remainder:.2f}", "compare=0.00,copy=0.00,plan=0.00,signature=0.00,rest=0.00", "-"))  # the steps no clock moved
        self.assertEqual(lines()[3], "console: passes_cpu 2026-12-10T11 draw - plan - outside - meter 0.00 timings 0")
        self.assertEqual(len(lines()), 4, "each hour: its passes line and its parts line, nothing per pass")

    def drawing_service(self, now, thread):
        """A service on fake clocks (`now`, and the processor clock `thread`) past its set-up passes, its drawing meter empty."""
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False,
                         thread_cpu_clock=lambda: thread[0], process_cpu_clock=lambda: 0.0)
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._passes_skipped = svc._passes_run = 0
        svc._pass_reasons.clear()
        svc.cpu_meter.take()
        svc._plan_hour = service.request_timing.PlanTally()  # what the set-up passes charged is not the hour under test
        return svc

    @staticmethod
    def stepped(thread, owner, name, seconds, then=lambda: None):
        """`name` of `owner` as it was, moving the processor clock `thread` (a one-item list) by `seconds` and calling `then` first."""
        original = getattr(owner, name)

        def call(*args, **kwargs):
            thread[0] += seconds
            then()
            return original(*args, **kwargs)
        return call

    def test_an_hour_rolling_over_during_a_derive_keeps_the_drawing_parts_with_their_total(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        err = io.StringIO()

        def roll():
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()  # a poll lands between a section's lap and the end of the derive

        with contextlib.redirect_stderr(err), \
                mock.patch.object(view, "lanes", self.stepped(thread, view, "lanes", 0.5)), \
                mock.patch.object(view, "host_time", self.stepped(thread, view, "host_time", 0.25, roll)):
            svc._publish(cause="due")
            now[0] = self.START + 2 * self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes")]
        self.assertEqual(len(lines), 4)
        # The first hour ends mid-derive: with the lap recorded at once it would show lanes=0.50 over a draw of 0.00.
        self.assertIn(" draw=0.00 ", lines[0])
        self.assertRegex(lines[1], r" draw - plan \S+ outside ")
        self.assertIn(" draw=0.75 ", lines[2])
        group = re.fullmatch(r"console: passes_cpu 2026-12-10T11 draw (\S+) plan .*", lines[3]).group(1)
        self.assertRegex(group, r"^lanes=0\.50,host_time=0\.25(,\w+=0\.00)*,rest=0\.00$")

    def test_a_derive_that_fails_to_encode_still_counts_its_drawing_with_its_parts(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        err = io.StringIO()

        with contextlib.redirect_stderr(err), \
                mock.patch.object(view, "lanes", self.stepped(thread, view, "lanes", 0.5)), \
                mock.patch.object(service, "encode_view", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            svc._publish(cause="due")
        with contextlib.redirect_stderr(err):
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes")]
        self.assertIn(" draw=0.50 ", lines[0])
        group = re.fullmatch(r"console: passes_cpu 2026-12-10T10 draw (\S+) plan .*", lines[1]).group(1)
        self.assertRegex(group, r"^lanes=0\.50(,\w+=0\.00)*,rest=0\.00$")  # without the draw seconds rest would read -0.50

    def test_the_hourly_parts_line_splits_planning_by_step_summing_to_the_plan_figure(self):
        support.write_registry(self.registry, support.entries(2))
        now, thread = [self.START], [0.0]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False,
                         thread_cpu_clock=lambda: thread[0], process_cpu_clock=lambda: 0.0)
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._passes_skipped = svc._passes_run = 0
        svc._pass_reasons.clear()
        svc.cpu_meter.take()  # what the set-up passes charged is not the hour under test
        calls = {}

        def stepped(owner, name, seconds):  # `name` of `owner` as it was, moving the thread clock by `seconds` first, counting its calls
            original = getattr(owner, name)

            def call(*args, **kwargs):
                calls[name] = calls.get(name, 0) + 1
                thread[0] += seconds
                return original(*args, **kwargs)
            return call

        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(svc, "_input_signature", stepped(svc, "_input_signature", 0.125)), \
                mock.patch.object(svc, "_plan", stepped(svc, "_plan", 1.0)), \
                mock.patch.object(svc, "_pin_signature", stepped(svc, "_pin_signature", 0.5)), \
                mock.patch.object(service, "_same_signature", stepped(service, "_same_signature", 0.25)):
            svc._publish(cause="poll_sessions")  # skipped: a signature and its comparison
            svc._publish(cause="due")  # run: one signature, one plan, one pin
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        self.assertEqual(calls, {"_input_signature": 2, "_same_signature": 1, "_plan": 1, "_pin_signature": 1})
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes")]
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r" skipped 1 run 1 .* cpu process=0\.00 inside=2\.00 plan=2\.00 draw=0\.00 write=0\.00 rest=0\.00 ")
        parts = re.fullmatch(r"console: passes_cpu 2026-12-10T10 draw (\S+) plan (\S+) outside \S+ meter 0\.00 timings [1-9]\d*", lines[1]).group(2)
        self.assertEqual(parts, "plan=1.00,copy=0.50,compare=0.25,signature=0.25,rest=0.00")

    def plan_lines(self, err):
        return [line for line in err.getvalue().splitlines() if line.startswith("console: plan_cpu")]

    def test_a_pass_whose_input_signature_changed_makes_the_plan_once(self):
        """One plan per pass, at the real clock, whether its key changed (a draw) or not (an end without one) (#2794)."""
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        original, calls = svc._plan, []

        def plan(guests, at, key=None):
            calls.append((at, key))
            return original(guests, at, key=key)

        with mock.patch.object(svc, "_plan", plan):
            for change in (lambda: svc._account_numbers.update(work=7),  # the signature changes, the key does not
                           lambda: svc._suite_time.update({"owner/p00": suite_time.SuiteTime((111.0,), "Suite time 2 min")})):  # both change
                now[0] += 5
                with svc._ingest:
                    svc._account_numbers = dict(svc._account_numbers)
                    change()
                calls.clear()
                svc._publish(cause="poll_sessions")
                self.assertEqual(calls, [(now[0], "second")])
                self.assertEqual(svc._last_rebuild[1], now[0], "the key the pass pinned the signature against is the real clock's")

    def test_a_pass_past_the_instant_the_last_drawing_named_compares_at_the_last_drawings_clock(self):
        """A millisecond before the instant the last drawing named, one plan at the real clock ends a pass whose key is the last drawing's. From
        that instant a clock-held input may have flipped, so the key at the last drawing's clock decides, as before: an equal one ends the pass
        with one plan (at that clock), a changed one plans again at the real clock to draw (#2794)."""
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        original, calls, drift = svc._plan, [], [0.0]

        def plan(guests, at, key=None):
            calls.append((at, key))
            made = original(guests, at, key=key)
            if key == "first":
                now[0] += drift[0]  # the clock moves on while the first plan is made
            return made

        with mock.patch.object(svc, "_plan", plan):
            now[0] = (svc._due_ms - 1) / 1000
            with svc._ingest:
                svc._account_numbers = {**svc._account_numbers, "unlisted": 1}
            svc._publish(cause="poll_sessions")
            self.assertEqual(calls, [(now[0], "second")])
            last_at = svc._last_rebuild[1]  # the one plan's clock: its key is the last drawing's, so the pair is moved to it
            self.assertEqual(last_at, now[0])
            calls.clear()
            now[0] = svc._due_ms / 1000 + 2
            with svc._ingest:
                svc._account_numbers = {**svc._account_numbers, "unlisted": 2}
            svc._publish(cause="poll_sessions")
            self.assertEqual(calls, [(last_at, "first")])
            calls.clear()
            with svc._ingest:
                svc._suite_time["owner/p00"] = suite_time.SuiteTime((111.0,), "Suite time 2 min")
            drift[0] = 0.5
            svc._publish(cause="poll_sessions")
            self.assertEqual(calls, [(last_at, "first"), (now[0], "second")], "the draw's plan reads the clock after the first plan")

    def test_a_redraw_hashes_its_key_once(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        original, keys, hashed, digest = svc._plan, [], [], hashlib.sha256  # `service.hashlib` is this module's: patching it patches both

        def plan(guests, at, key=None):
            made = original(guests, at, key=key)
            keys.append(made.key)
            return made

        def sha256(data=b"", **kwargs):
            hashed.append(data)
            return digest(data, **kwargs)

        now[0] += 5
        with svc._ingest:
            svc._suite_time["owner/p00"] = suite_time.SuiteTime((111.0,), "Suite time 2 min")
        with mock.patch.object(svc, "_plan", plan), mock.patch.object(service.hashlib, "sha256", sha256):
            svc._publish(cause="poll_sessions")
        self.assertEqual(len(keys), 1)
        self.assertEqual(sum(data is keys[0] for data in hashed), 1)

    def test_the_hourly_plan_line_splits_the_plan_into_gathering_and_packing(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(svc, "_view_inputs", self.stepped(thread, svc, "_view_inputs", 1.0)), \
                mock.patch.object(service, "_input_key", self.stepped(thread, service, "_input_key", 0.5)):
            svc._publish(cause="due")  # forced: one plan
            svc._publish(cause="poll_sessions")  # nothing changed: skipped, no plan
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: p")]
        self.assertEqual([line.split(" ")[1] for line in lines], ["passes", "passes_cpu", "plan_cpu"])
        self.assertRegex(lines[2], r"^console: plan_cpu 2026-12-10T10 gather=1\.00 pack=0\.50 .* meter 0\.00 timings \d+$")

    def test_the_hourly_plan_line_does_not_charge_building_the_plan_to_the_meter(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(service, "_RebuildPlan", self.stepped(thread, service, "_RebuildPlan", 2.0)):
            svc._publish(cause="due")  # one plan, built at a cost of 2.0 that is neither gathering, packing nor the measuring
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        self.assertRegex(self.plan_lines(err)[0], r" gather=0\.00 pack=0\.00 .* meter 0\.00 timings 4$")

    def test_the_hourly_plan_line_gives_each_keys_seconds_and_count(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(svc, "_view_inputs", self.stepped(thread, svc, "_view_inputs", 1.0)), \
                mock.patch.object(service, "_input_key", self.stepped(thread, service, "_input_key", 0.5)):  # each plan costs 1.5
            with svc._ingest:
                svc._account_numbers = {**svc._account_numbers, "work": 7}
            svc._publish(cause="poll_sessions")  # the one plan's key is the last one's: ends there, charged to second
            with svc._ingest:
                svc._suite_time["owner/p00"] = suite_time.SuiteTime((111.0,), "Suite time 2 min")
            svc._publish(cause="poll_sessions")  # the one plan's key differs: a draw
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        lines = self.plan_lines(err)
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r" first=0\.00/0 second=3\.00/2 ")  # no plan at the last drawing's clock since #2794

    def test_the_hourly_plan_line_reads_no_first_plan_and_no_first_key_and_counts_passes_that_drew_and_ended_at_the_signature(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)

        def same_key(work):  # the signature differs, the one plan's key is the last one's: ends there, under no ending (#2794)
            with svc._ingest:
                svc._account_numbers = {**svc._account_numbers, "work": work}
            svc._publish(cause="poll_sessions")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc._publish(cause="poll_sessions")  # nothing changed: ends at the signature (once)
            same_key(7), same_key(8)  # twice
            for _ in range(3):
                svc._publish(cause="due")  # forced: goes straight to the second key and draws (three times)
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: p")]
        self.assertEqual([line.split(" ")[1] for line in lines], ["passes", "passes_cpu", "plan_cpu"])
        self.assertRegex(lines[0], r"^console: passes \S+ skipped 3 run 3 ")
        self.assertRegex(lines[2], r" first=0\.00/0 second=0\.00/5 drew=3 first_key=0 signature=1 ")  # five plans: two that ended at the key, three forced

    def test_a_pass_whose_second_plan_fails_is_not_counted_as_drawn(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        original = svc._plan

        def plan(guests, at, key=None):
            if key == "second":
                raise RuntimeError("boom")
            return original(guests, at, key=key)

        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(svc, "_plan", plan), self.assertRaises(RuntimeError):
            svc._publish(cause="due")
        with contextlib.redirect_stderr(err):
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        self.assertRegex(self.plan_lines(err)[0], r" drew=0 first_key=0 signature=0 ")

    def test_a_draw_spanning_the_hour_is_counted_in_the_hour_it_ends_in(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        err = io.StringIO()

        def roll():
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()  # a poll lands between the plan and the end of the derive

        with contextlib.redirect_stderr(err), mock.patch.object(view, "host_time", self.stepped(thread, view, "host_time", 0.25, roll)):
            svc._publish(cause="due")
            now[0] = self.START + 2 * self.HOUR
            svc.poll_pass_counts()
        lines = self.plan_lines(err)
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^console: plan_cpu 2026-12-10T10 .* second=0\.00/1 drew=0 ")
        self.assertRegex(lines[1], r"^console: plan_cpu 2026-12-10T11 .* second=0\.00/0 drew=1 ")

    def test_an_idle_hour_after_a_busy_one_has_a_zero_plan_line(self):
        now, thread = [self.START], [0.0]
        svc = self.drawing_service(now, thread)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(svc, "_view_inputs", self.stepped(thread, svc, "_view_inputs", 1.0)):
            svc._publish(cause="due")
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
            now[0] = self.START + 2 * self.HOUR
            svc.poll_pass_counts()
        lines = self.plan_lines(err)
        self.assertRegex(lines[0], r" gather=1\.00 .* drew=1 ")
        self.assertEqual(lines[1], "console: plan_cpu 2026-12-10T11 gather=0.00 pack=0.00 first=0.00/0 second=0.00/0 drew=0 first_key=0 signature=0 meter 0.00 timings 0")

    def test_the_hourly_parts_line_splits_the_seconds_outside_passes_by_named_part(self):
        support.write_registry(self.registry, support.entries(2))
        now, thread, process = [self.START], [0.0], [0.0]
        calls = {}

        def stepped(owner, name, seconds):  # `name` of `owner` as it was, moving the thread clock by `seconds` first, counting its calls
            original = getattr(owner, name)

            def call(*args, **kwargs):
                calls[name] = calls.get(name, 0) + 1
                thread[0] += seconds
                return original(*args, **kwargs)
            return call

        def peer_read(client, server):
            calls["peer"] = calls.get("peer", 0) + 1
            thread[0] += 0.25
            return support.OWNER_PEER(client, server)

        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False, peer_reader=peer_read,
                         thread_cpu_clock=lambda: thread[0], process_cpu_clock=lambda: process[0])
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._passes_skipped = svc._passes_run = 0
        svc._pass_reasons.clear()
        svc.cpu_meter.take()  # what the set-up passes and reads charged is not the hour under test
        calls.clear()
        err = io.StringIO()
        answered = threading.Event()
        do_get = service.ConsoleHandler.do_GET

        def get_then_signal(handler):
            try:
                do_get(handler)
            finally:
                answered.set()

        with contextlib.redirect_stderr(err), \
                mock.patch.object(service.ConsoleHandler, "do_GET", get_then_signal), \
                mock.patch.object(view, "lanes", stepped(view, "lanes", 0.5)), \
                mock.patch.object(svc, "_poll_spend", stepped(svc, "_poll_spend", 2.0)), \
                mock.patch.object(svc, "poll_sessions", stepped(svc, "poll_sessions", 4.0)), \
                mock.patch.object(svc, "need_view", stepped(svc, "need_view", 1.0)):
            svc._due_ms = 0  # the round's `poll_due` is due: it runs a pass inline, which its part must not count again
            svc._poll_round()
            svc._spend_step()
            connection = http.client.HTTPConnection(*svc.address, timeout=5)
            try:
                connection.request("GET", "/api/state")
                response = connection.getresponse()
                response.read()
                self.assertEqual(response.status, 200)
                # The answer can be read before the handler leaves its `door_get` part, so the hour waits for the handler to return.
                self.assertTrue(answered.wait(5), "the handler returned")
            finally:
                connection.close()
            now[0] = self.START + self.HOUR
            process[0] = 40.0
            svc.poll_pass_counts()
        self.assertEqual((calls["peer"], calls["_poll_spend"], calls["poll_sessions"], calls["need_view"]), (1, 1, 1, 1))
        inside = 0.5 * calls["lanes"]
        self.assertGreater(inside, 0.0)
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes")]
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], rf" cpu process=40\.00 inside={inside:.2f} ")
        amounts = {"spend": 2.0, "session_poll": 4.0, "peer": 0.25, "door_get": 1.0,  # the door's own seconds leave out its peer's
                   **dict.fromkeys(("delivery_poll", "engine_poll", "renudge", "stop_poll", "revive", "idle_nudge", "retry",
                                    "due_poll", "pass_counts_poll"), 0.0)}  # due_poll: its pass is inside, counted in no part
        expected = ",".join(f"{name}={seconds:.2f}" for name, seconds in sorted(amounts.items(), key=lambda item: (-item[1], item[0])))
        rest = 40.0 - inside - sum(amounts.values())
        group = re.fullmatch(r"console: passes_cpu 2026-12-10T10 draw \S+ plan \S+ outside (\S+) meter 0\.00 timings [1-9]\d*", lines[1]).group(1)
        self.assertEqual(group, f"{expected},rest={rest:.2f}")

    def test_the_hourly_line_carries_the_state_reads_processor_seconds_count_and_count_at_the_bound(self):
        support.write_registry(self.registry, support.entries(2))
        now, thread = [self.START], [0.0]
        held = []
        svc = self.start(standing_reader=False, rebuild_dispatch=held.append, state_wait=0.2, session_poll_seconds=3600,
                         clock=lambda: now[0], thread_cpu_clock=lambda: thread[0])
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        held.clear()
        svc._passes_skipped = svc._passes_run = 0
        svc._pass_reasons.clear()
        original = svc.need_view

        def read_costing_a_quarter(wait=None, **kwargs):  # the processor seconds the handler thread spends inside one read
            thread[0] += 0.25
            return original(wait, **kwargs)

        noted, both_noted = [0], threading.Event()
        original_note = svc.note_state_read

        def note_and_count(*args, **kwargs):  # the door notes a read after it sends the answer: the original first, then the signal
            original_note(*args, **kwargs)
            noted[0] += 1
            if noted[0] == 2:
                both_noted.set()

        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(svc, "need_view", read_costing_a_quarter), \
                mock.patch.object(svc, "note_state_read", note_and_count):
            svc.post_notice(sid, secret, {**HEADS_UP, "text": "a note the pass has not drawn"})
            support.get_page(svc.address, "/api/state")  # the pass is held: the read reaches its bound
            self.assertEqual(len(held), 1)
            held[0]()  # the pass runs on the test thread, which does not move the fake clock
            support.get_page(svc.address, "/api/state")  # drawn
            self.assertTrue(both_noted.wait(5), "the door did not note two state reads")
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes ")]
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r" reads=2 at_bound=1 read_cpu=0\.50$")


    def test_the_hourly_line_counts_the_passes_capacity_and_last_listed_would_have_asked_for_alone(self):
        support.write_registry(self.registry, support.entries(2))
        work = self.store.parents[2] / "accounts/profiles/work"
        support.write_session(work / "sessions", pid=os.getpid(), session_id="ses-1", cwd=str(self.store.parents[2]), status="busy")
        (work / ".credentials.json").write_text("cred-secret")
        now, logged = [self.START], [0]
        svc = self.start(clock=lambda: now[0], log_clock=lambda: f"2026-12-10T10:21:{logged[0]:02d}.000000+00:00",
                         session_dirs=[work / "sessions"], profile_dirs=[work], session_poll_seconds=3600, verify_signature=False)
        svc.open_reader()
        svc.ingest_reading(reading(0.42))
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._passes_skipped = svc._passes_run = 0  # the passes that set the service up are not the ones under test
        svc._pass_reasons.clear()
        svc._quiet_reasons.clear()

        def capacity_later():  # the same figures from another session, later: only `_capacity` differs, and only raw
            logged[0] += 1
            svc.ingest_reading(reading(0.42, f"ses-{logged[0]}"))

        def listed_later():  # as `_manager_listed` does
            with svc._ingest:
                svc._last_listed["sprint-1"] = svc._last_listed.get("sprint-1", 0) + 60_000

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for _ in range(3):
                capacity_later()
                svc._publish(cause="poll_sessions")
            for _ in range(2):
                listed_later()
                svc._publish(cause="poll_sessions")
            capacity_later()
            listed_later()
            svc._publish(cause="poll_sessions")  # both differ raw, nothing else: asked for by neither alone
            capacity_later()
            with svc._ingest:
                svc._account_numbers = {**svc._account_numbers, "work": 7}
                svc._suite_time["owner/p00"] = suite_time.SuiteTime((1.0,), "Suite time 1 min")  # a change the key sees
            svc._publish(cause="poll_sessions")  # another input asks for it: a run named for it, counted under none of the three
            svc._publish(cause="due")  # the floor's pass
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes ")]
        self.assertEqual(without_held(lines), ["console: passes 2026-12-10T10 skipped 6 run 2 by account_numbers=1,floor=1 "
                                               "quiet capacity=3 last_listed=2 both=1 writes 0 median - worst - "
                                               "peer unreadable=0 not_found=0 other_user=0 rescued=0"])
        self.assertEqual(dict(svc._quiet_reasons), {}, "the counts are reset with the hour's others")


    def test_the_hourly_line_carries_the_hours_door_refusals_by_kind_and_the_second_try_admissions(self):
        support.write_registry(self.registry, support.entries(2))
        owner = (peer.Holder(os.getpid(), os.geteuid(), "python3"),)
        stranger = (peer.Holder(4242, os.geteuid() + 1, "curl"),)
        answers = [None, owner,  # rescued: unreadable once, then the owner
                   None, None,  # refused unreadable twice
                   (), (),  # refused not_found twice
                   stranger]  # another user's process: final after the first try
        now = [self.START]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False,
                         peer_reader=lambda client, server: answers.pop(0))
        statuses = []
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for _ in range(4):
                connection = http.client.HTTPConnection(*svc.address, timeout=5)
                try:
                    connection.request("GET", "/api/state")
                    response = connection.getresponse()
                    response.read()
                    statuses.append(response.status)
                finally:
                    connection.close()
            self.assertEqual((statuses, answers), ([200, 403, 403, 403], []))
            svc.poll_pass_counts()
            self.assertEqual([line for line in err.getvalue().splitlines() if line.startswith("console: passes ")], [],
                             "no line within the hour")
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
            now[0] = self.START + 2 * self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes ")]
        self.assertEqual(len(lines), 2)
        first, second = without_held(lines)
        self.assertTrue(first.endswith(" peer unreadable=1 not_found=1 other_user=1 rescued=1"), first)
        self.assertTrue(second.endswith(" peer unreadable=0 not_found=0 other_user=0 rescued=0"), second)


    def test_each_run_pass_is_counted_under_the_input_or_term_that_asked_for_it(self):
        support.write_registry(self.registry, support.entries(2))
        now = [self.START]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False)
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._passes_skipped = svc._passes_run = 0  # the passes that set the service up are not the ones under test
        svc._pass_reasons.clear()

        def mark(number, **changed):
            """An unforced mark that changes the inputs named, and a suite time that the key sees (a later member of the signature)."""
            with svc._ingest:
                for name, value in changed.items():
                    setattr(svc, name, value)
                svc._suite_time["owner/p00"] = suite_time.SuiteTime((float(number),), f"Suite time {number} min")
            svc._publish(cause="poll_sessions")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for number in (7, 8, 9):
                mark(number, _account_numbers={**svc._account_numbers, "work": number})
            mark(10, _profiles_read=not svc._profiles_read)
            now[0] += MINUTE + 1  # past the floor with nothing changed: the poll round forces one pass
            svc.poll_due()
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes ")]
        self.assertEqual(len(lines), 1)
        self.assertIn(" by account_numbers=3,floor=1,profiles_read=1", lines[0])


    def test_the_first_pass_is_named_first_and_a_pass_that_follows_no_signature_is_named_unkeyed(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(clock=lambda: self.START, session_poll_seconds=3600, verify_signature=False)
        self.assertEqual(dict(svc._pass_reasons), {"first": 1}, "the pass that starts the service is the first one")
        for step in IDLE_STEPS:
            getattr(svc, step)()
        svc._pass_reasons.clear()
        svc.open_reader()
        svc._last_signature = None  # what a pass whose key could not be pickled leaves
        with svc._ingest:
            svc._suite_time["owner/p00"] = suite_time.SuiteTime((1.0,), "Suite time 1 min")  # a change the key sees
        svc._publish(cause="poll_sessions")
        self.assertEqual(dict(svc._pass_reasons), {"unkeyed": 1})

    def test_a_due_pass_is_named_by_the_term_that_set_its_instant(self):
        support.write_registry(self.registry, support.entries(2))
        now = [time.time() + 5]  # after the goal's stated time, which the log takes from its own clock
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False)
        svc.open_reader()
        svc.state_goal("owner/p01", GOAL_TEXT)
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        svc._pass_reasons.clear()
        self.assertEqual(svc._due_term, "clock", "the goal's age text flips within the floor")
        now[0] = svc._due_ms / 1000 + 0.5
        svc.poll_due()
        self.assertEqual(dict(svc._pass_reasons), {"clock": 1})

    def test_the_earliest_instant_names_its_term_and_the_floor_loses_a_tie(self):
        earliest = service._earliest_term
        self.assertEqual(earliest(("clock", 5), ("retry", 5), ("floor", 5)), (5, "clock"))
        self.assertEqual(earliest(("clock", None), ("retry", 5), ("floor", 5)), (5, "retry"))
        self.assertEqual(earliest(("clock", 7), ("retry", None), ("floor", 5)), (5, "floor"))
        self.assertEqual(earliest(("clock", 4), ("retry", 5), ("floor", 5)), (4, "clock"))

    def test_a_failed_pass_names_its_retry_over_a_floor_it_ties_and_not_over_a_clock(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(clock=lambda: self.START, session_poll_seconds=3600, verify_signature=False)
        for term, expected in (("floor", "retry"), ("clock", "clock"), ("retry", "retry")):
            with svc._ingest:
                svc._due_ms, svc._due_term = svc._retry_instant(), term
            svc._abandon_pass(False, svc._drawn)
            self.assertEqual((svc._due_term, svc._forced_by), (expected, None), term)
        with svc._ingest:
            svc._due_ms, svc._due_term = svc._retry_instant() + 1, "clock"
        svc._abandon_pass(False, svc._drawn)
        self.assertEqual(svc._due_term, "retry", "an earlier retry wins over a later clock")

    def test_a_member_that_cannot_be_compared_is_named_as_the_one_that_differs(self):
        class Incomparable:
            def __eq__(self, other):
                raise RuntimeError("no comparison")

        support.write_registry(self.registry, support.entries(2))
        svc = self.start(clock=lambda: self.START, session_poll_seconds=3600, verify_signature=False)
        with svc._ingest:
            current = svc._input_signature(True)
            pinned = (*current[:3], Incomparable(), *current[4:])
            svc._last_signature = pinned
            self.assertFalse(service._same_signature(pinned, current))
            self.assertEqual(svc._pass_reason(current), service.SIGNATURE_NAMES[3])

    def test_a_write_answered_after_the_last_reader_left_is_not_timed(self):
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(clock=lambda: self.START, session_poll_seconds=3600, verify_signature=False)
        svc.open_reader()
        svc.close_reader()
        svc.note_write_answered(svc._marked + 1, 100.0)  # its mark is not yet drawn
        svc.note_write_answered(svc._writes_resolved, 100.0)  # its mark was drawn already
        svc._publish(cause="poll_sessions")
        for step in IDLE_STEPS:
            getattr(svc, step)()
        self.assertEqual((svc._pending_writes, svc._write_seconds), ([], []))


    def test_the_hourly_line_carries_the_count_median_and_worst_write_to_view_seconds(self):
        support.write_registry(self.registry, support.entries(5))
        now, requested, held = [self.START], [100.0], []
        svc = self.start(clock=lambda: now[0], request_clock=lambda: requested[0], rebuild_dispatch=held.append,
                         session_poll_seconds=3600, verify_signature=False)
        while held:
            held.pop(0)()  # the pass that starts the service
        answered, real = threading.Event(), svc.note_write_answered

        def note(mark, sent):
            real(mark, sent)
            answered.set()

        def write(project):
            """An owner-port write; returns once the handler has handed the service its mark, after the answer."""
            answered.clear()
            status, _, _ = support.post_page(svc.address, "/api/goal", self.own(svc, **{"Content-Type": "application/json"}), json.dumps(
                {"project_id": f"owner/p{project:02d}", "goal": "make the importer resumable"}).encode())
            self.assertEqual(status, 204)
            self.assertTrue(answered.wait(5), "the handler never handed over the write's mark")

        with mock.patch.object(svc, "note_write_answered", note):
            svc.close_reader()
            write(4)  # no reader is connected: this write is not timed
            svc.open_reader()
            for project, seconds in ((1, 1.0), (2, 5.0), (3, 7.5)):
                write(project)
                requested[0] += seconds  # the pass that draws it runs this long after the answer
                while held:
                    held.pop(0)()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            now[0] = self.START + self.HOUR
            svc.poll_pass_counts()
        lines = [line for line in err.getvalue().splitlines() if line.startswith("console: passes ")]
        self.assertEqual(len(lines), 1)
        self.assertIn(" writes 3 median 5.00 worst 7.50", lines[0])


    def test_the_hourly_line_carries_the_size_of_the_held_copy_of_the_inputs(self):
        support.write_registry(self.registry, support.entries(2))
        now = [self.START]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600, verify_signature=False)
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        err = io.StringIO()

        def hour_ends(hours):
            """The line the hour's end writes: the held figure it carries, after the one line of the hour."""
            now[0] = self.START + hours * self.HOUR
            before = err.getvalue()
            svc.poll_pass_counts()
            lines = [line for line in err.getvalue()[len(before):].splitlines() if line.startswith("console: passes ")]
            self.assertEqual(len(lines), 1)
            return int(re.search(r" held (\d+)(?: cpu .*)?$", lines[0]).group(1))

        def grow(entries, **replaced):
            """More entries of the in-place `_suite_time`, and inputs replaced; then a pass that pins the copy of them."""
            with svc._ingest:
                for name, value in replaced.items():
                    setattr(svc, name, value)
                for number in range(entries):
                    svc._suite_time[f"owner/grown{len(svc._suite_time)}"] = suite_time.SuiteTime((float(number),), f"Suite time {number} min")
            svc._publish(cause="poll_sessions")

        with contextlib.redirect_stderr(err):
            grow(50)
            first = hour_ends(1)
            shared = {f"k{number}": number for number in range(20_000)}  # held by the live service once the pass pins it
            grow(200, _account_numbers={**svc._account_numbers, **shared})
            second = hour_ends(2)
        self.assertGreater(first, 0)
        self.assertGreater(second, first, "the copy of the in-place input grew")
        self.assertLess(second - first, sys.getsizeof(shared), "an object the live service still holds is not the held copy")


class RebuildTest(Case):
    """The hours summary kept over its past days starts empty with the service and is rebuilt from the record (#2750, ADR-console-137)."""

    DAYS = 6
    PAST = (  # a week of runs of the project, as the engine's ledger holds them: (issue, [(days ago, hour, event, members)])
        (41, [(5, 10, "step_entered", dict(stage="building", step="build", visit=1)), (5, 11, "wait_started", dict(wait="checks", until=None)),
              (5, 15, "wait_ended", dict(wait="checks")), (5, 16, "run_done", {})]),
        (42, [(2, 9, "step_entered", dict(stage="building", step="build", visit=1)), (2, 12, "wait_started", dict(wait="checks", until=None)),
              (1, 2, "wait_ended", dict(wait="checks")), (1, 3, "run_done", {})]),
        (43, [(1, 20, "step_entered", dict(stage="building", step="build", visit=1)), (0, 8, "wait_started", dict(wait="checks", until=None))]),
    )
    NOW_AT = datetime.datetime(2026, 11, 21, 17, 0, tzinfo=datetime.timezone.utc)

    def week_of_runs(self, root):
        for number, (issue, events) in enumerate(self.PAST, 1):
            name = f"{issue}-2026111{number}T100000Z-ab12"
            run_dir = engine_runs_test.make_run(root, name, None, issue=issue, project=self.project, sequence=number, holder=None)
            body = b"".join(engine_runs_test.line(
                at=(self.NOW_AT.replace(hour=hour, minute=0) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                event=kind, **rest) for days, hour, kind, rest in events)
            (run_dir / "events.jsonl").write_bytes(body)

    def test_a_fresh_service_over_an_existing_record_draws_the_hours_the_whole_way_draws(self):
        items = support.entries(1)
        self.project = items[0]["project_id"]
        support.write_registry(self.registry, items)
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.week_of_runs(root)
        now = [self.NOW_AT.timestamp()]
        seen = []

        def whole_way():
            """`derive_view`'s host_time with no keep over the inputs of the owner's last derive."""
            return json.loads(json.dumps(view.derive_view(**seen[-1])["host_time"]))

        with mock.patch.object(service, "derive_view", side_effect=lambda **kwargs: seen.append(kwargs) or view.derive_view(**kwargs)):
            svc = self.start(clock=lambda: now[0], engine_runs_root=root, session_poll_seconds=3600)
            self.assertIsInstance(svc._hours_keep, hours_keep.HoursKeep)
            svc.poll_engine_runs()
            first = support.published_view(svc)["host_time"]
            placed = svc._hours_keep.placed.past
            self.assertEqual(first, whole_way())
            self.assertEqual(placed, len(self.PAST), "the first pass starts from an empty keep: it works every run of the week out")
            self.assertTrue(any(row["buckets"]["working-checks"] for row in first["week"]["rows"]))
            now[0] += 60
            svc.poll_due()
            second = support.published_view(svc)["host_time"]
        self.assertEqual(len(seen), 2, "a second pass drew")
        self.assertEqual(second, whole_way())
        self.assertNotEqual(second, first, "the clock moved on: a stretch runs to now")
        self.assertEqual(svc._hours_keep.placed.past, 0, "the second pass works no run out over the past window")


def rebuilt_writes(svc):
    return svc._rebuild_tally.get("write", [0, 0.0])[0]


class OnePlanServedTest(Case):
    """What a shared service serves over a run of passes is what the commit before #2794 served: the owner's and a colleague's view bytes
    after each pass, recorded from that commit in `tests/fixtures/console-one-plan-served.json` (#2794).

    The file holds the clock each pass ran at beside its digests, so a replay sets the recorded clocks and does not derive them from the service under test.
    A change that alters the served view on purpose re-records the file on its own unchanged base:
    `CONSOLE_RECORD_ONE_PLAN_SERVED=1 just test-files tests/test_console_rebuilds.py::OnePlanServedTest`."""

    START = 1_796_898_000.0  # 2026-12-10T10:20:00Z
    FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "console-one-plan-served.json"
    SUITE_TIMES = {"p00": ("owner/p00", suite_time.SuiteTime((111.0,), "Suite time 2 min")),
                   "p01": ("owner/p01", suite_time.SuiteTime((222.0,), "Suite time 4 min")),
                   "p00 again": ("owner/p00", suite_time.SuiteTime((333.0,), "Suite time 6 min")),
                   "p01 again": ("owner/p01", suite_time.SuiteTime((444.0,), "Suite time 8 min"))}
    # (name, seconds after `START` the clock is set to, the changes made before the pass: account `numbers` and the `SUITE_TIMES` read, the pass's cause). A `due` pass takes the clock to the
    # instant the last drawing named (`_due_ms`: the goals' ages flip each minute) and is run by the poll round that marks it. Every other pass stays
    # before that instant, except a `past due` pass, which runs two seconds after it before the poll round marks the `due` pass: the clock-held
    # inputs have flipped, so the key at the real clock differs from the last drawing's though the pass's own change may not (#2794).
    RUN = (
        ("unchanged", 5, (), "poll_sessions"),
        ("account numbers", 15, ("numbers",), "poll_sessions"),  # a changed signature and an equal key
        ("suite time p00", 25, ("p00",), "poll_sessions"),  # a changed signature and a changed key
        ("unchanged again", 28, (), "poll_deliveries"),
        ("due", None, (), "due"),  # the goals' ages move a minute
        ("account numbers after the due pass", 40, ("numbers",), "poll_sessions"),
        ("suite time p01 with numbers", 50, ("p01", "numbers"), "poll_sessions"),  # a colleague's project: the guest view changes too
        ("unchanged after drawing", 55, (), "poll_engine_runs"),
        ("account numbers again", 58, ("numbers",), "poll_sessions"),
        ("due again", None, (), "due"),
        ("unchanged after the second due pass", 95, (), "poll_sessions"),
        ("suite time p00 again", 100, ("p00 again",), "poll_sessions"),
        ("account numbers last", 120, ("numbers",), "poll_sessions"),
        ("the same suite time", 125, ("p00 again",), "poll_sessions"),  # a reading equal to the last: an unchanged signature
        ("due last", None, (), "due"),
        ("a reading whose window resets in a second", None, (), "reading"),  # the instant a capacity window passes is a clock flip the key holds
        ("account numbers past the due instant", None, ("numbers",), "past due"),  # a changed signature, and a key equal at the last drawing's clock
        ("due after the account numbers", None, (), "due"),
        ("suite time p01 past the due instant", None, ("p01 again",), "past due"),  # a changed signature and a changed key
        ("due after the suite time", None, (), "due"),
    )

    def shared_service(self, now):
        """A shared service on the fake clock `now` (a one-item list) with `COLLEAGUE` listed for owner/p01 and two answered threads there in its log.

        Nothing the view holds comes from the machine: the log stamps its rows from a counter, and the guest door's path is shown as a fixed one."""
        support.write_registry(self.registry, support.entries(2))
        self.store.parent.mkdir(parents=True, exist_ok=True)
        stamps = iter(f"2026-12-10T10:19:{second:02d}.000000+00:00" for second in range(30, 60))  # seconds before `START`: the goals' ages move with the clock
        log = EventLog(self.store, clock=lambda: next(stamps))
        rows = shared_rows({"q-owner": "s-q-owner", "q-guest": "s-q-guest"})
        rows += [(GOAL_STATED, "owner/p00", {"sprint_id": "0123456789abcdef", "goal": "make the importer resumable"}),
                 (GOAL_STATED, "owner/p01", {"sprint_id": "fedcba9876543210", "goal": "make the exporter resumable", "by": COLLEAGUE})]
        log.append(rows)
        log.close()
        status = SHARED_STATUS
        shown = property(lambda svc: None if svc._guest_server is None else "/run/console/guest.sock")
        patch = mock.patch.object(service.ConsoleService, "guest_socket", new=shown)
        patch.start()
        self.addCleanup(patch.stop)
        stamps = iter(f"2026-12-10T10:20:{second:02d}.000000+00:00" for second in range(60))
        work = self.store.parents[2] / "accounts/profiles/work"  # an account that has no session until the `reading` step's capacity reading is attributed to one
        svc = self.start(guest_socket=support.guest_socket_path(self), status_reader=lambda: status, clock=lambda: now[0],
                         session_dirs=[work / "sessions"], profile_dirs=[work],
                         serve_seconds=3600, session_poll_seconds=3600, prober=lambda probe: None, verify_signature=False,
                         log_clock=lambda: next(stamps), host_name="console-test-host")
        svc.poll_serve()
        return svc

    def run_once(self, root, clocks=None):
        """The (step, clock, owner digest, colleague digest) of each pass of `RUN` on a service built over fresh files under `root`.

        With `clocks` (the clock of each step by name) the pass runs at it; without, a `due` or `past due` pass takes its clock from the service's `_due_ms`, which records them."""
        self.store, self.registry = root / "state/console/events.sqlite3", root / "state/fleet/registry.json"
        now = [self.START]
        svc = self.shared_service(now)
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()

        def digests(name):
            return (name, now[0], *(hashlib.sha256(served).hexdigest() for served in (svc.view_bytes, svc.guest_view_bytes(COLLEAGUE))))

        served = [digests("set up")]
        numbers = 0
        for name, offset, changes, cause in self.RUN:
            if clocks is not None:
                now[0] = clocks[name]
            elif cause == "due":
                now[0] = max(now[0], svc._due_ms / 1000)
            elif cause == "past due":
                now[0] = svc._due_ms / 1000 + 2
            elif cause != "reading":
                now[0] = self.START + offset
            if cause == "reading":
                work = self.store.parents[2] / "accounts/profiles/work"
                support.write_session(work / "sessions", pid=os.getpid(), session_id="ses-1", cwd="/srv/owner/p00", status="busy")
                (work / ".credentials.json").write_text("cred-secret")
                svc.poll_sessions()
                window = {"status": "allowed", "utilization": 0.5, "reset": int(now[0]) + 1}
                svc.ingest_reading(json.dumps({"http_status": 200, "status": "allowed", "reset": window["reset"], "binding": "7d", "claim": "seven_day",
                                               "account": "acc-1", "session_id": "ses-1", "windows": {"7d": window}}).encode())
                served.append(digests(name))
                continue
            if cause not in ("due", "past due"):
                self.assertLess(int(now[0] * 1000), svc._due_ms, f"{name}: a pass that is not due stays before the instant the last drawing named")
            with svc._ingest:
                if "numbers" in changes:
                    numbers += 1
                    svc._account_numbers = {**svc._account_numbers, "unlisted": numbers}  # a profile no account lists: the signature changes, the view does not
                for read in changes:
                    if read in self.SUITE_TIMES:
                        project, reading = self.SUITE_TIMES[read]
                        svc._suite_time[project] = reading  # as `poll_suite_time` does: a key of the same dict
            if cause == "due":
                svc.poll_due()
            else:
                svc._publish(cause="poll_sessions" if cause == "past due" else cause)
            served.append(digests(name))
        return served

    def test_the_owner_and_a_guest_are_served_the_starting_commits_bytes_over_a_run_of_changing_inputs_and_clocks(self):
        if os.environ.get("CONSOLE_RECORD_ONE_PLAN_SERVED"):
            with tempfile.TemporaryDirectory() as root:
                first = self.run_once(pathlib.Path(root))
            self.FIXTURE.write_text(json.dumps([{"pass": name, "at": at, "owner": owner, "guest": guest} for name, at, owner, guest in first], indent=2) + "\n")
        recorded = json.loads(self.FIXTURE.read_text())
        clocks = {row["pass"]: row["at"] for row in recorded}
        runs = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as root:
                runs.append(self.run_once(pathlib.Path(root), clocks))
        self.assertEqual(runs[0], runs[1], "the run serves different bytes when it is replayed: a value in the view is not pinned")
        served = [{"pass": name, "at": at, "owner": owner, "guest": guest} for name, at, owner, guest in runs[0]]
        self.assertEqual(served, recorded, "a pass served other bytes than the starting commit's; when the change to the served view is on "
                         "purpose, re-record on its unchanged base: CONSOLE_RECORD_ONE_PLAN_SERVED=1 just test-files "
                         "tests/test_console_rebuilds.py::OnePlanServedTest")

    def test_a_spend_read_landing_between_a_plan_and_its_record_leaves_the_signature_and_key_of_one_plan(self):
        """A drawing plans with no spend view; a spend read lands (written outside `_ingest`, as a test's fixture does) after that plan and before
        the pass records its signature. The pass pins the signature it read before the plan, so the next pass sees the spend view as a change and
        draws it, and the verifying check finds no miss and the page shows it (#2805)."""
        support.write_registry(self.registry, support.entries(2))
        now = [self.START]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600)  # verifying: a pass the signature skips is compared with the full key
        svc.open_reader()
        for _ in range(2):
            for step in IDLE_STEPS:
                getattr(svc, step)()
        self.assertIsNone(svc._spend_view)
        self.assertIsNone(support.published_view(svc)["spend"])
        kept, landed = svc._keep_numbers, []

        def landing(plan):
            if not landed:
                landed.append(True)
                svc._spend_view = {"approximate": False, "days": []}
                svc._publish(cause="poll_spend")
            return kept(plan)

        with mock.patch.object(svc, "_keep_numbers", landing):
            now[0] += 5
            with svc._ingest:
                svc._suite_time["owner/p00"] = suite_time.SuiteTime((111.0,), "Suite time 2 min")  # the key changes: a drawing
            svc._publish(cause="poll_sessions")
        self.assertEqual(landed, [True])
        self.assertEqual(svc.signature_misses, [])
        self.assertIsNotNone(support.published_view(svc)["spend"], "the spend view that landed during the drawing is drawn by the pass it marked")

    def test_a_plan_without_numbers_records_the_signature_as_read_and_one_with_numbers_sets_only_theirs(self):
        """The record takes no second read: a plan that kept no numbers leaves every member as read before it (a replacement landed since is not recorded),
        and one that kept numbers sets the three they are, by name, and no other member (#2805)."""
        names = service.SIGNATURE_NAMES
        read = tuple(f"read:{name}" for name in names)
        kept = ({"work": 1}, {"work": True}, {"gone": 2})
        self.assertEqual(service.ConsoleService._plan_signature(read, types.SimpleNamespace(numbers=None)), read)
        recorded = service.ConsoleService._plan_signature(read, types.SimpleNamespace(numbers=kept))
        sets = dict(zip(("account_numbers", "numbers_established", "retired_numbers"), kept))
        self.assertEqual(recorded, tuple(sets.get(name, f"read:{name}") for name in names))


class HomeSettledServiceTest(Case):
    """Home's `settled` flag is the console's own first complete read after a start: a poll round, and every project's tracker and movement read (issues 2837 and 2845, ADR-console-144)."""

    SLUGS = {"/srv/p00": "owner/p00", "/srv/p01": "owner/p01"}

    def run_sprint(self, svc, project):
        """A running sprint of `project` whose brief is approved: its line, not its turn, reads quiet (only the line says may be stuck, issue 2855)."""
        sid = svc.state_goal(project, GOAL_TEXT)
        secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief(project, sid, 1)

    def opened(self, store=None, on_read=None, no_tracker=False, on_pull=None, now=None, forge_down="owner/p01"):
        """A service built and not started (no thread reads the tracker, the movement or rounds the polls, so the test orders them itself),
        over two registered active projects, a tracker that raises for `forge_down` and succeeds for the other, and a movement reader
        (local, session and pull reads that find nothing; `on_pull` is told each project whose pulls are read)."""
        support.write_registry(self.registry, support.entries(2))
        calls = []

        def tracker(project_id, slug, *, cancelled):
            calls.append(project_id)
            if on_read is not None:
                on_read(project_id)
            if project_id == forge_down:
                raise RuntimeError("the forge is down")
            return []

        def pulls(slug, pattern, *, cancelled):
            if on_pull is not None:
                on_pull(slug)
            return ()

        clock = {} if now is None else {"clock": lambda: now[0]}
        runs = pathlib.Path(tempfile.mkdtemp(prefix="console-engine-runs-"))
        self.addCleanup(shutil.rmtree, runs, True)
        svc = service.ConsoleService(store or self.store, self.registry, port=0, tracker=None if no_tracker else tracker,
                                     activity=lambda root: time.time(), slug_of=self.SLUGS.get, session_dirs=lambda: [], repo_of=lambda cwd: cwd,
                                     branch_pattern_of=lambda repo: "issue-<num>-<slug>", peer_reader=support.OWNER_PEER,
                                     ping_log=lambda: None, memory_reader=lambda: 0, pull_reader=pulls,
                                     local_reader=lambda root, pattern: movement.LocalReading((), False),
                                     session_reader=lambda dirs, targets: (),
                                     engine_runs_root=runs, **clock, **support.SYNC_REBUILD)
        self.addCleanup(svc.close)
        support.settle_writes(svc)
        return svc, calls

    def settled(self, svc):
        support.wait_drawn(svc)
        return json.loads(svc.view_bytes)["home"]["settled"]  # the bytes `/api/state` serves; an unstarted service has no server thread

    def test_a_console_with_no_tracker_settles_after_a_poll_round_alone_and_keeps_its_sprints_settle_times(self):
        svc, calls = self.opened(no_tracker=True)  # no tracker thread is started, so no tracker pass would ever note it
        self.assertIs(self.settled(svc), False)
        svc._poll_round()
        self.assertIs(self.settled(svc), True)
        self.assertEqual(calls, [])
        self.assertIsInstance(svc._settled, dict)  # the sprints' settle times, not Home's flag (`_home_settled`)

    def test_home_settles_only_after_a_poll_round_and_a_whole_tracker_pass_since_start_and_a_restart_unsettles_it(self):
        svc, calls = self.opened()
        self.assertIs(self.settled(svc), False)
        svc._poll_round()
        self.assertIs(self.settled(svc), False)  # a round alone is not the first complete read
        svc.poll_tracker()
        self.assertEqual(calls, ["owner/p00", "owner/p01"])  # one read succeeded and one failed: both were read
        self.assertIs(self.settled(svc), True)
        svc._poll_round()
        self.assertIs(self.settled(svc), True)  # it never goes back before a restart
        self.assertFalse([row for row in support.log_rows(self.store) if "settle" in json.dumps(row).lower()])
        svc.close()
        reopened, _ = self.opened()  # a new service over the same log
        self.assertIs(self.settled(reopened), False)
        # The same order reversed (tracker pass first) holds the same way.
        svc, _ = self.opened(store=self.store.with_name("reversed.sqlite3"))
        svc.poll_tracker()
        self.assertIs(self.settled(svc), False)  # a tracker pass alone is not it either
        svc._poll_round()
        self.assertIs(self.settled(svc), True)
        # A tracker pass cut short by the stop leaves it False.
        stopped = []
        cut, _ = self.opened(store=self.store.with_name("cut.sqlite3"),
                             on_read=lambda project_id: stopped[0]._stop.set() if project_id == "owner/p00" else None)
        stopped.append(cut)
        cut._poll_round()
        cut.poll_tracker()  # the stop arrives while the first project is read: the pass returns early
        self.assertIs(self.settled(cut), False)
        self.assertEqual(cut._first_read.trackers, set())  # the project the stop cut was not read

    def test_with_two_projects_of_which_one_is_read_home_is_not_settled_and_marks_nothing_stuck_and_once_both_are_read_it_is(self):
        now = [time.time()]
        pulled = []
        stopped = []
        svc, _ = self.opened(now=now, forge_down=None, on_pull=lambda slug: (pulled.append(slug), stopped[0]._stop.set() if slug == "owner/p01" and pulled.count(slug) == 1 else None))
        stopped.append(svc)
        for project in ("owner/p00", "owner/p01"):
            self.run_sprint(svc, project)  # a running sprint of each project
        now[0] += 61 * MINUTE  # both sprints have been quiet for sixty-one minutes in the log (ADR-console-042)

        def rows():
            support.wait_drawn(svc)
            home = json.loads(svc.view_bytes)["home"]
            return home["settled"], {row["project_id"]: row["state"] for row in home["projects"]["active"]}

        svc._poll_round()
        svc.poll_tracker()  # a whole pass
        self.assertEqual(rows(), (False, {"owner/p00": "on_track", "owner/p01": "on_track"}))  # the movement was never read: nothing is stuck yet
        svc.poll_movement()  # the stop arrives while the second project's pulls are read: the pass is cut short after the first
        self.assertEqual(pulled, ["owner/p00", "owner/p01"])
        settled, states = rows()
        self.assertIs(settled, False)
        self.assertNotIn("may_be_stuck", states.values())
        svc._stop.clear()
        svc.poll_movement()  # a whole pass
        self.assertEqual(rows(), (True, {"owner/p00": "may_be_stuck", "owner/p01": "may_be_stuck"}))

    def test_a_project_whose_movement_read_failed_is_unable_to_confirm_not_stuck_and_reads_again_once_its_pulls_are_read(self):
        now = [time.time()]
        down = ["owner/p01"]

        def pulls_of(slug):
            if slug in down:
                raise RuntimeError("the forge is down")

        svc, _ = self.opened(now=now, forge_down=None, on_pull=pulls_of)
        for project in ("owner/p00", "owner/p01"):
            self.run_sprint(svc, project)
        now[0] += 61 * MINUTE  # both sprints have been quiet for sixty-one minutes in the log (ADR-console-042)

        def rows():
            support.wait_drawn(svc)
            home = json.loads(svc.view_bytes)["home"]
            return home["settled"], {row["project_id"]: row["state"] for row in home["projects"]["active"]}

        svc._poll_round()
        svc.poll_tracker()
        svc.poll_movement()  # the pull read of p01 failed: its movement could not be established, and it holds no one back
        self.assertEqual(rows(), (True, {"owner/p00": "may_be_stuck", "owner/p01": "unable_to_confirm"}))
        down.clear()
        svc.poll_movement()
        self.assertEqual(rows(), (True, {"owner/p00": "may_be_stuck", "owner/p01": "may_be_stuck"}))


if __name__ == "__main__":
    unittest.main()
