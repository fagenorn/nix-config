"""`absent_check`: the held check that a Mac runs no console of its own.

`python -m agent_tools.console.absent_check [--port N] [--launchctl PATH] [--lsof PATH]` reads
three things, in this order, each through a child run with a 10 second timeout:

1. `launchctl print gui/<uid>/org.nixos.agent-console`, the owner's login domain;
2. `launchctl print system/org.nixos.agent-console`, the boot domain;
3. `lsof -nP -a -iTCP:<port> -sTCP:LISTEN -Fpc`, the listeners on the console port (`--port`,
   default `service.DEFAULT_PORT`).

The rules, read in this order:

1. a `launchctl print` that cannot start, times out, or exits with anything but `0` or a member of
   `NO_SERVICE_EXITS` (the label is not loaded there): `launchctl_unread`, not yet, exit 75;
2. the label prints (exit 0) in either domain: `console_loaded`, not met, exit 1;
3. the `lsof` read cannot start, times out, exits other than 0 or 1, or exits 1 with output:
   `lsof_unread`, not yet, exit 75 (`lsof` exits 1 with no output when nothing listens);
4. a listener whose command name is not exactly `FORWARD`: `port_taken`, not met, exit 1;
5. otherwise `met`, exit 0: no console is loaded, and the port is free or held only by the ssh
   forward to the console's host.

The `-F` output is parsed by line: a `p<pid>` line opens a process, the `c<name>` line after it
names it, and every other line is ignored.

Output: exactly one stdout line, `json.dumps(result, sort_keys=True)`, with `gui` and `system`
(whether the label is loaded there, or null when not read), `listeners` (the sorted command names,
or null when not read), `status` (`met`, `not_met` or `not_yet`) and `reason` when not met. It
prints no child output, writes nothing and never touches the network. A usage error exits 2. The
module imports only the standard library and `agent_tools.console.service`.
"""
import argparse
import json
import os
import subprocess
import sys

from . import service

LABEL = "org.nixos.agent-console"
NO_SERVICE_EXITS = (112, 113, 125)
FORWARD = "ssh"
NOT_YET = 75
TIMEOUT = 10


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="absent_check", description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=service.DEFAULT_PORT,
                        help="the console port")
    parser.add_argument("--launchctl", default="/bin/launchctl", help="the launchctl program")
    parser.add_argument("--lsof", default="/usr/sbin/lsof", help="the lsof program")
    return parser


def listeners_of(output: str) -> list[str]:
    """The sorted command names of an `lsof -Fpc` listing."""
    names: list[str] = []
    opened = False
    for line in output.splitlines():
        if line.startswith("p"):
            opened = True
        elif line.startswith("c") and opened:
            names.append(line[1:])
            opened = False
    return sorted(names)


def main(argv: list[str] | None = None, *, run=subprocess.run, uid: int | None = None) -> int:
    args = build_parser().parse_args(argv)
    uid = os.getuid() if uid is None else uid
    shown: dict = {"gui": None, "system": None, "listeners": None}

    def finish(status: str, code: int, reason: str | None = None) -> int:
        print(json.dumps({**shown, "status": status, **({"reason": reason} if reason else {})},
                         sort_keys=True))
        return code

    def read(argv: list[str]) -> subprocess.CompletedProcess | None:
        try:
            return run(argv, capture_output=True, text=True, timeout=TIMEOUT, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None

    for key, domain in (("gui", f"gui/{uid}"), ("system", "system")):
        answer = read([args.launchctl, "print", f"{domain}/{LABEL}"])
        if answer is None or answer.returncode not in (0, *NO_SERVICE_EXITS):
            return finish("not_yet", NOT_YET, "launchctl_unread")
        shown[key] = answer.returncode == 0
    if shown["gui"] or shown["system"]:
        return finish("not_met", 1, "console_loaded")
    answer = read([args.lsof, "-nP", "-a", f"-iTCP:{args.port}", "-sTCP:LISTEN", "-Fpc"])
    if (answer is None or answer.returncode not in (0, 1)
            or (answer.returncode == 1 and answer.stdout)):
        return finish("not_yet", NOT_YET, "lsof_unread")
    shown["listeners"] = listeners_of(answer.stdout)
    if any(name != FORWARD for name in shown["listeners"]):
        return finish("not_met", 1, "port_taken")
    return finish("met", 0)


if __name__ == "__main__":
    sys.exit(main())
