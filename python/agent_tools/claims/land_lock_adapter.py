"""The land lock as a child process, and the names of its refs.

JSON adapter to the .NET tool.

`land` runs one argv, built by the caller from `siblings.platform_argv(NAME, ROW)` and a
`land <action> ...` tail, and returns the one JSON line the child prints. It returns no exit
status: a caller grades the line's `verdict` and `error`. The land-ref prefixes, the two name
patterns (as strings, the land lock compiles them) and the queue's two limits are the format
of the refs the land lock writes; they are defined here once so a caller reads them without
importing the land lock. `ROW` repeats the `forge-claim` row of `lib/agent-tools.nix` and moves
with it.
"""
import json
import subprocess

NAME = "forge-claim"
ROW = "dotnet"
LOCK_PREFIX = "refs/agent-locks/land/"
BEAT_PREFIX = "refs/agent-locks/land-beat/"
WAIT_PREFIX = "refs/agent-locks/land-wait/"
RETURN_PREFIX = "refs/agent-locks/land-return/"
LEASE_PREFIX = "refs/agent-locks/land-lease/"
WAITER_PATTERN = r"(\d+)-(\d+)-(\d+)"  # <since>-<pr>-<beat>, a lease's name too
FREED_PATTERN = r"freed-(\d+)-(\d+)"  # freed-<pr>-<time>, beside a return registration
QUEUE_LIVE = 390  # a registration not refreshed for this long is dead
QUEUE_SKEW = 60  # a registration whose beat is this far ahead of the forge's clock is dead


def land(argv, timeout=None):
    """Run the land lock child once and return the one JSON line it printed.

    `timeout` (seconds) bounds a caller that must not hang on the child; `subprocess.TimeoutExpired` is the caller's to catch.
    """
    out = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=timeout)
    return json.loads(out.stdout)
