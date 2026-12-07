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
`red` when an attempt was closed as interrupted (a successful retry of the day does not turn it green,
though it still meets the week), else `green` (an attempt ended with an int `code` 0 and `end` `done`),
`red` (an attempt ended otherwise), `running` (an attempt with no end), `unmoved`, `missing` (no counted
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
usage error, or a record that cannot be read, is exit 2 with stdout empty and one stderr line
`proof-watch: <reason>`.

The watch. `Watcher` is the console's pass over the record, run every `WATCH_SECONDS` by `start` (a daemon
thread, `WATCH_THREAD`, shaped as the lock bump's loop: a pass that raises prints
`console: proof_watch_loop_failed <Type>: <error>` and the loop goes on). A pass takes two locks in
order. First `proof_run.upkeep_lock`: when no run holds the run lock it closes every unended attempt as
`interrupted` (`console: proof_watch closed <attempt>`) and nothing else runs inside it, so the forge is
never called while the gate is held and a 06:00 run waits on the gate only for local appends. Then a
non-blocking flock on `<seen>.lock` for the rest of the pass (busy: the pass raises nothing), so two
consoles never post one card twice.

The seen record `proof-watch.json` under the engine root is `{"format": 1, "since": "YYYY-MM-DD",
"raised": [<key>...], "pending": {<key>: <issue>}}`; a missing or damaged file reads as empty, but a
file that cannot be read (an `OSError` other than missing) fails the pass with the file untouched. `since`
is set once, to `first_watched_day` of the first pass (the first day whose deadline, `deadline`, that pass
has not reached), so a gap in the record from before the watch raises nothing. `raised` keys whose day is
before `today - LOOKBACK_DAYS` are pruned; a `pending` key is kept past that while its card is still
found, the day reading reaching back to the oldest pending day, so a card whose post kept failing is
retried until it is raised; a pending key whose card is no longer found is pruned once outside the
window. Any change (that pruning included) is written at once, with a
temporary file and `os.replace`, before any card, so a quiet pass still drops expired keys. `raised`
holds a key whose card is on the forge for good; `pending` holds the issue filed for a key whose prompt
is not yet confirmed posted.

The card route. Each card has its own marked issue (`CardForge`, through `agent_tools.delivery.decision_card`:
`MARKER` as a whole line of the body, then a `decision` prompt the inbox already renders). One issue per
card, never one issue for all of them: `forge-claim` supersedes a different unanswered question on the
same issue. Nothing acts on the answer. A key not in `pending` gets its issue, which is written to
`pending` before anything else; then, for every unraised key, `state` looks the card's own prompt up
(question and options digest). Any state but `absent` (answered, ended, closed, waiting) moves the key to
`raised` without a post (`console: proof_watch kept <key> (<state>)`, after `label` for `unlabelled`), so
the owner's answer is kept and a retry never opens a second round: the .NET post re-adopts only an
unanswered prompt, and a post after an answer writes a new one. Only `absent` posts
(`console: proof_watch raised <key>`; a post that fails keeps the key pending,
`console: proof_watch_failed <key>`). A forge, refusal, OS or value error from `issue`, `state` or
`label` prints `console: proof_watch_failed <key> (<error>)` and the pass goes on.

The shutdown bound. Each card's lookups run under `CARD_SECONDS`, and `post` ends and reaps its child once
the pass's `cancel` event is set, so a pass ends promptly inside the console's join.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import threading
import time as clock
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import NamedTuple, TextIO

from agent_tools import canonical
from agent_tools.delivery import cleanup_issue, decision_card, engine_housekeeping, proof_run
from agent_tools.delivery.cleanup_issue import Refusal
from agent_tools.system import forge_api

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
PROG = "proof-watch"
HOLDER = "console/proof-watch"
MARKER = "<!-- agent:proof-run-card v1 key={key} -->"
BODY = ("{marker}\nThe console's proof watch raised this card from the daily proof run record "
        "(~/.agents/state/engine/proof-runs.jsonl). Nothing acts on the answer: answering it or closing "
        "this issue clears the card, and the same day or run never raises another.\n")
CARD_SECONDS = 20.0
WATCH_SECONDS = 600.0
WATCH_THREAD = "console-proof-watch"
SEEN_FORMAT = 1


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


def _group(lines: Sequence[Mapping], fixture: str, tz: tzinfo | None) -> dict[date, list[_Entry]]:
    """The counted lines by local day, in record order, each started attempt paired with its own end."""
    ends: dict[str, Mapping] = {}
    for line in lines:
        attempt = line.get("attempt")
        if proof_run.format_one(line) and line.get("event") == "ended" and isinstance(attempt, str):
            ends.setdefault(attempt, line)
    grouped: dict[date, list[_Entry]] = {}
    for line in lines:
        if (not proof_run.format_one(line) or line.get("mode") != "daily" or line.get("project") != fixture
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
    green = running = unmoved = cut = False
    for entry in entries:
        if entry.event == proof_run.UNMOVED:
            unmoved = True
        elif entry.ended is None:
            running = True
        elif _green(entry.ended):
            green = True
        else:
            reds.append(_red(entry.attempt, entry.ended))
            cut = cut or entry.ended.get("end") == proof_run.INTERRUPTED
    if cut:
        state = RED
    elif green:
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


class CardForge:
    """The forge calls of one card: its marked issue, its prompt's state, the inbox label and the post."""

    def __init__(self, repo: str, *, timeout: float = decision_card.POST_TIMEOUT_SECONDS):
        self.repo = repo
        self.timeout = timeout

    def issue(self, card: Card) -> int:
        marker = MARKER.format(key=card.key)
        return decision_card.marked_issue(self.repo, marker=marker, title=card.title,
                                          body=BODY.format(marker=marker))

    def state(self, issue: int, card: Card) -> str:
        return decision_card.prompt_state(self.repo, issue, question=card.question,
                                          options=card.options)

    def label(self, issue: int) -> None:
        decision_card.label(self.repo, issue)

    def post(self, issue: int, card: Card, cancel: threading.Event) -> bool:
        return decision_card.post(self.repo, issue, holder=HOLDER, question=card.question,
                                  options=card.options, prog=PROG, cancel=cancel,
                                  timeout=self.timeout)


def seen_path() -> Path:
    return engine_housekeeping.engine_root() / "proof-watch.json"


def first_watched_day(first: datetime, tz: tzinfo | None = None) -> date:
    """The first day whose deadline `first` has not reached: its own date before `deadline`, else the next."""
    day = first.astimezone(tz).date()
    return day if first < deadline(day, tz) else day + timedelta(days=1)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _key_day(key: str) -> date | None:
    parts = key.split("/")
    try:
        return date.fromisoformat(parts[1]) if len(parts) > 1 else None
    except ValueError:
        return None


def _load(path: Path) -> dict:
    """The seen record, or an empty one when it is missing or damaged; a read that fails raises `OSError`."""
    empty: dict = {"since": None, "raised": [], "pending": {}}
    try:
        text = path.read_text("utf-8")
    except (FileNotFoundError, UnicodeDecodeError):
        return empty
    try:
        found = json.loads(text)
        since = found["since"]
        raised, pending = found["raised"], found["pending"]
        if (found.get("format") != SEEN_FORMAT or not isinstance(since, str)
                or not isinstance(raised, list) or not all(isinstance(key, str) for key in raised)
                or not isinstance(pending, dict)
                or not all(isinstance(key, str) and _is_int(issue) for key, issue in pending.items())):
            return empty
        date.fromisoformat(since)
    except (ValueError, KeyError, TypeError, AttributeError):
        return empty
    return {"since": since, "raised": list(dict.fromkeys(raised)), "pending": dict(pending)}


def _save(path: Path, record: Mapping) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"format": SEEN_FORMAT, "since": record["since"],
                                     "raised": sorted(record["raised"]),
                                     "pending": dict(sorted(record["pending"].items()))},
                                    sort_keys=True), "utf-8")
    os.replace(temporary, path)


class Watcher:
    """One pass of the console's proof watch: close unended runs, then raise each late day and red run once."""

    def __init__(self, fixture: str, platform_repo: str, *, attempts: Path | None = None,
                 lock: Path | None = None, seen: Path | None = None, forge: CardForge | None = None,
                 now: Callable[[], datetime] = _utc_now, tz: tzinfo | None = None,
                 out: TextIO | None = None):
        self.fixture, self.platform_repo = fixture, platform_repo
        self.attempts, self.lock, self.seen, self.forge = attempts, lock, seen, forge
        self.now, self.tz, self.out = now, tz, out

    def __call__(self, cancel: threading.Event) -> list[str]:
        out = self.out if self.out is not None else sys.stderr
        attempts = self.attempts or proof_run.attempts_path()
        lock = self.lock or proof_run.lock_path()
        seen = self.seen or seen_path()
        forge = self.forge or CardForge(self.platform_repo)
        with proof_run.upkeep_lock(lock) as held:
            if held:
                for attempt in proof_run.close_interrupted(attempts, self.now()):
                    print(f"console: proof_watch closed {attempt}", file=out)
        seen.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(seen.with_name(seen.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return []
            return self._raise(cancel, attempts, seen, forge, out)
        finally:
            os.close(descriptor)

    def _raise(self, cancel: threading.Event, attempts: Path, seen: Path, forge: CardForge,
               out: TextIO) -> list[str]:
        now = self.now()
        today = now.astimezone(self.tz).date()
        record = _load(seen)
        before = json.dumps(record, sort_keys=True)
        if record["since"] is None:
            record["since"] = first_watched_day(now, self.tz).isoformat()
        floor = today - timedelta(days=LOOKBACK_DAYS)
        record["raised"] = [key for key in record["raised"]
                            if (day := _key_day(key)) is not None and day >= floor]
        owed = [day for key in record["pending"] if (day := _key_day(key)) is not None]
        found = cards(days(proof_run.records(attempts), fixture=self.fixture, now=now,
                           since=date.fromisoformat(record["since"]), tz=self.tz,
                           lookback=max([LOOKBACK_DAYS, *((today - day).days for day in owed)])),
                      fixture=self.fixture)
        record["pending"] = {key: issue for key, issue in record["pending"].items()
                             if (day := _key_day(key)) is not None
                             and (day >= floor or any(card.key == key for card in found))}
        if json.dumps(record, sort_keys=True) != before:
            _save(seen, record)
        found = [card for card in found if card.key in record["pending"]
                 or ((day := _key_day(card.key)) is not None and day >= floor)]
        posted = []
        for card in found:
            if card.key in record["raised"]:
                continue
            if cancel.is_set():
                break
            if self._reconcile(card, forge, record, seen, out) and self._post(
                    card, forge, cancel, record, seen, out):
                posted.append(card.key)
        return posted

    def _reconcile(self, card: Card, forge: CardForge, record: dict, seen: Path, out: TextIO) -> bool:
        """File the card's issue and read its prompt; True when the prompt is absent and is to be posted."""
        try:
            with forge_api.deadline(clock.monotonic() + CARD_SECONDS, clock.monotonic):
                issue = record["pending"].get(card.key)
                if issue is None:
                    issue = forge.issue(card)
                    record["pending"][card.key] = issue
                    _save(seen, record)
                state = forge.state(issue, card)
                if state == decision_card.ABSENT:
                    return True
                if state == decision_card.UNLABELLED:
                    forge.label(issue)
        except (forge_api.ForgeError, Refusal, OSError, ValueError) as error:
            print(f"console: proof_watch_failed {card.key} ({error})", file=out)
            return False
        record["raised"].append(card.key)
        record["pending"].pop(card.key, None)
        _save(seen, record)
        print(f"console: proof_watch kept {card.key} ({state})", file=out)
        return False

    def _post(self, card: Card, forge: CardForge, cancel: threading.Event, record: dict, seen: Path,
              out: TextIO) -> bool:
        if not forge.post(record["pending"][card.key], card, cancel):
            print(f"console: proof_watch_failed {card.key}", file=out)
            return False
        record["raised"].append(card.key)
        record["pending"].pop(card.key, None)
        _save(seen, record)
        print(f"console: proof_watch raised {card.key}", file=out)
        return True


def run_loop(watcher: Callable[[threading.Event], object], stop: threading.Event,
             seconds: float = WATCH_SECONDS) -> None:
    while True:
        try:
            watcher(stop)
        except Exception as error:
            print(f"console: proof_watch_loop_failed {type(error).__name__}: {error}", file=sys.stderr)
        if stop.wait(seconds):
            return


def start(watcher: Callable[[threading.Event], object], stop: threading.Event,
          seconds: float = WATCH_SECONDS) -> threading.Thread:
    thread = threading.Thread(target=run_loop, args=(watcher, stop, seconds), name=WATCH_THREAD,
                              daemon=True)
    thread.start()
    return thread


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
    try:
        lines = proof_run.records(proof_run.attempts_path())
    except OSError as error:
        print(f"{COMMAND}: cannot read the record: {' '.join(str(error).split())}", file=sys.stderr)
        return proof_run.EXIT_USAGE
    code, report = week(lines, fixture=args.fixture, now=datetime.now(timezone.utc))
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return code


if __name__ == "__main__":
    sys.exit(main())
