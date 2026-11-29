"""The `forge-issue-runtime` verify check.

`forge-issue-runtime --repo OWNER/NAME --since SHA [--log PATH] [--repo-root DIR] [--launcher PATH]`
(`forge_issue_runtime`), run through the wrapper `home/common/verify-pending/checks/forge-issue-runtime` as
`python -m agent_tools.verification.forge_issue_runtime`, is met when the installed `forge-issue` is the
platform's .NET launcher and it reads back, with the blockers the body names, an issue filed after the first
activation that contains the merge `--since`.

The launcher (`--launcher`, default `~/.agents/bin/forge-issue`) is read first. Unreadable is 1
`no_launcher`; bytes that are not a .NET launcher of the command `forge-issue` (the `unset` of the
`DOTNET_`, `COMPlus_` and `CORECLR_` variables, `DOTNET_EnableDiagnostics=0`, the platform root, then the
`exec` of the platform's `agent-tools` script under the launcher's own shell as `bash -p -e`, with the command)
are 1 `not_dotnet`, so a Python launcher never passes.

The anchor is the time of the earliest ok `activation.finished` in the console's event log (`--log`, default
`events.sqlite3` under the console's state directory) whose commit has `--since` as ancestor or equal
(`activation_anchor`, read through `--repo-root`, default `.`). The boundary is the activation, not the merge:
with no such activation the check is 75 `not_activated`, with no forge read.

The check lists every issue of `--repo` updated since the anchor (`state=all`, every page). It skips pull
requests, keeps those created strictly after the anchor, and keeps only those whose body has a `## Blocked by`
section (the line, then each line up to the next one starting `## `) naming at least one blocker: each `#N` is
`OWNER/NAME#N` of `--repo`, each `https://github.com/OWNER/NAME/issues/N` is `OWNER/NAME#N`. Those are the
issue's expected edges. For each such issue in creation order (then number) it runs `<launcher> read --repo
--issue N` and parses its one JSON line. A run that timed out or could not start, and a line whose `verdict` is
`error` with a forge or transport `error` (`gh_missing`, `gh_failed`, `gh_timeout`), are the forge failing, not
the tool answering wrongly: the check is 75 `read_unavailable` with the issue and the `error` (a timeout is
`timeout`, a start failure `unreachable`), so a retry reads again, as a failed listing (2) is not final either.
Any other failed run, a line that is not a `read` verdict object, one whose `blocked_by` is not a list or one
whose `repo` or `issue` is not the one asked for is 1 `read_failed`. The first issue whose `blocked_by`, sorted, equals its sorted
expected edges is met (0) with `{"issue", "expected", "line"}`. With none, the check is 75 `no_matching_issue`
with the numbers read and the ones whose edges differed (`mismatched`).

A malformed `--repo` or `--since` is a usage error (2) before any read; an unreadable log, git or a forge
failure is 2 with one stderr line `verify-checks: <kind>: <message>`.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from agent_tools.project_contract import agent_platform
from agent_tools.system import forge_api
from agent_tools.verification.verify_checks import (
    GitError, ToolError, _forge_time, _invalid, _log_rows, _manager_merge_anchor, _merge_sha, _repo)

# The platform package's launcher of a "dotnet" row (lib/agent-tools.nix writeDotnetLauncher): it clears the
# runtime's code-loading variables, then execs the linked .NET executable with the row's name.
DOTNET_LAUNCHER = re.compile(
    rb"#!(?P<shell>/nix/store/[0-9a-z]{32}-[^/\s]+/bin/bash) -p\n"
    rb"unset \$\{!DOTNET_@\} \$\{!COMPlus_@\} \$\{!CORECLR_@\}\n"
    rb"export DOTNET_EnableDiagnostics=0\n"
    rb"export AGENT_PLATFORM_ROOT=(?P<root>/nix/store/[0-9a-z]{32}-agent-platform/share/agent-platform)\n"
    rb"exec (?P=shell) -p -e (?P<exe>/nix/store/[0-9a-z]{32}-agent-platform/libexec/agent-platform/agent-tools)"
    rb' (?P<command>[a-z][a-z0-9-]*) "\$@"\n*')
ISSUE_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)")
BARE_ISSUE = re.compile(r"(?<![\w/])#([1-9][0-9]*)")


def blocked_by(body: str, repo: str) -> list[str]:
    """The sorted blockers the body's `## Blocked by` section names, each `OWNER/NAME#N`."""
    found: set[str] = set()
    inside = False
    for line in body.splitlines():
        if line.startswith("## "):
            inside = line.rstrip() == "## Blocked by"
        elif inside:
            for slug, number in ISSUE_URL.findall(line):
                found.add(f"{slug}#{number}")
            for number in BARE_ISSUE.findall(ISSUE_URL.sub(" ", line)):
                found.add(f"{repo}#{number}")
    return sorted(found)


def activation_anchor(since: str, *, log: Path, repo_root: Path) -> datetime | None:
    """The time of the earliest ok activation whose commit has `since` as ancestor, or None."""
    return _manager_merge_anchor(_log_rows(log, ("activation.finished",)), since, repo_root)


def _filed_after(repo: str, anchor: datetime) -> list[tuple[int, list[str]]]:
    """The (number, expected edges) of each issue created after the anchor whose body names blockers."""
    path = f"repos/{repo}/issues?state=all&since={anchor:%Y-%m-%dT%H:%M:%SZ}&per_page=100"
    kept: list[tuple[datetime, int, list[str]]] = []
    for page in forge_api.api_pages(path):
        if not isinstance(page, list):
            raise _invalid("issue listing page is not an array")
        for entry in page:
            if not isinstance(entry, dict) or not isinstance(entry.get("number"), int):
                raise _invalid("issue entry has no number")
            if "pull_request" in entry:
                continue
            created = _forge_time(entry.get("created_at"), "issue created_at")
            body = entry.get("body")
            if created <= anchor or not isinstance(body, str):
                continue
            expected = blocked_by(body, repo)
            if expected:
                kept.append((created, entry["number"], expected))
    kept.sort(key=lambda item: (item[0], item[1]))
    return [(number, expected) for _, number, expected in kept]


FORGE_FAILURES = ("gh_missing", "gh_failed", "gh_timeout")


def _read(launcher: Path, repo: str, number: int, run) -> tuple[dict | None, str, str | None]:
    """The launcher's `read` line as an object or None, its stdout text and, when the forge failed, its code."""
    try:
        done = run([str(launcher), "read", "--repo", repo, "--issue", str(number)], capture_output=True,
                   text=True, timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "", "timeout"
    except (subprocess.SubprocessError, OSError):
        return None, "", "unreachable"
    try:
        line = json.loads(done.stdout)
    except ValueError:
        return None, done.stdout, None
    if isinstance(line, dict) and line.get("verdict") == "error" and line.get("error") in FORGE_FAILURES:
        return None, done.stdout, line["error"]
    if (done.returncode != 0 or not isinstance(line, dict) or line.get("verdict") != "read"
            or not isinstance(line.get("blocked_by"), list) or line.get("repo") != repo
            or type(line.get("issue")) is not int or line["issue"] != number):
        return None, done.stdout, None
    return line, done.stdout, None


def forge_issue_runtime(repo: str, anchor: datetime | None, *, launcher: Path,
                        run=subprocess.run) -> tuple[int, dict]:
    """The installed forge-issue is the .NET launcher and reads back an issue filed after the activation."""
    try:
        data = launcher.read_bytes()
    except OSError:
        return 1, {"reason": "no_launcher"}
    match = DOTNET_LAUNCHER.fullmatch(data)
    if match is None or match["command"] != b"forge-issue":
        return 1, {"reason": "not_dotnet"}
    if anchor is None:
        return 75, {"reason": "not_activated"}
    read: list[int] = []
    mismatched: list[int] = []
    for number, expected in _filed_after(repo, anchor):
        line, stdout, failure = _read(launcher, repo, number, run)
        if failure is not None:
            return 75, {"reason": "read_unavailable", "issue": number, "error": failure}
        if line is None:
            return 1, {"reason": "read_failed", "issue": number, "stdout": stdout}
        read.append(number)
        if sorted(line["blocked_by"]) == expected:
            return 0, {"issue": number, "expected": expected, "line": line}
        mismatched.append(number)
    return 75, {"reason": "no_matching_issue", "read": read, "mismatched": mismatched}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="forge-issue-runtime")
    parser.add_argument("--repo", type=_repo, required=True)
    parser.add_argument("--since", type=_merge_sha, required=True)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--launcher", type=Path, default=Path.home() / ".agents/bin/forge-issue")
    args = parser.parse_args(argv)
    log = args.log if args.log is not None else agent_platform.state_root() / "console" / "events.sqlite3"
    try:
        anchor = activation_anchor(args.since, log=log, repo_root=args.repo_root)
        code, report = forge_issue_runtime(args.repo, anchor, launcher=args.launcher, run=subprocess.run)
    except (GitError, ToolError, forge_api.ForgeError) as error:
        kind = getattr(error, "kind", getattr(error, "code", "git_error"))
        print(f"verify-checks: {kind}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
