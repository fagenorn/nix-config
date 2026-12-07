"""The one issue filed when the nightly Cut Sweep is red on the integration branch.

The command `cut-sweep-issue` files it:

    cut-sweep-issue file --repo <owner>/<name> --branch <branch> --sha <sha> --run-url <url>

CI runs it from source (`python -m agent_tools.delivery.cut_sweep_issue`) in the `report` job
of `cut-sweep.yaml`, after a red sweep on the branch.

An open issue carrying `MARKER` as a whole line files nothing (`open`, the lowest number), a
filer that would not be trusted raises `Refusal`, and else one issue is filed (`filed`). The
issue names the branch, the commit and the run, whose job logs hold the failing cut points.
Stdout is one line:

    {"action": "filed", "issue": 101}

`--repo` must be <owner>/<name>, `--sha` 40 lowercase hex digits and `--run-url` an https
URL; a refusal, or a forge error, prints `cut-sweep-issue: <reason>` on stderr, nothing on
stdout, and exits 2. The marker identifies an issue only when a trusted author wrote it.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterable
from typing import NamedTuple, Protocol

from agent_tools.delivery import cleanup_issue
from agent_tools.delivery.cleanup_issue import GitHubTracker, Issue, Refusal
from agent_tools.system import forge_api

COMMAND = "cut-sweep-issue"
MARKER = "<!-- agent:cut-sweep v1 -->"
WORKFLOW = "cut-sweep.yaml"
SHA = re.compile(r"[0-9a-f]{40}")


class Outcome(NamedTuple):
    action: str
    issue: int


class Tracker(Protocol):
    def open_issues(self) -> list[Issue]: ...

    def trusted_writer(self) -> bool: ...

    def create(self, title: str, body: str) -> int: ...


def is_cut_sweep(body: str) -> bool:
    return any(line.rstrip(" \r\t") == MARKER for line in body.splitlines())


def open_cut_sweep(issues: Iterable[Issue]) -> list[int]:
    return sorted(issue.number for issue in issues if is_cut_sweep(issue.body))


def draft(branch: str, sha: str, run_url: str) -> tuple[str, str]:
    title = f"Cut Sweep is red on {branch} at {sha[:12]}"
    body = "\n".join([
        MARKER,
        f"The nightly Cut Sweep (`{WORKFLOW}`) failed on `{branch}` at commit `{sha}`. "
        f"The job logs of the run hold the failing cut points: {run_url}",
        "",
        "## What to change",
        "",
        "Read the failing cut points (`cut after <point>: ...`) in the log, reproduce them "
        "with `ENGINE_CUT_SWEEP_ONLY`, and fix the engine, not the sweep.",
        "",
        "## Acceptance criteria",
        "",
        f"- [ ] [code] The Cut Sweep workflow is green on {branch} — measured: its next run on {branch}",
        "",
    ])
    return title, body


def run(tracker: Tracker, branch: str, sha: str, run_url: str) -> Outcome:
    numbers = open_cut_sweep(tracker.open_issues())
    if numbers:
        return Outcome("open", numbers[0])
    if not tracker.trusted_writer():
        raise Refusal("the filer is not a trusted author: its issue would be invisible to the next run")
    return Outcome("filed", tracker.create(*draft(branch, sha, run_url)))


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog=COMMAND)
    commands = top.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("file")
    for flag in ("--repo", "--branch", "--sha", "--run-url"):
        sub.add_argument(flag, required=True)
    return top


def execute(args: argparse.Namespace) -> str:
    if not cleanup_issue.SLUG.fullmatch(args.repo):
        raise Refusal(f"--repo is not <owner>/<name>: {args.repo}")
    if not SHA.fullmatch(args.sha):
        raise Refusal(f"--sha is not 40 lowercase hex digits: {args.sha}")
    if not args.run_url.startswith("https://"):
        raise Refusal(f"--run-url is not an https URL: {args.run_url}")
    outcome = run(GitHubTracker(args.repo, args.branch), args.branch, args.sha, args.run_url)
    return json.dumps({"action": outcome.action, "issue": outcome.issue})


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        line = execute(args)
    except (Refusal, forge_api.ForgeError) as error:
        print(f"{COMMAND}: {error}", file=sys.stderr)
        return 2
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
