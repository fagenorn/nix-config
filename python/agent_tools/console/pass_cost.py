"""`pass_cost`: what one rebuild pass of the console costs, by stage and by read, over a copy of the store (#2590).

`python -m agent_tools.console.pass_cost [--store PATH] [--registry PATH] [--passes N] [--until ISO]
[--store-only]` copies the
console's event log with SQLite's backup API from a source opened `mode=ro`, and the registry (a JSON file, so its
bytes) into a temporary directory. It builds a `ConsoleService` over the copy that starts no server and no poll
thread (its listening sockets are bound and never served), connects one reader, and makes `--passes` (default 5) full
passes by marking the view stale with the `due` cause, which a pass never skips (its inputs count as changed, so plan,
derive, encode and publish all run), then `--passes` passes over unchanged inputs by marking it stale with the `clock`
cause, which the signature compare skips. The copy lives in the temporary
directory and is deleted when the command exits; nothing is written to the source store or the registry, and nothing
is kept between runs.

Output is markdown, in five parts:

- `## Stages`: one row per stage, `stage | median s | median pass s`. The rows are the pass's own steps
  (`_plan (rest)`, `_next_numbers`, `pickle`, `digest`, `unpickle`, `derive_view [owner]`, `derive_view [guests]`,
  `encode_view`, `publish`), each function a step names (`view_inputs: <name>` for the members `_view_inputs`
  gathers, `guest members: <name>`, `plan: <name>`, `derive [owner]: <name>` and `derive [guests]: <name>` for the
  sections `derive_view` builds, `pass: <name>`), and `pass (rest)`, the time of none of them. A row's seconds are its
  own, never those of a function it calls that has a row, so `median pass s` is the pass that took the median total
  and its rows sum to `pass total`. `median s` is the median of that row over all passes.
- `## Unchanged pass`: the same table for a pass over inputs the last pass drew, which is the signature compare
  (`pass: _input_signature`, `pass: service._same_signature`) and `pass (rest)`; it is the cost of a pass that draws nothing.
- `## Reads`: each file read (`open`, `stat`, `listdir`, `scandir`), child process (`run`, its `communicate`) and
  store read (`store`) made inside a pass, by the nearest caller in `agent_tools`, with its count and seconds in the
  median pass. These seconds are inside the stage rows, not beside them.
- `## Poll`: one row, `_quota_wait | median s | median pass s | percent`. After the passes, `_quota_wait` is timed once over
  every open sprint of the scratch service, `--passes` times, under the ingest lock as a poll takes it; `median s` is the
  median of those runs, `median pass s` the median full pass (the `pass total` row's `median s`), and `percent` the first
  as a share of the second (issue 2568: a fix of the per-publish session copy is due only past 5 percent). The session copy
  per publish is the `view_inputs: _accounted` row of `## Stages`, one call per stored session.
- `## Store facts`: `events` replayed, `sessions` stored, `sprints`, and `key bytes`, the size of the pickled input key.

`--store-only` leaves the live host's session directories, profile directories, engine runs and ping log out, so the
run reads the store and the registry alone. Without it the scratch service reads them as the console does, and the
difference between the two runs is what the host itself adds to a pass.

`--until <ISO>` replays only the events at or before that time: the later rows are deleted from the copy (its
append-only triggers dropped there) and the service's clock and its log's clock stand at that time. It implies
`--store-only`, since the host's directories hold the present, not that time.

A stage is timed by wrapping the functions the pass names (the callees of `_run_pass`, the body of `_rebuild_pass`, `_plan`, `_view_inputs`,
`_next_numbers`, `_derive`, `_publish_derived` and `derive_view`, read from their code) for the length of the run and
restoring them after. A function nested inside another has no row of its own and counts to the function that holds it.
"""

from __future__ import annotations

import argparse
import builtins
import contextlib
import io
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import agent_tools
from agent_tools.console import event_log, guest, service, view
from agent_tools.delivery import engine_ledger

DEFAULT_PASSES = 5
PACKAGE = os.path.dirname(agent_tools.__file__)
OWN_FILE = __file__
REST = "pass (rest)"
TOTAL = "pass total"
# The rows a pass always has, in the order of its work; the others follow in the order they were first seen.
NAMED = ("_plan (rest)", "_next_numbers", "pickle", "digest", "unpickle", "derive_view [owner]", "derive_view [guests]",
         "encode_view", "publish")
# The functions of `guest` that build a colleague's inputs inside `_plan`.
GUEST_MEMBERS = frozenset({"tracker_sprint", "scoped", "pool_view", "own_tokens", "sprint_labels", "profile_labels",
                           "retired_labels", "own_signin"})
# The methods whose own body is a stage's row, and the name of each.
SERVICE_STAGES = {"_plan": "_plan (rest)", "_view_inputs": "_view_inputs (rest)", "_next_numbers": "_next_numbers",
                  "_derive": "_derive (rest)", "_publish_derived": "publish", "_keep_numbers": "_keep_numbers",
                  "_run_pass": "_run_pass (rest)"}
# `(owner, root)`: the callees of each root are wrapped, labelled by the group of the first root that names them.
SERVICE_ROOTS = (("_view_inputs", "view_inputs"), ("_next_numbers", "next_numbers"), ("_plan", "plan"),
                 ("_derive", "derive step"), ("_publish_derived", "publish"), ("_keep_numbers", "keep numbers"),
                 ("_run_pass", "pass"))


class Meter:
    """The exclusive time of each labelled function over one pass, and the reads made in it; one thread."""

    def __init__(self) -> None:
        self.thread = threading.get_ident()
        self.active = False
        self.reading = False
        self.scope: str | None = None
        self.derives = 0
        self.stack: list[list] = []
        self.seconds: dict[str, float] = {}
        self.reads: dict[tuple[str, str], list] = {}
        self.key_bytes = 0

    def begin(self) -> None:
        self.seconds, self.reads, self.stack, self.derives, self.scope = {}, {}, [], 0, None
        self.enter(REST)
        self.active = True

    def end(self) -> None:
        self.active = False
        self.leave()

    def timing(self) -> bool:
        return self.active and threading.get_ident() == self.thread

    def enter(self, label: str) -> None:
        now = time.perf_counter()
        if self.stack:
            top = self.stack[-1]
            self.seconds[top[0]] = self.seconds.get(top[0], 0.0) + now - top[1]
        self.stack.append([label, now])

    def leave(self) -> None:
        now = time.perf_counter()
        label, since = self.stack.pop()
        self.seconds[label] = self.seconds.get(label, 0.0) + now - since
        if self.stack:
            self.stack[-1][1] = now

    def read(self, kind: str, seconds: float, frame: types.FrameType | None) -> None:
        entry = self.reads.setdefault((caller_of(frame), kind), [0, 0.0])
        entry[0] += 1
        entry[1] += seconds


def caller_of(frame: types.FrameType | None) -> str:
    """`<module>.<function>` of the nearest frame in `agent_tools` outside this module, else `(outside agent_tools)`."""
    while frame is not None:
        path = frame.f_code.co_filename
        if path.startswith(PACKAGE) and path != OWN_FILE:
            module = os.path.splitext(os.path.basename(path))[0]
            return f"{module}.{frame.f_code.co_qualname}"
        frame = frame.f_back
    return "(outside agent_tools)"


class Patches:
    """Attribute replacements for the length of a run, undone in reverse order."""

    def __init__(self) -> None:
        self._undo: list[tuple[object, str, object]] = []

    def set(self, owner: object, name: str, value: object) -> None:
        self._undo.append((owner, name, owner.__dict__[name] if isinstance(owner, type) else getattr(owner, name)))
        setattr(owner, name, value)

    def restore(self) -> None:
        while self._undo:
            owner, name, value = self._undo.pop()
            setattr(owner, name, value)


def timed(meter: Meter, label: Callable[[], str], function: Callable) -> Callable:
    def wrapper(*args, **kwargs):
        if not meter.timing():
            return function(*args, **kwargs)
        meter.enter(label())
        try:
            return function(*args, **kwargs)
        finally:
            meter.leave()
    wrapper.__wrapped__ = function
    wrapper.__name__ = getattr(function, "__name__", "wrapper")
    return wrapper


def read_of(meter: Meter, kind: str, function: Callable) -> Callable:
    def wrapper(*args, **kwargs):
        if not meter.timing() or meter.reading:
            return function(*args, **kwargs)
        meter.reading = True
        started = time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            seconds = time.perf_counter() - started
            meter.read(kind, seconds, sys._getframe(1))
            meter.reading = False
    wrapper.__wrapped__ = function
    return wrapper


def callees(function: Callable, module: types.ModuleType, cls: type | None = None) -> Iterator[tuple[object, str]]:
    """`(owner, name)` for each function of this package that `function`'s code names.

    That is a method of `cls`, a function of `module`, or a function of a package module that `module` imports."""
    names = set(function.__code__.co_names)
    for name in sorted(names):
        if cls is not None and isinstance(cls.__dict__.get(name), types.FunctionType):
            yield cls, name
        value = vars(module).get(name)
        if isinstance(value, types.FunctionType) and value.__module__.startswith("agent_tools."):
            yield module, name
        elif isinstance(value, types.ModuleType) and value.__name__.startswith("agent_tools."):
            for attribute in sorted(names):
                member = vars(value).get(attribute)
                if isinstance(member, types.FunctionType) and member.__module__ == value.__name__:
                    yield value, attribute


def short(function: Callable, name: str) -> str:
    module = function.__module__.rsplit(".", 1)[-1]
    return f"{module}.{name}"


def install_stages(meter: Meter, patches: Patches) -> None:
    """Wrap the functions a pass runs so each is timed apart from the ones it calls."""
    cls = service.ConsoleService
    groups: dict[tuple[int, str], str] = {}
    targets: dict[tuple[int, str], tuple[object, str]] = {}
    roots = [(cls.__dict__[name], service, cls, group) for name, group in SERVICE_ROOTS]
    roots.append((view.derive_view, view, None, "derive"))
    for root, module, owner, group in roots:
        for target, name in callees(root, module, owner):
            key = (id(target), name)
            targets.setdefault(key, (target, name))
            groups.setdefault(key, group)
    for name in SERVICE_STAGES:
        targets.setdefault((id(cls), name), (cls, name))
    targets.setdefault((id(service), "derive_view"), (service, "derive_view"))
    targets.setdefault((id(service), "encode_view"), (service, "encode_view"))
    for key, (target, name) in targets.items():
        if name == "_input_key":
            continue  # timed with the key's size in `install_libraries`
        function = target.__dict__[name] if isinstance(target, type) else getattr(target, name)
        if target is cls and name in SERVICE_STAGES:
            label = SERVICE_STAGES[name]
        elif target is service and name == "encode_view":
            label = "encode_view"
        elif target is service and name == "derive_view":
            patches.set(service, name, derive_wrapper(meter, function))
            continue
        elif target is guest and name in GUEST_MEMBERS and groups.get(key) == "plan":
            label = f"guest members: {name}"
        else:
            base = name if isinstance(target, type) else short(function, name)
            label = f"{groups.get(key, 'pass')}: {base}"
        patches.set(target, name, timed(meter, scoped(meter, label, groups.get(key) == "derive"), function))


def scoped(meter: Meter, label: str, in_derive: bool) -> Callable[[], str]:
    """The row of a function of `derive_view`'s sections names the view being derived, owner or guests."""
    if not in_derive:
        return lambda: label
    group, _, rest = label.partition(": ")
    return lambda: f"{group} [{meter.scope}]: {rest}" if meter.scope else label


def derive_wrapper(meter: Meter, function: Callable) -> Callable:
    """`derive_view` as the pass calls it: the first call of a pass is the owner's view, the others the guests'."""
    def wrapper(*args, **kwargs):
        if not meter.timing():
            return function(*args, **kwargs)
        meter.derives += 1
        meter.scope = "owner" if meter.derives == 1 else "guests"
        meter.enter(f"derive_view [{meter.scope}]")
        try:
            return function(*args, **kwargs)
        finally:
            meter.leave()
            meter.scope = None
    wrapper.__wrapped__ = function
    return wrapper


def install_libraries(meter: Meter, patches: Patches) -> None:
    """The pickle, digest and unpickle of the pass, and the reads: files, processes and the store."""
    real_pickle, real_hashlib = service.pickle, service.hashlib

    class Pickle:
        def __getattr__(self, name):
            return getattr(real_pickle, name)

        @staticmethod
        def loads(*args, **kwargs):
            if not meter.timing():
                return real_pickle.loads(*args, **kwargs)
            meter.enter("unpickle")
            try:
                return real_pickle.loads(*args, **kwargs)
            finally:
                meter.leave()

    class Hashlib:
        def __getattr__(self, name):
            return getattr(real_hashlib, name)

        @staticmethod
        def sha256(*args, **kwargs):
            if not meter.timing():
                return real_hashlib.sha256(*args, **kwargs)
            meter.enter("digest")
            try:
                return real_hashlib.sha256(*args, **kwargs)
            finally:
                meter.leave()

    patches.set(service, "pickle", Pickle())
    patches.set(service, "hashlib", Hashlib())
    key = service._input_key

    def kept(arguments):
        made = key(arguments)
        if meter.timing():
            meter.key_bytes = len(made)
        return made
    patches.set(service, "_input_key", timed(meter, lambda: "pickle", kept))
    for module, names in ((builtins, ("open",)), (io, ("open",)),
                          (os, ("stat", "lstat", "listdir", "scandir", "readlink"))):
        for name in names:
            kind = {"open": "open", "stat": "stat", "lstat": "stat", "listdir": "listdir", "scandir": "scandir",
                    "readlink": "stat"}[name]
            patches.set(module, name, read_of(meter, kind, getattr(module, name)))
    patches.set(subprocess.Popen, "communicate",
                read_of(meter, "run", subprocess.Popen.__dict__["communicate"]))  # one count per child that is waited for
    patches.set(event_log.EventLog, "events", read_of(meter, "store", event_log.EventLog.__dict__["events"]))


def copy_store(source: Path, target: Path) -> None:
    """The source store into `target` by SQLite's backup API, the source opened read-only."""
    origin = sqlite3.connect(f"file:{quote(str(source))}?mode=ro", uri=True)
    try:
        copy = sqlite3.connect(target)
        try:
            origin.backup(copy)
        finally:
            copy.close()
    finally:
        origin.close()


def trim_events(store: Path, until: str) -> None:
    """Delete the events after `until` from the copy; its append-only triggers go first, in the copy alone."""
    connection = sqlite3.connect(store, isolation_level=None)
    try:
        for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
            connection.execute(f'DROP TRIGGER "{name}"')
        connection.execute("DELETE FROM events WHERE at > ?", (until,))
    finally:
        connection.close()


def count_events(store: Path) -> int:
    connection = sqlite3.connect(store)
    try:
        return connection.execute("SELECT count(*) FROM events").fetchone()[0]
    finally:
        connection.close()


def shares(store: Path) -> bool:
    """Whether the copy's events share the console with colleagues, so a guest socket and the guests' views are built."""
    log = event_log.EventLog(store)
    try:
        return guest.access_list(log.events()).shared
    finally:
        log.close()


def instant(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


@dataclass
class Measure:
    passes: list[tuple[float, dict[str, float], dict[tuple[str, str], tuple[int, float]]]] = field(default_factory=list)
    events: int = 0
    sprints: int = 0
    sessions: int = 0
    key_bytes: int = 0
    quota_waits: list[float] = field(default_factory=list)  # seconds of `_quota_wait` over every open sprint, one per run
    order: list[str] = field(default_factory=list)
    unchanged: list[tuple[float, dict[str, float], dict[tuple[str, str], tuple[int, float]]]] = field(default_factory=list)


def measure(store: Path, registry: Path, passes: int, until: datetime | None = None,
            store_only: bool = False) -> Measure:
    """Copy the store and registry, run `passes` full passes over the copy and return what each cost."""
    with tempfile.TemporaryDirectory(prefix="console-pass-cost-") as directory:
        scratch = Path(directory)
        copied, kept = scratch / "events.sqlite3", scratch / "registry.json"
        copy_store(store, copied)
        if registry.is_file():
            shutil.copyfile(registry, kept)
        until_text = None if until is None else until.astimezone(timezone.utc).isoformat(timespec="microseconds")
        if until_text is not None:
            trim_events(copied, until_text)
        result = Measure(events=count_events(copied))
        seams: dict = {}
        if store_only or until is not None:
            seams = dict(session_dirs=lambda: [], profile_dirs=lambda: [], ping_log=lambda: None)
        else:
            seams = dict(engine_runs_root=engine_ledger.runs_root())
        if until is not None:
            seams.update(clock=lambda: until.timestamp(), log_clock=lambda: until_text)
        meter, patches = Meter(), Patches()
        with contextlib.ExitStack() as cleanup:
            if shares(copied):  # a socket path is short: its folder is made under /tmp, and deleted with the copy
                folder = Path(tempfile.mkdtemp(prefix="pc-", dir="/tmp" if os.path.isdir("/tmp") else None))
                cleanup.callback(shutil.rmtree, folder, True)
                seams["guest_socket"] = folder / "guest" / "guest.sock"
            console = service.ConsoleService(
                copied, kept, port=0, rebuild_dispatch=lambda job: job(), rebuild_interval=0,
                dispatch=lambda job: job(), **seams)
            cleanup.callback(console.close)
            cleanup.callback(patches.restore)
            if console._guest_server is not None and console._tailnet_name is None:
                console._tailnet_name = "pass-cost"  # no tailnet is read here: name one so the guests' views are built
            console.open_reader()
            install_stages(meter, patches)
            install_libraries(meter, patches)
            for cause, into in (("due", result.passes), ("clock", result.unchanged)):  # forced, then skipped by the signature
                for _ in range(passes):
                    meter.begin()
                    started = time.perf_counter()
                    try:
                        console._publish(cause=cause)
                    finally:
                        total = time.perf_counter() - started
                        meter.end()
                    reads = {key: (count, seconds) for key, (count, seconds) in meter.reads.items()}
                    if cause == "clock" and meter.derives:  # a table headed "Unchanged pass" must never hold a full pass
                        raise RuntimeError("a pass over unchanged inputs derived the view: the signature compare did not skip it")
                    if cause == "clock" and "_plan (rest)" in meter.seconds:  # nor the cost of the key compare the signature compare falls back to
                        raise RuntimeError("a pass over unchanged inputs planned the view: the signature compare did not skip it")
                    into.append((total, dict(meter.seconds), reads))
            for _ in range(passes):  # `_quota_wait` as a poll makes it: every open sprint, under the ingest lock
                with console._ingest:
                    started = time.perf_counter()
                    for sprint in list(console._sprints.values()):
                        console._quota_wait(sprint)
                    result.quota_waits.append(time.perf_counter() - started)
            result.sprints, result.sessions, result.key_bytes = len(console._sprints), len(console._sessions), meter.key_bytes
    return result


def median_pass(result: Measure):
    ordered = sorted(result.passes, key=lambda entry: entry[0])
    return ordered[(len(ordered) - 1) // 2]


def stage_table(heading: str, passes: list, named: tuple[str, ...]) -> list[str]:
    """The markdown table of `passes`' stages: the `named` rows, then the others in the order first seen, then the rest."""
    total, seconds, _ = sorted(passes, key=lambda entry: entry[0])[(len(passes) - 1) // 2]
    labels = list(named)
    for _, found, _ in passes:
        labels += [label for label in found if label not in labels and label != REST]
    lines = [f"## {heading}", "", "| stage | median s | median pass s |", "|---|---|---|"]
    for label in (*labels, REST):
        median = statistics.median(found.get(label, 0.0) for _, found, _ in passes)
        lines.append(f"| {label} | {median:.6f} | {seconds.get(label, 0.0):.6f} |")
    lines.append(f"| {TOTAL} | {statistics.median(entry[0] for entry in passes):.6f} | {total:.6f} |")
    return lines


def render(result: Measure) -> str:
    _, _, reads = median_pass(result)
    lines = stage_table("Stages", result.passes, NAMED)
    lines += ["", *stage_table("Unchanged pass", result.unchanged, ())]
    full = statistics.median(entry[0] for entry in result.passes)
    waited = statistics.median(result.quota_waits)
    lines += ["", "## Poll", "", "| poll | median s | median pass s | percent |", "|---|---|---|---|",
              f"| _quota_wait | {waited:.6f} | {full:.6f} | {100 * waited / full:.2f} |"]
    lines += ["", "## Reads", "", "| caller | read | count | seconds |", "|---|---|---|---|"]
    for (caller, kind), (count, taken) in sorted(reads.items(), key=lambda item: -item[1][1]):
        lines.append(f"| {caller} | {kind} | {count} | {taken:.6f} |")
    lines += ["", "## Store facts", "", f"- events: {result.events}", f"- sessions: {result.sessions}", f"- sprints: {result.sprints}",
              f"- key bytes: {result.key_bytes}", f"- passes: {len(result.passes)}",
              f"- unchanged passes: {len(result.unchanged)}"]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pass_cost", description=__doc__.splitlines()[0])
    parser.add_argument("--store", type=Path, default=None, help="the console event log (default: the console's)")
    parser.add_argument("--registry", type=Path, default=None, help="the project registry (default: the console's)")
    parser.add_argument("--passes", type=int, default=DEFAULT_PASSES, help="full passes to make (default: %(default)s)")
    parser.add_argument("--until", default=None, metavar="ISO",
                        help="replay only the events at or before this time (implies --store-only)")
    parser.add_argument("--store-only", action="store_true",
                        help="leave out the host's session and profile directories, engine runs and ping log")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.passes < 1:
        parser.error("--passes must be at least 1")
    until = None
    if args.until is not None:
        try:
            until = instant(args.until)
        except ValueError:
            parser.error(f"--until is not an ISO time: {args.until}")
    store = service.default_store() if args.store is None else args.store
    registry = service.default_registry() if args.registry is None else args.registry
    try:
        result = measure(Path(store), Path(registry), args.passes, until, args.store_only)
    except (sqlite3.Error, OSError) as error:
        print(f"pass_cost: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
