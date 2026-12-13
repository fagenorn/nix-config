"""The engine run history: one line per run end, kept 180 days.

Layout, under `~/.agents/state/engine/` (mode 0700):

    history.jsonl         one compact sorted-key JSON line per run end, appended and fsynced
    .history.jsonl.lock   the exclusive flock every append and prune of the history holds

A line has exactly `format`, `run`, `project`, `issue`, `end`, `need`, `ended` and `steps`, and `trials` when the run recorded
which trial switches were on (`engine_trials`; every run created since the record has it, a line of an older run has none and the
trial report reads it as every switch off): `trials` maps each switch to whether it was on, and `calibrated` when the run stored
independent review results (`held_findings.reached`): whether one of them says the `review-calibration` switch reached its
review (the results are swept with the run directory, the line is kept). The trial report also reads an
optional member `trial_arm`, `{"switch": <a switch of engine_trials.SWITCHES>, "arm": "trial" or "control"}`, which a run of
a trial's concurrent control would record (nothing here writes it yet, issue 2485): an issue whose lines record it is placed
by the record, whatever its `trials` say, and a line with another shape refuses the report. `end` is `done`, `fault` (the
run's walk raised a fault; `need` null) or the name of the stop the run reached, `need` the stop's need (null for done),
`ended` the instant the line was written, in UTC, and `steps` the per-step summaries `engine_ledger.fold` derives. A step has
`step`, `visit`, `outcome`, `wall_seconds`, `waits`, `tokens`, `spend_usd`, `account`, `role`, `turns`, `startup_seconds`
(the answering launch's own, stored on its `result_stored`, never derived from waits), `procedure` and `bounds` (the bounds
of its role in the revision that wrote the line, null for a step with no role). Every run appends a line of its own when it
ends: a child run too, and a run whose walk faults. A run that is continued and ends again appends a second line; no earlier
line is ever rewritten, so a run's last line is its complete one.

A line holds no environment value, no credential, no prompt and no reply: only names, counts, outcomes and times from the
ledger.

`prune_history` drops a line whose `ended` is more than `HISTORY_DAYS` days before `now` and keeps every other line byte for
byte, whatever it holds.

Run directories expire `RUN_KEEP_DAYS` days after their issue closes. `sweep_runs` runs when the engine starts: it asks the
tracker once per issue (an open issue never expires), skips an issue the tracker cannot read, and deletes nothing at all when
the tracker call fails. A run whose lock another process holds, or whose issue has a delivery being created, is skipped and
swept by a later start. A run is swept only under the tracker it was created under: `run.json` carries `tracker`
(`tracker_identity`), and a run with another identity is kept, so re-pointing a project's tracker never lets another
repository's issue of the same number expire a run; a run with none is kept. The forge answer must come from the host `GH_HOST` names (github.com by default)
and the read goes through the binding's `cli`. `forge_issue_reader` makes the same read and checks and answers an
`IssueReading` (the issue's `state`, open or closed, and `issue_digest` of its title and body) for the engine's moved-issue
rule (`engine_runs.moved`). A run is renamed under an exclusive run lock, so a reader holding the lock keeps it. Before a
finished run (done or stopped) is renamed, its complete history line (all eight members, `trials` too when the run recorded it) is appended if the history holds
none for it and the run ended within the history's 180 days, and a run whose line cannot be appended is kept. The tracker
budget (`SWEEP_SECONDS`) starts after the run directories are listed and read. A run is renamed to `.<run id>.expired` before
it is removed, so a removal that fails is finished by the next sweep. Two removals of the same directory at once both
succeed: a path the other already removed counts as removed, and each goes on until the directory is gone.
`.sweep-cursor.json` remembers the last issue asked per project so that a sweep cut short by its time budget resumes after
it."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import engine_ledger, engine_session, engine_stop, held_findings
from agent_tools.system import forge_api

HISTORY_FORMAT = 1
HISTORY_MEMBERS = ("format", "run", "project", "issue", "end", "need", "ended", "steps")
HISTORY_DAYS = 180
RUN_KEEP_DAYS = 14
SWEEP_SECONDS = 60


class TrackerError(Exception):
    """The forge call failed."""


class IssueUnreadable(Exception):
    """The forge answered, but not with a readable issue of this repository."""


Tracker = Callable[[int], datetime | None]


def engine_root() -> Path:
    return Path(os.environ["HOME"]) / ".agents/state/engine"


def history_path() -> Path:
    return engine_root() / "history.jsonl"


def _bounds_of(role: str | None) -> dict | None:
    """The bounds the installed revision holds for `role`, as the line records them; `None` for none."""
    found = engine_session.ROLE_BOUNDS.get(role) if role is not None else None
    return None if found is None else {"wall_seconds": found.wall_seconds, "turns": found.turns,
                                       "spend_usd": found.spend_usd}


def history_line(state: engine_ledger.RunState, ended: datetime, *, fault: bool = False,
                 calibrated: bool | None = None) -> dict:
    """The history line of a run that is done, or with `fault` of one that ended in a fault (its `engine-fault` stop
    included), or stopped; `ValueError` for any other run. Each step also records the bounds of its role. `calibrated`
    (`held_findings.reached`) is the line's `calibrated` member unless it is None."""
    if state.done:
        end, need = "done", None
    elif fault:
        end, need = "fault", None
    elif state.stop is not None:
        end, need = state.stop["name"], state.stop["need"]
    else:
        raise ValueError("a run that is neither done nor stopped has no history line")
    line = {"format": HISTORY_FORMAT, "run": state.run, "project": state.project,
            "issue": state.issue, "end": end, "need": need,
            "ended": ended.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "steps": [{**step, "bounds": _bounds_of(step["role"])} for step in state.steps]}
    if state.trials is not None:
        line["trials"] = dict(state.trials)
    if calibrated is not None:
        line["calibrated"] = calibrated
    return line


def record_history(run_dir: Path, clock: Callable[[], datetime], *, fault: bool = False) -> None:
    """Append the run's history line; a failure is one stderr line, never the delivery's result."""
    try:
        state = engine_ledger.fold(engine_ledger.read_run(run_dir),
                                   engine_ledger.replay(run_dir / "events.jsonl"),
                                   lambda pid, started: False)
        append_history(history_line(state, clock(), fault=fault, calibrated=held_findings.reached(run_dir)),
                       history_path())
    except Exception as error:
        sys.stderr.write(f"engine: the history line of run {run_dir.name} was not recorded: "
                         f"{type(error).__name__}: {' '.join(str(error).split())}\n")


def _locked(path: Path):
    return engine_stop.exclusive(path.parent / f".{path.name}.lock", os.O_RDWR | os.O_CREAT)


def append_history(line: Mapping, path: Path | None = None) -> None:
    """Append `line` as one compact line, after cutting a torn tail; fsynced under the lock."""
    path = history_path() if path is None else Path(path)
    data = json.dumps(line, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    engine_ledger.make_root(path.parent)
    with _locked(path):
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            engine_ledger._cut_torn_tail(descriptor)
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _load(line: bytes) -> object:
    """The JSON value of `line`, or None when it is not readable (a deeply nested one included)."""
    try:
        return json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None


def _expired(line: bytes, cutoff: datetime) -> bool:
    try:
        return parse_rfc3339_utc(_load(line)["ended"]) < cutoff  # type: ignore[index]
    except (ValueError, KeyError, TypeError):
        return False


def _recorded(run: str, path: Path) -> bool:
    """Whether the history holds a complete line (exactly the line members) for `run`."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return False
    return any(isinstance(loaded, dict) and set(HISTORY_MEMBERS) <= set(loaded) <= set(HISTORY_MEMBERS) | {"trials", "calibrated"}
               and loaded["run"] == run for loaded in map(_load, data.split(b"\n")))


def prune_history(now: datetime, path: Path | None = None) -> int:
    """Drop the lines older than `HISTORY_DAYS` days and any torn tail; return how many lines went."""
    path = history_path() if path is None else Path(path)
    if not path.exists():
        return 0
    cutoff = now - timedelta(days=HISTORY_DAYS)
    with _locked(path):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return 0
        *whole, tail = data.split(b"\n")
        kept = [part for part in whole if not _expired(part, cutoff)]
        dropped = len(whole) - len(kept)
        if dropped == 0 and not tail:
            return 0
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            os.fchmod(handle, 0o600)
            payload = b"".join(part + b"\n" for part in kept)
            view = memoryview(payload)
            while view:
                view = view[os.write(handle, view):]
            os.fsync(handle)
            os.close(handle)
            handle = -1
            os.replace(temporary, path)
        except BaseException:
            if handle >= 0:
                os.close(handle)
            Path(temporary).unlink(missing_ok=True)
            raise
        engine_ledger._fsync_path(path.parent)
        return dropped


def forge_host() -> str:
    """The GitHub host the CLI targets: `GH_HOST`, else github.com."""
    return (os.environ.get("GH_HOST") or "github.com").casefold()


def _read_issue(number: int, slug: str, cli: str, host: str) -> dict:
    """The forge's payload of issue `number` of `slug` on `host`, once it is the issue's own (`IssueUnreadable`
    otherwise, `TrackerError` for a forge failure)."""
    try:
        payload = forge_api.api_get(f"repos/{slug}/issues/{number}", allow=(404, 410), cli=cli)
    except forge_api.ForgeError as error:
        raise TrackerError(str(error)) from error
    if not isinstance(payload, dict):
        raise IssueUnreadable(f"#{number} has no readable payload")
    answered = payload.get("number")
    if isinstance(answered, bool) or not isinstance(answered, int) or answered != number:
        raise IssueUnreadable(f"#{number} answered as {answered!r}")
    if "pull_request" in payload:
        raise IssueUnreadable(f"#{number} is a pull request")
    url = payload.get("repository_url")
    try:
        served = (urlsplit(url).hostname or "").casefold() if isinstance(url, str) else ""
    except ValueError:
        served = ""
    if served not in (host, f"api.{host}"):
        raise IssueUnreadable(f"#{number} answered from host {served!r}, not {host}")
    home = url.split("/repos/", 1)[1] if isinstance(url, str) and "/repos/" in url else None
    if home is None or home.casefold() != slug.casefold():
        raise IssueUnreadable(f"#{number} answered from repository {home!r}, not {slug}")
    return payload


def forge_tracker(slug: str, cli: str = "gh", host: str = "github.com") -> Tracker:
    """A tracker reading issues of the GitHub repository `slug` on `host` through the CLI `cli`:
    the closed time, or None when open."""
    def closed_at(number: int) -> datetime | None:
        payload = _read_issue(number, slug, cli, host)
        state = payload.get("state")
        if state == "open":
            return None
        if state != "closed":
            raise IssueUnreadable(f"#{number} has state {state!r}")
        try:
            return parse_rfc3339_utc(payload.get("closed_at"))
        except ValueError as error:
            raise IssueUnreadable(f"#{number} has no readable closed_at: {error}") from error
    return closed_at


@dataclass(frozen=True)
class IssueReading:
    """What a run's issue looked like when it was read: its state and the digest of its title and body."""
    state: str
    digest: str


def issue_digest(title: str, body: str | None) -> str:
    """The first 16 hex characters of the sha256 of `title`, a newline and `body` (empty when it has none)."""
    return hashlib.sha256(f"{title}\n{body or ''}".encode("utf-8")).hexdigest()[:16]


def forge_issue_reader(slug: str, cli: str = "gh", host: str = "github.com") -> Callable[[int], IssueReading]:
    """A reader of issues of `slug` on `host` through `cli`, making the same read and identity checks as
    `forge_tracker`; a state other than open or closed, or a title or body that is no text, is unreadable."""
    def read(number: int) -> IssueReading:
        payload = _read_issue(number, slug, cli, host)
        state, title, body = payload.get("state"), payload.get("title"), payload.get("body")
        if state not in ("open", "closed"):
            raise IssueUnreadable(f"#{number} has state {state!r}")
        if not isinstance(title, str) or not (body is None or isinstance(body, str)):
            raise IssueUnreadable(f"#{number} has no readable title and body")
        return IssueReading(state, issue_digest(title, body))
    return read


def tracker_identity(binding: Mapping) -> str:
    """The identity a run records for the tracker its issue lives in: `github:<repo slug>`, with the
    host before the slug when `GH_HOST` names one other than github.com, or the kind."""
    kind, slug = binding.get("kind"), binding.get("repo_slug")
    if not isinstance(slug, str):
        return str(kind)
    host = forge_host()
    return f"{kind}:{slug.casefold()}" if host == "github.com" else f"{kind}:{host}/{slug.casefold()}"


def _github_cli(binding: Mapping, root: str | Path | None) -> str:
    """The binding's `cli`; one naming a path (it holds a `/`) is relative to the project `root`, as the contract
    resolves it, so it is made absolute there: the CLI runs in whatever directory the engine started in."""
    cli = binding["cli"]
    if root is not None and isinstance(cli, str) and "/" in cli:
        cli = str(Path(root) / cli)
    return cli


def _bound(binding: Mapping, root: str | Path | None, make: Callable):
    """`make(slug, cli, host)` for a github binding; any other kind answers a function failing on its first read."""
    kind = binding["kind"]
    if kind == "github":
        return make(binding["repo_slug"], _github_cli(binding, root), forge_host())

    def unsupported(number: int):
        raise TrackerError(f"tracker kind {kind} is not supported")
    return unsupported


def default_tracker(binding: Mapping, root: str | Path | None = None) -> Tracker:
    """The tracker of a project's tracker binding; a kind other than github fails on its first read."""
    return _bound(binding, root, forge_tracker)


def default_issue_reader(binding: Mapping, root: str | Path | None = None) -> Callable[[int], IssueReading]:
    """The issue reader of a project's tracker binding, as `default_tracker` is its tracker."""
    return _bound(binding, root, forge_issue_reader)


def cursor_path() -> Path:
    return engine_root() / "sweep-cursor.json"


def _read_cursor(cursor: Path) -> dict:
    try:
        loaded = json.loads(Path(cursor).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _update_cursor(cursor: Path, project: str, issue: int) -> None:
    """Set `project` to `issue` in the cursor file, keeping the other projects, under its lock."""
    cursor = Path(cursor)
    engine_ledger.make_root(cursor.parent)
    with _locked(cursor):
        entries = _read_cursor(cursor)
        entries[project] = issue
        payload = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        handle, temporary = tempfile.mkstemp(dir=cursor.parent, prefix=f".{cursor.name}.")
        try:
            os.fchmod(handle, 0o600)
            view = memoryview(payload)
            while view:
                view = view[os.write(handle, view):]
            os.fsync(handle)
            os.close(handle)
            handle = -1
            os.replace(temporary, cursor)
        except BaseException:
            if handle >= 0:
                os.close(handle)
            Path(temporary).unlink(missing_ok=True)
            raise


def _line(error: BaseException) -> str:
    return f"{type(error).__name__}: {' '.join(str(error).split())}"


def _remove(path: Path) -> bool:
    """Remove `path`, whoever else is removing it: a concurrent removal of the same directory may take any
    path first. A path it took counts as removed and the removal goes on until the directory is gone.
    Nothing is added under a renamed-aside run, so the loop ends. Any other failure, a path that cannot be
    examined or an entry that is not a directory included, is one stderr line and False."""
    try:
        while True:
            try:
                shutil.rmtree(path)
                return True
            except FileNotFoundError:
                try:
                    mode = path.lstat().st_mode
                except FileNotFoundError:
                    return True
                if not stat.S_ISDIR(mode):  # a link whose target vanished survives every attempt
                    raise NotADirectoryError(errno.ENOTDIR, "not a directory", str(path))
    except OSError as error:
        sys.stderr.write(f"engine: housekeeping could not remove {path}: {_line(error)}\n")
        return False


def _candidates(root: Path, entries: list[Path], project: str, tracker_id: str,
                skip_run: str | None) -> dict[int, list[Path]]:
    """The runs of `project` the sweep may delete, by issue; every other run, one with no `tracker` too, is kept."""
    found: dict[int, list[Path]] = {}
    for entry in entries:
        match = engine_ledger.RUN_ID_RE.match(entry.name)
        if match is None or entry.name == skip_run or not entry.is_dir():
            continue
        try:
            document = engine_ledger.read_run(entry)
        except engine_ledger.LedgerError:
            continue
        issue = document["issue"]
        if (document["project"] == project
                and document.get("tracker") == tracker_id
                and isinstance(issue, int)
                and not isinstance(issue, bool) and issue >= 1 and issue == int(match.group(1))):
            found.setdefault(issue, []).append(entry)
    return found


def _rotated(issues: list[int], after: object) -> list[int]:
    ordered = sorted(issues)
    if isinstance(after, int) and not isinstance(after, bool):
        return [n for n in ordered if n > after] + [n for n in ordered if n <= after]
    return ordered


def _record_end(run: Path, history: Path, now: datetime) -> None:
    """Append the history line of a finished `run` the history lacks; the caller holds its locks.

    A run that ended before the history's own cutoff is not recorded: the prune would drop it again."""
    state = engine_ledger.fold(engine_ledger.read_run(run),
                               engine_ledger.replay(run / "events.jsonl"), lambda pid, started: False)
    if not (state.done or state.stop is not None) or _recorded(state.run, history):
        return
    ends = ("run_done",) if state.done else ("stop_reached",)
    ended = [event["at"] for event in engine_ledger.replay(run / "events.jsonl")
             if event["event"] in ends][-1]
    when = parse_rfc3339_utc(ended)
    if when >= now - timedelta(days=HISTORY_DAYS):
        append_history(history_line(state, when, calibrated=held_findings.reached(run)), history)


def _delete(root: Path, issue: int, run: Path, history: Path, now: datetime,
            on_locked: Callable[[Path], None] | None) -> bool:
    """Rename `run` aside while holding its creation and run locks; False when it was kept.

    A lock another process holds, or a run that vanished, keeps it silently; any other failure
    keeps it and writes one stderr line naming the run."""
    descriptors = []
    try:
        try:
            creation = os.open(engine_ledger.creation_lock_path(root, issue),
                               os.O_RDWR | os.O_CREAT, 0o600)
            descriptors.append(creation)
            fcntl.flock(creation, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = os.open(run / "lock", os.O_RDWR | os.O_CREAT, 0o600)
            descriptors.append(held)
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(held, 0)  # no deliver holds it: the old holder document must not read as one
            if on_locked is not None:
                on_locked(run)
            try:
                _record_end(run, history, now)
            except Exception as error:
                sys.stderr.write(f"engine: housekeeping kept {run}, its history line was not "
                                 f"recorded: {_line(error)}\n")
                return False
            os.rename(run, root / f".{run.name}.expired")
        except (BlockingIOError, FileNotFoundError):
            return False
        except Exception as error:
            sys.stderr.write(f"engine: housekeeping kept {run}: {_line(error)}\n")
            return False
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
    return True


def sweep_runs(root: Path, *, project: str, tracker: Tracker, tracker_id: str, now: datetime,
               cursor: Path, history: Path | None = None, skip_run: str | None = None,
               monotonic: Callable[[], float] = time.monotonic,
               on_locked: Callable[[Path], None] | None = None) -> list[str]:
    """Delete the runs of `project` whose issue closed more than `RUN_KEEP_DAYS` days before `now`.

    Returns the deleted run ids, sorted. All tracker reads come before any deletion."""
    root = Path(root)
    history = history_path() if history is None else Path(history)
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    candidates = _candidates(root, entries, project, tracker_id, skip_run)
    order = _rotated(list(candidates), _read_cursor(cursor).get(project))
    start = monotonic()  # the tracker budget: listing and reading the runs above is not charged to it
    expired: list[int] = []
    asked = None
    for issue in order:
        if monotonic() >= start + SWEEP_SECONDS:
            break
        try:
            closed = tracker(issue)
        except TrackerError:
            return []
        except IssueUnreadable:
            asked = issue
            continue
        asked = issue
        if closed is not None and now - closed > timedelta(days=RUN_KEEP_DAYS):
            expired.append(issue)
    if asked is not None:
        _update_cursor(cursor, project, asked)
    for entry in entries:
        match = engine_ledger.RUN_ID_RE.match(entry.name[1:].removesuffix(".expired"))
        if entry.name.startswith(".") and entry.name.endswith(".expired") \
                and match is not None and entry.is_dir():
            _remove(entry)
    deleted = []
    for issue in sorted(expired):
        for run in candidates[issue]:
            if _delete(root, issue, run, history, now, on_locked) and _remove(root / f".{run.name}.expired"):
                deleted.append(run.name)
    return sorted(deleted)


def housekeep(*, project: str, run: str, clock: Callable[[], datetime],
              tracker: Callable[[], Tracker], identity: str) -> None:
    """Prune the history and sweep expired runs; a failure is one stderr line, never an exception."""
    try:
        now = clock()
    except Exception as error:
        sys.stderr.write("engine: housekeeping skipped the history prune and the run sweep: "
                         f"{_line(error)}\n")
        return
    try:
        prune_history(now)
    except Exception as error:
        sys.stderr.write(f"engine: housekeeping skipped the history prune: {_line(error)}\n")
    try:
        sweep_runs(engine_ledger.runs_root(), project=project, tracker=tracker(),
                   tracker_id=identity, now=now, cursor=cursor_path(), skip_run=run)
    except Exception as error:
        sys.stderr.write(f"engine: housekeeping skipped the run sweep: {_line(error)}\n")
