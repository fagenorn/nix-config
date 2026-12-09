"""Contract tests for the owner-decision count read from the engine's run records (issue 2529).

Each case writes run directories with the ledger's own writer and reads them back through
`agent_tools.delivery.owner_stops`, which counts an owner decision once: a child run's stop, and a stop a
run reaches alone, but not the parent's echo of a child's stop.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_ledger, owner_stops

TIER = "fast"  # stdlib and temporary directories only

DAY = {"first": "2026-12-01T10:00:00Z", "second": "2026-12-02T10:00:00Z", "ninth": "2026-12-09T10:00:00Z"}
OWNER = "owner-decision"


class Records:
    """A runs root of toy run directories, each written through the ledger's own writer."""

    def __init__(self, test: unittest.TestCase) -> None:
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.procedures = self.root / "procedures"
        self.procedures.mkdir()
        for name in ("deliver", "build"):
            (self.procedures / f"{name}.json").write_text(
                json.dumps({"steps": [], "inputs": [], "stops": {}}), encoding="utf-8")
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.count = 0

    def run(self, issue: int, procedure: str, parent: Path | None = None) -> Path:
        self.count += 1
        return engine_ledger.create_run(
            project="example/project", issue=issue, procedure=procedure, procedures_dir=self.procedures,
            platform_revision="0" * 40, host="host-a", inputs={}, root=self.runs,
            now=datetime(2026, 12, 1, 0, 0, self.count, tzinfo=timezone.utc), token="abcd",
            parent=parent.name if parent else None)

    def call(self, parent: Path, step: str, visit: int, child: Path, index: int = 0) -> None:
        engine_ledger.append_event(parent, {"event": "call", "at": DAY["first"], "step": step, "visit": visit,
                                            "child": child.name, "index": index, "items": 1})

    def taken(self, run: Path, step: str, visit: int, outcome: str, to: str, at: str = DAY["first"]) -> None:
        engine_ledger.append_event(run, {"event": "transition_taken", "at": at, "step": step, "visit": visit,
                                         "outcome": outcome, "to": to})

    def stop(self, run: Path, step: str, stop: str, at: str = DAY["first"], need: str = OWNER, **more: str) -> None:
        engine_ledger.append_event(run, {"event": "stop_reached", "at": at, "step": step, "stop": stop,
                                         "need": need, **more})

    def counted(self, since: str = "2026-12-01", until: str = "2026-12-08") -> owner_stops.Count:
        return owner_stops.count(self.runs, since, until)


class OwnerStopsTest(unittest.TestCase):
    def test_a_child_stop_and_its_echo_count_once_and_a_stop_a_run_reaches_alone_counts_once(self):
        records = Records(self)
        parent, child = records.run(2529, "deliver"), None
        child = records.run(2529, "build", parent)
        records.call(parent, "building", 1, child)
        records.stop(child, "build-step", "prove-unresolved")
        records.stop(parent, "building", "prove-unresolved", echoes=child.name)
        alone = records.run(2530, "deliver")
        records.stop(alone, "verify", "test-passes")
        counted = records.counted()
        self.assertEqual(counted.events, {"prove-unresolved": 2, "test-passes": 1})
        self.assertEqual(counted.decisions, {"prove-unresolved": 1, "test-passes": 1})

    def test_an_old_record_with_no_echo_pairs_each_parent_stop_with_the_child_stop_of_the_step_it_called(self):
        records = Records(self)
        parent = records.run(2529, "deliver")
        first, second = records.run(2529, "build", parent), records.run(2529, "build", parent)
        records.call(parent, "building", 1, first)
        records.stop(first, "build-step", "prove-unresolved")
        records.taken(parent, "building", 1, "held", "needs-owner")
        records.stop(parent, "building", "prove-unresolved")
        records.call(parent, "building", 2, second)  # the continue rewound the call to a new visit and child
        records.stop(second, "build-step", "test-passes", at=DAY["second"])
        records.taken(parent, "building", 2, "held", "needs-owner", at=DAY["second"])
        records.stop(parent, "building", "test-passes", at=DAY["second"])
        records.stop(parent, "verify", "test-passes", at=DAY["second"])  # a step with no call: its own stop
        counted = records.counted()
        self.assertEqual(counted.events, {"prove-unresolved": 2, "test-passes": 3})
        self.assertEqual(counted.decisions, {"prove-unresolved": 1, "test-passes": 2})

    def test_a_grandchild_stop_counts_once_through_two_echoes_of_either_shape(self):
        records = Records(self)
        top, middle, bottom = records.run(2529, "deliver"), None, None
        middle = records.run(2529, "build", top)
        bottom = records.run(2529, "build", middle)
        records.call(top, "building", 1, middle)
        records.call(middle, "inner", 1, bottom)
        records.stop(bottom, "step", "test-passes")
        records.stop(middle, "inner", "test-passes", echoes=bottom.name)
        records.taken(top, "building", 1, "held", "needs-owner")
        records.stop(top, "building", "test-passes")  # the old shape
        self.assertEqual(records.counted().decisions, {"test-passes": 1})

    def test_a_call_step_stop_past_its_visit_bound_is_the_parents_own_not_an_echo_of_the_visit_before(self):
        records = Records(self)
        parent, child = records.run(2529, "deliver"), None
        child = records.run(2529, "build", parent)
        records.call(parent, "resync-verify", 1, child)
        records.stop(child, "restack", "test-passes")
        records.taken(parent, "resync-verify", 1, "held", "needs-owner")
        records.stop(parent, "resync-verify", "test-passes", echoes=child.name)
        records.taken(parent, "resync-verify", 2, "exhausted", "restack")  # the next entry is past the bound
        records.stop(parent, "resync-verify", "test-passes")  # no echoes: the engine wrote it for a stop of its own
        counted = records.counted()
        self.assertEqual((counted.events, counted.decisions), ({"test-passes": 3}, {"test-passes": 2}))

    def test_a_stop_that_names_a_child_holding_no_owner_decision_is_not_an_echo_and_counts(self):
        records = Records(self)
        parent, child = records.run(2529, "deliver"), None
        child = records.run(2529, "build", parent)
        records.call(parent, "building", 1, child)
        records.stop(child, "child-stop", "retry-later", need="retry")  # the parent maps it to an owner decision
        records.stop(parent, "building", "needs-owner", echoes=child.name)
        self.assertEqual(records.counted().decisions, {"needs-owner": 1})

    def test_only_owner_decision_stops_inside_the_window_count(self):
        records = Records(self)
        run = records.run(2529, "deliver")
        records.stop(run, "a", "test-passes", at=DAY["first"])
        records.stop(run, "b", "test-passes", at=DAY["ninth"])
        records.stop(run, "c", "stopped-by-request", need="retry")
        counted = records.counted()
        self.assertEqual((counted.events, counted.decisions), ({"test-passes": 1}, {"test-passes": 1}))

    def test_a_run_the_ledger_refuses_is_named_and_the_rest_still_count(self):
        records = Records(self)
        good = records.run(2529, "deliver")
        records.stop(good, "a", "test-passes")
        bad = records.run(2530, "deliver")
        (bad / "events.jsonl").write_text("not json\n", encoding="utf-8")
        counted = records.counted()
        self.assertEqual(counted.decisions, {"test-passes": 1})
        self.assertEqual(counted.unreadable, [bad.name])

    def test_a_window_that_ends_before_it_starts_is_refused_not_counted_as_empty(self):
        records = Records(self)
        err = io.StringIO()
        with redirect_stderr(err):
            code = owner_stops.main(["--runs", str(records.runs), "--since", "2026-12-08", "--until", "2026-12-01"])
        self.assertEqual(code, 2)
        self.assertIn("--since", err.getvalue())

    def test_the_command_prints_the_counts_as_one_json_line(self):
        records = Records(self)
        run = records.run(2529, "deliver")
        records.stop(run, "a", "test-passes")
        out = io.StringIO()
        with redirect_stdout(out):
            code = owner_stops.main(["--runs", str(records.runs), "--since", "2026-12-01", "--until", "2026-12-08"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), {"events": {"test-passes": 1}, "decisions": {"test-passes": 1},
                                                      "unreadable": []})


if __name__ == "__main__":
    unittest.main()
