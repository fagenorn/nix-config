"""The cut-sweep-issue command of `agent_tools.delivery.cut_sweep_issue`.

Measures the one marked issue a red nightly Cut Sweep on main files, the open marked issue
that files nothing, the untrusted filer, the argument refusals, the CLI path through a stub
forge, and the shape of the `report` job in `cut-sweep.yaml`.
"""

import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import cleanup_issue, cut_sweep_issue
from agent_tools.delivery.cleanup_issue import Issue
from agent_tools.delivery.cut_sweep_issue import MARKER, Outcome
from tests.test_branch_protection import (
    CLEANUP_WORKFLOW,
    _top_level_block,
    job_blocks,
    job_if_expression,
    job_permission_lines,
    step_blocks,
    workflow_permissions,
)

TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parent.parent
CUT_SWEEP_WORKFLOW = REPO_ROOT / ".github/workflows/cut-sweep.yaml"
SHA = "a" * 40
URL = "https://github.com/o/r/actions/runs/7"


class FakeTracker:
    def __init__(self, issues=(), trusted=True):
        self.issues = list(issues)
        self.trusted = trusted
        self.created = []

    def open_issues(self):
        return list(self.issues)

    def trusted_writer(self):
        return self.trusted

    def create(self, title, body):
        self.created.append((title, body))
        return 101


class CutSweepIssueTest(unittest.TestCase):
    def test_a_red_sweep_with_no_open_issue_files_one_naming_the_run_and_commit(self):
        tracker = FakeTracker()
        outcome = cut_sweep_issue.run(tracker, "main", SHA, URL)
        self.assertEqual(Outcome("filed", 101), outcome)
        self.assertEqual(1, len(tracker.created))
        title, body = tracker.created[0]
        self.assertEqual(MARKER, body.splitlines()[0])
        self.assertTrue(cut_sweep_issue.is_cut_sweep(body))
        self.assertIn(URL, body)
        self.assertIn(SHA, body)
        self.assertIn("main", body)
        self.assertIn(SHA[:12], title)

    def test_an_open_cut_sweep_issue_files_nothing(self):
        tracker = FakeTracker([
            Issue(9, f"{MARKER}\nbody"),
            Issue(4, f"text\n{MARKER}  \nmore"),
            Issue(2, "no marker here"),
        ])
        self.assertEqual(Outcome("open", 4), cut_sweep_issue.run(tracker, "main", SHA, URL))
        self.assertEqual([], tracker.created)

    def test_a_filer_that_would_not_be_trusted_files_nothing(self):
        tracker = FakeTracker(trusted=False)
        with self.assertRaises(cleanup_issue.Refusal):
            cut_sweep_issue.run(tracker, "main", SHA, URL)
        self.assertEqual([], tracker.created)

    def test_bad_arguments_exit_2_with_nothing_on_stdout(self):
        good = {"--repo": "o/r", "--branch": "main", "--sha": SHA, "--run-url": URL}
        for flag, value in (("--sha", "abc"), ("--repo", "not-a-slug"), ("--run-url", "http://x")):
            with self.subTest(flag=flag):
                args = {**good, flag: value}
                argv = ["file"] + [part for pair in args.items() for part in pair]
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(cut_sweep_issue, "GitHubTracker",
                                       side_effect=AssertionError("reached the forge")), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = cut_sweep_issue.main(argv)
                self.assertEqual(2, code)
                self.assertEqual("", out.getvalue())
                self.assertTrue(err.getvalue().startswith("cut-sweep-issue: "))

    def test_file_through_the_forge_files_one_issue_and_prints_its_number(self):
        created = []

        def api_get(path, allow=()):
            if path == "user":
                return {"login": "github-actions[bot]"}
            if path == "repos/o/r":
                return {"owner": {"login": "o", "type": "User"}}
            raise AssertionError(path)

        def api_pages(path):
            if path == "repos/o/r/issues?state=open&per_page=100":
                return [[]]
            raise AssertionError(path)

        def create_issue(slug, title, body):
            created.append((slug, title, body))
            return 101

        out = io.StringIO()
        with mock.patch.object(cut_sweep_issue.forge_api, "api_get", side_effect=api_get), \
                mock.patch.object(cut_sweep_issue.forge_api, "api_pages", side_effect=api_pages), \
                mock.patch.object(cut_sweep_issue.forge_api, "create_issue",
                                  side_effect=create_issue), \
                contextlib.redirect_stdout(out):
            code = cut_sweep_issue.main(
                ["file", "--repo", "o/r", "--branch", "main", "--sha", SHA, "--run-url", URL])
        self.assertEqual(0, code)
        self.assertEqual(json.dumps({"action": "filed", "issue": 101}) + "\n", out.getvalue())
        self.assertEqual(1, len(created))
        slug, _title, body = created[0]
        self.assertEqual("o/r", slug)
        self.assertEqual(MARKER, body.splitlines()[0])
        self.assertIn(SHA, body)
        self.assertIn(URL, body)
        self.assertIn("main", body)


def non_blank(lines):
    return [line for line in lines if line.strip()]


class CutSweepReportWorkflowTest(unittest.TestCase):
    def test_cut_sweep_is_workflow_dispatch_only_with_nix_store_cache(self):
        path = CUT_SWEEP_WORKFLOW
        self.assertEqual(
            ["  workflow_dispatch:"],
            [line for line in _top_level_block("on", path) if line.strip()],
        )
        steps = step_blocks("cut-sweep", path)
        self.assertIn("Install Nix", steps)
        self.assertIn("Restore the .NET job's Nix store", steps)
        self.assertIn("        uses: nixbuild/nix-quick-install-action@v36", steps["Install Nix"])
        self.assertIn("        uses: nix-community/cache-nix-action@v7", steps["Restore the .NET job's Nix store"])
        self.assertIn("          save: false", steps["Restore the .NET job's Nix store"])

    def test_the_report_job_runs_only_after_a_red_sweep_on_main_with_issue_write_and_no_other_write(self):
        path = CUT_SWEEP_WORKFLOW
        jobs = job_blocks(path)
        self.assertEqual({"cut-sweep", "report"}, set(jobs))
        self.assertEqual(
            "${{ failure() && github.ref == 'refs/heads/main' }}",
            job_if_expression("report", path),
        )
        report = jobs["report"]
        self.assertIn("    needs: cut-sweep", report)
        start = report.index("    concurrency:") + 1
        group = []
        for line in report[start:]:
            if line.strip() and not line.startswith("     "):
                break
            if line.strip():
                group.append(line)
        self.assertEqual(
            ["      group: cut-sweep-report", "      cancel-in-progress: false", "      queue: max"],
            group,
        )
        start = report.index("    permissions:") + 1
        permissions = []
        for line in report[start:]:
            if line.strip() and not line.startswith("     "):
                break
            if line.strip():
                permissions.append(line.strip())
        self.assertEqual(["contents: read", "issues: write"], permissions)
        self.assertEqual({"contents": "read"}, workflow_permissions(path))
        self.assertEqual([], job_permission_lines(jobs["cut-sweep"]))
        self.assertEqual(["permissions:"], job_permission_lines(report))
        steps = step_blocks("report", path)
        self.assertEqual(
            ["Checkout", "Store the workflow token for gh", "File the red Cut Sweep issue"],
            list(steps),
        )
        cleanup_token = step_blocks("cleanup-issue", CLEANUP_WORKFLOW)[
            "Store the workflow token for gh"]
        self.assertEqual(
            non_blank(cleanup_token), non_blank(steps["Store the workflow token for gh"]))
        self.assertEqual(
            [
                "      - name: File the red Cut Sweep issue",
                "        run: PYTHONPATH=python python3 -m agent_tools.delivery.cut_sweep_issue file"
                " --repo \"$GITHUB_REPOSITORY\" --branch \"$GITHUB_REF_NAME\""
                " --sha \"$GITHUB_SHA\""
                " --run-url \"$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID\"",
            ],
            non_blank(steps["File the red Cut Sweep issue"]),
        )


if __name__ == "__main__":
    unittest.main()
