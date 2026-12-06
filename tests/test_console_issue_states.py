"""The console reads whether the issues of its stopped runs are closed from the tracker.

Run: just agent-workflow-tests
"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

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


class IssueStatesServiceTest(unittest.TestCase):
    def test_a_stopped_run_leaves_its_line_once_the_tracker_reads_its_issue_closed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        registry = root / "state/fleet/registry.json"
        items = support.entries(1)
        project = items[0]["project_id"]
        support.write_registry(registry, items)
        runs = root / "runs"
        make_run(runs, RUN_ID, "stopped.jsonl", project=project, holder=None)
        states = States(ForgeError("gh_failed", "no route"), {41: True}, ForgeError("gh_failed", "no route"),
                        {41: False})
        svc = service.ConsoleService(
            root / "state/console/events.sqlite3", registry, port=0, session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            dispatch=lambda job: job(), engine_runs_root=runs, slug_of=lambda path: "owner/p00",
            state_reader=states, write_sleep=lambda seconds: None, monotonic=lambda: 0.0)
        self.addCleanup(svc.close)
        svc.poll_engine_runs()

        def drawn():
            derived = json.loads(svc.view_bytes)
            self.assertEqual([i for i in derived["inbox"]["open"] if i["reason"] == "stopped_run"], [])
            entry = next(e for e in project_entries(derived) if e["project_id"] == project)
            return [run["text"] for run in entry["engine_runs"]]

        line = ["stopped at claim lost, needs your decision"]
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
            make_run(runs, f"{issue}-20261121T160000Z-ab12", "stopped.jsonl", issue=issue, project=project, holder=None)
        last = max(issues)
        asked = []

        def reader(slug, numbers, *, cancelled):
            asked.append(list(numbers))
            # What `movement.read_issue_states` does: the smallest `MAX_TITLES_PER_CALL` numbers, one call.
            return {n: n == last for n in sorted(numbers)[:movement.MAX_TITLES_PER_CALL]}

        svc = service.ConsoleService(
            root / "state/console/events.sqlite3", registry, port=0, session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd, branch_pattern_of=lambda repo: "issue-<num>-<slug>",
            dispatch=lambda job: job(), engine_runs_root=runs, slug_of=lambda path: "owner/p00",
            state_reader=reader, write_sleep=lambda seconds: None, monotonic=lambda: 0.0)
        self.addCleanup(svc.close)
        svc.poll_engine_runs()

        def shown():
            entry = next(e for e in project_entries(json.loads(svc.view_bytes)) if e["project_id"] == project)
            return {run["issue"] for run in entry["engine_runs"]}

        svc.poll_issue_states()
        self.assertEqual(shown(), set(issues), "the first batch holds the smallest numbers only")
        svc.poll_issue_states()
        self.assertEqual(shown(), set(issues) - {last}, "the next poll reads the number the first left out")
        svc.poll_issue_states()
        self.assertEqual(shown(), set(issues) - {last}, "a later batch keeps the readings of the others")
        self.assertTrue(all(len(batch) <= movement.MAX_TITLES_PER_CALL for batch in asked))


if __name__ == "__main__":
    unittest.main()
