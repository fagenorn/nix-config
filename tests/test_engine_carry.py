"""The carry of a stopped child run (`agent_tools.delivery.engine_carry`, issue 2248): which child a continue carries.

The ledgers are built by hand under a temporary runs root, the shipped `default` procedure being the root's and
`outline-build` the child's, and the head of a worktree is read through a dictionary."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_carry, engine_ledger, engine_rounds
from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"  # ledgers are written to a temporary directory; no repository is built and no child runs

T0 = datetime(2026, 12, 2, tzinfo=timezone.utc)
INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
TREE = "/work/tree"
HEAD, MOVED = "a" * 40, "b" * 40


def at(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def procedure(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))


class CarryTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-carry-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        patch = mock.patch.object(engine_ledger, "runs_root", return_value=self.base)
        patch.start()
        self.addCleanup(patch.stop)
        self.root = self.run_of("default", "ab12")
        self.child = self.run_of("outline-build", "cd34", parent=self.root.name)
        self.default, self.build = procedure("default"), procedure("outline-build")

    def run_of(self, name: str, token: str, parent: str | None = None) -> Path:
        return engine_ledger.create_run(
            project="project", issue=7, procedure=name, procedures_dir=PROCEDURES, platform_revision="revision",
            host="host", inputs=INPUTS, now=T0, token=token, root=self.base, parent=parent)

    @staticmethod
    def append(run: Path, *events: dict) -> None:
        for event in events:
            engine_ledger.append_event(run, event)

    def stopped_child(self, *, stop: str = "direct-fix", head: str | None = HEAD, extra: tuple = ()) -> list[dict]:
        """The child at `stop` after a fix process in TREE, the root stopped through its `build` call; the root's ledger."""
        self.append(self.child,
                    {"event": "process_started", "at": at(1), "step": "lite-fix", "visit": 1, "pid": 5,
                     "started": at(1), "cwd": TREE},
                    {"event": "stop_reached", "at": at(2), "step": "lite-fix", "stop": stop, "need": "owner-decision",
                     **({"head": head} if head else {})})
        self.append(self.root,
                    {"event": "step_entered", "at": at(3), "step": "build", "visit": 1, "stage": "building"},
                    {"event": "call", "at": at(3), "step": "build", "visit": 1, "child": self.child.name,
                     "index": 0, "items": 1 + len(extra)},
                    *extra,
                    {"event": "stop_reached", "at": at(4), "step": "build", "stop": "direct-fix",
                     "need": "owner-decision"})
        return engine_ledger.replay(self.root / "events.jsonl")

    def carried(self, ledger: list[dict], heads: dict | None = None) -> dict | None:
        return engine_carry.carried_child(self.root, ledger, self.default,
                                          lambda cwd: (heads if heads is not None else {TREE: HEAD}).get(cwd))

    def test_carried_child_names_the_single_child_stopped_at_an_again_stop_at_the_same_head(self):
        self.assertEqual(self.carried(self.stopped_child()), {"step": "build", "child": self.child.name})

    def test_carried_child_is_none_when_the_head_moved(self):
        self.assertIsNone(self.carried(self.stopped_child(), {TREE: MOVED}))

    def test_carried_child_is_none_when_the_child_stop_declares_no_again(self):
        self.assertIsNone(self.carried(self.stopped_child(stop="split-slice")))

    def test_carried_child_is_none_when_the_call_visit_named_two_children(self):
        second = {"event": "call", "at": at(3), "step": "build", "visit": 1, "child": self.child.name,
                  "index": 1, "items": 2}
        self.assertIsNone(self.carried(self.stopped_child(extra=(second,))))

    def test_carried_child_is_none_when_the_stop_recorded_no_head(self):
        self.assertIsNone(self.carried(self.stopped_child(head=None)))

    def test_stop_head_reads_the_worktree_of_the_last_again_step(self):
        self.stopped_child()
        self.append(self.child, {"event": "process_started", "at": at(5), "step": "lite-fix", "visit": 2, "pid": 6,
                                 "started": at(5), "cwd": "/work/other"})
        heads = {TREE: HEAD, "/work/other": MOVED}

        self.assertEqual(engine_carry.stop_head(self.child, self.build, "direct-fix", heads.get), MOVED)

    def test_stop_head_is_none_for_a_stop_without_again(self):
        self.stopped_child()

        self.assertIsNone(engine_carry.stop_head(self.child, self.build, "split-slice", lambda cwd: HEAD))

    CARRYING = {"event": "run_continued", "at": at(5), "step": "route", "carry": {"step": "build", "child": "c"}}
    ENTERED = {"event": "step_entered", "at": at(6), "step": "build", "visit": 2, "stage": "building"}

    def test_carried_is_none_once_a_call_event_for_the_step_follows_the_carrying_continue(self):
        call = {"event": "call", "at": at(7), "step": "build", "visit": 2, "child": "c", "index": 0, "items": 1}

        self.assertEqual(engine_carry.carried([self.CARRYING, self.ENTERED], "build"), "c")
        self.assertIsNone(engine_carry.carried([self.CARRYING, self.ENTERED, call], "build"))

    def test_carried_is_none_once_a_stop_follows_the_carrying_continue(self):
        stop = {"event": "stop_reached", "at": at(7), "step": "build", "stop": "direct-fix", "need": "owner-decision"}

        self.assertIsNone(engine_carry.carried([self.CARRYING, self.ENTERED, stop], "build"))

    def test_carried_survives_a_continue_without_carry_that_follows_it(self):
        again = {"event": "run_continued", "at": at(7), "step": "build", "visit": 2}

        self.assertEqual(engine_carry.carried([self.CARRYING, self.ENTERED, again], "build"), "c")
        self.assertIsNone(engine_carry.carried([self.CARRYING, self.ENTERED, again], "verification"))

    def test_an_answered_spawn_of_an_earlier_visit_of_a_carried_child_does_not_read_a_new_answer(self):
        self.append(self.child, {"event": "process_started", "at": at(1), "step": "lite-fix", "visit": 1, "pid": 5,
                                 "started": at(1), "answered": True})
        self.append(self.root,
                    {"event": "stop_reached", "at": at(2), "step": "build", "stop": "direct-fix",
                     "need": "owner-decision"},
                    {"event": "run_continued", "at": at(10), "step": "route", "answer": "A\n"},
                    {"event": "step_entered", "at": at(11), "step": "build", "visit": 2, "stage": "building"},
                    {"event": "call", "at": at(11), "step": "build", "visit": 2, "child": self.child.name,
                     "index": 0, "items": 1})

        self.assertEqual(engine_rounds.record_unread(self.root), "direct-fix")


if __name__ == "__main__":
    unittest.main()
