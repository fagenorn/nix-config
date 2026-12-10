"""A stand-in for the account launcher in the engine's agent-step tests.

Run as `python claude_stub.py <log> <canned> <resumed> <exit> <diagnostic> <hold> <launcher args...>`:
it appends one compact JSON line
`{"announced", "argv", "config_dir", "cwd", "git_env", "host_settings", "stdin"}` to `<log>`
(`git_env` is the sorted names of the environment variables starting with `GIT_`;
`config_dir` and `host_settings` are the values of `CLAUDE_CONFIG_DIR` and
`CLAUDE_ACCOUNT_HOST_SETTINGS` in the environment, or null when unset), prints the bytes of the `<resumed>` file to stdout unchanged when the
launcher args hold `--resume` and `<resumed>` is not `-` (never in the `.answers.json` mode),
else those of the `<canned>` file, writes the bytes of the `<diagnostic>` file to stderr unless
`<diagnostic>` is `-`, and exits `<exit>`.

`<hold>` is `-` or a path. With a path, the stub first starts a child in its own
process group that ignores SIGTERM and holds none of the stub's pipes, waits up
to 10 s until the child has written `<hold>.ready`, writes `"<own pid> <child
pid>"` to `<hold>` and sleeps 60 s before it behaves as above. The stub keeps
the default SIGTERM action, so it exits on TERM while its child does not.

With `CLAUDE_STUB_TRAP` set in the environment the stub holds in trap mode instead: it ignores
its first SIGTERM (the default action returns for the next), forks a child that starts a new
session and sleeps 60 s, writes `"<own pid> <child pid>"` to `<hold>` and sleeps 60 s.

`CLAUDE_STUB_ORPHANS` is a comma-separated list of `own-group` (a child in a process group of its own) and
`group` (a child in the stub's own group), `new-session` (a child that starts a new session); the stub forks one
child of each kind, each sleeping 60 s, and appends their pids, in that order, to the pids it writes to `<hold>`.
Without `CLAUDE_STUB_TRAP` it then holds as above with the default SIGTERM action.

When `<exit>` is `"hang"` the stub's code is 1 and, after it has read stdin, it starts a 120 s
grandchild that stays in the stub's own process group, adds `"hang": {"child": <grandchild pid>,
"pid": <its pid>}` to the usual record, writes the log line flushed and the answer file as usual,
then sleeps 120 s, returns 1 and prints nothing on stdout.

Each record also holds `hung_alive`: a list with one `{"child": bool, "pid": bool}` per earlier log
record that has `hang`, in log order, each the zombie-aware liveness (`os.kill(pid, 0)` and a `ps -o
stat=` state not starting with `Z`) of that record's `hang` child and pid at the moment this
invocation starts; `[]` when no earlier record hangs.

`announced` is true when some `$HOME/.agents/state/engine/runs/*/events.jsonl`
holds a `session_starting` event whose `session` is the argv word after
`--session-id`, or a `session_resuming` event whose `session` is the argv word
after `--resume`: the engine recorded the session before this process read it.

Each log record also holds `answer_file` (true when `CLAUDE_ACCOUNT_ANSWER` is set) and
`account_env` (the `CLAUDE_ACCOUNT` value or null).

When `<canned>` names a file ending in `.answers.json`, it holds a JSON list of entries
`{"stdout": <absolute path>, "exit": <int>, "account": <str|null>, "all_out": <optional
{"resumes_at": str|null}>}`: invocation `n` (the lines already in `<log>`) uses entry
`min(n, len - 1)` and ignores `<exit>`; an entry whose `exit` is `"hang"` behaves as `<exit>`
`"hang"`. When `CLAUDE_ACCOUNT_ANSWER` is set, an `all_out` entry writes `{"all_out":true,"resumes_at":...}` there and prints nothing, and an entry with an
account writes `{"account":<account>}`. In the legacy mode the same variable gets
`{"account":"stub"}`.

`CLAUDE_STUB_HOLD` (seconds, default 0) is slept after the log line is appended and before
stdout is written. With `CLAUDE_STUB_STAMPS` naming a file, the stub appends one line
`{"end", "pid", "start"}` (`time.time()` before and after the hold, `os.getpid()`) to it in a
single write before printing. Without them it behaves as before.
"""

import glob
import json
import os
import signal
import subprocess
import sys
import time

CHILD = ("import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
         "open(sys.argv[1], 'w').write('ready'); time.sleep(60)")


def announced(argv: list[str]) -> bool:
    if "--session-id" in argv:
        flag, kind = "--session-id", "session_starting"
    elif "--resume" in argv:
        flag, kind = "--resume", "session_resuming"
    else:
        return False
    session = argv[argv.index(flag) + 1]
    pattern = os.path.join(os.environ["HOME"], ".agents/state/engine/runs/*/events.jsonl")
    for path in glob.glob(pattern):
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("event") == kind and event.get("session") == session:
                    return True
    return False


def invocations(log: str) -> int:
    if not os.path.exists(log):
        return 0
    with open(log, encoding="utf-8") as handle:
        return sum(1 for _ in handle)


# The system ps by absolute path (ADR-system-008): the procps ps first on PATH drops the state letter. This stub is a
# stdlib-only script with no package path, so it spells the path as tests/test_engine_process_tables.py does.
if sys.platform == "darwin":
    PS = "/bin/ps"
else:
    PS = next((path for path in ("/run/current-system/sw/bin/ps", "/usr/bin/ps", "/bin/ps") if os.path.exists(path)),
              "/bin/ps")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    state = subprocess.run([PS, "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                           check=False).stdout.strip()
    return bool(state) and not state.startswith("Z")


def hung_alive(log: str) -> list[dict]:
    if not os.path.exists(log):
        return []
    with open(log, encoding="utf-8") as handle:
        earlier = [json.loads(line) for line in handle if line.strip()]
    return [{"child": alive(record["hang"]["child"]), "pid": alive(record["hang"]["pid"])}
            for record in earlier if "hang" in record]


def hold_with_child(hold: str) -> None:
    ready = hold + ".ready"
    child = subprocess.Popen([sys.executable, "-c", CHILD, ready], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 10
    while not os.path.exists(ready) and time.monotonic() < deadline:
        time.sleep(0.02)
    with open(hold, "w", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()} {child.pid}")
        handle.flush()
    time.sleep(60)


def forked(kinds: list[str]) -> list[int]:
    """One 60 s child for each kind of `CLAUDE_STUB_ORPHANS`, in the order given."""
    options = {"own-group": {"preexec_fn": os.setpgrp}, "new-session": {"start_new_session": True}, "group": {}}
    return [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options[kind]).pid
            for kind in kinds]


def hold_with_orphans(hold: str, trap: bool) -> None:
    """Fork the children `CLAUDE_STUB_ORPHANS` names (with `trap`, a new-session one first, the first SIGTERM ignored), then hold."""
    if trap:
        signal.signal(signal.SIGTERM, lambda signum, frame: signal.signal(signal.SIGTERM, signal.SIG_DFL))
    kinds = [kind for kind in os.environ.get("CLAUDE_STUB_ORPHANS", "").split(",") if kind]
    pids = forked((["new-session"] if trap else []) + kinds)
    with open(hold, "w", encoding="utf-8") as handle:
        handle.write(" ".join(str(pid) for pid in [os.getpid(), *pids]))
        handle.flush()
    time.sleep(60)


def main(argv: list[str]) -> int:
    log, canned, resumed, exit_arg, diagnostic, hold, words = (
        argv[0], argv[1], argv[2], argv[3], argv[4], argv[5], argv[6:])
    hang = exit_arg == "hang"
    code = 1 if hang else int(exit_arg)
    answer_path = os.environ.get("CLAUDE_ACCOUNT_ANSWER")
    entry = None
    if canned.endswith(".answers.json"):
        with open(canned, encoding="utf-8") as handle:
            entries = json.load(handle)
        entry = entries[min(invocations(log), len(entries) - 1)]
        hang = entry["exit"] == "hang"
        canned, code = entry["stdout"], 1 if hang else entry["exit"]
    record = {"announced": announced(words), "answer_file": answer_path is not None,
              "account_env": os.environ.get("CLAUDE_ACCOUNT"), "argv": words,
              "config_dir": os.environ.get("CLAUDE_CONFIG_DIR"), "cwd": os.getcwd(),
              "git_env": sorted(k for k in os.environ if k.startswith("GIT_")),
              "host_settings": os.environ.get("CLAUDE_ACCOUNT_HOST_SETTINGS"),
              "hung_alive": hung_alive(log),
              "stdin": sys.stdin.read()}
    if hang:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        record["hang"] = {"child": child.pid, "pid": os.getpid()}
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        handle.flush()
    answer, all_out = None, entry is not None and "all_out" in entry
    if answer_path is not None:
        if entry is None:
            answer = {"account": "stub"}
        elif all_out:
            answer = {"all_out": True, "resumes_at": entry["all_out"]["resumes_at"]}
        elif entry["account"] is not None:
            answer = {"account": entry["account"]}
    if answer is not None:
        with open(answer_path, "w", encoding="utf-8") as handle:
            json.dump(answer, handle)
    if hang:
        time.sleep(120)
        return code
    if hold != "-":
        trap = bool(os.environ.get("CLAUDE_STUB_TRAP"))
        if trap or os.environ.get("CLAUDE_STUB_ORPHANS"):
            hold_with_orphans(hold, trap)
        else:
            hold_with_child(hold)
    began = time.time()
    time.sleep(float(os.environ.get("CLAUDE_STUB_HOLD", "0")))
    stamps = os.environ.get("CLAUDE_STUB_STAMPS")
    if stamps:
        line = json.dumps({"end": time.time(), "pid": os.getpid(), "start": began},
                          sort_keys=True, separators=(",", ":")) + "\n"
        with open(stamps, "a", encoding="utf-8") as handle:
            handle.write(line)
    if not all_out:
        chosen = resumed if entry is None and "--resume" in words and resumed != "-" else canned
        with open(chosen, "rb") as handle:
            sys.stdout.buffer.write(handle.read())
        sys.stdout.buffer.flush()
    if diagnostic != "-":
        with open(diagnostic, "rb") as handle:
            sys.stderr.buffer.write(handle.read())
        sys.stderr.buffer.flush()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
