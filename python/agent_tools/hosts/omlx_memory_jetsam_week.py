"""`omlx-memory-jetsam-week`: the evidence check that the kernel ends oMLX zero times in a week.

`python3 -m agent_tools.hosts.omlx_memory_jetsam_week [--state-dir DIR] --since <ISO date>` reads
each line of the memory watcher's `DIR/memory-peaks.jsonl` (default `~/.omlx/memory`) and prints
one JSON line. It exits 0 met, 1 not met, 75 not yet, 2 (stderr, nothing on stdout) when a line is
not a JSON object with a text `day` and a number `jetsam_exits`.

The week is the 7 distinct dates after `--since`; the `--since` day itself is never judged, a day
later than the 7th is never judged, and a missing peaks file has no full day. A date is full when a
peaks line names it; several lines for one date count once, the most `jetsam_exits` of them. A full
date with `jetsam_exits > 0` is not met and names the earliest such date (`{"verdict": "not_met",
"day", "jetsam_exits"}`), even before all 7 dates are in. Otherwise all 7 dates full is met
(`{"verdict": "met", "full_days": 7}`) and fewer is `{"verdict": "not_yet", "full_days": n}`. The
check posts no command and no owner text.
"""

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

PEAKS_NAME = "memory-peaks.jsonl"
FULL_DAYS = 7
MET = 0
NOT_MET = 1
NOT_YET = 75
UNREADABLE = 2


def decide_week(since: str, lines: list[dict]) -> tuple[int, dict]:
    """The exit code and the JSON answer for the peaks `lines` of the 7 dates after the `since` day."""
    first = date.fromisoformat(since)
    week = {(first + timedelta(days=offset)).isoformat() for offset in range(1, FULL_DAYS + 1)}
    exits: dict[str, int] = {}
    for line in lines:
        if line["day"] in week:
            exits[line["day"]] = max(exits.get(line["day"], 0), line["jetsam_exits"])
    for day in sorted(exits):
        if exits[day] > 0:
            return NOT_MET, {"verdict": "not_met", "day": day, "jetsam_exits": exits[day]}
    if len(exits) == FULL_DAYS:
        return MET, {"verdict": "met", "full_days": FULL_DAYS}
    return NOT_YET, {"verdict": "not_yet", "full_days": len(exits)}


def _read_peaks(directory: Path) -> list[dict]:
    """The peaks lines, none when there is no peaks file."""
    try:
        text = (directory / PEAKS_NAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    lines = [json.loads(piece) for piece in text.splitlines() if piece.strip()]
    for line in lines:
        if not (isinstance(line, dict) and isinstance(line.get("day"), str)
                and isinstance(line.get("jetsam_exits"), int) and not isinstance(line["jetsam_exits"], bool)):
            raise ValueError(f"{directory / PEAKS_NAME} holds a line that is not a day with jetsam_exits")
    return lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="omlx-memory-jetsam-week", description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".omlx/memory")
    parser.add_argument("--since", required=True, help="the ISO date of activation; that day is not judged")
    args = parser.parse_args(argv)
    try:
        since = date.fromisoformat(args.since).isoformat()
        code, answer = decide_week(since, _read_peaks(args.state_dir))
    except (OSError, ValueError) as error:
        print(f"omlx-memory-jetsam-week: {error}", file=sys.stderr)
        return UNREADABLE
    print(json.dumps(answer))
    return code


if __name__ == "__main__":
    sys.exit(main())
