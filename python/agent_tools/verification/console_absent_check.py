"""`console_absent_check`: the held check that a Mac runs no console of its own.

`python -m agent_tools.verification.console_absent_check [--port N] [--launchctl PATH] [--lsof PATH]` reads
these, in this order, each child run with a 10 second timeout:

1. `launchctl print gui/<uid>/org.nixos.agent-console`, the owner's login domain;
2. `launchctl print system/org.nixos.agent-console`, the boot domain, read whatever the first said;
3. `lsof -nP -a -iTCP:<port> -sTCP:LISTEN -Fpcn`, the listeners on the console port (`--port`,
   default `service.DEFAULT_PORT`), read only when neither domain holds the label and both were read;
4. only when `lsof` names no listener that covers the console's address, one momentary bind of
   `127.0.0.1:<port>`: `lsof` run as the login agent lists only that user's sockets, so a listener
   of another user is seen only by this bind.

The rules, read in this order:

1. the label prints (exit 0) in either domain, whether or not the other was read: `console_loaded`,
   not met, exit 1;
2. a `launchctl print` that cannot start, times out, or exits with anything but `0` or a member of
   `NO_SERVICE_EXITS` (the label is not loaded there), with the label in neither: `launchctl_unread`,
   not yet, exit 75;
3. the `lsof` read cannot start, times out, exits other than 0 or 1, exits 1 with output, or writes
   anything to stderr (a diagnostic means the listing may be partial): `lsof_unread`, not yet, exit 75
   (`lsof` exits 1 with no output and no diagnostic when nothing listens);
4. a listener that covers the console's address and whose command name is not exactly `FORWARD`:
   `port_taken`, not met, exit 1. A listener covers it when it binds `127.0.0.1` (any `127.` address)
   or a wildcard (`*`, `0.0.0.0`, `[::]`); one bound only to `[::1]` or to a LAN address does not,
   for it leaves `127.0.0.1:<port>` to the forward;
5. no covering listener named, and the bind finds the port in use or cannot read it: `listener_unread`,
   not yet, exit 75 (a listener `lsof` could not attribute);
6. otherwise `met`, exit 0: no console is loaded, and the port is free or held only by the ssh
   forward to the console's host.

The `-F` output is parsed by line: a `p<pid>` line opens a process, the `c<name>` line after it
names it, each `n<address>:<port>` line after that is one of its sockets, and every other line is
ignored.

Output: exactly one stdout line, `json.dumps(result, sort_keys=True)`, with `gui` and `system`
(whether the label is loaded there, or null when not read), `listeners` (the sorted command names of
the covering listeners, or null when not read), `status` (`met`, `not_met` or `not_yet`) and `reason`
when not met. It prints no child output, writes nothing, and sends nothing over the network; the one
bind is released at once. A usage error exits 2. The module imports only the standard library and
`agent_tools.console.service`.
"""
import argparse
import errno
import json
import os
import socket
import subprocess
import sys

from agent_tools.console import service

LABEL = "org.nixos.agent-console"
NO_SERVICE_EXITS = (112, 113, 125)
FORWARD = "ssh"
NOT_YET = 75
TIMEOUT = 10
LOOPBACK = "127.0.0.1"
WILDCARDS = ("*", "0.0.0.0", "[::]")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="console_absent_check", description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=service.DEFAULT_PORT,
                        help="the console port")
    parser.add_argument("--launchctl", default="/bin/launchctl", help="the launchctl program")
    parser.add_argument("--lsof", default="/usr/sbin/lsof", help="the lsof program")
    return parser


def sockets_of(output: str) -> list[tuple[str, str]]:
    """The (command name, bound address) of each socket of an `lsof -Fpcn` listing."""
    sockets: list[tuple[str, str]] = []
    command: str | None = None
    for line in output.splitlines():
        if line.startswith("p"):
            command = ""
        elif line.startswith("c") and command == "":
            command = line[1:]
        elif line.startswith("n") and command is not None:
            sockets.append((command, line[1:].rpartition(":")[0]))
    return sockets


def covers_loopback(address: str) -> bool:
    """Whether a listener bound to this address holds `127.0.0.1` too."""
    return address in WILDCARDS or address.startswith("127.")


def port_in_use(port: int) -> bool | None:
    """Whether `127.0.0.1:<port>` cannot be bound; None when the bind fails for another reason."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((LOOPBACK, port))
        except OSError as error:
            return True if error.errno == errno.EADDRINUSE else None
    return False


def main(argv: list[str] | None = None, *, run=subprocess.run, uid: int | None = None,
         in_use=port_in_use) -> int:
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

    unread = False
    for key, domain in (("gui", f"gui/{uid}"), ("system", "system")):
        answer = read([args.launchctl, "print", f"{domain}/{LABEL}"])
        if answer is None or answer.returncode not in (0, *NO_SERVICE_EXITS):
            unread = True
        else:
            shown[key] = answer.returncode == 0
    if shown["gui"] or shown["system"]:
        return finish("not_met", 1, "console_loaded")
    if unread:
        return finish("not_yet", NOT_YET, "launchctl_unread")
    answer = read([args.lsof, "-nP", "-a", f"-iTCP:{args.port}", "-sTCP:LISTEN", "-Fpcn"])
    if (answer is None or answer.returncode not in (0, 1)
            or (answer.returncode == 1 and answer.stdout) or answer.stderr):
        return finish("not_yet", NOT_YET, "lsof_unread")
    names = sorted(name for name, address in sockets_of(answer.stdout)
                   if covers_loopback(address))
    shown["listeners"] = names
    if any(name != FORWARD for name in names):
        return finish("not_met", 1, "port_taken")
    if not names and in_use(args.port) is not False:
        return finish("not_yet", NOT_YET, "listener_unread")
    return finish("met", 0)


if __name__ == "__main__":
    sys.exit(main())
