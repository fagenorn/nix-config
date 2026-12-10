"""The console reads whether the issues of its stopped runs are closed from the tracker.

Run: just agent-workflow-tests
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.console import movement, service
from agent_tools.system.forge_api import ForgeError

from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_engine_runs import RUN_ID, make_run, project_entries

TIER = "fast"

QUERY = """query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    i3: issueOrPullRequest(number: 3) { ... on Issue { number state } }
    i7: issueOrPullRequest(number: 7) { ... on Issue { number state } }
    i9: issueOrPullRequest(number: 9) { ... on Issue { number state } }
    i12: issueOrPullRequest(number: 12) { ... on Issue { number state } }
  }
}"""


class IssueStatesReadTest(unittest.TestCase):
    def test_an_answer_reads_each_issue_closed_or_open_and_leaves_the_rest_unknown(self):
        calls = []

        def call(argv):
            calls.append(argv)
            # A pull request matches no `... on Issue` fragment, so its node is empty.
            return {"data": {"repository": {"i3": {"number": 3, "state": "CLOSED"},
                                            "i7": {"number": 7, "state": "OPEN"},
                                            "i9": {}, "i12": None}}}

        self.assertEqual(movement.read_issue_states("owner/p00", [12, 3, 9, 7], call=call), {3: True, 7: False})
        (argv,) = calls
        self.assertEqual(argv[argv.index("-f") + 1], "query=" + QUERY)
        self.assertIn("owner=owner", argv)
        self.assertIn("name=p00", argv)


class IssueStatesAnswerTest(unittest.TestCase):
    def test_an_answer_that_omits_a_requested_alias_is_payload_invalid_not_unknown(self):
        answer = {"data": {"repository": {"i3": {"number": 3, "state": "CLOSED"}}}}  # no i7
        with self.assertRaises(ForgeError) as caught:
            movement.read_issue_states("owner/p00", [3, 7], call=lambda argv: answer)
        self.assertEqual(caught.exception.code, "payload_invalid")


class States:
    """A state reader answering or raising its steps in order and repeating the last one."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = []

    def __call__(self, slug, numbers, *, cancelled):
        self.calls.append((slug, list(numbers)))
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, Exception):
            raise step
        return step


def record(run_dir, **members):
    """`run_dir`'s `run.json` with `members` set."""
    document = json.loads((run_dir / "run.json").read_text())
    document.update(members)
    (run_dir / "run.json").write_text(json.dumps(document, separators=(",", ":")))


def stopped_run(runs, name, *, tracker="github:owner/p00", **members):
    """A stopped run that recorded `tracker` (none when it is None)."""
    run_dir = make_run(runs, name, "stopped.jsonl", holder=None, **members)
    if tracker is not None:
        record(run_dir, tracker=tracker)
    return run_dir


AFTER_STOP = datetime(2026, 11, 21, 16, 3, tzinfo=timezone.utc).timestamp()  # a minute after the fixture's stop


def lines_of(case, svc, project):
    """The project's engine run entries, after asserting the published inbox holds no stopped_run item.

    The services run on a clock just after the fixture's stop, so a card with a one-day expiry would still be open.
    """
    derived = json.loads(svc.view_bytes)
    case.assertEqual([item for item in derived["inbox"]["open"] if item["reason"] == "stopped_run"], [])
    return next(e for e in project_entries(derived) if e["project_id"] == project)["engine_runs"]


class IssueStatesServiceTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"GH_HOST": "github.com"})  # the runs record github.com trackers
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, reader, *, slug="fork/app"):
        """A service over one registered project whose checkout's origin is `slug`, reading states through `reader`."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        registry = self.root / "state/fleet/registry.json"
        items = support.entries(1)
        self.project = items[0]["project_id"]
        support.write_registry(registry, items)
        self.runs = self.root / "runs"
        self.svc = service.ConsoleService(
            self.root / "state/console/events.sqlite3", registry, port=0, session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            dispatch=lambda job: job(), engine_runs_root=self.runs, slug_of=lambda path: slug,
            state_reader=reader, write_sleep=lambda seconds: None, monotonic=lambda: 0.0,
            clock=lambda: AFTER_STOP, **support.SYNC_REBUILD)
        self.addCleanup(self.svc.close)
        support.settle_writes(self.svc)
        return self.svc

    def shown(self):
        return {run["issue"] for run in lines_of(self, self.svc, self.project)}

    def test_a_stopped_run_leaves_its_line_once_the_tracker_reads_its_issue_closed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        registry = root / "state/fleet/registry.json"
        items = support.entries(1)
        project = items[0]["project_id"]
        support.write_registry(registry, items)
        runs = root / "runs"
        stopped_run(runs, RUN_ID, project=project)
        states = States(ForgeError("gh_failed", "no route"), {41: True}, ForgeError("gh_failed", "no route"),
                        {41: False})
        svc = service.ConsoleService(
            root / "state/console/events.sqlite3", registry, port=0, session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            dispatch=lambda job: job(), engine_runs_root=runs, slug_of=lambda path: "owner/p00",
            state_reader=states, write_sleep=lambda seconds: None, monotonic=lambda: 0.0,
            clock=lambda: AFTER_STOP, **support.SYNC_REBUILD)
        self.addCleanup(svc.close)
        support.settle_writes(svc)
        svc.poll_engine_runs()

        def drawn():
            return [run["text"] for run in lines_of(self, svc, project)]

        line = ["stopped at claim lost, with its manager"]
        self.assertEqual(drawn(), line, "before any read")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            svc.poll_issue_states()
        self.assertIn(f"console: issue_states_read_failed {project} ForgeError", errors.getvalue())
        self.assertEqual(drawn(), line, "a failed read leaves the line")
        svc.poll_issue_states()
        self.assertEqual(drawn(), [], "a closed reading removes it")
        with contextlib.redirect_stderr(io.StringIO()):
            svc.poll_issue_states()
        self.assertEqual(drawn(), [], "a later failed read keeps it removed")
        svc.poll_issue_states()
        self.assertEqual(drawn(), line, "an open reading brings it back")
        self.assertEqual({call[1][0] for call in states.calls}, {41})

    def test_a_project_with_more_stopped_issues_than_one_read_holds_is_read_in_turns(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        registry = root / "state/fleet/registry.json"
        items = support.entries(1)
        project = items[0]["project_id"]
        support.write_registry(registry, items)
        runs = root / "runs"
        issues = range(1, movement.MAX_TITLES_PER_CALL + 2)
        for issue in issues:
            stopped_run(runs, f"{issue}-20261121T160000Z-ab12", issue=issue, project=project)
        last = movement.MAX_TITLES_PER_CALL  # closed in the first batch, which the second leaves out
        asked = []

        def reader(slug, numbers, *, cancelled):
            asked.append(list(numbers))
            # What `movement.read_issue_states` does: the smallest `MAX_TITLES_PER_CALL` numbers, one call.
            return {n: n == last for n in sorted(numbers)[:movement.MAX_TITLES_PER_CALL]}

        svc = service.ConsoleService(
            root / "state/console/events.sqlite3", registry, port=0, session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            dispatch=lambda job: job(), engine_runs_root=runs, slug_of=lambda path: "owner/p00",
            state_reader=reader, write_sleep=lambda seconds: None, monotonic=lambda: 0.0,
            clock=lambda: AFTER_STOP, **support.SYNC_REBUILD)
        self.addCleanup(svc.close)
        support.settle_writes(svc)
        svc.poll_engine_runs()

        def shown():
            return {run["issue"] for run in lines_of(self, svc, project)}

        svc.poll_issue_states()
        self.assertEqual(shown(), set(issues) - {last}, "the first batch holds the smallest numbers only")
        self.assertNotIn(max(issues), asked[0])
        svc.poll_issue_states()
        self.assertIn(max(issues), asked[1], "the next poll reads the number the first left out")
        self.assertNotIn(last, asked[1])
        self.assertEqual(shown(), set(issues) - {last}, "a batch that leaves a number out keeps its reading")
        svc.poll_issue_states()
        self.assertEqual(shown(), set(issues) - {last}, "a later batch keeps the readings of the others")
        self.assertTrue(all(len(batch) <= movement.MAX_TITLES_PER_CALL for batch in asked))

    def test_a_failed_read_does_not_keep_the_next_batch_from_being_asked(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        registry = root / "state/fleet/registry.json"
        items = support.entries(1)
        project = items[0]["project_id"]
        support.write_registry(registry, items)
        runs = root / "runs"
        issues = range(1, 2 * movement.MAX_TITLES_PER_CALL + 1)
        for issue in issues:
            stopped_run(runs, f"{issue}-20261121T160000Z-ab12", issue=issue, project=project)
        second = movement.MAX_TITLES_PER_CALL + 1
        reopened = []
        down = []

        def reader(slug, numbers, *, cancelled):
            if min(numbers) == 1 and down:
                raise ForgeError("gh_failed", "no route")
            return {n: n == second and not reopened for n in sorted(numbers)}

        svc = service.ConsoleService(
            root / "state/console/events.sqlite3", registry, port=0, session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            dispatch=lambda job: job(), engine_runs_root=runs, slug_of=lambda path: "owner/p00",
            state_reader=reader, write_sleep=lambda seconds: None, monotonic=lambda: 0.0,
            clock=lambda: AFTER_STOP, **support.SYNC_REBUILD)
        self.addCleanup(svc.close)
        support.settle_writes(svc)
        svc.poll_engine_runs()

        def shown():
            return {run["issue"] for run in lines_of(self, svc, project)}

        svc.poll_issue_states()
        svc.poll_issue_states()
        self.assertNotIn(second, shown(), "the second batch read it closed")
        reopened.append(True)
        down.append(True)
        with contextlib.redirect_stderr(io.StringIO()):
            svc.poll_issue_states()
            self.assertNotIn(second, shown(), "a failed read keeps the readings it had")
            svc.poll_issue_states()
        self.assertIn(second, shown(), "the batch after a failed one is asked, and reads it open")

    def test_the_issue_is_read_in_the_tracker_the_run_recorded_not_the_checkouts_origin(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        registry = root / "state/fleet/registry.json"
        items = support.entries(1)
        project = items[0]["project_id"]
        support.write_registry(registry, items)
        runs = root / "runs"
        run_dir = make_run(runs, RUN_ID, "stopped.jsonl", project=project, holder=None)
        document = json.loads((run_dir / "run.json").read_text())
        document["tracker"] = "github:upstream/app"
        (run_dir / "run.json").write_text(json.dumps(document, separators=(",", ":")))
        asked = []

        def reader(slug, numbers, *, cancelled):
            asked.append(slug)
            return {n: slug == "fork/app" for n in numbers}  # the fork's unrelated #41 is closed

        svc = service.ConsoleService(
            root / "state/console/events.sqlite3", registry, port=0, session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            dispatch=lambda job: job(), engine_runs_root=runs, slug_of=lambda path: "fork/app",
            state_reader=reader, write_sleep=lambda seconds: None, monotonic=lambda: 0.0,
            clock=lambda: AFTER_STOP, **support.SYNC_REBUILD)
        self.addCleanup(svc.close)
        support.settle_writes(svc)
        svc.poll_engine_runs()
        svc.poll_issue_states()
        self.assertEqual(asked, ["upstream/app"])
        self.assertEqual([run["issue"] for run in lines_of(self, svc, project)], [41])

    def test_a_legacy_run_is_read_in_the_repository_its_inputs_name_not_the_checkouts_origin(self):
        asked = []

        def reader(slug, numbers, *, cancelled):
            asked.append(slug)
            return {n: slug == "fork/app" for n in numbers}  # the fork's unrelated #41 is closed

        svc = self.serve(reader)
        run_dir = stopped_run(self.runs, RUN_ID, project=self.project, tracker=None)
        record(run_dir, inputs={"repo": "upstream/app"})
        svc.poll_engine_runs()
        svc.poll_issue_states()
        self.assertEqual(asked, ["upstream/app"])
        self.assertEqual(self.shown(), {41})

    def test_a_run_that_names_no_repository_leaves_its_issue_unknown_and_asks_nobody(self):
        asked = []
        svc = self.serve(lambda slug, numbers, *, cancelled: asked.append(slug) or {n: True for n in numbers})
        stopped_run(self.runs, RUN_ID, project=self.project, tracker=None)
        svc.poll_engine_runs()
        svc.poll_issue_states()
        self.assertEqual(asked, [])
        self.assertEqual(self.shown(), {41})

    def test_a_closed_reading_never_hides_a_newer_run_of_the_issue_that_records_another_tracker(self):
        svc = self.serve(lambda slug, numbers, *, cancelled: {n: True for n in numbers})
        stopped_run(self.runs, "41-20261121T160000Z-ab12", project=self.project, tracker="github:old/app")
        svc.poll_engine_runs()
        svc.poll_issue_states()
        self.assertEqual(self.shown(), set(), "read closed in its own tracker")
        stopped_run(self.runs, "41-20261121T170000Z-cd34", project=self.project, tracker="gitlab:x/y", sequence=2)
        svc.poll_engine_runs()
        self.assertEqual(self.shown(), {41}, "the view no longer counts a reading of another tracker")
        svc.poll_issue_states()
        self.assertEqual(self.shown(), {41}, "nor does a poll keep it")

    def test_a_result_finished_after_the_issues_tracker_changed_is_not_kept(self):
        def reader(slug, numbers, *, cancelled):
            stopped_run(self.runs, "41-20261121T170000Z-cd34", project=self.project, tracker="gitlab:x/y", sequence=2)
            self.svc.poll_engine_runs()  # a newer run lands while the read is out
            return {n: True for n in numbers}

        svc = self.serve(reader)
        stopped_run(self.runs, "41-20261121T160000Z-ab12", project=self.project, tracker="github:old/app")
        svc.poll_engine_runs()
        svc.poll_issue_states()
        self.assertEqual(self.shown(), {41})
        svc.poll_issue_states()
        self.assertEqual(self.shown(), {41})

    def test_a_project_with_stopped_issues_in_two_trackers_reads_one_batch_a_poll_alternating(self):
        asked = []

        def reader(slug, numbers, *, cancelled):
            asked.append((slug, len(numbers)))
            return {n: False for n in numbers}

        svc = self.serve(reader)
        per = movement.MAX_TITLES_PER_CALL
        for issue in range(1, 2 * per + 1):
            tracker = "github:aaa/app" if issue <= per else "github:bbb/app"
            stopped_run(self.runs, f"{issue}-20261121T160000Z-ab12", issue=issue, project=self.project, tracker=tracker)
        svc.poll_engine_runs()
        for _ in range(4):
            svc.poll_issue_states()
        self.assertEqual(asked, [("aaa/app", per), ("bbb/app", per), ("aaa/app", per), ("bbb/app", per)])
        lines_of(self, svc, self.project)  # no stopped_run item either


if __name__ == "__main__":
    unittest.main()
