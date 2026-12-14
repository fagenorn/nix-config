"""`trial-report`: the arms of a trial compared over the engine's run history (#2525).

`report(history, arms, faults, diffs, project, runs)` reads the history file (`engine_housekeeping`) and the runs root
(`engine_ledger.runs_root()` unless `runs` names one) and answers one entry per arm, in the order the arms are given. An arm is `NAME=on:SWITCH` (the issues whose last run recorded the switch on), `NAME=off:SWITCH` (the issues whose last run
did not: the switch off, or a line written before the record existed) or `NAME=FROM..TO` (the issues whose last run ended on a
UTC date from FROM to TO inclusive, whatever its switches), each date `YYYY-MM-DD`. A `SWITCH` is one of
`engine_trials.SWITCHES`, or one of `engine_trials.ENDED` to read the history of runs made while it ran.

Placement (`PLACEMENT_RULE`, printed as the document's `placement_rule`). An issue is placed whole by its last run, the
delivery's end: its latest history line (the root run's end, the instant the report takes as the merge for after-merge faults).
A switch arm holds the issue by that line's `trials` reading of the switch, a window arm by whether that line's date is in
the window; then every line of the issue counts in that arm, so an issue is in exactly one of any set of windows that do not
overlap, and in exactly one of a switch's on and off arms.
For the ended `review-calibration` switch (#2484, read from the history of runs made while it ran) the line's reading is off
when the issue's runs store independent results and none says the switch reached its review (`calibrated`: an outline-build
review was given no switches), so such an issue is a control issue, not a calibrated one; an issue with no stored independent
result keeps the line's reading. A run's results are swept with its directory, so a line written while the switch ran also
carries `calibrated` (`engine_housekeeping`) and stands for a run whose results are gone.

Recorded arm. A history line may carry `trial_arm`, `{"switch": <an engine_trials.SWITCHES or ENDED name>, "arm": "trial" or "control"}`
(the concurrent control of a trial records it; this report only reads it). An issue whose lines record it is placed by the
record, whatever its `trials` or its last run say: in the arms of the recorded switch, `trial` is `on:SWITCH` and `control`
is `off:SWITCH`, by the latest line that records it, and the issue is never re-placed, so it is not counted in `placed`.
An arm of another switch or a window places it by its last run as any other issue. A `trial_arm` of another shape on a
line the report reads (the last line of a run, of the project named) is a `ReportError` naming the run, never a silent
re-placement. A `runs` that names no directory, or one that cannot be read, is a `ReportError` too.

Which lines count. The faults and the diffs name an issue by its number alone, so the report is of one project: `project`
keeps the lines of that project, and a history of several projects with none named is refused (`ReportError`). A run that
is continued and ends again has several lines; only its last line is read, the complete one. A line that is no history
line is skipped. The lines of an arm are grouped by issue (a root run and its child runs are lines
of the same issue), so an issue's spend and turns are the sums over its steps.

Per arm (`as_json`):

- `issues`: the issues placed in the arm;
- `placed`: the issues of the arm with a run outside it (a run the arm would not hold alone), which the rule counted here whole;
- `spend_usd`, `turns`: `{median, mean}` over the issues of each issue's total (a step with no spend or no turns counts 0;
  `null` members when the arm holds no issue; means are rounded to 2 decimals);
- `cut_sessions`: the agent steps (a step with a role) whose outcome is `out-of-bounds`: a session cut at a cap;
- `build_sessions`, `build_spend_usd`, `build_cuts`: the build sessions' measure, each `{total, per_issue}` (`per_issue`
  the mean over the issues of the arm, rounded to 2 decimals, `null` when the arm holds no issue): the implementer build sessions
  (a step with a role whose procedure and step are `BUILD_STEPS`, `outline-slice/build` and the ended `outline-together/build-all`), their
  spend in USD, and those of them whose outcome is `out-of-bounds` (cut at a cap);
- `fix_round_spend_usd`: the spend of the steps named `*-fix` and `*-fix-review`, and of the verify and landing fix rounds' own
  steps (`FIX_ROUND_STEPS`: `fix`, `fix-review`, `fix-review-again`, `retest`, `ci-review`, `merge-rereview`), over the issues of
  the arm (mean per issue): the review sessions the mechanical-fix trial removes count, so its saving reads here;
- `owner_stops`: `{median, mean, total}` over the issues of the arm of each issue's owner-decision stops, read with the
  `owner_stops` reader (#2529) from the ledgers of the runs the issue's lines name: a stop counts in the run that reached
  it, so a child's stop counts in the child run and the parent's echo of it counts nowhere (`null` median and mean, total
  0, when the arm holds no issue);
- `owner_stops_unread`: the arm's runs whose ledger is gone (a run directory is deleted 14 days after its issue closed) or
  refused; they count no stops, and the number keeps a swept run from reading as zero stops;
- `held_findings`: `{by_class: {rule: n, style: n}, rules: [[rule, n], ...]}`, the findings the independent review held back
  (review calibration, #2484) in the arm's runs, read from the `held` list of every stored `*-independent` result
  (`results/<step>.<visit>.json` under the runs root, every visit counted, so a group re-run counts its findings again).
  `by_class` counts them by class (only classes that occur), `rules` lists each rule a `rule` finding cites with its
  count, most first, then by name. A result with no `held`, and a run with no independent result or no run directory,
  adds nothing; an independent result that cannot be read is a `ReportError` naming the run. The report reads the
  results on each call and writes nothing;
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

Nothing here reads the forge or a repository: the faults and the diffs are the caller's files."""

from __future__ import annotations

import argparse
import json
import math
import sys
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Mapping

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import engine_housekeeping, engine_ledger, engine_trials, held_findings, owner_stops
from agent_tools.delivery.procedure_terms import OUT_OF_BOUNDS

FAULT_DAYS = 7
PLACEMENT_RULE = ("An issue is placed whole in one arm by its last run, its latest history line: a switch arm reads the "
                  "switch in that line's trials, a window arm holds it when that line ended inside the window, and every "
                  "run of the issue then counts there.")
BUILD_STEPS = (("outline-slice", "build"), ("outline-together", "build-all"))  # the second is of ended runs, kept for their lines
KNOWN_SWITCHES = (*engine_trials.SWITCHES, *engine_trials.ENDED)
FIX_ROUND_STEPS = frozenset(("fix", "fix-review", "fix-review-again", "retest", "ci-review", "merge-rereview"))
FAULT_KINDS = ("revert", "follow-up")
TRIAL_ARMS = ("trial", "control")
# The files whose entries are the rules a lint or layout check enforces: the layout test's import table, the
# engine's size ceilings and the agnostic lint's exemptions.
RULE_TABLES = ("tests/test_agent_tools_layout.py", "python/agent_tools/delivery/size_caps.py",
               "python/agent_tools/delivery/agnostic_lint.py")
_ARM = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)=(?:(?P<mode>on|off):(?P<switch>[a-z][a-z0-9-]*)"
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
        raise ReportError(f"--arm {spec!r} is not NAME=on:SWITCH, NAME=off:SWITCH or NAME=FROM..TO (dates YYYY-MM-DD)")
    if found["mode"] is not None:
        if found["switch"] not in KNOWN_SWITCHES:
            raise ReportError(f"--arm {spec!r} names no trial switch: {', '.join(KNOWN_SWITCHES)}")
        return Arm(found["name"], switch=found["switch"], on=found["mode"] == "on")
    try:
        first, last = date.fromisoformat(found["first"]), date.fromisoformat(found["last"])
    except ValueError as error:
        raise ReportError(f"--arm {spec!r} has an invalid date: {error}") from None
    if first > last:
        raise ReportError(f"--arm {spec!r} ends before it starts")
    return Arm(found["name"], first=first, last=last)


def _check_trial_arm(found: Mapping) -> None:
    """Refuse a history line whose `trial_arm` is not `{switch, arm}` of a known switch and `trial` or `control`."""
    if "trial_arm" not in found:
        return
    record = found["trial_arm"]
    if not (isinstance(record, dict) and set(record) == {"switch", "arm"} and record["switch"] in KNOWN_SWITCHES
            and record["arm"] in TRIAL_ARMS):
        raise ReportError(f"the history line of run {found['run']} has a malformed trial_arm: it must be "
                          f"{{\"switch\": one of {', '.join(KNOWN_SWITCHES)}, \"arm\": \"trial\" or \"control\"}}")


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


def _last_line(group: list[dict]) -> dict:
    """The latest line of an issue (the last of those that ended at the same instant): its last run, the delivery's end."""
    return max(reversed(group), key=lambda line: parse_rfc3339_utc(line["ended"]))


def _issue_totals(lines: list[dict], stops: Mapping[str, int]) -> dict[int, dict]:
    totals: dict[int, dict] = {}
    groups: dict[int, list[dict]] = defaultdict(list)
    for line in lines:
        groups[line["issue"]].append(line)
        each = totals.setdefault(line["issue"], {"spend": 0.0, "turns": 0, "cut": 0, "fix": 0.0, "builds": 0, "build_spend": 0.0, "build_cuts": 0, "merged": None, "stops": 0})
        each["stops"] += stops.get(line["run"], 0)
        for step in line["steps"]:
            if not isinstance(step, dict):
                continue
            spend = _count(step.get("spend_usd"))
            each["spend"] += spend
            each["turns"] += _count(step.get("turns"))
            if step.get("role") is not None and step.get("outcome") == OUT_OF_BOUNDS:
                each["cut"] += 1
            if step.get("role") is not None and (step.get("procedure"), step.get("step")) in BUILD_STEPS:
                each["builds"] += 1
                each["build_spend"] += spend
                each["build_cuts"] += step.get("outcome") == OUT_OF_BOUNDS
            name = str(step.get("step"))
            if name.endswith("-fix") or name.endswith("-fix-review") or name in FIX_ROUND_STEPS:
                each["fix"] += spend
    for issue, group in groups.items():
        last = _last_line(group)
        totals[issue]["merged"] = parse_rfc3339_utc(last["ended"]) if last["end"] == "done" else None
    return totals


def _independent_results(line: Mapping, runs: Path) -> list[tuple[str, dict]]:
    """`(file name, parsed result)` of every stored independent result of the run of a history `line`; none when the run
    has no results or is gone, a `ReportError` naming the run when one cannot be listed or parsed."""
    if not engine_ledger.RUN_ID_RE.fullmatch(line["run"]):
        return []
    try:
        names = sorted((runs / line["run"] / "results").iterdir())
    except (FileNotFoundError, NotADirectoryError):   # no results, or housekeeping removed the run
        return []
    except OSError as error:
        raise ReportError(f"the results of run {line['run']} are not listable: {error.strerror or error}") from None
    found = []
    for path in names:
        if not held_findings.INDEPENDENT.fullmatch(path.name):
            continue
        try:
            found.append((path.name, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as error:
            raise ReportError(f"the independent result {path.name} of run {line['run']} is not readable: "
                              f"{error}") from None
    return found


def _held_findings(held: list[dict], runs: Path) -> dict:
    """The findings the independent results of the runs `held` stored in `held`, counted by class and by cited rule."""
    classes: Counter = Counter()
    rules: Counter = Counter()
    for line in held:
        for name, result in _independent_results(line, runs):
            try:
                found = held_findings.read(result)
            except ValueError as error:
                raise ReportError(f"the independent result {name} of run {line['run']} is not readable: "
                                  f"{error}") from None
            for each in found:
                classes[each["class"]] += 1
                if each["class"] == "rule":
                    rules[each["rule"]] += 1
    return {"by_class": dict(sorted(classes.items())),
            "rules": [[rule, count] for rule, count in sorted(rules.items(), key=lambda item: (-item[1], item[0]))]}


def _applied(group: list[dict], runs: Path) -> bool:
    """Whether the ended `review-calibration` switch reached a review of an issue's runs (`held_findings.calibrated`): true
    when a run's stored independent result says so, or, for a run whose results are gone (swept), its history line's
    `calibrated`; also true when no run says anything (the record stands)."""
    said = []
    for line in group:
        results = _independent_results(line, runs)
        if results:
            said.append(any(held_findings.calibrated(result) for _, result in results))
        elif isinstance(line.get("calibrated"), bool):
            said.append(line["calibrated"])
    return not said or any(said)


def _statistics(values: list[float]) -> dict:
    if not values:
        return {"median": None, "mean": None}
    return {"median": round(statistics.median(values), 2), "mean": round(statistics.fmean(values), 2)}


def _per_issue(totals: Mapping[int, dict], member: str, digits: int | None = None) -> dict:
    """`{total, per_issue}` of one member over the issues: the sum, rounded to `digits` decimals when given (0 too), and
    its mean per issue (`None` with no issue)."""
    total = sum(each[member] for each in totals.values())
    return {"total": round(total, digits) if digits is not None else total,
            "per_issue": round(total / len(totals), 2) if totals else None}


def _loosened(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return loosens(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as error:
        raise ReportError(f"the diff {path} is not readable: {error.strerror or error}") from None


def _read_as_applied(arm: Arm, line: dict, group: list[dict], runs: Path) -> dict:
    """`line`, with the arm's ended `review-calibration` switch read off when the issue's reviews were given none, so the
    issue counts as a control issue, not as a calibrated one."""
    if arm.switch != "review-calibration" or _applied(group, runs):
        return line
    return {**line, "trials": {**(line.get("trials") if isinstance(line.get("trials"), dict) else {}), arm.switch: False}}


def _recorded_arm(group: list[dict]) -> tuple[str, str] | None:
    """The `(switch, arm)` the latest line of an issue that records `trial_arm` holds, or `None` when none does."""
    recording = [line for line in group if "trial_arm" in line]
    if not recording:
        return None
    found = _last_line(recording)["trial_arm"]
    return found["switch"], found["arm"]


def _arm_report(arm: Arm, lines: list[dict], faults: list[tuple[int, datetime]] | None,
                diffs: Path | None, stops: Mapping[str, int], runs: Path) -> dict:
    issues: dict[int, list[dict]] = defaultdict(list)
    for line in lines:
        issues[line["issue"]].append(line)
    held, placed = [], 0
    for group in issues.values():
        recorded = _recorded_arm(group)
        if recorded is not None and recorded[0] == arm.switch:  # placed by the record, never re-placed
            if (recorded[1] == "trial") == arm.on:
                held += group
        elif arm.holds(_read_as_applied(arm, _last_line(group), group, runs)):  # the last run
            held += group
            placed += any(not arm.holds(line) for line in group)
    totals = _issue_totals(held, stops)
    after_merge = None
    if faults is not None:
        after_merge = sum(1 for issue, at in faults
                          if (merged := totals.get(issue, {}).get("merged")) is not None
                          and timedelta(0) <= at - merged <= timedelta(days=FAULT_DAYS))
    loosened = None
    if diffs is not None:
        loosened = sum(1 for issue in totals if _loosened(diffs / f"{issue}.diff"))
    return {"arm": arm.name, "issues": len(totals), "placed": placed,
            "spend_usd": _statistics([each["spend"] for each in totals.values()]),
            "turns": _statistics([each["turns"] for each in totals.values()]),
            "cut_sessions": sum(each["cut"] for each in totals.values()),
            "build_sessions": _per_issue(totals, "builds"),
            "build_spend_usd": _per_issue(totals, "build_spend", 2),
            "build_cuts": _per_issue(totals, "build_cuts"),
            "fix_round_spend_usd": (round(sum(each["fix"] for each in totals.values()) / len(totals), 2)
                                    if totals else None),
            "owner_stops": {**_statistics([each["stops"] for each in totals.values()]),
                            "total": sum(each["stops"] for each in totals.values())},
            "owner_stops_unread": sum(1 for line in held if line["run"] not in stops),
            "held_findings": _held_findings(held, runs), "after_merge_faults": after_merge, "loosened_checks": loosened}


def report(history: Path, arms: list[Arm], faults: Path | None = None, diffs: Path | None = None,
           project: str | None = None, runs: Path | None = None) -> dict:
    lines = read_history(history)
    if project is not None:
        lines = [line for line in lines if line["project"] == project]
    elif len({line["project"] for line in lines}) > 1:
        raise ReportError("the history holds runs of several projects, and the faults and diffs name an issue by its "
                          "number alone: name one with --project")
    for each in lines:  # only a line the report reads: a superseded line or another project's is never refused
        _check_trial_arm(each)
    recorded = None if faults is None else read_faults(faults)
    if diffs is not None and not Path(diffs).is_dir():
        raise ReportError(f"the diffs directory {diffs} is not a directory")
    if runs is not None and not Path(runs).is_dir():
        raise ReportError(f"the runs directory {runs} is not a directory")
    runs = Path(runs or engine_ledger.runs_root())
    try:
        stops = owner_stops.per_run(runs)
    except OSError as error:
        raise ReportError(f"the runs directory is not readable: {error.strerror or error}") from None
    return {"arms": [_arm_report(arm, lines, recorded, None if diffs is None else Path(diffs), stops, runs)
                     for arm in arms], "placement_rule": PLACEMENT_RULE}


def main(argv: list[str] | None = None) -> int:
    """`trial-report [--history <file>] [--runs <runs root>] [--project <slug>] [--faults <file>] [--diffs <dir>] --arm <arm>...`: one
    line of compact sorted-key JSON, `{"arms": [...], "placement_rule": "..."}`, an entry per `--arm`; exit 0, or exit 2 with stdout empty and
    one stderr line for a malformed `--arm` or an unreadable input. It writes nothing."""
    parser = argparse.ArgumentParser(prog="trial-report", description=__doc__)
    parser.add_argument("--history", type=Path, help="the history file (default: the engine's own)")
    parser.add_argument("--runs", type=Path, help="the engine's runs root (default: the engine's own)")
    parser.add_argument("--faults", type=Path, help="JSON lines {issue, kind, at}: reverts and follow-up fixes")
    parser.add_argument("--diffs", type=Path, help="a directory of <issue>.diff files, one per merged change")
    parser.add_argument("--project", help="the project's slug: only its runs (a history of several needs one)")
    parser.add_argument("--arm", action="append", required=True, metavar="NAME=on:SWITCH|off:SWITCH|FROM..TO")
    args = parser.parse_args(argv)
    try:
        arms = [parse_arm(spec) for spec in args.arm]
        document = report(args.history or engine_housekeeping.history_path(), arms, args.faults, args.diffs, args.project,
                          args.runs)
    except ReportError as error:
        sys.stderr.write("trial-report: " + " ".join(str(error).split()) + "\n")
        return 2
    sys.stdout.write(json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
