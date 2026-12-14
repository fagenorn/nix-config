"""The engine's shell: `engine deliver` runs or continues a procedure of command, agent, decide, group and call steps (#1512, #1514, #1517).

`deliver(issue, procedures_dir)` is the imperative half over the pure core: it refuses what it cannot run before
anything is changed, creates the run directory (or finds the issue's open run), then loops (replay the run's events
through `engine_core.replay`, act on the next action, record it) until the walk is `Done` or a `Stop`. `_walk` is that
loop for any run directory: it reads the run's procedure name and inputs from its `run.json`, so the root run and every
child run share it. A new root run records the `CLAUDE_CODE_SESSION_ID` of the process as `starter`.

Every refusal raises `Refused`, before a run directory exists and before any process starts: the project contract must
resolve from the current directory; a held run lock answers `EXIT_RUNNING` first; the host's settings must name the
lifecycle guard as the one unconditional Bash hook with no hook switch on (`engine_guard.locate`), checked after that
answer; the procedure must pass the procedure check, run as its own process through `engine_check` without measuring the
caps, against the platform declarations plus every project command, hold only `command`, `agent`, `decide`, `group` and
`call` steps, a `mutates: true` step only as a `command` or `agent` step, no input the run does not supply, no `call`
member of a group, no procedure that calls itself and no agent step whose role file does not read
(`engine_session.read_role`), and the host declaration must admit the engine route (else the refusal starts with its
reason code), checked after the guard; every child procedure a `call` names is refused on the same terms, with the
parent's inputs (plus `item` under `each`) as the inputs it may declare. The same checks run again on the run's staged
copy, which is the copy the loop reads (`<run>/procedure/`); a mutating command step needs its `check`, which the
checker requires. A refused verdict of the procedure check raises `ProcedureRefused`; a size-cap breach is reported by
`engine check` and refuses nothing. A new run's set is judged before the runs root or its creation lock is created when neither exists,
else under the lock after the running and open-run answers; a superseding run is judged on its staged copy before the
old run is ended; a continued run checks its own staged copy only and is not judged again. The engine supplies four
inputs, each only to a procedure that declares it: `issue` (the issue number), `repo` (the tracker's repository slug),
`repo_root` (the project root) and `holder` (`<host>/<run id>` of the root run, which a child run inherits); a declared one with no value in the project is refused.

A new root run of a `--batch` child copies the batch's `stacks/<issue>.json`, when the file exists, into its directory as
`stack.json` (issue 2176; ADR-delivery-040) through `stacked_branch.write` (synced before the run is published), refusing a
path that exists and is not a stack record file (only an absent one means unstacked); a continued run keeps the copy it has,
whichever entry continues it, and a run created without the file is unstacked. A stop at `blocker-dropped` ends its detail
with a sentence naming the run's blocker.

A heavy command step (`heavy: true`) holds one of the host's build slots around its processes only, waiting in the root run's ledger as the `host-build` wait, which a stop request ends; an agent session holds one for its whole session unless its repository is in `build_slot_wrapped_repositories` (`agent_tools.hosts.build_slot`, ADR-delivery-042).

An agent step runs as one headless session (`engine_session`) in the project root: its role body, rendered prompt and a
session record are stored under the run's `sessions/`, the session holds one of the engine route's agent slots
(`engine_slots`; the slots of the root run's directory, or of the batch directory `deliver` was given, ADR-delivery-031)
from before `session_starting` to the end of its last launch, waiting with `wait_started` and
`wait_ended` (`host-slot`; a command step's declared `wait` brackets its process the same way) when none is free,
`session_starting` is on disk before the process is spawned, and a session that ends normally is graded only by the
`outcome_from` member of its structured reply, so neither the prose nor the exit code selects an outcome. A stored
reply's finding whose `rule` names no id of the platform or project standards layer is stored with `rule` blank when the
step's schema admits the blank, and the outcome is unchanged. A reading with no usable reply (none, or one that breaks
the schema, the step's `nonblank` rule, its `refuse` rule or its `grounded` rule, so a blank, a refused or an ungrounded answer is never an outcome) is a miss when `engine_session.is_miss` accepts its stdout: the same session is then resumed once
(`session_resuming`, `--resume <session>`, `REASK_PROMPT`) and a second miss grades `no-reply` with `{}` stored, its
measurements the sums of both launches (in a continued visit a miss is `no-reply` at once, see "Continuing"). Any other
reading with no usable reply is a `Fault`. A session denied a tool call (any tool, the resume launches included) is not
graded: its reply may rest on a check it never ran. It is asked once more on the same session (`--resume`,
`engine_session.denial_prompt`, stored as `<step>.<visit>.denied.prompt.md`, its record `.denied.json`); a second
denial, or a denial a bound or a usage-limit or API error came with, ends the run at the engine's own stop `tool-denied`
(need `owner-decision`, exit 3), its detail naming every distinct denied call of the visit and an open usage-limit wait
ended first. After that re-ask a miss is `no-reply`. A group or a call records one stop joining its members' or
children's. Before each launch, the resumes included, the host's settings are read again and a lifecycle guard hook that
is gone is a `Fault`. A session ended by a bound is graded `out-of-bounds` before any fault is considered: the bounds
are a turn or spend cap (`engine_session.CAP_SUBTYPES`) and the wall bound, the engine's own clock per role
(`engine_session.bounds`), past which `engine_session.launch` ends the session's group. Its stored result names the
bound (`wall-time` for the wall bound) and, when its transcript records a tool call, `doing`, the last one
(`session_spend.doing`); its measurements are recorded, and the engine never resumes or retries the step.

A command step runs within its command's wall bound (`CommandTable.wall_seconds`), counted from the spawn: past it the
step's group is killed, its stored result is `{"bound": "wall-time"}` and it is graded `out-of-bounds`. A command's
stderr is forwarded to the engine's own. A command that prints the verdict `out-of-bounds` is a `Fault`: only the engine grades a fired bound.

A session that hit a usage limit does not end the visit: the shell opens a `usage-limit` wait, then launches the same
session again (`--resume`, the same prompt, `session_resuming`) in the same visit, so the visit is counted once. Each
launch passes `CLAUDE_ACCOUNT_ANSWER`, the file the launcher answers in (`engine_session.read_answer`), and a launch
whose process started records `session_answered`. An inherited `CLAUDE_ACCOUNT` goes to every launch before the first
limit and is removed from every launch after it, so the launcher chooses the next account. The wait ends right before
the result is stored. The run ends at the engine's own stop `quota-wait` (need `retry`, exit 3, the wait left open) when
the launcher answers that every account is out (the wait then carries the resume time), or when an account that already
hit a limit in this visit hits one again; the engine opens no connection of its own for this. Any other API error is
retried once in the visit, after `API_RETRY_SECONDS`, the same way (`--resume`, no new visit; that pause also ends at once
on `engine_session.ending()`, raising `SystemExit(128 + SIGTERM)` and not `Stopped`, so a member in it never records a stop request); a usage limit never
consumes that retry and an API error never opens a wait, and a retried API error leaves an open `usage-limit` wait open,
so every `quota-wait` stop has one open. A second API error in the visit is the outcome `no-reply`: the stored result is
`{}` and the step's `on` must map it, else the run is a `Fault`.

A visit a killed engine left interrupted is continued in the same visit, after the stale-result rule and
`engine_core.reentry` have run first: its `step_entered` and `session_starting` stand, no `run_continued` is appended
and no new visit starts. The session recorded for the visit is launched again under the next attempt (2 plus its
`session_resuming` events), with `session_resuming` before every launch: `--resume <session>` with
`engine_session.CONTINUE_PROMPT` when a process of the visit had started, else `--session-id <session>` with the stored
`prompt.md`. The launch's prompt is stored as `sessions/<step>.<visit>.continue-<attempt>.prompt.md` when absent, and
each record as `.continue-<attempt>.json`. A miss on a continued launch is `no-reply` at once; a denial is asked again
once unless the visit's persisted `.denied.prompt.md` shows it already was; every later launch of the visit resumes. A
visit with a stored result (graded or not), a recorded stop after its entry (`quota-wait`, `tool-denied`,
`stopped-by-request`) or an all-out last launch is not resumed but rewound to a new visit, its `run_continued` clearing
the stop and closing an open usage-limit wait; a stored refusal records its `tool-denied` stop and launches nothing, and an
answered last launch (`session_answered`, its `.answered-<attempt>.answer` stored first) is handled again from that file,
never launched again (a miss whose re-ask was stored and not sent sends that re-ask once); any other launch, or one that saved a re-ask, resumes. A resumed visit appends no `run_continued`, so the continuing
call closes every wait the killed engine left open with a `wait_ended` of its kind (a usage-limit or `host-slot` wait)
before the visit launches. The same holds with earlier results stale when each stale step is a `read` command that
answers as it did (`engine_resume.unchanged`), and for a `call` visit a killed engine left interrupted (`engine_resume`, `_owed_at_entry`).

A `group` step runs its members beside each other, one thread each: each member records `step_entered`,
`process_started`, its stored result and `outcome_graded`, and no `transition_taken`; the group's own grade is recorded
once per visit from `Replay.graded`, before the shell acts on the next action, so a group of decide members, or one
graded then exhausted in one replay, is recorded too. A `call` step runs its child procedure once per item of `each`
(once with item `null` without `each`), each as a child run of its own: a run directory whose `run.json` names the
parent, with the procedures copied from the parent's staged copy. At most `parallel` child walks run at once; children
are admitted in list order, and admission stops at the first fault, while the children already admitted finish, and a
worker that cannot start stops admission the same way. The parent records a `call` event for each child before that
child walks (a child whose event cannot be recorded is removed unwalked), stores `{"items": [{"end", "item", "run"},
...]}` and the members its `returns` names (`engine_resume.returned`), and takes `engine_core.call_outcome` of the ends.
A fault in any child faults the parent with no call outcome. `engine status` reads the root run, never a child. A
group's and a call's wait runs under `engine_session.reaping`, and each returns to the main thread every `engine_stop.POLL_SECONDS` while each member's session watches `engine_session.ending()`, so a SIGTERM taken by any thread ends every live session, admits no further
child, starts no further step in any walk and exits 143 once the running steps end.

Before each visit of a `mutates: true` command or agent step, and before each visit of a group with a `mutates: true`
member (once for the group, recorded at the group's step), in a procedure naming a `keep_alive`, the shell runs it
(`KEEP_ALIVE_SECONDS`), recording a `keep_alive_ran` per call. It renews only on the verdict `renewed` with exit 0; an
`error` whose `transient` is the boolean `true` is called once more. Otherwise the run ends at `claim-lost` without
entering the step, its detail carrying the verdict and what the call printed on stdout and stderr.

Before every command it runs, keep-alive included, the shell has the lifecycle guard judge it, and a refusal is the outcome `refused` (issue 1515).

An outcome the step's `on` does not map is a `Fault` (a fired bound is graded first). A run ends with `run_done` or `stop_reached`, which names the restated findings of its transition (`engine_rounds.stop_names`).

Once the run exists and before its first step, `engine_housekeeping.housekeep` prunes the history and sweeps expired run
directories; a run that ends in done or a stop, or whose walk raises an error (the ledger records the stop `engine-fault`; `end` `fault`), then appends one history
line (`engine_housekeeping.record_history`) before its lock is released, and so does each child run. Neither changes the call's code or result line.

Single writer: under the issue's creation lock the shell takes `<run>/lock`, an exclusive `flock` held until its walk
ends, for the root run and for each child run (released on every path). The probe for a held run lock and every lock
taking (a new run's, a continued run's renewal and a child run's) happen under the creation lock, so no probe reads a
lock file between a lock and its write. A run whose lock is held makes the call exit `EXIT_RUNNING`.

Continuing: the issue's runs that are not done are found under the creation lock. Two or more are refused, naming them.
One is continued on its own procedure copy with the inputs of its `run.json`: a visit whose result is stored with its
outcome but lacks its grading or its transition (either may be the one a kill left; a group member's lacks only its
grading, the group's own grade being the core's) is first completed from the stored outcome, after a pending visit's
result file and staged event a kill left with no `result_stored` are recorded as staged (`engine_resume.adopt_staged`);
unless the walk is already `Done`, `engine_core.reentry` names the step to re-enter
and a `run_continued` event records it, except that when every stale step is a `read` command that answers as it did the
pending action stays in place and only its own entered visit is rewound (`engine_resume.pending_reentry`); the loop then
runs as for a new run. A mutating command step's `check` runs first on every visit that replays one a continue discarded
(`RunCommand.recheck`; a group member's likewise, and in the child runs of a call that replays one, the first visit of
each mutating command), under the same guard, wall bound and stop polling as the command: the outcome `absent` runs the
command, any other outcome stands for it, its document stored as the visit's result, and the keep-alive runs before that
check as before any visit of the step. A `result_stored` carries the visit's graded `outcome`. None are open: a new run is created. A copy the active commands refuse (`ProcedureRefused`) is migrated
first (`engine_migrate`, ADR-delivery-027; a swap a kill cut is finished before the copy is read): from `procedures_dir`
for a root run, from the parent's current copy for a child. A ledger that no longer replays through the source (a step it
entered is renamed or gone) does not stop the run while the source has its procedure: the migration appends
`procedure_reentered` (`engine_migrate`), the walk starts again at the step it names, and the continue goes on with that
step, a mutating one checked first. A migration that is `Moved` (the source lacks the run's procedure, or no step of it
survives, or the ledger reaches another pending action through it) ends a root run at the engine's own stop `procedure-moved` (need `owner-decision`, exit 3, a history line) at its
last entered step, its copy untouched and every later continue trying again; a child's raises `EngineStop`; each ends the leftover process groups of its run family first
(a stop request the holder accepted ends the root instead). The command outcomes and code are never pinned, they are the running process's. A walk that ends at `engine-updated`
(an installed file changed since the process started, `engine_reloading`; a command step that finished after one changed keeps its result and is named in `engine_reloading`'s `kept`, also before a `run_done` or stop that no later step precedes, issue 2729; ADR-delivery-058) is continued by
`engine deliver`, which execs the active `engine` on PATH (`engine._reload`); with none on PATH the stop stands, and a call walks its child runs on. The reloaded engine that
continues a run whose last stop is `engine-updated` appends `run_reloaded {from, to}` after the continue (`from` the `engine_reloading` event's fingerprint, `to` this process's),
which clears the folded stop (copying `kept` when the stop had one). That exec'd continue (`_adopt_started`, `engine_resume.reload_stop`) re-enters the pending action in place, with no rewind to the earliest stale `live` or `read` result (ADR-delivery-057); an owner's continue of a stop that stood keeps the rewind.

A root run that ends at a stop of need `owner-decision` parks its claim (`engine_runs.park_claim`: `forge-claim park`, which
marks it `stopped=<stop>`); one that ends at `merged-already` releases its claim (`engine_runs.release_merged`). A failed park or release is logged and never changes the stop.
The leftover rule, the start sweep and the process events a step leaves: see `engine_process_events`.

A stop that declares `round` is continued by the engine itself, in the same walk (`engine_rounds`, which derives the ledger inputs `answers` and `rounds`).

An `answer` (`engine deliver --answer`) continues a run stopped at a stop whose recorded `need` is `owner-decision` and rides on
the `run_continued` it appends, so a kill leaves both or neither; `engine_rounds.refuse_answer` refuses, under the creation lock
and before anything is written, a call with no open run, one at another stop (a `retry` or `nothing` one or one recorded
`answerable: false`) and one that replaces the run. A continue that appends no `run_continued` is a `Fault`; one that stops at `procedure-moved` says the answer is unrecorded.
The standing answer, `answered: true` and `answer_unread` are `engine_rounds`' (its module docstring); a run whose unread answer
has no reader on its route stops at `unread-answer` (`engine_rounds.route_reads`); a continue from a call whose one child stopped at `again` carries it (`engine_carry`).

A continued run whose procedure copy declares a `format` the engine does not read is superseded: it gets one `stop_reached` named `superseded` (need `nothing`) at its last
entered step (`deliver` when it entered none) and one history line, and the same call then creates a new run from `--procedures` and runs it; the line printed is the new
run's. A superseded run is never open, so it is never continued. A copy that differs only in content (its `SHA256SUMS` no longer matching) is continued, and a copy that does
not parse as a JSON object is refused as before, with nothing written. The issue is read once per call, before the creation lock (a failed read is no reading), and a new
root run's first event after its `run_started` trial record is the `issue_read` of it, written to its staged directory. An open run whose issue `engine_runs.moved` (in the same tracker) is superseded the same
way, unless it entered its landing; the leftover rule ends every run of its family, and the claim of every run replaced, for either cause, is released first (anything but `released` or `not_held` is a `Refused`,
nothing written).

A stop request (`engine stop`, `engine_stop`) is the file `<run>/stop-request` naming this lock's holder (`pid` and `started`). While a step's process runs (a command, an
agent session or the keep-alive), the shell polls it; a request for this holder ends that process's group, appends `stop_reached` named `stopped-by-request` (need `retry`)
for the pending step, then removes the file, and the call exits `EXIT_STOP` with the run left open. The cut visit records no result, grade or transition. The API-error retry
pause is polled too: a request in it ends the visit at once, with no resume. A request is published (`request_stop`) under one lock with the engine's recording of every end
of the run (`run_done` and each stop) and removal of the file, and the engine checks for a pending request under that lock, so a request that was accepted is honored and none
outlives the run. A run left at `engine-updated` accepts one while a process holds its lock (a reloaded engine walking a call's kept child runs on, or the old engine between
that stop and its lock release), and honors it the same way: the exec keeps the pid and the reloaded engine takes the lock under the `started` of the last holder when that is
its own process (`_adopt_started`), so a request in that window still names it.

Exit codes: `engine.py` lists them; `Fault` and `Refused` print nothing on stdout."""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait as wait_for_futures
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, ContextManager, Mapping

from agent_tools.delivery import (
    cut_save, engine_carry, engine_check, engine_commands, engine_core, engine_guard, engine_housekeeping,
    engine_ledger, engine_process_events, engine_reply, engine_resume, engine_rounds, engine_runnable, engine_runs,
    engine_session, engine_slots, engine_standards, engine_stop, engine_strays, engine_trials, engine_migrate, host_admission,
    procedure_terms, rule_reader, session_spend, stacked_branch, step_problems,
)
from agent_tools.delivery.engine_admission import Admission
from agent_tools.delivery.engine_commands import CommandTable, UnknownCommand
from agent_tools.delivery.engine_ledger import (
    creation_lock_path, lock_creation as _lock_creation, lock_holder, now as _now, release as _release, take_run_lock as _take_run_lock)
from agent_tools.delivery.engine_runs import Refused, load as _load
from agent_tools.project_contract import agent_platform, resolve_project
from agent_tools.hosts import build_slot
from agent_tools.verification import verified_tree

EXIT_DONE = 0
EXIT_FAULT = 1
EXIT_REFUSED = 2
EXIT_STOP = 3
EXIT_RUNNING = 4
KEEP_ALIVE_SECONDS = 1200
API_RETRY_SECONDS = 30
LOCK_NAME = "lock"
ENTRY = "deliver"
STARTER_ENV = "CLAUDE_CODE_SESSION_ID"
SUPPLIED_INPUTS = ("holder", "issue", "repo", "repo_root")
QUOTA_NEED = "retry"
ABSENT = "absent"
REPOSITORY_ENV = engine_session.REPOSITORY_ENV
STANDARDS_ROLES = frozenset({"planner", "implementer", "reviewer", "reviewer-lite"})  # the roles that write or review tests
NO_TOKENS = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}


class ProcedureRefused(Refused):
    """The check's verdict refused the procedure set; `document` is the refused line it printed."""

    def __init__(self, message: str, document: dict):
        super().__init__(message)
        self.document = document


class Fault(Exception):
    """The run could not continue; its events stay as recorded."""


def platform_revision(environ: Mapping[str, str]) -> str:
    """The package directory name above `AGENT_PLATFORM_ROOT`, or `source`."""
    root = environ.get("AGENT_PLATFORM_ROOT", "")
    return Path(root).parent.parent.name if root else "source"


def _guard(directory: str | None = None) -> engine_guard.Hook | engine_guard.Unavailable:
    return engine_guard.locate(engine_guard.settings_path(os.environ), directory)


OWNER_DECISION = "owner-decision"


def _host() -> str:
    return socket.gethostname().split(".")[0] or "unknown"


def _record(run_dir: Path, kind: str, **members: object) -> None:
    engine_ledger.append_event(run_dir, {"event": kind, "at": _now(), **members})


def core_events(run_dir: Path, ledger: list[dict], computed: frozenset[str] = frozenset()) -> list[dict]:
    """The core's events for a run's ledger events; every other ledger event is skipped.
    An `outcome_graded` of a step in `computed` (a group, graded by the core) is skipped. A `procedure_reentered` is a
    `reentered` carrying the highest visit each step has in the events before it. A `run_continued` with a `grant` is a
    `continued` with `granted` (issue 2573); the grant is `{"by": "lead" | "owner"}` and the event has no visit, or
    `CoreError` is raised, since the core reads `granted` as given and checks no shape. The one other `granted` (issue 2785)
    is a `run_continued` with no visit, an answer and no grant, whose step is not the step of the last `stop_reached`
    before it, when that stop is `stopped-by-request`: the answered continue of a landing request stop into the answer
    round, which discards the pending landing call and clears the visit counts as a grant does, with no grant recorded."""
    stored = {(e["step"], e["visit"]): e["result"] for e in ledger if e["event"] == "result_stored"}
    events: list[dict] = []
    stopped: dict = {}  # the last `stop_reached` seen
    for position, event in enumerate(ledger):
        if event["event"] == "stop_reached":
            stopped = event
        if event["event"] == "step_entered":
            events.append({"type": "entered", "step": event["step"]})
        elif event["event"] == "run_continued":
            grant = event.get("grant")
            if "grant" in event and (event.get("visit") is not None or not isinstance(grant, dict)
                                     or grant.get("by") not in engine_ledger.GRANTERS):
                raise engine_core.CoreError(f"run_continued carries the grant {grant!r} with visit {event.get('visit')!r}")
            answered = (event.get("visit") is None and event.get("answer") is not None and "grant" not in event
                        and stopped.get("stop") == engine_stop.STOPPED_BY_REQUEST and stopped["step"] != event["step"])
            events.append({"type": "continued", "step": event["step"], "visit": event.get("visit"),
                           **({"granted": True} if "grant" in event or answered else {})})
        elif event["event"] == "procedure_reentered":
            visits: dict[str, int] = {}
            for earlier in ledger[:position]:  # the highest visit any event recorded for each step, decides included
                if "step" in earlier and isinstance(earlier.get("visit"), int):
                    visits[earlier["step"]] = max(visits.get(earlier["step"], 0), earlier["visit"])
            events.append({"type": "reentered", "step": event["step"], "visits": visits})
        elif event["event"] == "outcome_graded" and event["step"] not in computed:
            relative = stored[(event["step"], event["visit"])]
            events.append({"type": "outcome", "step": event["step"], "visit": event["visit"],
                           "outcome": event["outcome"], "result": _load(run_dir / relative)})
    return events


def child_visits(run: str) -> dict[str, int]:
    """The visit of each step's result a child run holds at the end of its walk, after every rewind."""
    child = engine_ledger.runs_root() / run
    document = engine_ledger.read_run(child)
    procedure = _load(child / "procedure" / f"{document['procedure']}.json")
    events = core_events(child, engine_ledger.replay(child / "events.jsonl"), engine_core.group_ids(procedure))
    return engine_core.result_visits(procedure, engine_rounds.run_inputs(child, procedure, document["inputs"]), events)


def read_head(root: str) -> str | None:
    """The full commit id `HEAD` names in `root`, or None when it cannot be read; a variable that selects another repository is not passed on."""
    environ = {key: value for key, value in os.environ.items() if key not in REPOSITORY_ENV}
    try:
        done = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=root, env=environ,
                              stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    head = done.stdout.strip()
    return head if done.returncode == 0 and engine_ledger.HEAD_RE.fullmatch(head) else None


def _resolve() -> tuple[dict, CommandTable]:
    try:
        snapshot = resolve_project.resolve(None)
    except resolve_project.ContractError as error:
        raise Refused(f"{error.code}: {error.repair_id}") from error
    try:
        return snapshot, CommandTable.from_snapshot(snapshot)
    except procedure_terms.DeclarationError as error:
        raise Refused(str(error)) from error


def _admitted() -> int:
    try:
        return engine_slots.declared_slots()
    except host_admission.DeclarationError as error:
        raise Refused(f"{error.reason_code}: the host declaration does not admit the "
                      f"{host_admission.ENGINE_ROUTE} route, so no run starts") from error


def check_project_commands() -> tuple[str, ...]:
    """The project command ids `engine check` adds to the platform's: `engine deliver`'s inside an onboarded project."""
    try:
        snapshot = resolve_project.resolve(None)
    except resolve_project.ContractError as error:
        if error.code == "not_onboarded":
            procedure_terms.load_commands()  # a DeclarationError propagates
            return ()
        raise Refused(f"{error.code}: {error.repair_id}") from error
    return CommandTable.from_snapshot(snapshot).project_ids()


def _trials_of(run_dir: Path) -> dict[str, bool]:
    """The trial switches a run recorded on its first event, which a child run records too; every switch off when the
    run was made before the record, as its history line reads (`engine_trials`, `trial_report`), whatever the host has
    set now."""
    return engine_trials.recorded(engine_ledger.replay(run_dir / "events.jsonl"))


def _validate(directory: Path, table: CommandTable, caps: bool = False, entry: str = ENTRY, supplied: tuple = ()) -> dict:
    """`directory`'s `entry` procedure, checked and runnable or `Refused`; `caps` measures the size caps, whose breaches
    never refuse, `supplied` inputs."""
    absent = (None if (directory / f"{entry}.json").is_file()
              else Refused(f"no {entry}.json in the procedures directory {directory}"))
    try:
        _, document = engine_check.verdict(directory, table.project_ids(), caps=caps)
    except engine_check.CheckError as error:
        raise (absent or Refused(str(error))) from error
    if document.get("refusals"):
        first = document["refusals"][0]
        message = f"procedure {first['procedure']}, step {first['step']}: {first['defect']}, {first['detail']}"
        raise ProcedureRefused(message, document)
    if absent:
        raise absent
    try:
        procedure = _load(directory / f"{entry}.json")
    except (ValueError, OSError) as error:
        raise Refused(str(error)) from error
    engine_runnable.refuse_unrunnable(procedure, directory, SUPPLIED_INPUTS + engine_rounds.LEDGER_INPUTS + supplied, entry)
    return procedure


def _running(runs: list[Path], issue: int) -> tuple[int, dict] | None:
    """The `EXIT_RUNNING` answer when a lock of any of `runs` is held, else None."""
    for existing in runs:
        holder = lock_holder(existing)
        if holder is not None:
            return EXIT_RUNNING, {
                "detail": f"The {ENTRY} procedure of issue {issue} is already running "
                          f"as process {holder['pid']}.",
                "end": None, "need": None,
                "process": {"pid": holder["pid"], "started": holder["started"]},
                "run": existing.name}
    return None


def _supersede(run_dir: Path, clock: Callable[[], datetime]) -> None:
    """End a run whose copy is unreadable or whose issue moved: one stop at its last entered step, one history line."""
    with engine_stop.publication(run_dir):
        _record_stop(run_dir, _last_entered(run_dir), procedure_terms.SUPERSEDED, "nothing", "", False)
    engine_housekeeping.record_history(run_dir, clock)


def _last_entered(run_dir: Path) -> str:
    """The step the run entered last (`deliver` when it entered none)."""
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    return next((e["step"] for e in reversed(ledger) if e["event"] == "step_entered"), ENTRY)


def _moved_detail(run_dir: Path, moved: engine_migrate.Moved) -> str:
    return f"Run {run_dir.name}: its copy is refused by the active commands and the active procedures do not continue it ({moved.reason})."


def deliver(issue: int, procedures_dir: Path, *, entry: str = ENTRY,
            clock: Callable[[], datetime] | None = None,
            tracker: engine_housekeeping.Tracker | None = None,
            answer: str | None = None, reader: Callable[[int], engine_housekeeping.IssueReading] | None = None,
            batch: Path | None = None, grant: str | None = None) -> tuple[int, dict]:
    procedures_dir = Path(procedures_dir)
    for name in verified_tree.SELECTION_ENVIRONMENT:
        if os.environ.get(name):  # the test `verified_tree` applies: an empty one narrows nothing
            del os.environ[name]
            sys.stderr.write(f"engine: removed {name} from the delivery's environment: "
                             "its verification is never narrowed\n")
    installed = installed_fingerprint()  # before anything is read: a file replaced later is a change the walk sees
    snapshot, table = _resolve()
    project = snapshot["project"]["id"]
    clock = clock or (lambda: datetime.now(timezone.utc))
    identity = engine_housekeeping.tracker_identity(snapshot["bindings"]["tracker"])
    tracker_factory = ((lambda: tracker) if tracker is not None else (lambda: engine_housekeeping.default_tracker(
        snapshot["bindings"]["tracker"], snapshot["project"]["root"])))
    guard = _guard()
    if isinstance(guard, engine_guard.Unavailable):
        # Refused before the runs root or any run is created; a held run lock answers first.
        try:
            running = _running(engine_ledger.find_runs(engine_ledger.runs_root(), issue, project), issue)
        except (engine_ledger.LedgerError, OSError, KeyError) as error:
            raise Refused(str(error)) from error
        if running is not None:
            return running
        raise Refused(f"the host's settings load no lifecycle guard hook, so no run starts: {guard.reason}")
    supplied = {"issue": issue, "repo": snapshot["bindings"]["tracker"].get("repo_slug"),
                "repo_root": snapshot["project"]["root"]}
    reading = engine_runs.read_issue(lambda: reader or engine_housekeeping.default_issue_reader(
        snapshot["bindings"]["tracker"], snapshot["project"]["root"]), issue)
    slots = _admitted()
    holder = {"pid": os.getpid(), "started": _now()}
    held: list[int] = []
    continued = adopted = reloaded = False
    moved = None
    replaced: Path | None = None

    def stage(staged: Path) -> None:
        # The copy that runs is the copy checked; the lock is held before the run is visible.
        if _validate(staged / "procedure", table, caps=True, entry=entry)["inputs"] != procedure["inputs"]:
            raise Refused(f"the {entry} procedure changed while its run was created")
        if reading is not None:  # the baseline a later call compares the issue with (`engine_runs.moved`)
            _record(staged, "issue_read", state=reading.state, digest=reading.digest)
        held.append(_take_run_lock(staged, holder["started"]))
        stacked = None if batch is None else Path(batch) / "stacks" / f"{issue}.json"
        if stacked is not None and os.path.lexists(stacked):  # only an absent file means unstacked (issue 2176)
            try:  # a new root run of a stacked issue records its blocker, durably, through the one writer
                stacked_branch.write(staged, stacked_branch.read_file(stacked))
            except stacked_branch.StackError as error:
                raise Refused(f"{stacked}: {error}") from error
        if replaced is not None:
            # The replacement is judged on the bytes it publishes, before the
            # unreadable-format run it replaces is ended.
            old = _take_run_lock(replaced, holder["started"])
            try:
                _end_family(replaced)  # a killed engine's child run may have a fix still running
                # its claim ends first (a failure refuses, nothing written), so the new run acquires its own
                engine_runs.release_claim(table, guard, replaced, supplied["repo"], issue)
                _supersede(replaced, clock)
            finally:
                os.close(old)

    checked = None
    engine_strays.sweep(engine_ledger.runs_root(), _now)  # the strays of every run whose lock is free are ended
    try:
        root = engine_ledger.runs_root()
        if not os.path.lexists(creation_lock_path(root, issue)) and not engine_ledger.find_runs(root, issue, project):
            # A new run's set is judged before the runs root or the issue's creation lock exists; when either exists the
            # judgement waits for the lock, so a running or open run answers first.
            checked = _validate(procedures_dir, table, caps=True, entry=entry)
    except (engine_ledger.LedgerError, OSError, KeyError) as error:
        raise Refused(str(error)) from error
    try:
        creation = _lock_creation(issue)
        try:
            # Run ids order only to the second, so no one run is the newest: every
            # run of the issue is checked, a held lock before an unfinished run.
            runs = engine_ledger.find_runs(engine_ledger.runs_root(), issue, project)
            running = _running(runs, issue)
            if running is not None:
                return running
            open_runs = engine_runs.open_runs(runs)
            if len(open_runs) > 1:
                raise Refused(f"runs {', '.join(run.name for run in open_runs)} of issue "
                              f"{issue} are all open; the engine continues one run only")
            if open_runs:
                engine_migrate.finish(open_runs[0])  # a swap cut by a kill: `procedure/` may be absent or old
            replaced = engine_runs.replacement(open_runs, reading, identity)
            engine_rounds.refuse_repeated(open_runs, replaced, answer)  # before any write: the run's files keep their bytes
            engine_rounds.refuse_grant(open_runs, replaced, answer, grant)  # likewise: a grant, or a plain continue of a spent round
            if answer is not None and grant is None and not (open_runs and replaced is None):
                engine_rounds.refuse_answer(open_runs, replaced)
            if open_runs and replaced is None:
                run_dir = open_runs[0]
                recorded = engine_ledger.read_run(run_dir)
                adopted = _adopt_started(run_dir, holder)
                held.append(_take_run_lock(run_dir, holder["started"]))
                if answer is not None and grant is None:  # after the swap is finished: the run's last event is the stop it answers
                    engine_rounds.refuse_answer(open_runs, replaced)
                try:
                    _validate(run_dir / "procedure", table, entry=recorded["procedure"])
                    if engine_migrate.lags(run_dir / "procedure", procedures_dir, recorded["procedure"]):  # issue 2301
                        raise ProcedureRefused("a stop of the run's copy re-enters another step than the active procedures'", {})
                except ProcedureRefused:  # the copy it records is checked
                    moved = engine_migrate.migrate(run_dir, procedures_dir, table)
                    if isinstance(moved, engine_migrate.Kept) and not engine_migrate.lags(run_dir / "procedure", procedures_dir, recorded["procedure"]):
                        raise
                    moved = moved if isinstance(moved, engine_migrate.Moved) else None
                inputs = recorded["inputs"]
                continued = True
            else:
                procedure = checked if checked is not None else _validate(procedures_dir, table, caps=True, entry=entry)
                now = datetime.now(timezone.utc)
                token = "".join(secrets.choice(engine_ledger.TOKEN_ALPHABET) for _ in range(4))
                host = _host()
                supplied["holder"] = f"{host}/{engine_ledger.make_run_id(issue, now, token)}"
                inputs = {name: supplied[name] for name in procedure["inputs"]
                          if name not in engine_rounds.LEDGER_INPUTS}
                for name, value in inputs.items():
                    if value is None:
                        raise Refused(f"input {name} has no value in this project")
                run_dir = engine_ledger.create_run(
                    project=project, issue=issue, procedure=entry,
                    procedures_dir=procedures_dir,
                    platform_revision=platform_revision(os.environ),
                    host=host, inputs=inputs, now=now, token=token,
                    tracker=identity, before_publish=stage,
                    starter=os.environ.get(STARTER_ENV) or None,
                    trials=engine_trials.read(os.environ))
        finally:
            os.close(creation)
    except (engine_ledger.LedgerError, OSError, KeyError, engine_trials.TrialError) as error:
        _release(held)
        raise Refused(str(error)) from error
    except BaseException:
        _release(held)
        raise
    try:
        if moved is not None:
            return _parked(table, guard, run_dir, supplied["repo"], issue, _stop_moved(run_dir, moved, holder, clock, answer))
        if continued:
            origin = engine_resume.reload_origin(run_dir)
            parked = _parked_stop(run_dir)
            reloaded = adopted and engine_resume.reload_stop(run_dir)  # the exec of `_reload`, not an owner's continue
            try:
                _continue(run_dir, table, inputs, answer, grant, reloaded=reloaded)
            except (engine_session.EngineStop, engine_stop.Stopped):
                raise
            except Exception as error:  # a recovery grading that raises ends the run at the stop, as a walk's error does
                if not engine_session.ending():
                    engine_ledger.record_fault(run_dir, error)
                raise Fault(str(error) or type(error).__name__) from error
            if origin is not None:
                engine_ledger.append_event(run_dir, {"event": "run_reloaded", "at": _now(),
                                                     "from": origin["from"], "to": dict(installed),
                                                     **({"kept": origin["kept"]} if "kept" in origin else {})})
        engine_housekeeping.housekeep(project=project, run=run_dir.name, clock=clock,
                                      tracker=tracker_factory, identity=identity)
        return _parked(table, guard, run_dir, supplied["repo"], issue,
                       _walk_recorded(run_dir, table,
                                      _Scope(run_dir, holder, slots, installed, run_dir if batch is None else Path(batch),
                                              tuple(snapshot["bindings"]["paths"]["standards"]), supplied["repo"], reloaded),
                                      clock, renew_first=continued and parked, retry_unrelated=True))
    except _WALK_ERRORS as error:
        raise Fault(str(error)) from error
    finally:
        _release(held)


def _parked(table: CommandTable, guard: engine_guard.Hook, run_dir: Path, repo: str | None, issue: int,
            ended: tuple[int, dict]) -> tuple[int, dict]:
    """`ended` (a root run's end), after its claim is parked when the run stopped for the owner's decision, or released when it ended at `merged-already`."""
    code, line = ended
    if code == EXIT_STOP and line.get("need") == OWNER_DECISION:
        engine_runs.park_claim(table, guard, run_dir, repo, issue, line["end"])
    elif code == EXIT_STOP and line.get("end") == "merged-already":
        engine_runs.release_merged(table, guard, run_dir, repo, issue)
    return ended


def _parked_stop(run_dir: Path) -> bool:
    """Whether the run's last stop is one for the owner's decision, which `_parked` left its claim marked `stopped` at."""
    stops = [e for e in engine_ledger.replay(run_dir / "events.jsonl") if e["event"] == "stop_reached"]
    return bool(stops) and stops[-1]["need"] == OWNER_DECISION


def _adopt_started(run_dir: Path, holder: dict[str, object]) -> bool:
    """Keep the last lock holder's `started` when that holder is this process (true): the exec of `engine._reload` keeps its pid.

    The holder's `started` may be taken any time after this process began, so `engine_stop.began_by` decides: a pid
    another process reused began after that `started` and is refused, so only the exec'd process is adopted."""
    previous = engine_ledger.read_holder(run_dir)
    adopted = (previous is not None and previous["pid"] == holder["pid"]
               and engine_stop.began_by(previous["pid"], previous["started"]))
    if adopted:
        holder["started"] = previous["started"]
    return adopted


def _stop_moved(run_dir: Path, moved: engine_migrate.Moved, holder: Mapping[str, object],
                clock: Callable[[], datetime], answer: str | None = None) -> tuple[int, dict]:
    """End a root run at `procedure-moved`, after the process groups of its whole family stop; a request the
    holder accepted meanwhile ends it instead."""
    _end_family(run_dir)
    code, line = _stop(run_dir, _last_entered(run_dir), procedure_terms.PROCEDURE_MOVED,
                       procedure_terms.PROCEDURE_MOVED_NEED, _moved_detail(run_dir, moved) + engine_rounds.unrecorded(answer),
                       lambda: engine_stop.requested(run_dir, holder))
    engine_housekeeping.record_history(run_dir, clock)
    return code, line


def _end_family(run_dir: Path) -> None:
    """End the leftover process group of the run and of every child run its `call` events name."""
    for one in engine_runs.family(run_dir):
        _end_leftover(one)


def _end_leftover(run_dir: Path) -> None:
    """End the process group a killed engine left running for the run's interrupted visit."""
    state = engine_ledger.fold(engine_ledger.read_run(run_dir), engine_ledger.replay(run_dir / "events.jsonl"),
                               engine_stop.same_process)
    if state.process is not None and state.alive:
        engine_stop.end_leftover(state.process["pid"])


def _continue(run_dir: Path, table: CommandTable, inputs: dict, answer: str | None = None,
              grant: str | None = None, reloaded: bool = False) -> None:
    """Record where the run's next walk re-enters; a stored but ungraded visit is graded first.
    An `answer` rides on the `run_continued` appended, and so does a `grant` (issue 2573), so each is recorded with it or
    not at all; no append is a `Fault`. A stop by request takes an answer and never a grant (issue 2785): `_continue_at`
    records it at the landing's answer round or at the step it re-entered. A request accepted as the walk reached `Done`
    leaves nothing to re-enter and no step to read the answer: the continue ends the run done and records no answer."""
    before = len(engine_ledger.replay(run_dir / "events.jsonl")) if answer is not None else 0
    finished = _continue_at(run_dir, table, inputs, answer, grant, reloaded)
    if answer is not None and not finished and not any(
            e["event"] == "run_continued" and e.get("answer") == answer and e.get("grant", {}).get("by") == grant
            for e in engine_ledger.replay(run_dir / "events.jsonl")[before:]):
        raise Fault("the answer was not recorded, because the run did not continue at its stop"
                    if grant is None else "the grant was not recorded, because the run did not continue at its stop")


def answers_landing(procedure: dict, stopped: str) -> bool:
    """Whether an answer at a request stop of step `stopped` goes to the procedure's answer round (issue 2785): the step is
    of the `grant.stage`, and is not the round itself, whose own request stop re-enters it like any other."""
    granting = procedure.get("grant", {})
    return stopped != granting.get("step") and any(
        step["id"] == stopped and step["stage"] == granting.get("stage") for step in procedure["steps"])


def _continue_at(run_dir: Path, table: CommandTable, inputs: dict, answer: str | None, grant: str | None = None,
                 reloaded: bool = False) -> bool:
    """Record the `run_continued` that re-enters the run, or none when the interrupted visit goes on in place, and say whether the walk is already `Done`; a `reloaded` run (the engine's own exec, `engine_resume.reload_stop`) re-enters the pending action whatever the stale results before it."""
    _end_leftover(run_dir)
    procedure = _load(run_dir / "procedure" / f"{engine_ledger.read_run(run_dir)['procedure']}.json")
    last = engine_ledger.last_decisive(engine_ledger.replay(run_dir / "events.jsonl")) or {}
    asked = answer is not None and last.get("event") == "stop_reached" and last["stop"] == engine_stop.STOPPED_BY_REQUEST
    if grant is not None or (asked and answers_landing(procedure, last["step"])):  # issue 2573: a granted continue enters the procedure's grant step with no visit and nothing resumed
        # issue 2785: so does the answer at a landing request stop, with no grant; a stop at the round itself re-enters it
        _record(run_dir, "run_continued", step=procedure["grant"]["step"], answer=answer,
                **({"grant": {"by": grant}} if grant is not None else {}))
        return False
    inputs = engine_rounds.run_inputs(run_dir, procedure, inputs)
    steps = {item["id"]: item for item in procedure["steps"]}
    computed = engine_core.group_ids(procedure)
    members = {member["step"] for name in computed for member in steps[name]["members"]}
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    ledger = engine_resume.adopt_staged(
        run_dir, ledger, engine_core.replay(procedure, inputs, core_events(run_dir, ledger, computed)).action)
    since = next((i + 1 for i in range(len(ledger) - 1, -1, -1) if ledger[i]["event"] == "procedure_reentered"), 0)
    # the visits before a re-entry were made under another copy of the procedure: none is graded again
    for entry in [e for e in ledger[since:] if e["event"] == "step_entered" and e["step"] not in computed]:
        name, visit = entry["step"], entry["visit"]
        stored = [e for e in ledger if e["event"] == "result_stored"
                  and (e["step"], e["visit"]) == (name, visit) and "outcome" in e]
        here = [e for e in ledger if e["event"] in ("outcome_graded", "transition_taken")
                and (e["step"], e["visit"]) == (name, visit)]
        graded = any(e["event"] == "outcome_graded" for e in here)
        moved = any(e["event"] == "transition_taken" for e in here) or name in members
        if (stored or graded) and not (graded and moved):
            if stored and not graded:
                step_problems.recover(run_dir, name, visit, os.environ)  # a kill before the grade left entries unsent
            outcome = next(e["outcome"] for e in here) if graded else stored[0]["outcome"]
            _graded(run_dir, steps[name], visit, outcome, graded=graded, moved=moved,
                    member=name in members, bound=outcome == procedure_terms.OUT_OF_BOUNDS)
            ledger = engine_ledger.replay(run_dir / "events.jsonl")
    events = core_events(run_dir, ledger, computed)
    action = engine_core.replay(procedure, inputs, events).action
    if isinstance(action, engine_core.Done):
        return True
    last = engine_ledger.last_decisive(ledger) or {}
    if isinstance(action, engine_core.Stop) and (last.get("event") != "stop_reached" or last["stop"] in procedure_terms.WALKED_ON):
        return False  # the owner never saw this stop (an engine stop the walk recorded in its place is not it): the walk reports it
    point = engine_core.reentry(procedure, inputs, events)

    def same_read(stale: tuple[str, ...]) -> bool:
        return engine_resume.unchanged(
            procedure, inputs, ledger, stale, run_dir=run_dir,
            events=lambda part: core_events(run_dir, part, computed),
            rerun=lambda pending: engine_commands.run(
                table, pending.command, pending.subcommand, pending.args, guard=_guard(),
                on_start=lambda pid: None, timeout=table.wall_seconds(pending.command),
                model=pending.model))

    def end_waits() -> None:
        for wait in engine_resume.open_waits(ledger):  # no run_continued closes what the killed engine left open
            _record(run_dir, "wait_ended", wait=wait)

    if (not asked and isinstance(action, engine_core.StartSession)
            and engine_resume.resumed(run_dir, ledger, action.step, action.visit) is not None
            and ((action.step, action.visit) == (point.step, point.visit) or same_read(point.stale))):
        end_waits()
        return False  # the interrupted visit resumes its own session: no rewind, no new visit
    if (not asked and isinstance(action, engine_core.RunCall) and engine_resume.named_children(ledger, action.step, action.visit)
            and (reloaded or (action.step, action.visit) == (point.step, point.visit) or same_read(point.stale))):
        return False  # the interrupted call walks its child runs again in place: no rewind, no new child run
    if (not asked and not isinstance(action, engine_core.Stop) and point.stale
            and (point.step, point.visit) != (action.step, action.visit) and (reloaded or same_read(point.stale))):
        point = engine_resume.pending_reentry(action, ledger)  # a reload or an unchanged read leaves the pending action in place
        if point is None:
            end_waits()
            return False  # the pending action was never entered, so nothing is rewound
    if (isinstance(action, engine_core.Stop) and point.stale
            and (again := engine_core.again(procedure, inputs, events)) is not None and same_read(point.stale)):
        point = again  # an unchanged read leaves the stop's `again` step to re-enter
    carry = engine_carry.carried_child(run_dir, ledger, procedure, read_head)
    given = {"visit": point.visit, "answer": answer, "carry": carry}
    _record(run_dir, "run_continued", step=point.step, **{k: v for k, v in given.items() if v is not None})
    return False


def _record_grades(run_dir: Path, ledger: list[dict], graded: tuple[engine_core.Graded, ...]) -> None:
    """Record each group grade the ledger lacks: its `outcome_graded`, then its `transition_taken`."""
    recorded = {(e["step"], e["visit"]) for e in ledger if e["event"] == "outcome_graded"}
    for grade in graded:
        if (grade.step, grade.visit) in recorded:
            continue
        _record(run_dir, "outcome_graded", step=grade.step, visit=grade.visit, outcome=grade.outcome)
        _record(run_dir, "transition_taken", step=grade.step, visit=grade.visit, outcome=grade.outcome, to=grade.target)


@dataclass(frozen=True)
class _Scope:
    """What every walk of a run shares: the root run's directory, which holds the stop request
    and the agent slots, the lock holder the request names, and the slots the host admits."""

    root: Path
    holder: Mapping[str, object]
    slots: int
    installed: Mapping[str, str | None]
    slot_root: Path  # whose `slots/` the sessions hold: the root run's directory, or a batch's directory
    standards: tuple[str, ...] = ()  # the contract's `paths.standards`, as the run resolved it
    repo: str | None = None  # the tracker's `repo_slug`
    reloaded: bool = False  # this process is the exec of `engine._reload`: a child's `engine-updated` stop goes on in place
    kept: list = field(default_factory=list)  # command steps (`{step, visit, minutes, heavy}`) that finished after an installed file changed, in any walk of the process

    def stop(self) -> bool:
        return engine_stop.requested(self.root, self.holder)


def installed_fingerprint() -> dict[str, str | None]:
    """The sha256 of each installed file the process depends on (`$HOME/.agents/share/<name>`), None if missing."""
    share = Path(os.environ.get("HOME", "")) / ".agents/share"
    return {name: _sha256(share / name) for name in ("platform-revision.json", "host-declaration.json")}


def _sha256(path: Path) -> str | None:
    """The file's sha256; None when it is missing, vanishes or cannot be read (a later change still differs)."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


_WALK_ERRORS = (Fault, engine_ledger.LedgerError, engine_core.CoreError, UnknownCommand, OSError, ValueError, KeyError)


def _walk_recorded(run_dir: Path, table: CommandTable, scope: _Scope, clock: Callable[[], datetime], recheck: bool = False,
                   renew_first: bool = False, retry_unrelated: bool = False) -> tuple[int, dict]:
    """`_walk` the run, then append its history line: done or a stop, or the fault (any other error: the run ends at
    the stop `engine-fault`, unless the engine is ending). A stop the parent records is re-raised untouched. A root run (`retry_unrelated`) ending at `verify-unrelated` is continued once (`engine_ledger.unrelated_retry_due`)."""
    try:
        code, line = _walk(run_dir, table, scope, recheck, renew_first)
        if (retry_unrelated and code == EXIT_STOP and line.get("end") == procedure_terms.VERIFY_UNRELATED
                and engine_ledger.unrelated_retry_due(engine_ledger.replay(run_dir / "events.jsonl"))):
            _continue(run_dir, table, engine_ledger.read_run(run_dir)["inputs"])
            code, line = _walk(run_dir, table, scope)
    except (engine_session.EngineStop, engine_stop.Stopped):
        raise
    except Exception as error:
        engine_housekeeping.record_history(run_dir, clock, fault=True)
        if not engine_session.ending():
            engine_ledger.record_fault(run_dir, error)
        if isinstance(error, _WALK_ERRORS):
            raise
        raise Fault(str(error) or type(error).__name__) from error
    if code in (EXIT_DONE, EXIT_STOP):
        engine_housekeeping.record_history(run_dir, clock)
    return code, line


def _walk(run_dir: Path, table: CommandTable, scope: _Scope,
          recheck: bool = False, renew_first: bool = False) -> tuple[int, dict]:
    """Walk the run to its end. With `renew_first` (a continued run), the claim is renewed before the first step, which
    removes the `stopped` mark `forge-claim park` left, so a run that works again no longer reads as parked."""
    run = engine_ledger.read_run(run_dir)
    name = run["procedure"]
    procedure = _load(run_dir / "procedure" / f"{name}.json")
    stop = scope.stop
    steps = {item["id"]: item for item in procedure["steps"]}
    computed = engine_core.group_ids(procedure)
    ran = 0
    first = True  # the answered-continue check below is made for the first step and for each call over no item
    while True:
        ledger = engine_ledger.replay(run_dir / "events.jsonl")
        inputs = engine_rounds.run_inputs(run_dir, procedure, run["inputs"])
        try:
            walk = engine_core.replay(procedure, inputs, core_events(run_dir, ledger, computed))
        except engine_core.CoreError as error:
            _record_grades(run_dir, ledger, error.graded)
            raise
        _record_grades(run_dir, ledger, walk.graded)
        _record_core_transitions(run_dir, ledger, walk)
        action = walk.action
        if isinstance(action, engine_core.Done):
            _note_kept(run_dir, scope)
            with engine_stop.publication(run_dir):  # a request is honored or published after
                if stop():
                    return _record_stop(run_dir, walk.transitions[-1].step, "", "", "", True)
                unread = engine_rounds.record_unread(run_dir)
                _record(run_dir, "run_done")
            return EXIT_DONE, {
                "detail": " ".join([f"The {name} procedure reached done after {ran} step "
                                    f"{'visit' if ran == 1 else 'visits'}.", *engine_ledger.reports(run_dir, _load)])
                + engine_rounds.unread_sentence(unread),
                "end": "done", "need": None, "run": run_dir.name}
        if isinstance(action, engine_core.Stop):
            if "round" in procedure["stops"][action.name]:
                engine_rounds.next_round(run_dir, procedure, inputs,
                                         core_events(run_dir, ledger, computed), action.name)
                continue
            _note_kept(run_dir, scope)
            step = walk.transitions[-1].step
            named = engine_rounds.stop_names(run_dir, ledger, walk.transitions[-1])
            look = engine_rounds.stop_look(run_dir, ledger, walk.transitions[-1])
            answerable = procedure["stops"][action.name].get("answerable", True)
            repeated = (run.get(engine_ledger.PARENT_MEMBER) is None and steps.get(step, {}).get("kind") == "call"
                        and steps[step].get("procedure") in engine_rounds.BUILD_PROCEDURES
                        and engine_rounds.repeated_stop(ledger, action.name, action.need, named, step, answerable))
            return _stop(run_dir, step, action.name, action.need,
                         f"The {name} procedure stopped at step {step} with {action.name}, which needs {action.need}."
                         + engine_rounds.named_sentence(named) + _dropped_sentence(run_dir, action.name)
                         + engine_rounds.blocked_sentence(run_dir, ledger, procedure, walk.transitions[-1]),
                         stop, named, look,
                         engine_carry.stop_head(run_dir, procedure, action.name, read_head), repeated, answerable,
                         next((c for _, c in engine_rounds.call_children(ledger, walk.transitions[-1]) if engine_resume.ended(engine_ledger.runs_root() / c) not in (None, engine_resume.DONE)), None))
        empty = isinstance(action, engine_core.RunCall) and action.items == ()  # launches no child: its items are known now
        if ((first or empty) and engine_rounds.unread_standing(run_dir) is not None and not engine_rounds.route_reads(
                run_dir / "procedure", procedure, action.step, empty)):
            return _stop(run_dir, action.step, procedure_terms.UNREAD_ANSWER, procedure_terms.UNREAD_ANSWER_NEED,
                         "The run did not go on: no step it would run next reads your instruction, so it stopped "
                         "before it. Continue without an answer to go on.", stop)
        first = False
        _refuse_when_ending(run_dir, action.step)
        if (now := installed_fingerprint()) != scope.installed:
            return _engine_updated(run_dir, action.step, scope, now)
        action = engine_resume.forced(action, steps, recheck)
        mutable = ([member["step"] for member in steps[action.step]["members"]]
                   if isinstance(action, engine_core.RunGroup)
                   else [action.step] if isinstance(action, (engine_core.StartSession, engine_core.RunCommand)) else [])
        try:
            if renew_first and "keep_alive" in procedure:
                renew_first = False
                _unpark(run_dir, table, procedure, inputs, action.step, action.visit, stop)
            if "keep_alive" in procedure and any(steps[each].get("mutates") is True for each in mutable):
                lost = _renew(run_dir, table, procedure, inputs, action.step, action.visit, stop)
                if lost is not None:
                    return lost
            if isinstance(action, engine_core.StartSession):
                stopped = _visit_session(run_dir, table, steps[action.step], action, scope,
                                         resumed=engine_resume.resumed(run_dir, ledger, action.step, action.visit))
                if stopped is not None:
                    return stopped
                ran += 1
            elif isinstance(action, engine_core.RunCommand):
                _visit_kept(run_dir, table, steps[action.step], action, scope)
                ran += 1
            elif isinstance(action, engine_core.RunGroup):
                _group(run_dir, table, steps, action, scope)
                ran += len(action.members)
            elif isinstance(action, engine_core.RunCall):
                _call(run_dir, table, run, steps[action.step], action, scope)
            else:
                raise Fault(f"step {action.step} needs {type(action).__name__}, which the engine does not run yet")
        except engine_stop.Stopped:
            return _stopped(run_dir, action.step)
        except engine_session.EngineStop as ended:
            if not isinstance(action, (engine_core.RunGroup, engine_core.RunCall)):
                raise
            # the engine's own stop of a group or call, recorded once its members or children ended: a member's
            # step names it, else the group's or call's; a child's kept step reaches this run's ledger first
            _note_kept(run_dir, scope)
            return _stop(run_dir, ended.step or action.step, ended.name, ended.need, ended.detail, stop)


def _visit_kept(run_dir: Path, table: CommandTable, step: dict, action: engine_core.RunCommand, scope: _Scope,
                member: bool = False) -> None:
    """`_visit` the command step; one that finished after an installed file changed keeps its result (issue 2729) and
    is noted in `scope.kept` for `_engine_updated`, whichever walk (a group member's, a child run's) ran it."""
    began = time.monotonic()
    _visit(run_dir, table, step, action, scope.stop, member=member, root=scope.root, repository=scope.repo)
    if installed_fingerprint() != scope.installed:
        scope.kept.append({"step": action.step, "visit": action.visit, "minutes": int((time.monotonic() - began) // 60),
                           "heavy": step.get("heavy") is True})


def _reloading(run_dir: Path, scope: _Scope, now: Mapping[str, str | None]) -> dict | None:
    """Append `engine_reloading`, naming the step kept across the change (`scope.kept`) when one finished after it, and
    return that step. The verification round (`heavy`, then the longest) is named whatever order the steps ended in."""
    kept = None
    if scope.kept:
        best = max(reversed(scope.kept), key=lambda each: (each["heavy"], each["minutes"]))
        kept = {member: best[member] for member in ("step", "visit", "minutes")}
    engine_ledger.append_event(run_dir, {"event": "engine_reloading", "at": _now(), "from": dict(scope.installed),
                                         "to": dict(now), **({"kept": kept} if kept else {})})
    return kept


def _note_kept(run_dir: Path, scope: _Scope) -> None:
    """A run that ends or stops with no further step still shows the step it kept: `engine_reloading` is appended
    before its `run_done` or `stop_reached`, only when a step finished after an installed file changed."""
    if scope.kept:
        _reloading(run_dir, scope, installed_fingerprint())


def _engine_updated(run_dir: Path, step: str, scope: _Scope, now: Mapping[str, str | None]) -> tuple[int, dict]:
    """The stop before `step` when an installed file changed since the process started: `step` is not entered. The
    verification step that finished under this engine across the change keeps its result (issue 2729):
    `engine_reloading` carries it as `kept` and the detail names the step and its minutes."""
    kept = _reloading(run_dir, scope, now)
    done = "" if kept is None else (f" Step {kept['step']} finished under this engine in {kept['minutes']} "
                                    f"minute{'' if kept['minutes'] == 1 else 's'} and its result is kept.")
    return _stop(run_dir, step, procedure_terms.ENGINE_UPDATED, procedure_terms.ENGINE_UPDATED_NEED,
                 f"Run {run_dir.name} stopped before step {step}: an installed file changed since this engine started." + done,
                 scope.stop)


def _refuse_when_ending(run_dir: Path, step: str) -> None:
    """A fault when the engine is ending: nothing is entered or dispatched after that."""
    if engine_session.ending():
        raise Fault(f"run {run_dir.name} stops before step {step}: the engine is ending")


def _record_core_transitions(run_dir: Path, ledger: list[dict], walk: engine_core.Replay) -> None:
    """Append the `transition_taken` of each walk transition the ledger lacks, in order, keyed by step and the core's
    visit number (a rewind never reuses it): the `decide` and exhausted-entry ones; a command visit writes its own in
    `_visit` and a group's grade is `_record_grades`'s."""
    taken = {(event["step"], event["visit"]) for event in ledger if event["event"] == "transition_taken"}
    taken |= {(grade.step, grade.visit) for grade in walk.graded}
    for transition in walk.transitions:
        if (transition.step, transition.visit) not in taken:
            _record(run_dir, "transition_taken", step=transition.step, visit=transition.visit,
                    outcome=transition.outcome, to=transition.target,
                    **({"dropped": list(transition.dropped)} if transition.dropped else {}),
                    **({"named": list(transition.named)} if transition.named else {}))


def _dropped_sentence(run_dir: Path, stop_name: str) -> str:
    """The sentence a `blocker-dropped` stop closes its detail with, naming the blocker of the run's `stack.json` so a
    batch row identifies it; empty at any other stop and for a run with no readable record (issue 2176)."""
    if stop_name != "blocker-dropped":
        return ""
    try:
        stack = stacked_branch.read(run_dir)
    except stacked_branch.StackError:
        return ""
    if stack is None:
        return ""
    return (f" Blocker #{stack.blocker} was dropped: its branch {stack.branch} is gone or was reset, so the head "
            f"{stack.head[:12]} this issue started from is not on it.")


def _record_stop(run_dir: Path, step: str, name: str, need: str, detail: str,
                requested: bool, named: list[dict] | None = None,
                look: dict | None = None, head: str | None = None, repeated: bool = False,
                answerable: bool = True, echoes: str | None = None) -> tuple[int, dict]:
    """Record the stop, the caller holding the publication lock; `requested` says a request ended it.

    A request pending for this run is honored in place of `name`, so a request accepted late is
    never left behind; the file goes once the stop is recorded."""
    if requested:
        name, need = engine_stop.STOPPED_BY_REQUEST, engine_stop.STOP_NEED
        detail = f"The {ENTRY} procedure stopped at step {step} on request, which needs a retry."
    repeated = repeated and not requested
    detail += engine_rounds.unread_sentence(None if name == procedure_terms.ENGINE_UPDATED else engine_rounds.record_unread(run_dir))
    if repeated:
        detail += engine_rounds.repeated_sentence(name)
    shown = {"look": look} if look is not None and not requested else {}
    again = {"repeated": engine_ledger.REPEAT_ENTRIES} if repeated else {}
    again.update({} if answerable or requested else {"answerable": False})
    _record(run_dir, "stop_reached", step=step, stop=name, need=need,
            **({"named": named} if named and not requested else {}),
            **({"head": head} if head and not requested else {}), **({"echoes": echoes} if echoes and not requested else {}), **shown, **again)
    if requested:
        engine_stop.clear(run_dir)
    return EXIT_STOP, {"detail": detail, "end": name, "need": need, "run": run_dir.name, **shown, **again}


def _stop(run_dir: Path, step: str, name: str, need: str, detail: str,
          stop: Callable[[], bool], named: list[dict] | None = None,
          look: dict | None = None, head: str | None = None, repeated: bool = False,
          answerable: bool = True, echoes: str | None = None) -> tuple[int, dict]:
    """The stop that ends the run; recording and the request's removal are one step under the
    publication lock, so no request is published between and a pending one wins."""
    with engine_stop.publication(run_dir):
        return _record_stop(run_dir, step, name, need, detail, stop(), named, look, head, repeated, answerable, echoes)


def _stopped(run_dir: Path, step: str) -> tuple[int, dict]:
    """The stop a request ended `step`'s process with."""
    return _stop(run_dir, step, "", "", "", lambda: True)


def request_stop(run_dir: Path) -> dict | None:
    """Publish a stop request for the holder of `run_dir`'s lock; its `{"pid", "started"}`, or None.

    None when no process holds the lock or the run ended (`stop_reached` or `run_done`). A stop in `WALKED_ON` (`engine-updated`, `engine-fault`) is no end while a process holds the
    lock: the old engine before its exec or the reloaded one; at `engine-fault` only a holder that `started` after the stop (a retry), never the faulting process exiting; nor is a first `verify-unrelated` stop its engine is about to continue (`engine_ledger.unrelated_retry_due`)."""
    with engine_stop.publication(run_dir):
        holder = lock_holder(run_dir)
        if holder is None:
            return None
        events = engine_ledger.replay(run_dir / "events.jsonl")
        last = engine_ledger.last_decisive(events) or {}
        if last.get("event") == "run_done" or (last.get("event") == "stop_reached" and not build_slot.waiting_after(events, last) and not engine_ledger.unrelated_retry_due(events) and (
                last["stop"] not in procedure_terms.WALKED_ON  # the holder that reached the stop is still exiting
                or (last["stop"] == procedure_terms.ENGINE_FAULT and holder["started"] <= last["at"]))):  # an `engine-fault` the holder began before is its own exit
            return None
        engine_stop.write_request(run_dir, holder)
        return holder


def _keep_alive(run_dir: Path, table: CommandTable, procedure: dict, inputs: dict, step: str, visit: int,
                stop: Callable[[], bool], attempt: int) -> tuple[engine_commands.Ran, str]:
    """Run the keep-alive once and record its verdict (`failed` for a renewal with a non-zero exit)."""
    keep_alive = procedure["keep_alive"]
    args = tuple((path, inputs[path.split(".", 1)[1]]) for path in keep_alive["in"])
    ran = engine_commands.run(table, keep_alive["command"], keep_alive.get("subcommand"), args, guard=_guard(),
                              on_start=lambda pid: None, timeout=KEEP_ALIVE_SECONDS, stop=stop)
    verdict = "failed" if ran.outcome == "renewed" and ran.exit_code != 0 else ran.outcome
    _record(run_dir, "keep_alive_ran", step=step, visit=visit, attempt=attempt, verdict=verdict)
    return ran, verdict


def _unpark(run_dir: Path, table: CommandTable, procedure: dict, inputs: dict,
            step: str, visit: int, stop: Callable[[], bool]) -> None:
    """Run the keep-alive once as a continued run starts, which removes the `stopped` mark its claim was parked with.
    Its verdict is recorded and never stops the run: the renewal before the next mutating step finds a claim lost."""
    _keep_alive(run_dir, table, procedure, inputs, step, visit, stop, 1)


def _renew(run_dir: Path, table: CommandTable, procedure: dict, inputs: dict,
           step: str, visit: int, stop: Callable[[], bool]) -> tuple[int, dict] | None:
    """None when the claim is renewed before visit `visit` of `step`, else the `claim-lost` stop."""
    for attempt in (1, 2):
        ran, verdict = _keep_alive(run_dir, table, procedure, inputs, step, visit, stop, attempt)
        if verdict == "renewed":
            _refuse_when_ending(run_dir, step)  # the engine may have begun ending during the renewal
            return None
        if verdict != "error" or ran.result.get("transient") is not True:
            break
    if ran.exit_code is None:
        text = " ".join(ran.result["reason"].split())
    else:
        text = " ".join(ran.stdout.decode("utf-8", "replace").split()
                        + ran.stderr.decode("utf-8", "replace").split()) or "no output"
    lost = procedure["stops"][procedure_terms.CLAIM_LOST]
    return _stop(run_dir, step, procedure_terms.CLAIM_LOST, lost["need"],
                 f"The claim was not renewed before step {step}, the keep-alive answered {verdict}: {text}.", stop,
                 answerable=lost.get("answerable", True))


def _graded(run_dir: Path, step: dict, visit: int, outcome: str, *, bound: bool = False,
            member: bool = False, graded: bool = False, moved: bool = False) -> None:
    """Record the grade of a visit and the transition it takes.

    A reply or a printed verdict (`bound=False`) must be mapped by the step's `on`, else it is a `Fault` before any
    event. The engine's own grade of a fired bound (`bound=True`) is always recorded, because `core_events` reads it
    from `outcome_graded`, and then faults when `on` does not map it, with no `transition_taken`. A group member's grade
    (`member=True`) is its outcome alone, which the group's `pass` entries judge; the group takes the transition.
    `graded` and `moved` name the event a kill left, which a continue does not write again."""
    name = step["id"]
    if member and outcome == engine_core.EXHAUSTED:
        raise Fault(f"step {name} reported the reserved outcome {outcome}")
    unmapped = not member and (outcome == engine_core.EXHAUSTED or outcome not in step["on"])
    if unmapped and not bound:
        raise Fault(f"step {name} has no mapping for the outcome {outcome}")
    if not graded:
        _record(run_dir, "outcome_graded", step=name, visit=visit, outcome=outcome)
    if unmapped:
        raise Fault(f"step {name} has no mapping for the outcome {outcome}")
    if not member and not moved:
        _record(run_dir, "transition_taken", step=name, visit=visit, outcome=outcome, to=step["on"][outcome])


def _visit(run_dir: Path, table: CommandTable, step: dict, action: engine_core.RunCommand,
           stop: Callable[[], bool], member: bool = False,
           root: Path | None = None, repository: str | None = None) -> None:
    """Run a command step and grade it; a `heavy` one runs in a build slot, its wait kept in `root`'s (the root run's, by default `run_dir`) ledger.
    The step is graded whatever installed file changed while it ran: its command and verdicts come from the engine that started it."""
    name, visit = action.step, action.visit
    _record(run_dir, "step_entered", step=name, visit=visit, stage=step["stage"])
    wait = step.get("wait")
    if wait:
        _record(run_dir, "wait_started", wait=wait, until=None)

    reads = "run.answers" in step.get("in", ()) and engine_rounds.standing_answer(run_dir) is not None  # handed the answer

    def run(command: str, subcommand: str | None, timeout: float) -> engine_commands.Ran:
        with engine_process_events.recording(run_dir, name, visit, _now):
            ran = engine_commands.run(table, command, subcommand, action.args, guard=_guard(), model=action.model,
                                      on_start=lambda pid: engine_process_events.started(
                                          run_dir, name, visit, pid, _now, answered=reads),
                                      timeout=timeout, stop=stop, slot=slot)
        engine_process_events.command_ended(run_dir, name, visit, ran, _now)
        return ran

    ran = None
    root = run_dir if root is None else root
    with build_slot.heavy(step.get("heavy") is True, key=root.name, kind=name, repository=repository, stop=stop, ending=engine_session.ending, stopped=engine_stop.Stopped, record=lambda event, **fields: _record(root, event, **fields)) as slot:
        if action.recheck:
            check = step["check"]
            ran = run(check["command"], check.get("subcommand"), table.wall_seconds(check["command"]))
            if ran.outcome == ABSENT and not ran.timed_out:
                ran = None
        if ran is None:
            ran = run(action.command, action.subcommand, table.wall_seconds(action.command))
    if wait:
        _record(run_dir, "wait_ended", wait=wait)
    try:
        _grade_command(run_dir, step, name, visit, ran, member)
    finally:  # forwarding a diagnostic never decides whether the step is graded
        _forward(ran.stderr)


def _forward(diagnostic: bytes) -> None:
    """Pass a command's stderr on to the engine's; a closed stream loses it, nothing more."""
    try:
        sys.stderr.buffer.write(diagnostic)
        sys.stderr.buffer.flush()
    except OSError:
        pass


def _grade_command(run_dir: Path, step: dict, name: str, visit: int,
                   ran: engine_commands.Ran, member: bool) -> None:
    outcome = procedure_terms.OUT_OF_BOUNDS if ran.timed_out else ran.outcome
    result = {"bound": "wall-time"} if ran.timed_out else ran.result
    engine_ledger.store_result(run_dir, step=name, visit=visit, result=result, at=_now(), wall_seconds=ran.wall_seconds,
                               turns=0, tokens=dict(NO_TOKENS), spend_usd=0, outcome=outcome)
    if ran.timed_out:
        _graded(run_dir, step, visit, outcome, bound=True, member=member)
        return
    if ran.outcome == procedure_terms.OUT_OF_BOUNDS:  # only the engine grades a fired bound
        raise Fault(f"step {name} has no mapping for the outcome {ran.outcome}")
    _graded(run_dir, step, visit, ran.outcome, member=member)


def _member(run_dir: Path, table: CommandTable, step: dict,
            action: engine_core.RunCommand | engine_core.StartSession, scope: _Scope) -> None:
    try:
        if isinstance(action, engine_core.StartSession):
            if (stopped := _visit_session(run_dir, table, step, action, scope, member=True)) is not None:
                line = stopped[1]
                raise engine_session.EngineStop(line["end"], line["need"], line["detail"], step["id"])
        else:
            _visit_kept(run_dir, table, step, action, scope, member=True)
    except Exception as error:
        error.fault_at = (run_dir, step["id"])  # `record_fault` names this member, not the sibling that entered last
        raise


def _join(futures: list) -> None:
    """Wait for every future in `engine_stop.POLL_SECONDS` slices, so the main thread runs bytecode each slice and a pending SIGTERM handler runs within one."""
    pending = set(futures)
    while pending:
        _, pending = wait_for_futures(pending, timeout=engine_stop.POLL_SECONDS)


def _group(run_dir: Path, table: CommandTable, steps: dict[str, dict],
           action: engine_core.RunGroup, scope: _Scope) -> None:
    """Run the members beside each other; the group's grade is recorded by `_record_grades`."""
    _record(run_dir, "step_entered", step=action.step, visit=action.visit, stage=steps[action.step]["stage"])
    pool =ThreadPoolExecutor(max_workers=len(action.members))
    futures = []
    try:
        with engine_session.reaping():
            try:
                try:
                    for member in action.members:
                        futures.append(pool.submit(_member, run_dir, table, steps[member.step], member, scope))
                except RuntimeError as error:
                    raise Fault(f"step {action.step} could not start a member: {error}") from error
                _join(futures)
            except Exception:
                pool.shutdown(wait=True)  # drain the started members, still under `reaping`
                raise
    finally:
        pool.shutdown(wait=True)  # after a stop `reaping` has killed the sessions: this returns
    engine_session.raise_first([future.exception() for future in futures])


def _owed_at_entry(run_dir: Path, run: dict, action: engine_core.RunCall) -> bool:
    """Whether the call visit was entered owing its child runs the first-visit checks (`RunCall.recheck` as it stood
    before `step_entered` consumed it)."""
    procedure = _load(run_dir / "procedure" / f"{run['procedure']}.json")
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    cut = next((i for i, e in enumerate(ledger) if e["event"] == "step_entered"
                and (e["step"], e["visit"]) == (action.step, action.visit)), None)
    if cut is None:
        return False
    pending = engine_core.replay(procedure, engine_rounds.run_inputs(run_dir, procedure, run["inputs"]),
                                 core_events(run_dir, ledger[:cut], engine_core.group_ids(procedure))).action
    return isinstance(pending, engine_core.RunCall) and pending.recheck


def _reenter_child(run_dir: Path, table: CommandTable, run: dict, child_dir: Path, held: list[int],
                   reloaded: bool = False) -> None:
    """Take the run lock of a child run that exists, migrate its procedure copy and record where it re-enters."""
    creation = _lock_creation(run["issue"])
    try:
        held.append(_take_run_lock(child_dir, _now()))
    finally:
        os.close(creation)
    migration = engine_migrate.migrate(child_dir, run_dir / "procedure", table)
    if isinstance(migration, engine_migrate.Moved):
        _end_family(child_dir)  # its interrupted session stops before the stop reaches the owner
        raise engine_session.EngineStop(procedure_terms.PROCEDURE_MOVED, procedure_terms.PROCEDURE_MOVED_NEED,
                                        _moved_detail(child_dir, migration))
    _continue(child_dir, table, engine_ledger.read_run(child_dir)["inputs"], reloaded=reloaded)


def _child(run_dir: Path, table: CommandTable, run: dict, step: dict,
           action: engine_core.RunCall, item: object, index: int, count: int,
           scope: _Scope) -> dict:
    """Walk the child run for one item (the one its `call` event names, else a new one) and keep its end."""
    held: list[int] = []
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    named = engine_resume.named_children(ledger, action.step, action.visit).get(index)
    adopted = engine_carry.carried(ledger, action.step) if named is None and index == 0 and action.items is None else None
    if adopted is not None and engine_carry.resting(adopted, read_head) is None:
        adopted = None  # the branch moved since the carrying continue: the call builds a child of its own
    try:
        if named is not None or adopted is not None:
            child_dir = engine_ledger.runs_root() / (named or adopted)
            end = engine_resume.ended(child_dir) if named is not None else None
            if end is not None:
                return {"end": end, "item": item, "run": named}
            _reenter_child(run_dir, table, run, child_dir, held, scope.reloaded and engine_resume.reload_stop(child_dir))
            if adopted is not None:  # named only now: a kill before this leaves the carry in force, none after it
                _record(run_dir, "call", step=action.step, visit=action.visit, child=adopted, index=0, items=count)
        else:
            child = _load(run_dir / "procedure" / f"{action.procedure}.json")
            inputs = {name: item if name == "item" and action.items is not None else run["inputs"][name]
                      for name in child["inputs"] if name not in engine_rounds.LEDGER_INPUTS}
            creation = _lock_creation(run["issue"])
            try:
                child_dir = engine_ledger.create_run(
                    project=run["project"], issue=run["issue"], procedure=action.procedure,
                    procedures_dir=run_dir / "procedure",
                    platform_revision=run["platform_revision"], host=run["host"], inputs=inputs,
                    now=datetime.now(timezone.utc), parent=run_dir.name, tracker=run.get("tracker"),
                    trials=_trials_of(run_dir),
                    before_publish=lambda staged: held.append(_take_run_lock(staged, _now())))
            finally:
                os.close(creation)
            try:
                _record(run_dir, "call", step=action.step, visit=action.visit, child=child_dir.name, index=index,
                        items=count)
            except BaseException:
                # Published but never named by the parent and never walked: leave no unnamed child.
                # A write that failed only at its fsync did name it: that child stays.
                if not engine_resume.names_child(run_dir, child_dir.name):
                    shutil.rmtree(child_dir, ignore_errors=True)
                raise
        owed = action.recheck or (named is not None and _owed_at_entry(run_dir, run, action))
        _, line = _walk_recorded(child_dir, table, scope, lambda: datetime.now(timezone.utc), owed)
        if line["end"] in procedure_terms.ENGINE_STOPS:
            raise engine_session.EngineStop(line["end"], line["need"], line["detail"])
        if line["end"] == engine_stop.STOPPED_BY_REQUEST:
            raise engine_stop.Stopped
        return {"end": line["end"], "item": item, "run": child_dir.name}
    finally:
        _release(held)


def _call(run_dir: Path, table: CommandTable, run: dict, step: dict,
          action: engine_core.RunCall, scope: _Scope) -> None:
    """Run the child procedure once per item, `parallel` at a time, and record the call's outcome."""
    started = time.monotonic()
    ledger = engine_ledger.replay(run_dir / "events.jsonl")
    if not any(e["event"] == "step_entered" and (e["step"], e["visit"]) == (action.step, action.visit)
               for e in ledger):  # a continued call is entered already
        _record(run_dir, "step_entered", step=action.step, visit=action.visit, stage=step["stage"])
    published = engine_resume.published_ends(run_dir, ledger, action.step, action.visit)
    if published is not None:  # a killed engine published the result and never recorded it: record, run nothing
        outcome = engine_core.call_outcome([entry["end"] for entry in published])
        engine_ledger.store_result(run_dir, step=action.step, visit=action.visit, result={"items": published},
            at=_now(), wall_seconds=0, turns=0, tokens=dict(NO_TOKENS), spend_usd=0, adopt=True, outcome=outcome)
        _graded(run_dir, step, action.visit, outcome)
        return
    items = [None] if action.items is None else list(action.items)
    sequential = step.get("sequential", False)
    admission = Admission(len(items), sequential)
    entries: dict[int, dict] = {}
    errors: dict[int, Exception] = {}

    def worker(ended: threading.Event) -> None:
        try:
            while (index := admission.take()) is not None:
                try:
                    entries[index] = _child(run_dir, table, run, step, action, items[index], index, len(items), scope)
                    admission.ended(entries[index]["end"])
                except Exception as error:
                    errors[index] = error
                    admission.fail()
        finally:
            ended.set()

    finished = [threading.Event() for _ in range(min(action.parallel, len(items)))]
    threads = [threading.Thread(target=worker, args=(ended,)) for ended in finished]
    running: list[threading.Event] = []

    def drain() -> None:
        # An event, not `Thread.join`: before Python 3.13 a join a stop interrupted marks its thread
        # ended though it still runs, so the join in `finally` would return at once.
        # Sliced, so the main thread runs bytecode every `POLL_SECONDS` and a SIGTERM a worker thread took runs its handler.
        for ended in running:
            while not ended.wait(engine_stop.POLL_SECONDS):
                pass

    try:
        with engine_session.reaping():
            try:
                try:
                    for thread, ended in zip(threads, finished):
                        thread.start()
                        running.append(ended)
                except RuntimeError as error:
                    raise Fault(f"step {action.step} could not start a child worker: {error}") from error
                drain()
            except Exception:
                admission.fail()
                drain()  # the started workers finish, still under `reaping`
                raise
    except BaseException:
        admission.fail()
        raise
    finally:
        drain()  # after a stop `reaping` has killed the sessions: this returns
    if errors:
        engine_session.raise_first([errors[index] for index in sorted(errors)])
    ends = [entries[index] for index in sorted(entries)]
    if len(entries) != len(items) and not (sequential and any(entry["end"] != "done" for entry in ends)):
        raise Fault(f"step {action.step} stops before its items are all run: the engine is ending")
    outcome = engine_core.call_outcome([entry["end"] for entry in ends])
    engine_ledger.store_result(run_dir, step=action.step, visit=action.visit,
                               result={"items": ends, **engine_resume.returned(step, ends, child_visits)}, at=_now(),
                               wall_seconds=time.monotonic() - started, turns=0,
                               tokens=dict(NO_TOKENS), spend_usd=0, outcome=outcome)
    _graded(run_dir, step, action.visit, outcome)


def _grounded(table: CommandTable, stop: Callable[[], bool]) -> Callable[[object, object, object], bool]:
    """`engine_reply`'s checker of a `grounded` rule: the `grounded-facts` command asked through the command table, once
    per visit for the same facts, so the retry, the record and the grade of one reply never disagree over live Git."""
    known: dict[tuple, bool] = {}

    def names_real(facts: object, worktree: object, branch: object) -> bool:
        args = (("grounded.worktree", worktree), ("grounded.branch", branch), ("grounded.facts", facts))
        if (key := repr(args)) not in known:
            known[key] = engine_commands.run(table, "grounded-facts", None, args, guard=_guard(), on_start=lambda pid: None, stop=stop,
                                             timeout=table.wall_seconds("grounded-facts"), model=frozenset({"grounded.facts"})).outcome == "grounded"
        return known[key]
    return names_real


def _visit_session(run_dir: Path, table: CommandTable, step: dict, action: engine_core.StartSession,
                   scope: _Scope, member: bool = False,
                   resumed: engine_resume.Resumed | None = None) -> tuple[int, dict] | None:
    """Run the step's session to its result; the `quota-wait` stop when no account can answer.

    With `resumed` the visit is already entered and its session recorded: neither is recorded
    again, and the session is launched under `resumed.attempt`."""
    name, visit = action.step, action.visit
    launched = reading = stopped = None
    no_reply = False
    root, names_real = table.root, _grounded(table, scope.stop)
    role = engine_session.read_role(engine_session.roles_dir(os.environ), step["role"])
    w, args = step.get("worktree"), dict(action.args)

    def session_dir() -> str:  # checked again before every launch: the session may have moved the branch
        if w is None:
            return root
        path, branch = args.get(w["path"]), args.get(w["branch"])
        if (found := engine_session.own_worktree(path, branch, root)) is None:
            raise Fault(f"step {name} names the worktree {path!r} on {branch!r}, "
                        "which is not a worktree of the project on that branch")
        return found

    session_dir()
    staged = run_dir / "procedure"
    schema = _load(staged / action.reply)
    if resumed is None:
        _record(run_dir, "step_entered", step=name, visit=visit, stage=step["stage"])
        template = (staged / action.prompt).read_text(encoding="utf-8")
        prompt, answered = engine_rounds.with_standing(
            run_dir, template, engine_session.step_prompt(template, action.args, role.name, schema))
        if scope.standards and role.name in STANDARDS_ROLES:  # a resumed session reuses the stored text below
            prompt += "\n\n" + engine_standards.standards_section(scope.standards)
        session = str(uuid.uuid4())
        system = engine_ledger.store_session_file(run_dir, f"{name}.{visit}.system.md", role.body.encode("utf-8"))
        engine_ledger.store_session_file(run_dir, f"{name}.{visit}.prompt.md", prompt.encode("utf-8"))
    elif resumed.stop is not None:  # the killed engine's `tool-denied` stop, recorded now: nothing is launched
        stopped = _stop(run_dir, name, procedure_terms.TOOL_DENIED, procedure_terms.TOOL_DENIED_NEED,
                        resumed.stop, scope.stop)
    else:
        session, system, prompt, answered = resumed.session, resumed.system, resumed.text, False
        if not (run_dir / "sessions" / f"{name}.{visit}.continue-{resumed.attempt}.prompt.md").exists():
            engine_ledger.store_session_file(run_dir, f"{name}.{visit}.continue-{resumed.attempt}.prompt.md",
                                             resumed.text.encode("utf-8"))

    if stopped is None:
        try:
            with engine_slots.hold(scope.slot_root, scope.slots,
                                   on_wait=lambda: _record(run_dir, "wait_started", wait=engine_slots.WAIT, until=None),
                                   on_waited=lambda: _record(run_dir, "wait_ended", wait=engine_slots.WAIT)):
                if resumed is None:
                    _record(run_dir, "session_starting", step=name, visit=visit, session=session, role=role.name,
                            account=os.environ.get("CLAUDE_ACCOUNT") or "console")
                launched, reading, stopped, no_reply = _launch_until_answered(
                    run_dir, session_dir, (name, visit, session), prompt, (role, schema, system, step.get("nonblank"), step["outcome_from"], step.get("refuse"), args,
                                                     step.get("grounded"), names_real), scope.stop,
                    defer=member, resumed=resumed, answered=answered, worktree=w is not None, hold=lambda stop: build_slot.heavy(
                        build_slot.session_holds(scope.repo), key=scope.root.name, kind=build_slot.session_kind(scope.repo), repository=scope.repo, stop=stop, ending=engine_session.ending, stopped=engine_stop.Stopped, record=lambda event, **fields: _record(scope.root, event, **fields)))
        except engine_stop.Stopped:  # a pause or stop: its process group has ended, so nothing writes during the save
            cut_save.record(step, w and session_dir, (name, visit, engine_stop.STOPPED_BY_REQUEST, run_dir.name), Fault)
            raise
    bound = None if launched is None else engine_session.WALL_TIME if launched.timed_out else engine_session.CAP_SUBTYPES.get(reading.subtype)
    saved = {}
    if word := cut_save.ending(stopped and stopped[1]["end"], bound, no_reply, launched is not None and reading.reply is not None):
        saved = cut_save.record(step, w and session_dir, (name, visit, word, run_dir.name), Fault)  # the ending's loose edits, before any result or stop
    if stopped is not None:
        return stopped
    wall = launched.wall_seconds if launched.timed_out or reading.wall_seconds is None else reading.wall_seconds

    def store(result: dict, outcome: str | None) -> None:
        engine_ledger.store_result(run_dir, step=name, visit=visit, result=result, at=_now(),
                                   wall_seconds=wall, turns=reading.turns, tokens=reading.tokens,
                                   spend_usd=reading.spend_usd, outcome=outcome,
                                   startup_seconds=engine_session.startup_seconds(launched, reading))

    if bound is not None or no_reply:  # the bound wins when both hold
        outcome = procedure_terms.OUT_OF_BOUNDS if bound is not None else procedure_terms.NO_REPLY
        store({**({} if bound is None else {"bound": bound, **session_spend.doing(session)}), **saved}, outcome)
        _graded(run_dir, step, visit, outcome, bound=bound is not None, member=member)
        return None
    reply = reading.reply
    if reply is None:
        reason = engine_session.diagnostic(launched.stderr)
        raise Fault(f"step {name} gave no structured reply, exit {launched.exit_code}"
                    + (f": {reason}" if reason else ""))
    problem = engine_reply.reply_problem(schema, reply, "reply", step.get("nonblank"), step["outcome_from"], step.get("refuse"), args,
                                         step.get("grounded"), names_real)
    if problem is None and engine_reply.cites_rules(reply):
        reply = engine_reply.blanked(schema, reply, rule_reader.known_ids(
            agent_platform.standards_dir(), Path(root) / rule_reader.PROJECT_STANDARDS))
    outcome = reply.get(step["outcome_from"])
    store(reply, outcome if problem is None and isinstance(outcome, str) else None)
    if problem is not None:
        raise Fault(f"step {name} gave a reply that breaks its schema or rule: {problem}")
    step_problems.post_visit(run_dir, name, visit, reply.get("problems"), os.environ)
    if not isinstance(outcome, str):
        raise Fault(f"step {name} has no mapping for the outcome {outcome}")
    _graded(run_dir, step, visit, outcome, member=member)
    return None


def _launch_until_answered(
        run_dir: Path, session_dir: Callable[[], str], visit_of: tuple[str, int, str], prompt: str,
        launch_of: tuple[engine_session.Role, Mapping, Path, Mapping | None, str], stop: Callable[[], bool],
        defer: bool = False, resumed: engine_resume.Resumed | None = None, answered: bool = False,
        worktree: bool = False, *, hold: Callable[[Callable[[], bool]], ContextManager],  # worktree: each process_started records the cwd; hold: the build slot around each launch, or none
) -> tuple[engine_session.Launched, engine_session.Reading, tuple[int, dict] | None, bool]:
    """Launch the session, again with `--resume` after a usage limit, a first API error (once, after
    `API_RETRY_SECONDS`), a first miss (`REASK_PROMPT`) or a first denial (`denial_prompt`), once each; return the
    first launch that is none of these, its record stored and the wait ended (earlier launches summed in), the
    `quota-wait` stop (wait open; unrecorded with `defer`) and whether the outcome is `no-reply`. With `resumed` a
    miss on the first launch is `no-reply`, a denial on it is asked again only if the visit has not (`asked_calls`)."""
    name, visit, session = visit_of
    role, schema, system, *rule = launch_of
    attempt, limited, waiting, released, retried, no_reply = (
        1 if resumed is None else resumed.attempt), set(), False, False, False, False
    replay = None if resumed is None else resumed.answered
    reask_prompt = run_dir / "sessions" / f"{name}.{visit}.resume.prompt.md"
    missed = resumed is not None and (replay is None or (
        reask_prompt.exists() and not engine_resume.reask_unsent(run_dir, name, visit, resumed.attempt)))
    text = prompt
    earlier: list[tuple[engine_session.Launched, engine_session.Reading]] = []
    asked = None if resumed is None else engine_session.asked_calls(run_dir / "sessions", name, visit)
    if resumed is not None:  # a re-asked launch's use stays in the visit when its re-ask was cut short
        earlier = engine_session.asked_earlier(run_dir / "sessions", name, visit)

    def wait(until: str | None) -> None:
        nonlocal waiting
        if waiting:
            _record(run_dir, "wait_ended", wait=engine_session.USAGE_LIMIT)
        _record(run_dir, "wait_started", wait=engine_session.USAGE_LIMIT, until=until)
        waiting = True

    def record(launched: engine_session.Launched, reading: engine_session.Reading, retry: str | None = None) -> None:
        suffix = (f".continue-{attempt}" if resumed is not None else ".denied" if asked is not None
                  else ".resume" if missed else "")
        if not (run_dir / "sessions" / f"{name}.{visit}{suffix}.json").exists():  # a replayed answer is recorded once
            engine_session.store_record(run_dir, (name, visit, session, attempt), launched, reading, schema,
                                        suffix, retry, earlier, *rule)

    def stop_at(launched: engine_session.Launched, reading: engine_session.Reading, end: str,
                need: str, detail: str) -> tuple:
        record(launched, reading)
        if defer:
            line = {"detail": detail, "end": end, "need": need, "run": run_dir.name}
            return launched, reading, (EXIT_STOP, line), False
        return launched, reading, _stop(run_dir, name, end, need, detail, stop), False

    while True:
        started: list[int] = []

        def on_start(pid: int) -> None:
            started.append(pid)
            engine_process_events.started(run_dir, name, visit, pid, _now, answered=answered and attempt == 1,
                                          cwd=root if worktree else None)  # the first spawn delivers the brief

        if replay is not None:  # the answer a killed engine stored and never acted on: nothing is launched
            (launched, account), replay = replay, None
            reading = engine_session.read_result(launched.stdout)
        else:
            root = session_dir()  # the directory is validated before each launch, a resume included
            guard = _guard(root)
            if isinstance(guard, engine_guard.Unavailable):
                raise Fault(f"step {name} was not launched: the host's settings no longer load the "
                            f"lifecycle guard hook: {guard.reason}")
            if attempt > 1:
                _record(run_dir, "session_resuming", step=name, visit=visit, session=session, attempt=attempt)
            with tempfile.TemporaryDirectory() as scratch:
                answer_path = Path(scratch) / "answer.json"
                env = {**os.environ, engine_session.ANSWER_ENV: str(answer_path)}
                if released:
                    env.pop("CLAUDE_ACCOUNT", None)
                with engine_process_events.recording(run_dir, name, visit, _now), hold(stop) as slot:
                    launched = engine_session.launch(
                        engine_session.launch_argv(role, schema, session, system,
                                              resume=attempt > 1 and (resumed is None or resumed.resume
                                                                      or attempt > resumed.attempt)),
                        root, text, on_start=on_start, env=env,
                        timeout=engine_session.bounds(role.name).wall_seconds, stop=stop, slot=slot)
                engine_process_events.session_ended(run_dir, name, visit, launched, root, worktree, _now)
                answer = engine_session.read_answer(answer_path)
            reading = engine_session.read_result(launched.stdout)
            if answer.all_out and launched.exit_code == engine_session.ALL_OUT_EXIT:
                wait(answer.resumes_at)
                return stop_at(launched, reading, procedure_terms.QUOTA_WAIT, QUOTA_NEED, (
                    f"Every account is out of usage; the {ENTRY} procedure waits at step {name} "
                    f"until {answer.resumes_at or 'an unknown time'}."))
            account = answer.account or "unknown"
            if started:
                engine_session.store_answered(run_dir, (name, visit, attempt), launched, account)
                _record(run_dir, "session_answered", step=name, visit=visit, session=session, attempt=attempt,
                        account=account)
        if calls := engine_session.denied_calls(reading):  # a reported refusal outranks a bound
            if (asked is None and not launched.timed_out
                    and reading.subtype not in engine_session.CAP_SUBTYPES
                    and reading.api_failure is None):
                text = engine_session.denial_prompt(role, calls)
                record(launched, reading, text)  # the record holds the pending re-ask for a killed engine
                engine_ledger.store_session_file(run_dir, f"{name}.{visit}.denied.prompt.md", text.encode("utf-8"))
                earlier.append((launched, reading))
                asked, attempt = calls, attempt + 1
                continue
            if waiting:
                _record(run_dir, "wait_ended", wait=engine_session.USAGE_LIMIT)
            return stop_at(launched, reading, procedure_terms.TOOL_DENIED,
                           procedure_terms.TOOL_DENIED_NEED, engine_session.denial_detail(
                               name, tuple(dict.fromkeys((*(asked or ()), *calls)))))
        if launched.timed_out or reading.subtype in engine_session.CAP_SUBTYPES:
            break  # a bound ended the session: graded by the visit, before any fault below
        if reading.api_failure == engine_session.API_ERROR:
            if retried:
                no_reply = True
                break
            retried, attempt = True, attempt + 1
            with engine_session.watching(stop) as pausing:  # `stop` itself stays free of `ending()`, which takes `_registry`
                engine_stop.pause(API_RETRY_SECONDS, pausing)
            continue
        if reading.api_failure != engine_session.USAGE_LIMIT:
            if engine_session.is_miss(reading) and engine_session.reading_problem(schema, reading, *rule) is not None:
                if missed or asked is not None:
                    no_reply = True
                    break
                record(launched, reading)
                if not reask_prompt.exists():  # a killed engine stored it before it sent it
                    engine_ledger.store_session_file(run_dir, reask_prompt.name,
                                                     engine_session.REASK_PROMPT.encode("utf-8"))
                earlier.append((launched, reading))
                missed, text, attempt = True, engine_session.REASK_PROMPT, attempt + 1
                continue
            break
        if account in limited:
            return stop_at(launched, reading, procedure_terms.QUOTA_WAIT, QUOTA_NEED, (
                f"Account {account} hit its usage limit twice at step {name} of the {ENTRY} "
                "procedure; the run waits for it."))
        limited.add(account)
        if not waiting:
            wait(None)
        earlier.append((launched, reading))  # the limited launch's own use stays in the visit
        released, attempt = True, attempt + 1
    if waiting:
        _record(run_dir, "wait_ended", wait=engine_session.USAGE_LIMIT)
    record(launched, reading)
    launched, reading = engine_session.summed(launched, reading, earlier)
    return launched, session_spend.applied(session, reading), None, no_reply
