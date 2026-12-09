"""A stand-in for a process that holds one host build slot through `agent_tools.hosts.build_slot` (#2447).

Run as `python holder.py <count> <ready file> [<child argv>...]` with `BUILD_SLOT_DIR` and `PYTHONPATH` set: it holds a
slot of `<count>` with `build_slot.hold` and writes the `AGENT_BUILD_SLOT` value it exported to `<ready file>`. With no
child argv it sleeps up to 120 seconds and exits 0; the test ends it with SIGKILL, which frees the lock. With a child argv
it runs the child as its descendant, which inherits the slot's descriptor as a spawn does, and exits with the child's code.
"""

import os
import subprocess
import sys
import time

from agent_tools.hosts import build_slot


def main(argv: list[str]) -> int:
    count, ready, child = int(argv[0]), argv[1], argv[2:]
    with build_slot.hold(count, on_wait=lambda: None, on_waited=lambda: None):
        with open(ready + ".part", "w", encoding="utf-8") as handle:
            handle.write(os.environ[build_slot.ENV])
        os.rename(ready + ".part", ready)
        if child:
            return subprocess.run(child, pass_fds=build_slot.fds()).returncode
        time.sleep(120)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
