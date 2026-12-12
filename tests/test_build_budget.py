"""The host memory budget charges each job kind from the slot history (issue 2638, owner answer 1)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import host_admission, verify_history, verify_slot, verify_tree
from agent_tools.hosts import build_budget

TIER = "fast"  # pure functions over in-memory records; the fallback test reads two temporary files

GIB = 1 << 30
NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
REPOSITORY = "fagenorn/nix-config"


def record(argv: list[str], peak_gib: float | None, ended: datetime, held: float = 60.0, waited: float = 0.0,
           account: str | None = None, outer: bool = False) -> dict:
    """A history line of `argv` that ended at `ended` and peaked at `peak_gib`, as the reader answers it."""
    started = ended - timedelta(seconds=waited + held)
    return verify_history.entry(REPOSITORY, argv, started, waited, held, 0, None, account=account,
                                tree_peak_bytes=None if peak_gib is None else round(peak_gib * GIB),
                                tree_peak_outer=outer)


def ago(**delta: float) -> datetime:
    return NOW - timedelta(**delta)


class ChargeTest(unittest.TestCase):
    def charged(self, records: list[dict], argv: list[str]) -> float:
        kind = verify_history.job_kind(REPOSITORY, argv)
        return build_budget.charges(records, NOW.timestamp())[kind] / GIB

    def test_a_kind_is_charged_its_p90_or_its_max_over_twice_the_p90_and_8_gib_until_measured(self) -> None:
        steady = ["just", "test-touched"]
        heavy = ["bash", "/tmp/job2.sh"]
        few = ["just", "lint"]
        tiny = ["just", "fmt"]
        history = [record(steady, 2.0 + 0.1 * step, ago(hours=step + 1)) for step in range(10)]
        history += [record(heavy, 6.4, ago(hours=step + 1)) for step in range(9)] + [record(heavy, 20.4, ago(days=2))]
        history += [record(few, 30.0, ago(hours=step + 1)) for step in range(4)]
        history += [record(tiny, 0.1, ago(hours=step + 1)) for step in range(6)]

        # nearest rank: the 9th of ten ascending values 2.0 .. 2.9
        self.assertAlmostEqual(self.charged(history, steady), 2.8, places=6)
        self.assertAlmostEqual(self.charged(history, heavy), 20.4, places=6)  # max 20.4 is over twice the p90 6.4
        self.assertEqual(self.charged(history, few), 8.0)  # four records are not a measure
        self.assertEqual(self.charged(history, tiny), 0.5)  # never under 0.5 GiB

        # a max no more than twice the p90 is not charged: the p90 is
        near = [record(["just", "near"], 4.0, ago(hours=step + 1)) for step in range(9)]
        near.append(record(["just", "near"], 8.0, ago(hours=11)))
        self.assertAlmostEqual(self.charged(near, ["just", "near"]), 4.0, places=6)

        # records older than 7 days, and ones that end after `now`, are ignored
        old = [record(heavy, 20.4, ago(days=7, seconds=1))] + [record(heavy, 6.4, ago(hours=step + 1)) for step in range(9)]
        self.assertAlmostEqual(self.charged(old, heavy), 6.4, places=6)
        future = [record(heavy, 20.4, NOW + timedelta(hours=1))] + old[1:]
        self.assertAlmostEqual(self.charged(future, heavy), 6.4, places=6)
        self.assertEqual(self.charged(old[:5], heavy), 8.0)  # four in the week and one too old: unmeasured

        # a line with no tree peak is no measure
        blank = old[1:] + [record(heavy, None, ago(hours=1)) for _ in range(5)]
        self.assertAlmostEqual(self.charged(blank, heavy), 6.4, places=6)

        # a later overrun raises the charge
        self.assertAlmostEqual(self.charged(old[1:], heavy), 6.4, places=6)
        overrun = old[1:] + [record(heavy, 15.0, ago(minutes=1))]
        self.assertAlmostEqual(self.charged(overrun, heavy), 15.0, places=6)

        self.ci_held_peak_sums_the_overlapping_ci_lines_only()

    def test_a_run_that_ended_before_its_first_reading_is_charged_its_kinds_short_run_p90_never_zero(self) -> None:
        sampled = verify_tree.TREE_FIRST_SECONDS
        short = verify_tree.TREE_FIRST_SECONDS + verify_tree.TREE_SECONDS
        at = lambda step: ago(hours=step + 1)  # noqa: E731
        lint, fmt, build, check, only = (["just", name] for name in ("lint", "fmt", "build", "check", "only"))
        history = []
        # lint: two short measured runs (1 and 2 GiB), a long one of 3 GiB that must not move the figure, and three runs under 5 s
        history += [record(lint, 1.0, at(0), held=20.0), record(lint, 2.0, at(1), held=34.0),
                    record(lint, 3.0, at(2), held=short + 1.0)]
        history += [record(lint, None, at(step), held=sampled - 0.1) for step in range(3, 6)]
        # fmt: four short measured runs, one peakless run held longer than the first reading (a failed sampler), and an
        # outer-sampled one: neither is a record, so four records stay unmeasured
        history += [record(fmt, 1.0, at(step), held=10.0) for step in range(4)]
        history += [record(fmt, None, at(4), held=sampled + 1.0), record(fmt, None, at(5), held=1.0, outer=True)]
        # build: four long measured runs and no short one, and one run under 5 s: imputed the floor charge
        history += [record(build, 6.0, at(step), held=120.0) for step in range(4)] + [record(build, None, at(4), held=1.0)]
        # check: five runs under 5 s and nothing measured; the week's only line of `only` is older than 7 days
        history += [record(check, None, at(step), held=0.0) for step in range(5)]
        history += [record(only, None, ago(days=8), held=1.0)]
        now = NOW.timestamp()

        table = build_budget.charges(history, now)
        kind = lambda argv: verify_history.job_kind(REPOSITORY, argv)  # noqa: E731
        self.assertEqual(build_budget.peakless_peaks(history, now),
                         {kind(lint): 2 * GIB, kind(build): build_budget.MIN_CHARGE_BYTES, kind(check): build_budget.MIN_CHARGE_BYTES})
        # the sub-5 s lines are records at that figure: six records, so lint is measured, not 8 GiB: the p90 of 1, 2, 3, 2, 2, 2
        self.assertEqual(table[kind(lint)], 3 * GIB)
        # four long runs and one imputed 0.5 GiB line: 6 GiB is the p90 of the five
        self.assertEqual(table[kind(build)], 6 * GIB)
        # five lines at the floor charge are measured at 0.5 GiB, never zero
        self.assertEqual(table[kind(check)], build_budget.MIN_CHARGE_BYTES)
        self.assertEqual(table[kind(fmt)], build_budget.UNMEASURED_BYTES)
        self.assertNotIn(kind(only), table)
        self.assertNotIn(kind(only), build_budget.peakless_peaks(history, now))

    def ci_held_peak_sums_the_overlapping_ci_lines_only(self) -> None:
        argv = ["just", "test"]
        runner = "_github-runner-1"
        begin = NOW.timestamp() - 3600
        end = NOW.timestamp()
        at = lambda minutes: NOW - timedelta(minutes=minutes)  # noqa: E731
        lines = [
            record(argv, 3.0, at(30), held=1200, account=runner),  # held 50..30 minutes ago
            record(argv, 5.0, at(20), held=1200, account=runner),  # held 40..20 minutes ago: overlaps the first
            record(argv, 4.0, at(10), held=600, account=runner),   # held 20..10: starts as the second ends
            record(argv, 9.0, at(35), held=1200, account="anis"),  # not CI, overlaps
            record(argv, 7.0, at(35), held=1200),                  # names no account: not CI
        ]
        self.assertAlmostEqual(build_budget.ci_held_peak(lines, begin, end) / GIB, 8.0, places=6)
        self.assertEqual(build_budget.ci_held_peak(lines[3:], begin, end), 0)

        # a line with no `ci` field reads as not CI, so it adds nothing
        bare = {key: value for key, value in lines[0].items() if key != "ci"}
        self.assertEqual(build_budget.ci_held_peak([bare, lines[3]], begin, end), 0)

        # the wait is not held: a CI line that waited holds from the end of its wait
        waiting = record(argv, 6.0, at(10), held=600, waited=1800, account=runner)  # waited 50..20, held 20..10
        self.assertAlmostEqual(build_budget.ci_held_peak([lines[0], waiting], begin, end) / GIB, 6.0, places=6)

        # only the window counts
        self.assertEqual(build_budget.ci_held_peak(lines, end + 3600, end + 7200), 0)
        self.assertAlmostEqual(build_budget.ci_held_peak(lines, NOW.timestamp() - 45 * 60, NOW.timestamp() - 41 * 60) / GIB,
                               3.0, places=6)

        # a line with no tree peak or no hold adds nothing
        self.assertEqual(build_budget.ci_held_peak(
            [record(argv, None, at(10), account=runner), {**lines[0], "held_seconds": None}], begin, end), 0)


class AdmissionTest(unittest.TestCase):
    BUDGET = 30 * GIB

    def floor(self, available_gib: float = 43.0, floor_gib: float = 10.0) -> build_budget.FloorReading:
        return build_budget.FloorReading(available_bytes=round(available_gib * GIB), floor_bytes=round(floor_gib * GIB),
                                         available_at=NOW.timestamp())

    def next_start(self, held: list[float], line: list[float], floor: build_budget.FloorReading | None = None,
                   admitted: list[float] | None = None, passed: list[float] | None = None) -> int | None:
        return build_budget.next_start([round(gib * GIB) for gib in held], [round(gib * GIB) for gib in line], self.BUDGET,
                                       floor or self.floor(), [round(gib * GIB) for gib in admitted or []],
                                       [round(gib * GIB) for gib in passed or []])

    def test_a_job_starts_only_when_its_charge_fits_beside_the_held_charges_the_reservation_and_the_floor(self) -> None:
        # a test kind starts beside a held heavy charge; a second heavy one does not
        self.assertEqual(self.next_start([20.4], [0.1]), 0)
        self.assertIsNone(self.next_start([20.4], [20.4]))
        self.assertEqual(self.next_start([5.0], [10.0, 10.0]), 0)  # the first waiter fits: it goes first

        # the first waiter that does not fit reserves its charge: a later small job passes, one that would not fit beside it waits
        self.assertEqual(self.next_start([20.4], [20.4, 0.1]), 1)
        self.assertEqual(self.next_start([5.0], [28.0, 2.0]), 1)  # 2 + 28 = 30 fits the budget
        self.assertIsNone(self.next_start([5.0], [28.0, 3.0]))  # 3 fits beside the held 5, but not beside the reserved 28
        # what started past the first waiter counts against its reservation: 25 + 5 + 5 > 30, so a second small job waits
        self.assertEqual(self.next_start([6.0], [25.0, 5.0], passed=[]), 1)
        self.assertIsNone(self.next_start([6.0, 5.0], [25.0, 5.0], passed=[5.0]))
        # only the first waiter reserves: the second, which does not fit either, holds nothing back from the third
        self.assertEqual(self.next_start([5.0], [28.0, 26.0, 1.0]), 2)

        # the floor: the reading less the floor and less the charges admitted since covers the charge
        self.assertEqual(self.next_start([], [15.0], self.floor(25.0)), 0)
        self.assertEqual(self.next_start([], [16.0], self.floor(25.0)), 0)  # 16 is more than the 15 that can ever be free: it runs alone
        self.assertEqual(self.next_start([], [12.0], self.floor(25.0), admitted=[3.0]), 0)
        self.assertIsNone(self.next_start([], [13.0], self.floor(25.0), admitted=[3.0]))
        # a first waiter the floor refuses lets a later job pass only when it fits in free memory beside the first waiter's charge
        self.assertIsNone(self.next_start([1.0], [16.0, 1.0], self.floor(25.0)))  # free 15: 16 + 1 does not fit; the 16 fits once the 1 ends
        self.assertEqual(self.next_start([], [16.0, 1.0], self.floor(25.0)), 0)  # nothing held and 15 free: the 16 never fits, so it runs alone
        self.assertEqual(self.next_start([15.0], [16.0, 1.0], self.floor(27.0)), 1)  # held 15 refuses the 16; free 17: 16 + 1 fits
        self.assertIsNone(self.next_start([15.0], [16.0, 1.0], self.floor(27.0), admitted=[0.5]))  # 0.5 admitted since: free 16.5

        # at most 12 run at once, however small the next
        self.assertEqual(self.next_start([0.1] * 11, [0.1]), 0)
        self.assertIsNone(self.next_start([0.1] * 12, [0.1]))

        # a charge over the budget is capped there, so it starts once nothing is held and never before
        self.assertEqual(self.next_start([], [40.0]), 0)
        self.assertIsNone(self.next_start([0.1], [40.0]))

        # the budget is the declared figure less what `ci: true` lines held at once, and lines with no `ci` take nothing off
        argv = ["just", "test"]
        runner = "_github-runner-1"
        lines = [record(argv, 3.0, ago(minutes=30), held=1200, account=runner),
                 record(argv, 5.0, ago(minutes=20), held=1200, account=runner),
                 record(argv, 9.0, ago(minutes=30), held=1200, account="anis"),
                 record(argv, 7.0, ago(minutes=30), held=1200)]
        bare = [{key: value for key, value in line.items() if key != "ci"} for line in lines]
        self.assertEqual(build_budget.effective_budget(30, lines, NOW.timestamp()), 22 * GIB)
        self.assertEqual(build_budget.effective_budget(30, lines[2:], NOW.timestamp()), 30 * GIB)
        self.assertEqual(build_budget.effective_budget(30, bare, NOW.timestamp()), 30 * GIB)
        self.assertEqual(build_budget.effective_budget(8, lines, NOW.timestamp()), build_budget.MIN_CHARGE_BYTES)


    NEVER = 24.7  # available GiB: 14.7 above the 10 GiB floor, under the 20.4 GiB of the Nodo main build

    def test_a_first_waiter_that_can_never_fit_runs_alone_when_nothing_is_held(self) -> None:
        never = self.floor(self.NEVER)
        self.assertTrue(build_budget.never_fits(round(20.4 * GIB), [], never))
        self.assertEqual(self.next_start([], [20.4, 0.1, 1.5], never), 0)  # it goes first, the small jobs behind it wait
        self.assertTrue(build_budget.runs_alone(round(20.4 * GIB), [], never))
        self.assertFalse(build_budget.runs_alone(round(20.4 * GIB), [GIB], never))  # something is held: it does not start yet
        # the most that can ever be free counts what the holders hold: 5 held lift 14.7 to 19.7, still under 20.4, and 6 reach 20.7
        self.assertTrue(build_budget.never_fits(round(20.4 * GIB), [5 * GIB], never))
        self.assertFalse(build_budget.never_fits(round(20.4 * GIB), [6 * GIB], never))
        self.assertIsNone(self.next_start([6.0], [20.4, 1.0], never))  # this head can fit once the 6 end: it reserves again

    def test_nothing_is_admitted_while_a_job_runs_alone(self) -> None:
        roomy = self.floor(60.0)
        self.assertEqual(self.next_start([20.4], [0.1], roomy), 0)  # beside an ordinary holder a small job starts
        self.assertIsNone(build_budget.next_start([round(20.4 * GIB)], [round(0.1 * GIB)], self.BUDGET, roomy, [], alone=True))

    def test_a_first_waiter_that_runs_alone_is_passed_by_small_jobs_for_the_bound_and_then_the_line_drains_for_it(self) -> None:
        never, bound = self.floor(self.NEVER), build_budget.ALONE_PASS_SECONDS
        held, line = [round(5.0 * GIB)], [round(20.4 * GIB), round(1.0 * GIB)]
        start = lambda waited: build_budget.next_start(held, line, self.BUDGET, never, [], waited=waited)  # noqa: E731
        self.assertEqual(start(0.0), 1)
        self.assertEqual(start(bound - 1), 1)
        self.assertIsNone(start(bound))
        # a stream of 1 GiB jobs, one at each 30 s poll, each living 20 polls: the head starts within the bound plus one hold of them
        smalls: list[int] = []  # the poll at which each running small job started
        passes = 0
        for poll in range(200):
            smalls = [began for began in smalls if poll - began < 20]
            holder = [round(5.0 * GIB)] * (poll < 3)  # a 5 GiB holder that ends at the third poll: the head starts once all end
            running = holder + [round(1.0 * GIB)] * len(smalls)
            reading = self.floor(self.NEVER - 5.0 * (poll < 3) - len(smalls))  # each running job takes its GiB out of what is available
            chosen = build_budget.next_start(running, line, self.BUDGET, reading, [], waited=poll * 30.0)
            if chosen == 0:
                self.assertLessEqual(poll * 30.0, bound + 20 * 30.0)
                self.assertGreater(passes, 0)  # small jobs did pass it before the bound
                return
            if chosen == 1:
                smalls.append(poll)
                passes += 1
        self.fail("the first waiter that runs alone did not start in 200 polls")

    def test_the_reservation_goes_to_the_first_waiter_that_can_fit_when_the_first_never_can(self) -> None:
        reading = self.floor(19.7)  # 9.7 GiB free above the floor beside a held 5, 14.7 once it ends
        held = [round(5.0 * GIB)]
        line = [round(charge * GIB) for charge in (20.4, 12.0, 1.0)]
        self.assertEqual(build_budget.reserver(held, line, self.BUDGET, reading), 1)  # the 20.4 can never fit, the 12 can
        self.assertIsNone(build_budget.reserver(held, line[:1], self.BUDGET, reading))
        self.assertIsNone(self.next_start([5.0], [20.4, 12.0, 1.0], reading))  # the 12 reserves: 12 + 1 is more than the 9.7 free
        self.assertEqual(self.next_start([5.0], [20.4, 12.0, 1.0], self.floor(25.0)), 1)  # 15 free: the 12 itself starts

    def test_a_16_gib_first_waiter_starts_though_a_stream_of_1_gib_jobs_follows_it(self) -> None:
        # The starvation probe of the review of 2638. A 15 GiB holder ends at poll 20; the 16 GiB first waiter cannot start
        # beside it. One 1 GiB job arrives at each poll and lives 20 polls; free memory above the floor is 25 GiB less the
        # small jobs running. Without the fit in free memory beside the reservation, 13 of them run at once, free memory
        # stays at 12 GiB and the first waiter never starts.
        smalls: list[int] = []  # the poll at which each running small job started
        for poll in range(100):
            smalls = [began for began in smalls if poll - began < 20]
            held = [15.0] * (poll < 20) + [1.0] * len(smalls)
            free = 25.0 - len(smalls)
            chosen = self.next_start(held, [16.0, 1.0], self.floor(10.0 + free), passed=[1.0] * len(smalls))
            if chosen == 0:
                return
            if chosen == 1:
                smalls.append(poll)
        self.fail("the 16 GiB first waiter did not start in 100 polls")


class FallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        self.history = self.directory / verify_history.HISTORY_FILE
        self.floor = self.directory / "floor.json"
        self.declaration = host_admission.validate_declaration({
            "schema_version": 1, "routes": {"engine": {"support": "supported", "agent_slots": 3}},
            "memory_budget_gib": 30,
            "verify_memory": {"floor_record": str(self.floor), "default_run_gib": 2, "repository_run_gib": {}}})
        self.write_history()
        self.write_floor()
        self.clock = lambda: NOW.timestamp()  # a fixed clock; a test that moves time replaces it
        patched = mock.patch.object(build_budget, "_history_cache", {})  # the process-lived cache, fresh for each test
        patched.start()
        self.addCleanup(patched.stop)

    def write_history(self) -> None:
        for step in range(6):
            line = record(["just", "test"], 2.0, ago(hours=step + 1))
            verify_history.append(self.history, {**line, "tree_peak_at": line["started"]})  # a peak is read at a time

    def write_floor(self, **changes: object) -> None:
        reading = {"available_bytes": 43 * GIB, "floor_bytes": 10 * GIB, "at": NOW.isoformat(),
                   "available_at": (NOW - timedelta(seconds=5)).isoformat(), **changes}
        self.floor.write_text(json.dumps({key: value for key, value in reading.items() if value is not None}))

    def decide(self, held: int, line: int) -> tuple[int | None, str]:
        """Three decisions of one process over `held` holders and `line` small waiters: the first's answer, what was said."""
        said = io.StringIO()
        with contextlib.redirect_stderr(said), mock.patch.object(build_budget, "_fallback_said", False):
            answers = [build_budget.inputs(self.declaration, self.history.parent, self.clock)
                       .next_start([GIB // 10] * held, [GIB // 10] * line, []) for _ in range(3)]
        self.assertEqual(len(set(answers)), 1)
        return answers[0], said.getvalue()

    def test_a_floor_record_rewritten_while_the_history_is_read_is_fresh_and_admits_by_memory(self) -> None:
        now = [NOW.timestamp()]
        self.clock = lambda: now[0]
        read = verify_history.read

        def read_slowly(path: Path, *opened: int) -> tuple[list[dict], int]:
            result = read(path, *opened)
            now[0] += 10  # the read takes 10 s, and the watcher rewrites the record at the new time
            self.write_floor(available_at=datetime.fromtimestamp(now[0], timezone.utc).isoformat())
            return result

        with mock.patch.object(verify_history, "read", read_slowly):
            admission = build_budget.inputs(self.declaration, self.history.parent, self.clock)
            self.assertIsNone(admission.unread)
            self.assertIsNotNone(admission.budget)
            self.assertEqual(admission.floor.available_at, now[0])
            self.assertEqual(self.decide(11, 1), (0, ""))  # by memory: the twelfth job starts, where the count of four waits

    def test_a_floor_record_up_to_5_s_ahead_is_read_and_one_further_ahead_is_refused(self) -> None:
        for ahead in (2, 5):
            with self.subTest(ahead=ahead):
                self.write_floor(available_at=(NOW + timedelta(seconds=ahead)).isoformat())
                admission = build_budget.inputs(self.declaration, self.history.parent, self.clock)
                self.assertIsNone(admission.unread)
                self.assertIsNotNone(admission.floor)
                self.assertEqual(admission.floor.available_at, NOW.timestamp())  # clamped to now
                self.assertEqual(admission.floor.since, NOW.timestamp() + ahead - build_budget.FLOOR_AHEAD_SECONDS)  # not to now
                self.assertEqual(admission.floor.sampled, NOW.timestamp() + ahead - build_budget.FLOOR_AHEAD_SECONDS)  # nor is it settled by now
                self.assertEqual(self.decide(11, 1), (0, ""))  # by memory: the twelfth job starts

        for ahead in (5.5, 30):
            with self.subTest(ahead=ahead):
                self.write_floor(available_at=(NOW + timedelta(seconds=ahead)).isoformat())
                with contextlib.redirect_stderr(io.StringIO()):
                    admission = build_budget.inputs(self.declaration, self.history.parent, self.clock)
                self.assertEqual(admission.unread, "floor record")
                self.assertIsNone(admission.floor)
                answer, said = self.decide(4, 5)
                self.assertIsNone(answer)  # the count of four waits
                self.assertEqual(len(said.splitlines()), 1, said)
                self.assertIn("stamped in the future", said)

    def test_two_readers_of_one_floor_sample_count_admissions_from_the_same_time(self) -> None:
        stamp = NOW + timedelta(seconds=5)
        self.write_floor(available_at=stamp.isoformat())
        since = []
        for reader in (NOW, NOW + timedelta(seconds=2), NOW + timedelta(seconds=7)):  # the last reads the stamp as in the past
            admission = build_budget.inputs(self.declaration, self.history.parent, lambda: reader.timestamp())
            since.append(admission.floor.since)
        self.assertEqual(since, [stamp.timestamp() - build_budget.FLOOR_AHEAD_SECONDS] * 3)

    def test_a_history_that_is_unreadable_or_a_link_falls_back_whatever_the_cache_holds(self) -> None:
        build_budget.inputs(self.declaration, self.history.parent, self.clock)  # cached
        real_open = os.open

        def refuse(path: object, *args: object, **options: object) -> int:  # a mode-zero file reads under root: refuse the open itself
            if Path(os.fsdecode(path)) == self.history:
                raise PermissionError(13, "Permission denied")
            return real_open(path, *args, **options)

        with mock.patch.object(os, "open", refuse), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread, "slot history")
        self.assertIsNone(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread)

        original = self.directory / "original.jsonl"
        self.history.rename(original)
        self.history.symlink_to(original)  # the same inode behind a link: `stat` follows it, the reader's open does not
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread, "slot history")

    def test_a_decision_that_falls_back_on_the_floor_record_leaves_the_parsed_history_for_the_next(self) -> None:
        reads = mock.Mock(wraps=verify_history.read)
        self.floor.unlink()
        with mock.patch.object(verify_history, "read", reads), contextlib.redirect_stderr(io.StringIO()):
            for _ in range(2):
                self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread, "floor record")
            self.assertEqual(reads.call_count, 1)
            self.write_floor()
            self.assertIsNone(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread)
            self.assertEqual(reads.call_count, 1)

    def test_a_charge_measured_over_the_window_reverts_when_a_sample_leaves_it_between_two_decisions(self) -> None:
        kind = verify_history.job_kind(REPOSITORY, ["just", "test"])
        self.history.unlink()
        ends = [ago(days=6, hours=23)] + [ago(days=3, hours=step) for step in range(4)]  # the first leaves the window an hour on
        for ended in ends:
            line = record(["just", "test"], 3.0, ended)
            verify_history.append(self.history, {**line, "tree_peak_at": line["started"]})
        first = build_budget.inputs(self.declaration, self.history.parent, self.clock)
        self.assertEqual(first.table[kind], 3 * GIB)
        later = NOW.timestamp() + 2 * 3600  # the oldest sample is out of the window: four are left
        self.write_floor(available_at=datetime.fromtimestamp(later - 5, timezone.utc).isoformat())
        second = build_budget.inputs(self.declaration, self.history.parent, lambda: later)
        self.assertEqual(second.table[kind], build_budget.UNMEASURED_BYTES)

    def test_a_second_decision_on_an_unchanged_history_does_not_parse_it_again(self) -> None:
        reads = mock.Mock(wraps=verify_history.read)
        with mock.patch.object(verify_history, "read", reads):
            first = build_budget.inputs(self.declaration, self.history.parent, self.clock)
            second = build_budget.inputs(self.declaration, self.history.parent, self.clock)
            self.assertEqual(reads.call_count, 1)
            self.assertEqual((second.budget, second.table), (first.budget, first.table))

            line = record(["just", "lint"], 3.0, ago(minutes=1))
            verify_history.append(self.history, {**line, "tree_peak_at": line["started"]})  # its size and mtime change
            third = build_budget.inputs(self.declaration, self.history.parent, self.clock)
            self.assertEqual(reads.call_count, 2)
            kind = verify_history.job_kind(REPOSITORY, ["just", "lint"])
            self.assertNotIn(kind, first.table)
            self.assertEqual(third.table[kind], 8 * GIB)  # one run: unmeasured, charged 8 GiB

            self.history.write_text("not json\n")  # garbled: the next decision falls back, as it does without a cache
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread, "slot history")
                self.history.unlink()
                self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread, "slot history")

    def append_ci_hold(self, started: datetime, peak_gib: float = 10.0) -> None:
        line = verify_history.entry(REPOSITORY, ["just", "ci"], started, 0.0, 60.0, 0, None, account="_github-runner-1",
                                    tree_peak_bytes=round(peak_gib * GIB))
        verify_history.append(self.history, {**line, "tree_peak_at": line["started"]})

    def test_a_decision_made_while_another_derives_the_table_and_peak_never_sees_a_partial_one(self) -> None:
        self.append_ci_hold(ago(hours=1))  # a CI hold of 10 GiB: the budget is 20 of the declared 30
        seen: list[build_budget.Admission] = []
        began = []
        held_peak = build_budget.ci_held_peak

        def peak_with_a_second_reader(*args: object) -> int:
            if not began:  # the second reader's own derivation passes straight through
                began.append(True)
                reader = threading.Thread(target=lambda: seen.append(build_budget.inputs(
                    self.declaration, self.history.parent, self.clock)))
                reader.start()
                reader.join()
            return held_peak(*args)

        with mock.patch.object(build_budget, "ci_held_peak", peak_with_a_second_reader):
            first = build_budget.inputs(self.declaration, self.history.parent, self.clock)
        self.assertEqual((first.budget, seen[0].budget), (20 * GIB, 20 * GIB))

    def test_a_peak_cached_at_the_start_of_a_hold_is_not_kept_for_the_rest_of_its_span(self) -> None:
        self.append_ci_hold(NOW)  # holds from exactly now to a minute on: no overlap with the window at now, 10 GiB after it
        at = lambda seconds: self.set_clock(NOW.timestamp() + seconds)  # noqa: E731
        at(0)
        self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).budget, 30 * GIB)
        at(10)
        self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).budget, 20 * GIB)

    def set_clock(self, now: float) -> None:
        self.clock = lambda: now
        self.write_floor(available_at=datetime.fromtimestamp(now - 5, timezone.utc).isoformat())

    def test_a_history_unlinked_between_the_key_and_the_read_is_read_from_the_file_the_key_was_taken_from(self) -> None:
        read = verify_history.read

        def unlink_then_read(path: Path, *opened: int) -> tuple[list[dict], int]:
            path.unlink()  # the file goes after it was opened, as the key was taken from it
            return read(path, *opened)

        with mock.patch.object(verify_history, "read", unlink_then_read):
            admission = build_budget.inputs(self.declaration, self.history.parent, self.clock)
        self.assertIsNone(admission.unread)
        self.assertEqual(admission.table[verify_history.job_kind(REPOSITORY, ["just", "test"])], 2 * GIB)  # its six lines, not none
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(build_budget.inputs(self.declaration, self.history.parent, self.clock).unread, "slot history")

    def test_a_held_alone_claim_admits_nothing_when_the_floor_reading_is_stale_or_unreadable(self) -> None:
        self.floor.unlink()  # the count fallback decides: with no alone claim a small job waits behind 1 holder and starts
        said = io.StringIO()
        with contextlib.redirect_stderr(said), mock.patch.object(build_budget, "_fallback_said", False):
            admission = build_budget.inputs(self.declaration, self.history.parent, self.clock)
        self.assertIsNone(admission.floor)
        self.assertEqual(admission.next_start([20 * GIB], [GIB // 10]), 0)
        self.assertIsNone(admission.next_start([20 * GIB], [GIB // 10], alone=True))  # a holder runs alone: nothing starts

    def test_an_unreadable_history_or_floor_record_admits_four_at_a_time_and_says_so_once(self) -> None:
        # inputs that read: the budget decides (up to 12 small jobs at once), and nothing is said
        self.assertEqual(self.decide(11, 1), (0, ""))
        self.assertEqual(self.decide(12, 1), (None, ""))

        no_budget = {key: value for key, value in self.declaration.items() if key != "memory_budget_gib"}
        self.assertIsNone(build_budget.inputs(no_budget, self.directory, self.clock))
        self.assertEqual(build_budget.FLOOR_STALE_SECONDS, verify_slot.MEMORY_STALE_SECONDS)  # the watcher's bound
        self.assertEqual(host_admission.memory_budget_gib(no_budget), None)
        self.assertEqual(host_admission.memory_budget_gib(self.declaration), 30)
        for bad in (0, -1, True, "30", None, float("inf")):
            with self.assertRaises(host_admission.DeclarationError, msg=repr(bad)):
                host_admission.validate_declaration({**self.declaration, "memory_budget_gib": bad})
        self.assertEqual(host_admission.validate_declaration({**self.declaration, "memory_budget_gib": 0.5})
                         ["memory_budget_gib"], 0.5)

        def unreadable_history() -> None:
            self.history.unlink()
            self.history.mkdir()

        def garbage_history() -> None:
            self.history.write_text("not a record\n")

        def stale(name: str) -> None:
            at = (NOW - timedelta(seconds=verify_slot.MEMORY_STALE_SECONDS + 1)).isoformat()
            self.write_floor(**{name: at})

        cases = {
            "history": [lambda: self.history.unlink(), unreadable_history, garbage_history],
            "floor record": [
                lambda: self.floor.unlink(),
                lambda: self.floor.write_text("{"),
                lambda: self.floor.write_text("[]"),
                lambda: self.write_floor(available_bytes="43"),
                lambda: self.write_floor(floor_bytes=None),
                lambda: self.write_floor(available_at=None),
                lambda: self.write_floor(available_at="yesterday"),
                lambda: self.write_floor(available_at=NOW.replace(tzinfo=None).isoformat()),
                lambda: self.write_floor(available_at=(NOW + timedelta(seconds=30)).isoformat()),
                lambda: stale("available_at"),
            ],
        }
        for name, breakers in cases.items():
            for index, breaker in enumerate(breakers):
                with self.subTest(input=name, case=index):
                    self.setUp()
                    breaker()
                    answer, said = self.decide(3, 5)
                    self.assertEqual(answer, 0)  # the fourth starts
                    answer, said = self.decide(4, 5)
                    self.assertIsNone(answer)  # a fifth waits, however small
                    self.assertEqual(self.decide(11, 1)[0], None)  # never admits more than four
                    self.assertEqual(len(said.splitlines()), 1, said)  # one line over three decisions
                    self.assertIn(name, said)
                    self.assertIn("four", said)


if __name__ == "__main__":
    unittest.main()
