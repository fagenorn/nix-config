"""A stand-in for a process that holds one host build slot through `agent_tools.delivery.build_slot` (#2447).

Run as `python holder.py <count> <ready file>` with `BUILD_SLOT_DIR` and `PYTHONPATH` set: it holds a
slot of `<count>` with `build_slot.hold`, writes the `AGENT_BUILD_SLOT` value it exported to `<ready file>`,
then sleeps up to 120 seconds and exits 0. The test ends it with SIGKILL, which frees the lock.
"""

import os
import sys
import time

from agent_tools.delivery import build_slot


def main(argv: list[str]) -> int:
    count, ready = int(argv[0]), argv[1]
    with build_slot.hold(count, on_wait=lambda: None, on_waited=lambda: None):
        with open(ready + ".part", "w", encoding="utf-8") as handle:
            handle.write(os.environ[build_slot.ENV])
        os.rename(ready + ".part", ready)
        time.sleep(120)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
