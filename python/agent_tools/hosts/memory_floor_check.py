"""`memory-floor`: the post-deploy verify check of the eleven-m5 memory floor.

`python3 -m agent_tools.hosts.memory_floor_check week|priority [--record FILE]` reads the floor
daemon's record (default `/var/db/memory-watch/floor.json`) and prints one JSON line. Exit 0 met,
1 not met, 75 not yet, 2 (stderr, nothing on stdout) when an input is not JSON or cannot be read.

`week [--state-dir DIR] [--reports-dir DIR] [--days N] [--now ISO]`: not yet
(`{"verdict": "not_yet", "since"}`) when the record is missing or `now - since` is under `days`
(default 7). Otherwise `panics` are the sorted names matching `panic-full-*.panic` in the reports
directory (default `/Library/Logs/DiagnosticReports`) whose mtime is at or after `since`, and
`jetsam_exits` is the sum of `jetsam_exits` over the lines of `DIR/memory-peaks.jsonl` (default
`~/.omlx/memory`) with `day` on or after `since`'s local date, plus the watcher's
`DIR/memory-watch.json` when its `day` is on or after that date. A reports
directory, peaks file or watcher state file that is missing or cannot be read is exit 2, never an empty
count. Met
(`{"verdict": "met", "since", "panics": [], "jetsam_exits": 0}`) when both are empty, else not met
with the same members.

`week --anchor ISO` (or the environment variable `VERIFY_PENDING_ANCHOR`, which wins when it is set
and not empty) measures the week that starts at the anchor, whose text must carry a UTC offset (`Z`
counts) else it is exit 2, and does not read the record. The window is `[anchor, anchor + days)`: not
yet (`{"verdict": "not_yet", "since", "until"}`, `since` the text as given and `until` the window's
end) while `now` is before its end. Panics count only with an mtime inside the window. Jetsam exits count
for every local day strictly between the anchor's date and the end's date. An exit on the anchor's or the end's
date, or on a later date, counts only when it could have happened inside the window: the sample that learned of
it (`jetsam_exit_ats` of the peaks line or the watcher's state) is at or after the anchor and the sample before it
(`jetsam_exit_earliest_ats`, the earliest the exit could have happened) is before the end, so a watcher gap that
straddles the end never moves an exit out of the week. A day on the anchor's or the end's date whose exits are not
all dated (written by an older watcher) counts whole, which can only fail the week; a later one such counts for
nothing. The watcher must have covered every day from the anchor's date through the end's date, a day being
covered when a peaks line or the watcher's state carries it: else the answer is not yet with the same members
and `unwatched`, the sorted uncovered days, so a stopped watcher never reads as a quiet week. It must also have
sampled at or after the end (`last_sample.line.at` of the watcher's state): else the answer is not yet with
`observed_until`, that time (null when the state names none). A met or not met
anchored answer carries `since`, `until`, `panics` and `jetsam_exits`.

`week --activated SHA [--log FILE] [--repo-root DIR]` starts the week at the activation of the merge SHA
(40 lowercase hex digits, else exit 2): the earliest ok `activation.finished` row of the console event
store (default `<state root>/console/events.sqlite3`) whose commit has SHA as an ancestor in the
repository at `--repo-root` (default `.`); a not-ok row and a row whose commit lacks SHA never anchor.
The start of the week is, in order, the environment variable, `--anchor`, `--activated`, then the
record's `since`; only the last reads the record. With `--activated` and no earlier start, a merge with no
activation yet is not yet (`{"verdict": "not_yet", "since": null}`), else the week counts as for an
anchor, with `since` the activation time's ISO text. A store that cannot be read or a git failure is exit 2.

`priority`: not yet when the record is missing, `omlx_pid` is null or `omlx_priority_reads` is
under 2 (no read yet after the first sample's set). Met when `omlx_kernel_priority` is at least
`declared_priority` and `omlx_priority_resets` is 0, so a value launchd or the kernel puts back
between samples is not met although each set succeeds. Not met otherwise. The line carries
`omlx_kernel_priority`, `declared_priority`, `omlx_priority_resets` and `omlx_priority_error`.

`session-kill [--log FILE]`: reads the floor daemon's log (default `/var/log/memory-floor.log`), not the
record. Met (`{"verdict": "met", "at", "workload", "root_pid", "root"}`) with the last line that is a
`memory_kill reason=run_bound` of a `workload=agent:session:<pid>`, a run-bound kill of an agent tree
outside every root; a floor kill, a rooted or CI workload and a line without `workload` do not count.
Not yet (`{"verdict": "not_yet"}`) when no line matches. A log that cannot be read is exit 2.

`ci-order [--log FILE] [--days N] [--now ISO]`: reads the same log. The interval starts at the first
`floor_start classes=` line (the first start of a daemon that ends trees in class order) and runs `days`
(default 7). Not yet (`{"verdict": "not_yet"}`, with `since` once anchored) with no such line or while
`now` is inside the interval's first `days`. Otherwise the kills counted are the `memory_kill reason=floor`
lines of `class=ci_job` inside `[anchor, anchor + days)`; run-bound lines, classless lines and lines
outside never count. A kill that left a local process (`local_processes` above 0) is a violation. Met
(`{"verdict": "met", "since", "until", "ci_floor_kills", "violations": []}`) with none, else not met with
the violations (`at`, `root_pid`, `local_processes`). A log that cannot be read is exit 2.
"""

import argparse
import fnmatch
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from agent_tools.project_contract import agent_platform
from agent_tools.verification.forge_issue_runtime import activation_anchor
from agent_tools.verification.verify_checks import GitError, ToolError

RECORD = Path("/var/db/memory-watch/floor.json")
REPORTS = Path("/Library/Logs/DiagnosticReports")
STATE_NAME = "memory-watch.json"
PEAKS_NAME = "memory-peaks.jsonl"
ANCHOR_ENV = "VERIFY_PENDING_ANCHOR"
MET = 0
NOT_MET = 1
NOT_YET = 75
UNREADABLE = 2
LOG = Path("/var/log/memory-floor.log")
SESSION_KILL = re.compile(
    r'^(?P<at>\S+) memory_kill reason=run_bound owner=\S+ workload=(?P<workload>agent:session:\d+)'
    r' root_pid=(?P<root_pid>\d+) root=(?P<root>"(?:[^"\\]|\\.)*")'
)
FLOOR_START = re.compile(r"^(?P<at>\S+) floor_start classes=")
CI_FLOOR_KILL = re.compile(
    r'^(?P<at>\S+) memory_kill reason=floor owner=\S+(?: workload=\S+)? root_pid=(?P<root_pid>\d+)'
    r' root="(?:[^"\\]|\\.)*" .* class=(?P<cls>\S+) local_processes=(?P<local>\d+)$'
)


def _read_json(path: Path) -> dict | None:
    """The JSON object at `path`, None when there is no file, ValueError when it is not an object."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{path} is not a JSON object")
    return value


def _moment(text) -> datetime:
    """The moment `text` names; a time with no offset is the host's local time, as the watcher's days are."""
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return moment.astimezone() if moment.tzinfo is None else moment


def _watched(directory: Path) -> tuple[list[tuple[str, int, list | None, list | None]], str | None]:
    """The `(day, jetsam_exits, jetsam_exit_ats, jetsam_exit_earliest_ats)` of every peaks line and then of the
    watcher's state, and the time of the watcher's last sample (None when its state names none). The two lists are
    None for a day that carries none."""
    days = []
    text = (directory / PEAKS_NAME).read_text(encoding="utf-8")
    for piece in text.splitlines():
        if not piece.strip():
            continue
        line = json.loads(piece)
        days.append((line["day"], line["jetsam_exits"], line.get("jetsam_exit_ats"),
                     line.get("jetsam_exit_earliest_ats")))
    state = _read_json(directory / STATE_NAME)
    if state is None:
        raise FileNotFoundError(f"{directory / STATE_NAME} does not exist")
    days.append((state["day"], state["jetsam_exits"], state.get("jetsam_exit_ats"),
                 state.get("jetsam_exit_earliest_ats")))
    last = state.get("last_sample")
    observed = last["line"]["at"] if isinstance(last, dict) and isinstance(last.get("line"), dict) else None
    return days, observed


def _exits_between(days: list[tuple[str, int, list | None, list | None]], first_day: str,
                   last_day: str | None = None) -> int:
    return sum(exits for day, exits, _, _ in days if day >= first_day and (last_day is None or day <= last_day))


def _exits_in_window(days: list[tuple[str, int, list | None, list | None]], start: datetime, end: datetime,
                     first_day: str, last_day: str) -> int:
    """The jetsam exits inside `[start, end)`: every exit of a day strictly between the first and the last day, and
    for the exits of the first day, the last day and every later day (an exit is dated by the sample that learned of
    it, so a watcher that stopped before the end and resumed after it dates an exit of the window to a later day) the
    exits that could have happened inside the window: learned of at or after `start` and not known to be at or after
    `end`, that is, whose earliest time (the sample before it) is before `end`. A day whose exits are not all dated
    (an older watcher wrote it) counts whole on the first and last day, so it can only fail the week, and not at all
    after them."""
    total = 0
    for day, exits, ats, earliest in days:
        if day < first_day:
            continue
        if first_day < day < last_day:
            total += exits
        elif isinstance(ats, list) and isinstance(earliest, list) and len(ats) == len(earliest) == exits:
            total += sum(1 for at, first in zip(ats, earliest) if _moment(at) >= start and _moment(first) < end)
        elif day <= last_day:
            total += exits
    return total


def _jetsam_exits(directory: Path, first_day: str, last_day: str | None = None) -> int:
    return _exits_between(_watched(directory)[0], first_day, last_day)


def _anchor(text: str | None) -> datetime | None:
    """The moment `text` names, None for no text, ValueError when it carries no UTC offset."""
    if not text:
        return None
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"anchor {text!r} has no UTC offset")
    return moment


def _anchored_week(args: argparse.Namespace, text: str, start: datetime, now: datetime) -> tuple[int, dict]:
    end = start + timedelta(days=args.days)
    first_day, last_day = start.astimezone().date().isoformat(), end.astimezone().date().isoformat()
    answer = {"since": text, "until": end.isoformat()}
    if now < end:
        return NOT_YET, {"verdict": "not_yet", **answer}
    watched, observed = _watched(args.state_dir)
    covered = {day for day, _, _, _ in watched}
    window = (date.fromisoformat(first_day) + timedelta(days=offset)
              for offset in range((date.fromisoformat(last_day) - date.fromisoformat(first_day)).days + 1))
    unwatched = sorted(day.isoformat() for day in window if day.isoformat() not in covered)
    if unwatched:
        return NOT_YET, {"verdict": "not_yet", **answer, "unwatched": unwatched}
    if observed is None or _moment(observed) < end:  # a sample on the closing day says nothing of the rest of it
        return NOT_YET, {"verdict": "not_yet", **answer, "observed_until": observed}
    with os.scandir(args.reports_dir) as listing:
        panics = sorted(
            entry.name for entry in listing
            if fnmatch.fnmatchcase(entry.name, "panic-full-*.panic")
            and start.timestamp() <= entry.stat().st_mtime < end.timestamp()
        )
    exits = _exits_in_window(watched, start, end, first_day, last_day)
    met = not panics and exits == 0
    return (MET if met else NOT_MET), {
        "verdict": "met" if met else "not_met", **answer, "panics": panics, "jetsam_exits": exits,
    }


def _activation(args: argparse.Namespace) -> datetime | None:
    """The time of the first activation of the merge `--activated` names, None when it has none yet."""
    if not re.fullmatch(r"[0-9a-f]{40}", args.activated):
        raise ValueError(f"--activated {args.activated!r} is not a 40-digit commit SHA")
    log = args.log or agent_platform.state_root() / "console" / "events.sqlite3"
    return activation_anchor(args.activated, log=log, repo_root=args.repo_root)


def week(args: argparse.Namespace) -> tuple[int, dict]:
    text = os.environ.get(ANCHOR_ENV) or args.anchor
    anchor = _anchor(text)
    if anchor is None and args.activated:
        anchor = _activation(args)
        if anchor is None:
            return NOT_YET, {"verdict": "not_yet", "since": None}
        text = anchor.isoformat()
    if anchor is not None:
        now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
        return _anchored_week(args, text, anchor, now)
    record = _read_json(args.record)
    if record is None:
        return NOT_YET, {"verdict": "not_yet", "since": None}
    since = datetime.fromisoformat(record["since"])
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
    if now - since < timedelta(days=args.days):
        return NOT_YET, {"verdict": "not_yet", "since": record["since"]}
    with os.scandir(args.reports_dir) as listing:
        panics = sorted(
            entry.name for entry in listing
            if fnmatch.fnmatchcase(entry.name, "panic-full-*.panic") and entry.stat().st_mtime >= since.timestamp()
        )
    exits = _jetsam_exits(args.state_dir, since.astimezone().date().isoformat())
    met = not panics and exits == 0
    return (MET if met else NOT_MET), {
        "verdict": "met" if met else "not_met", "since": record["since"], "panics": panics,
        "jetsam_exits": exits,
    }


def priority(args: argparse.Namespace) -> tuple[int, dict]:
    record = _read_json(args.record)
    if record is None or record["omlx_pid"] is None or record["omlx_priority_reads"] < 2:
        return NOT_YET, {"verdict": "not_yet"}
    figures = {key: record[key] for key in (
        "omlx_kernel_priority", "declared_priority", "omlx_priority_resets", "omlx_priority_error")}
    kernel = figures["omlx_kernel_priority"]
    met = kernel is not None and kernel >= figures["declared_priority"] and figures["omlx_priority_resets"] == 0
    return (MET if met else NOT_MET), {"verdict": "met" if met else "not_met", **figures}


def session_kill(args: argparse.Namespace) -> tuple[int, dict]:
    found = None
    for line in args.log.read_text(encoding="utf-8").splitlines():
        match = SESSION_KILL.match(line)
        if match:
            found = match
    if found is None:
        return NOT_YET, {"verdict": "not_yet"}
    return MET, {
        "verdict": "met", "at": found["at"], "workload": found["workload"],
        "root_pid": int(found["root_pid"]), "root": json.loads(found["root"]),
    }


def ci_order(args: argparse.Namespace) -> tuple[int, dict]:
    lines = args.log.read_text(encoding="utf-8").splitlines()
    anchor = next((m for m in map(FLOOR_START.match, lines) if m), None)
    if anchor is None:
        return NOT_YET, {"verdict": "not_yet"}
    start = datetime.fromisoformat(anchor["at"])
    end = start + timedelta(days=args.days)
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
    if now < end:
        return NOT_YET, {"verdict": "not_yet", "since": anchor["at"]}
    kills = []
    for line in lines:
        match = CI_FLOOR_KILL.match(line)
        if match and match["cls"] == "ci_job" and start <= datetime.fromisoformat(match["at"]) < end:
            kills.append(match)
    violations = [
        {"at": m["at"], "root_pid": int(m["root_pid"]), "local_processes": int(m["local"])}
        for m in kills if int(m["local"]) > 0
    ]
    return (NOT_MET if violations else MET), {
        "verdict": "not_met" if violations else "met", "since": anchor["at"], "until": end.isoformat(),
        "ci_floor_kills": len(kills), "violations": violations,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="memory-floor", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="check", required=True)
    for name in ("week", "priority"):
        one = sub.add_parser(name)
        one.add_argument("--record", type=Path, default=RECORD)
    sub.add_parser("session-kill").add_argument("--log", type=Path, default=LOG)
    order = sub.add_parser("ci-order")
    order.add_argument("--log", type=Path, default=LOG)
    order.add_argument("--days", type=int, default=7)
    order.add_argument("--now", default=None)
    weekly = sub.choices["week"]
    weekly.add_argument("--state-dir", type=Path, default=Path.home() / ".omlx/memory")
    weekly.add_argument("--reports-dir", type=Path, default=REPORTS)
    weekly.add_argument("--days", type=int, default=7)
    weekly.add_argument("--now", default=None)
    weekly.add_argument("--anchor", default=None)
    weekly.add_argument("--activated", default=None)
    weekly.add_argument("--log", type=Path, default=None)
    weekly.add_argument("--repo-root", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    try:
        code, answer = {
            "week": week, "priority": priority, "session-kill": session_kill, "ci-order": ci_order,
        }[args.check](args)
    except (OSError, ValueError, KeyError, TypeError, ToolError, GitError) as error:
        print(f"memory-floor: {error}", file=sys.stderr)
        return UNREADABLE
    print(json.dumps(answer))
    return code


if __name__ == "__main__":
    sys.exit(main())
