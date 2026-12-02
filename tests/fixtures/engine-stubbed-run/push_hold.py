"""A bare repository's `pre-receive` hook for the engine's stubbed runs: it holds a push of a branch until a file exists.

Run as `python push_hold.py <state.json>` with git's hook input on stdin (`<old> <new> <ref>` per line). The state is a
list of `{"branch", "path", "after", "seen"}`: the push of the (`after` + 1)th distinct head of `branch` waits until the
file `path` exists (at most `LIMIT` seconds), and every distinct head is recorded in `seen`. A push of a branch no entry
names, or of a head already seen, waits for nothing. The hook always allows the push. It replaces the state file whole (a rename), so a reader polling it never sees it half written.
"""

import fcntl
import json
import os
import sys
import time
from pathlib import Path

LIMIT = 600
ZERO = "0" * 40


def main(argv: list[str]) -> int:
    state_path = Path(argv[0])
    waits = []
    with open(f"{state_path}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = json.loads(state_path.read_text(encoding="utf-8"))
        for line in sys.stdin.read().splitlines():
            _, new, ref = line.split(" ", 2)
            for entry in entries:
                if ref == f"refs/heads/{entry['branch']}" and new != ZERO and new not in entry["seen"]:
                    if len(entry["seen"]) == entry["after"]:
                        waits.append(entry["path"])
                    entry["seen"].append(new)
        staged = Path(f"{state_path}.new")  # replaced whole, so a poll of the state never reads it half written
        staged.write_text(json.dumps(entries), encoding="utf-8")
        os.replace(staged, state_path)
    deadline = time.monotonic() + LIMIT
    for path in waits:
        while not Path(path).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
