"""`suite_refresh`: refresh the suite timings from CI shard reports, and check the refresh (issue 2549).

CI schedules the suite from `suite_timings.json`, a map of member to seconds, and that file went stale because
nothing refreshed it from the shard times. This module is standard library plus `agent_tools.verification.suite_record`
(itself standard library only), because CI runs it with the system `python3`. A member is a test path, or
`<file>::<Class>` for one class of a file the runner schedules by class; its file is the part before `::`.

Commands (each exits 0 on success, 2 on a usage error, with the reason on stderr). `--root DIR` (default: the working
directory) is the checkout that decides whether a member's file still exists.

- `refresh --timings IN --report R... --out OUT` writes every member of the reports at its measured seconds over the
  rows of IN. A `<file>::<Class>` row keeps its own row and sets its file's row to the sum of that file's case rows in
  the reports. Other rows of IN are kept, and a row whose file is gone is dropped. OUT is sorted, one row per line, in
  the form of `suite_record.dump_timings`.
- `overlay --base COMMITTED --over REFRESHED --out OUT` writes the rows of REFRESHED plus every row of COMMITTED for a
  member REFRESHED lacks, minus the rows whose file is gone.
- `schedule --committed C --cache DIR --out OUT` writes the timings a run schedules from, into OUT. With no record in
  DIR (missing or empty) it copies C to `OUT/timings.json`. With a record that `load_record` and `read_timings` accept
  it writes the overlay of DIR's `timings.json` on C to `OUT/timings.json` and copies DIR to `OUT/suite-refresh`. With
  a record they refuse (a `UsageError`, `OSError` or `ValueError`) it prints `suite-refresh: warning: the refresh cache
  DIR cannot be used (<reason>); using the committed timings`, copies C and no record, and exits 0, so this
  run's `drift --main` sees no record and prints `NO_RECORD`. A C that cannot be read is a usage error. CI's `Write the
  schedule` step runs it over the `suite-refresh-<sha>` cache a green main push saved (issue 2574).
- `base --committed C --cache DIR --out FILE` writes the timings the main refresh starts from: DIR's `timings.json`
  when DIR holds a record `load_record` accepts, else C, with the same warning as `schedule` when the record is
  refused. CI's `Refresh the timings and record the run` step runs it, so a corrupt cache heals on the next green main
  push, because `record` then rewrites the whole record (issue 2574).
- `record --base IN --report R... --timings REFRESHED --out DIR` writes the main record of a green main run into DIR:
  `base.json` (the timings the refresh started from), `reports/<n>.json` (the run's joined reports, n from 1) and
  `timings.json` (the refreshed result). CI stores that directory as the cache `suite-refresh-<sha>`.
- `drift --timings T --report R... [--main DIR] [--fail]` prints what the timings miss. A member counts as measured
  when it ran over 30 s, and as recorded when T has its row (a `<file>::<Class>` case also when T has its file's row) at
  no less than half its measured seconds.
  - Main lines, when DIR holds a main record: this checkout's refresh is run in memory over the record's `base.json`
    and `reports/`, and each record-report member over 30 s the result does not record is printed, as is each the
    result records below half its measured seconds. A member whose file the checkout lacks is printed as removed and is
    not a main line, so a change that deletes a slow file stays green.
  - Branch lines: each member of R over 30 s that T does not record is printed as not yet measured on main.
  - `--fail` exits 1 only when a main line was printed. Branch lines alone exit 0. A missing or empty DIR prints that no
    green main run has been refreshed and checks no main members. A malformed record is a usage error.

Why only a main line fails (the owner's answer to the plan-refused stop of issue 2549): a main line means the refresh
this checkout carries lost or shrank a member the last green main run measured, that is, the automatic refresh broke.
A member a pull request adds, or that no green main run has measured yet, is recorded only after it reaches main, so
failing it would make every delivery that adds a slow member wait on its own required check; it is printed only. The
check re-runs this checkout's refresh over the record's inputs, not the record's stored output, so a pull request that
breaks the refresh fails before it lands and one that fixes a broken refresh passes its own check.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agent_tools.verification.suite_record import dump_timings, load_timings

MEASURED_OVER = 30.0
CASE_SEPARATOR = "::"
NO_RECORD = "no green main run has been refreshed; no main members checked"

Refresh = Callable[[Mapping[str, float], Sequence[Mapping[str, float]], Callable[[str], bool]], dict[str, float]]


class UsageError(Exception):
    """A file or argument the command cannot use."""


def file_of(member: str) -> str:
    return member.split(CASE_SEPARATOR, 1)[0]


def file_exists_in(root: Path) -> Callable[[str], bool]:
    """Whether a member's file still exists in the checkout at `root`."""
    def exists(path: str) -> bool:
        return (root / path).exists()
    return exists


def read_json(path: Path, what: str) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"{what} {path}: {error}") from error


def read_timings(path: Path, what: str) -> dict[str, float]:
    try:
        return load_timings(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"{what} {path}: {error}") from error


def read_report(path: Path) -> dict[str, float]:
    """Member to measured seconds of the timing report at `path`."""
    report = read_json(path, "report")
    rows = report.get("timings") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        raise UsageError(f"report {path}: no timings list")
    measured: dict[str, float] = {}
    for row in rows:
        seconds = row.get("seconds") if isinstance(row, dict) else None
        if (not isinstance(row, dict) or not isinstance(row.get("member"), str) or isinstance(seconds, bool)
                or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0):
            raise UsageError(f"report {path}: a timings row is not a member with finite seconds")
        measured[row["member"]] = float(seconds)
    return measured


def refresh(base: Mapping[str, float], reports: Sequence[Mapping[str, float]],
            exists: Callable[[str], bool]) -> dict[str, float]:
    """`base` with every report member at its measured seconds, each file of case rows at their sum, and the rows of
    a file that is gone dropped."""
    rows = dict(base)
    cases: dict[str, float] = {}
    for report in reports:
        for member, seconds in report.items():
            rows[member] = seconds
            if CASE_SEPARATOR in member:
                cases[file_of(member)] = cases.get(file_of(member), 0.0) + seconds
    rows.update(cases)
    return {member: seconds for member, seconds in rows.items() if exists(file_of(member))}


def overlay(base: Mapping[str, float], over: Mapping[str, float], exists: Callable[[str], bool]) -> dict[str, float]:
    rows = {**base, **over}
    return {member: seconds for member, seconds in rows.items() if exists(file_of(member))}


def recorded_seconds(timings: Mapping[str, float], member: str) -> float | None:
    """The seconds `timings` records for `member`: its own row, else for a case its file's row."""
    if member in timings:
        return timings[member]
    return timings.get(file_of(member)) if CASE_SEPARATOR in member else None


def lacking(timings: Mapping[str, float], measured: Mapping[str, float]) -> list[tuple[str, float, float | None]]:
    """Each member measured over `MEASURED_OVER` that `timings` does not record, or records below half its seconds,
    as `(member, measured, recorded)`, sorted by member."""
    found = []
    for member, seconds in sorted(measured.items()):
        if seconds <= MEASURED_OVER:
            continue
        recorded = recorded_seconds(timings, member)
        if recorded is None or recorded < seconds / 2:
            found.append((member, seconds, recorded))
    return found


def describe(member: str, seconds: float, recorded: float | None) -> str:
    if recorded is None:
        return f"{member} measured {seconds:.1f} s, not recorded"
    return f"{member} measured {seconds:.1f} s, recorded {recorded:.1f} s"


def say(text: str) -> None:
    print(f"suite-refresh: {text}")


def load_record(directory: Path) -> tuple[dict[str, float], dict[str, float], list[dict[str, float]]] | None:
    """The base timings, refreshed timings and reports of the main record in `directory`; none when there is no
    record, a UsageError when it is malformed."""
    if not directory.is_dir() or not any(directory.iterdir()):
        return None
    base = read_timings(directory / "base.json", "main record base")
    timings = read_timings(directory / "timings.json", "main record timings")
    paths = sorted((directory / "reports").glob("*.json"))
    if not paths:
        raise UsageError(f"main record {directory}: no reports")
    return base, timings, [read_report(path) for path in paths]


def main_lines(directory: Path, exists: Callable[[str], bool], refresh_with: Refresh) -> list[str] | None:
    """The main lines of the record in `directory`, none when it holds no record. Members whose file is gone are
    printed as removed and are not returned."""
    record = load_record(directory)
    if record is None:
        say(NO_RECORD)
        return None
    base, _, reports = record
    result = refresh_with(base, reports, exists)
    measured = {member: seconds for report in reports for member, seconds in report.items()}
    kept = {member: seconds for member, seconds in measured.items() if exists(file_of(member))}
    for member, seconds in sorted(measured.items()):
        if member not in kept and seconds > MEASURED_OVER:
            say(f"removed: {member} measured {seconds:.1f} s on main; its file is gone from this checkout")
    lines = [f"main: the refresh loses {describe(*entry)}" for entry in lacking(result, kept)]
    for line in lines:
        say(line)
    return lines


def drift(args: argparse.Namespace, refresh_with: Refresh) -> int:
    exists = file_exists_in(Path(args.root))
    timings = read_timings(Path(args.timings), "timings")
    branch = {}
    for path in args.report:
        branch.update(read_report(Path(path)))
    main = [] if args.main is None else main_lines(Path(args.main), exists, refresh_with)
    for entry in lacking(timings, branch):
        say(f"not yet measured on main: {describe(*entry)}")
    return 1 if args.fail and main else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="suite_refresh", description=__doc__.splitlines()[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=".", help="the checkout deciding whether a member's file exists")
    commands = parser.add_subparsers(dest="command", required=True)
    refreshing = commands.add_parser("refresh", parents=[common])
    refreshing.add_argument("--timings", required=True)
    refreshing.add_argument("--report", action="append", required=True)
    refreshing.add_argument("--out", required=True)
    overlaying = commands.add_parser("overlay", parents=[common])
    overlaying.add_argument("--base", required=True)
    overlaying.add_argument("--over", required=True)
    overlaying.add_argument("--out", required=True)
    recording = commands.add_parser("record", parents=[common])
    recording.add_argument("--base", required=True)
    recording.add_argument("--report", action="append", required=True)
    recording.add_argument("--timings", required=True)
    recording.add_argument("--out", required=True)
    scheduling = commands.add_parser("schedule", parents=[common])
    scheduling.add_argument("--committed", required=True)
    scheduling.add_argument("--cache", required=True)
    scheduling.add_argument("--out", required=True)
    basing = commands.add_parser("base", parents=[common])
    basing.add_argument("--committed", required=True)
    basing.add_argument("--cache", required=True)
    basing.add_argument("--out", required=True)
    drifting = commands.add_parser("drift", parents=[common])
    drifting.add_argument("--timings", required=True)
    drifting.add_argument("--report", action="append", required=True)
    drifting.add_argument("--main")
    drifting.add_argument("--fail", action="store_true")
    return parser


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def record(args: argparse.Namespace) -> None:
    read_timings(Path(args.base), "base timings")
    read_timings(Path(args.timings), "refreshed timings")
    for path in args.report:
        read_report(Path(path))
    out = Path(args.out)
    shutil.rmtree(out / "reports", ignore_errors=True)
    write(out / "base.json", Path(args.base).read_text(encoding="utf-8"))
    write(out / "timings.json", Path(args.timings).read_text(encoding="utf-8"))
    for number, path in enumerate(args.report, start=1):
        write(out / "reports" / f"{number}.json", Path(path).read_text(encoding="utf-8"))


def usable_timings(cache: Path) -> dict[str, float] | None:
    """The refreshed timings of the main record in `cache`; none, with a warning when the record is unreadable, when
    there is none. `schedule` and `base` share this decision."""
    try:
        record = load_record(cache)
    except (UsageError, OSError, ValueError) as error:
        say(f"warning: the refresh cache {cache} cannot be used ({error}); using the committed timings")
        return None
    return None if record is None else record[1]


def base(args: argparse.Namespace) -> None:
    committed = Path(args.committed)
    read_timings(committed, "committed timings")
    over = usable_timings(Path(args.cache))
    write(Path(args.out), committed.read_text(encoding="utf-8") if over is None else dump_timings(over))


def schedule(args: argparse.Namespace, exists: Callable[[str], bool]) -> None:
    committed = Path(args.committed)
    rows = read_timings(committed, "committed timings")
    cache, out = Path(args.cache), Path(args.out)
    over = usable_timings(cache)
    if over is None:
        write(out / "timings.json", committed.read_text(encoding="utf-8"))
        return
    write(out / "timings.json", dump_timings(overlay(rows, over, exists)))
    shutil.copytree(cache, out / "suite-refresh", dirs_exist_ok=True)


def main(argv: Sequence[str] | None = None, *, refresh: Refresh = refresh) -> int:
    """Run one command; `refresh` is the refresh `drift` re-runs over the record."""
    args = build_parser().parse_args(argv)
    exists = file_exists_in(Path(args.root))
    try:
        if args.command == "refresh":
            reports = [read_report(Path(path)) for path in args.report]
            write(Path(args.out), dump_timings(
                refresh(read_timings(Path(args.timings), "timings"), reports, exists)))
        elif args.command == "overlay":
            write(Path(args.out), dump_timings(overlay(
                read_timings(Path(args.base), "committed timings"),
                read_timings(Path(args.over), "refreshed timings"), exists)))
        elif args.command == "record":
            record(args)
        elif args.command == "base":
            base(args)
        elif args.command == "schedule":
            schedule(args, exists)
        else:
            return drift(args, refresh)
    except UsageError as error:
        print(f"suite-refresh: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
