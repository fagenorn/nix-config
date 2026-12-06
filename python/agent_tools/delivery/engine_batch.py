"""`engine batch`: run the issues of one project as child `engine deliver` runs (#2063).

`run(issues, label, unattended)` is the driver `engine.py` calls and returns `(exit code, table)`. It resolves the
project, refuses what `engine deliver` refuses before it writes anything (`engine_shell.Refused`: the project contract,
a host whose settings load no lifecycle guard hook, a host declaration that does not admit the engine route), reads
each issue's facts, and sorts the batch with the pure intake (`engine_batch_intake`). An issue's facts are its tracker
state and its native blockers with their states (`dependencies/blocked_by`, a blocker of another repository never a
member of the batch) and whether the forge reads `issue-setup read` makes (`issue_reads`, the seam holding them: the
issue and its comments) succeeded. A read of the issue, its blockers or the repository the forge fails is a refusal;
an `issue-setup read` that fails reads as `no-lane`, the row `deliver.json` gives the same failure, a stop that needs a
retry. `_batch` is the body after that: it takes the project, the slug, the issues, the limit, `unattended` and the facts
already read, the `needs` (the entries of the manager's `--needs-file`), and the `spawn`, `post` and `ask` seams a test
fakes (`_sleep`, the poll pause, is patched through the module).

The batch is `batches/<batch id>/` under the engine state (`~/.agents/state/engine/`), a new directory for each run:
- `batch.json`: `{"attended", "issues", "label"?, "project"}`, the issues in the owner's order, `label` present when the
  batch was named by `--label`;
- `events.jsonl`, append-only, one compact line each: `intake` (`rows`, `eligible` and `blockers` of the intake),
  `asking` (#2175: written before the start round is sent), `needs` (`entries`, `round`, `error`, `sprint`),
  `admitted` (`issue`, and `stacked` for a stacked admission) and `ended` (`issue`, `end`, `need`, `detail`,
  `run`, `pr`, `exit`) with an `at` instant;
- `stacks/<issue>.json`: the record `{blocker, run, branch, head}` of a stacked admission (#2176), written once before the
  child's first spawn and reused unchanged by a continued batch; the child copies it into its new run as `stack.json`;
- `lock`: an `flock` held for the whole run, the pid of its holder written in it (a held lock is exit 4);
- `slots/`: the agent slots the batch's children share (ADR-delivery-031).

The eligible issues run in the intake's order, each as one child process `engine deliver <n> --batch <dir>` (the
default entry, so the lane picks the route), at most `min(declared engine slots, max_parallel)` at once, `max_parallel`
being the contract's `workflow.orchestration.max_parallel` from `resolve-project`. An issue waits until each blocker it
has inside the batch has ended `done`; when one ends any other way, the issue reads `blocked` by it, is never admitted
and has an `ended` event with no run. A blocker that ends open (exit 4) is no failure: the issue is not admitted and
ends open too (`end` null, no `ended` event), so a continued batch admits it once the blocker is done.

A stacked admission (#2176, ADR-delivery-040) starts an issue before its blocker is done. `_drive` takes the `built`
seam, `built(blocker, issue)` (`run` wires `stacked_branch.built` over the engine runs root and the project root, then
`stackable`): an issue is admitted, within the
same `len(running) < limit` count as any other, when every blocker it has inside the batch has ended `done` but one that
is still running and reads built (the blocker's newest run stored a `verification` `done` and its branch tip has the
verified tree), and the issue has no open run that lacks a `stack.json` of that blocker: a run the child would continue
copies no record, so its landing gate would read it free, and such an issue waits for its blocker like any other. A chain of stacked issues works the same way; an issue with two unmerged blockers still waits, and so
does one parked at `blocker-unlanded`, which is run again only once its blockers are done. The `admitted` event carries
`stacked` `{issue, run, branch, head}` (the blocker's number, run, branch and the head the issue starts from), and before
the spawn `stacks/<issue>.json` is written atomically, or read when a cut batch left it. That file is never invalidated:
a blocker that was rebuilt is caught by the dependent's own `dropped` reading.

A child that ends at the stop `blocker-unlanded` (#2176: a stacked dependent parked at the landing gate while its
blocker has not landed) is not final: its `ended` event is kept, but the issue goes back to waiting with its run kept,
reads open in the table while it waits, is run again (a new `admitted` event, which continues its open run) once every
blocker's row is `done`, and reads `blocked by #<b>, which ended <end>` when a blocker ends any other way. A continued
batch reads such an `ended` event the same way, until a later `admitted` and `ended` event of the issue supersede it.

A child that ends with exit 0 or 3 has its end, need, detail and run from its
result line; one that exits 4 (its run is held by another process) ends open (`end` null); any other exit ends
`failed`, its stderr line as the detail. `pr` is the pull request number the last `landing pull` of the run's family
recorded (`find-pull` or `opened`), null when none. The step-visit count of a `done` detail ("after 3 step visits") is
dropped: it counts the visits of one `engine deliver` process, so a continued child would not read as an uncut one.

A child dies when its process exits 1 or is killed by a signal (`exit` of its `ended` event is then 1 or the negated
signal number). After a death the batch admits no further issue: the children already running finish, and every
issue never admitted ends `not-admitted`, its detail naming the child whose death ended admission, with an `ended`
event of its own (no run, `exit` null). A child that ends at a stop (`stopped-by-request` included), is held by
another process (exit 4) or exits any other code has not died: admission goes on.

A batch stays open until every row is final: a row is final when the intake gave it or an `ended` event with an `end`
gave it. Running `engine batch` again with the same project and the same set of issues (in any order) finds the newest
such open batch and continues it, with no read of the forge: it takes the batch's lock (held by another process is exit 4),
reads the ledger, starts no child that has an `ended` event with an `end`, runs `engine deliver <n> --batch <dir>` again
for each child admitted but never ended (which continues the issue's open run; a new `admitted` event records it), admits the rest
as before and prints the table an uncut run prints. A death the ledger holds (an `ended` event whose `exit` is 1 or
negative) still ends admission. A batch whose rows are all final is finished: the next run creates a new batch. A run named by `--label` first looks for the newest open batch of that
label and project and continues it with the issues it holds (an issue whose pull request merged has left the open
label list, so the list is read only when no batch of the label is open).

The table is one compact sorted-key JSON line: `{"batch": <id>, "rows": [...]}`, one row for each issue in the owner's
order with `issue`, `end`, `need`, `detail`, `run` and `pr`. The exit code is 0 when every row is `done` and 3 when any
is not.

The needs a person must meet (#2175) are asked once, when a new batch starts. `read_facts` parses the entries each issue
body lists under `## Needs from a person` (`engine_needs.parse`); the entries of the manager's `--needs-file` come with
them. A new batch merges the body entries (in the owner's issue order, `source` `issue`) with the file's (`source`
`manager`), keeps those of an issue the intake admits (`eligible`: none of an issue it ends `closed`, `blocked` or
`no-lane`), drops each one an earlier batch of the project already asked in the same sprint (`CONSOLE_SPRINT_ID`; its
`needs` event, whether the round was sent or the entry was named for the manager to ask: the same issue, text and
credential mark; with no sprint nothing is dropped) and any twice, marks `late` each one whose issue an earlier batch of
the project admitted (its need is one the start missed, so its card carries no `start` mark), and writes the rest into
the `intake` event (`needs`, only when any). Before the first `admitted` event it sends the one start round `engine_needs.start_round` builds through the
`ask` seam. The default seam runs `sprint ask --round-file <tmp>` (`sibling_argv`) in the inherited environment and
returns `(round id, None)` or `(None, why no round was sent)`: no `CONSOLE_SPRINT_ID`, or the console's refusal text,
such as `a round of questions is already open`. The `needs` event records `entries` (`issue`, `text`, `credential`,
`source`), the `round` id and the `error`, once; an `ask` that raises is the batch's fault. No issue waits on a need:
admission is as before. Each entry no card was asked for (the whole list when the ask failed, the entries past the
round's ten-question cap otherwise) is named with its `reason` as soon as the `needs` event is written, before any
child starts: one stderr line, `start_needs: ` and the compact JSON list, for the manager to ask by hand while the batch
runs; the table carries the same list as `start_needs` (only when there is one). A continued batch reads no forge: when
its `intake` event holds `needs` and no `needs` event follows (the batch was cut between the two), it asks them first,
before it admits anything, unless an `asking` event shows the round may already have been sent: it then sends none and
names every entry with `CUT_OFF`; otherwise it asks nothing again. Its `start_needs` is rebuilt from the `needs` event.

A child that ends at the `sync` stop (an unresolved landing conflict, `need` `owner-decision`) is handled by whether the
batch is attended. With `--unattended` the batch runs `forge-claim owner-action post --reason conflict` for the issue,
its holder `<host>/<batch id>` and its items the conflict (`#<issue>: <the stop's detail>`): the verb posts no second
marker while a live one of that issue and reason exists, so a continue posts nothing more (`already_posted`); a post
that fails adds its error to the row's detail. Without the flag nothing is posted and the row carries `owner_ask`,
`{"reason": "conflict", "items": [...]}` (kept in the `ended` event, so a continued batch returns it too).

A child whose result line carries `repeated` (the third build entry in a row at one stop naming nothing new,
`engine_rounds.repeated_stop`) returns its ask on the row in both modes, `{"reason": "repeated", "items": [...]}`
(`repeated` is no owner-action reason: the reasons are a closed list). With `--unattended` the batch also posts the card,
one `forge-claim owner-action post --reason decision` for the issue with one question, the stop's detail, and the two
`REPEATED_OPTIONS`; the verb posts no second while a live one of that issue and reason exists. A post that fails adds
its error to the row's detail."""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import IO
from urllib.parse import quote

from agent_tools.console import sprints
from agent_tools.delivery import (
    engine_batch_intake, engine_commands, engine_guard, engine_housekeeping, engine_ledger, engine_needs, engine_runs,
    engine_shell, engine_stop, issue_reads, stacked_branch)
from agent_tools.delivery.engine_batch_intake import Blocker, IssueFacts
from agent_tools.delivery.engine_needs import Entry
from agent_tools.delivery.engine_runs import Refused
from agent_tools.system import forge_api
from agent_tools.system.siblings import DotnetToolUnset, platform_argv, sibling_argv

BATCHES = "batches"
POLL_SECONDS = 0.2
EXIT_DONE = engine_shell.EXIT_DONE
EXIT_STOP = engine_shell.EXIT_STOP
EXIT_RUNNING = engine_shell.EXIT_RUNNING
EXIT_FAULT = engine_shell.EXIT_FAULT
DONE = "done"
FAILED = "failed"
NOT_ADMITTED = "not-admitted"
PULL_STEPS = ("find-pull", "opened")
SYNC = "sync"
UNLANDED = "blocker-unlanded"
CONFLICT = "conflict"
REPEATED = "repeated"
DECISION = "decision"
REPEATED_OPTIONS = ["I will answer the stop and continue the run.", "Leave the issue stopped."]
NO_SPRINT = "no sprint in the environment: CONSOLE_SPRINT_ID is not set"
OVERFLOW = "past the ten questions one round takes"
CUT_OFF = "the batch was cut off while the round was sent: look in the sprint's open questions before asking these"
START_NEEDS = "start_needs: "
ROUND_SENT = re.compile(r"sprint: round (\d+) sent")
REFUSED = re.compile(r"sprint: (?:refused \d+: )?")


def batches_root() -> Path:
    return engine_housekeeping.engine_root() / BATCHES


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"


def _row(issue: int, end: str | None, need: str | None, detail: str, run: str | None = None,
         pr: int | None = None, owner_ask: dict | None = None) -> dict:
    row = {"detail": detail, "end": end, "issue": issue, "need": need, "pr": pr, "run": run}
    if owner_ask is not None:
        row["owner_ask"] = owner_ask
    return row


def _list_label(slug: str, label: str) -> list[int]:
    """The open issues of `slug` that carry `label`, ascending; a pull request is not one."""
    try:
        pages = forge_api.api_pages(f"repos/{slug}/issues?labels={quote(label)}&state=open&per_page=100")
    except forge_api.ForgeError as error:
        raise Refused(f"the issues labelled {label} could not be read: {error.code}") from error
    numbers = {entry["number"] for page in pages for entry in page
               if isinstance(entry, dict) and "pull_request" not in entry and isinstance(entry.get("number"), int)}
    if not numbers:
        raise Refused(f"no open issue carries the label {label}")
    return sorted(numbers)


def _label_issues(project: str, slug: str, label: str) -> list[int]:
    """The issues a `--label` run covers: those of the newest open batch of `label`, else the open issues the forge lists."""
    found = _open_batch(project, None, label)
    if found is not None:
        return list(json.loads((found / "batch.json").read_text(encoding="utf-8"))["issues"])
    return _list_label(slug, label)


def _blocker(entry: object, slug: str) -> Blocker:
    """One entry of an issue's `dependencies/blocked_by`; one without a state the forge named is unreadable."""
    if not isinstance(entry, dict) or not isinstance(entry.get("number"), int) or entry.get("state") not in ("open", "closed"):
        raise forge_api.ForgeError("payload_invalid", "a blocker has no number or state")
    url = entry.get("repository_url")
    if not isinstance(url, str) or "/repos/" not in url:
        raise forge_api.ForgeError("payload_invalid", "a blocker names no repository")
    repository = url.split("/repos/", 1)[1]
    ref = f"{repository}#{entry['number']}"
    return Blocker(ref, entry["number"] if repository.casefold() == slug.casefold() else None, entry["state"])


def read_facts(slug: str, issues: list[int]) -> dict[int, IssueFacts]:
    """The facts of each issue; a read the forge fails is a `Refused`, with nothing written."""
    facts: dict[int, IssueFacts] = {}
    for number in issues:
        try:
            issue = forge_api.api_get(f"repos/{slug}/issues/{number}")
            if not isinstance(issue, dict) or issue.get("state") not in ("open", "closed"):
                raise forge_api.ForgeError("payload_invalid", "the issue has no state")
            pages = forge_api.api_pages(f"repos/{slug}/issues/{number}/dependencies/blocked_by?per_page=100")
            blockers = [_blocker(entry, slug) for page in pages for entry in page]
        except forge_api.ForgeError as error:
            raise Refused(f"issue {number} could not be read: {error.code}: {error.detail}") from error
        try:
            issue_reads.comments(slug, number)
            lane_read = True
        except forge_api.ForgeError:
            lane_read = False
        body = issue.get("body")
        needs = tuple(engine_needs.parse(body, number)) if isinstance(body, str) else ()
        facts[number] = IssueFacts(number, issue["state"], blockers, lane_read, needs)
    return facts


def _take_lock(directory: Path) -> int | None:
    """The descriptor of the batch's `lock`, held, with this process's pid written in it; None when it is held."""
    descriptor = os.open(directory / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    os.ftruncate(descriptor, 0)
    os.write(descriptor, f"{os.getpid()}\n".encode())
    return descriptor


class Ledger:
    """The batch's `events.jsonl`: each event is one line, appended and flushed to disk."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "events.jsonl"

    def append(self, event: str, **members: object) -> None:
        line = _compact({"at": _now(), "event": event, **members})
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())


def _pull_request(root_run: str | None) -> int | None:
    """The pull request the last `landing pull` of the run's family stored, or None."""
    if root_run is None:
        return None
    runs = engine_ledger.runs_root()
    issue = root_run.split("-", 1)[0]
    parents: dict[str, str | None] = {}
    for entry in runs.iterdir() if runs.is_dir() else []:
        if entry.name.startswith(f"{issue}-") and (entry / "run.json").is_file():
            try:
                parents[entry.name] = engine_ledger.read_run(entry).get("parent")
            except engine_ledger.LedgerError:
                continue

    def in_family(name: str) -> bool:
        while name is not None:
            if name == root_run:
                return True
            name = parents.get(name)
        return False

    found = None
    for name in sorted(n for n in parents if in_family(n)):
        run_dir = runs / name
        for event in engine_ledger.replay(run_dir / "events.jsonl"):
            if event["event"] != "result_stored" or event["step"] not in PULL_STEPS:
                continue
            try:
                stored = json.loads((run_dir / event["result"]).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(stored, dict) and isinstance(stored.get("pr"), int):
                found = stored["pr"]
    return found


@dataclass
class Child:
    process: subprocess.Popen
    out: IO[bytes]
    err: IO[bytes]


def _spawn(issue: int, directory: Path) -> Child:
    out, err = tempfile.TemporaryFile(), tempfile.TemporaryFile()
    # The batch runs no step tree, so its own `OWNER_ENV` token (set on import) is not handed down: each engine mints
    # its own, and one engine's orphan check never takes a process another engine's step forked.
    environment = {key: value for key, value in os.environ.items() if key != engine_stop.OWNER_ENV}
    process = subprocess.Popen([*sibling_argv("delivery.engine"), "deliver", str(issue), "--batch", str(directory)],
                               stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=environment)
    return Child(process, out, err)


def stackable(runs_root: Path, project: str, issue: int, stack: stacked_branch.Stack | None) -> stacked_branch.Stack | None:
    """`stack` when `issue` may start on it, else None: an open run of the issue is continued by its child, which copies
    no record into it, so it must already carry one of the same blocker (a record that cannot be read refuses too)."""
    if stack is None:
        return None
    try:
        for run_dir in engine_runs.open_runs(engine_ledger.find_runs(Path(runs_root), issue, project)):
            held = stacked_branch.read(run_dir)
            if held is None or held.blocker != stack.blocker:
                return None
    except (engine_ledger.LedgerError, stacked_branch.StackError, OSError):
        return None
    return stack


def _stack_record(directory: Path, issue: int, stack: stacked_branch.Stack) -> dict:
    """The `stacked` member of `issue`'s `admitted` event; `stacks/<issue>.json` is written atomically first, unless a cut
    batch left it, which is read and reused unchanged."""
    path = directory / "stacks" / f"{issue}.json"
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
        stack = stacked_branch.Stack(held["blocker"], held["run"], held["branch"], held["head"])
    except (OSError, ValueError, KeyError, TypeError):
        path.parent.mkdir(mode=0o700, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".stack-", suffix=".tmp")
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"blocker": stack.blocker, "branch": stack.branch, "head": stack.head,
                                     "run": stack.run}, sort_keys=True, separators=(",", ":")))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    return {"issue": stack.blocker, "run": stack.run, "branch": stack.branch, "head": stack.head}


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _read_all(handle: IO[bytes]) -> str:
    handle.seek(0)
    return handle.read().decode("utf-8", "replace")


def _ended(issue: int, child: Child) -> tuple[dict, int]:
    """The row a finished child gives, and its exit code (negative: the signal that killed it)."""
    code = child.process.returncode
    stdout, stderr = _read_all(child.out), _read_all(child.err)
    child.out.close()
    child.err.close()
    line: dict = {}
    for text in reversed(stdout.splitlines()):
        try:
            parsed = json.loads(text)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            line = parsed
            break
    run = line.get("run") if isinstance(line.get("run"), str) else None
    if code in (EXIT_DONE, EXIT_STOP):
        detail = re.sub(r" after \d+ step visits?\.", ".", str(line.get("detail", "")), count=1)
        row = _row(issue, line.get("end"), line.get("need"), detail, run, _pull_request(run))
        return (_repeated(issue, row) if line.get("repeated") is not None else row), code
    if code == EXIT_RUNNING:
        return _row(issue, None, None, str(line.get("detail", "")), run, _pull_request(run)), code
    reason = (f"engine deliver was killed by signal {-code}" if code < 0
              else f"engine deliver exited {code}: {' '.join(stderr.split())}")
    return _row(issue, FAILED, None, reason, run, _pull_request(run)), code


def _ask(round_: dict) -> tuple[int | None, str | None]:
    """Send `round_` with `sprint ask` in the inherited environment: `(round id, None)`, or `(None, why none was sent)`."""
    if not os.environ.get("CONSOLE_SPRINT_ID"):
        return None, NO_SPRINT
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "round.json"
        path.write_text(json.dumps(round_), encoding="utf-8")
        done = subprocess.run([*sibling_argv("console.sprint"), "ask", "--round-file", str(path)],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
    sent = ROUND_SENT.search(done.stdout)
    if done.returncode == 0 and sent:
        return int(sent.group(1)), None
    lines = done.stderr.strip().splitlines()
    return None, REFUSED.sub("", " ".join(lines[-1].split()), count=1) if lines else "the console gave no answer"


def _need_entry(entry: Entry, source: str) -> dict:
    return {"credential": entry.credential, "issue": entry.issue, "source": source, "text": entry.text,
            **({"late": True} if entry.late else {})}


def _start_needs(events: list[dict]) -> list[dict]:
    """The entries of the batch's `needs` event that no card was asked for, each with its `reason`."""
    found = next((e for e in events if e["event"] == "needs"), None)
    if found is None:
        return []
    if found["error"] is not None:
        return [{**entry, "reason": found["error"]} for entry in found["entries"]]
    return [{**entry, "reason": OVERFLOW} for entry in found["entries"][sprints.MAX_ROUND_QUESTIONS:]]


def _table(batch_id: str, issues: list[int], rows: dict[int, dict],
           start_needs: list[dict] | None = None) -> tuple[int, dict]:
    table = [rows[n] for n in issues]
    document: dict = {"batch": batch_id, "rows": table}
    if start_needs:
        document["start_needs"] = start_needs
    return (EXIT_DONE if all(row["end"] == DONE for row in table) else EXIT_STOP), document


def _events(directory: Path) -> list[dict]:
    return [json.loads(line) for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines() if line]


def _parked(events: list[dict]) -> dict[int, str | None]:
    """The issues whose latest event is an `ended` at `blocker-unlanded` (a later `admitted` supersedes it), each with the
    run that event kept."""
    parked: dict[int, str | None] = {}
    for event in events:
        if event["event"] == "admitted":
            parked.pop(event["issue"], None)
        elif event["event"] == "ended" and event["end"] == UNLANDED:
            parked[event["issue"]] = event["run"]
    return parked


def _replay(directory: Path) -> tuple[dict[int, dict], list[int], dict[int, list[int]], list[int], int | None]:
    """What the ledger of `directory` holds: the final rows (the intake's and each `ended` event with an `end`), the
    eligible issues never admitted, their blockers, the issues admitted but never ended, and the first child that died."""
    events = _events(directory)
    intake = next(e for e in events if e["event"] == "intake")
    rows = {row["issue"]: row for row in intake["rows"]}
    admitted: list[int] = []
    parked = _parked(events)
    died = None
    for event in events:
        if event["event"] == "admitted":
            admitted.append(event["issue"])
        elif event["event"] == "ended":
            if event["end"] is not None and event["end"] != UNLANDED:
                rows[event["issue"]] = _row(event["issue"], event["end"], event["need"], event["detail"],
                                            event["run"], event["pr"], event.get("owner_ask"))
            code = event.get("exit")
            if died is None and code is not None and (code < 0 or code == EXIT_FAULT):
                died = event["issue"]
    resume = [n for n in dict.fromkeys(admitted) if n not in rows and n not in parked]
    pending = [n for n in intake["eligible"] if n not in rows and (n not in admitted or n in parked)]
    return rows, pending, {int(n): blockers for n, blockers in intake["blockers"].items()}, resume, died


def _open_batch(project: str, issues: list[int] | None, label: str | None = None) -> Path | None:
    """The newest batch of `project` with a row that is not final, or None: that of exactly these `issues`, or, when
    `label` is given, that named by the label (`issues` is then None)."""
    root = batches_root()
    for directory in sorted((d for d in root.iterdir() if d.is_dir()) if root.is_dir() else [], reverse=True):
        try:
            identity = json.loads((directory / "batch.json").read_text(encoding="utf-8"))
            if identity["project"] != project:
                continue
            if label is not None:
                if identity.get("label") != label:
                    continue
            elif sorted(identity["issues"]) != sorted(issues or []):
                continue
            rows = _replay(directory)[0]
        except (OSError, ValueError, KeyError, StopIteration, TypeError):
            continue
        return directory if any(n not in rows for n in identity["issues"]) else None
    return None


def _post_owner_action(slug: str, issue: int, reason: str, holder: str, items: list[str]) -> str | None:
    """Post the owner-action prompt of `issue` through `forge-claim`; None once it stands, else why it could not.

    A `decision` prompt is one question, `items[0]`, with the `REPEATED_OPTIONS`."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "items.json"
        decision = reason == DECISION
        path.write_text(json.dumps([{"question": items[0], "options": REPEATED_OPTIONS}] if decision else items),
                        encoding="utf-8")
        try:
            done = subprocess.run(
                [*platform_argv("forge-claim", engine_commands.PLATFORM_MODULES["forge-claim"]),
                 "owner-action", "post", "--repo", slug, "--issue", str(issue),
                 "--reason", reason, "--holder", holder, "--questions-file" if decision else "--items-file", str(path)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True)
        except (DotnetToolUnset, OSError) as error:
            return " ".join(str(error).split())
    if done.returncode == 0:
        return None
    return " ".join((done.stdout.strip().splitlines() or [done.stderr])[-1].split())


def _conflict(issue: int, row: dict, directory: Path, slug: str, unattended: bool,
              post: Callable[[str, int, str, str, list[str]], str | None] = _post_owner_action) -> dict:
    """The row of a child that ended at the `sync` stop: with an unattended batch the owner-action prompt is posted
    through `post` (once: the verb answers `already_posted` while a live one stands), otherwise the row carries the
    ask."""
    items = [f"#{issue}: {' '.join(str(row['detail']).split()) or 'the landing met a conflict it could not resolve'}"]
    if not unattended:
        return {**row, "owner_ask": {"reason": CONFLICT, "items": items}}
    why = post(slug, issue, CONFLICT, f"{engine_shell._host()}/{directory.name}", items)
    if why is not None:
        return {**row, "detail": f"{row['detail']} (the owner-action prompt could not be posted: {why})"}
    return row


def _repeated(issue: int, row: dict) -> dict:
    """The row of a child that ended at a repeated stop: it carries the ask, in both modes."""
    items = [f"#{issue}: {' '.join(str(row['detail']).split()) or 'the run reached the same stop three build entries in a row'}"]
    return {**row, "owner_ask": {"reason": REPEATED, "items": items}}


def _card(issue: int, row: dict, directory: Path, slug: str,
          post: Callable[[str, int, str, str, list[str]], str | None] = _post_owner_action) -> dict:
    """The row of a repeated stop of an unattended batch once its card is posted through `post` (once: the verb answers
    `already_posted` while a live one stands); a post that fails adds its error to the detail."""
    why = post(slug, issue, DECISION, f"{engine_shell._host()}/{directory.name}", row["owner_ask"]["items"][:1])
    if why is not None:
        return {**row, "detail": f"{row['detail']} (the owner-action prompt could not be posted: {why})"}
    return row


def _start_entries(project: str, issues: list[int], facts: dict[int, IssueFacts], needs: Sequence[Entry],
                   eligible: Sequence[int]) -> list[dict]:
    """The entries a new batch asks: those of the issue bodies (in the owner's order) and of the manager's file, only
    for an issue the intake admits, none an earlier batch of this sprint asked or handed to the manager and none
    twice. An entry of an issue an earlier batch of this sprint admitted is `late`: that run is past its start."""
    admitted = set(eligible)
    seen, ran = _history(project, os.environ.get("CONSOLE_SPRINT_ID") or None)
    found = [(e, "issue") for n in issues if n in admitted for e in facts[n].needs]
    found += [(e, "manager") for e in needs if e.issue in admitted]
    entries = []
    for entry, source in found:
        key = (entry.issue, entry.text, entry.credential)
        if key not in seen:
            seen.add(key)
            entries.append(_need_entry(replace(entry, late=entry.issue in ran), source))
    return entries


def _history(project: str, sprint: str | None) -> tuple[set[tuple[int, str, bool]], set[int]]:
    """What the earlier batches of `project` did: the `(issue, text, credential)` of each entry a `needs` event of the
    same `sprint` (none when `sprint` is None) sent in a round or named for the manager to ask, and the issues the
    batches of that sprint admitted (a batch records its sprint in `batch.json`; one outside a sprint records none)."""
    root = batches_root()
    asked: set[tuple[int, str, bool]] = set()
    ran: set[int] = set()
    for directory in sorted(d for d in root.iterdir() if d.is_dir()) if root.is_dir() else []:
        try:
            identity = json.loads((directory / "batch.json").read_text(encoding="utf-8"))
            if identity["project"] != project:
                continue
            here = identity.get("sprint") == sprint
            for event in _events(directory):
                if event["event"] == "admitted" and here:
                    ran.add(event["issue"])
                elif event["event"] == "needs" and sprint is not None and event.get("sprint") == sprint:
                    asked.update((e["issue"], e["text"], e["credential"]) for e in event["entries"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return asked, ran


def _ask_needs(ledger: Ledger, entries: list[dict], ask: Callable[[dict], tuple[int | None, str | None]],
               cut: bool = False) -> None:
    """Send the one start round of `entries` (each as `_need_entry` gives it), record it in a `needs` event (with the
    `sprint` it was asked in) and name on stderr, before any issue is admitted, each entry no card was asked for;
    nothing when there is no entry. An `asking` event is written before the ask, so a batch cut after it (`cut`) cannot
    tell whether the console took the round: it sends none again and names every entry with `CUT_OFF`."""
    if not entries:
        return
    if cut:
        round_id, error = None, CUT_OFF
    else:
        ledger.append("asking")
        start = engine_needs.start_round(
            [Entry(e["issue"], e["text"], e["credential"], e.get("late", False)) for e in entries])
        round_id, error = ask(start.round) if start.round is not None else (None, None)
    ledger.append("needs", entries=entries, round=round_id, error=error,
                  sprint=os.environ.get("CONSOLE_SPRINT_ID") or None)
    unsent = _start_needs(_events(ledger.path.parent))
    if unsent:
        sys.stderr.write(START_NEEDS + _compact(unsent))
        sys.stderr.flush()


def _reconcile_needs(directory: Path, ask: Callable[[dict], tuple[int | None, str | None]]) -> None:
    """Ask the entries the intake of `directory` holds when no `needs` event says they were asked: a batch cut between
    its intake and its ask asks them before its first admission."""
    events = _events(directory)
    intake = next(e for e in events if e["event"] == "intake")
    if intake.get("needs") and not any(e["event"] == "needs" for e in events):
        _ask_needs(Ledger(directory), intake["needs"], ask, cut=any(e["event"] == "asking" for e in events))


def _drive(directory: Path, ledger: Ledger, pending: list[int], blockers_of: dict[int, list[int]],
           rows: dict[int, dict], limit: int, resume: list[int], died: int | None,
           slug: str, unattended: bool,
           post: Callable[[str, int, str, str, list[str]], str | None] = _post_owner_action,
           spawn: Callable[[int, Path], Child] = _spawn,
           built: Callable[[int, int], stacked_branch.Stack | None] | None = None) -> None:
    """Run again the children of `resume`, then admit the `pending` issues in order and wait for every child; `rows`
    gains each issue's final row. `died` is the child whose death already ended admission, when one did. `built` reads
    whether a running blocker has a verified branch (see the module docstring); with none, no issue is admitted stacked."""
    running: dict[int, Child] = {}
    parked = _parked(_events(directory))
    for issue in resume:
        ledger.append("admitted", issue=issue)
        running[issue] = spawn(issue, directory)
    while pending or running:
        for issue, child in list(running.items()):
            if child.process.poll() is not None:
                row, code = _ended(issue, child)
                if row["end"] == SYNC and row["need"] == engine_shell.OWNER_DECISION and "owner_ask" not in row:
                    row = _conflict(issue, row, directory, slug, unattended, post)
                elif unattended and row.get("owner_ask", {}).get("reason") == REPEATED:
                    row = _card(issue, row, directory, slug, post)
                ledger.append("ended", exit=code, **row)
                del running[issue]
                if row["end"] == UNLANDED:  # not final: back to waiting with its run kept
                    parked[issue] = row["run"]
                    pending.append(issue)
                else:
                    rows[issue] = row
                if died is None and (code < 0 or code == EXIT_FAULT):
                    died = issue
        for issue in list(pending):
            blockers = blockers_of[issue]
            failed = [b for b in blockers if b in rows and rows[b]["end"] not in (DONE, None)]
            open_ = [b for b in blockers if b in rows and rows[b]["end"] is None]
            if died is not None:
                rows[issue] = _row(issue, NOT_ADMITTED, None,
                                   f"not admitted: the child of #{died} died, which ended admission", parked.get(issue))
                ledger.append("ended", exit=None, **rows[issue])
                pending.remove(issue)
            elif failed:
                rows[issue] = _row(issue, engine_batch_intake.BLOCKED, None,
                                   f"blocked by #{failed[0]}, which ended {rows[failed[0]]['end']}", parked.get(issue))
                ledger.append("ended", exit=None, **rows[issue])
                pending.remove(issue)
            elif open_:
                # A blocker that ended open (its run is held by another process) is not a failure: the issue ends open
                # too, with no `ended` event, so a continued batch admits it once the blocker is done.
                rows[issue] = _row(issue, None, None, f"waiting on #{open_[0]}, whose run another process holds", parked.get(issue))
                pending.remove(issue)
            elif all(b in rows for b in blockers) and len(running) < limit:
                ledger.append("admitted", issue=issue)
                running[issue] = spawn(issue, directory)
                pending.remove(issue)
            elif len(running) < limit and built is not None and issue not in parked:
                unmerged = [b for b in blockers if b not in rows]
                stack = built(unmerged[0], issue) if len(unmerged) == 1 and unmerged[0] in running else None
                if stack is not None:
                    ledger.append("admitted", issue=issue, stacked=_stack_record(directory, issue, stack))
                    running[issue] = spawn(issue, directory)
                    pending.remove(issue)
        if pending or running:
            _sleep(POLL_SECONDS)


def run(issues: list[int] | None, label: str | None, unattended: bool,
        needs_file: Path | None = None) -> tuple[int, dict]:
    snapshot, _ = engine_shell._resolve()
    guard = engine_shell._guard()
    if not isinstance(guard, engine_guard.Hook):
        raise Refused(f"the host's settings load no lifecycle guard hook, so no batch starts: {guard.reason}")
    slots = engine_shell._admitted()
    orchestration = snapshot["bindings"]["workflow"].get("orchestration") or {}
    parallel = orchestration.get("max_parallel")
    if type(parallel) is not int or parallel < 1:
        raise Refused("the contract declares no workflow.orchestration.max_parallel")
    project, slug = snapshot["project"]["id"], snapshot["bindings"]["tracker"].get("repo_slug")
    if issues is None:
        issues = _label_issues(project, slug, str(label))
    needs = engine_needs.read_needs_file(needs_file, set(issues)) if needs_file is not None else []
    facts = None if _open_batch(project, issues) is not None else read_facts(slug, issues)
    root = Path(snapshot["project"]["root"])
    return _batch(project, slug, issues, min(slots, parallel), unattended, facts, label=label, needs=needs,
                  built=lambda blocker, issue: stackable(
                      engine_ledger.runs_root(), project, issue,
                      stacked_branch.built(engine_ledger.runs_root(), blocker, project, root)))


def _batch(project: str, slug: str, issues: list[int], limit: int, unattended: bool,
           facts: dict[int, IssueFacts] | None, spawn: Callable[[int, Path], Child] = _spawn,
           post: Callable[[str, int, str, str, list[str]], str | None] = _post_owner_action,
           label: str | None = None, needs: Sequence[Entry] = (),
           ask: Callable[[dict], tuple[int | None, str | None]] = _ask,
           built: Callable[[int, int], stacked_branch.Stack | None] | None = None) -> tuple[int, dict]:
    """The batch of `issues`: the open batch of the project and issue set continued (`facts` is None, nothing is read,
    nothing is asked), else a new one from `facts`, the issues' facts already read; a new batch asks the start needs
    (those of the issue bodies in `facts` and `needs`) once, before its first admission."""
    found = _open_batch(project, issues)
    if found is not None:
        directory = found
        lock = _take_lock(directory)
        if lock is None:
            return engine_shell.EXIT_RUNNING, {"batch": directory.name, "rows": []}
        try:
            rows, pending, blockers, resume, died = _replay(directory)
            _reconcile_needs(directory, ask)
            _drive(directory, Ledger(directory), pending, blockers, rows, limit, resume, died, slug, unattended,
                   post, spawn, built)
        finally:
            os.close(lock)
        return _table(directory.name, issues, rows, _start_needs(_events(directory)))
    if facts is None:
        raise Refused("the open batch of these issues ended while it was read")
    intake = engine_batch_intake.intake(issues, facts)
    batch_id = "{}-{}".format(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                              "".join(secrets.choice(engine_ledger.TOKEN_ALPHABET) for _ in range(4)))
    directory = batches_root() / batch_id
    directory.mkdir(mode=0o700, parents=True)
    lock = _take_lock(directory)
    if lock is None:
        return engine_shell.EXIT_RUNNING, {"batch": batch_id, "rows": []}
    try:
        (directory / "slots").mkdir(mode=0o700)
        (directory / "batch.json").write_text(
            _compact({"attended": not unattended, "issues": issues, "project": project,
                      **({"label": label} if label is not None else {}),
                      **({"sprint": os.environ["CONSOLE_SPRINT_ID"]} if os.environ.get("CONSOLE_SPRINT_ID") else {})}),
            encoding="utf-8")
        ledger = Ledger(directory)
        rows = {r.issue: _row(r.issue, r.end, r.need, r.detail) for r in intake.rows}
        entries = _start_entries(project, issues, facts, needs, intake.eligible)
        ledger.append("intake", rows=list(rows.values()), eligible=intake.eligible, blockers={
            str(n): blockers for n, blockers in intake.blockers.items()}, **({"needs": entries} if entries else {}))
        _ask_needs(ledger, entries, ask)
        _drive(directory, ledger, list(intake.eligible), intake.blockers, rows, limit, [], None, slug, unattended,
               post, spawn, built)
    finally:
        os.close(lock)
    return _table(batch_id, issues, rows, _start_needs(_events(directory)))
