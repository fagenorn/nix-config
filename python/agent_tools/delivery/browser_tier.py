"""The console browser tier: each console browser test file in its own process, with a Chromium required (#2586).

    python -m agent_tools.delivery.browser_tier run [--root DIR] [--report FILE] [--files FILE ...]
    python -m agent_tools.delivery.browser_tier history --report FILE --history FILE
    python -m agent_tools.delivery.browser_tier flaky --repo <owner>/<name> --history FILE

`files(root)` is the `tests/test_console_*.py` files under `root` that call `chromium_or_skip`.
`run` executes each (with `--files`, only the named ones, in the given order) in its own `python -m unittest -v <file>` process from `root`, with
`CONSOLE_REQUIRE_CHROMIUM=1`, so a missing playwright or Chromium fails the file instead of skipping it.

A `--files` name that is not one of those files is refused before anything runs: `browser-tier: not a console
browser test file: <file>` on stderr, exit 2. Repeating `--files` adds to the list, and a file named twice (an
equivalent relative path included) runs once. A `--report` ending in `.py` is refused the same way, so a test
file named where the report goes is never overwritten; `just console-browser-tests '' <file> ...` leaves the
report out with an empty first argument.

A failed file whose output shows a playwright launch error (`BrowserType.launch`) or a timeout
(`TimeoutError`) runs once more, and the runner prints `browser-tier: retry <file>: <reason>`. No other
failure is ever retried, and no file runs a third time. A file that fails its retry too prints
`browser-tier: failing <file>: failed on both tries`. `--report` writes JSON:

    {"retries": 1, "files": [{"file", "passed", "seconds", "retried", "retry_reason", "flaky"}]}

`passed` is the file's final result. `flaky` is true only for a file that failed, was retried and then passed on
its retry; a file that fails both tries is failing, not flaky. The exit status is 1 when a file still fails, else 0.

`history` appends the flaky files of a report to the retry history, a JSON file
`{"runs": [[file, ...], ...]}` with one list per main push, and keeps the last `HISTORY_RUNS` runs. A history
file that does not exist is empty (an evicted cache restarts the count). CI keeps it in the Actions cache.

`flaky` reads that history. A file flaky (failed, then passed on its retry) in each of `HISTORY_RUNS` runs in a row that no open issue names
gets one issue, filed through `cleanup_issue.GitHubTracker` as `job_time` files its own. An open issue names a
file when its body holds the line `MARKER_FORMAT` for it, written by a trusted author. Stdout is one JSON line,
`{"files": [{"file", "action": "filed" | "open", "issue"}]}`. A filer that would not be trusted, a `ForgeError`
or an unreadable history exits 2 with `browser-tier: <reason>` on stderr. The token needs `issues: write`.
"""

import argparse
import ast
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Protocol

from agent_tools.delivery import cleanup_issue
from agent_tools.delivery.cleanup_issue import Issue, Refusal
from agent_tools.system import forge_api

HELPER = "chromium_or_skip"
RETRY_REASONS = ("BrowserType.launch", "TimeoutError")
HISTORY_RUNS = 3
MARKER_FORMAT = "<!-- agent:browser-flaky v1 file={file} -->"


def calls_helper(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            func = node.func
            if (func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)) == HELPER:
                return True
    return False


def files(root: Path) -> list[str]:
    """The console test files under `root` that call `chromium_or_skip`, as paths relative to it."""
    return [str(path.relative_to(root)) for path in sorted((root / "tests").glob("test_console_*.py"))
            if calls_helper(path)]


def retry_reason(output: str) -> str | None:
    return next((reason for reason in RETRY_REASONS if reason in output), None)


def execute(root: Path, file: str) -> tuple[bool, str]:
    run = subprocess.run([sys.executable, "-m", "unittest", "-v", file], cwd=root, text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env={**os.environ, "CONSOLE_REQUIRE_CHROMIUM": "1"}, check=False)
    return run.returncode == 0, run.stdout


def chosen(root: Path, named: Sequence[str] | None) -> list[str]:
    """Every console browser file under `root`, or the `named` ones in order, each once; a name that is not one is refused."""
    found = files(root)
    if named is None:
        return found
    picked = {os.path.relpath(root / name, root): name for name in named}
    for path, name in picked.items():
        if path not in found:
            raise Refusal(f"not a console browser test file: {name}")
    return list(picked)


def run(root: Path, report: Path | None = None, named: Sequence[str] | None = None) -> int:
    if report is not None and report.suffix == ".py":
        raise Refusal(f"--report is a Python source, not a report destination: {report}")
    rows = []
    for file in chosen(root, named):
        started = time.monotonic()
        passed, output = execute(root, file)
        reason = None if passed else retry_reason(output)
        if reason:
            print(f"browser-tier: retry {file}: {reason}", flush=True)
            passed, output = execute(root, file)
        seconds = round(time.monotonic() - started, 2)
        if not passed:
            print(output, end="")
            if reason:
                print(f"browser-tier: failing {file}: failed on both tries", flush=True)
        print(f"browser-tier: {'passed' if passed else 'failed'} {file} {seconds}s", flush=True)
        rows.append({"file": file, "passed": passed, "seconds": seconds,
                     "retried": reason is not None, "retry_reason": reason,
                     "flaky": reason is not None and passed})
    if report is not None:
        report.write_text(json.dumps({"retries": sum(row["retried"] for row in rows), "files": rows},
                                     indent=2) + "\n", encoding="utf-8")
    return 0 if all(row["passed"] for row in rows) else 1


def read_history(path: Path) -> list[list[str]]:
    """The runs a history file keeps, each the flaky files of that run; none when the file is absent."""
    if not path.exists():
        return []
    try:
        runs = json.loads(path.read_text(encoding="utf-8"))["runs"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refusal(f"unreadable retry history: {path}") from None
    if not (isinstance(runs, list) and all(
            isinstance(run, list) and all(isinstance(file, str) for file in run) for run in runs)):
        raise Refusal(f"unreadable retry history: {path}")
    return runs


def record_history(report: Path, history: Path) -> list[list[str]]:
    """Append the flaky files of `report` (retried, then passed) to `history`, keeping its last `HISTORY_RUNS` runs."""
    try:
        rows = json.loads(report.read_text(encoding="utf-8"))["files"]
        flaky = [row["file"] for row in rows if row["flaky"]]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refusal(f"unreadable tier report: {report}") from None
    runs = (read_history(history) + [flaky])[-HISTORY_RUNS:]
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text(json.dumps({"runs": runs}, indent=2) + "\n", encoding="utf-8")
    return runs


class Tracker(Protocol):
    def open_issues(self) -> list[Issue]: ...

    def trusted_writer(self) -> bool: ...

    def create(self, title: str, body: str) -> int: ...


def repeated(runs: Sequence[Sequence[str]]) -> list[str]:
    """The files every one of the last `HISTORY_RUNS` runs recorded as flaky, in the order the newest run lists them."""
    if len(runs) < HISTORY_RUNS:
        return []
    last = runs[-HISTORY_RUNS:]
    return [file for file in dict.fromkeys(last[-1]) if all(file in run for run in last)]


def open_flaky(issues: Iterable[Issue], file: str) -> int | None:
    marker = MARKER_FORMAT.format(file=file)
    return min((issue.number for issue in issues
                if any(line.rstrip(" \r\t") == marker for line in issue.body.splitlines())), default=None)


def draft(file: str) -> tuple[str, str]:
    title = f"Flaky console browser test: {file} failed, then passed on its retry, on the last {HISTORY_RUNS} main runs"
    body = (
        f"{MARKER_FORMAT.format(file=file)}\n"
        f"The console browser tier saw {file} fail with a playwright launch or timeout error and then pass on its "
        f"retry on each of the last {HISTORY_RUNS} push runs of Console Browser Tests on main.\n"
        "\n## What to change\n\n"
        f"Find why {file} times out or fails to launch and fix it, so it passes on its first run. "
        "A retry hides the fault; this issue is the signal.\n"
        "\n## Acceptance criteria\n\n"
        f"- [ ] [evidence] {file} passes without its retry — measured: the tier report of a push run of "
        "Console Browser Tests on main lists it with retried false\n")
    return title, body


def file_flaky(tracker: Tracker, runs: Sequence[Sequence[str]]) -> list[dict]:
    """File one issue for each file flaky in the last runs that no open flaky issue names."""
    found = repeated(runs)
    if not found:
        return []
    issues = tracker.open_issues()
    out = []
    for file in found:
        number = open_flaky(issues, file)
        if number is not None:
            out.append({"file": file, "action": "open", "issue": number})
            continue
        if not tracker.trusted_writer():
            raise Refusal("the filer is not a trusted author: its issue would be invisible to the next run")
        out.append({"file": file, "action": "filed", "issue": tracker.create(*draft(file))})
    return out


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="browser-tier", description=__doc__.splitlines()[0])
    commands = top.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run", help="run the console browser test files")
    runner.add_argument("--root", type=Path, default=Path.cwd())
    runner.add_argument("--report", type=Path)
    runner.add_argument("--files", nargs="+", metavar="FILE", action="extend",
                        help="run only these browser files, in this order, each once; repeating the flag adds to the list")
    kept = commands.add_parser("history", help="append this run's flaky files to the retry history")
    kept.add_argument("--report", type=Path, required=True)
    kept.add_argument("--history", type=Path, required=True)
    filer = commands.add_parser("flaky", help="file an issue for each file flaky on every kept run")
    filer.add_argument("--repo", required=True)
    filer.add_argument("--history", type=Path, required=True)
    return top


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "run":
        return run(args.root, args.report, args.files)
    if args.command == "history":
        record_history(args.report, args.history)
        return 0
    if not cleanup_issue.SLUG.fullmatch(args.repo):
        raise Refusal(f"--repo is not <owner>/<name>: {args.repo}")
    runs = read_history(args.history)
    print(json.dumps({"files": file_flaky(cleanup_issue.GitHubTracker(args.repo), runs)}))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return dispatch(args)
    except (Refusal, forge_api.ForgeError) as error:
        print(f"browser-tier: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
