"""A stopped engine run reaches its sprint's manager: one inbox message per stop and a wake.

Run: just test-files tests/test_console_stop_messages.py
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from agent_tools.console import engine_runs, event_log, service, sprints
from agent_tools.console.event_log import EventLog
from agent_tools.console.view import derive_view
from agent_tools.system.forge_api import ForgeError

from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_engine_runs import RUN_ID, line, make_run
from .test_console_held_check_steps import extra_row, sprint_rows
from .test_console_issue_states import AFTER_STOP, States, record, stopped_run
from .test_console_view import MESSAGE_SID, message_at, message_row, message_rows, messaged_row, nudged_row, state

TIER = "integration"

AT = int(datetime.fromisoformat(message_at(8)).timestamp() * 1000)
KEY = "41-20261121T160000Z-ab12 claim-lost 2026-11-21T16:00:01Z"


def stop_row(seq, key=KEY, text="the run stopped"):
    return message_row(seq, event_log.SPRINT_MESSAGED, {"goal": "g", "text": text, "engine_stop": key})


def page_sprint(rows):
    view = derive_view([state("p00", 1)], sprints=sprints.sprint_states(rows), now_ms=AT + 60_000)
    return view["entries"][0]["sprints"][0]


class RunStoppedMessageTest(unittest.TestCase):
    def test_a_messaged_row_with_an_engine_stop_folds_to_an_unread_run_stopped_inbox_message(self):
        rows = message_rows(stop_row(3))
        folded = sprints.sprint_states(rows)[MESSAGE_SID]

        (message,) = folded.messages
        entry = sprints.inbox_entry(message)

        self.assertEqual((message.kind, message.engine_stop), ("run-stopped", KEY))
        self.assertEqual(sprints.unread(folded), (message,))
        self.assertEqual((entry["kind"], entry["text"]), ("run-stopped", "the run stopped"))

    def test_a_run_stopped_message_is_not_shown_on_the_owners_page_as_a_message(self):
        rows = message_rows(stop_row(3), messaged_row(4, "keep the schema"))

        sprint = page_sprint(rows)

        self.assertEqual([m["id"] for m in sprint["messages"]], [4])

    def test_a_delivered_unread_run_stopped_message_does_not_read_as_the_owners_unread_message(self):
        read = message_row(6, event_log.SPRINT_READ, {"through": 5})
        base = [*sprint_rows(1, "p00", MESSAGE_SID, (41,)), read]
        plain = page_sprint(base)["now_text"]
        control = page_sprint([*base, messaged_row(7, "keep the schema"), nudged_row(8, 7, True)])["now_text"]
        stopped = page_sprint([*base, stop_row(7), nudged_row(8, 7, True)])["now_text"]

        self.assertEqual(control, sprints.NOW_UNREAD_TEXT)
        self.assertEqual(stopped, plain)


STEP = line(at="2026-11-21T16:00:00Z", event="step_entered", stage="setup", step="claim", visit=1)


class StopMessageServiceTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"GH_HOST": "github.com"})  # the runs record github.com trackers
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, reader, *, rows=None, runs_named=(41,)):
        """A service over one registered project holding `rows` (one open sprint naming `runs_named` by default)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.registry = root / "state/fleet/registry.json"
        support.write_registry(self.registry, support.entries(1))
        self.store = root / "state/console/events.sqlite3"
        self.runs = root / "runs"
        rows = sprint_rows(1, "owner/p00", "s1", runs_named) if rows is None else rows
        EventLog(self.store).append([(e.kind, e.project, e.payload) for e in rows])
        self.queued = support.Queued()
        self.reader = reader
        return self.build()

    def build(self):
        svc = service.ConsoleService(
            self.store, self.registry, port=0, session_dirs=lambda: [], profile_dirs=lambda: [],
            repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>", dispatch=self.queued,
            nudger=list().append, engine_runs_root=self.runs, slug_of=lambda path: "owner/p00",
            state_reader=self.reader, write_sleep=lambda seconds: None, monotonic=lambda: 0.0,
            clock=lambda: AFTER_STOP)
        self.addCleanup(svc.close)
        return svc

    def posted(self):
        return [json.loads(row[4]) for row in support.log_rows(self.store)
                if row[2] == "sprint.messaged" and "engine_stop" in json.loads(row[4])]

    def poll(self, svc):
        svc.poll_engine_runs()
        svc.poll_issue_states()

    def ledger_run(self, *events, **members):
        """A run with no recorded end whose root ledger holds `events`, and a tracker unless told otherwise."""
        run_dir = make_run(self.runs, RUN_ID, None, project="owner/p00", holder=None)
        (run_dir / "events.jsonl").write_bytes(b"".join(events))
        if members.pop("tracker", True):
            record(run_dir, tracker="github:owner/p00")
        return run_dir

    def test_a_run_first_read_stopped_posts_one_manager_message_naming_issue_step_and_need_and_wakes_the_manager(self):
        cases = (("stopped.jsonl", ["#41", "claim", "owner-decision"]),
                 ("faulted.jsonl", ["#41", "full-reprove", "retry", "no value for 'full-mark.began_from'"]),
                 ("crashed.jsonl", ["#41", "full-reprove", "retry", engine_runs.NO_RECORD_DETAIL.lstrip("; ")]))
        for fixture, words in cases:
            with self.subTest(fixture):
                svc = self.serve(States({41: False}))
                if fixture == "stopped.jsonl":
                    stopped_run(self.runs, RUN_ID, project="owner/p00")
                else:
                    record(make_run(self.runs, RUN_ID, fixture, project="owner/p00", holder=None),
                           tracker="github:owner/p00")
                self.poll(svc)
                (row,) = self.posted()
                self.assertEqual(row["sprint_id"], "s1")
                for word in words:
                    self.assertIn(word, row["text"])
                self.assertEqual(len(self.queued.jobs), 1)
                self.assertEqual(json.loads(svc.view_bytes)["inbox"]["open"], [])

    def test_reading_the_same_stop_again_posts_nothing_and_a_later_stop_posts_again(self):
        svc = self.serve(States({41: False}))
        run_dir = stopped_run(self.runs, RUN_ID, project="owner/p00")
        self.poll(svc)
        self.poll(svc)
        self.poll(svc)
        self.assertEqual(len(self.posted()), 1)
        with (run_dir / "events.jsonl").open("ab") as ledger:
            ledger.write(line(at="2026-11-21T16:00:05Z", event="run_continued", step="claim"))
            ledger.write(line(at="2026-11-21T16:00:06Z", event="step_entered", stage="setup", step="claim", visit=2))
            ledger.write(line(at="2026-11-21T16:00:07Z", event="stop_reached", step="claim", stop="claim-lost",
                              need="owner-decision"))
        self.poll(svc)
        first, second = self.posted()
        self.assertNotEqual(first["engine_stop"], second["engine_stop"])

    def test_a_housekeeping_event_appended_to_a_stopped_run_does_not_post_its_stop_again(self):
        for fixture in ("stopped.jsonl", "faulted.jsonl", "crashed.jsonl"):
            with self.subTest(fixture):
                svc = self.serve(States({41: False}))
                run_dir = make_run(self.runs, RUN_ID, fixture, project="owner/p00", holder=None)
                record(run_dir, tracker="github:owner/p00")
                self.poll(svc)
                self.assertEqual(len(self.posted()), 1)
                jobs = len(self.queued.jobs)
                with (run_dir / "events.jsonl").open("ab") as ledger:
                    ledger.write(line(at="2026-11-21T16:02:00Z", event="process_stopped", step="claim", visit=1,
                                      cause="stray", ended=[4242]))
                self.poll(svc)
                self.assertEqual(len(self.posted()), 1)
                self.assertEqual(len(self.queued.jobs), jobs)

    def test_a_restarted_console_posts_no_second_message_for_a_stop_it_already_posted(self):
        svc = self.serve(States({41: False}))
        stopped_run(self.runs, RUN_ID, project="owner/p00")
        self.poll(svc)
        self.assertEqual(len(self.posted()), 1)
        svc.close()
        self.poll(self.build())
        self.assertEqual(len(self.posted()), 1)

    def test_a_stopped_run_whose_issue_reads_closed_posts_nothing(self):
        svc = self.serve(States({41: True}))
        stopped_run(self.runs, RUN_ID, project="owner/p00")
        self.poll(svc)
        self.poll(svc)
        self.assertEqual(self.posted(), [])
        self.assertEqual(self.queued.jobs, [])

    def test_a_stopped_run_posts_only_once_its_issue_is_read_open(self):
        svc = self.serve(States(ForgeError("gh_failed", "no route"), {41: False}))
        stopped_run(self.runs, RUN_ID, project="owner/p00")
        svc.poll_engine_runs()
        self.assertEqual(self.posted(), [])
        with contextlib.redirect_stderr(io.StringIO()):
            svc.poll_issue_states()
        self.assertEqual(self.posted(), [])
        svc.poll_issue_states()
        self.assertEqual(len(self.posted()), 1)

    def test_a_run_whose_tracker_cannot_be_read_posts_at_its_first_engine_read(self):
        svc = self.serve(States({41: True}))
        stopped_run(self.runs, RUN_ID, project="owner/p00", tracker=None)
        svc.poll_engine_runs()
        self.assertEqual(len(self.posted()), 1)

    def test_a_run_no_open_sprint_names_or_started_posts_nothing(self):
        svc = self.serve(States({41: False}), rows=sprint_rows(1, "owner/p00", "s1", (9,)))
        stopped_run(self.runs, RUN_ID, project="owner/p00")
        self.poll(svc)
        self.assertEqual(self.posted(), [])

    def test_a_run_the_sprints_manager_started_posts_to_that_sprint_though_its_report_does_not_name_it(self):
        started = extra_row(6, "owner/p00", "s1", event_log.MANAGER_STARTED,
                            {"profile": "work", "session_name": "m", "short_id": "0123abcd"})
        svc = self.serve(States({41: False}), rows=[*sprint_rows(1, "owner/p00", "s1", (9,)), started])
        record(stopped_run(self.runs, RUN_ID, project="owner/p00"), starter="0123abcd-0000-4000-8000-000000000000")
        self.poll(svc)
        (row,) = self.posted()
        self.assertEqual(row["sprint_id"], "s1")

    def test_a_run_stopped_with_need_nothing_posts_nothing(self):
        svc = self.serve(States({41: False}))
        self.ledger_run(STEP, line(at="2026-11-21T16:00:01Z", event="stop_reached", step="claim", stop="claim-lost",
                                   need="nothing"))
        self.poll(svc)
        self.assertEqual(self.posted(), [])

    def test_an_engine_updated_stop_the_engine_reloads_past_posts_nothing(self):
        svc = self.serve(States({41: False}))
        self.ledger_run(STEP, line(at="2026-11-21T16:00:01Z", event="stop_reached", step="claim",
                                   stop="engine-updated", need="retry"), tracker=False)
        self.poll(svc)
        self.assertEqual(self.posted(), [])
        self.assertEqual(self.queued.jobs, [])
