"""The `test-touched` slot hold of the changes to the justfile or the command table (issue 2612, measure of issue 1930).

Run: python3 -m agent_tools.delivery.touched_hold --repository OWNER/REPO --since STAMP --median-below SECONDS
     --min-runs N [--history FILE] [--root DIR] [--base REF]

The runs are the readable verify-slot history records of the repository whose `command` is `just test-touched`,
that held a slot, started at or after `--since` (RFC 3339 UTC) and not after now, and whose `head` changes
`justfile` or `lib/agent-tools.nix` against the point its branch left `--base` (default `origin/main`) in the git
repository at `--root` (default the working directory). A run with no head, or whose head or merge base the
repository cannot resolve, does not count; a head already merged into `--base` is judged from where its merge
commit left the first-parent line. One JSON line is printed: the verdict, the count of those runs and the median
of their `held_seconds`. The verdict is `not_yet` while fewer than `--min-runs` runs exist, else `met` when the
median is strictly below `--median-below` and `not_met` otherwise. Exit 0 met, 1 not met, 75 not yet, 2 when the
history cannot be read, git cannot run in `--root`, `--root` is no repository, `--base` is no commit or an argument
is not valid.
"""

import argparse
import json
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from agent_tools import canonical
from agent_tools.delivery import verify_history, verify_slot

COMMAND = "just test-touched"
FILES = ("justfile", "lib/agent-tools.nix")
MET, NOT_MET, NOT_YET, UNREADABLE = 0, 1, 75, 2


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return value


def _stamp(text: str) -> datetime:
    try:
        return canonical.parse_rfc3339_utc(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _git(root: Path, *argv: str) -> str | None:
    """The stripped stdout of git in `root`; None when git exits non-zero, OSError when git cannot run there."""
    done = subprocess.run(["git", *argv], cwd=root, capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def _fork_point(root: Path, base: str, head: str) -> str | None:
    """Where `head`'s branch left `base`: their merge base, or, once `base` holds `head`, where the merge that
    brought it in left the first-parent line (the head's own parent for a fast-forward)."""
    merge_base = _git(root, "merge-base", base, head)
    if merge_base != head:
        return merge_base or None
    landing = (_git(root, "rev-list", "--first-parent", "--ancestry-path", "--reverse", f"{head}..{base}") or "").split()
    left = _git(root, "merge-base", f"{landing[0]}^1", head) if landing else None
    return left if left and left != head else _git(root, "rev-parse", f"{head}^")


def changes_files(root: Path, base: str, head: str) -> bool:
    """Whether `head`'s branch changes one of `FILES`, from where it left `base` (merged or not); False when
    `head` or that point cannot be resolved."""
    fork = _fork_point(root, base, head)
    return bool(fork and _git(root, "diff", "--name-only", fork, head, "--", *FILES))


def selected_holds(records: list[dict], repository: str, since: datetime, now: datetime, root: Path,
                   base: str) -> list[float]:
    """The `held_seconds` of the counted runs."""
    holds, verdicts = [], {}
    for record in records:
        head = record.get("head")
        if (record["repository"] != repository or record["command"] != COMMAND or record["held_seconds"] is None
                or head is None or not since <= canonical.parse_rfc3339_utc(record["started"]) <= now):
            continue
        if head not in verdicts:
            verdicts[head] = changes_files(root, base, head)
        if verdicts[head]:
            holds.append(record["held_seconds"])
    return holds


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="test-touched-hold", description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--since", type=_stamp, required=True)
    parser.add_argument("--median-below", type=_positive, required=True)
    parser.add_argument("--min-runs", type=_positive, required=True)
    parser.add_argument("--history", type=Path, default=None)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args(argv)
    try:
        if _git(args.root, "rev-parse", "--verify", f"{args.base}^{{commit}}") is None:
            raise OSError(f"{args.base} is not a commit of the git repository at {args.root}")
        path = args.history or verify_history.history_path(verify_slot.slot_dir())
        records, _ = verify_history.read(path)
    except OSError as error:
        print(f"test-touched-hold: {error}", file=sys.stderr)
        return UNREADABLE
    holds = selected_holds(records, args.repository.lower(), args.since, datetime.now(timezone.utc), args.root,
                           args.base)
    median = statistics.median(holds) if holds else None
    if len(holds) < args.min_runs:
        verdict, code = "not_yet", NOT_YET
    elif median < args.median_below:
        verdict, code = "met", MET
    else:
        verdict, code = "not_met", NOT_MET
    print(json.dumps({"verdict": verdict, "repository": args.repository.lower(), "since": args.since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "runs": len(holds), "median_held_seconds": median, "median_below": args.median_below,
                      "min_runs": args.min_runs}))
    return code


if __name__ == "__main__":
    sys.exit(main())
