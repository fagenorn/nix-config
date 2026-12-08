"""The cut harness of the stubbed delivery: a run killed straight after one ledger write, then continued.

`tests/engine_cut_sweep.py` runs the engine through `tests/fixtures/engine-stubbed-run/cut_engine.py`, which
kills the whole process group right after the write that makes a named cut point. These cases prove the harness
itself: where the kill lands, that it waits for the cut run's processes, that it names a point never reached, that
no thread writes after the kill, and that a deliberately broken continue is told apart from a sound one.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import unittest

from tests.engine_cut_sweep import (BROKEN_CUT, NAMED, OUTLINE_ANSWERED, OUTLINE_SAMPLE, RECORD, RECORD_OUTLINE,
                                    RESULT_NAME, SAMPLE, CutPoint, CutSweep, OutlineCutSweep, cut_at, cut_points, deliver, end_spawned,
                                    live_started, read_record, record_problems, select, settle, write_record)
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED, StubbedRun
from tests.guard_policy_world import REPO_ROOT
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "nightly"  # walks the stubbed delivery once per cut point
PROBE = REPO_ROOT / "tests/fixtures/engine-stubbed-run/cut_spawn_probe.py"

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class CutHarnessTest(Scenario):
    def test_a_cut_after_the_implement_session_id_is_recorded_ends_the_engine_before_its_process_starts(self):
        run = self.stubbed()
        point = CutPoint("direct#1", "session_starting", "implement", 1, 1)

        cut_at(run, point)

        direct = self.child(run, "direct")
        events = StubbedRun.events(direct)
        self.assertEqual((events[-1]["event"], events[-1]["step"]), ("session_starting", "implement"))
        self.assertEqual([e for e in events if e["event"] == "process_started" and e.get("step") == "implement"], [])
        self.assertEqual([k for k in self.keys(run) if k == "implement"], [])
        self.assertEqual(cut_points(run.tmp / "cuts.log")[-1], point)

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        implement = [launch for launch in run.launches() if launch["key"] == "implement"]
        self.assertEqual(len(implement), 1)
        argv = implement[0]["argv"]
        self.assertEqual(argv[argv.index("--session-id") + 1], events[-1]["session"])
        self.assertNotIn("--resume", argv)
        self.assertEqual([p["state"] for p in run.pulls()], ["MERGED"])

    def test_a_cut_after_a_process_started_waits_for_that_process_to_end(self):
        run = self.stubbed(replies={"implement": {**IMPLEMENTED, "sleep": 3}})

        cut_at(run, CutPoint("direct#1", "process_started", "implement", 1, 1))

        events = StubbedRun.events(self.child(run, "direct"))
        self.assertEqual((events[-1]["event"], events[-1]["step"]), ("process_started", "implement"))
        self.assertEqual(live_started(run), [])

    def test_a_cut_point_the_run_never_reaches_fails_naming_it(self):
        run = self.stubbed()

        with self.assertRaises(AssertionError) as raised:
            cut_at(run, CutPoint("direct#1", "session_starting", "no-such-step", 1, 1))

        self.assertEqual(str(raised.exception),
                         "cut point direct#1 session_starting no-such-step.1 #1 never reached: exit 0")

    def test_a_cut_inside_the_parallel_review_group_leaves_no_write_after_the_cut(self):
        run = self.stubbed()

        # the command member enters just before the agent member's thread writes its own events
        cut_at(run, CutPoint("direct#1", "step_entered", "lite-independent", 1, 1))

        events = StubbedRun.events(self.child(run, "direct"))
        self.assertEqual((events[-1]["event"], events[-1]["step"], events[-1]["visit"]),
                         ("step_entered", "lite-independent", 1))
        logged = cut_points(run.tmp / "cuts.log")
        lines = sum(len(StubbedRun.events(directory)) for directory in run.run_dirs())
        files = sum(1 for directory in run.run_dirs() if (directory / "results").is_dir()
                    for path in (directory / "results").iterdir() if RESULT_NAME.fullmatch(path.name))
        self.assertEqual(sum(1 for p in logged if p.event != "result-file"), lines)
        self.assertEqual(sum(1 for p in logged if p.event == "result-file"), files)

    def test_a_broken_continue_launches_the_answered_implement_session_afresh_under_its_own_id(self):
        run = self.stubbed()

        cut_at(run, BROKEN_CUT)
        done = deliver(run, broken=True)

        implement = [launch for launch in run.launches() if launch["key"] == "implement"]
        self.assertEqual(len(implement), 2)
        ids = set()
        for launch in implement:
            argv = launch["argv"]
            ids.add(argv[argv.index("--session-id") + 1])
            self.assertNotIn("--resume", argv)
        self.assertEqual(len(ids), 1)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout, "")
        self.assertIn("gave no structured reply", done.stderr)

    def test_a_cut_run_process_still_alive_at_the_deadline_fails_the_cut_naming_it(self):
        run = self.stubbed(replies={"implement": {**IMPLEMENTED, "sleep": 600}})
        point = CutPoint("direct#1", "process_started", "implement", 1, 1)

        deliver(run, cut=point, log=run.tmp / "cuts.log")
        with self.assertRaises(AssertionError) as raised:
            settle(run, wait=1.0)

        self.assertTrue(str(raised.exception).startswith("cut run processes still alive after 1.0 s: ["),
                        str(raised.exception))
        deadline = time.monotonic() + 5
        while live_started(run) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(live_started(run), [])

    def test_a_process_spawned_just_before_the_cut_that_the_ledger_never_recorded_is_still_found(self):
        run = self.stubbed()
        runs = run.world.home / ".agents/state/engine/runs/probe-run"
        runs.mkdir(parents=True)
        (runs / "run.json").write_text(json.dumps({"procedure": "direct", "sequence": 1}), encoding="utf-8")
        (runs / "events.jsonl").write_text("", encoding="utf-8")
        point = CutPoint("direct#1", "step_entered", "x", 1, 1)
        env = {**run.env, "ENGINE_CUT_AT": json.dumps(point.to_json()), "ENGINE_CUT_LOG": str(run.tmp / "cuts.log")}
        run.test.addCleanup(end_spawned, run)

        done = subprocess.run([sys.executable, str(PROBE), str(runs)], cwd=run.fixture.root, env=env,
                              start_new_session=True, capture_output=True, text=True, timeout=60)

        self.assertEqual(done.returncode, -signal.SIGKILL, done.stdout + done.stderr)
        pid = int(done.stdout.split()[0])
        self.assertEqual([e["event"] for e in StubbedRun.events(runs)], ["step_entered"])
        self.assertEqual(live_started(run), [pid])
        with self.assertRaises(AssertionError) as raised:
            settle(run, wait=1.0)
        self.assertIn(str(pid), str(raised.exception))
        deadline = time.monotonic() + 5
        while live_started(run) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(live_started(run), [])


class ReferenceWorldTest(CutSweep):
    """A class of its own, so that its reference run is not the cached one of `CutSweepDailyTest`."""

    def test_the_reference_run_leaves_no_fake_forge_environment_for_the_cut_worlds(self):
        before = dict(os.environ)

        self.reference()

        self.assertEqual(dict(os.environ), before)


class EveryCut:
    """The two members every delivery the sweep walks has: its committed record still matches the uninterrupted run,
    and each of its cut points continued ends where that run ends."""
    RECORD = RECORD
    REQUIRED = frozenset((*NAMED, *SAMPLE))

    def test_the_uninterrupted_run_matches_the_committed_record(self):
        live, _ = self.reference()
        if os.environ.get("ENGINE_CUT_RECORD") == "write":
            write_record(live, self.RECORD)
            return

        self.assertEqual(record_problems(read_record(self.RECORD), live), [])

    def test_every_cut_point_continued_ends_where_the_uninterrupted_run_ends(self):
        reference, points = self.reference()
        self.assertTrue(self.REQUIRED <= set(points))
        chosen = select(points, os.environ.get("ENGINE_CUT_SWEEP_SLICE"), os.environ.get("ENGINE_CUT_SWEEP_ONLY"))
        self.assertTrue(chosen)
        print(f"cut sweep: {len(points)} cut points, {len(chosen)} selected", file=sys.stderr)

        for point in chosen:
            with self.subTest(cut=point.name()):
                started = time.monotonic()
                name, failures = self.cut_and_continue([point], reference)
                seconds = time.monotonic() - started
                print(f"cut done: {name}: {seconds:.1f} s, {'pass' if not failures else 'FAIL'}", file=sys.stderr)
                self.assertEqual(failures, [])


class CutSweepDailyTest(EveryCut, CutSweep):
    def test_the_sampled_chain_and_a_broken_continue_end_as_the_rule_says(self):
        reference, _ = self.reference()

        started = time.monotonic()
        _, chain = self.cut_and_continue(SAMPLE, reference)
        chain_seconds = time.monotonic() - started
        reached = self.cuts_reached
        started = time.monotonic()
        _, broken = self.cut_and_continue([BROKEN_CUT], reference, broken=True)
        broken_seconds = time.monotonic() - started
        print(f"rehearsal: chain {chain_seconds:.1f} s, {reached} of 4 cuts reached; broken {broken_seconds:.1f} s",
              file=sys.stderr)

        self.assertEqual(chain, [])
        prefix = f"cut after {BROKEN_CUT.name()}: "
        self.assertTrue(all(line.startswith(prefix) for line in broken), broken)
        mutating = re.escape(prefix) + r"mutates step implement launched fresh ([2-9]|[1-9][0-9]+) times, uninterrupted 1"
        session = re.escape(prefix) + r"session \S+ launched fresh ([2-9]|[1-9][0-9]+) times"
        self.assertTrue(any(re.fullmatch(mutating, line) for line in broken), broken)
        self.assertTrue(any(re.fullmatch(session, line) for line in broken), broken)


class OutlineCutSweepDailyTest(EveryCut, OutlineCutSweep):
    """The same two members over the outline delivery, whose slices build in parallel lanes."""
    RECORD = RECORD_OUTLINE
    REQUIRED = frozenset((*OUTLINE_SAMPLE, *OUTLINE_ANSWERED))


if __name__ == "__main__":
    unittest.main()
