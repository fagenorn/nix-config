"""A stand-in for a process that holds one host build slot through `agent_tools.hosts.build_slot` (#2447).

Run as `python holder.py [--hand-nothing|--hand-name-only] <count> <ready file> [<child argv>...]` with `BUILD_SLOT_DIR` and `PYTHONPATH` set: it holds a
slot of `<count>` with `build_slot.hold` and writes the `AGENT_BUILD_SLOT` value it exported to `<ready file>`. With no
child argv it sleeps up to 120 seconds and exits 0; the test ends it with SIGKILL, which frees the lock. With a child argv
it runs the child as its descendant, which inherits the slot's descriptor as a spawn does, and exits with the child's code.
With `--hand-nothing` the child gets neither the descriptor (`close_fds`) nor `AGENT_BUILD_SLOT`, as the checks of an engine
that holds one slot for its whole run see it (the engine installed before 2493, #2511). With `--hand-name-only` the child gets
`close_fds` and keeps `AGENT_BUILD_SLOT`, which is how a session's shell sees an engine-held slot (#2561).
"""

import os
import subprocess
import sys
import time

from agent_tools.hosts import build_slot


def main(argv: list[str]) -> int:
    hand_nothing, name_only = argv[:1] == ["--hand-nothing"], argv[:1] == ["--hand-name-only"]
    argv = argv[1:] if hand_nothing or name_only else argv
    count, ready, child = int(argv[0]), argv[1], argv[2:]
    with build_slot.hold(count, on_wait=lambda: None, on_waited=lambda: None):
        with open(ready + ".part", "w", encoding="utf-8") as handle:
            handle.write(os.environ[build_slot.ENV])
        os.rename(ready + ".part", ready)
        if child and hand_nothing:
            env = {key: value for key, value in os.environ.items() if key != build_slot.ENV}
            return subprocess.run(child, close_fds=True, env=env).returncode
        if child and name_only:
            return subprocess.run(child, close_fds=True).returncode
        if child:
            return subprocess.run(child, pass_fds=build_slot.fds()).returncode
        time.sleep(120)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
