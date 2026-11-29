"""`agent_tools.verification.forge_issue_runtime`: the forge-issue-runtime verify check."""
import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.console import event_log
from agent_tools.system import forge_api
from agent_tools.verification import forge_issue_runtime

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

ANCHOR = datetime(2026, 11, 30, tzinfo=timezone.utc)
BODY = "## Parent\n\n#1817\n\n## Blocked by\n\n- #1843\n"
ISSUE = {"number": 9, "created_at": "2026-12-01T00:00:00Z", "body": BODY}
READ = '{"verdict": "read", "repo": "o/r", "issue": 9, "blocked_by": ["o/r#1843"], "blocks": []}\n'


def dotnet_launcher_bytes(command: bytes) -> bytes:
    return (
        b"#!/nix/store/" + b"a" * 32 + b"-bash/bin/bash -p\n"
        b"unset ${!DOTNET_@} ${!COMPlus_@} ${!CORECLR_@}\n"
        b"export DOTNET_EnableDiagnostics=0\n"
        b"export AGENT_PLATFORM_ROOT=/nix/store/" + b"c" * 32 + b"-agent-platform/share/agent-platform\n"
        b"exec /nix/store/" + b"a" * 32 + b"-bash/bin/bash -p -e /nix/store/" + b"c" * 32
        + b"-agent-platform/libexec/agent-platform/agent-tools "
        + command + b' "$@"\n'
    )


def python_launcher_bytes(module: bytes) -> bytes:
    return (
        b"#!/nix/store/" + b"a" * 32 + b"-bash/bin/bash -p\n"
        b"unset NIX_PYTHONPATH NIX_PYTHONPREFIX NIX_PYTHONEXECUTABLE\n"
        b"export AGENT_PLATFORM_ROOT=/nix/store/" + b"c" * 32 + b"-agent-platform/share/agent-platform\n"
        b"export AGENT_PLATFORM_TOOLS=/nix/store/" + b"d" * 32 + b"-agent-platform-tools/bin\n"
        b"exec /nix/store/" + b"b" * 32 + b"-python3-env/bin/python3 -I -m agent_tools."
        + module + b' "$@"\n'
    )


class ForgeIssueRuntimeTest(unittest.TestCase):
    """`forge-issue-runtime`: the installed forge-issue is the .NET launcher and reads back a filed issue."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.launcher = self.dir / "forge-issue"
        self.launcher.write_bytes(dotnet_launcher_bytes(b"forge-issue"))
        self.pages = mock.patch.object(forge_api, "api_pages", return_value=[[ISSUE]])
        self.listing = self.pages.start()
        self.addCleanup(self.pages.stop)
        self.calls = []

    def fake_run(self, stdout=READ, code=0):
        def run(argv, **kwargs):
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, code, stdout, "")
        return run

    def check(self, anchor=ANCHOR, run=None):
        return forge_issue_runtime.forge_issue_runtime(
            "o/r", anchor, launcher=self.launcher, run=run or self.fake_run())

    def test_an_issue_filed_after_the_activation_with_its_body_edges_is_met(self):
        code, report = self.check()

        self.assertEqual(code, 0)
        self.assertEqual(report["issue"], 9)
        self.assertEqual(report["expected"], ["o/r#1843"])
        self.assertEqual(self.calls, [[str(self.launcher), "read", "--repo", "o/r", "--issue", "9"]])

    def test_a_python_launcher_is_not_met(self):
        self.launcher.write_bytes(python_launcher_bytes(b"claims.forge_issue"))

        self.assertEqual(self.check(), (1, {"reason": "not_dotnet"}))
        self.assertEqual(self.calls, [])

    def test_a_launcher_without_the_unset_line_is_not_met(self):
        data = dotnet_launcher_bytes(b"forge-issue")
        self.launcher.write_bytes(data.replace(b"unset ${!DOTNET_@} ${!COMPlus_@} ${!CORECLR_@}\n", b""))

        self.assertEqual(self.check(), (1, {"reason": "not_dotnet"}))
        self.assertEqual(self.calls, [])

    def test_a_dotnet_launcher_for_another_command_is_not_met(self):
        self.launcher.write_bytes(dotnet_launcher_bytes(b"forge-claim"))

        self.assertEqual(self.check(), (1, {"reason": "not_dotnet"}))

    def test_a_missing_launcher_is_not_met(self):
        self.launcher.unlink()

        self.assertEqual(self.check(), (1, {"reason": "no_launcher"}))

    def test_no_activation_is_not_yet(self):
        self.assertEqual(self.check(anchor=None), (75, {"reason": "not_activated"}))
        self.listing.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_an_issue_created_between_the_merge_and_the_activation_is_not_read(self):
        self.listing.return_value = [[{**ISSUE, "created_at": "2026-11-29T12:00:00Z"}]]

        code, report = self.check()

        self.assertEqual(code, 75)
        self.assertEqual(report["reason"], "no_matching_issue")
        self.assertEqual(self.calls, [])

    def test_an_unrelated_issue_after_the_activation_is_not_read(self):
        self.listing.return_value = [[
            {**ISSUE, "number": 10, "body": "## Parent\n\n#1817\n"},
            {**ISSUE, "number": 11, "body": "## Blocked by\n\nNone - can start immediately\n\n## Notes\n\n#5\n"},
            {**ISSUE, "number": 12, "pull_request": {}},
        ]]

        code, report = self.check()

        self.assertEqual(code, 75)
        self.assertEqual(report["read"], [])
        self.assertEqual(self.calls, [])

    def test_edges_that_differ_from_the_body_are_not_met(self):
        code, report = self.check(run=self.fake_run('{"verdict": "read", "repo": "o/r", "issue": 9, "blocked_by": [], "blocks": []}\n'))

        self.assertEqual(code, 75)
        self.assertEqual(report["mismatched"], [9])
        self.assertEqual(report["read"], [9])

    def test_url_blockers_are_expected_as_owner_name_edges(self):
        body = "## Blocked by\n\n- https://github.com/x/y/issues/4\n- #2\n"
        self.listing.return_value = [[{**ISSUE, "body": body}]]

        code, report = self.check(run=self.fake_run(
            '{"verdict": "read", "repo": "o/r", "issue": 9, "blocked_by": ["x/y#4", "o/r#2"], "blocks": []}\n'))

        self.assertEqual(code, 0)
        self.assertEqual(report["expected"], ["o/r#2", "x/y#4"])

    def test_a_read_that_fails_is_not_met(self):
        failing = {
            "unparseable stdout": ("boom\n", 0),
            "a non-zero exit": (READ, 1),
            "another verdict": ('{"verdict": "created", "blocked_by": ["o/r#1843"]}\n', 0),
            "a usage error": ('{"verdict": "error", "error": "usage", "blocked_by": null}\n', 2),
            "another repository": (READ.replace('"o/r"', '"x/y"'), 0),
            "another issue": (READ.replace('"issue": 9', '"issue": 10'), 0),
            "no issue": (READ.replace('"issue": 9, ', ""), 0),
            "a boolean issue": (READ.replace('"issue": 9', '"issue": true'), 0),
        }
        for name, (stdout, exit_code) in failing.items():
            with self.subTest(name):
                code, report = self.check(run=self.fake_run(stdout, code=exit_code))

                self.assertEqual(code, 1)
                self.assertEqual(report["reason"], "read_failed")
                self.assertEqual(report["issue"], 9)
                self.assertEqual(report["stdout"], stdout)

    def test_a_forge_failure_in_the_read_is_not_yet_and_never_a_final_failure(self):
        for code in ("gh_failed", "gh_timeout", "gh_missing"):
            with self.subTest(code):
                stdout = json.dumps({"verdict": "error", "error": code, "blocked_by": None}) + "\n"

                result = self.check(run=self.fake_run(stdout, code=1))

                self.assertEqual(result, (75, {"reason": "read_unavailable", "issue": 9, "error": code}))

    def test_a_read_that_times_out_or_cannot_start_is_not_yet(self):
        for name, error, reason in (
                ("a timeout", subprocess.TimeoutExpired(["forge-issue"], 60), "timeout"),
                ("a missing program", FileNotFoundError("forge-issue"), "unreachable")):
            with self.subTest(name):
                def run(argv, **kwargs):
                    raise error

                result = self.check(run=run)

                self.assertEqual(result, (75, {"reason": "read_unavailable", "issue": 9, "error": reason}))

    def test_a_malformed_listing_is_a_payload_error(self):
        self.listing.return_value = [[{**ISSUE, "created_at": "yesterday"}]]

        with self.assertRaises(forge_api.ForgeError) as raised:
            self.check()

        self.assertEqual(raised.exception.code, "payload_invalid")


class ActivationAnchorTest(unittest.TestCase):
    """The anchor is the earliest ok activation whose commit contains the merge."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.root = self.dir / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.shas = {}
        for name in ("A", "B"):
            self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                     "commit", "-q", "--allow-empty", "-m", name)
            self.shas[name] = self.git("rev-parse", "HEAD").strip()
        self.times = {"A": datetime(2026, 11, 30, tzinfo=timezone.utc),
                      "B": datetime(2026, 12, 2, tzinfo=timezone.utc)}
        self.at = self.times["A"]
        self.log_path = self.dir / "events.sqlite3"
        self.log = event_log.EventLog(self.log_path, clock=lambda: self.at.isoformat(timespec="microseconds"))
        self.addCleanup(self.log._connection.close)
        for name in ("A", "B"):
            self.at = self.times[name]
            self.log.append([("activation.finished", None, {
                "root": "/r", "commit": self.shas[name], "ok": True, "reason": None, "next_step": None})])

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True,
                              check=True).stdout

    def test_the_anchor_is_the_first_activation_containing_the_merge(self):
        for name in ("A", "B"):
            self.assertEqual(
                forge_issue_runtime.activation_anchor(self.shas[name], log=self.log_path, repo_root=self.root),
                self.times[name])

    def test_the_cli_prints_one_sorted_json_line(self):
        launcher = self.dir / "forge-issue"
        launcher.write_bytes(dotnet_launcher_bytes(b"forge-issue"))
        out = io.StringIO()
        issue = {**ISSUE, "created_at": "2026-12-03T00:00:00Z"}
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, READ, ""))
        with mock.patch.object(forge_api, "api_pages", return_value=[[issue]]), \
                mock.patch.object(forge_issue_runtime.subprocess, "run", run), \
                contextlib.redirect_stdout(out):
            code = forge_issue_runtime.main([
                "--repo", "o/r", "--since", self.shas["B"], "--log", str(self.log_path),
                "--repo-root", str(self.root), "--launcher", str(launcher)])

        report = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), json.dumps(report, sort_keys=True) + "\n")
        self.assertEqual(report["issue"], 9)

    def test_a_malformed_since_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            forge_issue_runtime.main(["--repo", "o/r", "--since", "xyz"])

        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
