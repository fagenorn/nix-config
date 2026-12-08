"""`engine deliver` that kills its own process group straight after one named ledger write.

Run as `cut_engine.py deliver <issue>` with the environment of a stubbed run. Without the three variables below it
behaves as `python -m agent_tools.delivery.engine`.

- `ENGINE_CUT_AT`: a JSON object `{run, event, step, visit, occurrence}`. The write that makes exactly that point
  is followed by SIGKILL to the process group, while the lock that serialises every writer is still held.
- `ENGINE_CUT_LOG`: a file that receives one JSON line per point written, `{run, event, step, visit, occurrence, cut}`.
  With it set, `<log>.spawned` also receives one `{pid, started}` line per process the engine spawns, written under
  the same lock as the spawn, so the harness can find a process the ledger never recorded.
- The write that makes the point waits first, outside the lock, until every process another thread spawned has its
  `process_started` in the ledger, and every session another thread has begun (`session_starting`) has its process
  recorded, so a parallel lane's session spawned just before the cut is never left unrecorded.
- A run's creation holds the same lock, so a cut never lands while another thread (a parallel call's child) has
  staged a run and not published it.
- `ENGINE_BREAK_CONTINUE=1`: a continue never resumes an interrupted session, so it launches the step afresh.

A point is `run` (`<procedure>#<n>`, the n-th run of that procedure among the run directories beside the run, by
`sequence`), the event type (`result-file` for a file published by the ledger), the event's step and visit, and the
number of lines of the run's `events.jsonl` with the same event, step and visit once the line is written.
"""

from __future__ import annotations

import dataclasses
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from agent_tools.delivery import engine, engine_ledger, engine_resume

RESULT_FILE = "result-file"
SPAWNED_SUFFIX = ".spawned"
LOCK = threading.RLock()
LABELS: dict[str, str] = {}
TARGET = json.loads(os.environ["ENGINE_CUT_AT"]) if os.environ.get("ENGINE_CUT_AT") else None
LOG = os.environ.get("ENGINE_CUT_LOG")
OWN = threading.local()  # `pid`: the process this thread spawned last, which its own next write records
WAIT_RECORDED = 10.0  # seconds the cut waits for the spawns of other threads to be recorded


def label(run_dir: Path) -> str:
    """`<procedure>#<n>` of a run directory, cached by its name."""
    if run_dir.name not in LABELS:
        own = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["procedure"]
        same = []
        for entry in run_dir.parent.iterdir():
            try:
                document = json.loads((entry / "run.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if document.get("procedure") == own:
                same.append((document.get("sequence"), entry.name))
        same.sort()
        LABELS[run_dir.name] = f"{own}#{[name for _, name in same].index(run_dir.name) + 1}"
    return LABELS[run_dir.name]


def reached(point: dict) -> None:
    """Log `point` and, when it is the target, kill the process group."""
    cut = point == TARGET
    if LOG:
        with open(LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps({**point, "cut": cut}) + "\n")
            log.flush()
            os.fsync(log.fileno())
    if cut:
        os.killpg(os.getpgrp(), signal.SIGKILL)


def point_of(events_path: Path, written: dict, before: int = 0) -> dict:
    """The point `written` makes in `events_path`: `before` plus the lines already there with its event, step and
    visit, counting the line itself once it is written."""
    key = (written["event"], written.get("step"), written.get("visit"))
    seen = before
    for line in events_path.read_text(encoding="utf-8").splitlines():
        if line:
            other = json.loads(line)
            seen += (other["event"], other.get("step"), other.get("visit")) == key
    return {"run": label(events_path.parent), "event": key[0], "step": key[1], "visit": key[2], "occurrence": seen}


def makes_target(events_path: Path, written: dict) -> bool:
    """Whether appending `written` to `events_path` is the write that makes the target point."""
    try:
        return point_of(events_path, written, 1) == TARGET
    except (OSError, ValueError, KeyError):  # the run's first write: no file or run record yet, so no earlier count
        return False


def line_written(line: str | bytes) -> dict:
    return json.loads(line if isinstance(line, str) else bytes(line).decode("utf-8"))


def spawned_pids() -> list[int]:
    if not LOG or not os.path.exists(LOG + SPAWNED_SUFFIX):
        return []
    with open(LOG + SPAWNED_SUFFIX, encoding="utf-8") as spawned:
        return [json.loads(line)["pid"] for line in spawned if line.strip()]


def recorded_pids(runs: Path) -> set[int]:
    pids = set()
    for events in runs.glob("*/events.jsonl"):
        for line in events.read_text(encoding="utf-8").splitlines():
            if line and (event := json.loads(line))["event"] == "process_started":
                pids.add(event["pid"])
    return pids


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def starting_sessions(runs: Path, own: tuple[Path, str, int] | None) -> list[tuple[Path, str, int]]:
    """The `(events path, step, visit)` of every session whose `session_starting` or `session_resuming` is on disk
    with no `process_started` after it, except `own`: the session whose process is the write being made."""
    waiting = []
    for events in sorted(runs.glob("*/events.jsonl")):
        pending: dict[tuple[str, int], bool] = {}
        for line in events.read_text(encoding="utf-8").splitlines():
            if line and (event := json.loads(line))["event"] in ("session_starting", "session_resuming", "process_started"):
                pending[(event["step"], event["visit"])] = event["event"] != "process_started"
        waiting.extend((events, step, visit) for (step, visit), is_pending in pending.items()
                       if is_pending and (events, step, visit) != own)
    return waiting


def await_recorded_spawns(runs: Path, own: tuple[Path, str, int] | None = None) -> None:
    """Return once every process another thread spawned has its `process_started` in the ledger (or has ended), and
    every session another thread has written `session_starting` or `session_resuming` for has spawned and recorded
    its process, so the cut does not land in the gap between a sibling lane's spawn and its record: that session
    would survive the kill unrecorded, and the continue, finding no process for it, would launch the same session id
    afresh. The wait is bounded, and runs outside the lock the sibling's write needs."""
    deadline = time.monotonic() + WAIT_RECORDED
    while time.monotonic() < deadline:
        recorded = recorded_pids(runs)
        unrecorded = [pid for pid in spawned_pids() if pid != getattr(OWN, "pid", None) and pid not in recorded and alive(pid)]
        if not unrecorded and not starting_sessions(runs, own):
            return
        time.sleep(0.01)


def wrap_append(original):
    def append_line(*args, **kwargs):
        events_path = Path(args[0])
        if TARGET is not None and makes_target(events_path, line_written(args[1])):
            written = line_written(args[1])
            await_recorded_spawns(events_path.parent.parent, (events_path, written.get("step"), written.get("visit")))
        with LOCK:
            result = original(*args, **kwargs)
            reached(point_of(events_path, line_written(args[1])))
            return result
    return append_line


def wrap_result(original):
    def write_result(*args, **kwargs):
        path = Path(args[0])
        step, visit, _ = path.name.rsplit(".", 2)
        point = {"run": label(path.parent.parent), "event": RESULT_FILE, "step": step, "visit": int(visit),
                 "occurrence": 1}
        if point == TARGET:  # as for a ledger write: no sibling lane is left between its spawn and its record
            await_recorded_spawns(path.parent.parent.parent)
        with LOCK:
            result = original(*args, **kwargs)
            reached(point)
            return result
    return write_result


def wrap_create(original):
    """Make a run's creation one step under the lock that guards the writes, so no cut lands while a child run created
    beside the cutting thread is staged and not yet published: the kill leaves a run whole or not at all."""
    def create_run(*args, **kwargs):
        with LOCK:
            return original(*args, **kwargs)
    return create_run


def wrap_resumed(original):
    def resumed(*args, **kwargs):
        found = original(*args, **kwargs)
        if found is not None and found.stop is None:
            return dataclasses.replace(found, resume=False, answered=None)
        return found
    return resumed


def wrap_popen(original):
    """Record each spawn under the lock that guards the writes, so no cut lands between spawn and record.

    The engine writes `process_started` only after `Popen` returns, so a spawn just before the cut would
    survive the kill unrecorded; none can start once the cut has.
    """
    def init(self, *args, **kwargs):
        with LOCK:
            original(self, *args, **kwargs)
            OWN.pid = self.pid
            if LOG:
                with open(LOG + SPAWNED_SUFFIX, "a", encoding="utf-8") as spawned:
                    spawned.write(json.dumps({"pid": self.pid, "started": time.strftime(
                        "%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n")
                    spawned.flush()
    return init


def install() -> None:
    engine_ledger._append_line = wrap_append(engine_ledger._append_line)
    engine_ledger._write_result = wrap_result(engine_ledger._write_result)
    engine_ledger.create_run = wrap_create(engine_ledger.create_run)
    subprocess.Popen.__init__ = wrap_popen(subprocess.Popen.__init__)
    if os.environ.get("ENGINE_BREAK_CONTINUE") == "1":
        engine_resume.resumed = wrap_resumed(engine_resume.resumed)


if __name__ == "__main__":
    install()
    sys.exit(engine.main(sys.argv[1:]))
