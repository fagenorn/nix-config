"""The eleven-m5 watcher's reactive oMLX restart: trigger, episode, gaps, durable state, records and alert.

`ReactiveRestartTest` runs `agent_tools.hosts.omlx_memory_watch sample` as a child with a stub
`omlx-restart`; `ReactiveStepTest` calls `omlx_reactive_restart.step` in process with stub gate,
delivery and clock, and interrupts its saves.
Run: just agent-workflow-tests
"""

import importlib
import json
import tempfile
import threading
import time
import tracemalloc
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.test_omlx_memory_records import RecordsCase, before, census
from tests.test_omlx_memory_watch import VM_STAT, VM_STAT_LOW

TIER = "fast"

GIB = 1024**3
COMP = 105539 * 16384
OVER = 25 * GIB + 1 - COMP
AT_LINE = 25 * GIB - COMP
UNDER = GIB
DAY = "2026-11-24"
MODULE = "agent_tools.hosts.omlx_reactive_restart"


def at(clock, day=DAY):
    return f"{day}T{clock}:00"


class ReactiveRestartTest(RecordsCase):
    def setUp(self):
        super().setUp()
        self.settings_on()
        self.restart_state = self.state_dir / "omlx-restart.json"
        self.records_file = self.state_dir / "omlx-restarts.jsonl"
        self.stub = self.restart_stub()

    def restart_stub(self):
        self.fake(
            "omlx-restart",
            f'echo "$@" >> "{self.d}/restart.calls"\n'
            f'cp "{self.state_dir}/memory-watch.json" "{self.d}/state-at-gate.json" 2>/dev/null\n'
            f'cat "{self.state_dir}/samples/{DAY}.jsonl" > "{self.d}/lines-at-gate.jsonl" 2>/dev/null\n'
            f'if [ -e "{self.d}/reason" ]; then echo "oMLX: restart deferred ($(cat "{self.d}/reason"))" >&2; fi\n'
            f'rc=0; [ -e "{self.d}/restart.rc" ] && rc=$(cat "{self.d}/restart.rc")\n'
            'exit "$rc"\n')
        return self.d / "omlx-restart"

    def answer(self, code, reason=None):
        (self.d / "restart.rc").write_text(str(code))
        if reason is None:
            (self.d / "reason").unlink(missing_ok=True)
        else:
            (self.d / "reason").write_text(reason)

    def calls(self):
        path = self.d / "restart.calls"
        return path.read_text().splitlines() if path.exists() else []

    def put(self, now, unowned):
        self.put_census(census(at=before(now), unowned_bytes=unowned))

    def args(self):
        return (
            "--restart-command", str(self.stub), "--restart-trigger-gib", "25", "--restart-samples", "3",
            "--restart-room-gib", "16", "--restart-min-minutes", "30")

    def sample_at(self, now):
        result = self.sample(*self.args(), now=now)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def over_at(self, *nows, unowned=OVER):
        for now in nows:
            self.put(now, unowned)
            self.sample_at(now)

    def records(self):
        if not self.records_file.exists():
            return []
        return [json.loads(line) for line in self.records_file.read_text().splitlines()]

    def restart_alerts(self):
        texts = [request["body"]["text"] for request in self.bot.requests]
        return [text for text in texts if "oMLX was restarted" in text]

    def test_three_samples_over_the_line_with_an_idle_server_restart_once_and_alert_once(self):
        counts = []
        for now in (at("12:00"), at("12:01"), at("12:02"), at("12:03")):
            self.put(now, OVER)
            self.sample_at(now)
            counts.append((len(self.calls()), len(self.restart_alerts())))
        self.assertEqual(counts, [(0, 0), (0, 0), (1, 1), (1, 1)])
        self.assertEqual(self.calls(), ["--reactive"])
        [record] = self.records()
        self.assertEqual(record["outcome"], "restarted")
        self.assertEqual(record["unowned_bytes"], OVER)
        self.assertEqual(record["compressor_bytes"], COMP)
        self.assertEqual(record["figure_bytes"], 25 * GIB + 1)
        self.assertIsInstance(record["available_bytes"], int)
        self.assertTrue(record["reason"])
        self.assertEqual(record["at"], at("12:02"))

    def test_two_samples_over_the_line_restart_nothing(self):
        self.over_at(at("12:00"), at("12:01"))
        self.over_at(at("12:02"), unowned=UNDER)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.records_file.exists())
        self.assertEqual(self.restart_alerts(), [])

    def test_a_busy_server_defers_logs_the_reason_and_is_retried(self):
        self.over_at(at("12:00"), at("12:01"))
        self.answer(75, "1 active, 0 waiting requests")
        self.put(at("12:02"), OVER)
        busy = self.sample_at(at("12:02"))
        self.over_at(at("12:03"))
        self.answer(0)
        self.over_at(at("12:04"))
        self.assertEqual(len(self.calls()), 3)
        records = self.records()
        self.assertEqual([record["outcome"] for record in records], ["deferred", "deferred", "restarted"])
        self.assertEqual([record["at"] for record in records], [at("12:02"), at("12:03"), at("12:04")])
        self.assertEqual(
            [record["reason"] for record in records[:2]], ["1 active, 0 waiting requests"] * 2)
        self.assertEqual(len(self.restart_alerts()), 1)
        self.assertIn("omlx_restart outcome=deferred", busy.stdout)

    def test_a_new_episode_inside_thirty_minutes_waits_for_the_gap(self):
        self.over_at(at("12:00"), at("12:01"), at("12:02"))
        self.over_at(at("12:03"), unowned=UNDER)
        self.over_at(at("12:04"), at("12:05"), at("12:06"), at("12:20"), at("12:31"))
        self.assertEqual(len(self.calls()), 1)
        first, middle, second = self.records()[1:]
        self.assertEqual((first["outcome"], first["at"]), ("deferred", at("12:06")))
        self.assertIn("4 minutes", first["reason"])
        self.assertEqual((middle["outcome"], middle["at"]), ("deferred", at("12:20")))
        self.assertEqual((second["outcome"], second["at"]), ("deferred", at("12:31")))
        self.assertIn("29 minutes", second["reason"])
        self.assertIn("under 30", second["reason"])
        self.over_at(at("12:33"))
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(len(self.restart_alerts()), 2)

    def test_available_memory_under_the_restart_room_defers(self):
        self.vm_stat(VM_STAT_LOW)
        self.over_at(at("12:00"), at("12:01"), at("12:02"))
        self.assertEqual(self.calls(), [])
        [record] = self.records()
        self.assertEqual(record["outcome"], "deferred")
        self.assertIn("under the 16 GiB restart room", record["reason"])
        self.vm_stat(VM_STAT)
        self.over_at(at("12:03"))
        self.assertEqual(len(self.calls()), 1)

    def test_a_sample_without_a_fresh_census_holds_the_row(self):
        self.over_at(at("12:00"), at("12:01"))
        self.put_census(census(at="2026-11-24T11:50:00", unowned_bytes=OVER))
        self.sample_at(at("12:02"))
        self.assertEqual(self.calls(), [])
        self.over_at(at("12:03"))
        self.assertEqual(self.calls(), ["--reactive"])

    def test_a_figure_exactly_at_the_line_is_not_over_it(self):
        self.over_at(at("12:00"), at("12:01"), at("12:02"), unowned=AT_LINE)
        self.assertEqual(self.calls(), [])

    def test_a_failed_restart_is_logged_retried_and_not_alerted(self):
        self.over_at(at("12:00"), at("12:01"))
        self.answer(1)
        self.over_at(at("12:02"))
        self.assertEqual(self.restart_alerts(), [])
        self.answer(0)
        self.over_at(at("12:03"))
        failed, restarted = self.records()
        self.assertEqual((failed["outcome"], failed["reason"]), ("failed", "omlx-restart exited 1"))
        self.assertEqual(restarted["outcome"], "restarted")
        self.assertEqual(len(self.restart_alerts()), 1)

    def test_the_gap_holds_across_midnight(self):
        self.over_at(at("23:48"), at("23:49"), at("23:50"))
        self.over_at(at("23:51"), unowned=UNDER)
        self.over_at(*(at(clock, "2026-11-25") for clock in ("00:00", "00:01", "00:02")))
        self.assertEqual(len(self.calls()), 1)
        last = self.records()[-1]
        self.assertEqual((last["outcome"], last["at"]), ("deferred", at("00:02", "2026-11-25")))
        self.assertIn("12 minutes", last["reason"])
        held = json.loads(self.restart_state.read_text())["last_restart_at"]
        self.assertTrue(held.startswith(at("23:50")), held)

    def test_the_restart_command_needs_its_four_numbers(self):
        result = self.sample("--restart-command", str(self.stub))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_without_the_restart_command_nothing_restarts(self):
        for now in (at("12:00"), at("12:01"), at("12:02"), at("00:00", "2026-11-25")):
            self.put(now, OVER)
            result = self.sample(now=now)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.records_file.exists())
        self.assertFalse(self.restart_state.exists())
        self.assertEqual([key for key in self.read_state() if key.startswith("restart")], [])

    def test_the_sample_line_and_state_carry_what_the_day_check_reads(self):
        self.sample_at(at("12:00"))
        self.assertEqual(self.sample_lines()[0]["compressor_bytes"], COMP)
        held = json.loads(self.restart_state.read_text())
        self.assertEqual(held["limits"], {
            "trigger_bytes": 25 * GIB, "samples": 3, "room_bytes": 16 * GIB, "min_interval_seconds": 1800})
        self.assertEqual(held["since_at"], at("12:00"))
        self.assertEqual(held["hold_since_at"], at("12:00"))
        self.sample_at(at("12:01"))
        self.assertEqual(json.loads(self.restart_state.read_text())["since_at"], at("12:00"))
        self.assertEqual(json.loads(self.restart_state.read_text())["hold_since_at"], at("12:00"))

    def test_a_state_an_older_watcher_wrote_gains_the_first_sample_of_the_hold_rule(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.restart_state.write_text(json.dumps({
            "since_at": "2026-11-20T09:00:00", "limits": None, "streak": 0, "episode_done": False,
            "last_restart_at": None, "attempt": None, "outbox": []}))
        self.sample_at(at("12:00"))
        held = json.loads(self.restart_state.read_text())
        self.assertEqual((held["since_at"], held["hold_since_at"]), ("2026-11-20T09:00:00", at("12:00")))

    def test_the_sample_is_recoverable_when_the_gate_runs(self):
        self.over_at(at("12:00"), at("12:01"), at("12:02"))
        self.assertEqual(len(self.calls()), 1)
        held = json.loads((self.d / "state-at-gate.json").read_text())
        self.assertEqual(held["last_sample"]["line"]["at"], at("12:02"))
        lines = [json.loads(line) for line in (self.d / "lines-at-gate.jsonl").read_text().splitlines()]
        self.assertEqual([line["at"] for line in lines], [at("12:00"), at("12:01"), at("12:02")])
        self.assertEqual([line["at"] for line in self.sample_lines()], [at("12:00"), at("12:01"), at("12:02")])
    def test_the_sample_line_says_whether_the_floor_record_was_read(self):
        self.sample_at(at("12:00"))
        (self.d / "floor.json").write_text(json.dumps({"kills": 3}))
        self.sample_at(at("12:01"))
        (self.d / "floor.json").write_text("not json")
        self.sample_at(at("12:02"))
        self.assertEqual([line["floor_kills"] for line in self.sample_lines()], [None, 3, None])

    def test_the_compressor_decides_a_figure_just_over_the_line(self):
        self.vm_stat(VM_STAT.replace("105539.", "0."))
        self.over_at(at("12:00"), at("12:01"), at("12:02"))
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.records_file.exists())
        self.vm_stat(VM_STAT)
        self.over_at(at("12:03"), at("12:04"))
        self.assertEqual(self.calls(), [])
        self.over_at(at("12:05"))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual([record["at"] for record in self.records()], [at("12:05")])

    def test_a_host_with_no_alert_settings_restarts_and_holds_the_alert_without_failing(self):
        self.settings.unlink()
        self.over_at(at("12:00"), at("12:01"), at("12:02"), at("12:03"))
        self.assertEqual(self.calls(), ["--reactive"])
        self.assertEqual(json.loads(self.restart_state.read_text())["outbox"], [])
        [held] = self.held_restarts()
        self.assertEqual((held["kind"], held["logged"], held["held"]), ("omlx_restarted", True, True))
        self.assertIn("oMLX was restarted", held["text"])
        self.assertEqual(self.bot.requests, [])

    def test_restart_alerts_held_without_settings_become_one_summary_when_they_appear(self):
        self.settings.unlink()
        self.over_at(at("12:00"), at("12:01"), at("12:02"))
        self.over_at(at("12:03"), unowned=UNDER)
        self.over_at(at("12:33"), at("12:34"), at("12:35"))
        self.assertEqual(len(self.calls()), 2)
        [held] = self.held_restarts()
        self.assertEqual(held["count"], 2)
        self.settings_on()
        self.over_at(at("12:36"), unowned=UNDER)
        [request] = self.bot.requests
        self.assertIn("alerts were held while host alerts were not configured", request["body"]["text"])
        self.assertIn("omlx_restarted x2", request["body"]["text"])
        self.assertEqual(self.held_restarts(), [])
        self.assertEqual(json.loads((self.state_dir / "memory-watch.json").read_text())["pending"], [])

    def held_restarts(self):
        pending = json.loads((self.state_dir / "memory-watch.json").read_text())["pending"]
        return [entry for entry in pending if entry["kind"] == "omlx_restarted"]

    def test_an_unreadable_restart_state_makes_no_attempt(self):
        self.state_dir.mkdir(mode=0o700)
        self.restart_state.write_text("[]")
        for now in (at("12:00"), at("12:01"), at("12:02")):
            self.put(now, OVER)
            result = self.sample(*self.args(), now=now)
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertIn("the restart state is unreadable (", result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.restart_state.read_text(), "[]")
        self.assertEqual(len(self.sample_lines()), 3)


class Clock:
    def __init__(self):
        self.value = timedelta(0)

    def elapsed(self):
        return self.value


class ReactiveStepTest(unittest.TestCase):
    def setUp(self):
        self.m = importlib.import_module(MODULE)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.limits = self.m.Limits("omlx-restart", 25 * GIB, 3, 16 * GIB, timedelta(minutes=30))
        self.reading = {"host": "eleven-m5", "available_bytes": 40 * GIB, "compressor_bytes": COMP}
        self.clock = Clock()
        self.gate_calls = []
        self.sent = []
        self.answers = []
        self.cards = []
        self.card_answers = []
        self.moment = None
        self.persisted = []
        self.outcome = self.m.Gate("restarted", "omlx-restart restarted oMLX")

    def gate(self, argv):
        self.gate_calls.append(argv)
        return self.outcome

    def persist(self):
        path = self.dir / self.m.RESTART_STATE_NAME
        attempt = json.loads(path.read_text())["attempt"] if path.exists() else None
        self.persisted.append({
            "attempt": attempt, "gates": len(self.gate_calls), "records": len(self.records())})

    def deliver(self, kind, text, logged):
        self.sent.append((kind, text, logged))
        return self.answers.pop(0) if self.answers else "sent"

    def raise_card(self, text):
        self.cards.append((self.moment, text))
        return self.card_answers.pop(0) if self.card_answers else True

    def go(self, clock, unowned=OVER, day=DAY, gate=None):
        return self.go_at(datetime.fromisoformat(at(clock, day)), unowned, gate)

    def go_at(self, moment, unowned=OVER, gate=None):
        found = None if unowned is None else {"unowned_bytes": unowned}
        self.moment = moment
        return self.m.step(
            self.dir, found, self.reading, moment, self.limits,
            elapsed=self.clock.elapsed, gate=gate or self.gate, deliver=self.deliver, persist=self.persist,
            raise_card=self.raise_card)

    def records(self):
        path = self.dir / self.m.RESTARTS_NAME
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def held(self):
        return json.loads((self.dir / self.m.RESTART_STATE_NAME).read_text())

    def run_clocks(self, *steps):
        """Step each `(clock, unowned)`; a `unowned` of None is a sample without a fresh census."""
        for clock, unowned in steps:
            self.go(clock, unowned=unowned)

    def test_three_fresh_over_samples_inside_fifteen_minutes_split_by_census_less_ones_give_one_attempt(self):
        self.run_clocks(("12:00", OVER), ("12:03", None), ("12:06", OVER), ("12:09", None))
        self.assertEqual(self.gate_calls, [])
        self.run_clocks(("12:12", OVER))
        self.assertEqual(len(self.gate_calls), 1)
        [record] = self.records()
        self.assertEqual((record["outcome"], record["at"], record["streak"]), ("restarted", at("12:12"), 3))

    def test_the_fifteen_minute_limit_is_on_each_gap_so_a_streak_may_span_longer_in_all(self):
        """Highs at 12:00, 12:08 and 12:22 span 22 minutes; each gap from the last high is within 15, so one attempt."""
        self.run_clocks(("12:00", OVER), ("12:01", None), ("12:07", None), ("12:08", OVER), ("12:14", None))
        self.assertEqual(self.gate_calls, [])
        self.run_clocks(("12:22", OVER))
        self.assertEqual(len(self.gate_calls), 1)
        [record] = self.records()
        self.assertEqual((record["outcome"], record["at"], record["streak"]), ("restarted", at("12:22"), 3))

    def test_a_streak_time_without_a_utc_offset_does_not_stop_the_sampling(self):
        self.go("12:00")
        document = self.held()
        document["streak"], document["streak_at"] = 2, "2026-11-24T11:59:00+00:00"
        (self.dir / self.m.RESTART_STATE_NAME).write_text(json.dumps(document))
        self.go("12:01", unowned=None)
        self.assertEqual(self.held()["streak"], 0)
        self.assertEqual(self.gate_calls, [])
        self.go("12:02")
        self.assertEqual(self.held()["streak"], 1)

    def test_a_census_less_stretch_over_fifteen_minutes_zeroes_the_streak(self):
        self.run_clocks(("12:00", OVER), ("12:01", OVER), ("12:10", None), ("12:17", None), ("12:18", OVER),
                        ("12:19", OVER))
        self.assertEqual(self.gate_calls, [])
        self.assertEqual(self.held()["streak"], 2)
        self.run_clocks(("12:20", OVER))
        self.assertEqual(len(self.gate_calls), 1)

    def test_a_fresh_sample_after_a_gap_over_fifteen_minutes_starts_the_streak_again(self):
        self.run_clocks(("12:00", OVER), ("12:01", OVER), ("12:17", OVER), ("12:18", OVER))
        self.assertEqual(self.gate_calls, [])
        self.run_clocks(("12:19", OVER))
        self.assertEqual(len(self.gate_calls), 1)

    def test_a_gap_of_exactly_fifteen_minutes_still_holds_the_streak(self):
        self.run_clocks(("12:00", OVER), ("12:01", OVER), ("12:16", None), ("12:16", OVER))
        self.assertEqual(len(self.gate_calls), 1)

    def test_a_fresh_sample_at_or_under_the_line_ends_the_episode_across_census_less_samples(self):
        self.run_clocks(("12:00", OVER), ("12:01", OVER), ("12:02", UNDER), ("12:03", None), ("12:04", OVER),
                        ("12:05", OVER))
        self.assertEqual(self.gate_calls, [])
        self.assertEqual(self.held()["streak"], 2)

    def test_a_census_less_sample_keeps_a_restarted_episode_closed(self):
        self.run_clocks(("12:00", OVER), ("12:01", OVER), ("12:02", OVER), ("12:03", None))
        for clock in ("12:40", "12:41", "12:42"):
            self.go(clock)
        self.assertEqual(len(self.gate_calls), 1)

    def test_a_timed_out_gate_is_ended_with_its_children(self):
        script = self.dir / "slow"
        script.write_text('#!/bin/sh\n(sleep 2; echo late > "$1/late") &\nsleep 30\n')
        script.chmod(0o755)
        started = time.monotonic()
        found = self.m.run_gate([str(script), str(self.dir)], timeout=1)
        self.assertEqual(found, self.m.Gate("failed", "omlx-restart timed out"))
        self.assertLess(time.monotonic() - started, 5)
        time.sleep(3)
        self.assertFalse((self.dir / "late").exists())

    def test_the_gap_counts_from_when_the_gate_returned(self):
        def slow(argv):
            self.clock.value = timedelta(minutes=25)
            return self.gate(argv)

        for clock in ("12:00", "12:01"):
            self.go(clock)
        self.go("12:02", gate=slow)
        self.assertEqual(self.held()["last_restart_at"], at("12:27"))
        self.clock.value = timedelta(0)
        self.go("12:03", unowned=UNDER)
        for clock in ("12:38", "12:39", "12:40"):
            self.go(clock)
        self.assertEqual(len(self.gate_calls), 1)
        last = self.records()[-1]
        self.assertEqual((last["outcome"], last["at"]), ("deferred", at("12:40")))
        self.assertIn("13 minutes ago, under 30", last["reason"])

    def test_a_run_stopped_after_the_gate_signalled_does_not_signal_again(self):
        original = self.m._save
        armed = [True]

        def stops(path, document):
            if armed[0] and document["attempt"] is None and document["outbox"]:
                armed[0] = False
                raise OSError("disk full")
            original(path, document)

        for clock in ("12:00", "12:01"):
            self.go(clock)
        with mock.patch.object(self.m, "_save", stops):
            with self.assertRaises(OSError):
                self.go("12:02")
        self.go("12:03")
        self.assertEqual(len(self.gate_calls), 1)
        [record] = self.records()
        self.assertEqual((record["outcome"], record["at"]), ("interrupted", at("12:02")))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("may have been restarted", self.sent[0][1])
        # The gate may have signalled any time up to its 120-second timeout after it began at 12:02.
        self.assertEqual(self.held()["last_restart_at"], at("12:04"))

    def test_a_stopped_run_counts_the_gap_from_after_its_signal_not_from_the_gate_entry(self):
        original = self.m._save
        armed = [True]

        def stops(path, document):
            if armed[0] and document["attempt"] is None and document["outbox"]:
                armed[0] = False
                raise OSError("disk full")
            original(path, document)

        for clock in ("12:00", "12:01"):
            self.go(clock)
        # The gate began at 12:02:00 and signalled at 12:02:45, then the watcher stopped.
        with mock.patch.object(self.m, "_save", stops):
            with self.assertRaises(OSError):
                self.go("12:02")
        self.go("12:03")
        self.go("12:04", unowned=UNDER)
        for clock in ("12:30", "12:31"):
            self.go(clock)
        # 12:32:30 is 29 minutes 45 seconds after the signal and 30 minutes 30 seconds after the gate began.
        self.clock.value = timedelta(seconds=30)
        self.go("12:32")
        self.assertEqual(len(self.gate_calls), 1)
        last = self.records()[-1]
        self.assertEqual((last["outcome"], last["at"]), ("deferred", at("12:32")))

    def test_overlapping_samples_signal_one_due_episode_once(self):
        original = self.m._load
        armed = [True]
        second = []

        def overlap(path, now):
            found = original(path, now)
            if armed[0]:
                armed[0] = False
                worker = threading.Thread(target=self.go, args=("12:02",))
                worker.start()
                second.append(worker)
                worker.join(1.0)
            return found

        for clock in ("12:00", "12:01"):
            self.go(clock)
        with mock.patch.object(self.m, "_load", overlap):
            self.go("12:02")
        second[0].join(10)
        self.assertFalse(second[0].is_alive())
        self.assertEqual(len(self.gate_calls), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([record["outcome"] for record in self.records()], ["restarted"])

    def test_the_sample_is_persisted_after_the_attempt_is_saved_and_before_the_gate_and_record(self):
        for clock in ("12:00", "12:01", "12:02"):
            self.go(clock)
        [first, second, third] = self.persisted
        self.assertEqual([entry["gates"] for entry in (first, second)], [0, 0])
        self.assertEqual((third["gates"], third["records"]), (0, 0))
        self.assertEqual(third["attempt"]["at"], at("12:02"))
        self.assertEqual(len(self.records()), 1)

    def test_a_deferral_persists_the_sample_before_its_record_is_appended(self):
        self.reading["available_bytes"] = GIB
        for clock in ("12:00", "12:01", "12:02"):
            self.go(clock)
        self.assertEqual(self.persisted[-1]["records"], 0)
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.gate_calls, [])

    def test_a_pending_record_is_checked_against_the_file_tail_only(self):
        path = self.dir / self.m.RESTARTS_NAME
        old = {"id": "a" * 32, "at": at("11:00"), "outcome": "deferred", "reason": "r" * 100}
        path.write_text("".join(json.dumps({**old, "id": f"{index:032d}"}) + "\n" for index in range(40000)))
        record = {**old, "id": "b" * 32}
        tracemalloc.start()
        try:
            self.assertTrue(self.m._append_record(path, record))
            self.assertFalse(self.m._append_record(path, record))
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 1024 * 1024)
        self.assertEqual(path.read_text().count(record["id"]), 1)
        self.assertGreater(path.stat().st_size, 4_000_000)

    def test_a_run_stopped_after_its_success_record_records_and_alerts_once(self):
        original = self.m._save
        armed = [True]

        def stops(path, document):
            if armed[0] and any(entry["recorded"] for entry in document["outbox"]):
                armed[0] = False
                raise OSError("disk full")
            original(path, document)

        for clock in ("12:00", "12:01"):
            self.go(clock)
        with mock.patch.object(self.m, "_save", stops):
            with self.assertRaises(OSError):
                self.go("12:02")
        self.assertEqual(len(self.records()), 1)
        self.go("12:03")
        self.assertEqual(len(self.gate_calls), 1)
        [record] = self.records()
        self.assertEqual(record["outcome"], "restarted")
        self.assertEqual([kind for kind, _, _ in self.sent], ["omlx_restarted"])

    def test_an_alert_that_could_not_be_sent_is_kept_and_retried(self):
        self.answers = ["failed"]
        self.go("12:00")
        self.go("12:01")
        self.assertTrue(self.go("12:02"))
        self.assertEqual([entry["logged"] for entry in self.held()["outbox"]], [True])
        self.assertFalse(self.go("12:03"))
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0][1], self.sent[1][1])
        self.assertEqual((self.sent[0][2], self.sent[1][2]), (False, True))
        self.assertEqual(self.held()["outbox"], [])

    def deferring(self, reason="1 active, 0 waiting requests"):
        self.outcome = self.m.Gate("deferred", reason)

    def test_a_day_of_deferrals_queues_one_card(self):
        self.deferring()
        for clock in ("12:00", "12:01", "12:02"):
            self.go(clock)
        # The third over sample, 12:02, is the first deferral; 24 hours later is the first card sample.
        for clock in ("11:59", "12:00", "12:01"):
            self.go(clock, day="2026-11-25")
        self.assertEqual(self.cards, [])
        for clock in ("12:02", "12:03", "12:04"):
            self.go(clock, day="2026-11-25")
        self.assertEqual([moment for moment, _ in self.cards], [datetime.fromisoformat(at("12:02", "2026-11-25"))])
        text = self.cards[0][1]
        self.assertIn("eleven-m5", text)
        self.assertIn("since 2026-11-24T12:02:00", text)
        self.assertIn("24.0 hours", text)
        # Deferred at 12:02, then at 12:01 and 12:02 of the next day, the first two samples after the gap
        # having restarted the streak; 12:03 and 12:04 raised no second card.
        self.assertIn("1 active, 0 waiting requests x3", text)
        self.assertIn("available 40.0 GiB", text)
        held = self.held()
        self.assertEqual((held["deferring_since_at"], held["card_raised"]), (at("12:02"), True))
        self.assertEqual(held["outbox"], [])
        # A restarted outcome clears the clock and the card flag.
        self.outcome = self.m.Gate("restarted", "omlx-restart restarted oMLX")
        self.go("12:05", day="2026-11-25")
        held = self.held()
        self.assertEqual((held["deferring_since_at"], held["card_raised"], held["deferral_reasons"]), (None, False, {}))
        self.assertEqual(len(self.cards), 1)

    def test_an_outbox_entry_that_is_not_an_object_leaves_the_state_unreadable(self):
        self.go("12:00")
        path = self.dir / self.m.RESTART_STATE_NAME
        document = json.loads(path.read_text())
        document["outbox"] = [None]
        path.write_text(json.dumps(document))
        calls = len(self.gate_calls)
        self.assertTrue(self.go("12:01"))
        self.assertEqual(json.loads(path.read_text())["outbox"], [None])
        self.assertEqual(len(self.gate_calls), calls)

    def queue_an_undelivered_card(self):
        self.deferring()
        self.card_answers = [False] * 3
        self.go("12:00")
        self.go("12:01")
        self.go("12:02")
        for clock in ("11:59", "12:00", "12:01", "12:02"):
            self.go(clock, day="2026-11-25")
        self.assertEqual([entry["kind"] for entry in self.held()["outbox"]], ["card"])
        self.assertEqual(len(self.cards), 1)

    def test_a_restart_retires_a_card_the_forge_has_not_taken(self):
        self.queue_an_undelivered_card()
        self.outcome = self.m.Gate("restarted", "omlx-restart restarted oMLX")
        self.go("12:03", day="2026-11-25")
        self.go("12:04", day="2026-11-25", unowned=UNDER)
        self.assertEqual([entry for entry in self.held()["outbox"] if entry.get("kind") == "card"], [])
        self.assertEqual(len(self.cards), 1)  # the forge is never asked again for the resolved episode

    def test_an_episode_end_retires_a_card_the_forge_has_not_taken(self):
        self.queue_an_undelivered_card()
        self.go("12:03", day="2026-11-25", unowned=UNDER)
        self.assertEqual(self.held()["outbox"], [])
        self.go("12:04", day="2026-11-25", unowned=UNDER)
        self.assertEqual(len(self.cards), 1)

    def test_a_card_not_raised_is_retried_and_an_episode_end_clears_the_clock(self):
        self.deferring()
        self.card_answers = [False, False]
        for clock in ("12:00", "12:01", "12:02"):
            self.go(clock)
        self.assertEqual(self.held()["deferring_since_at"], at("12:02"))
        # The next day's samples keep deferring; 12:01 is a minute short of the 24 hours.
        for clock in ("11:59", "12:00", "12:01"):
            self.go(clock, day="2026-11-25")
        self.assertEqual(self.cards, [])
        # A card the forge rejected is kept, and each sample that could not deliver it reports the failure.
        self.assertTrue(self.go("12:02", day="2026-11-25"))
        self.assertEqual([entry["kind"] for entry in self.held()["outbox"]], ["card"])
        self.assertTrue(self.held()["card_raised"])
        self.assertTrue(self.go("12:03", day="2026-11-25", unowned=None))
        self.assertEqual(len(self.cards), 2)
        self.assertEqual(len(self.held()["outbox"]), 1)
        self.assertFalse(self.go("12:04", day="2026-11-25", unowned=None))
        self.assertEqual(len(self.cards), 3)
        self.assertEqual(self.held()["outbox"], [])
        self.go("12:05", day="2026-11-25", unowned=UNDER)
        held = self.held()
        self.assertEqual((held["deferring_since_at"], held["card_raised"]), (None, False))
