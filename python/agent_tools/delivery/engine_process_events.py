"""The ledger events a step's process leaves: `process_started` and `process_stopped` (#2224).

`engine_shell` records them for a command step (`_visit`) and for an agent step's session
(`_launch_until_answered`) through this module, so the two visits share one writer.

The leftover rule comes after the procedure rule and before every other rule, for a continued and a superseded run: the
process group of the run's last `process_started` whose visit stored no result is ended (`engine_stop.end_leftover`)
when its pid is alive with the recorded start time (`same_process`), before any visit is graded and before anything is
appended, so no session of the interrupted engine runs beside the new one. A process that does not match is left alone.

Next to it, at its start and before the walk, `engine deliver` sweeps the runs root (`engine_strays.sweep`): for each run
that has strays (live processes with no controlling tty in a worktree it recorded) and whose lock it takes without
blocking (a run whose lock is held is skipped), it ends each stray through `engine_stop.end_tree` and appends
`process_stopped` with cause `stray` and the pids ended under that lock, so `engine status` then shows no strays for it.

A command step ended by the engine records it the same way: cause `request` (`Stopped`), `bound` (the command's timeout,
or the lifecycle guard's, which refuses the step) or `signal` (a SIGTERM's `SystemExit`), naming the pids
`engine_stop.end_tree` signalled of the command or of the guard it was judged by.

An agent step that names a worktree records it as the `cwd` of its `process_started` (the worktree's real path). A
stopped run's worktree is where a process that escaped the step's tree can still be found: `engine_strays` lists the live
processes of the engine's uid with no controlling tty whose cwd is at or under a recorded worktree, and `engine status`
reports them as `strays` for a run whose lock has no live holder.

An agent step's session ended by the engine appends `process_stopped {step, visit, cause, ended}` (`engine_ledger`) once
its tree is ended, naming the pids `engine_stop.end_tree` signalled: cause `request` before the stop is recorded, `bound`
before the result is stored, `signal` while a SIGTERM's `SystemExit` unwinds (re-raised after the append) and, for a group
member `engine_session.reaping` ended, from the member's own visit.

A step that ends by itself (its leader exits, as when the memory floor or another outside signal ends it: exit -15) still
leaves its tree ended: `engine_session.launch` and `engine_commands.run` run `engine_stop.end_tree` over the dead
leader's group and descendants, and a step that names a worktree also ends, through `engine_stop.end_tree`, every process
`engine_strays.in_worktrees` matches for it (the engine, its ancestors and its live descendants are never among them,
so no other step is touched), bar a process that, or whose tree, works in a worktree another live run recorded (the run asks
with its `run_dir`): a session of another engine that shares the worktree is never ended by this one. `process_stopped` with cause `exit` names every pid ended, and is appended only when there is at
least one (an agent step before its result is read, a command step before it is graded).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from agent_tools.delivery import engine_commands, engine_ledger, engine_session, engine_stop, engine_strays


def started(run_dir: Path, step: str, visit: int, pid: int, now: Callable[[], str], *,
            answered: bool = False, cwd: str | None = None) -> None:
    """Append `process_started`; `answered` and `cwd` are members only when given."""
    engine_ledger.append_event(run_dir, {
        "event": "process_started", "at": now(), "step": step, "visit": visit, "pid": pid, "started": now(),
        **({"answered": True} if answered else {}), **({"cwd": cwd} if cwd is not None else {})})


def record(run_dir: Path, step: str, visit: int, cause: str, ended: Iterable[int],
           now: Callable[[], str]) -> None:
    """Append `process_stopped`, naming `ended` in the order given."""
    engine_ledger.append_event(run_dir, {"event": "process_stopped", "at": now(), "step": step, "visit": visit,
                                         "cause": cause, "ended": list(ended)})


@contextlib.contextmanager
def recording(run_dir: Path, step: str, visit: int, now: Callable[[], str]) -> Iterator[None]:
    """Record the tree a `Stopped` or a SIGTERM's `SystemExit` ended, then raise it again; any other exception,
    or one that names no `ended`, passes through unrecorded."""
    try:
        yield
    except (engine_stop.Stopped, SystemExit) as error:  # the tree is ended: record it, then go on unwinding
        if hasattr(error, "ended"):
            record(run_dir, step, visit, "request" if isinstance(error, engine_stop.Stopped) else "signal",
                   error.ended, now)
        raise


def command_ended(run_dir: Path, step: str, visit: int, ran: engine_commands.Ran,
                  now: Callable[[], str]) -> None:
    if ran.ended or ran.timed_out:  # a timeout (the command's or the guard's) is a bound, else the leader ended by itself
        record(run_dir, step, visit, "bound" if ran.timed_out or ran.outcome == "refused" else "exit",
               ran.ended, now)


def session_ended(run_dir: Path, step: str, visit: int, launched: engine_session.Launched, root: str,
                  worktree: bool, now: Callable[[], str]) -> None:
    if launched.timed_out:
        record(run_dir, step, visit, "bound", launched.ended, now)
    elif engine_session.ending():  # `reaping` ended a group member
        if launched.ended:
            record(run_dir, step, visit, "signal", launched.ended, now)
    else:  # the leader ended by itself: what it left in its group, then in the worktree, is ended
        left = sorted({*launched.ended, *(engine_strays.end_in_worktree(root, run_dir) if worktree else ())})
        if left:
            record(run_dir, step, visit, "exit", left, now)
