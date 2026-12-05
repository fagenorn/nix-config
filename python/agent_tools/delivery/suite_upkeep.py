"""The weekly test upkeep: one issue asks the slowest tests with no alone catch to earn their place (issue 2140).

    suite-upkeep file --host H [--repo SLUG] [--report]

For every project of the fleet registry whose tracker is GitHub, it reads the contract and the two record files
(`bindings.workflow.tests.record`) at the integration branch commit `origin` lists, as `verify-pending run` reads
its projects, never the checkout. A project with no record declaration is skipped. The list is
`suite_record.uncaught`: every timings row that no recorded fault credits to it alone, slowest first; a row that failed
only in faults shared with another row stays on it.

An open issue by a trusted author (`cleanup_issue.trusted`) with `MARKER` as a whole line, found through the full REST
listing, files nothing (`open`). An empty list files nothing (`empty`). Otherwise one ordinary issue is filed
(`filed`): it names the `TOP` slowest rows with their recorded seconds and asks that each earn its place, by a
recorded fail proof of a fault it alone catches, or be removed or moved to nightly. A filer that would not be trusted
files nothing. The command never labels, comments or closes, and `--report` writes nothing: it prints `due`, with the
rows it would list, in place of `filed`.

Stdout is one `json.dumps(line, sort_keys=True)` per project, `{host, repo, action, issue, listed, reason}` with the
rows that were or would be listed, and `reason` set for `skipped` and `error`. Exit 1 when a line is an `error` (a
forge failure or an untrusted filer), 2 on a usage error (a `--host` that is not a hostname, a `--repo` no project
registers, a refused registry), otherwise 0. The open marked issue is the only state: closing it lets the next run file.
"""

import argparse
import json
import sys
from collections.abc import Iterable
from pathlib import Path

from agent_tools.delivery import cleanup_issue
from agent_tools.delivery.cleanup_issue import Issue
from agent_tools.project_contract import agent_platform
from agent_tools.system import forge_api
from agent_tools.verification import suite_record, verify_exec
from agent_tools.verification.verify_block import HOST

COMMAND = "suite-upkeep"
MARKER = "<!-- agent:suite-upkeep v1 -->"
TOP = 5


def is_marked(body: str) -> bool:
    return any(line.rstrip(" \r\t") == MARKER for line in body.splitlines())


def open_marked(issues: Iterable[Issue]) -> list[int]:
    return sorted(issue.number for issue in issues if is_marked(issue.body))


def draft(listed: list[tuple[str, float]], total: int) -> tuple[str, str]:
    title = f"Test upkeep: the {len(listed)} slowest of {total} tests with no alone catch"
    rows = "".join(f"| {name} | {seconds:.1f} |\n" for name, seconds in listed)
    body = (
        f"{MARKER}\n"
        f"{total} tests of the suite have never alone caught a recorded fault; these {len(listed)} are the "
        "slowest. A test that failed only together with another test in each recorded fault stays on the list.\n"
        "\n## Tests\n\n| Test | Recorded seconds |\n|---|---:|\n"
        f"{rows}"
        "\n## What to change\n\n"
        "Each test listed earns its place by a recorded fail proof of a fault it alone catches, or is removed or "
        "moved to nightly. A slow test never fails a change; this issue is the only signal.\n"
        "\n## Acceptance criteria\n\n"
        + "".join(f"- [ ] [code] {name} has a recorded fail proof of a fault it alone catches, or is removed or "
                  "moved to nightly — measured: the test is no longer in the slowest "
                  f"{TOP} rows `suite_record.uncaught` lists for the project's record\n" for name, _ in listed))
    return title, body


def line(host: str, repo: str, action: str, issue: int | None = None, listed: list[str] | None = None,
         reason: str | None = None) -> dict:
    return {"host": host, "repo": repo, "action": action, "issue": issue, "listed": listed or [], "reason": reason}


def read_record(root: Path, commit: str, record: dict) -> tuple[dict, list]:
    texts = [verify_exec.script_text(root, commit, record[member]) for member in ("timings", "catches")]
    if None in texts:
        raise ValueError("a record file is not at the integration branch commit")
    try:
        return suite_record.load_timings(texts[0]), suite_record.load_catches(texts[1])
    except ValueError as error:
        raise ValueError(f"a record file is not a timings object and a list of faults: {error}") from None


def file_project(args: argparse.Namespace, entry: dict, source: verify_exec.Source) -> dict | None:
    """The line of one project, or None when `--repo` names another."""
    tracker = source.snapshot["bindings"]["tracker"]
    repo = entry["project_id"]
    if tracker.get("kind") != "github":
        return None if args.repo else line(args.host, repo, "skipped", reason="tracker_not_github")
    slug = tracker["repo_slug"]
    if args.repo and slug != args.repo:
        return None
    record = (source.snapshot["bindings"]["workflow"].get("tests") or {}).get("record")
    if record is None:
        return line(args.host, slug, "skipped", reason="no_record")
    try:
        timings, faults = read_record(Path(entry["root"]), source.commit, record)
    except ValueError as error:
        return line(args.host, slug, "skipped", reason=str(error))
    listed = suite_record.uncaught(timings, faults, record.get("case_separator"))
    if not listed:
        return line(args.host, slug, "empty")
    top = listed[:TOP]
    names = [name for name, _ in top]
    github = cleanup_issue.GitHubTracker(slug)
    try:
        numbers = open_marked(github.open_issues())
        if numbers:
            return line(args.host, slug, "open", numbers[0])
        if args.report:
            return line(args.host, slug, "due", listed=names)
        if not github.trusted_writer():
            raise cleanup_issue.Refusal("the filer is not a trusted author: its issue would be invisible to the next run")
        title, body = draft(top, len(listed))
        return line(args.host, slug, "filed", github.create(title, body), names)
    except (cleanup_issue.Refusal, forge_api.ForgeError) as error:
        return line(args.host, slug, "error", reason=str(error))


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog=COMMAND)
    sub = top.add_subparsers(dest="command", required=True)
    file = sub.add_parser("file", help="file the weekly issue of each project's slowest uncaught tests")
    file.add_argument("--host", required=True, help="the host this run is on")
    file.add_argument("--repo", help="only the project whose tracker repository is this owner/name")
    file.add_argument("--report", action="store_true", help="print what would be filed and file nothing")
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if not HOST.fullmatch(args.host):
        print(f"{COMMAND}: --host {args.host} is not a hostname", file=sys.stderr)
        return 2
    try:
        registry = agent_platform.read_registry()
    except agent_platform.PlatformManifestError as error:
        print(f"{COMMAND}: the fleet registry is refused: {error.repair_id}", file=sys.stderr)
        return 2
    lines = []
    for entry in registry:
        try:
            with verify_exec.project_source(entry) as source:
                found = file_project(args, entry, source)
        except verify_exec.SourceError:
            found = None if args.repo else line(args.host, entry["project_id"], "skipped", reason="project_unresolved")
        if found is not None:
            lines.append(found)
    if args.repo and not any(found["repo"] == args.repo for found in lines):
        print(f"{COMMAND}: {args.repo} is not a registered project", file=sys.stderr)
        return 2
    for found in lines:
        print(json.dumps(found, sort_keys=True))
    return 1 if any(found["action"] == "error" for found in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
