"""The eleven-m5 watcher's reactive oMLX restart: trigger, episode, gaps, restart state, records and alert.

`step` runs once per `omlx-memory-watch sample` when `--restart-command` is given. The figure is the
fresh census's unowned bytes plus the reading's compressor bytes. A sample over the trigger adds one to
the streak; a sample at or under it ends the episode; a sample without a fresh census holds the streak and
keeps the episode. A streak whose last fresh over sample is more than 15 minutes old (`STALE_AFTER`) is
zeroed by the next sample (so is one whose time cannot be compared with the sample's, a UTC offset on one
and none on the other), so a stale reading never triggers a restart. `hold_since_at` is the time of the first
sample this rule saw: a state written by an older watcher gains it on its first sample, and the day check
anchors on it, never on `since_at`. An attempt is due once the streak
reaches the sample count and the episode has not already restarted oMLX. Available memory under the room, or a restart less than the minimum gap
ago (measured from when the gate returned), defers the attempt; otherwise the gate `<command> --reactive`
runs: exit 0 restarted, 75 deferred (the reason is in its last `oMLX: restart deferred (...)` line),
anything else failed. A restarted or interrupted outcome ends the episode and alerts once; a deferred or
failed one is only recorded, and the next due sample tries again.

The state is `DIR/omlx-restart.json`, apart from the watcher's own state. It is saved with the attempt
before the gate runs, so a run stopped after the gate may have signalled becomes an `interrupted`
outcome and never signals twice; its cooldown starts at the later of the recovering sample and the
gate's start plus its timeout, never at the gate's start. The whole step holds `DIR/omlx-restart.lock`,
so overlapping samples take turns. The caller's `persist` saves the sample itself right after the attempt
is saved (or, with no attempt, before any record is appended), so a record never outlives a lost sample
line. The outcome, the episode and its record and alert are saved in one
replace (the outbox); the record goes to `DIR/omlx-restarts.jsonl` (one line per attempt, skipped when
the file already ends with it), then the alert is delivered and the entry dropped. An alert that is not sent
stays in the outbox and is retried on the next sample.

The state also records when deferring began (`deferring_since_at`, the first deferred outcome of a run of
deferrals) and the deferral reasons with their counts. A restarted or interrupted outcome, or an episode
that ends (the figure back at or under the trigger), clears them, `card_raised` and any `card` entry still
in the outbox (a card the forge has not taken is not raised once its episode is over). A deferred outcome
that finds the clock `CARD_AFTER` (24 hours) or more old while `card_raised` is false queues one `card`
outbox entry naming the span, the reasons with their counts and the last figures, and sets `card_raised`.
`step`'s `raise_card(text)` sends it, returning whether the card was raised; an entry not raised stays in
the outbox and is retried on the next sample. Without a `raise_card` the entry is dropped with one stderr line.
"""

import fcntl
import json
import os
import signal
import subprocess
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

GIB = 1024**3
PROG = "omlx-memory-watch"
RESTART_STATE_NAME = "omlx-restart.json"
RESTARTS_NAME = "omlx-restarts.jsonl"
LOCK_NAME = "omlx-restart.lock"
GATE_TIMEOUT_SECONDS = 120
REAP_SECONDS = 5
STALE_AFTER = timedelta(minutes=15)
CARD_AFTER = timedelta(hours=24)
CARD_KIND = "card"
MAX_REASONS = 20
DEFERRED_PREFIX = "oMLX: restart deferred ("
ALERT_KIND = "omlx_restarted"
SEE = "See hosts/darwin/eleven-m5/README.md, Reactive restart."


@dataclass(frozen=True)
class Limits:
    command: str
    trigger_bytes: int
    samples: int
    room_bytes: int
    min_interval: timedelta


@dataclass(frozen=True)
class Gate:
    outcome: str
    reason: str


def figure(census: dict | None, reading: dict) -> int | None:
    """Unowned plus compressor bytes, or None without a fresh census."""
    if census is None:
        return None
    return census["unowned_bytes"] + reading["compressor_bytes"]


def _deferral(stderr: str) -> str:
    fallback = "omlx-restart deferred"
    lines = [line for line in (stderr or "").splitlines() if line.startswith(DEFERRED_PREFIX)]
    if not lines:
        return fallback
    end = lines[-1].rfind(")")
    reason = lines[-1][len(DEFERRED_PREFIX):end].strip() if end >= len(DEFERRED_PREFIX) else ""
    return reason or fallback


def run_gate(argv: list[str], timeout: float) -> Gate:
    """Run the restart command in its own session; a gate past `timeout` is killed with its whole group."""
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True)
    except OSError as error:
        return Gate("failed", f"omlx-restart could not run ({type(error).__name__})")
    try:
        _, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # gone, or only zombies left (macOS)
            pass
        try:
            proc.communicate(timeout=REAP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        return Gate("failed", "omlx-restart timed out")
    if proc.returncode == 0:
        return Gate("restarted", "omlx-restart restarted oMLX")
    if proc.returncode == 75:
        return Gate("deferred", _deferral(stderr))
    return Gate("failed", f"omlx-restart exited {proc.returncode}")


def _save(path: Path, document: dict) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(json.dumps(document, indent=2) + "\n")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _defaults(now: datetime) -> dict:
    return {
        "since_at": now.isoformat(), "hold_since_at": now.isoformat(), "limits": None, "streak": 0, "streak_at": None, "episode_done": False,
        "last_restart_at": None, "attempt": None, "outbox": [],
        "deferring_since_at": None, "card_raised": False, "deferral_reasons": {},
    }


def _load(path: Path, now: datetime) -> dict:
    try:
        text = path.read_text()
    except FileNotFoundError:
        return _defaults(now)
    found = json.loads(text)
    if not isinstance(found, dict):
        raise ValueError("the restart state is not an object")
    document = {**_defaults(now), **found}
    if not (isinstance(document["streak"], int) and isinstance(document["episode_done"], bool)
            and isinstance(document["outbox"], list) and isinstance(document["since_at"], str)
            and isinstance(document["card_raised"], bool) and isinstance(document["deferral_reasons"], dict)
            and (document["attempt"] is None or isinstance(document["attempt"], dict))):
        raise ValueError("the restart state has a wrong field")
    if document["last_restart_at"] is not None:
        datetime.fromisoformat(document["last_restart_at"])
    if document["streak_at"] is not None:
        datetime.fromisoformat(document["streak_at"])
    datetime.fromisoformat(document["hold_since_at"])
    if document["deferring_since_at"] is not None:
        datetime.fromisoformat(document["deferring_since_at"])
    for entry in document["outbox"]:
        if not isinstance(entry, dict):
            raise ValueError("the restart state has an outbox entry that is not an object")
        if entry.get("kind") == CARD_KIND:
            entry["text"]
        else:
            entry["record"]["id"], entry["alert"], entry["recorded"], entry["logged"]
    if document["attempt"] is not None:
        document["attempt"]["id"], document["attempt"]["at"], document["attempt"]["started_at"]
    return document


def _gib(value: int) -> str:
    return f"{value / GIB:.1f}"


def _figures_text(facts: dict, limits: Limits) -> str:
    return (
        f"unowned plus compressor {_gib(facts['figure_bytes'])} GiB stayed over {limits.trigger_bytes / GIB:g} GiB "
        f"for {facts['streak']} samples (unowned {_gib(facts['unowned_bytes'])} GiB, "
        f"compressor {_gib(facts['compressor_bytes'])} GiB, available {_gib(facts['available_bytes'])} GiB). {SEE}")


def _alert(host: str, outcome: str, facts: dict, limits: Limits) -> str | None:
    if outcome == "restarted":
        return f"{host}: oMLX was restarted while it served no request: {_figures_text(facts, limits)}"
    if outcome == "interrupted":
        return (f"{host}: oMLX may have been restarted: the watcher stopped during its restart attempt at "
                f"{facts['at']}: {_figures_text(facts, limits)}")
    return None


_FACT_KEYS = ("id", "at", "available_bytes", "unowned_bytes", "compressor_bytes", "figure_bytes", "streak")


def _queue(document: dict, facts: dict, outcome: str, reason: str, host: str, limits: Limits) -> None:
    record = {
        "id": facts["id"], "at": facts["at"], "outcome": outcome, "reason": reason,
        **{key: facts[key] for key in _FACT_KEYS[2:]},
    }
    document["outbox"].append(
        {"record": record, "alert": _alert(host, outcome, facts, limits), "recorded": False, "logged": False})


def _clear_deferring(document: dict) -> None:
    """End the deferral run: its clock, reasons and any card the forge has not taken, which no longer applies."""
    document["outbox"] = [entry for entry in document["outbox"] if entry.get("kind") != CARD_KIND]
    document["deferring_since_at"] = None
    document["card_raised"] = False
    document["deferral_reasons"] = {}


def _span_text(span: timedelta) -> str:
    return f"{span.total_seconds() / 3600:.1f} hours"


def _card_text(document: dict, facts: dict, host: str, limits: Limits, span: timedelta) -> str:
    reasons = ", ".join(f"{reason} x{count}" for reason, count in document["deferral_reasons"].items())
    return (
        f"{host}: the reactive oMLX restart has been deferred since {document['deferring_since_at']} "
        f"({_span_text(span)}). Reasons: {reasons}. Last figures: {_figures_text(facts, limits)}")


def _track_deferral(document: dict, facts: dict, reason: str, host: str, limits: Limits, now: datetime) -> None:
    """Count one deferred outcome; queue the one card once the deferrals reach `CARD_AFTER`."""
    since = document["deferring_since_at"]
    try:
        span = now - datetime.fromisoformat(since) if since is not None else None
    except TypeError:
        span = None
    if span is None:
        # The first deferral of a run, or a clock whose time cannot be compared with this sample's.
        document["deferring_since_at"] = now.isoformat()
        document["deferral_reasons"] = {}
        span = timedelta(0)
    reasons = document["deferral_reasons"]
    key = reason if reason in reasons or len(reasons) < MAX_REASONS else "other reasons"
    reasons[key] = reasons.get(key, 0) + 1
    if span >= CARD_AFTER and not document["card_raised"]:
        document["card_raised"] = True
        document["outbox"].append({"kind": CARD_KIND, "text": _card_text(document, facts, host, limits, span)})


def _interrupt(document: dict, host: str, limits: Limits, now: datetime) -> None:
    attempt = document["attempt"]
    facts = {key: attempt[key] for key in _FACT_KEYS}
    _queue(document, facts, "interrupted", "the watcher stopped during the restart attempt", host, limits)
    _clear_deferring(document)
    document["episode_done"] = True
    # The signal came after the gate began and, from a gate that stopped with the watcher, before its own
    # timeout; this sample began after the stop. The later of the two bounds the signal from above.
    began = datetime.fromisoformat(attempt["started_at"])
    document["last_restart_at"] = max(now, began + timedelta(seconds=GATE_TIMEOUT_SECONDS)).isoformat()
    document["attempt"] = None


def _ends_with(path: Path, data: bytes) -> bool:
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            if size < len(data):
                return False
            handle.seek(size - len(data))
            return handle.read() == data
    except FileNotFoundError:
        return False


def _append_record(path: Path, record: dict) -> bool:
    """Append `record` unless the file already ends with it (a flush that stopped before it was marked)."""
    data = (json.dumps(record) + "\n").encode()
    if _ends_with(path, data):
        return False
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(descriptor, data)
    finally:
        os.close(descriptor)
    return True


def _log_line(record: dict) -> str:
    return (
        f"{record['at']} omlx_restart outcome={record['outcome']} available_gib={_gib(record['available_bytes'])} "
        f"unowned_gib={_gib(record['unowned_bytes'])} compressor_gib={_gib(record['compressor_bytes'])} "
        f"reason={json.dumps(record['reason'])}")


def _flush(
    directory: Path, document: dict, deliver: Callable[[str, str, bool], str],
    raise_card: Callable[[str], bool] | None = None,
) -> bool:
    path = directory / RESTART_STATE_NAME
    failed = False
    for entry in list(document["outbox"]):
        if entry.get("kind") == CARD_KIND:
            if raise_card is None:
                print(f"{PROG}: no card is raised for a day of deferred restarts (no card repository)", file=sys.stderr)
            elif not raise_card(entry["text"]):
                failed = True  # the card stays queued and is tried again, but this sample did not deliver it
                continue
            document["outbox"].remove(entry)
            _save(path, document)
            continue
        if not entry["recorded"]:
            if _append_record(directory / RESTARTS_NAME, entry["record"]):
                print(_log_line(entry["record"]), flush=True)
            entry["recorded"] = True
            _save(path, document)
        if entry["alert"] is not None and deliver(ALERT_KIND, entry["alert"], entry["logged"]) == "failed":
            entry["logged"] = True
            failed = True
        else:
            document["outbox"].remove(entry)
        _save(path, document)
    return failed


def _stale(held: str | None, now: datetime) -> bool:
    """True when the last over sample is unknown, older than `STALE_AFTER`, or cannot be compared with `now`
    (one time has a UTC offset and the other has none)."""
    if held is None:
        return True
    try:
        return now - datetime.fromisoformat(held) > STALE_AFTER
    except TypeError:
        return True


def _fold(document: dict, value: int | None, now: datetime, limits: Limits) -> None:
    if document["streak"] and _stale(document["streak_at"], now):
        document["streak"] = 0
    if value is None:
        return
    if value <= limits.trigger_bytes:
        document["streak"] = 0
        document["episode_done"] = False
        _clear_deferring(document)
    else:
        document["streak"] += 1
        document["streak_at"] = now.isoformat()


def _limits_document(limits: Limits) -> dict:
    return {
        "trigger_bytes": limits.trigger_bytes, "samples": limits.samples, "room_bytes": limits.room_bytes,
        "min_interval_seconds": int(limits.min_interval.total_seconds()),
    }


def _deferral_reason(document: dict, reading: dict, now: datetime, limits: Limits, elapsed) -> str | None:
    if reading["available_bytes"] < limits.room_bytes:
        return (f"available {_gib(reading['available_bytes'])} GiB is under the "
                f"{limits.room_bytes / GIB:g} GiB restart room")
    if document["last_restart_at"] is not None:
        since = now + elapsed() - datetime.fromisoformat(document["last_restart_at"])
        if since < limits.min_interval:
            return (f"the last reactive restart was {round(since.total_seconds() / 60)} minutes ago, "
                    f"under {limits.min_interval.total_seconds() / 60:g}")
    return None


def _attempt(directory, document, facts, reading, now, limits, elapsed, gate, persist) -> None:
    path = directory / RESTART_STATE_NAME
    host = reading["host"]
    reason = _deferral_reason(document, reading, now, limits, elapsed)
    if reason is not None:
        _queue(document, facts, "deferred", reason, host, limits)
        _track_deferral(document, facts, reason, host, limits, now)
        return
    document["attempt"] = {**facts, "started_at": (now + elapsed()).isoformat()}
    _save(path, document)
    persist()
    found = gate([limits.command, "--reactive"])
    document["attempt"] = None
    if found.outcome == "restarted":
        document["episode_done"] = True
        document["last_restart_at"] = (now + elapsed()).isoformat()
        _clear_deferring(document)
    _queue(document, facts, found.outcome, found.reason, host, limits)
    if found.outcome == "deferred":
        _track_deferral(document, facts, found.reason, host, limits, now)


def step(
    directory: Path,
    census: dict | None,
    reading: dict,
    now: datetime,
    limits: Limits,
    *,
    elapsed: Callable[[], timedelta],
    gate: Callable[[list[str]], Gate],
    deliver: Callable[[str, str, bool], str],
    persist: Callable[[], None],
    raise_card: Callable[[str], bool] | None = None,
) -> bool:
    """Fold one sample into the restart state, attempt a due restart and send its alert; True when one was not sent.

    The state is read, the gate run and the outcome saved under one lock, so overlapping samples take turns.
    `persist` makes the sample recoverable; it is called once, after the attempt is saved and before the gate
    runs, or else after the outcome is saved and before its record is appended."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(directory / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return _step(directory, census, reading, now, limits, elapsed, gate, deliver, persist, raise_card)
    finally:
        os.close(descriptor)


def _step(directory, census, reading, now, limits, elapsed, gate, deliver, persist, raise_card=None) -> bool:
    path = directory / RESTART_STATE_NAME
    try:
        document = _load(path, now)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"{PROG}: the restart state is unreadable ({type(error).__name__}); "
              "no reactive restart this sample", file=sys.stderr)
        return True
    persisted = []

    def persist_once() -> None:
        if not persisted:
            persisted.append(True)
            persist()

    if document["attempt"] is not None:
        _interrupt(document, reading["host"], limits, now)
        _save(path, document)
    document["limits"] = _limits_document(limits)
    value = figure(census, reading)
    _fold(document, value, now, limits)
    if value is not None and document["streak"] >= limits.samples and not document["episode_done"]:
        facts = {
            "id": uuid.uuid4().hex, "at": now.isoformat(), "available_bytes": reading["available_bytes"],
            "unowned_bytes": census["unowned_bytes"], "compressor_bytes": reading["compressor_bytes"],
            "figure_bytes": value, "streak": document["streak"],
        }
        _attempt(directory, document, facts, reading, now, limits, elapsed, gate, persist_once)
    _save(path, document)
    persist_once()
    return _flush(directory, document, deliver, raise_card)
