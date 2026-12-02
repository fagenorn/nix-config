"""The Python `forge-claim` on the parity harness's fake clock: `python3 tests/claims_parity_clock.py <argv>`.

The harness puts `CLAIMS_PARITY_CLOCK` (the clock's start, in seconds) in every case's environment. This
launcher sets the seams the land lock and forge-claim read their time through, `forge_land_lock.monotonic`,
`forge_land_lock.sleep` and `forge_claim.sleep`, to one clock that starts there and that `sleep` advances
without waiting, then runs `forge_claim.main` on the argv it was given. `time` itself is never patched, so
a `subprocess` timeout and the fake `gh` keep real time.
"""
import os
import sys

from agent_tools.claims import forge_claim, forge_land_lock


class FakeClock:
    def __init__(self, start: float) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


def main() -> int:
    clock = FakeClock(float(os.environ["CLAIMS_PARITY_CLOCK"]))
    forge_land_lock.monotonic = clock.monotonic
    forge_land_lock.sleep = clock.sleep
    forge_claim.sleep = clock.sleep
    return forge_claim.main()


if __name__ == "__main__":
    sys.exit(main())
