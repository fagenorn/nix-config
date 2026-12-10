"""`trial-report`: the arms of a trial compared over the engine's run history (#2525).

`report(history, arms, faults, diffs, project)` reads the history file (`engine_housekeeping`) and answers one entry per
arm, in the order the arms are given. An arm is `NAME=on:SWITCH` (the runs that recorded the switch on), `NAME=off:SWITCH` (the runs
that did not: the switch off, or a line written before the record existed) or `NAME=FROM..TO` (the runs that ended on a UTC
date from FROM to TO inclusive, whatever their switches), each date `YYYY-MM-DD`. A `SWITCH` of `on:` or `off:` is one of
`engine_trials.SWITCHES`.

The arms `NAME=trial:SWITCH` and `NAME=control:SWITCH` (#2485) compare the concurrent arms of a controlled trial, a `SWITCH`
of `engine_trials.CONTROLLED`, over its eligible light-route issues. An issue is of the recorded arm `trial` or `control` when
every one of its lines recorded SWITCH on and that `arm` (an issue with a line that recorded no arm is of neither). It is in the
arm when it also has at least one `review-arm` step, every one of its `review-arm` steps has the outcome `one` (trial) or `both`
(control), and one of its lines holds a `lite-independent` step, which makes it a light-route issue. An issue of the recorded
arm with any other `review-arm` outcome (`outside`, `off`, `error` or mixed visits), a full-route issue (no `lite-independent`
step) or no `review-arm` step falls in neither arm: it is the same check in both arms, so ineligible issues are dropped from
both alike, and the arm's entry gives `left_out`, their count (other arms have no `left_out`). The 1 to 8 December date arm
stays the separate, confounded comparison. The per-arm numbers below are over the issues the arm holds.

Which lines count. The faults and the diffs name an issue by its number alone, so the report is of one project: `project`
keeps the lines of that project, and a history of several projects with none named is refused (`ReportError`). A run that
is continued and ends again has several lines; only its last line is read, the complete one. A line that is no history
line is skipped. The lines of an arm are grouped by issue (a root run and its child runs are lines
of the same issue), so an issue's spend and turns are the sums over its steps.

Per arm (`as_json`):

- `issues`: the issues with a line in the arm;
- `spend_usd`, `turns`: `{median, mean}` over the issues of each issue's total (a step with no spend or no turns counts 0;
  `null` members when the arm holds no issue; means are rounded to 2 decimals);
- `cut_sessions`: the agent steps (a step with a role) whose outcome is `out-of-bounds`: a session cut at a cap;
- `fix_round_spend_usd`: the spend of the steps named `*-fix` and `*-fix-review`, over the issues of the arm (mean per issue);
- `after_merge_faults`: the faults of `--faults` (a JSON line each, `{issue, kind, at}` with `kind` `revert` or `follow-up`)
  of an issue of the arm that fall from the issue's merge to 7 days after it; the merge is taken as the instant of the issue's
  latest line (a child run ends before its root) when it ended `done`, and an issue whose latest line did not has none;
  `null` with no `--faults`;
- `loosened_checks`: the issues of the arm whose diff (`--diffs <dir>`, one `<issue>.diff` each, a unified diff) loosens the
  rule a check enforces (`loosens`); `null` with no `--diffs`.

`loosens(diff)` is true when the diff changes a rule table (`RULE_TABLES`) so that its check passes more: a table entry added
(an exception, a path in an allowed list), a number of an entry raised (a ceiling), or an entry's list widened. A lowered
number, a narrowed list, a removed entry, a comment and code that is no table entry never count. It reads only what a diff
shows, so it is a count of candidates for the lead's look, not a verdict.

`merges(lines)` is the merge instant of each issue the lines hold (the latest line ended `done`), which `trial-faults` reads.

Nothing here reads the forge or a repository: the faults and the diffs are the caller's files. `--faults` is produced by
`trial-faults` (#2485), which reads the forge for the reverts and follow-ups of each merged issue."""

from __future__ import annotations

import argparse
import json
import math
import sys
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Mapping

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import engine_housekeeping, engine_trials
from agent_tools.delivery.procedure_terms import OUT_OF_BOUNDS

FAULT_DAYS = 7
FAULT_KINDS = ("revert", "follow-up")
# The files whose entries are the rules a lint or layout check enforces: the layout test's import table, the
# engine's size ceilings and the agnostic lint's exemptions.
RULE_TABLES = ("tests/test_agent_tools_layout.py", "python/agent_tools/delivery/size_caps.py",
               "python/agent_tools/delivery/agnostic_lint.py")
_ARM = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)=(?:(?P<mode>on|off|trial|control):(?P<switch>[a-z][a-z0-9-]*)"
                  r"|(?P<first>\d{4}-\d{2}-\d{2})\.\.(?P<last>\d{4}-\d{2}-\d{2}))$")
_PATH = re.compile(r"^\+\+\+ (?:b/)?(?P<path>\S+)")
_KEY = re.compile(r"""^(?P<key>[A-Z][A-Z0-9_]*|"[^"]*"|'[^']*')\s*[:=]\s*(?P<value>\S.*)$""")
_ITEM = re.compile(r"""^(?:"[^"]*"|'[^']*'|\((?:\s*(?:"[^"]*"|'[^']*')\s*,?)+\)),?$""")
_NUMBER = re.compile(r"\d+(?:_\d+)*")
_QUOTED = re.compile(r"""["']([^"']*)["']""")


class ReportError(Exception):
    """An input of the report is unreadable or malformed."""


@dataclass(frozen=True)
class Arm:
    name: str
    switch: str | None = None
    on: bool = True
    first: date | None = None
    last: date | None = None
    role: str | None = None  # `trial` or `control`: the recorded arm of a controlled switch, judged per issue (`_controlled`)

    def holds(self, line: Mapping) -> bool:
        if self.switch is not None:
            trials = line.get("trials")
            on = isinstance(trials, dict) and trials.get(self.switch) is True
            return on == self.on
        ended = parse_rfc3339_utc(line["ended"]).date()
        return self.first <= ended <= self.last


def parse_arm(spec: str) -> Arm:
    found = _ARM.fullmatch(spec)
    if found is None:
        raise ReportError(f"--arm {spec!r} is not NAME=on:SWITCH, NAME=off:SWITCH, NAME=trial:SWITCH, NAME=control:SWITCH "
                          f"or NAME=FROM..TO (dates YYYY-MM-DD)")
    if found["mode"] in engine_trials.ARMS:
        if found["switch"] not in engine_trials.CONTROLLED:
            raise ReportError(f"--arm {spec!r} names no controlled trial switch: {', '.join(engine_trials.CONTROLLED)}")
        return Arm(found["name"], switch=found["switch"], role=found["mode"])
    if found["mode"] is not None:
        if found["switch"] not in engine_trials.SWITCHES:
            raise ReportError(f"--arm {spec!r} names no trial switch: {', '.join(engine_trials.SWITCHES)}")
        return Arm(found["name"], switch=found["switch"], on=found["mode"] == "on")
    try:
        first, last = date.fromisoformat(found["first"]), date.fromisoformat(found["last"])
    except ValueError as error:
        raise ReportError(f"--arm {spec!r} has an invalid date: {error}") from None
    if first > last:
        raise ReportError(f"--arm {spec!r} ends before it starts")
    return Arm(found["name"], first=first, last=last)


def read_history(path: Path) -> list[dict]:
    """The last readable line of each run of the history file, in file order of those last lines."""
    try:
        data = Path(path).read_bytes()
    except OSError as error:
        raise ReportError(f"the history {path} is not readable: {error.strerror or error}") from None
    last: dict[str, dict] = {}
    for raw in data.split(b"\n"):
        try:
            found = json.loads(raw.decode("utf-8"))
            if (not isinstance(found, dict) or found.get("format") != engine_housekeeping.HISTORY_FORMAT
                    or any(member not in found for member in engine_housekeeping.HISTORY_MEMBERS)
                    or not isinstance(found["steps"], list) or not isinstance(found["run"], str)
                    or not isinstance(found["project"], str) or type(found["issue"]) is not int):
                continue
            parse_rfc3339_utc(found["ended"])
        except (ValueError, RecursionError):
            continue
        last.pop(found["run"], None)
        last[found["run"]] = found
    return list(last.values())


def read_faults(path: Path) -> list[tuple[int, datetime]]:
    """The `(issue, at)` of each fault a file of JSON lines `{issue, kind, at}` records."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ReportError(f"the faults file {path} is not readable: {error}") from None
    faults = []
    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            found = json.loads(raw)
            if (not isinstance(found, dict) or set(found) != {"issue", "kind", "at"} or found["kind"] not in FAULT_KINDS
                    or type(found["issue"]) is not int):
                raise ValueError("not {issue, kind, at} with kind revert or follow-up")
            faults.append((found["issue"], parse_rfc3339_utc(found["at"])))
        except ValueError as error:
            raise ReportError(f"line {number} of the faults file {path}: {error}") from None
    return faults


def _entries(path: str, lines: Iterable[str]) -> dict[str, list[str | None]]:
    """The table entries among the diff lines of one file: key to the values, `None` for a bare list item."""
    found: dict[str, list[str | None]] = defaultdict(list)
    for text in lines:
        text = re.sub(r"\s+#.*$", "", text.strip()).rstrip(",").strip()
        if not text or text.startswith("#"):
            continue
        keyed = _KEY.fullmatch(text)
        if keyed is not None:
            found[keyed["key"]].append(keyed["value"])
        elif _ITEM.fullmatch(text + ","):
            found[text].append(None)
    return found


def _numbers(text: str) -> list[int]:
    return [int(each.replace("_", "")) for each in _NUMBER.findall(text)]


def _wider(old: str, new: str) -> bool:
    """Whether the value `new` of an entry passes more than `old`: a number raised or added, or a quoted name added."""
    before, after = _numbers(old), _numbers(new)
    if len(after) > len(before) or any(a > b for a, b in zip(after, before)):
        return True
    return bool(set(_QUOTED.findall(new)) - set(_QUOTED.findall(old)))


def loosens(diff: str) -> bool:
    """Whether the unified `diff` loosens an entry of a rule table (`RULE_TABLES`)."""
    removed: dict[str, list[str]] = defaultdict(list)
    added: dict[str, list[str]] = defaultdict(list)
    path = None
    for line in diff.splitlines():
        header = _PATH.match(line)
        if header is not None:
            path = header["path"]
        elif path in RULE_TABLES and line.startswith("-") and not line.startswith("--- "):
            removed[path].append(line[1:])
        elif path in RULE_TABLES and line.startswith("+"):
            added[path].append(line[1:])
    for path, lines in added.items():
        before = _entries(path, removed[path])
        for key, values in _entries(path, lines).items():
            for value in values:
                if key not in before:
                    return True
                olds = [old for old in before[key] if old is not None]
                if value is not None and olds and all(_wider(old, value) for old in olds):
                    return True
    return False


def _count(value: object) -> float:
    """A step's spend or turns; 0 for a value that is no finite number."""
    return value if type(value) in (int, float) and math.isfinite(value) else 0


def merges(lines: Iterable[dict]) -> dict[int, datetime]:
    """The merge instant of each issue the lines hold: the instant of its latest line (a child run ends before its root) when
    that line ended `done`; an issue whose latest line did not has none and is not in the answer."""
    latest: dict[int, tuple[datetime, str]] = {}
    for line in lines:
        ended = parse_rfc3339_utc(line["ended"])
        if line["issue"] not in latest or ended >= latest[line["issue"]][0]:
            latest[line["issue"]] = (ended, line["end"])
    return {issue: ended for issue, (ended, end) in latest.items() if end == "done"}


def _issue_totals(lines: list[dict]) -> dict[int, dict]:
    totals: dict[int, dict] = {}
    for line in lines:
        each = totals.setdefault(line["issue"], {"spend": 0.0, "turns": 0, "cut": 0, "fix": 0.0, "merged": None})
        for step in line["steps"]:
            if not isinstance(step, dict):
                continue
            spend = _count(step.get("spend_usd"))
            each["spend"] += spend
            each["turns"] += _count(step.get("turns"))
            if step.get("role") is not None and step.get("outcome") == OUT_OF_BOUNDS:
                each["cut"] += 1
            name = str(step.get("step"))
            if name.endswith("-fix") or name.endswith("-fix-review"):
                each["fix"] += spend
    merged = merges(lines)
    for issue, each in totals.items():
        each["merged"] = merged.get(issue)
    return totals


def _statistics(values: list[float]) -> dict:
    if not values:
        return {"median": None, "mean": None}
    return {"median": round(statistics.median(values), 2), "mean": round(statistics.fmean(values), 2)}


def _loosened(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return loosens(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as error:
        raise ReportError(f"the diff {path} is not readable: {error.strerror or error}") from None


def _controlled(arm: Arm, lines: list[dict]) -> tuple[list[dict], int]:
    """The lines of the issues a trial or control arm holds, and the count of issues of its recorded arm it leaves out."""
    issues: dict[int, list[dict]] = defaultdict(list)
    for line in lines:
        issues[line["issue"]].append(line)
    verdict = "one" if arm.role == "trial" else "both"
    held: list[dict] = []
    left_out = 0
    for group in issues.values():
        if not all(isinstance(line.get("trials"), dict) and line["trials"].get(arm.switch) is True
                   and line.get("arm") == arm.role for line in group):
            continue
        steps = [step for line in group for step in line["steps"] if isinstance(step, dict)]
        outcomes = [step.get("outcome") for step in steps if step.get("step") == "review-arm"]
        if outcomes and all(outcome == verdict for outcome in outcomes) and any(
                step.get("step") == "lite-independent" for step in steps):
            held.extend(group)
        else:
            left_out += 1
    return held, left_out


def _arm_report(arm: Arm, lines: list[dict], faults: list[tuple[int, datetime]] | None,
                diffs: Path | None) -> dict:
    left_out = None
    if arm.role is not None:
        held, left_out = _controlled(arm, lines)
    else:
        held = [line for line in lines if arm.holds(line)]
    totals = _issue_totals(held)
    after_merge = None
    if faults is not None:
        after_merge = sum(1 for issue, at in faults
                          if (merged := totals.get(issue, {}).get("merged")) is not None
                          and timedelta(0) <= at - merged <= timedelta(days=FAULT_DAYS))
    loosened = None
    if diffs is not None:
        loosened = sum(1 for issue in totals if _loosened(diffs / f"{issue}.diff"))
    found = {"arm": arm.name, "issues": len(totals),
            "spend_usd": _statistics([each["spend"] for each in totals.values()]),
            "turns": _statistics([each["turns"] for each in totals.values()]),
            "cut_sessions": sum(each["cut"] for each in totals.values()),
            "fix_round_spend_usd": (round(sum(each["fix"] for each in totals.values()) / len(totals), 2)
                                    if totals else None),
            "after_merge_faults": after_merge, "loosened_checks": loosened}
    if left_out is not None:
        found["left_out"] = left_out
    return found


def report(history: Path, arms: list[Arm], faults: Path | None = None, diffs: Path | None = None,
           project: str | None = None) -> dict:
    lines = read_history(history)
    if project is not None:
        lines = [line for line in lines if line["project"] == project]
    elif len({line["project"] for line in lines}) > 1:
        raise ReportError("the history holds runs of several projects, and the faults and diffs name an issue by its "
                          "number alone: name one with --project")
    recorded = None if faults is None else read_faults(faults)
    if diffs is not None and not Path(diffs).is_dir():
        raise ReportError(f"the diffs directory {diffs} is not a directory")
    return {"arms": [_arm_report(arm, lines, recorded, None if diffs is None else Path(diffs)) for arm in arms]}


def main(argv: list[str] | None = None) -> int:
    """`trial-report [--history <file>] [--project <slug>] [--faults <file>] [--diffs <dir>] --arm <arm>...`: one
    line of compact sorted-key JSON, `{"arms": [...]}`, an entry per `--arm`; exit 0, or exit 2 with stdout empty and
    one stderr line for a malformed `--arm` or an unreadable input. It writes nothing."""
    parser = argparse.ArgumentParser(prog="trial-report", description=__doc__)
    parser.add_argument("--history", type=Path, help="the history file (default: the engine's own)")
    parser.add_argument("--faults", type=Path, help="JSON lines {issue, kind, at}: reverts and follow-up fixes")
    parser.add_argument("--diffs", type=Path, help="a directory of <issue>.diff files, one per merged change")
    parser.add_argument("--project", help="the project's slug: only its runs (a history of several needs one)")
    parser.add_argument("--arm", action="append", required=True, metavar="NAME=on:SWITCH|off:SWITCH|trial:SWITCH|control:SWITCH|FROM..TO")
    args = parser.parse_args(argv)
    try:
        arms = [parse_arm(spec) for spec in args.arm]
        document = report(args.history or engine_housekeeping.history_path(), arms, args.faults, args.diffs, args.project)
    except ReportError as error:
        sys.stderr.write("trial-report: " + " ".join(str(error).split()) + "\n")
        return 2
    sys.stdout.write(json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
