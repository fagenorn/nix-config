"""The Python `forge-claim` on the parity harness's fake clock: `python3 tests/claims_parity_clock.py <argv>`.

The harness puts `CLAIMS_PARITY_CLOCK` (the clock's start, in seconds) in every case's environment. This
launcher sets the seams the land lock and forge-claim read their time through, `forge_land_lock.monotonic`,
`forge_land_lock.sleep` and `forge_claim.sleep`, to one clock that starts there and that `sleep` advances
without waiting, then runs `forge_claim.main` on the argv it was given. `time` itself is never patched, so
a `subprocess` timeout and the fake `gh` keep real time.

A background process the land lock would start (`hold --detach`'s beater, a kept place's keeper) is not started:
its argv, from `land` on, is appended as a JSON line to the file `CLAIMS_PARITY_SPAWNED` names, and the
answer is the pid 4242, so a run is deterministic and the harness records what would have started. The
owner it names is the fake one `CLAIMS_PARITY_OWNER` gives (`<pid> <start time>`), none when unset; a keeper started
from a step follows the session above it, `CLAIMS_PARITY_OWNER_ABOVE`.
"""
import json
import os
import subprocess
import sys
import types

from agent_tools.claims import forge_claim, forge_land_lock


class FakeClock:
    def __init__(self, start: float) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


class NotStarted:
    """Stands in for `subprocess.Popen` in the land lock: records the argv it was given and starts nothing."""
    pid = 4242

    def __init__(self, argv, **_options) -> None:
        argv = list(argv)
        with open(os.environ["CLAIMS_PARITY_SPAWNED"], "a", encoding="utf-8") as spawned:
            spawned.write(json.dumps(argv[argv.index("land"):]) + "\n")


def owner(above: int = 0) -> tuple[int, str] | None:
    pid, _, started = os.environ.get("CLAIMS_PARITY_OWNER_ABOVE" if above else "CLAIMS_PARITY_OWNER", "").partition(" ")
    return (int(pid), started) if pid else None


def main() -> int:
    clock = FakeClock(float(os.environ["CLAIMS_PARITY_CLOCK"]))
    forge_land_lock.monotonic = clock.monotonic
    forge_land_lock.sleep = clock.sleep
    forge_claim.sleep = clock.sleep
    forge_land_lock.find_owner = owner
    forge_land_lock.subprocess = types.SimpleNamespace(**{**vars(subprocess), "Popen": NotStarted})
    return forge_claim.main()


if __name__ == "__main__":
    sys.exit(main())
