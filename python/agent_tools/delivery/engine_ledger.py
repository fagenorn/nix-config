"""The engine run ledger: one run is a directory, written append-only (#1511).

Layout, under `~/.agents/state/engine/runs/<run id>/` (mode 0700):

    run.json            the run's identity: exactly `RUN_MEMBERS`, plus `parent` (the id of the run that called
                        it) in a child run, plus `tracker` (the identity of the tracker its issue lives in)
                        when the run was created with one, plus `starter` (the id of the session that started a
                        root run) when the deliver process had one
    stack.json          a stacked issue's record `{blocker, run, branch, head}` (`stacked_branch`, issue 2176), copied
                        from the batch's `stacks/<issue>.json` into a new root run of a `--batch` child before it is
                        published, and never written again: a continued or reloaded run keeps it, on any entry; a run
                        created without the batch file has none
    procedure/          a byte copy of the entry procedure directory's `*.json`, `*.md`, `SHA256SUMS`
    procedure-<digest>/ the copy a migration replaced (`<digest>` hashes its `SHA256SUMS`); `.procedure-next/` stages a swap
    events.jsonl        one compact JSON event per line, appended and fsynced
    lock  the deliver process's exclusive flock and its {"pid","started"}; `read_holder` reads the document, no lock
    slots/slot-<i>.lock the run's agent slots, each an exclusive flock held while a session runs (`engine_slots`)
    stop-request   a pending stop request for the lock holder it names (engine_stop)
    results/<step>.<visit>.json  a step visit's stored result
    results/<step>.<visit>.event.json  the visit's `result_stored` event, staged before its result file
    sessions/<step>.<visit>.{system.md,prompt.md,json,resume.json,resume.prompt.md,denied.json,denied.prompt.md}
    sessions/<step>.<visit>.continue-<n>.{json,prompt.md}, .answered-<n>.answer
                        an agent step visit's launch files and raw result (`continue-<n>` is a continued run's launch
                        under attempt `n`; `answered-<n>.answer` is attempt `n`'s answer, stored before its
                        `session_answered`), created with the first one stored

The run id is `<issue>-<UTC start as %Y%m%dT%H%M%SZ>-<four [a-z0-9]>`. It orders only to the second, so `run.json` also
carries `sequence`: one above the greatest `sequence` among the issue's earlier runs, the order `find_runs` returns. The
caller serialises the creation of an issue's runs. `sequence` counts every run of the issue, child runs included, but
`find_runs` and `find_run` return root runs only (a run whose `run.json` has no `parent`). A run is assembled in
`<root>/.<run id>.tmp` and renamed into place, so a run directory is either complete or absent.

Every event has `event` (its type) and `at` (RFC3339 UTC); `EVENT_MEMBERS` lists, per type, the other members it always carries and `EVENT_OPTIONAL` the ones it may carry
besides. `result_stored` carries the visit's graded `outcome`. `transition_taken` carries `dropped` when its step's grader
dropped findings: the `<step>:<place>` of each and the criteria it named. `transition_taken` and `stop_reached` carry `named` when the transition's grader named restated
findings (a re-review finding that restates an earlier one, `engine_graders.restated`): each is `{finding, restates, file, summary}`, and a stop reached through a call carries
those of its child runs' stops. `stop_reached` may also carry `look` (issue 2169), the pictures or the reason a look stop shows: `{head, pictures}` (a non-empty list of
`{kind, path}`, each with the `id` of the shoot that took it, and optionally `before_ran`, the states the before run took a picture of, issue 2707) or `{head, reason}`, `head` a 40-hex commit id; the fold puts it on `RunState.stop`. It may carry `repeated` too, the integer `REPEAT_ENTRIES`, when the stop is
the third build entry in a row to reach the same owner-decision stop naming nothing new (`engine_rounds.repeated_stop`); no other value is accepted. `fault` is the one line of
the error that ended the walk, on the stop `engine-fault` (`record_fault`; the fold puts it on `RunState.stop`). `answerable: false` is carried when the procedure declares the stop not answerable (issue 2331); no other value is accepted. `retired` (issue 2607) is the reason (`closed`, `superseded` or `abandoned`) a run was retired by `run-retire`, on its `superseded` stop (need `nothing`); the fold puts it on `RunState.stop`. `echoes` (issue 2529) is the run id of the child run whose stop a call step's stop repeats (`engine_shell._walk`: the first child run of the call visit that did not end `done`); a stop reached alone carries none, and `owner_stops` counts an echo not at all.
`review_round` records the `findings` (a list of objects) of the round stop `stop` that the engine continued itself (`engine_rounds`). `run_continued` names the `step` a
continued run re-enters and, when it rewinds, the `visit` it rewinds to; one without a `step` is refused when read and when appended. It carries
`answer`, a non-empty string, when the owner's `engine deliver --answer` made the continue (`engine_rounds`), and `carry` `{step, child, seen}` when it carries the stopped child
run (`engine_carry`), and `grant` `{by}` (issue 2573), `by` one of `GRANTERS` (`lead` or `owner`), when the continue is a self-asserted grant that starts one landing fix round (`engine deliver --answer --grant`): any other shape is refused, and the fold derives `RunState.grants` again on every read, one `{by, stop, at}` per granted continue, `stop` the last `stop_reached` before it (`engine status` prints them; nothing is rewritten or invalidated). `stop_reached` carries `head`, the commit of the worktree the stop's last `again` step ran in (`engine_carry.stop_head`). `process_started` of an agent
step's first launch carries `answered: true` when the run's standing answer (`engine_rounds.standing_answer`) reached the brief it delivered; that of a step that names a
worktree carries `cwd`, the worktree's real path (append-only: a run recorded without it has no worktree to scan for strays, `engine_strays`). `answer_unread`
(`engine_rounds.record_unread`) names the `stop` whose answer no agent step read, and is appended just before the root run's next `stop_reached` or `run_done`. `process_stopped` (`engine_shell`) records that the tree of a step's process was ended (`engine_stop.end_tree`): the `step` and `visit`, the `cause` (`request`, `bound`, `signal`, `exit` or `stray`, one of `STOP_CAUSES`) and `ended`, the list of pids ended. It is appended once the tree is ended and before the visit's `stop_reached` or stored result, is append-only and nothing folds from it, and a resume decision reads past it (`last_decisive`); a ledger written before it has none. `procedure_migrated` (`engine_migrate`) is a swap's intent. `procedure_reentered` (`engine_migrate`) follows it when the migrated ledger no longer replays through the new copy: `from` and `to` are the same digests, `step` the step of the new copy the run re-enters at and `stood` the step it stood in (a different one when the new copy lacks it); every later replay starts at the latest one (`engine_core`). `engine_reloading` records the `from` and `to` fingerprints of the installed files (`engine_shell`): each maps a file name to its sha256, or null for a missing file. `run_reloaded` records, with the same `from` and `to` members, that the reloaded engine continued a run whose last stop was `engine-updated`: `from` is the fingerprint of the `engine_reloading` that led to the stop and `to` the continuing process's; the fold clears the run's `stop` on it as on `run_continued`. Both may carry `kept`, `{step, visit, minutes}` (a step id, a visit of at least 1 and whole minutes of at least 0): the command step that finished under the engine that started it, across the switch-on, and its result is kept (issue 2729); the fold sets `RunState.kept` from the latest of the two events that carries it, and `engine status` shows it as `kept`, null before one.
`run_started` records the `trials` a run was created under, a map of each trial switch to whether it was on (`engine_trials`); a run created with a record has it as its very first event, ahead of `issue_read`, a child run's included, and a run made before it has none. It is housekeeping (`NOT_DECISIVE`) and the history line's `trials` is read from it (`RunState.trials`).
`issue_read` records the `state` (open or closed) and the `digest` (16 lowercase hex characters, `engine_housekeeping.issue_digest`) of the issue's title and body as the call
that created a root run read them; it is that run's first event, appended to the staged directory before the run is published, and a root run created while the issue was
unreadable has none (`engine_runs.moved`). A `call` event records that a step started the child run `child` for item `index` of `items`. An agent step visit that hits a usage
limit or an API error, or gives no valid answer, is launched again in the same visit: `session_resuming` records each such launch (its `attempt`, 2 or more) and
`session_answered` the account the launcher answered for a launch whose process started. A continued run resumes an interrupted visit's recorded session in the same visit, so
that visit holds one `step_entered` and one `session_starting` however many launches it took, and its `session_resuming` attempts count on from the earlier ones.

Order rule: the `result_stored` event is first staged (written to a temporary file, fsynced, and renamed over any staged event a cut left), then a result file is written to a writer-owned temporary file (fsynced), then linked into place, which refuses a result that exists, before the event is appended; `append_event` refuses that event while the file is absent. A crash between the two leaves a result with no event, never an event naming no result.
A writer holds an exclusive `flock` on `results/` from its check that the result is absent until the result is linked, so two writers of one visit never interleave: the staged event is always the event of the writer whose result file was published. An append first cuts a write that was cut short back to the last newline, so a torn tail never joins the next event; the cut and the write run under an exclusive `flock` on `events.jsonl`.

The ledger holds no credential: `run.json` carries only the inputs its caller passes, plus the starting session id the shell
reads from `CLAUDE_CODE_SESSION_ID`."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shutil
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from agent_tools.canonical import parse_rfc3339_utc, reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.delivery import engine_stop
from agent_tools.delivery.procedure_terms import (
    BUILD_WAIT, ENGINE_FAULT, INPUT_RE, NAME_RE, NEEDS, NO_RECORD, ROLES, STAGES, VERIFY_UNRELATED, WAITS, WALKED_ON, _inside)
from agent_tools.project_contract import agent_platform

RUN_ID_RE = re.compile(r"^([1-9][0-9]*)-([0-9]{8}T[0-9]{6}Z)-([a-z0-9]{4})$")
TOKEN_RE = re.compile(r"^[a-z0-9]{4}$")
RUN_MEMBERS = ("host", "inputs", "issue", "platform_revision", "procedure", "project", "run", "sequence", "started")
PARENT_MEMBER = "parent"
STARTER_MEMBER = "starter"
OPTIONAL_RUN_MEMBERS = ("tracker", PARENT_MEMBER, STARTER_MEMBER)
TOKEN_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
TOKEN_COUNTS = frozenset(("input", "cache_write", "cache_read", "output"))
STOP_CAUSES = ("request", "bound", "signal", "exit", "stray")
# Events that record housekeeping, never a step's progress: a resume decision reads past them (`last_decisive`).
NOT_DECISIVE = frozenset(("procedure_migrated", "procedure_reentered", "process_stopped", "run_started"))


def last_decisive(events: Sequence[Mapping]) -> Mapping | None:
    """The last of `events` not in `NOT_DECISIVE` and not a `host-build` wait, or None."""
    return next((e for e in reversed(events) if e["event"] not in NOT_DECISIVE and e.get("wait") != BUILD_WAIT), None)


def unrelated_retry_due(events: Sequence[Mapping]) -> bool:
    """Whether the run stands at a `verify-unrelated` stop its engine continues itself once, so it asks no one.

    The retry is spent when the stop before that one (`WALKED_ON` aside) is `verify-unrelated` too and no answered
    `run_continued` came between them: any other stop in between, or an answer, starts a fresh retry."""
    last = last_decisive(events)
    if last is None or last["event"] != "stop_reached" or last["stop"] != VERIFY_UNRELATED:
        return False
    stops = [i for i, e in enumerate(events) if e["event"] == "stop_reached" and e["stop"] not in WALKED_ON]
    if len(stops) < 2 or events[stops[-2]]["stop"] != VERIFY_UNRELATED:
        return True
    return any(e["event"] == "run_continued" and e.get("answer") is not None for e in events[stops[-2]:stops[-1]])


GRANTERS = ("lead", "owner")  # who may give a landing grant (`run_continued.grant.by`)
REPEAT_ENTRIES = 3  # the build entries in a row at one stop that make it repeated (`stop_reached.repeated`)
HEAD_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
LOOK_HEAD_RE = re.compile(r"^[0-9a-f]{40}$")
PICTURE_ID_RE = re.compile(r"^[0-9a-f]{64}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{16}$")
DROPPED_FINDING_RE = re.compile(r"^[a-z][a-z0-9-]*:[1-9][0-9]*$")


class LedgerError(Exception):
    """A run or an event the ledger refuses."""


def _strict_load(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=reject_duplicate_keys,
                          parse_constant=reject_nonfinite_literal)
    except (OSError, ValueError, RecursionError) as error:
        raise LedgerError(f"cannot read {path.name}: {error}") from error


# What the code takes of each event type: the members every event of the type carries, which `validate_event`,
# `fold`, `reports` and the resume, round, migrate, run and tally readers take without a default, and the members a
# writer may add (`OPTIONAL_BY_CODE`). A table whose members of a type differ from `READ_BY_CODE`, or that lacks an
# optional member or a type listed here, is refused when loaded.
READ_BY_CODE: Mapping[str, frozenset[str]] = {kind: frozenset(read.split()) for kind, read in {
    "step_entered": "step visit stage",
    "session_starting": "step visit session role account",
    "process_started": "step visit pid started",
    "process_stopped": "step visit cause ended",
    "session_resuming": "step visit session attempt",
    "session_answered": "step visit session attempt account",
    "result_stored": "step visit result wall_seconds turns tokens spend_usd",
    "outcome_graded": "step visit outcome",
    "transition_taken": "step visit outcome to",
    "wait_started": "wait until",
    "wait_ended": "wait",
    "stop_reached": "step stop need",
    "call": "step visit child index items",
    "keep_alive_ran": "step visit attempt verdict",
    "run_continued": "step",
    "procedure_migrated": "from to changed",
    "procedure_reentered": "from to step stood",
    "engine_reloading": "from to",
    "run_reloaded": "from to",
    "review_round": "stop findings",
    "issue_read": "state digest",
    "answer_unread": "stop",
    "run_done": "",
    "run_started": "trials",
}.items()}
OPTIONAL_BY_CODE: Mapping[str, frozenset[str]] = {kind: frozenset(written.split()) for kind, written in {
    "result_stored": "outcome startup_seconds",
    "transition_taken": "dropped named",
    "process_started": "answered cwd",
    "stop_reached": "named look head repeated fault answerable echoes retired",
    "run_continued": "visit answer carry grant",
    "engine_reloading": "kept",
    "run_reloaded": "kept",
}.items()}


def _member_lists(table: object, label: str) -> dict[str, frozenset[str]]:
    if not isinstance(table, dict):
        raise LedgerError(f"{label} is not an object")
    lists: dict[str, frozenset[str]] = {}
    for kind, value in table.items():
        if not INPUT_RE.fullmatch(kind):
            raise LedgerError(f"{label}: {kind!r} is not an event type name")
        if (not isinstance(value, list) or not all(isinstance(item, str) and item for item in value)
                or len(set(value)) != len(value)):
            raise LedgerError(f"{label}: {kind} members are distinct non-empty strings")
        lists[kind] = frozenset(value)
    return lists


def load_events(path: Path, needed: Mapping[str, frozenset[str]], written: Mapping[str, frozenset[str]]
                ) -> tuple[dict[str, frozenset[str]], dict[str, frozenset[str]]]:
    """The event table in `path` as (required members, optional members) per event type.

    The file is `{"members": {type: [member]}, "optional": {type: [member]}}`. A file that cannot be
    read, repeats a key, lacks or adds a top-level member, names an `optional` type absent from
    `members`, lists an optional member that is also required, lacks an event type of `needed`, differs
    from `needed` in the required members of a type, or lacks an optional member of `written` is a
    `LedgerError`: no shape is defaulted."""
    document = _strict_load(path)
    if not isinstance(document, dict) or set(document) != {"members", "optional"}:
        raise LedgerError(f"{path.name} does not have exactly the members and optional tables")
    members = _member_lists(document["members"], "members")
    optional = _member_lists(document["optional"], "optional")
    for kind, extra in optional.items():
        if kind not in members:
            raise LedgerError(f"optional: {kind} is not an event type in members")
        if extra & members[kind]:
            raise LedgerError(f"optional: {kind} lists a required member as optional")
    for kind, read in needed.items():
        if kind not in members:
            raise LedgerError(f"members: the event type {kind} is missing")
        if members[kind] != read:
            raise LedgerError(f"members: {kind} lacks {sorted(read - members[kind])} and adds {sorted(members[kind] - read)}")
    for kind, put in written.items():
        if not put <= optional.get(kind, frozenset()):
            raise LedgerError(f"optional: {kind} lacks {sorted(put - optional.get(kind, frozenset()))}")
    return members, optional


# Per event type, the members besides `event` and `at` (`EVENT_MEMBERS`) and the ones it may also carry
# (`EVENT_OPTIONAL`), read from the shipped file at import.
EVENT_MEMBERS, EVENT_OPTIONAL = load_events(Path(__file__).with_name("ledger_events.json"), READ_BY_CODE, OPTIONAL_BY_CODE)


def runs_root() -> Path:
    return agent_platform.engine_runs_root()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    if _is_int(value):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _is_name(value: object) -> bool:
    return isinstance(value, str) and value != ""


def make_run_id(issue: int, started: datetime, token: str) -> str:
    if not _is_int(issue) or issue < 1:
        raise LedgerError("issue must be an integer of at least 1")
    if not isinstance(started, datetime) or started.tzinfo is None or started.utcoffset() is None:
        raise LedgerError("start time must be timezone-aware")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise LedgerError("token must be four characters of [a-z0-9]")
    return f"{issue}-{started.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{token}"


def _fsync_path(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_file(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view):]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def make_root(root: Path) -> None:
    """Create `root` and every missing ancestor, fsyncing the parent of each new directory."""
    missing = []
    probe = root
    while not probe.exists():
        missing.append(probe)
        probe = probe.parent
    for directory in reversed(missing):
        try:
            os.mkdir(directory)
        except FileExistsError:
            pass
        _fsync_path(directory)
        _fsync_path(directory.parent)


def _check_inputs(inputs: Mapping[str, str | int]) -> None:
    if not isinstance(inputs, Mapping):
        raise LedgerError("inputs must be a mapping")
    for key, value in inputs.items():
        if not isinstance(key, str) or not INPUT_RE.fullmatch(key):
            raise LedgerError(f"input name {key!r} is not a run input name")
        if not (isinstance(value, str) or _is_int(value)):
            raise LedgerError(f"input {key} must be a string or an integer")


def copy_procedures(procedures_dir: Path, copied: Path) -> None:
    os.mkdir(copied, 0o700)
    sources = sorted((entry for entry in procedures_dir.iterdir()
                      if entry.suffix in (".json", ".md")
                      and _inside(procedures_dir, entry.name) is not None),
                     key=lambda entry: entry.name)
    lines = []
    for source in sources:
        data = source.read_bytes()
        _write_file(copied / source.name, data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {source.name}\n")
    _write_file(copied / "SHA256SUMS", "".join(lines).encode("utf-8"))
    _fsync_path(copied)
    _fsync_path(copied.parent)


def create_run(*, project: str, issue: int, procedure: str, procedures_dir: Path,
               platform_revision: str, host: str, inputs: Mapping[str, str | int],
               now: datetime, token: str | None = None, root: Path | None = None,
               tracker: str | None = None, before_publish: Callable[[Path], None] | None = None,
               parent: str | None = None, starter: str | None = None,
               trials: Mapping[str, bool] | None = None) -> Path:
    """Create the run directory and return its path; a `before_publish(staged)` raise leaves no run.

    With `parent` (a run id) the run is a child: its `run.json` also names the parent. With `trials` (each trial
    switch and whether it is on) the run's first event is the `run_started` that records them."""
    for label, value in (("project", project), ("platform_revision", platform_revision), ("host", host)):
        if not _is_name(value):
            raise LedgerError(f"{label} must be a non-empty string")
    if not isinstance(procedure, str) or not NAME_RE.fullmatch(procedure):
        raise LedgerError("procedure is not a procedure name")
    procedures_dir = Path(procedures_dir)
    if _inside(procedures_dir, f"{procedure}.json") is None:
        raise LedgerError(f"no procedure file {procedure}.json in the procedure directory")
    _check_inputs(inputs)
    if starter is not None and not _is_name(starter):
        raise LedgerError("starter must be a non-empty string")
    if parent is not None and not (isinstance(parent, str) and RUN_ID_RE.fullmatch(parent)):
        raise LedgerError("parent is not a run id")
    if token is None:
        token = "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(4))
    run_id = make_run_id(issue, now, token)
    started = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    root = runs_root() if root is None else Path(root)
    make_root(root)
    final = root / run_id
    if os.path.lexists(final):
        raise LedgerError(f"run {run_id} already exists")
    sequence = 1 + max((document["sequence"] for _, document in _issue_runs(root, issue)), default=0)
    temporary = root / f".{run_id}.tmp"
    os.mkdir(temporary, 0o700)
    try:
        os.chmod(temporary, 0o700)
        document = {"host": host, "inputs": dict(inputs), "issue": issue,
                    "platform_revision": platform_revision, "procedure": procedure,
                    "project": project, "run": run_id, "sequence": sequence,
                    "started": started}
        if parent is not None:
            document[PARENT_MEMBER] = parent
        if tracker is not None:
            document["tracker"] = tracker
        if starter is not None:
            document[STARTER_MEMBER] = starter
        _write_file(temporary / "run.json", _compact(document).encode("utf-8"))
        copied = temporary / "procedure"
        copy_procedures(procedures_dir, copied)
        first = b"" if trials is None else _compact(validate_event(
            {"event": "run_started", "at": started, "trials": dict(trials)})).encode("utf-8")
        _write_file(temporary / "events.jsonl", first)
        os.mkdir(temporary / "results", 0o700)
        if before_publish is not None:
            before_publish(temporary)
        for directory in (copied, temporary / "results", temporary):
            _fsync_path(directory)
        os.rename(temporary, final)
        _fsync_path(root)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return final


def read_run(run_dir: Path) -> dict:
    document = _strict_load(Path(run_dir) / "run.json")
    if (not isinstance(document, dict) or not set(RUN_MEMBERS) <= set(document)
            or not set(document) <= set(RUN_MEMBERS + OPTIONAL_RUN_MEMBERS)):
        raise LedgerError("run.json does not have exactly the run members")
    if PARENT_MEMBER in document and not (
            isinstance(document[PARENT_MEMBER], str)
            and RUN_ID_RE.fullmatch(document[PARENT_MEMBER])):
        raise LedgerError("run.json parent is not a run id")
    if "tracker" in document and not (isinstance(document["tracker"], str) and document["tracker"]):
        raise LedgerError("run.json tracker is not a non-empty string")
    if STARTER_MEMBER in document and not _is_name(document[STARTER_MEMBER]):
        raise LedgerError("run.json starter is not a non-empty string")
    if not isinstance(document["project"], str):
        raise LedgerError("run.json project is not a string")
    if not _is_int(document["sequence"]) or document["sequence"] < 1:
        raise LedgerError("run.json sequence is not an integer of at least 1")
    if document["run"] != Path(run_dir).name:
        raise LedgerError("run.json run is not the name of its run directory")
    return document


def creation_lock_path(root: Path, issue: int) -> Path:
    return Path(root) / f".{issue}.deliver.lock"


def _issue_runs(root: Path, issue: int) -> list[tuple[Path, dict]]:
    """Every run directory of `issue` under `root` with its `run.json`; it writes nothing."""
    root = Path(root)
    if not root.is_dir():
        return []
    found = []
    for entry in root.iterdir():
        match = RUN_ID_RE.match(entry.name)
        if match is None or match.group(1) != str(issue) or not entry.is_dir():
            continue
        try:
            document = read_run(entry)
        except LedgerError:
            if not entry.exists():
                continue  # renamed away by a housekeeping sweep after the listing
            raise
        if document["issue"] == issue:
            found.append((entry, document))
    return found


def find_runs(root: Path, issue: int, project: str | None) -> list[Path]:
    """Every root run directory of `issue` under `root`, oldest first (`sequence`, then name); it writes nothing.

    A child run (its `run.json` has a `parent`) is not returned. With no `project`, runs of several projects
    are a `LedgerError`."""
    found = [(entry, document) for entry, document in _issue_runs(root, issue)
             if PARENT_MEMBER not in document
             and (project is None or document["project"] == project)]
    projects = sorted({document["project"] for _, document in found})
    if project is None and len(projects) > 1:
        raise LedgerError(f"runs of issue {issue} belong to several projects: "
                          + ", ".join(projects) + "; pass --project")
    found.sort(key=lambda pair: (pair[1]["sequence"], pair[0].name))
    return [entry for entry, _ in found]


def find_run(root: Path, issue: int, project: str | None) -> Path | None:
    """The newest run directory of `issue` under `root`, or None; it writes nothing."""
    runs = find_runs(root, issue, project)
    return runs[-1] if runs else None


def _instant(value: object, label: str) -> None:
    try:
        parse_rfc3339_utc(value)  # type: ignore[arg-type]
    except ValueError as error:
        raise LedgerError(f"{label} is not an RFC3339 instant") from error


def _is_dropped(one: object) -> bool:
    """One entry of a `transition_taken`'s `dropped`: a `<step>:<place>` finding and the criteria it named."""
    return (isinstance(one, dict) and set(one) == {"finding", "criteria"}
            and isinstance(one["finding"], str) and DROPPED_FINDING_RE.fullmatch(one["finding"]) is not None
            and isinstance(one["criteria"], list) and bool(one["criteria"])
            and all(isinstance(c, str) and c for c in one["criteria"]))


def _is_named(one: object) -> bool:
    """One entry of a `named`: a re-review finding, the earlier finding it restates, and its file and summary; or a
    failure a verify round repeats and the round whose fix addressed it, `{finding, restates}` alone."""
    if isinstance(one, dict) and set(one) == {"finding", "restates"}:
        return all(isinstance(one[k], str) and one[k] for k in ("finding", "restates"))
    return (isinstance(one, dict) and set(one) == {"finding", "restates", "file", "summary"}
            and all(isinstance(one[k], str) and DROPPED_FINDING_RE.fullmatch(one[k]) is not None
                    for k in ("finding", "restates"))
            and isinstance(one["file"], str) and isinstance(one["summary"], str))


def _is_picture(one: object) -> bool:
    """A look picture: `{kind, path}` non-empty strings, an optional `unchanged: true` (issue 2546) and an optional `id`,
    the 64-hex sha256 of its bytes the shoot recorded (issue 2707)."""
    return (isinstance(one, dict) and {"kind", "path"} <= set(one) <= {"kind", "path", "unchanged", "id"}
            and all(isinstance(one[k], str) and one[k] for k in ("kind", "path")) and one.get("unchanged", True) is True
            and ("id" not in one or (isinstance(one["id"], str) and bool(PICTURE_ID_RE.fullmatch(one["id"])))))


def _is_repeat(value: object) -> bool:
    """A look's `repeat` (issue 2546): `{from: a 40-hex head, why: a non-empty string, changed: such a string or null}`."""
    return (isinstance(value, dict) and set(value) == {"from", "why", "changed"}
            and isinstance(value["from"], str) and bool(LOOK_HEAD_RE.fullmatch(value["from"]))
            and all(isinstance(value[k], str) and value[k] for k in ("why", "changed") if k == "why" or value[k] is not None))


def _is_look(value: object) -> bool:
    """A `stop_reached.look` (issue 2169): `{head, pictures}` with a non-empty list of pictures and an optional `repeat`,
    or `{head, reason}` with a non-empty string, `head` a full 40-hex commit id, and nothing else."""
    if not isinstance(value, dict) or not isinstance(value.get("head"), str) \
            or not LOOK_HEAD_RE.fullmatch(value["head"]):
        return False
    if set(value) == {"head", "reason"}:
        return isinstance(value["reason"], str) and bool(value["reason"])
    return ({"head", "pictures"} <= set(value) <= {"head", "pictures", "repeat", "before_ran"}
            and isinstance(value["pictures"], list) and bool(value["pictures"])
            and isinstance(ran := value.get("before_ran", []), list) and all(isinstance(one, str) and one for one in ran)
            and all(_is_picture(one) for one in value["pictures"])
            and ("repeat" not in value or _is_repeat(value["repeat"])))


def _check_member(event: Mapping[str, object], key: str) -> None:
    value = event[key]
    kind = event["event"]
    if key == "event":
        return
    if key in ("at", "started"):
        _instant(value, key)
    elif key == "until":
        if value is not None:
            _instant(value, key)
    elif key in ("step", "stood"):
        if not isinstance(value, str) or not NAME_RE.fullmatch(value):
            raise LedgerError(f"{key} is not a step id")
    elif key == "claim":
        if not _is_int(value) or value < 1:  # type: ignore[operator]
            raise LedgerError("claim must be an integer of at least 1")
    elif key in ("visit", "attempt", "pid"):
        if not _is_int(value) or value < 1:  # type: ignore[operator]
            raise LedgerError(f"{key} must be an integer of at least 1")
    elif key in ("child", "echoes"):
        if not isinstance(value, str) or not RUN_ID_RE.fullmatch(value):
            raise LedgerError(f"{key} is not a run id")
    elif key == "index":
        if not _is_int(value) or value < 0:  # type: ignore[operator]
            raise LedgerError("index must be a non-negative integer")
    elif key == "items":
        if not _is_int(value) or value < 1:  # type: ignore[operator]
            raise LedgerError("items must be an integer of at least 1")
    elif key == "turns":
        if not _is_int(value) or value < 0:  # type: ignore[operator]
            raise LedgerError("turns must be a non-negative integer")
    elif key in ("wall_seconds", "spend_usd", "startup_seconds"):
        if not _is_number(value) or value < 0:  # type: ignore[operator]
            raise LedgerError(f"{key} must be a finite non-negative number")
    elif key == "tokens":
        if not isinstance(value, dict) or set(value) != TOKEN_COUNTS \
                or not all(_is_int(count) and count >= 0 for count in value.values()):
            raise LedgerError("tokens must hold exactly the four non-negative counts")
    elif key == "dropped":
        if not isinstance(value, list) or not value or not all(_is_dropped(one) for one in value):
            raise LedgerError("dropped must be a non-empty list of findings and their criteria")
    elif key == "named":
        if not isinstance(value, list) or not value or not all(_is_named(one) for one in value):
            raise LedgerError("named must be a non-empty list of restated findings")
    elif key == "look":
        if not _is_look(value):
            raise LedgerError("look must be {head, pictures} or {head, reason}")
    elif key == "repeated":
        if not _is_int(value) or value != REPEAT_ENTRIES:
            raise LedgerError("repeated is the repeat count")
    elif key == "retired":
        if value not in ("closed", "superseded", "abandoned"):
            raise LedgerError("retired is closed, superseded or abandoned")
    elif key == "answerable":
        if value is not False:
            raise LedgerError("answerable is only false")
    elif key == "cause":
        if value not in STOP_CAUSES:
            raise LedgerError("cause is not a stop cause")
    elif key == "ended":
        if not isinstance(value, list) or not all(_is_int(one) and one >= 1 for one in value):  # type: ignore[operator]
            raise LedgerError("ended must be a list of pids")
    elif key == "answer":
        if not isinstance(value, str) or not value:
            raise LedgerError("answer must be a non-empty string")
    elif key == "grant":
        if not (isinstance(value, dict) and set(value) == {"by"} and value["by"] in GRANTERS):
            raise LedgerError("grant must be {by: lead|owner}")
    elif key == "carry":
        if not (isinstance(value, dict) and set(value) == {"step", "child", "seen"} and type(value["seen"]) is int
                and value["seen"] >= 0 and all(isinstance(value[k], str) and rx.fullmatch(value[k])
                                               for k, rx in (("step", NAME_RE), ("child", RUN_ID_RE)))):
            raise LedgerError("carry must be {step, child, seen}: a step id, a run id and an event count")
    elif key == "cwd":
        if not isinstance(value, str) or not os.path.isabs(value):
            raise LedgerError("cwd must be an absolute path")
    elif key == "answered":
        if value is not True:
            raise LedgerError("answered must be true")
    elif key == "findings":
        if not isinstance(value, list) or not all(isinstance(one, dict) for one in value):
            raise LedgerError("findings must be a list of objects")
    elif key == "state":
        if value not in ("open", "closed"):
            raise LedgerError("state must be open or closed")
    elif key == "digest":
        if not isinstance(value, str) or not DIGEST_RE.fullmatch(value):
            raise LedgerError("digest must be 16 lowercase hex characters")
    elif key == "trials":
        if not (isinstance(value, dict) and all(NAME_RE.fullmatch(name) and type(on) is bool
                                                for name, on in value.items())):
            raise LedgerError("trials must map each trial switch name to a boolean")
    elif key == "kept":
        if not (isinstance(value, dict) and set(value) == {"step", "visit", "minutes"}
                and isinstance(value["step"], str) and NAME_RE.fullmatch(value["step"])
                and _is_int(value["visit"]) and value["visit"] >= 1 and _is_int(value["minutes"]) and value["minutes"] >= 0):
            raise LedgerError("kept must be {step, visit, minutes}: a step id, a visit of at least 1 and whole minutes")
    elif kind in ("engine_reloading", "run_reloaded") and key in ("from", "to"):
        if not (isinstance(value, dict) and all(digest is None or (isinstance(digest, str) and re.fullmatch(
                r"[0-9a-f]{64}", digest)) for digest in value.values())):
            raise LedgerError(f"{key} is not a fingerprint of installed files")
    elif kind in ("procedure_migrated", "procedure_reentered") and key in ("from", "to"):
        if not (isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)):
            raise LedgerError(f"{key} is not a sha256 digest")
    elif key == "changed":
        if not (isinstance(value, list) and all(isinstance(one, str) and re.fullmatch(r"[a-z][a-z0-9-]*/[a-z][a-z0-9-]*", one) for one in value)):
            raise LedgerError("changed is not a list of <procedure>/<step>")
    elif key == "head":
        if not isinstance(value, str) or not HEAD_RE.fullmatch(value):
            raise LedgerError("head is not a full lowercase hex commit id")
    elif key == "stage":
        if value not in STAGES:
            raise LedgerError("stage is not a stage")
    elif key == "role":
        if value not in ROLES:
            raise LedgerError("role is not a role")
    elif key == "need":
        if value not in NEEDS:
            raise LedgerError("need is not a need")
    elif key == "wait":
        if value not in WAITS:
            raise LedgerError("wait is not a wait")
    elif key == "result":
        if value != f"results/{event['step']}.{event['visit']}.json":
            raise LedgerError("result must name results/<step>.<visit>.json")
    elif not _is_name(value):
        raise LedgerError(f"{key} of {kind} must be a non-empty string")


def validate_event(event: object) -> dict:
    """Check an event's shape and return it; `LedgerError` on any defect."""
    if not isinstance(event, Mapping) or not all(isinstance(key, str) for key in event):
        raise LedgerError("an event is an object")
    kind = event.get("event")
    if not isinstance(kind, str) or kind not in EVENT_MEMBERS:
        raise LedgerError("unknown event type")
    required = EVENT_MEMBERS[kind] | {"event", "at"}
    allowed = required | EVENT_OPTIONAL.get(kind, frozenset())
    if not required <= set(event) <= allowed:
        raise LedgerError(f"{kind} does not have exactly its members")
    # `step` and `visit` are checked before `result`, which is derived from them.
    for key in sorted(event, key=lambda name: name == "result"):
        _check_member(event, key)
    if kind == "call" and event["index"] >= event["items"]:  # type: ignore[operator]
        raise LedgerError("call index must be below items")
    return dict(event)


def _cut_torn_tail(descriptor: int) -> None:
    """Cut the file back to its last newline, dropping a write that was cut short."""
    end = os.fstat(descriptor).st_size
    if end == 0 or os.pread(descriptor, 1, end - 1) == b"\n":
        return
    keep = 0
    position = end
    while position > 0:
        start = max(0, position - 65536)
        chunk = os.pread(descriptor, position - start, start)
        found = chunk.rfind(b"\n")
        if found >= 0:
            keep = start + found + 1
            break
        position = start
    os.ftruncate(descriptor, keep)
    os.fsync(descriptor)


def _append_line(events_path: Path, line: bytes) -> None:
    try:
        descriptor = os.open(events_path, os.O_RDWR | os.O_APPEND)
    except FileNotFoundError as error:
        raise LedgerError(f"{events_path.name} is absent") from error
    try:
        # One writer at a time: the cut and the write are a unit, so a second
        # writer's stale cut offset can never erase a first writer's event.
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        _cut_torn_tail(descriptor)
        view = memoryview(line)
        while view:
            view = view[os.write(descriptor, view):]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def append_event(run_dir: Path, event: Mapping[str, object]) -> None:
    run_dir = Path(run_dir)
    checked = validate_event(event)
    if checked["event"] == "result_stored" and not (run_dir / str(checked["result"])).is_file():
        raise LedgerError("result_stored names a result file that is not stored")
    _append_line(run_dir / "events.jsonl", _compact(checked).encode("utf-8"))


def record_fault(run_dir: Path, error: BaseException) -> None:
    """End the run at the stop `engine-fault` (need `retry`), `fault` the error's one line, at the step the ledger last
    entered or took a transition from (`deliver` when none); nothing when the run is done or stopped for another reason."""
    events = replay(Path(run_dir) / "events.jsonl")
    last = last_decisive(events)
    if last is not None and (last["event"] == "run_done"
                             or (last["event"] == "stop_reached" and last["stop"] != ENGINE_FAULT)):
        return
    entered = next((e for e in reversed(events) if e["event"] in ("step_entered", "transition_taken")), None)
    owned = getattr(error, "fault_at", None)  # `(run_dir, step)`: the group member of this run that raised
    step = owned[1] if owned and Path(owned[0]) == Path(run_dir) else entered["step"] if entered else "deliver"
    append_event(run_dir, {"event": "stop_reached", "at": now(), "step": step,
                           "stop": ENGINE_FAULT, "need": "retry",
                           "fault": " ".join(str(error).split()) or type(error).__name__})


def _atomically(path: Path, data: bytes, place: Callable[[Path, Path], None]) -> None:
    """Write `data` beside `path`, `place` it there, and fsync the directory; the temporary file never stays."""
    token = "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(8))
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{token}.tmp")
    try:
        _write_file(temporary, data)
        place(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    _fsync_path(path.parent)


def _link(temporary: Path, path: Path) -> None:
    try:
        os.link(temporary, path)
    except FileExistsError as error:
        raise LedgerError(f"{path.name} is already stored") from error


def _publish(path: Path, data: bytes) -> None:
    """Publish `data` at `path` atomically, refusing a destination that exists."""
    _atomically(path, data, _link)


def _write_result(path: Path, document: object) -> None:
    """Publish `document` at `path` atomically, refusing a destination that exists."""
    _publish(path, _compact(document).encode("utf-8"))


def staged_path(run_dir: Path, step: str, visit: int) -> Path:
    return Path(run_dir) / "results" / f"{step}.{visit}.event.json"


def _write_staged(path: Path, event: Mapping[str, object]) -> None:
    """Replace `path` with the compact `event`, atomically: a cut leaves the old file or the new one."""
    _atomically(path, _compact(event).encode("utf-8"), os.replace)


def staged_event(run_dir: Path, step: str, visit: int) -> dict | None:
    """The `result_stored` event staged for the visit, None when none is staged; `LedgerError` for a file
    that cannot be read or that is not the visit's own event."""
    path = staged_path(run_dir, step, visit)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise LedgerError(f"{path.name} is not readable: {error}") from error
    try:
        event = parse_event_line(data.rstrip(b"\n"))
    except LedgerError as error:
        raise LedgerError(f"{path.name}: {error}") from error
    if (event["event"], event.get("step"), event.get("visit"), event.get("result")) != (
            "result_stored", step, visit, f"results/{step}.{visit}.json"):
        raise LedgerError(f"{path.name} is not the result_stored event of {step} visit {visit}")
    return event


def _results_lock(run_dir: Path):
    """An exclusive `flock` on the run's `results/` directory, held from a writer's absence check to its publish."""
    return engine_stop.exclusive(Path(run_dir) / "results")


def store_result(run_dir: Path, *, step: str, visit: int, result: object, at: str,
                 wall_seconds: float, turns: int, tokens: Mapping[str, int],
                 spend_usd: float,
                 outcome: str | None = None, startup_seconds: float | None = None,
                 adopt: bool = False) -> Path:
    """Stage the step visit's `result_stored` event, write its result file, then append the event.

    `outcome` and `startup_seconds` are in the event only when given. With `adopt` a result file already
    published for the visit (a killed engine's, never recorded) is kept as it is and only the event is appended."""
    run_dir = Path(run_dir)
    relative = f"results/{step}.{visit}.json"
    optional = {key: value for key, value in (("outcome", outcome),
                                              ("startup_seconds", startup_seconds))
                if value is not None}
    event = validate_event({"event": "result_stored", "at": at, "step": step, "visit": visit,
                            "result": relative, "wall_seconds": wall_seconds, "turns": turns,
                            "tokens": dict(tokens), "spend_usd": spend_usd, **optional})
    path = run_dir / relative
    if not adopt:
        with _results_lock(run_dir):
            if os.path.lexists(path):
                raise LedgerError(f"{relative} is already stored")
            _write_staged(staged_path(run_dir, step, visit), event)
            _write_result(path, result)
    append_event(run_dir, event)
    return path


SESSION_FILE_RE = re.compile(
    r"[a-z][a-z0-9-]*\.[1-9][0-9]*\."
    r"(json|system\.md|prompt\.md|resume\.json|resume\.prompt\.md|denied\.json|denied\.prompt\.md"
    r"|continue-[1-9][0-9]*\.json|continue-[1-9][0-9]*\.prompt\.md|answered-[1-9][0-9]*\.answer"
    r"|problem-[1-9][0-9]*\.posted)")


def store_session_file(run_dir: Path, name: str, data: bytes) -> Path:
    """Write `sessions/<name>` once, creating `sessions/` (mode 0700) with the first."""
    run_dir = Path(run_dir)
    if not isinstance(name, str) or not SESSION_FILE_RE.fullmatch(name):
        raise LedgerError(f"{name!r} is not a session file name")
    directory = run_dir / "sessions"
    try:
        os.mkdir(directory, 0o700)
    except FileExistsError:
        pass
    else:
        _fsync_path(directory)
        _fsync_path(run_dir)
    path = directory / name
    if os.path.lexists(path):
        raise LedgerError(f"sessions/{name} is already stored")
    _publish(path, data)
    return path


def replay(events_path: Path) -> list[dict]:
    """The validated events of an event file, in order.

    A last segment with no newline is a write cut short and is dropped whatever it holds. A
    kept line that is not strict JSON or not a valid event is a `LedgerError` naming its line."""
    events_path = Path(events_path)
    try:
        data = events_path.read_bytes()
    except OSError as error:
        raise LedgerError(f"cannot read {events_path.name}: {error}") from error
    events = []
    for number, part in enumerate(data.split(b"\n")[:-1], start=1):
        try:
            events.append(parse_event_line(part))
        except LedgerError as error:
            raise LedgerError(f"{events_path.name} line {number}: {error}") from error
    return events


def parse_event_line(line: bytes) -> dict:
    """The validated event of one complete line, without its newline; `LedgerError` on any defect."""
    try:
        loaded = json.loads(line.decode("utf-8"), object_pairs_hook=reject_duplicate_keys,
                            parse_constant=reject_nonfinite_literal)
    except ValueError as error:
        raise LedgerError(str(error)) from error
    return validate_event(loaded)


HOLDER_FILE = "lock"


def read_holder(run_dir: Path) -> dict | None:
    """The `{"pid","started"}` the deliver process wrote in the run's `lock`, read with no flock.

    None when the file is absent, unreadable, not strict JSON or not that shape (a housekeeping
    holder leaves it empty)."""
    try:
        loaded = json.loads((Path(run_dir) / HOLDER_FILE).read_bytes().decode("utf-8"),
                            object_pairs_hook=reject_duplicate_keys,
                            parse_constant=reject_nonfinite_literal)
        pid, started = loaded["pid"], loaded["started"]
        if type(pid) is not int or pid < 1 or not isinstance(started, str):
            return None
        parse_rfc3339_utc(started)
    except (OSError, ValueError, RecursionError, LedgerError, KeyError, TypeError):
        return None
    return {"pid": pid, "started": started}


def lock_holder(run_dir: Path) -> dict | None:
    """The `{"pid", "started"}` of the process holding `run_dir/lock`, or None (never creates it)."""
    try:
        descriptor = os.open(Path(run_dir) / HOLDER_FILE, os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            try:  # a holder that wrote no document (a housekeeping sweep) is no deliver process
                with os.fdopen(os.dup(descriptor), encoding="utf-8") as handle:
                    document = json.load(handle)
                return {"pid": document["pid"], "started": document["started"]}
            except (ValueError, KeyError, TypeError):
                return None
        return None
    finally:
        os.close(descriptor)


def take_run_lock(run_dir: Path, at: str) -> int:
    descriptor = os.open(run_dir / HOLDER_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(descriptor, 0)
        os.write(descriptor, json.dumps({"pid": os.getpid(), "started": at},
                                        sort_keys=True, separators=(",", ":")).encode("utf-8"))
        os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def lock_creation(issue: int) -> int:
    root = runs_root()
    make_root(root)
    descriptor = os.open(creation_lock_path(root, issue), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def release(held: list[int]) -> None:
    while held:
        os.close(held.pop())


@dataclass(frozen=True)
class RunState:
    """What a run's recorded events say it is doing; the console reads it too."""

    run: str
    project: str
    issue: int
    stage: str | None
    step: str | None
    wait: dict | None
    stop: dict | None
    done: bool
    last_event: str | None
    process: dict | None
    alive: bool
    steps: tuple[dict, ...] = field(default=(), hash=False)
    engine: dict | None = None
    engine_alive: bool = False
    fanout: dict | None = None
    sessions: tuple[str, ...] = field(default=(), hash=False)
    answer_unread: str | None = None  # the stop whose answer no agent step read, until the next answered continue
    grants: tuple[dict, ...] = field(default=(), hash=False)  # one {by, stop, at} per granted continue (issue 2573)
    kept: dict | None = None  # the {step, visit, minutes} of the latest reload event that kept a round (issue 2729)
    starter: str | None = None  # the session that started the run (`run.json`), read by the console; not in `as_json`
    trials: Mapping[str, bool] | None = None  # the trial switches its `run_started` recorded, None before it; not in `as_json`
    delivery_reruns: tuple = field(default=(), hash=False)  # the console's `DeliveryRerun`s of the run; not in `as_json`
    tests_measured: bool | None = None  # the console's reading of the run's latest `prove` result (issue 2139); not in `as_json`
    tests_reason: str | None = None  # why it measured nothing, when `tests_measured` is false; not in `as_json`
    tracker: str | None = None  # the tracker identity of the run's issue, set by the console poll; not in `as_json`
    started_at: str | None = None  # the `started` of the run's latest `process_started`, kept once its result is stored; not in `as_json`
    decided_at: str | None = None  # the `at` of the run's last decisive event (not `NOT_DECISIVE`, not a host build wait); not in `as_json`
    gone_ms: int | None = None  # the console clock (epoch ms) at the first poll that read the run with no engine and no recorded end, until it reads otherwise; not in `as_json`

    def as_json(self) -> dict:
        return {"run": self.run, "project": self.project, "issue": self.issue,
                "stage": self.stage, "step": self.step, "wait": self.wait,
                "stop": self.stop, "done": self.done, "last_event": self.last_event,
                "process": self.process, "alive": self.alive, "engine": self.engine,
                "engine_alive": self.engine_alive, "fanout": self.fanout,
                "answer_unread": self.answer_unread, "grants": list(self.grants), "kept": self.kept}


def fold(run: Mapping[str, object], events: Sequence[Mapping[str, object]],
         alive: Callable[[int, str], bool], holder: Mapping[str, object] | None = None) -> RunState:
    """Derive a run's state from its events in one pass; no file, clock or process.

    `process` is the last one with no stored result, `alive` its probe's answer, whatever the stop or done state;
    `steps` is one per visit; `engine` is the `lock`'s deliver process (`holder`); `sessions` are in first-seen order;
    `answer_unread` is the stop of an `answer_unread` that no later answered `run_continued` follows, else None.
    """
    stage = step = last_event = fanout = started_at = decided_at = None
    wait = stop = None
    open_processes: dict[tuple[str, int], dict] = {}
    done = False
    entries: dict[tuple[str, int], dict] = {}
    graded: set[tuple[str, int]] = set()
    current: tuple[str, int] | None = None
    open_waits: list[tuple[dict, str]] = []
    sessions: list[str] = []
    answer_unread = None
    trials = None
    grants: list[dict] = []
    kept = None
    last_stop: str | None = None

    def close_waits(at: str, kind: str | None) -> None:
        """Close the first open wait of `kind`, or every open wait when `kind` is None."""
        for pair in list(open_waits):
            summary, started = pair
            if kind is None or summary["wait"] == kind:
                summary["seconds"] = (parse_rfc3339_utc(at) - parse_rfc3339_utc(started)).total_seconds()
                open_waits.remove(pair)
                if kind is not None:
                    return

    for event in events:
        kind = event["event"]
        last_event = event["at"]
        if kind not in NOT_DECISIVE and event.get("wait") != BUILD_WAIT:
            decided_at = event["at"]
            if stop and stop["name"] == ENGINE_FAULT:
                stop = None  # an engine fault is walked on: the next decisive event ends it
        visit = (event["step"], event["visit"]) if "visit" in event else None
        if kind in ("step_entered", "transition_taken") and visit not in entries:
            entries[visit] = {"step": visit[0], "visit": visit[1], "outcome": None,
                              "wall_seconds": None, "waits": [], "tokens": None,
                              "spend_usd": None, "account": None, "role": None, "turns": None,
                              "startup_seconds": None, "procedure": run.get("procedure")}
            current = visit
        if kind in ("session_starting", "session_resuming", "session_answered") and event["session"] not in sessions:
            sessions.append(event["session"])
        if kind == "step_entered":
            stage, step = event["stage"], event["step"]
            fanout = None
        elif kind == "call":
            fanout = {"task": event["index"] + 1, "tasks": event["items"]}
        elif kind in ("session_starting", "session_answered") and visit in entries:
            entries[visit]["account"] = event["account"]  # the last launch's answer wins
            if kind == "session_starting":
                entries[visit]["role"] = event["role"]
        elif kind == "outcome_graded" and visit in entries:
            entries[visit]["outcome"] = event["outcome"]
            graded.add(visit)
        elif kind == "transition_taken" and visit not in graded:
            entries[visit]["outcome"] = event["outcome"]
        elif kind == "wait_started":
            wait = {"wait": event["wait"], "since": event["at"], "until": event["until"]}
            if current is not None:
                summary = {"wait": event["wait"], "seconds": None}
                entries[current]["waits"].append(summary)
                open_waits.append((summary, event["at"]))
        elif kind == "wait_ended":
            close_waits(event["at"], event["wait"])
            if wait is not None and wait["wait"] == event["wait"]:
                wait = None
        elif kind == "stop_reached":
            last_stop = event["stop"]
            stop = {"name": event["stop"], "need": event["need"],
                    **{k: event[k] for k in ("look", "fault", "retired") if k in event},
                    **({"answerable": False} if "answerable" in event else {})}
        elif kind == "answer_unread":
            answer_unread = event["stop"]
        elif kind == "run_continued":
            wait = stop = None
            if "grant" in event:
                grants.append({"by": event["grant"]["by"], "stop": last_stop, "at": event["at"]})
            if "answer" in event:
                answer_unread = None
            close_waits(event["at"], None)
        elif kind == "run_reloaded":
            stop = None
            kept = event.get("kept", kept)
        elif kind == "engine_reloading":
            kept = event.get("kept", kept)
        elif kind == "run_done":
            done = True
        elif kind == "run_started":
            trials = dict(event["trials"])
        elif kind == "process_started":
            key = (event["step"], event["visit"])
            started_at = event["started"]
            open_processes.pop(key, None)
            open_processes[key] = {"pid": event["pid"], "started": event["started"],
                                   "step": event["step"], "visit": event["visit"]}
        elif kind == "result_stored":
            open_processes.pop((event["step"], event["visit"]), None)
            if visit in entries:
                entries[visit].update(wall_seconds=event["wall_seconds"],
                                      tokens=dict(event["tokens"]), spend_usd=event["spend_usd"],
                                      turns=event["turns"],
                                      startup_seconds=event.get("startup_seconds"))
    process = list(open_processes.values())[-1] if open_processes else None
    running = alive(process["pid"], process["started"]) if process is not None else False
    engine = ({"pid": holder["pid"], "started": holder["started"]} if holder is not None else None)
    engine_running = alive(engine["pid"], engine["started"]) if engine else False  # type: ignore[arg-type]
    return RunState(run=run["run"], project=run["project"], issue=run["issue"],  # type: ignore[arg-type]
                    stage=stage, step=step, wait=wait, stop=stop, done=done,
                    last_event=last_event, process=process, alive=running,
                    steps=tuple(entries.values()), engine=engine,
                    engine_alive=engine_running, fanout=fanout,
                    sessions=tuple(sessions), answer_unread=answer_unread, grants=tuple(grants), kept=kept,
                    starter=run.get(STARTER_MEMBER), trials=trials,  # type: ignore[arg-type]
                    started_at=started_at, decided_at=decided_at)


def read_state(state: RunState, events: Sequence[Mapping], locked: bool = True) -> RunState:
    """What `engine status` and the console show: no live holder and no end reads `no-record`; an `engine-fault` stop
    is hidden only by a live holder that `started` strictly after it (a retry), never the faulting process's own; so is a first
    `verify-unrelated` stop under a live holder (`unrelated_retry_due`), which continues it itself.
    Not `locked` (no process holds the run's lock) reads no live holder, whatever pid the lock document names."""
    state = state if locked else replace(state, engine_alive=False)
    stop = state.stop
    if stop is None and not state.done and not state.engine_alive:
        return replace(state, stop={"name": NO_RECORD, "need": "retry"})
    if state.engine_alive and unrelated_retry_due(events):
        return replace(state, stop=None)  # a first `verify-unrelated` stop is no stop while its engine continues it
    if stop and stop["name"] == ENGINE_FAULT and state.engine_alive:
        at = next(e["at"] for e in reversed(events) if e["event"] == "stop_reached")
        if parse_rfc3339_utc(state.engine["started"]) > parse_rfc3339_utc(at):  # type: ignore[index]
            return replace(state, stop=None)
    return state


def process_alive(pid: int, started: str) -> bool:
    """Whether `pid` names a live process (`started` is kept for a later check)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def reports(run_dir: Path, load: Callable[[Path], dict], seen: set[str] | None = None) -> list[str]:
    """The `report` string of each stored result of the run and of the runs its `call` events name, in ledger order.

    A string already listed is not listed again: a re-entered step reports the same wait twice."""
    seen = set() if seen is None else seen
    seen.add(run_dir.name)
    found: list[str] = []
    for event in replay(run_dir / "events.jsonl"):
        if event["event"] == "call" and event["child"] not in seen:
            found += [r for r in reports(runs_root() / event["child"], load, seen) if r not in found]
        elif event["event"] == "result_stored":
            try:
                report = load(run_dir / event["result"]).get("report")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(report, str) and report.strip() and report.strip() not in found:
                found.append(report.strip())
    return found
