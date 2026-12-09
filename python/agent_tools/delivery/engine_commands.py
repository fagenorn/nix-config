"""Finding, running and grading one command step of an engine procedure (#1512).

A `command` step names an id, looked up in the platform table (`PLATFORM_MODULES`) first, then in the snapshot's project
commands; an id in neither is an `UnknownCommand` that starts no process. A platform id runs from its command row
(`siblings.platform_argv`, agent-helpers rule 3): the installed package's launcher, the .NET tool for a `dotnet` row,
else its packaged sibling module, in the snapshot's project root, with its subcommand then its
arguments, each as the flag its member names (`run.repo_root` is `--repo-root`) except an id in `POSITIONAL`, whose
arguments are bare words; a project id runs its snapshot argv then its arguments, in the entry's own cwd, with no
subcommand. `PLATFORM_MODULES` mirrors the `lib/agent-tools.nix` rows (a Python module or `dotnet`) of the commands that have a
declaration in `command_verdicts.json`; tests/test_engine_commands.py pins the mirror.

Grading: stdout is parsed strictly as one JSON document; the outcome is its `verdict` when that is a non-empty string,
else `ok` for exit 0 and `failed` otherwise. A document that is not an object is no result (`{}`).

A command that cannot start (an `OSError` from the spawn) is `failed` with exit 127 and no pid, and `on_start` is not
called. When `on_start` raises, the process is killed and reaped before the error propagates. Every run is the leader of
its own process group, and any exception while it waits (a SIGTERM to the engine, raised as `SystemExit`, and a failing
`on_start` included) kills that group and closes its pipes without waiting for EOF. A timed run (`timeout` given) also
has captured stderr, ends the tree (`engine_stop.end_tree`) at the timeout and bounds the drain by `DRAIN_SECONDS`; the timeout counts from the
spawn, `on_start` included. The deadline is armed (a `Watchdog` thread) before `on_start` runs, so a stalled `on_start`
cannot keep the group past its bound; the SIGTERM handler is installed before the spawn, timed or not, and defers a
signal until the group is owned, so a SIGTERM in the spawn interval still ends the group, and the previous handler
returns with the run. `Ran.timed_out` says the timeout fired; `Ran.ended` holds the pids it ended (a refusal by the guard's timeout carries the guard's), and an exception the run re-raises after ending the tree carries them as `ended`. A run given `stop` raises `Stopped` when it is true before
the process starts, polls it while the process runs (`engine_stop.communicate`) and raises `Stopped` once it is true,
also when the process has already ended. `Ran.stdout`/`stderr` are what it printed (stderr is empty untimed).

Every running command is registered (`_live`) from its spawn, both under `_registry`. `claim_all` closes the registry and
takes every running command for the engine's reap (`engine_session`), which ends them with its sessions in one
`engine_stop.end_trees` call. A run that starts after the close raises `SystemExit(143)` with no `ended` and spawns
nothing. A run whose entry was taken waits for the reap's ending, for at most `engine_stop.END_SECONDS +
DRAIN_SECONDS`, and then raises `SystemExit(143)` carrying `ended` (its own pids and the reap's) and returns no `Ran`,
so the ended command is never graded.

Six lifecycle ids (`LIFECYCLE_ARGV`) are rows of fixed words with numbered slots: a procedure supplies only slot
values, each one argv word, so the spelling is always the one the guard accepts; the guard judges them like any command.
`pr-create-draft` is `pr-create` with `--draft` right after `--repo <slug>`, the form the guard accepts for a draft. `run-rerun` is `gh run rerun {0} --failed
--repo {1}` (issue 2166), the permit's rerun spelling, which is the guard's `pull_request_rerun_form`: the guard judges it
first like every command, so a project rule naming `gh run rerun` exempts it only when the forge proves a pull request run.

A test may supply a lifecycle id's result by name (`INJECTED`, issue 2090): `run` then returns that exit status and stdout
graded as a run one, with no guard and no process, and `on_start` is not called; a `stop` already true still
raises `Stopped`. `INJECTED` is empty in production.

The platform command table holds each platform id's wall bound (`PLATFORM_WALL_SECONDS`) and the one bound of every
project command (`PROJECT_WALL_SECONDS`); the engine times every step run by it and captures its stderr. The module runs
processes, so the pure engine core never imports it.

Every command passes the lifecycle guard first, in the guard's accepted spelling (`command_text`), and runs marked as an
agent session so the pre-push hook judges a push it makes (issue 1515). A refusal, a timeout or an unusable guard is the
outcome `refused`, with the guard's reason as the result and no process. A run given `stop` polls it while the guard
runs and checks it before a refusal is returned: a stop raises `Stopped` there, the guard reaped, and no refusal is
graded.

Model text (issue 2165) is a value an agent step wrote; the caller names the argument paths that carry it (`model`). It never
rides a command line, which the guard reads as text. `STDIN_ARGS` names the platform ids whose module expands
`--stdin-args` (`stdin_args.expand`). For such an id `invocation` leaves out of argv each argument that is model text
and each argument whose word holds a `SHELL_ACTIVE` character, whichever step wrote it: a command step relays model
text too (an issue's criteria, a builder's acceptance), and a word the builder would have to single-quote is one the
guard may refuse. It ends argv with the one word `--stdin-args` and puts those arguments, as one JSON list of
`[flag, word]` pairs, in `Invocation.stdin`; `run` feeds that to the child's standard input through
`engine_stop.communicate` (`stdin_args` reads it there), and a run with no payload keeps its standard input at DEVNULL.
For any other id (a lifecycle id, a project id, a platform id outside `STDIN_ARGS`) nothing moves: marked model text
makes `invocation` raise `ModelTextInArgument`, and `run` answers `refused` with no guard call and no process, the
injected lifecycle path included; an unmarked word stays in argv and the guard judges it. """

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Callable, Iterator, Mapping, Sequence

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.delivery import engine_guard, engine_stop, procedure_terms
from agent_tools.hosts import build_slot
from agent_tools.system.siblings import DotnetToolUnset, platform_argv

PLATFORM_MODULES: Mapping[str, str] = MappingProxyType({
    "closing": "delivery.closing",
    "diff-scope": "delivery.diff_scope",
    "fail-proof": "delivery.fail_proof",
    "forge-claim": "dotnet",
    "independent-review": "delivery.independent_review",
    "issue-setup": "delivery.issue_setup",
    "landing": "delivery.landing",
    "look-approval": "delivery.look_approval",
    "look-shoot": "delivery.look_shoot",
    "resolve-project": "project_contract.resolve_project",
    "verified-tree": "verification.verified_tree",
    "verify-rounds": "delivery.verify_rounds",
})
LIFECYCLE_ARGV: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "git-push": ("git", "-C", "{0}", "push", "origin", "{1}"),
    "pr-create": ("gh", "pr", "create", "--repo", "{0}", "--base", "{1}", "--head", "{2}",
                  "--title", "{3}", "--body", "{4}"),
    "pr-create-draft": ("gh", "pr", "create", "--repo", "{0}", "--draft", "--base", "{1}", "--head", "{2}",
                        "--title", "{3}", "--body", "{4}"),
    "pr-merge": ("gh", "pr", "merge", "{0}", "--repo", "{1}", "--merge", "--match-head-commit",
                 "{2}", "--delete-branch"),
    "branch-delete": ("git", "-C", "{0}", "branch", "-d", "{1}"),
    "run-rerun": ("gh", "run", "rerun", "{0}", "--failed", "--repo", "{1}"),
})
LIFECYCLE_WALL_SECONDS = 600
SLOT_RE = re.compile(r"^\{(\d+)\}$")
POSITIONAL: frozenset[str] = frozenset({"diff-scope"})
STDIN_ARGS: frozenset[str] = frozenset({"closing", "fail-proof", "independent-review", "issue-setup", "landing"})
PLATFORM_WALL_SECONDS: Mapping[str, float] = MappingProxyType({
    "closing": 1200,
    "diff-scope": 300,
    "fail-proof": 3600,  # two test runs of fail_proof.RUN_SECONDS each, plus the checkout and its results command
    "forge-claim": 1200,
    "independent-review": 3600,
    "issue-setup": 1200,
    "landing": 3600,
    "look-approval": 300,
    "look-shoot": 2400,  # two screenshot runs of look_shoot.RUN_SECONDS each, plus the checkouts
    "resolve-project": 300,
    "verified-tree": 14400,
    "verify-rounds": 300,
})
PROJECT_WALL_SECONDS = 3600
NOT_STARTED = 127
TIMED_OUT = "timeout"
DRAIN_SECONDS = 5
TEXT_VALUE_FLAGS = ("--body", "--subject", "--title")
SHELL_ACTIVE = frozenset('"\\$`!')
SESSION_MARKER = "CLAUDECODE"


@dataclass(frozen=True)
class Injection:
    """The exit status and stdout a test supplies for a lifecycle id."""
    exit_code: int
    stdout: bytes = b""


INJECTED: dict[str, Injection] = {}


class UnknownCommand(LookupError):
    """A command id (or a subcommand of a project id) that neither table holds."""


class ModelTextInArgument(ValueError):
    """A step passes model text to a command that has no standard input channel for it."""


def argument(value: object) -> str:
    """A step argument as one argv word: text as is, an integer as digits, else compact JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def command_text(argv: Sequence[str]) -> str:
    """The argv in the guard's accepted spelling, words joined by one space (issue 1515, D6)."""
    def bare_or_double(word: str) -> str:
        if shlex.quote(word) == word:
            return word
        if not SHELL_ACTIVE.intersection(word):
            return f'"{word}"'
        return shlex.quote(word)

    words: list[str] = []
    index = 0
    while index < len(argv):
        word = argv[index]
        words.append(bare_or_double(word))
        if word in TEXT_VALUE_FLAGS and index + 1 < len(argv):
            value = argv[index + 1]
            words.append(shlex.quote(value) if SHELL_ACTIVE.intersection(value) else f'"{value}"')
            index += 1
        index += 1
    return " ".join(words)


@dataclass(frozen=True)
class Invocation:
    argv: tuple[str, ...]
    cwd: str
    stdin: bytes | None = None


@dataclass(frozen=True)
class CommandTable:
    platform: Mapping[str, str]
    project: Mapping[str, Mapping]
    root: str

    @classmethod
    def from_snapshot(cls, snapshot: Mapping) -> CommandTable:
        procedure_terms.load_commands()  # a DeclarationError propagates
        return cls(PLATFORM_MODULES, snapshot["bindings"]["commands"], snapshot["project"]["root"])

    def project_ids(self) -> tuple[str, ...]:
        """The project commands the platform does not run, which `invocation` resolves from the snapshot."""
        return tuple(sorted(name for name in self.project if name not in self.platform))

    def invocation(self, command: str, subcommand: str | None,
                   args: Sequence[tuple[str, object]],
                   model: frozenset[str] = frozenset()) -> Invocation:
        expands = command in self.platform and command in STDIN_ARGS
        marked = [path for path, _ in args if path in model]
        if marked and not expands and (command in self.platform or command in LIFECYCLE_ARGV
                                       or command in self.project):
            raise ModelTextInArgument(
                f"{command}: {marked[0]} holds model text, which a command line of this command cannot carry")
        words = tuple(argument(value) for _, value in args)
        if command in self.platform:
            stdin = None
            if command not in POSITIONAL:
                flagged = [("--" + path.split(".", 1)[1].replace("_", "-"), word,
                            expands and (path in model or bool(SHELL_ACTIVE.intersection(word))))
                           for (path, _), word in zip(args, words)]
                pairs = [[flag, word] for flag, word, off in flagged if off]
                words = tuple(each for flag, word, off in flagged if not off for each in (flag, word))
                if pairs:
                    words += ("--stdin-args",)
                    stdin = json.dumps(pairs, separators=(",", ":")).encode("utf-8")
            return Invocation(
                (*platform_argv(command, self.platform[command]),
                 *([subcommand] if subcommand else []), *words),
                self.root, stdin)
        if command in LIFECYCLE_ARGV:
            if subcommand is not None:
                raise UnknownCommand(f"{command}: a lifecycle command takes no subcommand")
            return Invocation(tuple(self._slot(command, word, args) for word in LIFECYCLE_ARGV[command]), self.root)
        if command in self.project and subcommand is None:
            entry = self.project[command]
            return Invocation((*entry["argv"], *words), entry["cwd"])
        if command in self.project:
            raise UnknownCommand(f"{command}: a project command takes no subcommand")
        raise UnknownCommand(f"{command}: not a platform or project command")

    @staticmethod
    def _slot(command: str, word: str, args: Sequence[tuple[str, object]]) -> str:
        slot = SLOT_RE.match(word)
        if slot is None:
            return word
        if int(slot[1]) >= len(args):
            raise UnknownCommand(f"{command}: slot {slot[1]} has no argument")
        return argument(args[int(slot[1])][1])

    def wall_seconds(self, command: str) -> float:
        """The wall bound of a command step: its platform row, the lifecycle bound, else the project's."""
        if command in self.platform:
            return PLATFORM_WALL_SECONDS[command]
        if command in LIFECYCLE_ARGV:
            return LIFECYCLE_WALL_SECONDS
        if command in self.project:
            return PROJECT_WALL_SECONDS
        raise UnknownCommand(f"{command}: not a platform or project command")


def grade(stdout: bytes, exit_code: int) -> tuple[str, dict]:
    """The outcome and the result object of a finished command."""
    try:
        document = json.loads(stdout.decode("utf-8"),
                              object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (ValueError, RecursionError):
        document = None
    result = document if isinstance(document, dict) else {}
    verdict = result.get("verdict")
    if isinstance(verdict, str) and verdict:
        return verdict, result
    return ("ok" if exit_code == 0 else "failed"), result


@dataclass(frozen=True)
class Ran:
    outcome: str
    result: dict
    exit_code: int | None
    wall_seconds: float
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False
    ended: tuple[int, ...] = ()


def _terminate(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


class Watchdog:
    """Runs `end` once at a deadline from its own thread, so a stall in the caller cannot outlast it."""

    def __init__(self, seconds: float, end: Callable[[], None]) -> None:
        self.fired = False
        self._end = end
        self._timer = threading.Timer(max(0.0, seconds), self._fire)
        self._timer.daemon = True

    def _fire(self) -> None:
        self.fired = True
        self._end()

    def start(self) -> Watchdog:
        self._timer.start()
        return self

    def stop(self) -> bool:
        """Disarm the deadline, waiting for an ending already begun; whether the deadline passed."""
        self._timer.cancel()
        if self._timer.is_alive():
            self._timer.join()
        return self.fired


_registry = threading.Lock()


@dataclass
class _Claimed:
    """A running command: what `claim_all`'s caller ended of it once `done` is set (`claimed` says it took it)."""
    claimed: bool = False
    ended: tuple[int, ...] = ()
    done: threading.Event = field(default_factory=threading.Event)


_live: dict[int, _Claimed] = {}
_closed = False


def claim_all() -> list[tuple[int, _Claimed]]:
    """Close the registry and take every running command not yet taken; a second call takes none.

    The caller ends each taken pid's tree, sets its `ended`, then sets its `done`."""
    global _closed
    with _registry:
        _closed = True
        taken = [(pid, entry) for pid, entry in _live.items() if not entry.claimed]
        for _, entry in taken:
            entry.claimed = True
    return taken


def _leave(pid: int, entry: _Claimed, own: Sequence[int]) -> None:
    """Drop a finished run from the registry; when `claim_all` took it, wait for its ending and raise SIGTERM's exit."""
    with _registry:
        _live.pop(pid, None)
        claimed = entry.claimed
    if claimed:
        entry.done.wait(engine_stop.END_SECONDS + DRAIN_SECONDS)
        stopped = SystemExit(128 + signal.SIGTERM)
        stopped.ended = tuple(sorted({*own, *entry.ended}))
        raise stopped


def _refused(reason: str, started: float, ended: tuple[int, ...] = ()) -> Ran:
    return Ran("refused", {"reason": reason, "verdict": "refused"}, None, time.monotonic() - started, ended=ended)


@contextlib.contextmanager
def heavy_slot(step: Mapping[str, object], *, key: str, stop: Callable[[], bool], ending: Callable[[], bool],
               on_wait: Callable[[], None], on_waited: Callable[[], None]) -> Iterator[build_slot.Slot | None]:
    """The build slot a heavy step's processes run under (ADR-delivery-042), None for any other step or a host with no bound.

    It waits in the line under `key`, reporting the wait through `on_wait` and `on_waited`, and a `stop` or the engine
    `ending` ends the wait: a stop is `engine_stop.Stopped` at the step, an ending the SIGTERM exit of the engine."""
    if step.get("heavy") is not True:
        yield None
        return
    try:
        with build_slot.take(build_slot.declared(), on_wait=on_wait, on_waited=on_waited, key=key, exit_on_sigterm=True,
                             stop=lambda: stop() or ending()) as slot:
            yield slot
    except build_slot.WaitStopped:
        if ending():
            raise SystemExit(128 + signal.SIGTERM) from None
        raise engine_stop.Stopped from None


def run(table: CommandTable, command: str, subcommand: str | None,
        args: Sequence[tuple[str, object]], *, guard: engine_guard.Hook | engine_guard.Unavailable,
        on_start: Callable[[int], None], timeout: float | None = None,
        stop: Callable[[], bool] | None = None, model: frozenset[str] = frozenset(),
        slot: build_slot.Slot | None = None) -> Ran:
    """Run one command step to its end once the guard allows it; `on_start(pid)` is called once, before waiting.

    Only a `slot` (the heavy step's) reaches the process, as `AGENT_BUILD_SLOT` and its descriptor; an inherited value is stripped."""
    started = time.monotonic()
    try:
        invocation = table.invocation(command, subcommand, args, model)
    except (ModelTextInArgument, DotnetToolUnset) as refusal:
        if stop is not None and stop():
            raise engine_stop.Stopped from None
        return _refused(str(refusal), started)
    if command in LIFECYCLE_ARGV and command in INJECTED:
        if stop is not None and stop():
            raise engine_stop.Stopped
        injection = INJECTED[command]
        outcome, result = grade(injection.stdout, injection.exit_code)
        return Ran(outcome, result, injection.exit_code, time.monotonic() - started, injection.stdout)
    text = command_text(invocation.argv)
    if shlex.split(text) != list(invocation.argv):
        if stop is not None and stop():
            raise engine_stop.Stopped
        return _refused(f"The command text {text} does not split back to its words.", started)
    verdict = engine_guard.judge(guard, text, invocation.cwd, stop)
    if stop is not None and stop():  # a stop is honored before a refusal is returned
        stopped = engine_stop.Stopped()
        if verdict.ended:  # the guard was ended by its timeout: its pids go with the stop
            stopped.ended = verdict.ended
        raise stopped
    if not verdict.allowed:
        return _refused(verdict.reason or "The lifecycle guard refused.", started, verdict.ended)
    started = time.monotonic()  # the wall bound counts from the spawn, not from the guard
    deferred: list[int] = []
    previous = None
    try:  # before the spawn: the group exists from the spawn on
        previous = signal.signal(signal.SIGTERM, lambda signum, frame: deferred.append(signum))
    except ValueError:  # not the main thread: no handler can be installed
        pass
    try:
        entry = _Claimed()
        try:
            with _registry:  # the spawn and the registration are one step against `claim_all`
                if _closed:
                    raise SystemExit(128 + signal.SIGTERM)
                process = subprocess.Popen(
                    shlex.split(text), cwd=invocation.cwd,
                    stdin=subprocess.DEVNULL if invocation.stdin is None else subprocess.PIPE,
                    env={**{k: v for k, v in os.environ.items() if k != build_slot.ENV},
                         SESSION_MARKER: os.environ.get(SESSION_MARKER) or "1",
                         **({} if slot is None else {build_slot.ENV: f"{slot.path}:{slot.descriptor}"})},
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE if timeout is not None else None,
                    start_new_session=True, pass_fds=() if slot is None else (slot.descriptor,))
                _live[process.pid] = entry
        except OSError:
            if deferred:  # no group to end, but the engine was told to stop
                raise SystemExit(128 + deferred[0])
            return Ran("failed", {}, NOT_STARTED, time.monotonic() - started)
        try:
            ran = _wait(process, on_start, started, timeout, deferred, stop, invocation.stdin)
        except BaseException as error:
            _leave(process.pid, entry, getattr(error, "ended", ()))
            raise
        _leave(process.pid, entry, ran.ended)
        return ran
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def _kill(process: subprocess.Popen, ended: list[int]) -> None:
    """End the command's tree (`engine_stop.end_tree`); the pids it signalled go to `ended`."""
    ended.extend(engine_stop.end_tree(process.pid))


def _kill_owned(process: subprocess.Popen, ended: list[int]) -> None:
    """`_kill` on the run's own thread: a SIGTERM that interrupts it still has the tree ended before it propagates.

    The exception leaves the wait with the pids of the end the poller carries on (`end_group` joins that end) in
    `ended`, so the run is recorded and the command is not left to a poller thread the exiting engine would discard."""
    try:
        _kill(process, ended)
    except BaseException as error:
        error.ended = tuple(sorted({*ended, *engine_stop.end_group(process)}))
        raise


def _wait(process: subprocess.Popen, on_start: Callable[[int], None], started: float,
          timeout: float | None, deferred: list[int], stop: Callable[[], bool] | None,
          stdin: bytes | None = None) -> Ran:
    guard = None
    ended: list[int] = []  # filled by the watchdog thread or the timeout path
    try:
        try:  # the deferred signals end here: from now on the group is owned
            signal.signal(signal.SIGTERM, _terminate)
        except ValueError:
            pass
        if deferred:
            raise SystemExit(128 + deferred[0])
        if timeout is not None:
            guard = Watchdog(started + timeout - time.monotonic(), lambda: _kill(process, ended)).start()
        on_start(process.pid)
    except BaseException as error:
        if guard is not None:
            guard.stop()
        error.ended = tuple(sorted({*ended, *engine_stop.end_group(process)}))
        raise
    overran = guard is not None and guard.stop()
    try:
        remaining = None if timeout is None else started + timeout - time.monotonic()
        if overran or (remaining is not None and remaining <= 0):
            raise subprocess.TimeoutExpired(process.args, timeout)
        stdout, stderr = engine_stop.communicate(process, stdin, stop=stop, timeout=remaining)
    except subprocess.TimeoutExpired:
        if not overran:  # the watchdog ended the tree itself when it fired
            _kill_owned(process, ended)
        try:
            stdout, stderr = process.communicate(timeout=DRAIN_SECONDS)
        except subprocess.TimeoutExpired as late:  # a descendant outside the group holds a pipe
            stdout, stderr = late.output or b"", late.stderr or b""
            process.stdout.close(), process.stderr.close(), process.wait()
        return Ran(TIMED_OUT, {}, process.returncode, time.monotonic() - started, stdout, stderr,
                   timed_out=True, ended=tuple(sorted(set(ended))))
    except BaseException as error:  # an interrupt, a SIGTERM or a stop must not leave the group alive
        error.ended = tuple(sorted({*ended, *engine_stop.end_group(process)}))
        raise
    _kill_owned(process, ended)  # a leader that ended by itself leaves its tree
    outcome, result = grade(stdout, process.returncode)
    return Ran(outcome, result, process.returncode, time.monotonic() - started,
               stdout, stderr or b"", ended=tuple(sorted(set(ended))))
