"""The console's spend reader (#1134): token spend read from the Claude Code transcripts, incrementally.

This module is the reader part of the spend feature: the tree read, the key, the dedup, the window,
the phase table and the sources. Nothing here reads a clock; the window start `since` is a
`YYYY-MM-DD` UTC date the caller passes in.

The tree, under every `projects` directory (`<config>/projects`):

- `<slug>/<sid>.jsonl` is a session's own transcript, and `<slug>/<sid>/subagents/agent-<id>.jsonl`
  a subagent transcript of that session outside any workflow: both are the session's spend (source
  `SESSION`, no run, no agent).
- `<slug>/<sid>/subagents/workflows/<run>/` holds `journal.jsonl` and one `agent-<id>.jsonl` per
  workflow agent (source `AGENT`, run key `(<sid>, <run>)`, agent id from the file name). The
  journal is read first, so an agent's label is known before its transcript is.
- Two `projects` paths with one `os.path.realpath` are walked once, and always through that real
  path, so a file's cursor survives a change of alias or of order.

Incremental: every file goes through one `deliveries.JournalReader`, so a second `read` opens only
a file whose size moved and reads only its new bytes. A file whose modification date (UTC) is before
`since` is not opened and its cursor is forgotten. A file the reader finds absent, or that this read
did not list, loses its cursor; but a directory whose listing fails with an `OSError` other than
`FileNotFoundError` or `NotADirectoryError` confirms nothing, so every cursor known under it is
kept and only bytes appended since are read once it lists again. `roots_unreadable` is True after a `read` whose every
`projects` directory failed to list that way (an absent one is empty, not a failure): the empty totals then say nothing
about spend, and a caller with no view yet must not publish them as zero. `some_root_unreadable` is True when at least one
`projects` directory, or any directory listed below one, failed so, or a transcript under one could not be opened or read: the totals may
lack the sessions under it, so a caller must not take them as current. `read` never raises for a missing
or unreadable directory or file.

A `read` takes an optional `stop` callable, checked before each transcript, journal and agent file it
would read: between files, never in the middle of one. Once it is true the read returns early and
`stopped` is True; the engine and ping reads are skipped too. A stopped read skips the forget-unlisted
and `_prune` step, so a file the walk never reached keeps its in-memory cursor (the `JournalReader`
offsets and `_known`), and the next full read's forget-and-prune step clears what is stale. Nothing
goes to the event log; the reader keeps a record file when it is given a `record` path (below), as the console does (`RECORD_FILE`, beside its event store, ADR-console-133).

The record (#2619): `SpendReader(record=path)` keeps the dedup state in a `spend_record.SpendRecord`
(a SQLite file, or `:memory:` with no path), opened at the first `read`. Each transcript file is stored as
one part per message id (`spend_record.Part`: the file's own largest usage, with the key and day of its
first record). Per chunk of a file the reader looks up the distinct ids with one batched query, holds
the answer in a dict that lives only until the next chunk (`held_message_ids` is its size), counts each
message as the field-wise maximum over its parts, under the key and day of its earliest part (the
smallest read sequence number), and upserts the parts that changed. Totals stay in memory, are loaded from
the record at the first read, and are written with the parts every `COMMIT_EVERY` files and at the end
of the read (a stopped read too). What a snapshot needs from files that are not opened is in the record
too, tagged with its file: session names (each with the sequence number of its line, the largest wins),
the repository of each session (`repo_of` is called once per session ever), the journal labels and
top-level phases of each run, and the pings (ts, conversation, day, usage). The ping log has a file row
as a transcript has, so an unchanged ping log is not opened and its pings count from the record. A read
resumed from the record gives the snapshot of a cold read, but for a journal with no `started` record,
whose empty run entry only a cold read creates.

The record is not trusted blindly (#2619). A row whose file has another inode, is shorter than the row, or
has the same size with a new mtime has its parts, pings, names and labels deleted; the totals of the messages
and pings it held are counted again from the parts that remain, and the file is read from byte 0. A file that
is no longer listed (or left the window) takes its names, labels and phases with it. Damage during a read
(`spend_record.is_damage`: a corrupt or not-a-database file, or rows that disagree) deletes the record
file, resets the reader and sets `rebuilding`: the read publishes nothing, like `stopped`, and the next read is
cold on a new record; any other error (a lock, a passing I/O error, a full disk, a bug) is raised and the record
kept. A record that cannot be created falls back to `:memory:` for the life of the process
with a `console: spend_record_unwritable` stderr line.

The key: `Key(day, session, run, agent, source)`, `day` the UTC date of the message `timestamp`,
`session` the line's `sessionId` (None when absent or empty). `totals` sums `Tokens` per key.

- A line with `type == "assistant"` and a `message` that holds a str `id`, a usage `priced` accepts
  and a parsable str `timestamp` is counted when its day is `>= since`: one message id is one count
  across every file and every read (the transcript writes one line per content block of a message,
  and a streamed message repeats its id with growing usage). A repeat raises the count to the larger
  of each usage field, under the key of the first record, and never lowers it. Seen ids and totals of days before `since`
  are dropped at each `read`.
- `priced(model, usage)` is the `Tokens` of one usage object, dollars from
  `hosts.model_pricing.usage_cost`; `approximate` is true when the model is not a known price row.
  A usage object with a negative, non-integer or boolean count is not priced (None).
- A `type` of `agent-name` (`agentName`) or `custom-title` (`customTitle`) names its `sessionId`
  (latest wins); the first str `cwd` seen for a session sets its repository through `repo_of`,
  called once per session, ever.
- The ping log (`ping_log`, the keepalive proxy's log): each `event == "ping"` line with a parsable
  `ts`, a str `conversation` and a priced `usage` is counted once per `(ts, conversation)` under
  `Key(day, None, None, None, PING)`.

Journals: a `started` record with str `agentId`, `label` and `phase` maps the agent to its label
(`Snapshot.journals[run][agentId]`); a journal that was read creates its run's entry, possibly
empty. A phase that does not begin with `CHILD_PHASE_PREFIX` is top-level, and the run's program is
`run_program` of its top-level phases: `BATCH` when any is `Intake`, `Deliver` or `Land`, else
`STANDARD` when any is `Plan` or `Tasks`, else `OTHER`.

Engine runs (ADR-console-049): an engine agent session has no journal, so `read(..., engine_root)`
attributes it from the run ledger under `engine_root` (`<run>/run.json` read through
`engine_ledger.read_run`, `<run>/events.jsonl` through the same incremental reader). Only the
`step_entered` (step, visit, stage), `session_starting` and `session_resuming` (step, visit, session)
records are used; a `result_stored` record's tokens and dollars are never read, the transcript is the
only spend. The first record naming a session fixes its step (a resumed session is one step), its
stage is the stage of the `step_entered` of that step and visit (`UNATTRIBUTED` when none), and a
child run's sessions belong to its root run (`parent`); the sprint is the one the session that
started the root run (`starter` in `run.json`) is the manager of, none when there is no starter or its
name is no sprint's. A run whose `run.json` the ledger refuses attributes nothing. An `events.jsonl`
whose modification date (UTC) is before `since` is not opened and its run's sessions are dropped. The
engine deletes a run's directory 14 days after its issue closes, inside the window: a run this
reader read keeps its attribution in memory while the UTC date of its events file's last-read
modification time is not before `since`; a reader started after the sweep never saw the run, so its
sessions count as ordinary sessions (the accepted limit). `Snapshot.engine` maps a session id to its
`EngineSession(run, step, stage)` and `Snapshot.starters` a root run id to its starter session id;
both are empty without `engine_root`.

The phase table: `phase_of(label)` reads a label (without a trailing `RERUN_SUFFIX`) through the
`PHASE_LABELS` rows, one `(phase, regex)` per row matched with `re.fullmatch`, in order, first match
wins; a label no row matches is `OTHER`. The rows follow the cost measurement's role mapping, so
they are deliberately not `deliveries.OWNER_LABELS`.

The view: `spend_view(snapshot, today, project_of, profiles, questions, scopes)` is the wire object
`{"approximate": <bool>, "days": [<day>, ...]}`, `WINDOW_DAYS` days, `today` and the days before it
(UTC), oldest first. A day is `{"day", "total", <dimension>: {<key>: <tokens>}}` for each of
`DIMENSIONS`, every `<tokens>` a `Tokens.wire()`, plus `"sprint_phase": {<sprint id>: {<phase>:
<tokens>}}`, `"run_phase": {<run id>: {<phase>: <tokens>}}` and `"project_items": {<project id>:
{"run": {<run id>: {<phase>: <tokens>}}, "sprint": {<sprint id>: {<phase>: <tokens>}}}}` (#1271,
ADR-console-089), always present; a day with nothing
has a zero `total` and empty maps, and a key dated outside the days is ignored. Each message has
one key in `session`, `project`, `account` and `aspect`, so the sums over each equal `total`.
`approximate` is true when any message counted is, per day in `total` and for the view. A day also
carries `"question_scope": {<scope>: <tokens>}` (#2626, ADR-console-137): the keys counted under the
`QUESTIONS` aspect, by `scopes[session]` (the project column of the session's latest asked row, a
project id or `"*"` for All projects; `question_scopes` folds it). A questions key whose session has no
scope (an asked row written before #2625 has no project column) is in `QUESTIONS` and in no scope. It is
derived at every `spend_view` from the keys and the log fold and never persisted, so a record written
before it resumes with no migration. The keys,
per message key:

- `session`: the key's session, else `UNATTRIBUTED`.
- `project`: `project_of(repo)` of the session's repository (`Snapshot.repos`), `UNATTRIBUTED` when
  the session, its repository or its project is unknown.
- `account`: `profiles[session]` (the profile the session was seen under), else `questions[session]`
  (the profile of its question row), else `UNATTRIBUTED`.
- `sprint`: the sprint id when the session's name fully matches `MANAGER_SESSION_NAME`, `UNATTRIBUTED`
  when the session is unknown, and not counted for any other session; for an engine session, the
  sprint id when its run's starter session's name matches, and not counted otherwise.
- `run` and `phase` (source `AGENT` only): the run id when the run has a journal, and the phase of
  the agent's journal label; `UNATTRIBUTED` when the run or the agent has no journal record. An
  engine session (`Snapshot.engine`) has its root run id and its stage.
- `aspect`: `KEEPALIVE` for a ping; `DELIVERIES` for a workflow agent and for an engine session; for a session's own and
  subagent transcripts `QUESTIONS` when the session is in `questions` (the sessions
  `question_sessions` folds from the log's `project_question.asked` rows, ADR-console-059),
  checked before `MANAGERS`, which is for a session that is a sprint's, `OUTSIDE` otherwise, and
  `UNATTRIBUTED` when the session is unknown.

`QUESTIONS_BUDGET` (`questions_budget`) is a member the console adds to the view it serves, not one of
`spend_view`'s own (#2625, ADR-console-136): `{"mine", "mine_limit", "all", "all_limit"}`, today's dollars
(this computer's date) of the owner's questions and of every asker's, against the $3 and $10 day ceilings
(`question_limits.budget_figures`). The Spend page draws it under Questions.

`run_figure(view, run)` is the desk's figure of one run: the sum of `run[<run id>]` over the view's
days as `{"tokens", "dollars", "approximate"}`, None without a view or when no day holds the run.

`question_sessions(events, known)` maps a session id to the profile of the latest
`project_question.asked` row naming it; a row without a non-empty `session_id` and a `profile`
(one written before the row carried them) is ignored, `known` is copied, never mutated. Both folds also read the
`asked` facts of a `project_question.deleted` record, so a deleted thread's sessions stay in `QUESTIONS` (profile
`UNATTRIBUTED` unless the fold saw the asked row) and in their scope after a restart.

The two item breakdowns cover attributed items only: a key whose `sprint` is a sprint id (not
`UNATTRIBUTED`) is counted in `sprint_phase[sprint][p]`, and a key whose `run` is a run id in
`run_phase[run][p]`, where `p` is the key's `phase` (`UNATTRIBUTED` for an agent without a journal
label) and, for a key with no `phase` (a session's own or subagent transcript, only in
`sprint_phase`), `MANAGER_PHASE`; an `UNATTRIBUTED` item has no entry. Per day and item the
phase tokens sum to the item's entry in `sprint` or `run` (every count field; dollars to
rounding, since each `Tokens.wire()` rounds on its own).

`project_items` splits the same items by project, because a run id is unique only within a project
(two projects' runs may share one, and `run_phase` sums them): an item is counted under
`project_items[p][kind]` exactly when it is counted under `<kind>_phase` and the key's `project`
is `p`, not `UNATTRIBUTED`, with the same phase rule (`MANAGER_PHASE` for a sprint item with no
phase). So per kind, item and phase the sum over projects is at most the `<kind>_phase` figure,
and equal when every key is attributed. A project or kind with no item has no entry, an
`UNATTRIBUTED` project, run or sprint never has one, and a day with nothing has `{}`.

The check (`python -m agent_tools.console.spend check-shares`): reads the transcripts under each
`--projects` directory (default `~/.claude/projects`) from `--from` (default `2026-11-09`, the
reader's `since`) and sums, over the `AGENT` keys of runs whose program is `--program` (default
`deliver-batch`; nested deliver-standard children are inside the run) dated from `--from` to `--to`
(default `2026-11-16`) inclusive, input + cache_write + cache_read + output tokens per phase
(`phase_shares`; `UNATTRIBUTED` for an agent without a journal label). It prints one JSON line
`{"program", "from", "to", "tokens", "shares", "reference", "off", "tolerance"}` (`shares` in
percent rounded to 2 decimals, `reference` is `REFERENCE_BATCH_SHARES`, the delivery cost
measurement's deliver-batch table grouped into `PHASES`, `off` the phases of the reference, in
`PHASES` order, whose share is more than `--tolerance` points (default 3.0) from it). Exit 0 when
there are tokens and `off` is empty, 1 when a phase is off, 75 when the window holds no tokens (its
transcripts are gone or not yet read), 2 on a usage error or a `--from` after `--to`.
`--from` and `--to` take any ISO 8601 date `date.fromisoformat` accepts and are read as the
`YYYY-MM-DD` day it names.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from stat import S_ISREG
from typing import BinaryIO, NamedTuple

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.console import deliveries, sessions, spend_record
from agent_tools.console.deliveries import (
    CHILD_PHASE_PREFIX,
    JOURNAL_NAME,
    RERUN_SUFFIX,
    Chunk,
    Unreadable,
)
from agent_tools.console.event_log import PROJECT_QUESTION_ASKED, PROJECT_QUESTION_DELETED, Event
from agent_tools.console.sprints import MANAGER_SESSION_NAME
from agent_tools.delivery import engine_ledger
from agent_tools.hosts import model_pricing

UNATTRIBUTED = "unattributed"
OTHER = "other"
MANAGER_PHASE = "manager"
ITEM_PHASES = ("sprint", "run")
WINDOW_DAYS = 30
PHASES = ("setup", "plan", "plan review", "plan revise", "implement", "task review",
          "final review", "fix wave", "verify", "land", "close-out")

COMMIT_EVERY = 500
RECORD_FILE = "spend-record.sqlite3"  # the record's name, beside the console's event store (ADR-console-133)

SESSION = "session"
AGENT = "agent"
PING = "ping"

MANAGERS = "managers"
DELIVERIES = "deliveries"
OUTSIDE = "outside_sprint"
KEEPALIVE = "keepalive"
QUESTIONS = "questions"
QUESTIONS_BUDGET = "questions_budget"
DIMENSIONS = ("session", "project", "sprint", "run", "phase", "account", "aspect")

BATCH = "deliver-batch"
STANDARD = "deliver-standard"

REFERENCE_BATCH_SHARES: dict[str, float] = {
    "setup": 2.6, "plan": 17.1, "plan review": 9.7, "plan revise": 7.9, "implement": 28.0,
    "task review": 7.9, "final review": 11.0, "fix wave": 8.3, "verify": 0.7, "land": 5.8,
    "close-out": 1.0}

PHASE_LABELS: tuple[tuple[str, str], ...] = (
    ("setup", r"setup|acquire|acquire-\d+|worktree|facts-\d+|settle-\d+|readopt-\d+"
              r"|readopt-push-\d+|owner-answer|lane-\d+|release-\d+|train-sweep-\d+"
              r"|ws-check-\d+|renew-plan|renew-tasks|renew-amend|amend"),
    ("plan", r"plan"),
    ("plan review", r"plan-review|plan-codex|plan-rules-review"),
    ("plan revise", r"plan-revise|plan-rules-revise|plan-task-revise|plan-branch-revise"),
    ("implement", r"impl-\d+|direct-impl"),
    ("task review", r"review-\d+|rereview-\d+(?:-\d+)*|fix-\d+(?:-\d+)*|direct-review"
                    r"|direct-review-full|direct-codex|direct-rereview|direct-fix|fix-ci"
                    r"|fix-ci-review"),
    ("final review", r"final-\d+|final-codex|final-integration|final-scoped|follow-ups-\d+|renew-final-review|diff-size"),
    ("fix wave", r"fix-wave|fix-wave-\d+|fix-wave-review|fix-wave-review-\d+"),
    ("verify", r"verify|verify-\d+|verify-rerun-\d+|verify-fix-\d+|verify-fix-review-\d+"),
    ("close-out", r"close-out|close-out-\d+|hold|land-unlock(?:-\d+)*"),
    ("land", r"pr|merge|checks-\d+|land-[a-z]+(?:-[a-z]+)*-\d+(?:-\d+)*|sync-\d+"
             r"|sync-resolve-\d+|sync-review-\d+|fix-sync-\d+|fix-sync-review-\d+"
             r"|train-(?:pr|checks|merge|ready|build|flip)-\d+(?:-\d+)*"),
)
_PHASE_PATTERNS = tuple((phase, re.compile(pattern)) for phase, pattern in PHASE_LABELS)

_TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens",
                 "cache_creation_input_tokens")
_SPLIT_FIELDS = ("ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens")
_ABSENT = (FileNotFoundError, NotADirectoryError)
_BATCH_PHASES = frozenset({"Intake", "Deliver", "Land"})
_STANDARD_PHASES = frozenset({"Plan", "Tasks"})


@dataclass(frozen=True)
class Tokens:
    """Token counts and the dollars they cost; `approximate` when any price was a family guess."""

    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0
    dollars: float = 0.0
    approximate: bool = False

    def __add__(self, other: Tokens) -> Tokens:
        return Tokens(self.input + other.input, self.cache_write + other.cache_write,
                      self.cache_read + other.cache_read, self.output + other.output,
                      self.dollars + other.dollars, self.approximate or other.approximate)

    def wire(self) -> dict:
        return {"input": self.input, "cache_write": self.cache_write,
                "cache_read": self.cache_read, "output": self.output,
                "dollars": round(self.dollars, 4), "approximate": self.approximate}


def _count(value: object) -> bool:
    return value is None or (isinstance(value, int) and not isinstance(value, bool)
                             and value >= 0)


def priced(model: str | None, usage: object) -> Tokens | None:
    """The `Tokens` of one usage object, or None when a count is not a non-negative integer."""
    if not isinstance(usage, dict):
        return None
    split = usage.get("cache_creation")
    if not all(_count(usage.get(field)) for field in _TOKEN_FIELDS):
        return None
    if split is not None and not (isinstance(split, dict)
                                  and all(_count(split.get(field)) for field in _SPLIT_FIELDS)):
        return None
    dollars, approximate = model_pricing.usage_cost(model if isinstance(model, str) else None,
                                                    usage)
    return Tokens(usage.get("input_tokens") or 0, usage.get("cache_creation_input_tokens") or 0,
                  usage.get("cache_read_input_tokens") or 0, usage.get("output_tokens") or 0,
                  dollars, approximate)


def phase_of(label: str) -> str:
    """The phase a workflow agent label belongs to; `OTHER` when no row matches."""
    name = label.removesuffix(RERUN_SUFFIX)
    for phase, pattern in _PHASE_PATTERNS:
        if pattern.fullmatch(name):
            return phase
    return OTHER


def run_program(phases: Iterable[str]) -> str:
    """The program of a run from its top-level phase names."""
    names = set(phases)
    if names & _BATCH_PHASES:
        return BATCH
    if names & _STANDARD_PHASES:
        return STANDARD
    return OTHER


class Key(NamedTuple):
    day: str
    session: str | None
    run: tuple[str, str] | None
    agent: str | None
    source: str


class EngineSession(NamedTuple):
    """An engine agent session: its root run id, the step that named it and that step's stage."""

    run: str
    step: str
    stage: str


@dataclass(frozen=True)
class Snapshot:
    totals: Mapping[Key, Tokens]
    journals: Mapping[tuple[str, str], Mapping[str, str]]
    programs: Mapping[tuple[str, str], str]
    names: Mapping[str, str]
    repos: Mapping[str, str | None]
    engine: Mapping[str, EngineSession] = field(default_factory=dict)
    starters: Mapping[str, str] = field(default_factory=dict)


def _day(timestamp: object) -> str | None:
    if not isinstance(timestamp, str):
        return None
    try:
        return parse_rfc3339_utc(timestamp).date().isoformat()
    except ValueError:
        return None


def larger_usage(first: dict, second: dict) -> dict:
    """The usage whose every count is the larger of the two (both already validated by `priced`)."""
    merged = {field: max(first.get(field) or 0, second.get(field) or 0)
              for field in _TOKEN_FIELDS}
    splits = [usage["cache_creation"] for usage in (first, second)
              if isinstance(usage.get("cache_creation"), dict)]
    if splits:
        merged["cache_creation"] = {field: max(split.get(field) or 0 for split in splits)
                                    for field in _SPLIT_FIELDS}
    return merged


def _usage_tuple(usage: dict) -> tuple[int, int, int, int, int, int]:
    """The six counts of a validated usage object, as `spend_record.Part.usage` holds them."""
    split = usage.get("cache_creation") or {}
    return (usage.get("input_tokens") or 0, usage.get("cache_creation_input_tokens") or 0,
            usage.get("cache_read_input_tokens") or 0, usage.get("output_tokens") or 0,
            split.get("ephemeral_1h_input_tokens") or 0, split.get("ephemeral_5m_input_tokens") or 0)


def _usage_object(usage: tuple[int, ...]) -> dict:
    input_, write, read, output, write_1h, write_5m = usage
    return {"input_tokens": input_, "cache_creation_input_tokens": write,
            "cache_read_input_tokens": read, "output_tokens": output,
            "cache_creation": {"ephemeral_1h_input_tokens": write_1h,
                               "ephemeral_5m_input_tokens": write_5m}}


def _merged(parts: Iterable[spend_record.Part]) -> tuple[spend_record.Part, tuple[int, ...]]:
    """A message's earliest part (whose key, day and model count it) and its largest usage."""
    parts = list(parts)
    return min(parts, key=lambda part: part.seq), tuple(map(max, zip(*(p.usage for p in parts))))


def _difference(after: Tokens, before: Tokens) -> Tokens:
    return Tokens(after.input - before.input, after.cache_write - before.cache_write,
                  after.cache_read - before.cache_read, after.output - before.output,
                  after.dollars - before.dollars, after.approximate)


class _Walk:
    """What one `read` listed, and which directories it could not list."""

    def __init__(self, stop: Callable[[], bool] | None = None) -> None:
        self.listed: set[Path] = set()
        self.failed: list[Path] = []
        self.unread = False  # a transcript or journal could not be opened or read
        self.stop = stop
        self.stopped = False

    def halted(self) -> bool:
        """True once the caller's stop is set; remembered, so the read can say it stopped."""
        if not self.stopped and self.stop is not None and self.stop():
            self.stopped = True
        return self.stopped


class SpendReader:
    def __init__(
        self,
        opener: Callable[[Path], BinaryIO] | None = None,
        repo_of: Callable[[str], str | None] = sessions.main_checkout,
        scandir: Callable[[Path], AbstractContextManager[Iterator[os.DirEntry]]] = os.scandir,
        record: Path | None = None,
    ):
        self._opener = opener
        self._repo_of = repo_of
        self._scandir = scandir
        self._record_path = record
        self._record: spend_record.SpendRecord | None = None
        self._reset()

    def _reset(self) -> None:
        """Forget everything read: the state of a reader that has read nothing."""
        self._lines = deliveries.JournalReader(self._opener) if self._opener else deliveries.JournalReader()
        self._totals: dict[Key, Tokens] = {}
        self._rows: dict[str, spend_record.FileRow] = {}
        self._held: dict[str, list[spend_record.Part]] = {}
        self._seq = 0
        self._uncommitted = 0
        self._pings: dict[tuple[str, str], str] = {}
        self._journals: dict[tuple[str, str], dict[str, str]] = {}
        self._top_phases: dict[tuple[str, str], set[str]] = {}
        self._programs: dict[tuple[str, str], str] = {}
        self._names: dict[str, str] = {}
        self._repos: dict[str, str | None] = {}
        self._known: set[Path] = set()
        self._runs: dict[str, dict] = {}
        self._steps: dict[str, dict[tuple[str, int], str]] = {}
        self._named: dict[str, dict[str, tuple[str, str]]] = {}
        self._events_seen: dict[str, str] = {}
        self.roots_unreadable = False
        self.some_root_unreadable = False
        self.stopped = False
        self.rebuilding = False

    def held_message_ids(self) -> int:
        """How many message ids the reader holds in memory: those of the last chunk it counted."""
        return len(self._held)

    def _open_record(self) -> spend_record.SpendRecord:
        if self._record is None:
            self._record = self._create_record()
            self._seq = self._record.max_seq()
            self._totals = self._record.load_totals()
            self._rows = self._record.files()
            self._repos = self._record.load_repos()
            self._load_derived()
            self._pings = self._record.load_pings()
        return self._record

    def _create_record(self) -> spend_record.SpendRecord:
        """The record at the path given, or `:memory:` for the life of the process when that path cannot
        be written (a stderr line says so), so the record never makes spend go empty."""
        try:
            return spend_record.SpendRecord(self._record_path, _record_stamp())
        except (OSError, sqlite3.OperationalError) as error:
            if self._record_path is None or spend_record.is_lock(error):
                raise
            print(f"console: spend_record_unwritable {self._record_path}: {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._record_path = None
            return spend_record.SpendRecord(None, _record_stamp())

    def _load_derived(self) -> None:
        """Load the names, journal labels and top-level phases the record holds."""
        self._names = self._record.load_names()
        self._journals, self._top_phases = self._record.load_labels()
        self._programs = {run: run_program(top) for run, top in self._top_phases.items()}

    def close(self) -> None:
        """Close the record; the reader opens it again at its next `read`."""
        if self._record is not None:
            self._record.close()
            self._record = None

    def _commit(self) -> None:
        record = self._open_record()
        record.save_totals(self._totals)
        record.commit()
        self._uncommitted = 0

    def snapshot(self) -> Snapshot:
        engine: dict[str, EngineSession] = {}
        starters: dict[str, str] = {}
        for name in sorted(self._runs):
            root = self._root_of(name)
            if root is None:
                continue
            for session, (step, stage) in self._named.get(name, {}).items():
                engine.setdefault(session, EngineSession(root, step, stage))
            if root == name and isinstance(self._runs[name].get(engine_ledger.STARTER_MEMBER), str):
                starters[name] = self._runs[name][engine_ledger.STARTER_MEMBER]
        return Snapshot(dict(self._totals),
                        {run: dict(labels) for run, labels in self._journals.items()},
                        dict(self._programs), dict(self._names), dict(self._repos),
                        engine, starters)

    def _root_of(self, name: str) -> str | None:
        """The root run of a run: follow `parent` while it is known; None on a repeat."""
        seen = {name}
        while True:
            parent = self._runs[name].get(engine_ledger.PARENT_MEMBER)
            if parent not in self._runs:
                return name
            if parent in seen:
                return None
            seen.add(parent)
            name = parent

    def read(self, projects_dirs: Iterable[Path], since: str, ping_log: Path | None = None,
             engine_root: Path | None = None, stop: Callable[[], bool] | None = None) -> None:
        self.rebuilding = False
        try:
            self._open_record()
            try:
                self._read(projects_dirs, since, ping_log, engine_root, stop)
            finally:
                self._commit()
        except sqlite3.DatabaseError as error:
            if not spend_record.is_damage(error):
                raise  # a lock, a passing I/O error, a full disk or a bug: not damage, so nothing is deleted
            self._rebuild()

    def _rebuild(self) -> None:
        """A failure in the record: delete the file, forget everything read, and report the read as
        `rebuilding`, which publishes nothing (the next read starts cold on a new record)."""
        record, self._record = self._record, None
        if record is not None:
            try:
                record.close()
            except sqlite3.Error:
                pass
        if self._record_path is not None:
            spend_record.discard(Path(self._record_path))
        self._reset()
        self.rebuilding = True

    def _read(self, projects_dirs: Iterable[Path], since: str, ping_log: Path | None,
              engine_root: Path | None, stop: Callable[[], bool] | None) -> None:
        walk = _Walk(stop)
        self.stopped = False
        walked: set[str] = set()
        for projects in projects_dirs:
            real = os.path.realpath(projects)
            if real in walked:
                continue
            walked.add(real)
            self._walk_projects(Path(real), since, walk)
        self.roots_unreadable = bool(walked) and all(Path(real) in walk.failed for real in walked)
        self.some_root_unreadable = bool(walk.failed) or walk.unread  # the engine's directories are listed after this line
        if walk.halted():
            self.stopped = True
            return
        if engine_root is not None:
            self._read_engine(Path(os.path.realpath(engine_root)), since, walk)
        if ping_log is not None:
            self._read_pings(Path(ping_log), since)
        for path in sorted(self._known - walk.listed):
            if not any(path.is_relative_to(directory) for directory in walk.failed):
                self._lines.forget(path)
                self._known.discard(path)
        listed = {str(path) for path in walk.listed} | ({str(ping_log)} if ping_log is not None else set())
        gone = [name for name in sorted(set(self._rows) - listed)
                if not any(Path(name).is_relative_to(directory) for directory in walk.failed)]
        for name in gone:
            self._record.forget_file(name)
            del self._rows[name]
        if gone:
            self._load_derived()  # the names and labels of a file that left go with it, as in a cold read
        self._prune(since)

    def _children(self, directory: Path, walk: _Walk) -> list[os.DirEntry]:
        """The sorted entries of a directory; nothing when it is absent or cannot be listed."""
        try:
            with self._scandir(directory) as entries:
                return sorted(entries, key=lambda entry: entry.name)
        except _ABSENT:
            return []
        except OSError:
            walk.failed.append(directory)
            return []

    @staticmethod
    def _kind(entry: os.DirEntry, walk: _Walk) -> tuple[bool, bool]:
        """(is a regular file, is a directory) of an entry; neither when it cannot be told, which leaves the read incomplete
        (the entry may hold a transcript, so the totals may lack its spend)."""
        try:
            return entry.is_file(), entry.is_dir()
        except OSError:
            walk.failed.append(Path(entry.path))
            return False, False

    def _walk_projects(self, projects: Path, since: str, walk: _Walk) -> None:
        for slug in self._children(projects, walk):
            for entry in self._children(Path(slug.path), walk):
                is_file, is_dir = self._kind(entry, walk)
                if is_file and entry.name.endswith(".jsonl"):
                    self._read_file(Path(entry.path), since, walk, SESSION, None, None)
                elif is_dir:
                    self._walk_session(Path(entry.path), entry.name, since, walk)

    def _walk_session(self, session_dir: Path, sid: str, since: str, walk: _Walk) -> None:
        subagents = session_dir / "subagents"
        for entry in self._children(subagents, walk):
            is_file, is_dir = self._kind(entry, walk)
            if is_file and entry.name.startswith("agent-") and entry.name.endswith(".jsonl"):
                self._read_file(Path(entry.path), since, walk, SESSION, None, None)
            elif is_dir and entry.name == "workflows":
                for run in self._children(Path(entry.path), walk):
                    if self._kind(run, walk)[1]:
                        self._walk_run(Path(run.path), sid, run.name, since, walk)

    def _walk_run(self, run_dir: Path, sid: str, run: str, since: str, walk: _Walk) -> None:
        key = (sid, run)
        entries = self._children(run_dir, walk)
        files = {entry.name: entry for entry in entries if self._kind(entry, walk)[0]}
        if JOURNAL_NAME in files:
            self._read_file(Path(files[JOURNAL_NAME].path), since, walk, None, key, None)
        for name, entry in files.items():
            if name.startswith("agent-") and name.endswith(".jsonl"):
                agent = name[len("agent-"):-len(".jsonl")]
                self._read_file(Path(entry.path), since, walk, AGENT, key, agent)

    def _read_file(self, path: Path, since: str, walk: _Walk, source: str | None,
                   run: tuple[str, str] | None, agent: str | None) -> None:
        if walk.halted():
            return
        try:
            moved = os.stat(path)
        except _ABSENT:
            self._lines.forget(path)
            self._known.discard(path)
            return
        except OSError:
            walk.listed.add(path)
            walk.unread = True
            return
        if not S_ISREG(moved.st_mode):
            return
        if _utc_date(moved.st_mtime) < since:
            self._lines.forget(path)
            self._known.discard(path)
            return
        walk.listed.add(path)
        if self._unchanged(path, moved):
            self._known.add(path)
            return
        chunk = self._lines.read(path)
        if chunk is None:
            self._known.discard(path)
            walk.listed.discard(path)
            return
        self._known.add(path)
        if not isinstance(chunk, Chunk):
            walk.unread = True
            return
        file_id = self._put_row(path)
        if source is None:
            self._journal(file_id, run, chunk)
        else:
            self._transcripts(file_id, chunk.records, since, source, run, agent)
        if self._uncommitted >= COMMIT_EVERY:
            self._commit()

    def _unchanged(self, path: Path, moved: os.stat_result) -> bool:
        """True when the record's row says `path` has not changed, so it need not be opened. A file this
        reader has not read yet is resumed from its row's offset, the next read taking what grew."""
        row = self._rows.get(str(path))
        if row is not None and _replaced(row, moved):
            self._discard_file(path)
            return False
        if row is None or self._lines.place(path) is not None:
            return False
        self._lines.resume(path, row.inode, row.offset)
        return (moved.st_ino, moved.st_size, moved.st_mtime_ns) == (row.inode, row.size, row.mtime_ns)

    def _discard_file(self, path: Path) -> None:
        """A file that is not the one its row describes (another inode, shorter, or the same size with a new
        mtime): delete its row, parts, pings, names and labels, count the messages and pings it held from
        what remains, and forget its cursor, so it is read from byte 0 as a cold read would."""
        name, record = str(path), self._open_record()
        ids = [part.id for part in record.file_parts(name)]
        before = record.lookup_parts(ids)
        pings = record.file_pings(name)
        record.delete_file(name)
        del self._rows[name]
        self._lines.forget(path)
        touched: set[Key] = set()
        after = record.lookup_parts(ids)
        for ident, parts in before.items():
            self._recount(parts, after.get(ident, []))
            touched.update(part.key for part in parts)
        for ts, conversation, day, model, usage in pings:
            key = Key(day, None, None, None, PING)
            self._totals[key] = _difference(self._totals.get(key, Tokens()),
                                            priced(model, _usage_object(usage)))
            self._pings.pop((ts, conversation), None)
            touched.add(key)
        self._load_derived()
        for key in touched:
            tokens = self._totals.get(key)
            if tokens is not None and not (tokens.input or tokens.cache_write or tokens.cache_read
                                           or tokens.output) and not self._in_use(record, key):
                del self._totals[key]

    @staticmethod
    def _in_use(record: spend_record.SpendRecord, key: Key) -> bool:
        """True when the record still holds a message or ping counted under `key` (so a zero total stays)."""
        return record.uses_key(key) if key.source != PING else record.has_ping_day(key.day)

    def _put_row(self, path: Path) -> int:
        """Write the row of `path` when its place moved since the last one; its `file_id`."""
        place, row = self._lines.place(path), self._rows.get(str(path))
        if row is not None and place == row[2:]:
            return row.file_id
        file_id = self._open_record().put_file(str(path), *place)
        self._rows[str(path)] = spend_record.FileRow(file_id, str(path), *place)
        self._uncommitted += 1
        return file_id

    def _read_engine(self, root: Path, since: str, walk: _Walk) -> None:
        failures = len(walk.failed)
        entries = self._children(root, walk)
        if len(walk.failed) > failures:
            return
        present: set[str] = set()
        for entry in entries:
            if engine_ledger.RUN_ID_RE.match(entry.name) and self._kind(entry, walk)[1]:
                present.add(entry.name)
                self._read_engine_run(Path(entry.path), entry.name, since, walk)
        for name in sorted(set(self._runs) - present):
            # A swept run keeps its attribution while its events file was last read inside the window.
            if self._events_seen.get(name, "") < since:
                self._drop_run(name)

    def _drop_run(self, name: str) -> None:
        for table in (self._runs, self._steps, self._named, self._events_seen):
            table.pop(name, None)

    def _read_engine_run(self, run_dir: Path, name: str, since: str, walk: _Walk) -> None:
        path = run_dir / "events.jsonl"
        try:
            moved = os.stat(path)
        except _ABSENT:
            self._lines.forget(path)
            self._known.discard(path)
            self._drop_run(name)
            return
        except OSError:
            walk.listed.add(path)
            return
        if not S_ISREG(moved.st_mode):
            return
        if _utc_date(moved.st_mtime) < since:
            self._lines.forget(path)
            self._known.discard(path)
            self._drop_run(name)
            return
        if name not in self._runs:
            try:
                self._runs[name] = engine_ledger.read_run(run_dir)
            except (engine_ledger.LedgerError, OSError):
                return
        walk.listed.add(path)
        chunk = self._lines.read(path)
        if chunk is None:
            self._known.discard(path)
            walk.listed.discard(path)
            self._drop_run(name)
            return
        self._known.add(path)
        if not isinstance(chunk, Chunk):
            return
        self._events_seen[name] = _utc_date(moved.st_mtime)
        steps = self._steps.setdefault(name, {})
        named = self._named.setdefault(name, {})
        if chunk.from_start:
            steps.clear()
            named.clear()
        for record in chunk.records:
            event, step, visit = record.get("event"), record.get("step"), record.get("visit")
            if not isinstance(step, str) or not isinstance(visit, int) or isinstance(visit, bool):
                continue
            if event == "step_entered":
                if record.get("stage") in engine_ledger.STAGES:
                    steps[(step, visit)] = record["stage"]
            elif event in ("session_starting", "session_resuming"):
                session = record.get("session")
                if isinstance(session, str) and session and session not in named:
                    named[session] = (step, steps.get((step, visit), UNATTRIBUTED))

    def _journal(self, file_id: int, run: tuple[str, str], chunk: Chunk) -> None:
        labels = self._journals.setdefault(run, {})
        written: dict[str, str] = {}
        phases: set[str] = set()
        for record in chunk.records:
            agent, label, phase = record.get("agentId"), record.get("label"), record.get("phase")
            if (record.get("type") != "started" or not isinstance(agent, str)
                    or not isinstance(label, str) or not isinstance(phase, str)):
                continue
            labels[agent] = written[agent] = label
            if not phase.startswith(CHILD_PHASE_PREFIX):
                top = self._top_phases.setdefault(run, set())
                top.add(phase)
                phases.add(phase)
                self._programs[run] = run_program(top)
        self._open_record().put_labels(file_id, run, written, phases)

    def _transcripts(self, file_id: int, records: Iterable[dict], since: str, source: str,
                     run: tuple[str, str] | None, agent: str | None) -> None:
        counted = []
        names: dict[str, tuple[str, int, int, str]] = {}
        repos: dict[str, str | None] = {}
        for record in records:
            sid = record.get("sessionId")
            kind = record.get("type")
            if isinstance(sid, str):
                for tag, field in (("agent-name", "agentName"), ("custom-title", "customTitle")):
                    if kind == tag and isinstance(record.get(field), str):
                        self._seq += 1
                        self._names[sid] = record[field]
                        names[sid] = (sid, file_id, self._seq, record[field])
                cwd = record.get("cwd")
                if isinstance(cwd, str) and sid not in self._repos:
                    self._repos[sid] = repos[sid] = self._repo_of(cwd)
            if kind != "assistant":
                continue
            message = record.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("id"), str):
                continue
            tokens = priced(message.get("model"), message.get("usage"))
            day = _day(record.get("timestamp"))
            if tokens is None or day is None or day < since:
                continue
            key = Key(day, sid if isinstance(sid, str) and sid else None, run, agent, source)
            counted.append((message["id"], key, message.get("model"),
                            _usage_tuple(message["usage"]), tokens))
        record = self._open_record()
        record.put_names(names.values())
        record.put_repos(repos.items())
        if not counted:
            return
        self._held = record.lookup_parts(dict.fromkeys(item[0] for item in counted))
        changed: dict[str, spend_record.Part] = {}
        for ident, key, model, usage, tokens in counted:
            part = self._count(file_id, ident, key, model, usage, tokens)
            if part is not None:
                changed[ident] = part
        record.upsert_parts(changed.values())

    def _count(self, file_id: int, ident: str, key: Key, model: str | None,
               usage: tuple[int, ...], tokens: Tokens) -> spend_record.Part | None:
        """Count one message record against the parts held for its id; the part to store, if it changed."""
        parts = self._held.setdefault(ident, [])
        if not parts:
            self._seq += 1
            part = spend_record.Part(ident, file_id, self._seq, key.day, key, model, usage)
            parts.append(part)
            self._totals[key] = self._totals.get(key, Tokens()) + tokens
            return part
        _, before = _merged(parts)
        own = next((n for n, held in enumerate(parts) if held.file_id == file_id), None)
        if own is None:
            self._seq += 1
            part = spend_record.Part(ident, file_id, self._seq, key.day, key, model, usage)
            parts.append(part)
        else:
            grown = tuple(map(max, parts[own].usage, usage))
            if grown == parts[own].usage:
                return None
            part = parts[own] = parts[own]._replace(usage=grown)
        first, after = _merged(parts)
        if after != before:
            # A streamed message repeats its id with growing usage: keep each field's maximum.
            raised = priced(first.model, _usage_object(after))
            earlier = priced(first.model, _usage_object(before))
            self._totals[first.key] = self._totals.get(first.key, Tokens()) + _difference(
                raised, earlier)
        return part

    def _read_pings(self, path: Path, since: str) -> None:
        try:
            if self._unchanged(path, os.stat(path)):
                return
        except OSError:
            pass
        chunk = self._lines.read(path)
        if not isinstance(chunk, Chunk):
            return
        file_id = self._put_row(path)
        stored = []
        for record in chunk.records:
            day = _day(record.get("ts"))
            conversation = record.get("conversation")
            if record.get("event") != "ping" or day is None or day < since \
                    or not isinstance(conversation, str):
                continue
            tokens = priced(record.get("model"), record.get("usage"))
            ident = (record["ts"], conversation)
            if tokens is None or ident in self._pings:
                continue
            self._pings[ident] = day
            stored.append((record["ts"], conversation, day, record.get("model"),
                           _usage_tuple(record["usage"])))
            key = Key(day, None, None, None, PING)
            self._totals[key] = self._totals.get(key, Tokens()) + tokens
        self._open_record().put_pings(file_id, stored)

    def _prune(self, since: str) -> None:
        record = self._open_record()
        stored = record.pruned_to()
        if stored is None or stored < since:
            # Once per UTC day: the parts, pings and totals dated before `since` leave the record.
            straddling = record.straddling(since)
            record.prune(since)
            for parts in straddling.values():
                self._recount(parts, [part for part in parts if part.day >= since])
        self._totals = {key: value for key, value in self._totals.items() if key.day >= since}
        self._pings = {ident: day for ident, day in self._pings.items() if day >= since}

    def _recount(self, before: list[spend_record.Part], after: list[spend_record.Part]) -> None:
        """Count a message from its parts that remain, as a cold read at the new `since` would."""
        first, usage = _merged(before)
        self._totals[first.key] = _difference(self._totals.get(first.key, Tokens()),
                                              priced(first.model, _usage_object(usage)))
        if not after:
            return
        first, usage = _merged(after)
        self._totals[first.key] = self._totals.get(first.key, Tokens()) + priced(
            first.model, _usage_object(usage))


def _replaced(row: spend_record.FileRow, moved: os.stat_result) -> bool:
    """True when the file is not the one `row` describes: another inode, shorter than the row, or the same
    size with another mtime."""
    return (moved.st_ino != row.inode or moved.st_size < row.size
            or (moved.st_size == row.size and moved.st_mtime_ns != row.mtime_ns))


def _record_stamp() -> str:
    """The price table's stamp: a record priced by another table is discarded and read cold."""
    return model_pricing.table_stamp()


def _utc_date(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).date().isoformat()


def days_of(today: str) -> list[str]:
    last = date.fromisoformat(today)
    return [(last - timedelta(days=n)).isoformat() for n in range(WINDOW_DAYS - 1, -1, -1)]


def spend_view(
    snapshot: Snapshot,
    *,
    today: str,
    project_of: Callable[[str], str | None],
    profiles: Mapping[str, str],
    questions: Mapping[str, str] | None = None,
    scopes: Mapping[str, str] | None = None,
) -> dict:
    """The wire object of the last `WINDOW_DAYS` days of `snapshot`, attributed (see the docstring)."""
    questions = {} if questions is None else questions
    scopes = {} if scopes is None else scopes
    by_scope: dict[str, dict[str, Tokens]] = {day: {} for day in days_of(today)}
    days = days_of(today)
    totals: dict[str, Tokens] = {day: Tokens() for day in days}
    groups: dict[str, dict[str, dict[str, Tokens]]] = {
        day: {dimension: {} for dimension in DIMENSIONS} for day in days}
    items: dict[str, dict[str, dict[str, dict[str, Tokens]]]] = {
        day: {kind: {} for kind in ITEM_PHASES} for day in days}
    by_project: dict[str, dict[str, dict[str, dict[str, dict[str, Tokens]]]]] = {
        day: {} for day in days}
    for key, tokens in snapshot.totals.items():
        if key.day not in totals:
            continue
        totals[key.day] += tokens
        named = dict(_attribute(snapshot, key, project_of, profiles, questions))
        for dimension, name in named.items():
            bucket = groups[key.day][dimension]
            bucket[name] = bucket.get(name, Tokens()) + tokens
        scope = scopes.get(key.session) if key.session is not None and named["aspect"] == QUESTIONS else None
        if scope is not None:
            bucket = by_scope[key.day]
            bucket[scope] = bucket.get(scope, Tokens()) + tokens
        for kind in ITEM_PHASES:
            item = named.get(kind, UNATTRIBUTED)
            if item == UNATTRIBUTED:
                continue
            phase = named.get("phase", MANAGER_PHASE if kind == "sprint" else None)
            if phase is None:
                continue
            bucket = items[key.day][kind].setdefault(item, {})
            bucket[phase] = bucket.get(phase, Tokens()) + tokens
            project = named["project"]
            if project != UNATTRIBUTED:
                kinds = by_project[key.day].setdefault(project, {})
                bucket = kinds.setdefault(kind, {}).setdefault(item, {})
                bucket[phase] = bucket.get(phase, Tokens()) + tokens
    return {
        "approximate": any(total.approximate for total in totals.values()),
        "days": [{"day": day, "total": totals[day].wire(),
                  **{dimension: {name: tokens.wire()
                                 for name, tokens in groups[day][dimension].items()}
                     for dimension in DIMENSIONS},
                  **{kind + "_phase": {
                      item: {phase: tokens.wire() for phase, tokens in phases.items()}
                      for item, phases in items[day][kind].items()}
                     for kind in ITEM_PHASES},
                  "question_scope": {name: tokens.wire() for name, tokens in by_scope[day].items()},
                  "project_items": {
                      project: {kind: {item: {phase: tokens.wire()
                                              for phase, tokens in phases.items()}
                                       for item, phases in by_item.items()}
                                for kind, by_item in kinds.items()}
                      for project, kinds in by_project[day].items()}}
                 for day in days],
    }


def run_figure(view: Mapping | None, run: str) -> dict | None:
    """The run's tokens and dollars over the days of a spend view; None when there is no view or no day holds it."""
    if view is None:
        return None
    tokens, dollars, approximate, found = 0, 0.0, False, False
    for day in view["days"]:
        part = day["run"].get(run)
        if part is None:
            continue
        found = True
        tokens += part["input"] + part["cache_write"] + part["cache_read"] + part["output"]
        dollars += part["dollars"]
        approximate = approximate or bool(part["approximate"])
    return {"tokens": tokens, "dollars": round(dollars, 4), "approximate": approximate} if found else None


def _attribute(snapshot: Snapshot, key: Key, project_of: Callable[[str], str | None],
               profiles: Mapping[str, str], questions: Mapping[str, str]
               ) -> Iterator[tuple[str, str]]:
    """The (dimension, name) pairs one key is counted under."""
    session = key.session
    repo = snapshot.repos.get(session) if session is not None else None
    project = project_of(repo) if repo is not None else None
    yield "session", session if session is not None else UNATTRIBUTED
    yield "project", project if project is not None else UNATTRIBUTED
    if session is None:
        yield "account", UNATTRIBUTED
    elif session in profiles:
        yield "account", profiles[session]
    else:
        yield "account", questions.get(session, UNATTRIBUTED)
    engine = snapshot.engine.get(session) if key.source == SESSION and session is not None else None
    sprint = None
    if session is None:
        yield "sprint", UNATTRIBUTED
    else:
        name = (snapshot.names.get(snapshot.starters.get(engine.run, ""), "")
                if engine is not None else snapshot.names.get(session, ""))
        match = MANAGER_SESSION_NAME.fullmatch(name)
        if match:
            sprint = match.group("sprint")
            yield "sprint", sprint
    if key.source == AGENT:
        labels = snapshot.journals.get(key.run) if key.run is not None else None
        label = labels.get(key.agent) if labels is not None else None
        yield "run", key.run[1] if labels is not None else UNATTRIBUTED
        yield "phase", phase_of(label) if label is not None else UNATTRIBUTED
        yield "aspect", DELIVERIES
    elif engine is not None:
        yield "run", engine.run
        yield "phase", engine.stage
        yield "aspect", DELIVERIES
    elif key.source == PING:
        yield "aspect", KEEPALIVE
    elif session is None:
        yield "aspect", UNATTRIBUTED
    elif session in questions:
        yield "aspect", QUESTIONS
    else:
        yield "aspect", MANAGERS if sprint is not None else OUTSIDE


def default_ping_log() -> Path | None:
    """The keepalive proxy's log file: `~/Library/Logs/claude-cache-proxy.log` on darwin, else None."""
    if sys.platform == "darwin":
        return Path.home() / "Library/Logs/claude-cache-proxy.log"
    return None


def session_profiles(events: Iterable[Event],
                     profiles: Mapping[str, str] | None = None) -> dict[str, str]:
    """Session id -> the account of its latest `SEEN` or `PROFILE` row; `GONE` forgets nothing."""
    found = dict(profiles) if profiles else {}
    for event in events:
        if event.kind not in (sessions.SEEN, sessions.PROFILE):
            continue
        session_id, profile = event.payload.get("session_id"), event.payload.get("profile")
        if isinstance(session_id, str) and isinstance(profile, str):
            found[session_id] = profile
    return found


def _deleted_sessions(event: Event) -> Iterator[str]:
    """The session ids a `project_question.deleted` record's `asked` facts name (it outlives the asked rows)."""
    facts = event.payload.get("asked") if event.kind == PROJECT_QUESTION_DELETED else None
    for fact in facts if isinstance(facts, list) else ():
        session_id = fact.get("session_id") if isinstance(fact, dict) else None
        if isinstance(session_id, str) and session_id:
            yield session_id


def question_sessions(events: Iterable[Event],
                      known: Mapping[str, str] | None = None) -> dict[str, str]:
    """Session id -> the profile of its latest `project_question.asked` row; other rows are ignored.

    A deleted thread's sessions, named by its deletion record, stay questions after the asked rows are gone: a session
    the fold has no profile for reads `UNATTRIBUTED` (the record keeps no profile), one it has keeps its profile.
    """
    found = dict(known) if known else {}
    for event in events:
        for session_id in _deleted_sessions(event):
            found.setdefault(session_id, UNATTRIBUTED)
        if event.kind != PROJECT_QUESTION_ASKED:
            continue
        session_id, profile = event.payload.get("session_id"), event.payload.get("profile")
        if isinstance(session_id, str) and session_id and isinstance(profile, str):
            found[session_id] = profile
    return found


def question_scopes(events: Iterable[Event],
                    known: Mapping[str, str] | None = None) -> dict[str, str]:
    """Session id -> the string project column of its latest `project_question.asked` row (`"*"` is All projects).

    A latest row with no project column (written before #2625) leaves the session with no scope; other rows are ignored.
    """
    found = dict(known) if known else {}
    for event in events:
        for session_id in _deleted_sessions(event):
            if isinstance(event.project, str) and event.project:
                found.setdefault(session_id, event.project)  # the deletion record keeps the scope its asked rows had
        if event.kind != PROJECT_QUESTION_ASKED:
            continue
        session_id = event.payload.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            continue
        if isinstance(event.project, str) and event.project:
            found[session_id] = event.project
        else:
            found.pop(session_id, None)
    return found


def phase_shares(snapshot: Snapshot, program: str, start: str, end: str
                 ) -> tuple[int, dict[str, float]]:
    """(summed tokens, percent share per phase) of `program`'s workflow agents from day `start` to `end`."""
    sums: dict[str, int] = {phase: 0 for phase in (*PHASES, OTHER, UNATTRIBUTED)}
    for key, tokens in snapshot.totals.items():
        if (key.source != AGENT or key.run is None or snapshot.programs.get(key.run) != program
                or not start <= key.day <= end):
            continue
        label = snapshot.journals.get(key.run, {}).get(key.agent)
        phase = phase_of(label) if label is not None else UNATTRIBUTED
        sums[phase] += tokens.input + tokens.cache_write + tokens.cache_read + tokens.output
    total = sum(sums.values())
    return total, {phase: 100 * count / total if total else 0.0 for phase, count in sums.items()}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spend", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check-shares", help="compare the phase shares with the measurement")
    check.add_argument("--projects", type=Path, action="append", metavar="DIR")
    check.add_argument("--from", dest="start", default="2026-11-09")
    check.add_argument("--to", dest="end", default="2026-11-16")
    check.add_argument("--tolerance", type=float, default=3.0)
    check.add_argument("--program", default=BATCH)
    try:
        args = parser.parse_args(argv)
        args.start = date.fromisoformat(args.start).isoformat()
        args.end = date.fromisoformat(args.end).isoformat()
        if args.start > args.end:
            parser.error("--from is after --to")
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    except ValueError as error:
        print(f"spend: {error}", file=sys.stderr)
        return 2
    reader = SpendReader()
    reader.read(args.projects or [Path.home() / ".claude/projects"], args.start)
    tokens, shares = phase_shares(reader.snapshot(), args.program, args.start, args.end)
    off = [phase for phase in PHASES
           if abs(shares[phase] - REFERENCE_BATCH_SHARES[phase]) > args.tolerance]
    print(json.dumps({"program": args.program, "from": args.start, "to": args.end,
                      "tokens": tokens,
                      "shares": {phase: round(share, 2) for phase, share in shares.items()},
                      "reference": REFERENCE_BATCH_SHARES, "off": off,
                      "tolerance": args.tolerance}, sort_keys=True))
    if tokens == 0:
        return 75
    return 1 if off else 0


if __name__ == "__main__":
    sys.exit(main())
