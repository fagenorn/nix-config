"""`mechanical-fix`: the mechanical-fix trial switch (#2486) and the lint that stands in for a fix's own review.

    mechanical-fix lint --worktree-path <p> --integration-branch <b>

With the `mechanical-fix` switch on (`engine_trials.SWITCHES`), a fix of a failed check, of a red required check or of
a merge from main is not reviewed by an agent session: the routes that make those fixes run this lint instead, and
every other review (of a review finding's fix, the independent review) is unchanged. The lint judges the committed
branch against its merge base with the integration branch through `never_rise.judge`, with the skipped-test enforcer
(`skipped_test_lint.ENFORCER`, B23) alone, so a fix that adds a skipped test is seen and one that adds none is not.

Prints one compact JSON line with `verdict`: `held` (exit 0: the skipped-test count did not rise) with `findings` empty, so a
step reads the list on every answer; `rose` (exit 1) with
`findings`, one `{severity: important, file, failing_input: B23, summary}` for each skip the branch added; `error`
(exit 1) when the comparison gave no verdict (a failed git read, a missing `origin/<branch>`) or the enforcer could
not judge, with `detail`. A usage error is `error` too. The lint judges the whole branch against the merge base, not
only the fix, so a skip the branch added before the fix is a rise on the fix's round. It reads only the rises of its own
rule: a bare suppression of another rule, which `never_rise.judge` also reports, is no skipped test.

`switched_on(run_dir)` is the switch as the run's first event, `run_started`, recorded it (`engine_trials.recorded`),
so a run made before the record reads off; the switch is fixed when the run is created and a continue keeps it. No
engine module imports this one, so it is outside the engine package's line cap.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_trials, never_rise, skipped_test_lint

SWITCH = "mechanical-fix"
LINT = "lint"
JUDGE_SECONDS = 120.0
SEVERITY = "important"


def switched_on(run_dir: Path) -> bool:
    """Whether the run recorded the `mechanical-fix` switch on; a run with no record, or no ledger, reads off."""
    try:
        events = engine_ledger.replay(Path(run_dir) / "events.jsonl")
    except engine_ledger.LedgerError:
        return False
    return engine_trials.recorded(events).get(SWITCH, False)


def _finding(violation: never_rise.Violation) -> dict:
    return {"severity": SEVERITY, "file": violation.path, "failing_input": skipped_test_lint.RULE_ID,
            "summary": f"the fix adds a skipped test at {violation.path}:{violation.line}; "
                       "make it run or delete it"}


def lint(worktree_path: str, integration_branch: str) -> dict:
    """`held`, or `rose` with the skips the branch added, or `error`."""
    try:
        verdict = never_rise.judge(Path(worktree_path), integration_branch, [skipped_test_lint.ENFORCER],
                                   JUDGE_SECONDS)
    except never_rise.EnforcerFailed as error:
        return {"verdict": "error", "detail": str(error)}
    if verdict is None:
        return {"verdict": "error", "detail": "the branch could not be compared with its merge base"}
    new = [violation for rise in verdict.rises if rise.rule == skipped_test_lint.RULE_ID for violation in rise.new]
    if not new:
        return {"verdict": "held", "findings": []}
    return {"verdict": "rose", "findings": [_finding(violation) for violation in new]}


def emit(value: Mapping) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        emit({"verdict": "error", "detail": message})
        raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="mechanical-fix")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    command = commands.add_parser(LINT)
    command.add_argument("--worktree-path", required=True)
    command.add_argument("--integration-branch", required=True)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    answer = lint(args.worktree_path, args.integration_branch)
    emit(answer)
    return 0 if answer["verdict"] == "held" else 1


if __name__ == "__main__":
    sys.exit(main())
