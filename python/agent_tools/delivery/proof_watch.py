"""Read the daily proof run's attempt record by local day, name what needs an owner, judge a week.

    python3 -m agent_tools.delivery.proof_watch week --fixture <o/n>

The reading. A line counts only when it is format 1, `mode` `daily`, `project` the fixture, `event`
`started` or `unmoved`, with an `at` that `canonical.parse_rfc3339_utc` accepts; its day is the local
date of `at` (`tz`, else the host's zone). An `ended` line belongs to the attempt it names, matched by
its string `attempt` id only, never by date; an end whose `attempt` is not a string is ignored and the
first end of an attempt wins.

`days` reads the local dates from `max(today - lookback, since)` through today, ascending, and `[]`
when `since` is after today. The window is not clamped to the first line of the record: an empty
record still reads every day, and a gap at the window's start has its card. A day is, by precedence,
`green` (an attempt ended with an int `code` 0 and `end` `done`), `red` (an attempt ended otherwise,
an interrupted close included), `running` (an attempt with no end), `unmoved`, `missing` (no counted
line and now at or after the day's deadline) or `pending`. The deadline is the scheduled time
(`SCHEDULED`, the launchd start of the proof run) plus `START_GRACE`. A day is `late` when now is at or
after its deadline and no counted line of the day is at or before it; `reds` are the day's attempts
that ended other than green, in record order, whatever the state.

`cards` makes, for each day in order, one card when the day is `late` (key `missing/<day>`), then one
per red attempt (key `red/<day>/<attempt>`), and nothing else.

`week` reads the `WEEK_DAYS` local days before today (no `since`): a day is met when it holds an
`unmoved` line or a started attempt whose own ended line has an `end` other than `interrupted`,
whatever else it holds; the week is met when every day is. `main` prints one compact sorted-key line
`{"days": [{"day", "met", "state"}...], "state": "met" | "not_met"}` and exits 0 met, 1 not met; a
usage error is exit 2 with stdout empty and one stderr line `proof-watch: <reason>`.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import NamedTuple

from agent_tools import canonical
from agent_tools.delivery import cleanup_issue, proof_run
from agent_tools.delivery.cleanup_issue import Refusal

COMMAND = "proof-watch"
SCHEDULED = time(6, 0)
START_GRACE = timedelta(hours=3)
LOOKBACK_DAYS = 7
WEEK_DAYS = 7
GREEN, RED, RUNNING, UNMOVED, MISSING, PENDING = (
    "green", "red", "running", "unmoved", "missing", "pending")
DEADLINE_TEXT = (datetime.combine(date.min, SCHEDULED) + START_GRACE).strftime("%H:%M")
MISSING_TITLE = "The daily proof run did not start on {day}"
MISSING_QUESTION = ("The daily proof run of {fixture} on {day} did not start by {deadline} "
                    "local time.")
MISSING_OPTIONS = ("I will find out why it did not start.", "Leave it: the next daily run goes on.")
RED_TITLE = "The daily proof run of {day} ended {end}"
RED_QUESTION = "The daily proof run {name} of {fixture} on {day} ended {end} (code {code})."
RED_OPTIONS = ("I will look at the run.", "Leave it: the next daily run tries again.")


class Red(NamedTuple):
    attempt: str
    run: str | None
    end: str | None
    code: int | None


class Day(NamedTuple):
    day: date
    state: str
    late: bool
    reds: tuple[Red, ...]


class Card(NamedTuple):
    key: str
    title: str
    question: str
    options: tuple[str, ...]


class _Entry(NamedTuple):
    at: datetime
    event: str
    attempt: object
    ended: Mapping | None


def deadline(day: date, tz: tzinfo | None = None) -> datetime:
    """The moment after which `day`'s daily run counts as not started."""
    if tz is not None:
        return datetime.combine(day, SCHEDULED, tzinfo=tz) + START_GRACE
    return datetime.combine(day, SCHEDULED).astimezone() + START_GRACE


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _format_one(line: Mapping) -> bool:
    return _is_int(line.get("format")) and line["format"] == proof_run.FORMAT


def _group(lines: Sequence[Mapping], fixture: str, tz: tzinfo | None) -> dict[date, list[_Entry]]:
    """The counted lines by local day, in record order, each started attempt paired with its own end."""
    ends: dict[str, Mapping] = {}
    for line in lines:
        attempt = line.get("attempt")
        if _format_one(line) and line.get("event") == "ended" and isinstance(attempt, str):
            ends.setdefault(attempt, line)
    grouped: dict[date, list[_Entry]] = {}
    for line in lines:
        if (not _format_one(line) or line.get("mode") != "daily" or line.get("project") != fixture
                or line.get("event") not in ("started", proof_run.UNMOVED)):
            continue
        try:
            at = canonical.parse_rfc3339_utc(line.get("at"))
        except ValueError:
            continue
        attempt = line.get("attempt")
        ended = ends.get(attempt) if line["event"] == "started" and isinstance(attempt, str) else None
        grouped.setdefault(at.astimezone(tz).date(), []).append(
            _Entry(at, line["event"], attempt, ended))
    return grouped


def _green(ended: Mapping) -> bool:
    return _is_int(ended.get("code")) and ended["code"] == 0 and ended.get("end") == "done"


def _red(attempt: str, ended: Mapping) -> Red:
    run, end, code = ended.get("run"), ended.get("end"), ended.get("code")
    return Red(attempt, run if isinstance(run, str) and run else None,
               end if isinstance(end, str) and end else None, code if _is_int(code) else None)


def _read(day: date, entries: Sequence[_Entry], now: datetime, tz: tzinfo | None) -> Day:
    cutoff = deadline(day, tz)
    late = now >= cutoff and not any(entry.at <= cutoff for entry in entries)
    reds: list[Red] = []
    green = running = unmoved = False
    for entry in entries:
        if entry.event == proof_run.UNMOVED:
            unmoved = True
        elif entry.ended is None:
            running = True
        elif _green(entry.ended):
            green = True
        else:
            reds.append(_red(entry.attempt, entry.ended))
    if green:
        state = GREEN
    elif reds:
        state = RED
    elif running:
        state = RUNNING
    elif unmoved:
        state = UNMOVED
    elif not entries and now >= cutoff:
        state = MISSING
    else:
        state = PENDING
    return Day(day, state, late, tuple(reds))


def _window(grouped: Mapping[date, Sequence[_Entry]], first: date, last: date, now: datetime,
            tz: tzinfo | None) -> list[tuple[Day, Sequence[_Entry]]]:
    return [(_read(day, grouped.get(day, ()), now, tz), grouped.get(day, ()))
            for day in (first + timedelta(days=n) for n in range((last - first).days + 1))]


def days(lines: Sequence[Mapping], *, fixture: str, now: datetime, since: date,
         tz: tzinfo | None = None, lookback: int = LOOKBACK_DAYS) -> list[Day]:
    """The local days from `max(today - lookback, since)` through today, each read."""
    today = now.astimezone(tz).date()
    first = max(today - timedelta(days=lookback), since)
    return [found for found, _ in _window(_group(lines, fixture, tz), first, today, now, tz)]


def cards(found: Sequence[Day], *, fixture: str) -> list[Card]:
    """One card for each late day, then one for each red attempt of it, in day order."""
    made = []
    for day in found:
        text = day.day.isoformat()
        if day.late:
            made.append(Card(f"missing/{text}", MISSING_TITLE.format(day=text),
                             MISSING_QUESTION.format(fixture=fixture, day=text,
                                                     deadline=DEADLINE_TEXT), MISSING_OPTIONS))
        for red in day.reds:
            end = red.end or "without a result"
            name = red.run or f"attempt {red.attempt[:12]}"
            code = "none" if red.code is None else red.code
            made.append(Card(f"red/{text}/{red.attempt}", RED_TITLE.format(day=text, end=end),
                             RED_QUESTION.format(name=name, fixture=fixture, day=text, end=end,
                                                 code=code), RED_OPTIONS))
    return made


def _met(entries: Sequence[_Entry]) -> bool:
    return any(entry.event == proof_run.UNMOVED
               or (entry.ended is not None and entry.ended.get("end") != proof_run.INTERRUPTED)
               for entry in entries)


def week(lines: Sequence[Mapping], *, fixture: str, now: datetime,
         tz: tzinfo | None = None) -> tuple[int, dict]:
    """Exit code and report of the `WEEK_DAYS` local days before today."""
    today = now.astimezone(tz).date()
    reading = _window(_group(lines, fixture, tz), today - timedelta(days=WEEK_DAYS),
                      today - timedelta(days=1), now, tz)
    entries = [{"day": found.day.isoformat(), "met": _met(held), "state": found.state}
               for found, held in reading]
    met = all(entry["met"] for entry in entries)
    return (0 if met else 1), {"days": entries, "state": "met" if met else "not_met"}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise Refusal(message)


def parser() -> argparse.ArgumentParser:
    built = _Parser(prog=COMMAND, description="Read the daily proof run's attempt record.")
    built.add_argument("mode", choices=("week",))
    built.add_argument("--fixture")
    return built


def main(argv: list[str] | None = None) -> int:
    try:
        args = parser().parse_args(argv)
        if args.fixture is None:
            raise Refusal("the following arguments are required: --fixture")
        if not cleanup_issue.SLUG.fullmatch(args.fixture):
            raise Refusal(f"not <owner>/<name>: {args.fixture}")
    except Refusal as error:
        print(f"{COMMAND}: {' '.join(str(error).split())}", file=sys.stderr)
        return proof_run.EXIT_USAGE
    code, report = week(proof_run.records(proof_run.attempts_path()), fixture=args.fixture,
                        now=datetime.now(timezone.utc))
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return code


if __name__ == "__main__":
    sys.exit(main())
