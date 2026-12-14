"""`engine`: run the delivery engine's commands (#1508).

`engine check [--procedures <dir>]` reads the procedure files of a directory (default: the package's `procedures`
directory) and prints one line of compact sorted-key JSON, starting one process, the procedure check (`python -m
agent_tools.delivery.procedure_check`, whose contract is that module's docstring), and opening no socket:

- exit 0: `{"breaches": [{"cap", "size", "thing", "unit"}, ...], "procedures": [<names>], "verdict": "ok"}`,
  `breaches` always present;
- exit 1: `{"breaches": [...], "refusals": [{"defect", "detail", "procedure", "step"}, ...],
  "verdict": "refused"}`, refusals (never empty) ordered by procedure name, phase, then step position, both
  members always present;
- exit 2, stdout empty and one stderr line: a usage error, `--procedures` not a directory, a
  directory with no procedure file, or an invalid `command_verdicts.json`.

The procedure format and every refusal code are `procedure_check`'s contract. In a directory an onboarded project owns,
the command ids checked are the platform's plus the project's, the ones `engine deliver` accepts; elsewhere they are the
platform's. The check also lists in `breaches` each cap of `size_caps` the core, the engine package, a procedure, the
graders or a prompt file exceeds; a breach is reported, never refused, and the check passes with it.

`engine status <issue> [--project <slug>]` reads the newest run of the issue under `~/.agents/state/engine/runs/` and
prints one line of compact sorted-key JSON, the state one fold of the run's `events.jsonl` derives, with the lock holder
and whether it lives. It writes nothing and creates no directory:

- exit 0: the folded state (`engine_ledger.RunState.as_json()` as `read_state` reads it: no end and no held lock is
  `no-record`) and `strays`, a list of `{pid, cwd}` (`engine_strays`):
  the live processes with no controlling tty in a worktree the run recorded, empty when there are none or the run's lock
  has a live holder. An open `host-build` wait (for a build slot of the host) also carries `place` (1-based in the slot
  line, from `build_slot.standing`; null in no line), `activation_ahead` (an activation of main ahead), `seconds` (age);
- exit 1: `{"issue": <n>, "run": null}`, no run of that issue (and project);
- exit 2, stdout empty and one stderr line: a usage error, an issue that is not an integer of 1 or more, runs of several
  projects with no `--project`, an unreadable `run.json`, or an event file the ledger refuses.

`engine deliver <issue> [--procedures <dir>] [--plan blueprint|outline] [--answer <file> [--grant lead|owner]] [--batch <dir>]` runs `<dir>/default.json`,
`<dir>/deliver.json` with `--plan blueprint` or `<dir>/outline.json` with `--plan outline`, the entry procedure a new
run records in its `run.json` (`--plan` absent is `default`; any other value is a usage error). With no --plan, a small
issue runs the small route and a planned issue the outline route: the default entry's lane step sends a small issue to
the `direct` procedure and a planned one to the outline planning and build. `--plan outline` plans every issue,
small or not, and `--plan blueprint` runs the blueprint route; an open run continues on the procedure its `run.json`
records, whatever `--plan` says (a procedure of `command`, `agent`, `decide`, `group` and `call` steps; an agent step
runs as one headless session through the account launcher, graded by its structured reply unless a bound fires, its
files kept under the run's `sessions/`; a step with no valid structured answer is asked once more on the same session
and then ends `no-reply`; a reply may carry an optional `problems` list (`{kind, what, evidence}` each, in every shipped reply schema), kept in the step's result and posted once with `sprint problem` when the run is in a sprint, never as a fault (`step_problems`); every step runs within the platform's bounds, and a fired bound is the outcome
`out-of-bounds`; default: the package's `procedures` directory) for the issue, in the project the current directory
belongs to, to `done` or a stop, or continues the issue's open run on its own procedure copy (a copy in a format the
engine does not read, or an issue closed or edited since the run read it, ends that run `superseded`, need `nothing`,
and the same call starts a new run from `<dir>`, after the claim of every run it replaces is ended, so the new
run acquires its own; a run that has entered its landing is never replaced for that), and prints one line of compact
sorted-key JSON when it ends (`engine_shell` is the contract). Once its run exists it drops the history lines older than
180 days and deletes the run directories of issues closed more than 14 days ago, never changing its own exit; a run that
ends in `done`, a stop or a fault, and each child run likewise, appends one line to
`~/.agents/state/engine/history.jsonl`, its steps carrying role, turns, start-up, procedure and the bounds of their
role, and the line itself which trial switches were on (`trials`; `engine_trials`: the host names at most one in
`ENGINE_TRIAL_SWITCH`, none set reads every switch off, an unknown name is a usage error before any run is created), the
same record being the run's first ledger event, `run_started`. A `group` step runs its members beside each other; a `call` step runs a child procedure once per item as child
runs of their own (a `run.json` with a `parent`), never more than `parallel` at once, and admits no further child once
one faults; `engine status` reads the root run, never a child:

- exit 0: `{"detail", "end": "done", "need": null, "run"}`, the detail followed by the `report` string of each stored
  result in the run and in the runs its `call` events name, in ledger order (a step reports by storing one);
- exit 3: `{"detail", "end": <stop name>, "need": <stop need>, "run"}`; the end may be the
  engine's own stop `quota-wait` (need `retry`), when every account is out of usage,
  `tool-denied` (need `owner-decision`), when a session was denied a tool call, or
  `stopped-by-request` (need `retry`), when `engine stop` ended the step in progress;
- exit 4: `{"detail", "end": null, "need": null, "process": {"pid", "started"}, "run"}`,
  another deliver of the issue holds its run's lock; nothing is written;
- exit 1, stdout empty and one stderr line: a fault; the ledger records the stop `engine-fault` (need `retry`);
- exit 2, stdout empty and one stderr line: a usage error, a host whose settings load no
  lifecycle guard hook, a host declaration that does not admit the engine route (printed with its
  reason code first), or a refusal before any run is created or continued (two open runs of the
  issue included), which creates no run directory;
- exit 2 with one stdout line and nothing on stderr: the procedure set the verdict refuses prints
  `engine check`'s refused line instead, a new run's before any run directory is created.

`engine deliver` removes each variable of `verified_tree.SELECTION_ENVIRONMENT` that is set and non-empty from the environment its steps and
children get, and writes one stderr line per variable removed (`engine: removed <name> from the delivery's environment: its
verification is never narrowed`): a delivery's verification runs the whole tree, and `verified_tree` stores no pass while
one of them is set (issue 2564).

A run that ends at `engine-updated` (an installed file changed under the process) is continued by the active `engine` on
PATH, which `engine deliver` execs with the caller's `--plan` and `--procedures` when given, never `--answer`; with none
it stands. A command step that was running when the installed files changed finishes under the engine that started it and keeps its
result: the stop comes before the next step, `engine_reloading` names it as `kept` and the stop detail gives its minutes (issue 2729).
The reloaded engine records the continue as `run_reloaded` in the run's ledger, copying `kept`, so `engine status` shows the
run at its current step with no stop. It goes on at the step the run stopped in: the reload never rewinds the run to an earlier `live` or `read` result, and a
call walks its child runs on.

`--batch <dir>` (internal, the flag of a batch's child) makes every agent session of the run, child runs included, hold
one of the declared engine slots in `<dir>/slots/` instead of the root run's directory, so the runs of one batch share
the slots (ADR-delivery-031); the reload exec passes it on. A path that is not absolute is made absolute against the
current directory.

`engine batch <issue>... [--needs-file <file>]` runs the listed issues of the project as one batch (`engine_batch` is the contract). It refuses what `engine deliver`
refuses before it writes anything (exit 2, one stderr line: the contract, the guard hook, the host declaration, an issue
the forge fails to read, no issue, an issue listed twice), then creates
`~/.agents/state/engine/batches/<batch id>/` and runs each eligible issue as a child `engine deliver <n> --batch <dir>`,
at most min(the declared engine slots, the contract's `max_parallel`) at once. An issue closed, blocked by an open
blocker outside the batch or by a blocker cycle, or with no readable lane gets its final row at once; an issue waits for
its blockers inside the batch and reads `blocked` when one does not end `done`, but starts early, stacked on its blocker's
verified branch (#2176), when its one unmerged in-batch blocker is still running and built: the child lands after that
blocker, and a child parked at `blocker-unlanded` is run again once its blockers are done. It prints one compact JSON line,
`{"batch", "rows": [{"detail", "end", "issue", "need", "pr", "run"}, ...]}`, a row for each issue in the order given:
A row whose child ended at the `sync` stop (a landing conflict) or at a repeated stop (`engine_rounds`) carries `owner_ask`
(`engine_batch` is the contract).
- exit 0: every row is `done`;
- exit 3: some row is not `done`;
- exit 4: another batch process holds the batch's lock.
`--needs-file <file>` (#2175) is the manager's list of what only a person can supply: a JSON list of `{issue, text}`
(each issue a member of the batch, a leading `credential:` tag marking a key), read before anything is written; an
unreadable or malformed file is exit 2. A new batch asks those entries and the ones each issue body lists under
`## Needs from a person` (only for an issue it admits, and none an earlier batch of the project asked) as one start
round with `sprint ask`, records them in a `needs` event, and starts every issue at once, none waiting on a card. An
entry that no card was asked for is named with its `reason` (no sprint in the environment, the console's refusal, or
the entries past the questions one round takes) on stderr as `start_needs: <JSON list>` before the first issue starts, and
again in the table's `start_needs`, only when there is one (`engine_batch` is the contract).

`--answer <file>` continues a run stopped at any stop whose recorded need is `owner-decision` and that is not recorded `answerable: false`, or at a `stopped-by-request` stop (issue 2785), with the owner's binding answer,
the file's UTF-8 text: the continue records it with the one `run_continued` it appends, and the steps that list `run.answers`
among their `in` (a plan-refused run's `open-findings` then revise step, a split-slice run's planner, the fix and re-review steps) read it. An answer no step reads is allowed: a continue whose route has no reader stops at `unread-answer` first, and a plain continue goes on. An unreadable or blank file, an issue with no open run, a run not at such a stop (a run an answered
continue already left, a run at a `retry` or `nothing` stop other than `stopped-by-request` and a stop recorded `answerable: false`, which a continue without `--answer` takes, included) and a call that replaces the open run
are exit 2 with nothing written (`engine_shell` is the contract).

`--grant lead|owner` (issue 2573, ADR-delivery-046; it needs `--answer`, else a usage error) is a self-asserted grant of one fix round at a landing stop: the run
copy's `grant` member (`procedure_check`; `default`, `outline` and `deliver` each declare it) lists the stops that take it, and `engine_rounds.refuse_grant` refuses it elsewhere (a `stopped-by-request` stop included), with nothing
written. The continue appends one `run_continued {step: <grant.step>, answer, grant: {by}}` with no visit, after ending the leftover process group and resuming nothing, so the answer and the grant are recorded
together or the call is a `Fault`; the core takes it as `granted` (`engine_core`). The walk then runs the `land-answer` round (an implementer session whose brief is the answer, a review of its commit), the
verification, the look gate and the land gate, and a new land attempt takes the land lock and lands. A kill during the round resumes the same child in place with no new continue; a plain continue, or an answer
without a grant, never reuses a spent grant, so a failed round (its stop `land-answer`) needs a new grant. `engine status` prints each grant (`grants`: `by`, the stop it answered, `at`).

A stop by request takes an answer and never a grant (issue 2785). An `--answer` at one whose step is of the copy's `grant.stage` (the landing) appends one `run_continued {step: <grant.step>, answer}` with no visit and no
grant, after ending the leftover process group and resuming nothing; `engine_shell.core_events` gives the core `granted` for it, so the pending landing call is discarded and the round's visit bounds count again, and the walk
runs the `land-answer` round, so the cut is fixed, reviewed and pushed before any merge. No grant is recorded, so `engine status` shows none. An `--answer` at any other stop by request re-enters the step it stopped at, the
`run_continued` carrying the answer and a visit, and no resume in place skips that record; a request accepted as the walk reached `done` has no step to read the answer, so the answered continue ends the run done and records none.

`engine stop <issue> [--project <slug>]` asks the run of the issue that is running on this host to stop: it writes the
run's `stop-request` file naming the lock holder, signals no process, appends no event, waits for nothing, and prints
one line of compact sorted-key JSON. The running `engine deliver` ends its current step's process group and exits 3 at
`stopped-by-request` (a continued run that waits for a build slot of the host too: the wait ends, records `wait_ended`):

- exit 0: `{"detail", "issue", "process": {"pid", "started"}, "requested": true, "run"}`;
- exit 1: `{"detail", "issue", "process": null, "requested": false, "run": <newest run or null>}`, no run of the issue is running; nothing is written;
- exit 2, stdout empty and one stderr line: a usage error, or the ledger errors `status` gives."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from agent_tools.delivery import engine_batch, engine_check, engine_ledger, engine_shell, engine_strays, procedure_terms
from agent_tools.hosts import build_slot

PROCEDURES_DIR = Path(__file__).with_name("procedures")
PLAN_ENTRIES = {"blueprint": "deliver", "outline": "outline"}
DEFAULT_ENTRY = "default"


def compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"


class UsageError(Exception):
    pass


def _issue_number(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        raise UsageError(f"issue is not an integer: {text}") from None
    if number < 1:
        raise UsageError(f"issue must be 1 or more: {text}")
    return number


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(message.replace("--grant", "grant"))  # issue 2785: no usage line names the flag


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="engine", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="refuse a malformed procedure by step and defect")
    check_parser.add_argument("--procedures", type=Path, default=PROCEDURES_DIR)
    status_parser = commands.add_parser("status", help="print the state a run's recorded events fold to")
    status_parser.add_argument("issue", type=_issue_number)
    status_parser.add_argument("--project")
    stop_parser = commands.add_parser(
        "stop", help="ask the run of an issue that is running on this host to stop")
    stop_parser.add_argument("issue", type=_issue_number)
    stop_parser.add_argument("--project")
    deliver_parser = commands.add_parser(
        "deliver",
        help="run a procedure of command, agent, decide, group and call steps to done or a stop")
    deliver_parser.add_argument("issue", type=_issue_number)
    deliver_parser.add_argument("--procedures", type=Path)  # absent: the package's (a reload: the new engine's)
    deliver_parser.add_argument(
        "--plan", choices=tuple(PLAN_ENTRIES),
        help="the route of a new run. With no --plan, a small issue runs the small route and a planned issue "
             "the outline route; blueprint runs the blueprint route")
    deliver_parser.add_argument("--answer", type=Path)
    deliver_parser.add_argument("--grant", choices=engine_ledger.GRANTERS)  # issue 2573: needs --answer
    deliver_parser.add_argument("--batch", type=Path)  # internal: the batch directory whose slots the run shares
    batch_parser = commands.add_parser(
        "batch", help="run several issues as child deliver runs that share the host's agent slots")
    batch_parser.add_argument("issues", nargs="*")
    batch_parser.add_argument("--needs-file", type=Path, help="a JSON list of {issue, text}: what only a person can supply")
    return parser


def _usage(message: str) -> int:
    sys.stderr.write("engine: " + " ".join(message.split()) + "\n")
    return 2


def _status(issue: int, project: str | None) -> int:
    try:
        while True:
            run_dir = engine_ledger.find_run(engine_ledger.runs_root(), issue, project)
            if run_dir is None:
                sys.stdout.write(compact({"issue": issue, "run": None}))
                return 1
            try:
                events = engine_ledger.replay(run_dir / "events.jsonl")
                state = engine_ledger.read_state(engine_ledger.fold(
                    engine_ledger.read_run(run_dir), events, engine_ledger.process_alive,
                    engine_ledger.read_holder(run_dir)), events, engine_ledger.lock_holder(run_dir) is not None)
            except (engine_ledger.LedgerError, OSError):
                if run_dir.exists():
                    raise
                continue  # a housekeeping sweep renamed the run away: look again
            break
    except (engine_ledger.LedgerError, OSError, KeyError) as error:
        return _usage(str(error))
    sys.stdout.write(compact({**build_slot.wait_view(state).as_json(), "strays": engine_strays.strays(run_dir)}))
    return 0


def _stop_run(issue: int, project: str | None) -> int:
    try:
        runs = engine_ledger.find_runs(engine_ledger.runs_root(), issue, project)
        for run_dir in runs:
            holder = engine_shell.request_stop(run_dir)
            if holder is not None:
                sys.stdout.write(compact({
                    "detail": f"Asked the {engine_shell.ENTRY} procedure of issue {issue} "
                              "to stop at the end of its current step's process.",
                    "issue": issue, "process": {"pid": holder["pid"], "started": holder["started"]},
                    "requested": True, "run": run_dir.name}))
                return 0
    except (engine_ledger.LedgerError, OSError, KeyError, ValueError) as error:
        return _usage(str(error))
    sys.stdout.write(compact({
        "detail": f"No run of issue {issue} is running on this host, so nothing was asked.",
        "issue": issue, "process": None, "requested": False,
        "run": runs[-1].name if runs else None}))
    return 1


def _deliver(issue: int, procedures: Path | None, plan: str | None, answer: Path | None = None,
             batch: Path | None = None, grant: str | None = None) -> int:
    if grant is not None and answer is None:
        return _usage("a grant needs an answer: a grant starts one fix round that answers the lead's or the owner's finding")
    text = None
    if answer is not None:
        try:
            text = answer.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            return _usage(f"the answer file is not readable: {error}")
        if not text.strip():
            return _usage(f"the answer file {answer} is blank")
    if batch is not None:
        batch = batch.absolute()
    try:
        entry = DEFAULT_ENTRY if plan is None else PLAN_ENTRIES[plan]
        code, line = engine_shell.deliver(issue, procedures or PROCEDURES_DIR, entry=entry, answer=text,
                                         batch=batch, grant=grant)
    except engine_shell.ProcedureRefused as error:
        sys.stdout.write(compact(error.document))
        return engine_shell.EXIT_REFUSED
    except engine_shell.Refused as error:
        return _usage(str(error))
    except engine_shell.Fault as error:
        sys.stderr.write("engine: " + " ".join(str(error).split()) + "\n")
        return engine_shell.EXIT_FAULT
    if line.get("end") == procedure_terms.ENGINE_UPDATED:
        _reload(issue, procedures, plan, batch)
    sys.stdout.write(compact(line))
    return code


def _batch(issues: list[int], needs_file: Path | None = None) -> int:
    if not issues:
        return _usage("give the issues of the batch")
    if len(set(issues)) != len(issues):
        return _usage("an issue is listed twice")
    try:
        code, table = engine_batch.run(issues, needs_file)
    except engine_shell.Refused as error:
        return _usage(str(error))
    sys.stdout.write(compact(table))
    return code


def _reload(issue: int, procedures: Path | None, plan: str | None, batch: Path | None = None) -> None:
    """Exec the active `engine` on PATH: `deliver <issue>`, `--plan` when given, the explicit `--procedures`, `--batch`
    when given (the slots stay the batch's), never `--answer`. The walk released the run lock and the slot descriptors are non-inheritable, so the exec holds none."""
    target = shutil.which("engine")
    chosen = ["--plan", plan] if plan is not None else []
    explicit = ["--procedures", str(procedures)] if procedures is not None else []
    shared = ["--batch", str(batch)] if batch is not None else []
    try:
        if target is not None:
            os.execv(target, [target, "deliver", str(issue), *chosen, *explicit, *shared])
    except OSError:
        pass  # none that can be run: the stop stands


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        if args.command == "batch":
            args.issues = [_issue_number(text) for text in args.issues]  # after the parse: an unknown option is named first
    except UsageError as error:
        return _usage(str(error))
    if args.command == "status":
        return _status(args.issue, args.project)
    if args.command == "stop":
        return _stop_run(args.issue, args.project)
    if args.command == "deliver":
        return _deliver(args.issue, args.procedures, args.plan, args.answer, args.batch, args.grant)
    if args.command == "batch":
        return _batch(args.issues, args.needs_file)
    if not args.procedures.is_dir():
        return _usage(f"--procedures is not a directory: {args.procedures}")
    try:
        code, document = engine_check.verdict(args.procedures, engine_shell.check_project_commands(),
                                              caps=True)
    except (procedure_terms.DeclarationError, engine_shell.Refused, engine_check.CheckError) as error:
        return _usage(str(error))
    sys.stdout.write(compact(document))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
