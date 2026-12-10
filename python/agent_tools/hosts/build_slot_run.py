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
`NO_SLOT_LINE`, exits 75 and runs nothing (the caller runs the identical call again, as for `verify-slot`); a signal
during the wait exits 128 plus its number. A process that inherited a slot (an engine heavy step's, or an enclosing
`build-slot run`) uses it and takes none. A host that declares no `build_slots`, or whose installed declaration the
tree's validator refuses (the previous generation's, until `just switch` installs the matching one), has no bound: the
second case prints `UNUSABLE_LINE` on stderr and `ARGV` runs at once, so `just build` and `just switch` can still install
the declaration that fixes it.
Nothing is kept between runs: the queue ticket and arrival files exist only during the wait.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import signal
import subprocess
import sys

from agent_tools.delivery import host_admission
from agent_tools.hosts import build_slot

WAITING_LINE = "build-slot: all {count} build slots of this host are taken; waiting"
NO_SLOT_LINE = "build-slot: no build slot came free within {limit}s; nothing ran"
UNUSABLE_LINE = "build-slot: the host declaration is unusable ({error}); running with no build bound"
NO_SLOT_EXIT = 75
USAGE_EXIT = 2
CANNOT_START_EXIT = 127
_WAIT_SIGNALS = (signal.SIGINT, signal.SIGHUP)


def _say(line: str) -> None:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


def _leave_on_signal(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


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
        _say(WAITING_LINE.format(count=count))
        for number in _WAIT_SIGNALS:
            previous[number] = signal.signal(number, _leave_on_signal)

    def on_waited() -> None:
        for number, handler in previous.items():
            signal.signal(number, handler)
        previous.clear()

    handed_in = bool(build_slot.fds())  # a slot the caller holds is the caller's to free
    try:
        with build_slot.hold(count, on_wait=on_wait, on_waited=on_waited, wait_limit=wait_limit, exit_on_sigterm=True):
            try:
                code = subprocess.run(argv, pass_fds=build_slot.fds(), env=build_slot.dotnet_off(os.environ)).returncode
            except OSError as error:
                _say(f"build-slot: cannot start {argv[0]}: {error}")
                return CANNOT_START_EXIT
            finally:
                if not handed_in:
                    for descriptor in build_slot.fds():  # a detached child that kept the descriptor shares this lock
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
    except build_slot.NoBuildSlot:
        _say(NO_SLOT_LINE.format(limit=wait_limit))
        return NO_SLOT_EXIT
    return 128 - code if code < 0 else code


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
