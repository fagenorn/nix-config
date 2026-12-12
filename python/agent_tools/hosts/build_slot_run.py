"""`build-slot`: run one command while holding one of this host's build slots (issue 2511, ADR-delivery-042).

    build-slot run [--wait-limit SECONDS] -- ARGV...

The justfile's recipes that build or test run through it, so an agent step's build waits in line for a slot as an
engine heavy step's does. `run` takes one of the host's declared `build_slots` through `build_slot.hold` (in arrival
order), runs `ARGV` with this process's stdin, stdout, stderr, working directory and environment plus the exported
`AGENT_BUILD_SLOT`, passes the slot's descriptor on (`pass_fds`), and returns the command's exit code. The slot is
freed (unlocked, for every process that shares the lock) the moment the command returns, whatever a detached child of it kept
open; a slot the caller handed in stays the caller's. A command that runs in a held slot gets the .NET
compiler server and MSBuild node reuse off (`build_slot.DOTNET_ENV`, through `build_slot.dotnet_off`; a command that holds
no slot gets none of it), so a .NET build leaves no server holding the slot's descriptor once it returns (leftover
VBCSCompiler servers held slots four times on 9 Dec). The command's stdout is never written to here:
`agent-tools-dotnet-build`'s is captured as a path.

While every slot is taken it prints `WAITING_LINE` once on stderr. When none comes free within `--wait-limit` it prints
`NO_SLOT_LINE` (on a host that states `memory_budget_gib`, `NO_ROOM_LINE`: no room in the memory budget came free, as `verify-slot` says), exits 75 and runs nothing (the caller runs the identical call again, as for `verify-slot`); a signal
during the wait exits 128 plus its number. A process that inherited a slot (an engine heavy step's, or an enclosing
`build-slot run`) uses it and takes none. A host that declares no `build_slots`, or whose installed declaration the
tree's validator refuses (the previous generation's, until `just switch` installs the matching one), has no bound: the
second case prints `UNUSABLE_LINE` on stderr and `ARGV` runs at once, so `just build` and `just switch` can still install
the declaration that fixes it. On a host that states `memory_budget_gib` the run is admitted by the memory its kind (`verify_history.job_kind` of
its argv) is charged (`build_slot`, issue 2638, ADR-delivery-051).

History. A run that took a slot of its own appends one line to `history.jsonl` of the verify slot directory
(`verify_slot.slot_dir()`, `agent_tools.delivery.verify_history`), after it freed the slot: lane `build-slot`, the wait
from before the hold to the slot taken, the hold to the slot freed, the exit code, the command cut to three words, its `kind` and `ci` (worked out from the whole argv and the running account) and the
tree peak `verify_tree.TreePeak` read of the command's process tree (a null `place`, `head` and `tree`). A run that
took its slot itself and samples also publishes each reading as the `used` of its claim (`build_slot.publish_use`, issue 2696), for the
memory budget's never-fits judgement. A run that
samples exports `AGENT_TREE_SAMPLED=<its pid>` to its command; one whose environment carries that variable naming a
live pid starts no sampler, as an outer run's already reads its tree, and writes null peak keys and `tree_peak_outer`
true (`verify_tree`; a dead pid is ignored). A wait that
ended with no slot (exit 75, or a signal's 128 plus its number) writes its wait, a null hold and a null peak. A Ctrl-C during the hold kills the command and records exit 130 with the hold. A run that
inherited a slot, or ran with no bound or inside an ancestor's slot, writes nothing. A history that cannot be
written (directory, link or file refused) prints `HISTORY_LOST_LINE` once on stderr, and the exit code stays the
command's. The queue ticket and arrival files exist only during the wait.

The activation (issue 2634, ADR-delivery-042). A run whose environment carries `AGENT_BUILD_ACTIVATION=1`
(`build_slot.ACTIVATION_ENV`) holds its slot as the activation: it takes the next free slot ahead of every waiter. The
console's activation run sets the mark (`activation_run.record`, around the contract's `just switch`, whose `build`
dependency runs here); a run by hand does not and queues like any delivery. The variable is removed from the command's
environment, so no descendant, a nested `build-slot run` included, counts as the activation.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import host_admission, verify_history, verify_slot, verify_tree
from agent_tools.hosts import build_slot

WAITING_LINE = "build-slot: all {count} build slots of this host are taken; waiting"
NO_SLOT_LINE = "build-slot: no build slot came free within {limit}s; nothing ran"
NO_ROOM_LINE = "build-slot: no room in the memory budget of this host came free within {limit}s; nothing ran"  # as `verify_slot.NO_ROOM_LINE`
UNUSABLE_LINE = "build-slot: the host declaration is unusable ({error}); running with no build bound"
HISTORY_LOST_LINE = "build-slot: cannot record this run in {path}: {error}"
NO_SLOT_EXIT = 75
USAGE_EXIT = 2
CANNOT_START_EXIT = 127
_WAIT_SIGNALS = (signal.SIGINT, signal.SIGHUP)


def _say(line: str) -> None:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


def _leave_on_signal(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


def _start(argv: list[str], measured: bool, slot: build_slot.Slot | None = None) -> tuple[int, tuple[int | None, str | None], bool]:
    """Run `argv` in the held slot and return its exit code, when `measured` its tree peak and the time it was read,
    and whether an outer sampler reads its tree.

    A `measured` run whose environment carries `verify_tree.SAMPLED_ENV` naming a live pid starts no sampler (the
    outer one reads this tree) and answers a null peak and True; otherwise it exports the marker with its own pid.

    The command is killed and waited for when an exception reaches this wait; a Ctrl-C is answered as the exit 130 so
    the hold is still recorded. The sampler stops as soon as the command has exited."""
    outer = measured and verify_tree.outer_sampled(os.environ)
    sampling = measured and not outer
    env = build_slot.dotnet_off(os.environ)
    env.pop(build_slot.ACTIVATION_ENV, None)  # no descendant counts as the activation
    if sampling:
        env = verify_tree.sampled_env(env, os.getpid())
    child = subprocess.Popen(argv, pass_fds=build_slot.fds(), env=env)
    first, interval = verify_tree.schedule()
    publish = None if slot is None or slot.inherited else (lambda used: build_slot.publish_use(slot, used))
    sampler = (verify_tree.TreePeak(child.pid, verify_tree.footprint_path(), first, interval, on_reading=publish)
               if sampling else None)
    if sampler is not None:
        sampler.start()
    try:
        code = child.wait()
    except KeyboardInterrupt:
        child.kill()
        child.wait()
        code = 128 + signal.SIGINT
    except BaseException:
        child.kill()
        child.wait()
        raise
    finally:
        peak = sampler.stop() if sampler is not None else (None, None)
    return code, peak, outer


def _record(argv: list[str], started: datetime, waited: float, held: float | None, code: int,
            peak: tuple[int | None, str | None], outer: bool = False) -> None:
    """Append this run's line to the verify slot directory's history; `held` is None for a wait that ended with no slot.

    A history that cannot be written is reported once on stderr and never changes the run's exit code."""
    directory = verify_slot.slot_dir()
    path = verify_history.history_path(directory)
    try:
        verify_slot.prepare_dir(directory)
        verify_history.append(path, verify_history.entry(
            verify_slot.repository_group(Path.cwd()), argv, started, waited, held, code, None,
            owner=os.environ.get(verify_slot.OWNER_ENV) or None, lane=verify_history.BUILD_LANE,
            tree_peak_bytes=peak[0], tree_peak_at=peak[1], tree_peak_outer=outer, account=verify_history.running_account()))
    except (OSError, ValueError, verify_slot.SlotError) as error:
        _say(HISTORY_LOST_LINE.format(path=path, error=error))


def run_command(argv: list[str], wait_limit: int | None) -> int:
    """Run `argv` inside a build slot and return its exit code (75 and nothing run when no slot came free)."""
    try:
        count = build_slot.declared()
    except host_admission.DeclarationError as error:
        # The installed declaration is the previous generation's until `just switch` installs the matching one, and `just
        # build` and `switch` run under this wrapper: refusing here would lock the host out of the switch that fixes it.
        _say(UNUSABLE_LINE.format(error=error))
        count = None
    previous: dict[int, object] = {}

    def on_wait() -> None:
        if build_slot.budget_gib() is None:  # a budget host is told what its memory budget holds, never a count of slots
            _say(WAITING_LINE.format(count=count))
        for number in _WAIT_SIGNALS:
            previous[number] = signal.signal(number, _leave_on_signal)

    def on_waited() -> None:
        for number, handler in previous.items():
            signal.signal(number, handler)
        previous.clear()

    activation = os.environ.get(build_slot.ACTIVATION_ENV) == "1"
    started = datetime.now(timezone.utc)
    begin = time.monotonic()
    took, taken, waited, code = False, begin, 0.0, CANNOT_START_EXIT
    waiting = True
    peak: tuple[int | None, str | None] = (None, None)
    outer = False
    try:
        # `hold` unlocks a slot it took as the block ends, whatever a detached child kept open; a slot the caller handed in stays its own
        with build_slot.hold(count, on_wait=on_wait, on_waited=on_waited, wait_limit=wait_limit, exit_on_sigterm=True,
                             kind=verify_history.job_kind(verify_slot.repository_group(Path.cwd()), argv),
                             activation=activation, say=lambda text: _say(f"build-slot: {text}")) as slot:
            taken = time.monotonic()
            waited = taken - begin
            waiting = False
            took = slot is not None and not slot.inherited
            try:
                code, peak, outer = _start(argv, took, slot)
            except OSError as error:
                _say(f"build-slot: cannot start {argv[0]}: {error}")
    except build_slot.NoBuildSlot:
        _say((NO_SLOT_LINE if build_slot.budget_gib() is None else NO_ROOM_LINE).format(limit=wait_limit))  # a budget host waited for memory, not a slot
        _record(argv, started, time.monotonic() - begin, None, NO_SLOT_EXIT, (None, None))
        return NO_SLOT_EXIT
    except SystemExit as leaving:
        if waiting and isinstance(leaving.code, int):  # a signal ended the wait, so the command never ran
            _record(argv, started, time.monotonic() - begin, None, leaving.code, (None, None))
        raise
    code = 128 - code if code < 0 else code  # a command a signal killed: the shell's 128 plus the signal, recorded as returned
    if took:
        _record(argv, started, waited, time.monotonic() - taken, code, peak, outer)
    return code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build-slot", description="Run a command while holding one of this host's build slots.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run ARGV in a build slot (use `--` before ARGV)",
                              usage="build-slot run [--wait-limit SECONDS] -- ARGV...")
    run.add_argument("--wait-limit", type=int, default=None, metavar="SECONDS",
                     help="give up with exit 75 when no slot comes free within this many seconds")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if "--" in arguments:
        split = arguments.index("--")
        arguments, command = arguments[:split], arguments[split + 1:]
    parser = build_parser()
    args = parser.parse_args(arguments)
    if args.wait_limit is not None and args.wait_limit < 1:
        parser.error("--wait-limit must be a positive integer")
    if not command:
        parser.error("run needs `--` followed by the command to run")
    try:
        return run_command(command, args.wait_limit)
    except OSError as error:
        _say(f"build-slot: cannot take a build slot: {error}")
        return USAGE_EXIT
    except KeyboardInterrupt:
        return 128 + signal.SIGINT


if __name__ == "__main__":
    sys.exit(main())
