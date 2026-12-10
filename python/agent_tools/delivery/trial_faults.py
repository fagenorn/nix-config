"""`trial-faults`: the faults file `trial-report --faults` reads, produced from the forge (#2485).

    trial-faults [--history <file>] [--project <slug>] --repo <slug> [--links <file>] [--mentions]

It takes each merged issue and its merge instant from the history (`trial_report.merges`, so the baseline issues are covered
as well as a trial's) and prints one compact sorted-key JSON line `{issue, kind, at}` per fault, by issue and instant: the
faults of each issue from its merge to 7 days after it (`trial_report.FAULT_DAYS`, both ends included). It reads the forge
with `gh api` and writes nothing. A fault is one of:

- `revert`: a commit of the default branch in that window whose message names a commit of one of the issue's merged pull
  requests (those whose `closingIssuesReferences` name it; the pull request's commits and its merge commit) as git writes it,
  `This reverts commit <sha>` (a full or an abbreviated sha of 7 characters or more), or names the pull request as the forge
  writes it, `Reverts <slug>#<pr>`; at the commit's date.
- `follow-up`: an issue created in that window (a pull request is no issue) whose body holds a line `Fault origin: #<n>`
  (case-insensitive), or that `--links` names with origin `n`, at its creation. `--links` is a file of JSON lines
  `{issue, origin}` (blank lines allowed), the lead's confirmed links.

A mere mention of `#<n>` makes no fault: a dependent issue, a `Blocked by` line or a reference to related work mentions an
issue without being its fault. `--mentions` prints instead the issues of the window that mention `#<n>` with no origin line
naming `n` and no link, one `{issue, mention, at}` line each, for the lead's look before the report is posted; an issue the
lead confirms goes into `--links`. Without that look the faults a follow-up filed without the origin line (every baseline
issue's) are not counted.

Exit 0, or exit 2 with stdout empty and one stderr line for malformed input (the history, `--links`) or an unreadable forge."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import engine_housekeeping, trial_report
from agent_tools.system import forge_api

PULLS_QUERY = ("query($owner: String!, $name: String!, $endCursor: String) { repository(owner: $owner, name: $name) { "
               "pullRequests(states: MERGED, first: 50, after: $endCursor) { pageInfo { hasNextPage endCursor } nodes { "
               "number mergeCommit { oid } commits(first: 100) { nodes { commit { oid } } } "
               "closingIssuesReferences(first: 20) { nodes { number } } } } } }")
_REVERTED = re.compile(r"This reverts commit ([0-9a-f]{7,40})\b", re.IGNORECASE)
_ORIGIN = re.compile(r"^[ \t]*fault origin:[ \t]*#(\d+)[ \t]*$", re.IGNORECASE | re.MULTILINE)


class FaultsError(Exception):
    """An input of the command is malformed or the forge cannot be read."""


def _stamp(instant: datetime) -> str:
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_links(path: Path) -> dict[int, int]:
    """The lead's confirmed links, each issue to its origin, from a file of JSON lines `{issue, origin}`."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise FaultsError(f"--links {path} is not readable: {error}") from None
    links: dict[int, int] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            found = json.loads(raw)
        except ValueError:
            found = None
        if (not isinstance(found, dict) or set(found) != {"issue", "origin"}
                or any(type(found[member]) is not int for member in found)):
            raise FaultsError(f"--links {path} line {number} is not a JSON object {{issue, origin}} of two integers")
        links[found["issue"]] = found["origin"]
    return links


def _pulls(slug: str) -> dict[int, list[tuple[int, set[str]]]]:
    """For each issue number, the merged pull requests that close it: `(number, the shas of its commits and merge commit)`."""
    owner, _, name = slug.partition("/")
    pages = forge_api.gh_json(["api", "graphql", "--paginate", "--slurp", "-f", f"query={PULLS_QUERY}",
                               "-f", f"owner={owner}", "-f", f"name={name}"])
    closing: dict[int, list[tuple[int, set[str]]]] = {}
    try:
        for page in pages:
            for pull in page["data"]["repository"]["pullRequests"]["nodes"]:
                shas = {node["commit"]["oid"].lower() for node in pull["commits"]["nodes"]}
                if pull["mergeCommit"] is not None:
                    shas.add(pull["mergeCommit"]["oid"].lower())
                for reference in pull["closingIssuesReferences"]["nodes"]:
                    closing.setdefault(reference["number"], []).append((pull["number"], shas))
    except (KeyError, TypeError):
        raise FaultsError("the forge's pull request listing is not the shape this command reads") from None
    return closing


def _pages(slug: str, path: str) -> list[dict]:
    items = [item for page in forge_api.api_pages(f"repos/{slug}/{path}") for item in page]
    if not all(isinstance(item, dict) for item in items):
        raise FaultsError(f"the forge's {path.split('?')[0]} listing holds an entry that is no object")
    return items


def _reverts(slug: str, issue: int, merged: datetime, until: datetime, pulls: list[tuple[int, set[str]]]) -> list[dict]:
    window = f"commits?since={_stamp(merged)}&until={_stamp(until)}&per_page=100"
    names = {f"{slug}#{number}".lower() for number, _ in pulls}
    shas = set().union(*(each for _, each in pulls))
    found = []
    for each in _pages(slug, window):
        try:
            message, at = each["commit"]["message"], each["commit"]["committer"]["date"]
            instant = parse_rfc3339_utc(at)
        except (KeyError, TypeError, ValueError):
            raise FaultsError("the forge's commit listing is not the shape this command reads") from None
        named = any(sha.startswith(prefix.lower()) for prefix in _REVERTED.findall(message) for sha in shas) or any(
            re.search(rf"\bReverts\s+{re.escape(name)}(?!\d)", message, re.IGNORECASE) for name in names)
        if named and merged <= instant <= until:
            found.append({"issue": issue, "kind": "revert", "at": at})
    return found


def _created(slug: str, merged: datetime, until: datetime) -> list[tuple[int, str, str, datetime]]:
    found = []
    for each in _pages(slug, f"issues?state=all&since={_stamp(merged)}&per_page=100"):
        try:
            instant = parse_rfc3339_utc(each["created_at"])
            if "pull_request" not in each and merged <= instant <= until:
                found.append((each["number"], each["body"] or "", each["created_at"], instant))
        except (KeyError, TypeError, ValueError):
            raise FaultsError("the forge's issue listing is not the shape this command reads") from None
    return found


def faults(history: Path, repo: str, project: str | None, links: dict[int, int], mentions: bool) -> list[dict]:
    """The fault lines of every merged issue of the history, or with `mentions` the mention lines."""
    lines = trial_report.read_history(history)
    if project is not None:
        lines = [line for line in lines if line["project"] == project]
    elif len({line["project"] for line in lines}) > 1:
        raise FaultsError("the history holds runs of several projects: name one with --project")
    merged = trial_report.merges(lines)
    pulls = {} if mentions else _pulls(repo)
    out: list[dict] = []
    for issue, at in sorted(merged.items()):
        until = at + timedelta(days=trial_report.FAULT_DAYS)
        if not mentions:
            out.extend(_reverts(repo, issue, at, until, pulls.get(issue, [])))
        for number, body, created, _ in _created(repo, at, until):
            if number == issue:
                continue
            origins = {int(each) for each in _ORIGIN.findall(body)} | ({links[number]} if number in links else set())
            if not mentions and issue in origins:
                out.append({"issue": issue, "kind": "follow-up", "at": created})
            elif mentions and issue not in origins and re.search(rf"(?<![\w/])#{issue}(?!\d)", body):
                out.append({"issue": number, "mention": issue, "at": created})
    if mentions:
        return sorted(out, key=lambda each: (each["mention"], each["issue"]))
    return sorted(out, key=lambda each: (each["issue"], parse_rfc3339_utc(each["at"]), each["kind"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="trial-faults", description=__doc__)
    parser.add_argument("--history", type=Path, help="the history file (default: the engine's own)")
    parser.add_argument("--project", help="the project's slug: only its runs (a history of several needs one)")
    parser.add_argument("--repo", required=True, help="the forge repository, <owner>/<name>")
    parser.add_argument("--links", type=Path, help="JSON lines {issue, origin}: the lead's confirmed follow-up links")
    parser.add_argument("--mentions", action="store_true", help="list the issues that mention an issue with no origin line or link")
    args = parser.parse_args(argv)
    try:
        if re.fullmatch(r"[^/\s]+/[^/\s]+", args.repo) is None:
            raise FaultsError(f"--repo {args.repo!r} is not <owner>/<name>")
        found = faults(args.history or engine_housekeeping.history_path(), args.repo, args.project,
                       {} if args.links is None else read_links(args.links), args.mentions)
    except (FaultsError, trial_report.ReportError, forge_api.ForgeError) as error:
        sys.stderr.write("trial-faults: " + " ".join(str(error).split()) + "\n")
        return 2
    sys.stdout.write("".join(json.dumps(each, sort_keys=True, separators=(",", ":")) + "\n" for each in found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
