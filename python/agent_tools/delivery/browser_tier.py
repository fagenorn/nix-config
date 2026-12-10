"""The console browser tier: each console browser test file in its own process, with a Chromium required (#2586).

    python -m agent_tools.delivery.browser_tier run [--root DIR] [--report FILE]

`files(root)` is the `tests/test_console_*.py` files under `root` that call `chromium_or_skip`.
`run` executes each in its own `python -m unittest -v <file>` process from `root`, with
`CONSOLE_REQUIRE_CHROMIUM=1`, so a missing playwright or Chromium fails the file instead of skipping it.

A failed file whose output shows a playwright launch error (`BrowserType.launch`) or a timeout
(`TimeoutError`) runs once more, and the runner prints `browser-tier: retry <file>: <reason>`. No other
failure is ever retried, and no file runs a third time. `--report` writes JSON:

    {"retries": 1, "files": [{"file", "passed", "seconds", "retried", "retry_reason"}]}

`passed` is the file's final result. The exit status is 1 when a file still fails, else 0.
"""

import argparse
import ast
import json
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

HELPER = "chromium_or_skip"
RETRY_REASONS = ("BrowserType.launch", "TimeoutError")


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


def run(root: Path, report: Path | None = None) -> int:
    rows = []
    for file in files(root):
        started = time.monotonic()
        passed, output = execute(root, file)
        reason = None if passed else retry_reason(output)
        if reason:
            print(f"browser-tier: retry {file}: {reason}", flush=True)
            passed, output = execute(root, file)
        seconds = round(time.monotonic() - started, 2)
        if not passed:
            print(output, end="")
        print(f"browser-tier: {'passed' if passed else 'failed'} {file} {seconds}s", flush=True)
        rows.append({"file": file, "passed": passed, "seconds": seconds,
                     "retried": reason is not None, "retry_reason": reason})
    if report is not None:
        report.write_text(json.dumps({"retries": sum(row["retried"] for row in rows), "files": rows},
                                     indent=2) + "\n", encoding="utf-8")
    return 0 if all(row["passed"] for row in rows) else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="browser-tier", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run", help="run the console browser test files")
    runner.add_argument("--root", type=Path, default=Path.cwd())
    runner.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    return run(args.root, args.report)


if __name__ == "__main__":
    sys.exit(main())
