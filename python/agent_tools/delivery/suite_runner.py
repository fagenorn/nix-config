"""Run the agent workflow suite's members, each in its own process, at most --jobs at a time (issue 436).

`just agent-workflow-tests` hands its member entries to this module, paths, patterns and `!` exceptions that
`agent_tools.delivery.suite_patterns` expands against the working directory
(`python -m agent_tools.delivery.suite_runner`; it has no command-table row). Each member runs from
the working directory with the recipe's environment plus two git configuration entries and
the run's bytecode cache: a `.py` member as `python -m unittest -v <path>`, a `.sh` member
as `bash <path>`.

Cases (issue 2131). A `.py` member may be followed by `::Class` or `::Class.method`, split at
the last dot: the one class, or the one test, of that file. It is validated like a file (it
must exist and lie inside the working directory) and is its own scheduled unit, labelled with
the argument as given and run as `agent_tools.delivery.suite_part <file> --only Class` or
`--test Class.method`. A case never splits and gets no `SUITE_RUNNER_PART*` variables, so a
step-coverage module treats it as a partial run. Like a file it has a begin/end block, a
timing row, a summary count and a report row. A case of a `.sh` file, a duplicate case and a
case whose file is also named are usage errors. A misnamed case runs no test and fails with
exit 5, or with the loader's error.

Changed cases (issue 2131). `--changed-since REF` calls `touched_cases.cases(<working directory>, REF)`
and prints `suite-runner: case <target>` for each case and `suite-runner: whole <file>: <reason>` for each
file that is given whole. Those targets run ahead of any named members, without duplicates: a
file, whole or named, absorbs the cases of that file, and `members` may then be empty. When nothing
is selected and no member is named it prints `suite-runner: no test case changed since REF` and
exits 0. A git failure (an unknown REF) is a usage error.

Member variable (issue 2355). `SUITE_RUNNER_MEMBER_ENV`, `GLOB=NAME=CMD`, gives NAME to the members whose
file path matches GLOB and to no other, once the members are final (`agent_tools.delivery.suite_member_env`):
a member that cannot get it is skipped with a `suite-runner: skipped` line on stderr, and a run with no member
left prints `suite-runner: nothing left to run` and exits 0. Members do not inherit the variable.

Git entries (issue 496). `maintenance.auto=false` and `gc.auto=0` are appended to
`GIT_CONFIG_PARAMETERS` in the form `git -c` exports (`member_environment`), so a commit or
a fetch in a test's repository starts no detached `git maintenance run --auto`, which would
create `.git/objects/maintenance.lock` while the test reads that repository. Every git
command that inherits a member's environment, at any depth, reads them as if given
`git -c maintenance.auto=false -c gc.auto=0`: they win over an inherited entry, a test's own
`GIT_CONFIG_COUNT` entry and any config file for the same key, a test's other count entries
still apply, and a `git -c` option a command adds comes after them and wins. The entries do
not reach a process started with an environment built from scratch or with its own
`GIT_CONFIG_PARAMETERS`, nor the receive-pack of a push to a local repository, so that
receiving repository still runs automatic maintenance.

Build slots (issue 2492). A test must never take one of the host's real build slots
(`/tmp/agent-build-slots`, shared by every run of every account): a test that holds one starves the
deliveries that need it (ADR-delivery-006: a test gets its own temporary location). Every call of the
runner (the whole suite, `test-touched`, `test-files`, `test-proof` and each CI shard) creates a
`build-slots-*` directory in its scratch directory (the inherited temporary directory where it has none)
and gives it to every member, serial or parallel, whole, case or part, as `BUILD_SLOT_DIR`, replacing
an inherited value, and drops an inherited `AGENT_BUILD_SLOT` from the members' environment
(`member_environment`). A member variable (`member_env`, `SUITE_RUNNER_MEMBER_ENV`) naming either is dropped
too, so the isolation always wins. The directory is removed when the run ends; nothing lasts between runs. A
member that needs another directory sets `BUILD_SLOT_DIR` itself in its own process, and a runner nested in a
member makes its own.

Scratch directory (issue 1283). Members write their temporary files where `TMPDIR` points.
Unless `SUITE_RUNNER_SCRATCH` says otherwise the runner creates one `suite-runner-tmp-*`
directory per run under `/dev/shm` when that is a directory with 2 GiB free where a script
runs (`usable_memory_root`: a `noexec` mount would make tests skip their fake commands), sets every member's
`TMPDIR` to it and removes it when the run ends, so a test's files, forced flushes included,
stay in memory. `SUITE_RUNNER_SCRATCH=disk` keeps the inherited `TMPDIR`; any other value is the
directory the run's scratch directory is created in. A host without `/dev/shm` runs as before.
Own directory per parallel member. With more than one job, each member also gets
its own empty `TMPDIR`, a `member<N>-*` directory inside the run's scratch directory, removed
when the member ends, pass or fail, so a test that lists its temporary directory never sees
another member's files. A directory that cannot be removed is named in the member's output
and fails the member. Where no scratch root applies (a host without `/dev/shm`, or
`SUITE_RUNNER_SCRATCH=disk`) the run's `suite-runner-tmp-*` directory is created in the
inherited temporary directory for that purpose and removed when the run ends. A serial run
(`--jobs 1`) is unchanged: one member at a time shares the run's directory or the inherited one.
A run killed before its cleanup leaves its directory. The next start renames this user's
day-old `suite-runner-tmp-*` directories there to `suite-runner-swept-*`, makes each directory it
empties writable, and stops all of that work after `SCRATCH_SWEEP_SECONDS`, leaving the rest to
the next start (`sweep_stale_scratch`).

Bytecode cache (issue 499). It is one directory per run. Before the first member starts the
runner creates a `suite-runner-pycache-*` directory in the default temporary directory, sets
`PYTHONPYCACHEPREFIX` to it, replacing an inherited value, and drops an inherited
`PYTHONDONTWRITEBYTECODE` (`member_environment`). Every Python process that inherits a
member's environment, at any depth, writes the bytecode of the source modules it imports
there, under each source's absolute path, and reads what an earlier process of the same run
wrote instead of compiling again. Parallel writers need no coordination: CPython writes each
file under a temporary name and renames it into place, and skips a write it cannot make. The
prefix redirects every bytecode lookup, the standard library's included, so a run compiles
the standard-library source modules its processes import instead of reading the
interpreter's own bytecode, and its later processes read that result. The cache does not reach
a process started with an environment built from scratch, nor one run with `-I` or `-E`.
CPython takes a cached file as current while its source's modification time, in whole
seconds, and its size match, so a test that rewrites an importable source in place to the
same size within one second, then imports it in a new process, gives that process its own
`PYTHONPYCACHEPREFIX` directory. Outside the runner, as in a direct `python -m unittest`
run, a test's Python children write bytecode beside their sources where those are writable.
A script run as a main file is compiled on every start. The runner removes
the directory when the run ends, after the report, after an interrupted run has waited for
its members, or on an error, and a failure to remove it is raised, never ignored. A
descendant still running after the run ends may recreate part of the removed directory.

Engine-stop token. `member_environment` drops an inherited `engine_stop.OWNER_ENV` from the
copy every member gets, as `engine_batch` drops it for each engine it starts. A member that
imports `engine_stop` mints a token of its own, so one member's `end_tree` orphan sweep (which
takes the init-parented, own-session processes carrying its token) never takes a process
another member started, such as a detached daemon a fake launcher leaves behind. The runner's
own import of `engine_stop` sets a token in its `os.environ`; only `member_environment` copies
reach members, so it stays the only environment a member is given.

Jobs and order (issue 604). At most `--jobs N` members run at once. The default is
`SUITE_RUNNER_JOBS` when that variable is set and non-empty, else the `suite_jobs` member of
the host declaration (`~/.agents/share/host-declaration.json`, read through
`agent_tools.delivery.host_admission`), else `min(8, CPUs - 2)` with a
floor of 1 (also when the CPU count is unknown); an explicit `--jobs` wins over all of them,
and a bad `SUITE_RUNNER_JOBS` is a usage error (exit 2); the hosted CI job sets it to 4, the
vCPUs of the hosted CI job's shards. The declaration is read only when neither `--jobs` nor the
variable gives the count, and a missing declaration declares nothing. In parallel mode members start
longest-first (LPT): the order comes from `python/agent_tools/delivery/suite_timings.json`, a
committed map of member path to wall seconds taken from a full run's timing table, with
members it does not name starting first in list order, ties in list order, and a missing or
malformed file meaning list order. Serial mode keeps list order, and the report stays in
list order for ties. The file is written by each delivery's checks run (`agent_tools.verification.suite_record`
merges the run's per-test report into it, one sorted row per line, in the delivery's own commit), so adding a
test file adds no line by hand. A member the file does not name is unrecorded: it starts first
and weighs `default_estimate` in a shard until a checks run records it. A stale file only costs wall
time. `SUITE_RUNNER_TIMINGS` (issue 2549) names a timings file, resolved against the working directory, that
replaces the committed one for the run: CI's `suite-schedule` job writes one schedule file per run (the committed
rows overlaid with the newest main refresh, `suite_refresh`) so every shard computes the same partition. A file
that is unreadable or is not a JSON object of finite numbers is a usage error (exit 2), and members do not inherit
the variable.

Alone. `python/agent_tools/delivery/suite_alone.json` is a committed, strict JSON list of member
paths (`load_alone`; a file that is missing or is not such a list is a usage error), edited by hand and
read on every run, like the timings, so every invocation honours it: the whole suite,
`test-touched`, `test-files`, `test-proof` and each CI shard. In parallel mode the units of a listed
member (every part of a split member, every case `<file>::...` of a listed file, matched by resolved
file path, so `./tests/x.py` is `tests/x.py`) are held out of
the pool; once every other unit has ended they
run one at a time, in schedule order, with no other unit running. Their blocks, rows, report and
results are those of any member. `--jobs 1` is unchanged, a sharded run applies the rule within its
shard, and an entry that is not among the run's members is ignored, so a partial selection is
unaffected. The list is for a file whose process waits a product time bound fixes under load, never
for state shared with another test process (ADR-delivery-006 gives that test its own temporary
location). `run_suite` also takes the list as `alone`, for tests.

Shards. When `SUITE_RUNNER_SHARD` is set and non-empty it reads `<index>/<count>` with
`1 <= index <= count`, both decimal numbers without a sign or a leading zero, and the runner
runs only that shard of the members, so independent jobs each run one part of the suite. The
partition is a pure function of the member list and the committed timings, so every job
computes the same one: members are taken longest first by their recorded seconds, ties in
list order, a member the file does not name weighing the mean of the recorded members' times
(0.0 when none is recorded), each going to the shard with the smallest total weight, then the
fewest members, then the lowest index; a shard keeps list order. Every member is in exactly
one shard. By class (issue 2549): `python/agent_tools/delivery/suite_by_class.json` is a committed, strict JSON
list of member paths (`load_by_class`; a file that is missing or is not such a list is a usage error), edited by hand
and read on every sharded run, like the run-alone list, so a change takes effect on the next run. In a sharded run,
before the partition, each listed member that is among the run's members is replaced, in place, by one
`<file>::<Class>` case per class `test_classes` lists (`split_by_class`), so the classes of a slow file spread over
the shards and each runs through `suite_part --only`, with no part variables. A listing that fails or is empty, or that names a nested
class (a dotted name with no `:`, which a case cannot select on its own), is a usage error (exit 2): every shard lists
alone, so one that ran the file whole would partition differently from its siblings. The member runs whole when the listing lists fewer than two classes, or names a class imported from another module (`<module>:Class`). A case
weighs its own recorded row, else its file's row times the case's share of the file's tests, else the default
estimate. An unsharded run is unchanged, and an entry must never be a module that joins its parts through
`SUITE_RUNNER_PART_DIR` (the engine step-coverage modules), because a case gets no part directory and the shards
share none. Any other text, and a shard with no member, is a usage error (exit 2) raised
before anything starts. The report of a sharded run ends with the keys `shard` and
`shard_count`; an unsharded run's report is unchanged. Members do not inherit the variable.

Output. In parallel mode each member's stdout and stderr are captured together and printed
as one block when it exits, from `suite-runner: begin <member>` to
`suite-runner: end <member> passed|failed exit=<code> <seconds>s`; a part's lines carry its
label. A `suite-runner: start <member>` line marks each launch, so a run cut off by a time limit names
the members still running. `--jobs 1` is serial mode: members run one at a time with stdin,
stdout and stderr passed straight through, for a hang or a `breakpoint()`.

Splitting. In parallel mode a `.py` member whose recorded time is above `SPLIT_SECONDS`
(150 s) runs as parts when the unittest loader finds two or more classes with tests in it
(`agent_tools.delivery.suite_part --list`), each part its own process and scheduled unit
(`plan_units`). The part count is the smaller of that class count and the recorded time
divided by the bound, rounded up; classes go to parts by their test count, largest first,
each to the part with the fewest tests so far. Part 1 runs every test of the module whose
class no other part names, so a test the listing missed still runs once; the other parts run
only their named classes. A part's lines name it `<member>::<Class>[,<Class>...]` (a class
imported from another module is `<module>:<Class>`), and a
failed part's `failed part` line names the classes of its failing tests. Its process gets
`SUITE_RUNNER_PART` (`<n>/<parts>`), `SUITE_RUNNER_PART_DIR`, a directory the member's parts
share for the run, and `SUITE_RUNNER_PART_MEMBER`, the member's absolute path. A member with
no recorded time, fewer than two such classes, a listing that fails or names a class twice, a
suite that is a `TestSuite` subclass, a `.sh` suffix or a serial run runs whole. The parts
join into one result per member: the sum of their wall and CPU seconds, passed only when
every part passed, the first failing part's exit otherwise;
the timing table, the summary and the report count members, never parts, so the committed
timings keep one figure per member. Parts of one member always run in one runner process. A file listed in `suite_by_class.json` is split across shards instead, as its cases (see Shards).

Verdict. A member passes only on exit 0. Unittest's exit 5 for a module that ran no tests, a
death by signal (`exit=signal-<n>`) and a failure to launch (`exit=launch-error`) all fail
it, and every member still runs after a failure.

Timing table. Every completed run ends with one
`suite-runner: <wall>s wall <cpu>s cpu passed|failed <member>` row per member, slowest first
with ties in list order, then one `suite-runner: failed <member>` line per failure, each followed by one
`suite-runner: failed part <label>` line per failed part of a split member, then one
`suite-runner: skipped <n> <reason>` line per reason a `.py` member skipped tests for, the most skipped first
(issue 2586; below), and
`suite-runner: summary members=<n> passed=<p> failed=<f> jobs=<N> wall=<seconds>s cpu=<seconds>s`.
A row's CPU figure is the member's child CPU time: the user plus system seconds in the
resource usage that `os.wait4` returns when the runner reaps the member. That covers the
member's own process and every descendant that it, or a descendant in between, waited for,
such as the `git` and `python -m agent_tools.…` processes a test runs. A descendant still
running when the member exits, or never waited for, is not counted, and a member that failed
to launch shows `0.0`. The summary's `cpu=` adds up the members' unrounded figures and never
the runner's own CPU, so rounding can make it differ from the sum of the printed rows. A
member whose CPU is close to its wall time, or above it when its descendants ran at once, was
computing. One far below it was waiting, for I/O, a sleep or a CPU it could not get. Set
`cpu=` against `wall=` times the CPUs the run could use, the smaller of `--jobs` and the
host's CPUs. Near it, every slot was computing and the CPUs were saturated; well below it,
the members were waiting on something else. A module whose CPU grows from a `--jobs 1` run to
a parallel one ran on slower, shared CPUs.
A split member's row sums the wall and CPU seconds of its parts.

Skips (issue 2586). For each `.py` member, whole, part or case, the runner reads the member's `python -m unittest -v`
output (a serial `--jobs 1` run copies the member's stderr through and reads it too). Each `... skipped '<repr>'` line
counts for its reason, read with `ast.literal_eval`; an empty reason, and any shortfall of those lines against the
`skipped=N` of unittest's summary (a reason whose line a test's own output split), counts as `<no reason printed>`.
The report's `skips` key holds `[{reason, count, members}]`, the most skipped reason first, a tie by reason, and
`suite_timing.join_reports` sums it over the shards.

Allowed skips (issue 2586, ADR-delivery-045). Every invocation reads the committed `allowed_skips.json` (`allowed_skips`
holds the list's format and the judge) for the place in `SUITE_RUNNER_SKIP_PLACE`, `online` or `local` (local when it is
unset or empty; any other value is a usage error), and after the report prints one `suite-runner: skip refused: <breach>`
line for each reason not allowed at that place, count above its allowance, empty reason and skip whose reason was not
printed, and exits 1 for them. CI's shard steps set the place to `online`. A `--proof-base` run reports its skips and
never fails for them. `run_suite` takes the list as its `allowed_skips` parameter (none judges nothing) and the host as
`skip_host` (the machine's short `host_name()` when not given), for tests.

Local counts are kept per host (issue 2602): a `local` or `both` entry names the `host` its count was measured on, and
a local run is judged against the entries of its own host. Every judged run prints `suite-runner: skip judged on
<host>`, so a host whose name differs from the one committed is seen. A local run on a host no entry names is
unmeasured: it prints `suite-runner: skip unmeasured on <host>` and one `suite-runner: skip to commit: <json>` line,
`{reason, where, host, count}`, for each reason it skipped (an existing pattern that matches a reason is reused), and
fails only for a skip with no reason; the lines are the entries to commit once the count is accepted.

Timing report (issue 1385, ADR-delivery-015). When `SUITE_RUNNER_REPORT` names a path,
relative to the working directory, every completed run also writes the report there as JSON
after the timing table, whether it passed or failed. The keys are `version` (1), `members`,
`passed`, `failed`, `jobs`, `wall_seconds`, `member_seconds`, `cpu_seconds`, `skips` and `timings`, the last one
`{member, seconds, cpu_seconds, passed}` per member, slowest first by unrounded `seconds`,
which a tie leaves in list order. The `wall_seconds` and `cpu_seconds` figures are the
summary's, rounded to 0.1 s; `member_seconds` and each member's `seconds` keep full precision,
so a comparison of two reports sees growth the table's rounding hides. The file is written whole through a temporary
file in its directory, and the parent directories are created. Members do not inherit the
variable. An unwritable path raises, and an empty or unset value writes nothing.

Results file (issue 2139). `--results <path>`, relative to the working directory, writes the common results
form of the fail proof, `{"tests": [{"name", "passed", "seconds"}]}`, after the report: one entry per run member, its
name the member as given (a case keeps its `::`), `passed` its verdict and `seconds` its full-precision wall time.
A run that writes it sets `SUITE_PART_MEASURED=1` for its members, so a case in which no test ran its body (its class fixture skips it, or a decorator or
`skipTest` skips every test, though unittest exits 0) exits 5 too and fails there, as unmeasured, rather than passing
(issue 2262; a whole `.py` member is run by `python -m unittest`, which does not read it).
A member `suite_member_env` removed (its variable's command failed) is written after the run ones with `"ran": false`, `"seconds": 0`
and a `"reason"`, the text `<NAME> is unavailable (<CMD> ...)` of its `skipped` line, so the proof records it as unmeasured with that reason (issue 2526).
A `.py` member that exited 5 (no test ran) carries one more member, `"ran": false`, which the proof records as unmeasured,
naming the member, never as a passing or a failing test; it is written only when false, so every other entry keeps exactly those three.
When the member's output (a serial measured run copies the member's stderr through and reads it too) holds a `suite-part: skipped <reasons>` line, which a measured
part that exited 5 prints (`suite_part`), the row also carries `"reason"`, that text: the lines of the parts of one member, distinct and in part order,
joined with '; ' (issue 2544). A row with no such line keeps the form above.
With `--proof-base`, an entry that the selection marks as a case the change neither adds nor edits (issue 2251) carries
`"untouched": true` too, written only when true. Every entry of a `--proof-base` run also carries `"text"`, the sha256
digest of its case's own text (`touched_cases.target_text`), which a sibling test's edit leaves unchanged.
Each run replaces the file whole, parent directories created; a run that selects no member (`--changed-since`
with nothing changed) writes `{"tests": []}`; an interrupted run writes none.

Exits. 0 means every member passed and 1 that one failed. 2 is a usage error, raised before
anything starts: a bad `--jobs`, no members, a duplicate, a member that is missing, is not a
file or lies outside the working directory, a suffix other than `.py` or `.sh`, a case of a
`.sh` file or of a file also named, a `--changed-since` REF git cannot diff against, or a host
declaration that is invalid when the runner reads it. 130 is an
interrupt: the runner starts nothing more, prints `suite-runner: interrupted, waiting for
running members`, waits for those members and prints no report.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Callable, Collection, Iterable, Mapping, Sequence

from agent_tools.delivery import allowed_skips as skip_list
from agent_tools.delivery import engine_stop, host_admission, suite_member_env
from agent_tools.hosts import build_slot
from agent_tools.delivery.local_suite import load_online_only
from agent_tools.delivery.suite_part import FAILED_CLASSES, MEASURED_ENV, NO_TESTS_EXIT, SKIPPED
from agent_tools.delivery.suite_patterns import directory_listing, expand, path_listing
from agent_tools.system.siblings import sibling_argv

PREFIX = "suite-runner:"
JOBS_ENV = "SUITE_RUNNER_JOBS"
MAX_DEFAULT_JOBS = 8
# CPUs left to the host and to other agents' work when the default is derived.
RESERVED_CPUS = 2
# The path of the JSON timing report, relative to the working directory (issue 1385).
REPORT_ENV = "SUITE_RUNNER_REPORT"
REPORT_VERSION = 1
# `<index>/<count>`: run only that shard of the members, so CI jobs split the suite between them.
SHARD_ENV = "SUITE_RUNNER_SHARD"
TIMINGS_ENV = "SUITE_RUNNER_TIMINGS"
SHARD_PATTERN = re.compile(r"[1-9][0-9]*/[1-9][0-9]*")
TIMINGS_FILE = Path(__file__).with_name("suite_timings.json")
ALONE_FILE = Path(__file__).with_name("suite_alone.json")
BY_CLASS_FILE = Path(__file__).with_name("suite_by_class.json")
INTERRUPTED = f"{PREFIX} interrupted, waiting for running members"
INTERRUPT_EXIT = 130
# Where the members' temporary files go (issue 1283): unset picks MEMORY_ROOT when it is a
# writable directory, `disk` keeps the inherited TMPDIR, any other value names the directory.
SCRATCH_ENV = "SUITE_RUNNER_SCRATCH"
SCRATCH_DISK = "disk"
MEMORY_ROOT = "/dev/shm"
SCRATCH_PREFIX = "suite-runner-tmp-"
# The default is taken only with this much free there: a full memory directory fails writes
# the disk would have taken.
SCRATCH_FREE_BYTES = 2 * 1024 ** 3
SCRATCH_STALE_SECONDS = 24 * 3600
# The sweep's share of a run start: the stale-scratch sweep stops after this many seconds of
# `sweep_clock`, and the rest of its work waits for the next start.
SCRATCH_SWEEP_SECONDS: float = 2.0
SWEPT_PREFIX = "suite-runner-swept-"
sweep_clock = time.monotonic
# Appended to every member's GIT_CONFIG_PARAMETERS, in the form `git -c` exports
# (issue 496).
SUITE_GIT_CONFIG = "'maintenance.auto'='false' 'gc.auto'='0'"
# A member recorded above this many seconds runs as parts of its test classes when it can.
SPLIT_SECONDS = 150.0
LIST_TIMEOUT_SECONDS = 120.0
# What a part's process is told: its number, the member's shared directory and the member's path.
PART_ENV = "SUITE_RUNNER_PART"
PART_DIR_ENV = "SUITE_RUNNER_PART_DIR"
PART_MEMBER_ENV = "SUITE_RUNNER_PART_MEMBER"
PART_SEPARATOR = "::"
SUITE_PART = "delivery.suite_part"
CASE_NAME = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*")
LISTED_CLASS = re.compile(r"^(\S+) ([1-9][0-9]*)$")
FAILED_LINE = re.compile("^" + re.escape(FAILED_CLASSES) + r"(\S+)$", re.MULTILINE)
SKIPPED_LINE = re.compile("^" + re.escape(SKIPPED) + r"(.+)$", re.MULTILINE)
NO_REASON = skip_list.NO_REASON
SKIP_PRINTED = re.compile(r"(?:\.\.\. |^)skipped ('.*'|\".*\")\s*$", re.MULTILINE)
SKIP_TOTAL = re.compile(r"^(?:OK|FAILED) \(.*\bskipped=(\d+)", re.MULTILINE)
SKIP_LINE_KEPT = re.compile(rb"skipped|^(?:OK|FAILED) \(")


class UsageError(ValueError):
    """A member list refused before anything starts."""


@dataclass(frozen=True)
class MemberResult:
    index: int
    member: str
    returncode: int | None
    seconds: float
    cpu_seconds: float
    reasons: tuple[str, ...] = ()  # the `suite-part: skipped` line of each part that exited 5 (issue 2544)
    skips: tuple[tuple[str, int], ...] = ()  # (reason, count) of the tests the member skipped (issue 2586)

    @property
    def passed(self) -> bool:
        return self.returncode == 0

    @property
    def ran(self) -> bool:
        """False for a `.py` member whose run found no test (exit 5); a `.sh` member that exits 5 simply failed."""
        return not (self.returncode == NO_TESTS_EXIT and self.member.partition(PART_SEPARATOR)[0].endswith(".py"))


@dataclass(frozen=True)
class Unit:
    """One scheduled process: a whole member, or the part of a split member that runs `classes`
    (part 1 instead runs every class but `excluded`). `seconds` is the estimate, None if unknown."""
    member_index: int
    member: str
    classes: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    part: int = 1
    parts: int = 1
    seconds: float | None = None

    @property
    def label(self) -> str:
        if not self.classes:
            return self.member
        return f"{self.member}{PART_SEPARATOR}{','.join(self.classes)}"


def _nothing_declared() -> int | None:
    return None


def declared_suite_jobs() -> int | None:
    """The installed host declaration's `suite_jobs`, or `None` when the host declares
    none or has no declaration. An invalid declaration raises `UsageError`."""
    try:
        declaration = host_admission.load_optional_declaration()
    except host_admission.DeclarationError as error:
        raise UsageError(f"the host declaration is invalid: {error}") from None
    return None if declaration is None else host_admission.suite_jobs(declaration)


def default_jobs(cpu_count: int | None, environ: Mapping[str, str],
                 declared: Callable[[], int | None] = _nothing_declared) -> int:
    """The job count used when `--jobs` is not given: `SUITE_RUNNER_JOBS` when
    it is set and non-empty, else what `declared()` returns when it is not `None`,
    else `min(8, cpu_count - 2)` with a floor of 1 (also the value when the CPU
    count is unknown). A bad `SUITE_RUNNER_JOBS` raises `UsageError`; `declared`
    is not called when the variable gives the count."""
    text = environ.get(JOBS_ENV, "")
    if text:
        try:
            return _jobs(text)
        except argparse.ArgumentTypeError as error:
            raise UsageError(f"{JOBS_ENV}: {error}") from None
    jobs = declared()
    if jobs is not None:
        return jobs
    return max(1, min(MAX_DEFAULT_JOBS, (cpu_count or 1) - RESERVED_CPUS))


def shard_from(environ: Mapping[str, str]) -> tuple[int, int] | None:
    """The `(index, count)` that `SHARD_ENV` names, None when it is unset or empty. Text
    other than `<index>/<count>` with `1 <= index <= count` raises `UsageError`."""
    text = environ.get(SHARD_ENV, "")
    if not text:
        return None
    if SHARD_PATTERN.fullmatch(text):
        index, count = (int(part) for part in text.split("/"))
        if index <= count:
            return index, count
    raise UsageError(
        f"{SHARD_ENV}: {text!r} is not <index>/<count> with 1 <= index <= count")


def load_timings(path: Path = TIMINGS_FILE) -> dict[str, float]:
    """Member path to seconds from the committed timing file; empty when the
    file is missing or malformed, so scheduling falls back to list order."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    timings = {}
    for key, value in data.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        try:
            seconds = float(value)
        except OverflowError:
            continue
        if math.isfinite(seconds):
            timings[key] = seconds
    return timings


def named_timings(environment: Mapping[str, str], cwd: Path) -> dict[str, float] | None:
    """The timings of the file `TIMINGS_ENV` names (resolved against `cwd`), or None when it is unset or empty. The
    file replaces the committed one, so an unreadable file, or one that is not a JSON object of finite numbers, is a
    `UsageError`: a shard that silently fell back to the committed file would partition differently from its
    siblings and run a member twice or never."""
    value = environment.get(TIMINGS_ENV, "")
    if not value:
        return None
    path = cwd / value
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"{TIMINGS_ENV}: cannot read {path}: {error}") from error
    if not isinstance(data, dict) or any(
            isinstance(row, bool) or not isinstance(row, (int, float)) or not math.isfinite(row)
            for row in data.values()):
        raise UsageError(f"{TIMINGS_ENV}: {path} is not a JSON object of member to finite seconds")
    return {str(member): float(seconds) for member, seconds in data.items()}


def load_alone(path: Path = ALONE_FILE) -> list[str]:
    """The member paths of the committed run-alone list: a strict JSON list of strings. A file
    that is missing, is not valid JSON or is not a list of strings is a `UsageError`, never an
    empty list, so a damaged list cannot silently drop the hold-back."""
    try:
        return load_online_only(path)
    except (OSError, ValueError) as error:
        raise UsageError(f"{path}: cannot read the run-alone list: {error}") from error


def load_by_class(path: Path = BY_CLASS_FILE) -> list[str]:
    """The member paths of the committed by-class list: a strict JSON list of strings, read like the run-alone list.
    A file that is missing, is not valid JSON or is not a list of strings is a `UsageError`, never an empty list,
    so a damaged list cannot silently put a slow file back in one shard."""
    try:
        return load_online_only(path)
    except (OSError, ValueError) as error:
        raise UsageError(f"{path}: cannot read the by-class list: {error}") from error


def is_alone(member: str, alone: Collection[str], cwd: Path) -> bool:
    """True when the file `member` runs (a case `<file>::...` runs its file) is the file of an entry of
    `alone`, both resolved against `cwd`, so `./tests/x.py` and `tests/x.py` are one member."""
    file = member.partition(PART_SEPARATOR)[0]
    held = {(cwd / entry).resolve() for entry in alone}
    return (cwd / file).resolve() in held


def schedule_order(members: Sequence[str], timings: Mapping[str, float]) -> list[int]:
    """Indexes of `members` in the order they start: longest-first (LPT) by
    `timings`, members the file does not name first, in list order, because
    their length is unknown, and ties in list order."""
    unknown = [i for i, member in enumerate(members) if member not in timings]
    known = [i for i, member in enumerate(members) if member in timings]
    known.sort(key=lambda i: (-timings[members[i]], i))
    return unknown + known


def test_classes(member: str, environment: Mapping[str, str], cwd: Path) -> list[tuple[str, int]]:
    """The `(class qualname, test count)` pairs the unittest loader finds in `member`, in order,
    as `suite_part --list` prints them; empty when the member is not a `.py` file or the listing
    fails, times out, prints anything else or names a class twice (a plain member then runs whole; a by-class one is refused by `split_by_class`)."""
    if not member.endswith(".py"):
        return []
    try:
        completed = subprocess.run(
            [*sibling_argv(SUITE_PART), member, "--list"], env=environment, cwd=cwd,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=LIST_TIMEOUT_SECONDS,
            check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0:
        return []
    listed = []
    for line in completed.stdout.decode(errors="replace").splitlines():
        found = LISTED_CLASS.match(line)
        if found is None:
            return []
        listed.append((found[1], int(found[2])))
    if len({name for name, _ in listed}) != len(listed):
        return []
    return listed


def _part_units(member_index: int, member: str, seconds: float,
                listed: Sequence[tuple[str, int]], bound: float) -> list[Unit]:
    """The parts of a member: classes by descending test count, each to the part with the fewest
    tests so far, ties to the lowest part number."""
    count = min(len(listed), math.ceil(seconds / bound))
    groups: list[list[int]] = [[] for _ in range(count)]
    totals = [0] * count
    for position in sorted(range(len(listed)), key=lambda i: (-listed[i][1], i)):
        target = min(range(count), key=lambda part: (totals[part], part))
        groups[target].append(position)
        totals[target] += listed[position][1]
    elsewhere = sorted(position for group in groups[1:] for position in group)
    excluded = tuple(listed[position][0] for position in elsewhere)
    total = sum(totals)
    return [Unit(member_index, member,
                 classes=tuple(listed[position][0] for position in sorted(group)),
                 excluded=excluded if part == 0 else (), part=part + 1, parts=count,
                 seconds=seconds * totals[part] / total)
            for part, group in enumerate(groups)]


def plan_units(members: Sequence[str], timings: Mapping[str, float],
               classes: Callable[[str], Sequence[tuple[str, int]]],
               bound: float = SPLIT_SECONDS) -> list[Unit]:
    """The units to run, in member order and part order: a `.py` member recorded above `bound`
    whose `classes` lists two or more is split into parts, any other member runs whole."""
    units: list[Unit] = []
    for index, member in enumerate(members):
        seconds = timings.get(member)
        listed: Sequence[tuple[str, int]] = ()
        if member.endswith(".py") and seconds is not None and seconds > bound:
            listed = classes(member)
        if seconds is None or len(listed) < 2:
            units.append(Unit(index, member, seconds=seconds))
        else:
            units.extend(_part_units(index, member, seconds, listed, bound))
    return units


def unit_order(units: Sequence[Unit]) -> list[int]:
    """Indexes of `units` in the order they start: unknown estimates first, in unit order, then
    longest first, ties in unit order."""
    unknown = [i for i, unit in enumerate(units) if unit.seconds is None]
    known = [i for i, unit in enumerate(units) if unit.seconds is not None]
    known.sort(key=lambda i: (-units[i].seconds, i))
    return unknown + known


def default_estimate(members: Sequence[str], timings: Mapping[str, float]) -> float:
    """The seconds a member with no row in `timings` weighs: the mean of the recorded
    members' times among `members` (entries for other names are ignored), 0.0 when none is
    recorded. The one rule shards use, so a new test file needs no row."""
    recorded = [timings[member] for member in members if member in timings]
    return sum(recorded) / len(recorded) if recorded else 0.0


def assign_shards(members: Sequence[str], timings: Mapping[str, float],
                  count: int) -> list[list[str]]:
    """`count` shards of `members`, shard 1 first, each in list order; every member is in
    exactly one. Members go longest first by recorded seconds (ties in list order), one the
    file does not name weighing the mean of the recorded members' times (0.0 when none is
    recorded; entries for other names are ignored), each to the shard with the smallest
    (weight total, member count, index). A pure function of its arguments."""
    if count < 1:
        raise ValueError(f"a shard count is at least 1, not {count}")
    unknown = default_estimate(members, timings)
    weights = [timings.get(member, unknown) for member in members]
    order = sorted(range(len(members)), key=lambda i: (-weights[i], i))
    shards: list[list[int]] = [[] for _ in range(count)]
    totals = [0.0] * count
    for i in order:
        target = min(range(count), key=lambda s: (totals[s], len(shards[s]), s))
        shards[target].append(i)
        totals[target] += weights[i]
    return [[members[i] for i in sorted(shard)] for shard in shards]


def split_by_class(members: Sequence[str], by_class: Collection[str], timings: Mapping[str, float],
                   classes: Callable[[str], Sequence[tuple[str, int]]], cwd: Path
                   ) -> tuple[list[str], dict[str, float]]:
    """`members` with each member whose file is an entry of `by_class` (resolved against `cwd`) replaced, in
    place, by one `<file>::<Class>` case per class `classes` lists for it, and `timings` with each case's weight.
    A case weighs its own row when `timings` has one, else its file's row times the case's share of the file's
    tests, else it has none (the default estimate). A held member whose listing is empty, or names a nested class
    (a `.` and no `:`, which cannot be selected as a case on its own), is a `UsageError`, checked before the
    whole-or-split decision so every shard refuses alike. A member stays whole when the listing has fewer than two
    classes, or names a class that is imported (`module:Class`) or is not a case name."""
    held = {(cwd / entry).resolve() for entry in by_class}
    planned: list[str] = []
    weights = dict(timings)
    for member in members:
        listed = classes(member) if (cwd / member).resolve() in held else ()
        if not listed and (cwd / member).resolve() in held:
            raise UsageError(f"{member}: the class listing failed or was empty, so this shard cannot plan "
                             f"the by-class split its siblings plan; run the listing: suite_part {member} --list")
        nested = next((name for name, _ in listed if "." in name and ":" not in name), None)
        if nested is not None:
            raise UsageError(f"{member}: the class {nested} is nested, and a nested class cannot be selected as a case "
                             f"on its own, so a by-class file cannot list it; unlist {member} from suite_by_class.json "
                             f"or move {nested} to the top level")
        if len(listed) < 2 or any(CASE_NAME.fullmatch(name) is None for name, _ in listed):
            planned.append(member)
            continue
        total = sum(count for _, count in listed)
        for name, count in listed:
            case = f"{member}{PART_SEPARATOR}{name}"
            planned.append(case)
            if case not in weights and member in timings and total > 0:
                weights[case] = timings[member] * count / total
    return planned, weights


SUITE_RECIPE = "agent-workflow-tests *args:"


def suite_members(justfile_text: str, where: Path | Iterable[str] | None = None) -> list[str]:
    """The suite's members: the entries after the runner line of the recipe `SUITE_RECIPE`, expanded.

    An entry is a path, a pattern or a `!` exception (`agent_tools.delivery.suite_patterns`),
    expanded against the working tree at `where` when it is a directory path, else against the
    paths `where` lists; with none, a pattern names nothing.
    """
    lines = justfile_text.splitlines()
    if SUITE_RECIPE not in lines:
        raise ValueError(f"justfile has no {SUITE_RECIPE!r} recipe")
    body: list[str] = []
    for line in lines[lines.index(SUITE_RECIPE) + 1:]:
        if not line.startswith("  "):
            break
        body.append(line.strip().removesuffix(" \\"))
    listing = (directory_listing(where) if isinstance(where, Path)
               else path_listing(where or ()))
    return expand(body[1:], listing)


def split_case(member: str) -> tuple[str, str, str] | None:
    """`(file, suite_part option, value)` for a case `<file>.py::Class` or
    `<file>.py::Class.method` (split at the last dot: `--only Class`, `--test Class.method`),
    None for a member without `::`. A case of a file that is not `.py`, or whose name is not
    a dotted identifier, raises `UsageError`."""
    file, separator, name = member.partition(PART_SEPARATOR)
    if not separator:
        return None
    if not file.endswith(".py"):
        raise UsageError(f"{member}: a case must name a .py file")
    if CASE_NAME.fullmatch(name) is None:
        raise UsageError(f"{member}: a case is <file>.py::Class or <file>.py::Class.method")
    return file, ("--test" if "." in name else "--only"), name


def member_command(member: str) -> list[str]:
    case = split_case(member)
    if case is not None:
        file, option, name = case
        return [*sibling_argv(SUITE_PART), file, option, name]
    suffix = Path(member).suffix
    if suffix == ".py":
        return [sys.executable, "-m", "unittest", "-v", member]
    if suffix == ".sh":
        return ["bash", member]
    raise UsageError(f"{member}: a member must be a .py or a .sh file")


def unit_command(unit: Unit) -> list[str]:
    if not unit.classes:
        return member_command(unit.member)
    command = [*sibling_argv(SUITE_PART), unit.member]
    if unit.part == 1:
        return command + [argument for name in unit.excluded for argument in ("--except", name)]
    return command + [argument for name in unit.classes for argument in ("--only", name)]


def unit_environment(environment: Mapping[str, str], unit: Unit, parts_root: Path,
                     cwd: Path) -> dict[str, str]:
    """`environment` for a whole unit; for a part, a copy that also names the part, the
    directory its member's parts share and the member's absolute path."""
    if not unit.classes:
        return dict(environment)
    return {**environment, PART_ENV: f"{unit.part}/{unit.parts}",
            PART_DIR_ENV: str(parts_root / str(unit.member_index)),
            PART_MEMBER_ENV: str((cwd / unit.member).resolve())}


def member_environment(parent: Mapping[str, str], cache: str) -> dict[str, str]:
    """A copy of `parent` whose `GIT_CONFIG_PARAMETERS` ends with
    `SUITE_GIT_CONFIG`, so every git command run with it reads
    `maintenance.auto=false` and `gc.auto=0` (issue 496), and whose Python
    processes share the bytecode cache `cache` (issue 499).

    The entries are appended as `git -c` appends its own: after one space when
    the inherited value is non-empty, standing alone otherwise. Coming last,
    they win over an inherited entry for the same key, and a test's own
    `GIT_CONFIG_COUNT` entries still apply beside them. The inherited value is
    passed on unparsed: one git cannot parse already fails every git call with
    exit 128.

    `PYTHONPYCACHEPREFIX` is set to `cache`, replacing an inherited value, and
    an inherited `PYTHONDONTWRITEBYTECODE` is dropped, so a Python process run
    with the copy writes its bytecode under `cache` and reads what an earlier
    one wrote there. An inherited `AGENT_PLATFORM_ROOT` is dropped: the suite
    runs from source, so a member never inherits a platform package's root
    (ADR-system-005). An inherited `REPORT_ENV` is dropped too, so a runner nested in a
    member never writes to the outer run's report path (issue 1385), and so are `SHARD_ENV`, so
    a runner nested in a member runs its whole list, and `TIMINGS_ENV`, so it schedules from the committed file. `parent` is not modified, and every other variable is
    copied unchanged.

    An inherited `build_slot.ENV` (`AGENT_BUILD_SLOT`) is dropped, so a member never counts as holding the
    outer process's host build slot (issue 2492); `run_suite` gives every member its own `BUILD_SLOT_DIR`.

    The three part variables a split member's parts get are dropped as well, so a nested
    runner's parts never read an outer run's.

    An inherited `engine_stop.OWNER_ENV` token is dropped from the copy every member gets (a case,
    a part or a file, serial or parallel). A member that imports `engine_stop` then mints a token
    of its own, so one member's `end_tree` orphan sweep never takes a process another member
    started: with the shared token it killed the detached daemon a wake proof's fake launcher
    leaves to init, and the proof read an empty report.
    """
    environment = dict(parent)
    environment.pop(engine_stop.OWNER_ENV, None)
    environment.pop("AGENT_PLATFORM_ROOT", None)
    environment.pop(REPORT_ENV, None)
    environment.pop(SHARD_ENV, None)
    environment.pop(TIMINGS_ENV, None)
    environment.pop(suite_member_env.ENV, None)
    environment.pop(build_slot.ENV, None)
    for name in (PART_ENV, PART_DIR_ENV, PART_MEMBER_ENV):
        environment.pop(name, None)
    inherited = environment.get("GIT_CONFIG_PARAMETERS", "")
    environment["GIT_CONFIG_PARAMETERS"] = (
        f"{inherited} {SUITE_GIT_CONFIG}" if inherited else SUITE_GIT_CONFIG)
    environment["PYTHONPYCACHEPREFIX"] = cache
    environment.pop("PYTHONDONTWRITEBYTECODE", None)
    return environment


def scratch_root(environ: Mapping[str, str], memory_root: str = MEMORY_ROOT) -> str | None:
    """The directory a run's scratch directory is created in, None to keep the inherited TMPDIR.

    `SUITE_RUNNER_SCRATCH` decides: `disk` is None; any other non-empty value is that directory
    as an absolute path, so a nested runner started from another directory finds it; unset or
    empty is `memory_root` when `usable_memory_root` accepts it, else None (issue 1283: the
    suite's forced flushes kept the host's disk busy, and a file in memory costs no flush).
    """
    choice = environ.get(SCRATCH_ENV, "")
    if choice == SCRATCH_DISK:
        return None
    if choice:
        return os.path.abspath(choice)
    return memory_root if usable_memory_root(memory_root) else None


def usable_memory_root(root: str, free_bytes: int = SCRATCH_FREE_BYTES) -> bool:
    """Whether the suite can use `root` for its files without changing what a test sees.

    It must be a directory with at least `free_bytes` free, and a script written there must
    run: members put fake commands in their temporary directories ahead of `PATH`, and on a
    `noexec` mount the shell would skip them and run the host's real commands. Any error is
    False.
    """
    try:
        usage = os.statvfs(root)
        if usage.f_bavail * usage.f_frsize < free_bytes:
            return False
        with tempfile.TemporaryDirectory(prefix="suite-runner-probe-", dir=root) as probe:
            script = os.path.join(probe, "probe")
            with open(script, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\nexit 0\n")
            os.chmod(script, 0o700)
            return _runs(script)
    except OSError:
        return False


def _runs(script: str) -> bool:
    """Whether the kernel executes `script`. It is spawned directly, not through `subprocess`,
    whose launches the runner counts and guards against SIGINT for its members."""
    pid = os.posix_spawn(script, [script], {})
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0


def sweep_stale_scratch(root: str, now: float, older_than: float = SCRATCH_STALE_SECONDS, *,
                        budget: float | None = None,
                        clock: Callable[[], float] | None = None) -> None:
    """Remove what a run killed before its cleanup left in `root`, within a time budget.

    One walk of `root` renames this user's `suite-runner-tmp-*` directories not modified for
    `older_than` seconds to `suite-runner-swept-*`; each one it renames, and every
    `suite-runner-swept-*` directory of this user it meets, whatever its age, is emptied at
    once, before the walk goes on, so a walk that alone fills the budget still removes what it
    found. A tree is emptied depth first through open directory descriptors: each directory is
    opened with `O_NOFOLLOW` from its parent's descriptor, so a directory replaced by a link
    after it was seen is never entered, and made owner-readable, -writable and -searchable
    before it is scanned (a copy of a Nix store tree is read-only), files and links are
    unlinked, never followed, and emptied directories are removed. `clock` (default
    `sweep_clock`) is read before each unit of work, and once it passes its entry reading plus
    `budget` (default `SCRATCH_SWEEP_SECONDS`) the sweep returns, leaving the rest to the next
    start. Every `OSError` is ignored and costs the entry it came from."""
    clock = sweep_clock if clock is None else clock
    deadline = clock() + (SCRATCH_SWEEP_SECONDS if budget is None else budget)
    uid = os.getuid()
    emptied: set[str] = set()
    if clock() >= deadline:
        return
    try:
        walk = os.scandir(root)
    except OSError:
        return
    with walk:
        while clock() < deadline:
            try:
                entry = next(walk)
            except (StopIteration, OSError):
                return
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                status = entry.stat(follow_symlinks=False)
                if status.st_uid != uid:
                    continue
                path = entry.path
                if entry.name.startswith(SCRATCH_PREFIX):
                    if now - status.st_mtime < older_than:
                        continue
                    path = os.path.join(root, SWEPT_PREFIX + uuid.uuid4().hex)
                    os.rename(entry.path, path)
                elif not entry.name.startswith(SWEPT_PREFIX):
                    continue
            except OSError:
                continue
            if path not in emptied:
                emptied.add(path)
                if not _empty_tree(path, deadline, clock):
                    return


def _empty_tree(top: str, deadline: float, clock: Callable[[], float]) -> bool:
    """Empty the directory `top` depth first with an explicit stack of open directory
    descriptors; False once the deadline has passed. Entries that cannot be removed are
    skipped, and `top` and every directory below it is opened without following a link."""
    owner = stat.S_IRWXU
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    stack: list[tuple[str, int, os.scandir]] = []

    def opened(name: str, parent: int | None):
        """The (descriptor, scan) of directory `name` below descriptor `parent` (`top` itself
        when None), or None when it could not be opened or is not a directory."""
        if clock() >= deadline:
            raise TimeoutError
        try:
            try:
                descriptor = os.open(name, flags, dir_fd=parent)
            except PermissionError:  # a directory with no read permission: grant it, then open again
                os.chmod(name, owner, dir_fd=parent, follow_symlinks=False)
                if clock() >= deadline:
                    raise TimeoutError
                descriptor = os.open(name, flags, dir_fd=parent)
        except TimeoutError:  # a subclass of OSError: the deadline is not an entry that failed
            raise
        except (OSError, NotImplementedError):
            return None
        try:
            if os.fstat(descriptor).st_mode & owner != owner:
                os.fchmod(descriptor, owner)
                if clock() >= deadline:
                    raise TimeoutError
            return descriptor, os.scandir(descriptor)
        except TimeoutError:
            os.close(descriptor)
            raise
        except OSError:
            os.close(descriptor)
            return None

    def close(descriptor: int, scan: os.scandir) -> None:
        scan.close()
        os.close(descriptor)

    try:
        first = opened(top, None)
        if first is None:
            return True
        stack.append((top, *first))
        while stack:
            name, descriptor, scan = stack[-1]
            if clock() >= deadline:
                raise TimeoutError
            try:
                entry = next(scan)
            except StopIteration:
                stack.pop()
                parent = stack[-1][1] if stack else None
                if clock() >= deadline:
                    stack.append((name, descriptor, scan))
                    raise TimeoutError
                try:
                    os.rmdir(name, dir_fd=parent)
                except OSError:
                    pass
                close(descriptor, scan)
                continue
            except OSError:
                stack.pop()
                close(descriptor, scan)
                continue
            try:
                descend = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if descend:
                child = opened(entry.name, descriptor)
                if child is not None:
                    stack.append((entry.name, *child))
                continue
            try:
                os.unlink(entry.name, dir_fd=descriptor)
            except OSError:
                pass
        return True
    except TimeoutError:
        return False
    finally:
        for _, descriptor, scan in stack:
            close(descriptor, scan)


def validate_members(members: Sequence[str], cwd: Path) -> None:
    if not members:
        raise UsageError("no members given")
    root = cwd.resolve()
    seen: dict[Path, str] = {}
    cases: dict[tuple[Path, str], str] = {}
    for member in members:
        case = split_case(member)
        member_command(member)
        resolved = (cwd / (member if case is None else case[0])).resolve()
        if not resolved.is_relative_to(root):
            raise UsageError(f"{member}: lies outside the working directory")
        if not resolved.is_file():
            raise UsageError(f"{member}: is not an existing file")
        if case is None:
            if resolved in seen:
                raise UsageError(f"{member}: duplicates {seen[resolved]}")
            seen[resolved] = member
        else:
            key = (resolved, case[2])
            if key in cases:
                raise UsageError(f"{member}: duplicates {cases[key]}")
            cases[key] = member
    for (resolved, _), member in cases.items():
        if resolved in seen:
            raise UsageError(f"{member}: its file is also named as {seen[resolved]}")


def exit_field(returncode: int | None) -> str:
    if returncode is None:
        return "launch-error"
    if returncode < 0:
        return f"signal-{-returncode}"
    return str(returncode)


def end_line(result: MemberResult) -> str:
    state = "passed" if result.passed else "failed"
    return (f"{PREFIX} end {result.member} {state} "
            f"exit={exit_field(result.returncode)} {result.seconds:.1f}s")


def part_failure(unit: Unit, result: MemberResult, output: bytes) -> str | None:
    """The label a `failed part` line prints for a failed part: the member and the classes of the
    last `suite-part: failed classes` line of its output, else the part's own label. None for a
    passed part or a whole member."""
    if result.passed or not unit.classes:
        return None
    named = FAILED_LINE.findall(output.decode(errors="replace"))
    if not named:
        return unit.label
    return f"{unit.member}{PART_SEPARATOR}{named[-1]}"


def skip_reasons(result: MemberResult, output: bytes) -> MemberResult:
    """`result` with the last `suite-part: skipped` line of `output` as its reason, when it is a `.py` member that exited 5."""
    if result.ran:
        return result
    named = SKIPPED_LINE.findall(output.decode(errors="replace"))
    return replace(result, reasons=(named[-1].strip(),)) if named else result


def count_skips(result: MemberResult, output: bytes) -> MemberResult:
    """`result` with the skips of a `.py` member counted per reason from its `-v` output (issue 2586).

    Each `... skipped '<repr>'` line counts for its reason, read with `ast.literal_eval`. A skip whose reason is empty
    or never printed (the unittest summary's `skipped=N` is above the lines read, as when a test's own output split
    its line) counts as `NO_REASON`."""
    if not result.member.partition(PART_SEPARATOR)[0].endswith(".py"):
        return result
    text = output.decode(errors="replace")
    counts: dict[str, int] = {}
    printed = 0
    for literal in SKIP_PRINTED.findall(text):
        try:
            reason = ast.literal_eval(literal)
        except (ValueError, SyntaxError):
            continue
        if not isinstance(reason, str):
            continue
        printed += 1
        reason = " ".join(reason.split()) or NO_REASON
        counts[reason] = counts.get(reason, 0) + 1
    totals = SKIP_TOTAL.findall(text)
    if totals:
        unprinted = int(totals[-1]) - printed
        if unprinted > 0:
            counts[NO_REASON] = counts.get(NO_REASON, 0) + unprinted
    return replace(result, skips=tuple(counts.items())) if counts else result


def skip_table(results: Sequence[MemberResult]) -> list[dict]:
    """The skips of `results` as `{reason, count, members}` rows, the most skipped reason first, a tie by reason."""
    counts: dict[str, int] = {}
    members: dict[str, list[str]] = {}
    for result in sorted(results, key=lambda result: result.index):
        for reason, count in result.skips:
            counts[reason] = counts.get(reason, 0) + count
            if result.member not in members.setdefault(reason, []):
                members[reason].append(result.member)
    return [{"reason": reason, "count": counts[reason], "members": members[reason]}
            for reason in sorted(counts, key=lambda reason: (-counts[reason], reason))]


def join_results(members: Sequence[str], units: Sequence[Unit],
                 results: Sequence[MemberResult]) -> list[MemberResult]:
    """One result per member, in member order: the seconds and CPU of its units summed, the exit
    0 when every unit's is, else the first failing unit's in part order."""
    grouped: list[list[MemberResult]] = [[] for _ in members]
    for unit, result in zip(units, results):
        grouped[unit.member_index].append(result)
    return [MemberResult(
        index, member,
        next((result.returncode for result in group if result.returncode != 0), 0),
        sum(result.seconds for result in group),
        sum(result.cpu_seconds for result in group),
        tuple(dict.fromkeys(reason for result in group for reason in result.reasons)),
        tuple(_summed(skip for result in group for skip in result.skips).items()))
        for index, (member, group) in enumerate(zip(members, grouped))]


def _summed(pairs: Iterable[tuple[str, int]]) -> dict[str, int]:
    summed: dict[str, int] = {}
    for reason, count in pairs:
        summed[reason] = summed.get(reason, 0) + count
    return summed


def report_lines(results: Sequence[MemberResult], *, jobs: int, wall_seconds: float,
                 failed_parts: Mapping[str, Sequence[str]] | None = None) -> list[str]:
    """The timing table, a `suite-runner: skipped <n> <reason>` line per skipped reason (issue 2586), the failed members and the summary."""
    ordered = sorted(results, key=lambda result: result.index)
    lines = [f"{PREFIX} timings, slowest first"]
    for result in sorted(ordered, key=lambda r: (-round(r.seconds, 1), r.index)):
        state = "passed" if result.passed else "failed"
        lines.append(f"{PREFIX} {result.seconds:7.1f}s wall "
                     f"{result.cpu_seconds:7.1f}s cpu {state} {result.member}")
    failed = [result for result in ordered if not result.passed]
    for result in failed:
        lines.append(f"{PREFIX} failed {result.member}")
        lines.extend(f"{PREFIX} failed part {label}"
                     for label in (failed_parts or {}).get(result.member, ()))
    lines.extend(f"{PREFIX} skipped {row['count']} {row['reason']}" for row in skip_table(ordered))
    lines.append(f"{PREFIX} summary members={len(ordered)} "
                 f"passed={len(ordered) - len(failed)} failed={len(failed)} "
                 f"jobs={jobs} wall={wall_seconds:.1f}s "
                 f"cpu={sum(result.cpu_seconds for result in ordered):.1f}s")
    return lines


def _line(text: str) -> bytes:
    return (text + "\n").encode()


class _Output:
    """The runner's stdout: every write is flushed at once, and `lock` orders
    the parallel workers' writes."""

    def __init__(self, stream: BinaryIO) -> None:
        self.stream = stream
        self.lock = threading.Lock()

    def write(self, data: bytes) -> None:
        self.stream.write(data)
        self.stream.flush()


class _HeldSigint:
    """Records a SIGINT instead of raising it, from construction until
    `release`, which restores the caller's handler and re-delivers a recorded
    SIGINT under it (D14). Release it inside the `try` that handles the
    interrupt. A hold over a launch or the parallel workers' start is
    constructed before that `try`, so a SIGINT just before it finds nothing
    started. A hold over a serial reap is constructed once the member has
    exited, so a SIGINT just before it finds the member exited and unreaped
    (issue 497 D2)."""

    def __init__(self) -> None:
        self.held = threading.Event()
        self.previous = signal.signal(signal.SIGINT, lambda signum, frame: self.held.set())

    def release(self) -> None:
        signal.signal(signal.SIGINT, self.previous)
        if self.held.is_set():
            signal.raise_signal(signal.SIGINT)


def _wait_exited(process: subprocess.Popen) -> None:
    """Block until the member has exited, reaping nothing: `waitid` with
    WNOWAIT leaves its status for `_reap`, so a SIGINT that interrupts this
    wait loses nothing (issue 497 D2)."""
    os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)


def _reap(index: int, member: str, process: subprocess.Popen | None,
          started: float) -> MemberResult:
    """The member's result, reaping its process if it launched; one that never
    launched has no exit code and 0.0 CPU. One `os.wait4` on its pid is the
    only wait that reaps a member, in either mode (issue 497 D1), and its
    status is stored as the Popen's `returncode`, so nothing waits on it again.
    Its CPU seconds are the user plus system time that `wait4` reports for the
    process and every descendant reaped beneath it. The wall time runs from
    `started` to just after the reap."""
    returncode, cpu_seconds = None, 0.0
    if process is not None:
        _, status, usage = os.wait4(process.pid, 0)
        returncode = process.returncode = os.waitstatus_to_exitcode(status)
        cpu_seconds = usage.ru_utime + usage.ru_stime
    return MemberResult(index, member, returncode, time.monotonic() - started,
                        cpu_seconds)


class _StderrForwarder:
    """Copies a member's piped stderr to this process's stderr line by line on a thread, and keeps its
    `suite-part: skipped` lines and the skip lines the member's `-v` run prints (issue 2586): a serial run reads the reason a part skipped as a parallel one does
    (issue 2544). The thread, not the run, waits for the pipe to close, so a leftover process of the member that
    holds the pipe cannot hold the run: `finish` waits `DRAIN_SECONDS` after the member exits, then lets go."""

    DRAIN_SECONDS = 1.0

    def __init__(self, process: subprocess.Popen) -> None:
        self._stream = process.stderr
        self._skipped: list[bytes] = []
        self._thread = threading.Thread(target=self._copy, daemon=True)
        self._thread.start()

    def _copy(self) -> None:
        with self._stream:
            for line in self._stream:
                sys.stderr.buffer.write(line)
                sys.stderr.buffer.flush()
                if SKIP_LINE_KEPT.search(line):
                    self._skipped.append(line)

    def finish(self) -> bytes:
        """Call after the member exited: its skipped lines, once its pipe has closed or `DRAIN_SECONDS` passed."""
        self._thread.join(self.DRAIN_SECONDS)
        return b"".join(self._skipped)


def _run_serial(members: Sequence[str], environment: Mapping[str, str],
                out: _Output, member_env: Mapping[str, Mapping[str, str]] = {}) -> list[MemberResult]:
    results = []
    for index, member in enumerate(members):
        skipped = b""
        forwarder = None
        out.write(_line(f"{PREFIX} start {member}") + _line(f"{PREFIX} begin {member}"))
        started = time.monotonic()
        process = result = None
        # A SIGINT while the member launches is held, so a launched member is
        # always waited for.
        hold = _HeldSigint()
        try:
            try:
                process = subprocess.Popen(member_command(member),
                                           env={**environment, **member_env.get(member, {})},
                                           stderr=subprocess.PIPE)
            except OSError as error:
                out.write(_line(str(error)))
            finally:
                hold.release()
            if process is not None:
                forwarder = _StderrForwarder(process)
                _wait_exited(process)
                if forwarder is not None:
                    skipped = forwarder.finish()
            # The member has exited. A SIGINT while it is reaped is held until
            # its result is bound (issue 497 D2).
            hold = _HeldSigint()
            try:
                result = count_skips(skip_reasons(_reap(index, member, process, started), skipped), skipped)
            finally:
                hold.release()
        except KeyboardInterrupt:
            # The member shares the terminal's process group, so a Ctrl-C
            # reaches it too: wait for it, close its block, then stop. A result
            # bound before the interrupt is reported without waiting again, and
            # a further SIGINT is held until the end line is written.
            out.write(_line(INTERRUPTED))
            if result is None and process is not None:
                _wait_exited(process)
                if forwarder is not None:
                    forwarder.finish()  # the member's interrupted output reaches stderr before its block closes
            hold = _HeldSigint()
            try:
                if result is None:
                    result = _reap(index, member, process, started)
                out.write(_line(end_line(result)))
            finally:
                hold.release()
            raise
        out.write(_line(end_line(result)))
        results.append(result)
    return results


def _run_parallel(units: Sequence[Unit], order: Sequence[int], jobs: int,
                  environments: Sequence[Mapping[str, str]], out: _Output,
                  scratch: str | None = None, alone: Collection[int] = frozenset()
                  ) -> tuple[list[MemberResult | None], list[str | None]]:
    """Run `units`, `jobs` at a time, in `order`: each one's result, and the `part_failure` of
    each (None for a whole member), indexed by unit. With `scratch`, a directory that exists,
    each unit runs with its own empty `TMPDIR` created in it and removed once the unit has
    ended, however it ended; one that cannot be removed fails its unit. The units indexed in
    `alone` are held out of the pool: once every other unit has ended they run one at a time,
    in `order`, with no other unit running."""
    results: list[MemberResult | None] = [None] * len(units)
    failures: list[str | None] = [None] * len(units)
    stop = threading.Event()
    finished = threading.Condition()

    def run_members(phase: Sequence[int], cursor: list[int]) -> None:
        while True:
            # Taking a member, writing its start line and launching it share
            # the output lock: members start in `order`, and no start line
            # lands inside another member's block.
            with out.lock:
                if stop.is_set() or cursor[0] == len(phase):
                    return
                index = phase[cursor[0]]
                unit = units[index]
                label = unit.label
                cursor[0] += 1
                out.write(_line(f"{PREFIX} start {label}"))
                started = time.monotonic()
                env = environments[index]
                member_tmp = None
                try:
                    if scratch is not None:
                        member_tmp = tempfile.TemporaryDirectory(
                            prefix=f"member{index}-", dir=scratch)
                        env = {**env, "TMPDIR": member_tmp.name}
                    process = subprocess.Popen(
                        unit_command(unit), env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                except OSError as error:
                    process, output = None, _line(str(error))
            removal_error = None
            try:
                if process is not None:
                    # Read the merged output to its end, then reap: what
                    # communicate() does for one pipe and no input. Signal handlers
                    # run on the main thread only, so this reap is never
                    # interrupted (issue 497 D2).
                    with process.stdout:
                        output = process.stdout.read()
                result = _reap(index, label, process, started)
            finally:
                if member_tmp is not None:
                    try:
                        member_tmp.cleanup()
                    except OSError as error:
                        removal_error = error
            if output and not output.endswith(b"\n"):
                output += b"\n"
            result = count_skips(skip_reasons(result, output), output)
            if removal_error is not None:
                output += _line(f"{PREFIX} {label}: {member_tmp.name} was not removed: "
                                f"{removal_error}")
                if result.passed:
                    result = replace(result, returncode=1)
            failures[index] = part_failure(unit, result, output)
            # One write per block, before this worker takes its next member.
            with out.lock:
                out.write(_line(f"{PREFIX} begin {label}") + output
                          + _line(end_line(result)))
            results[index] = result

    running = 0

    def worker(phase: Sequence[int], cursor: list[int]) -> None:
        nonlocal running
        try:
            run_members(phase, cursor)
        finally:
            with finished:
                running -= 1
                finished.notify_all()

    def wait_for_workers() -> None:
        # Never Thread.join(): on Python 3.12 an interrupt during join() marks
        # the running thread stopped, and the process can exit before that
        # worker writes its block.
        with finished:
            while running:
                finished.wait()

    def run_phase(phase: Sequence[int], width: int) -> None:
        nonlocal running
        cursor = [0]
        # A SIGINT while the workers start is held, so `running` always equals
        # the workers that will count themselves out (D14).
        hold = _HeldSigint()
        try:
            try:
                running = min(width, len(phase))
                for _ in range(running):
                    threading.Thread(target=worker, args=(phase, cursor)).start()
            finally:
                hold.release()
            wait_for_workers()
        except KeyboardInterrupt:
            stop.set()
            with out.lock:
                out.write(_line(INTERRUPTED))
            wait_for_workers()
            raise

    run_phase([index for index in order if index not in alone], jobs)
    run_phase([index for index in order if index in alone], 1)
    return results, failures


def timing_report(results: Sequence[MemberResult], *, jobs: int,
                  wall_seconds: float, shard: tuple[int, int] | None = None) -> dict:
    """The JSON-ready report of a completed run: the summary's figures of `report_lines`, but
    member times unrounded and rows slowest first by those times. A sharded run's report
    ends with the keys `shard` and `shard_count`."""
    ordered = sorted(results, key=lambda result: result.index)
    failed = sum(1 for result in ordered if not result.passed)
    rows = sorted(ordered, key=lambda r: (-r.seconds, r.index))
    report = {
        "version": REPORT_VERSION,
        "members": len(ordered),
        "passed": len(ordered) - failed,
        "failed": failed,
        "jobs": jobs,
        "wall_seconds": round(wall_seconds, 1),
        "member_seconds": sum(result.seconds for result in ordered),
        "cpu_seconds": round(sum(result.cpu_seconds for result in ordered), 1),
        "timings": [{"member": result.member, "seconds": result.seconds,
                     "cpu_seconds": round(result.cpu_seconds, 1), "passed": result.passed}
                    for result in rows],
        "skips": skip_table(ordered),
    }
    if shard is not None:
        report["shard"], report["shard_count"] = shard
    return report


def results_form(results: Sequence[MemberResult], untouched: Collection[str] = frozenset(),
                 texts: Mapping[str, str] | None = None, skipped: Mapping[str, str] | None = None) -> dict:
    """The common results form of the fail proof (issue 2139): one entry per member, in member order, `"untouched": true`
    on a member of `untouched` (issue 2251) and `"text": <digest>` on a member of `texts`. A member of `skipped` (member ->
    reason: `suite_member_env` removed it) follows, never run: `"ran": false`, seconds 0 and its `"reason"` (issue 2526)."""
    texts = texts or {}
    rows = [{"name": result.member, "passed": result.passed, "seconds": result.seconds,
             **({} if result.ran else {"ran": False}),
             **({"reason": "; ".join(result.reasons)} if not result.ran and result.reasons else {})}
            for result in sorted(results, key=lambda result: result.index)]
    rows += [{"name": member, "passed": False, "seconds": 0, "ran": False, "reason": reason}
             for member, reason in (skipped or {}).items()]
    return {"tests": [{**row, **({"untouched": True} if row["name"] in untouched else {}),
                       **({"text": texts[row["name"]]} if row["name"] in texts else {})} for row in rows]}


def write_report(path: Path, report: dict) -> None:
    """Write `report` to `path` whole: the parent directories are created and the JSON goes
    to a temporary file beside `path`, which replaces it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2) + "\n")
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def run_suite(members: Sequence[str], *, jobs: int, out: BinaryIO,
              timings: Mapping[str, float] | None = None,
              shard: tuple[int, int] | None = None,
              results_path: Path | None = None,
              untouched: Collection[str] = frozenset(),
              texts: Mapping[str, str] | None = None,
              alone: Collection[str] | None = None,
              member_env: Mapping[str, Mapping[str, str]] = {},
              skipped: Mapping[str, str] | None = None,
              allowed_skips: Sequence[skip_list.Allowance] | None = None,
              skip_place: str = skip_list.DEFAULT_PLACE,
              skip_host: str | None = None) -> int:
    """Run every member and write the report; 0 when all passed, else 1.
    `member_env` maps a member (as in `members`) to variables only that member gets, over the common environment.
    Parallel runs start the units of `plan_units` (a long member's parts, else the member) in
    `unit_order`, serial runs start whole members in list order.

    A KeyboardInterrupt propagates after the running members have finished and
    written their blocks. Must be called from the main thread: the runner holds
    SIGINT while it launches or reaps a serial member or starts its parallel workers.
    Every member runs with `member_environment(os.environ, cache)`, computed
    once, where `cache` is the run's bytecode cache: a temporary directory
    created before the first launch and removed however this call ends, a
    removal error propagating (issue 499). When `scratch_root(os.environ)` names a
    directory, every member's `TMPDIR` is a `suite-runner-tmp-*` directory created there
    for the run and removed the same way (issue 1283); otherwise `TMPDIR` is inherited.
    With `jobs` above 1 each member's `TMPDIR` is its own directory in the run's scratch
    directory, removed when it ends; a directory that cannot be removed fails its member.
    When `REPORT_ENV` is non-empty, its value is resolved against the working directory
    before the first member starts, and after the report lines `write_report` writes the
    timing report there, with `shard` recorded in it when given; an `OSError` propagates
    (issue 1385). With `results_path`, `results_form` of the members' results, with `untouched` marked, is written there
    after the report (issue 2139). A parallel run holds the units of every member named in `alone` (the
    committed `load_alone()` when it is not given) back until every other unit has ended, then runs them
    one at a time; an entry that is not among `members` is ignored, and a serial run is unchanged.
    With `allowed_skips` (a list; `main` passes the committed one), the run's skips are judged for `skip_place` and
    `skip_host` (this host's `host_name()` when not given) after the report: a `suite-runner: skip judged on <host>`
    line, then, for a local run on a host no entry names, a `suite-runner: skip unmeasured on <host>` line and a
    `suite-runner: skip to commit: <json>` line for each entry to commit; each breach prints a
    `suite-runner: skip refused: <breach>` line and the run returns 1 (issues 2586, 2602).
    """
    output = _Output(out)
    report_value = os.environ.get(REPORT_ENV, "")
    report_path = Path.cwd() / report_value if report_value else None
    root = scratch_root(os.environ)
    with tempfile.TemporaryDirectory(prefix="suite-runner-pycache-") as cache, \
            contextlib.ExitStack() as stack:
        environment = member_environment(os.environ, cache)
        if results_path is not None:
            environment[MEASURED_ENV] = "1"
        # Without a scratch root (a host without `/dev/shm`, or `disk`) a parallel run still needs
        # a directory to hold its members' own directories, so it is made in the inherited one.
        parent = root if root is not None else (tempfile.gettempdir() if jobs > 1 else None)
        scratch = None
        if parent is not None:
            sweep_stale_scratch(parent, time.time())
            scratch = stack.enter_context(
                tempfile.TemporaryDirectory(prefix=SCRATCH_PREFIX, dir=parent))
            if root is not None:
                environment["TMPDIR"] = scratch
        # Issue 2492: a member never takes a slot of the host's build slots (a test of the engine, of fail-proof
        # or of verify-slot starts real holders): it gets a build slot directory of its own, in the scratch
        # directory (the inherited temporary one without it), removed with the run, over any inherited value.
        environment[build_slot.DIR_ENV] = stack.enter_context(
            tempfile.TemporaryDirectory(prefix="build-slots-", dir=scratch))
        member_env = {member: {name: value for name, value in own.items() if name not in (build_slot.DIR_ENV, build_slot.ENV)}
                      for member, own in member_env.items()}
        started = time.monotonic()
        failed_parts: dict[str, list[str]] = {}
        if jobs == 1:
            results = _run_serial(members, environment, output, member_env)
            labels = list(members)
        else:
            cwd = Path.cwd()
            units = plan_units(members, timings or {},
                               lambda member: test_classes(
                                   member, {**environment, **member_env.get(member, {})}, cwd))
            held = list(load_alone() if alone is None else alone)
            parts_root = Path(stack.enter_context(
                tempfile.TemporaryDirectory(prefix="suite-runner-parts-")))
            for unit in units:
                if unit.parts > 1 and unit.part == 1:
                    (parts_root / str(unit.member_index)).mkdir()
            environments = [{**unit_environment(environment, unit, parts_root, cwd), **member_env.get(unit.member, {})}
                            for unit in units]
            unit_results, failures = _run_parallel(
                units, unit_order(units), jobs, environments, output, scratch,
                {i for i, unit in enumerate(units) if is_alone(unit.member, held, cwd)})
            labels = [unit.label for unit in units]
            for unit, failure in zip(units, failures):
                if failure is not None:
                    failed_parts.setdefault(unit.member, []).append(failure)
            results = unit_results
        missing = [label for label, result in zip(labels, results) if result is None]
        if missing:
            raise RuntimeError(f"members left without a result: {', '.join(missing)}")
        if jobs != 1:
            results = join_results(members, units, results)
        wall = time.monotonic() - started
        report = report_lines(results, jobs=jobs, wall_seconds=wall,
                              failed_parts=failed_parts)
        output.write(b"".join(_line(line) for line in report))
        if report_path is not None:
            write_report(report_path, timing_report(
                results, jobs=jobs, wall_seconds=wall, shard=shard))
        if results_path is not None:
            write_report(results_path, results_form(results, untouched, texts, skipped))
        breaches = []
        if allowed_skips is not None:
            host = skip_host or skip_list.host_name()
            table = skip_table(results)
            output.write(_line(f"{PREFIX} skip judged on {host}"))
            if not skip_list.measured(allowed_skips, skip_place, host):
                output.write(_line(f"{PREFIX} skip unmeasured on {host}"))
                output.write(b"".join(_line(f"{PREFIX} skip to commit: {json.dumps(entry)}")
                                      for entry in skip_list.to_commit(table, allowed_skips, host)))
            breaches = skip_list.judge(table, allowed_skips, skip_place, host)
        output.write(b"".join(_line(f"{PREFIX} skip refused: {breach}") for breach in breaches))
        return 0 if all(result.passed for result in results) and not breaches else 1


def _jobs(text: str) -> int:
    try:
        jobs = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an integer") from None
    if jobs < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is below 1")
    return jobs


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-workflow-tests",
        description="Run the agent workflow suite's members, each in its own process.")
    parser.add_argument(
        "--jobs", metavar="N", type=_jobs, default=None,
        help="run at most N members at a time; 1 runs them one at a time "
             f"with live output (default: ${JOBS_ENV} when set, else "
             f"the host declaration's suite_jobs, else min({MAX_DEFAULT_JOBS}, CPUs - {RESERVED_CPUS}))")
    parser.add_argument(
        "--changed-since", metavar="REF", default=None,
        help="run the test cases (a method, a class, or a whole file when they cannot be named) "
             "that the working tree changed since REF, ahead of any named members")
    parser.add_argument(
        "--proof-base", metavar="REF", default=None,
        help="the members are test paths: run each test case of them that the working tree changed since REF "
             "(a new file's every case) as a member of its own, and no other file; not with --changed-since")
    parser.add_argument(
        "--results", metavar="PATH", default=None,
        help="write each member's name, verdict and seconds to PATH, relative to the working directory, "
             "as the fail proof's common results form")
    parser.add_argument(
        "members", nargs="*", metavar="member",
        help="a test file (.py, run by unittest) or a shell script (.sh, run by bash), "
             "a .py file followed by ::Class or ::Class.method for one test class or one test "
             "method of it (not with the file itself named); "
             "a pattern in the last segment names every file there that matches, and "
             "`!` before a path or a pattern removes the files it names")
    return parser


def changed_targets(cwd: Path, ref: str, out: BinaryIO) -> list[str]:
    """The suite runner targets of `touched_cases.cases(cwd, ref)`, each announced on `out`.
    A git failure raises `UsageError`."""
    from agent_tools.delivery import touched_cases  # imports this module: a top-level import would cycle

    try:
        entries = touched_cases.cases(cwd, ref)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip() or f"git exited {error.returncode}"
        raise UsageError(f"--changed-since {ref}: {detail}") from None
    except OSError as error:
        raise UsageError(f"--changed-since {ref}: {error}") from None
    targets = []
    for entry in entries:
        if isinstance(entry, str):
            out.write(_line(f"{PREFIX} case {entry}"))
            targets.append(entry)
        else:
            out.write(_line(f"{PREFIX} whole {entry['target']}: {entry['reason']}"))
            targets.append(entry["target"])
    out.flush()
    return targets


def proof_targets(cwd: Path, ref: str, paths: Sequence[str]) -> tuple[list[str], frozenset[str], Mapping[str, str]]:
    """The suite runner targets of `touched_cases.proof_selection(cwd, ref, paths)`: one per test case of the named test
    paths, those of them the change neither adds nor edits, and the digest of each target's own text. A git failure raises `UsageError`."""
    from agent_tools.delivery import touched_cases  # imports this module: a top-level import would cycle

    try:
        return tuple(touched_cases.proof_selection(cwd, ref, paths))
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip() or f"git exited {error.returncode}"
        raise UsageError(f"--proof-base {ref}: {detail}") from None
    except OSError as error:
        raise UsageError(f"--proof-base {ref}: {error}") from None


def with_changed(selected: Sequence[str], named: Sequence[str]) -> list[str]:
    """`selected` ahead of `named`, without duplicates: a file, selected or named, absorbs the cases of
    that file."""
    files = {target for target in [*selected, *named] if PART_SEPARATOR not in target}
    merged: list[str] = []
    for target in [*selected, *named]:
        if target not in merged and target.partition(PART_SEPARATOR)[0] not in (files - {target}):
            merged.append(target)
    return merged


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.jobs is None:
        try:
            args.jobs = default_jobs(os.cpu_count(), os.environ, declared_suite_jobs)
        except UsageError as error:
            parser.error(str(error))
    results_path = None if args.results is None else Path.cwd() / args.results
    if args.proof_base is not None and args.changed_since is not None:
        parser.error("--proof-base and --changed-since are not given together")
    untouched: frozenset[str] = frozenset()
    texts: Mapping[str, str] = {}
    try:
        if args.proof_base is not None:
            args.members, untouched, texts = proof_targets(Path.cwd(), args.proof_base, args.members)
            if not args.members:
                sys.stdout.buffer.write(_line(f"{PREFIX} no test case changed since {args.proof_base}"))
                sys.stdout.buffer.flush()
                if results_path is not None:
                    write_report(results_path, results_form([]))
                return 0
        else:
            args.members = expand(args.members, directory_listing(Path.cwd()))
        if args.changed_since is not None:
            selected = changed_targets(Path.cwd(), args.changed_since, sys.stdout.buffer)
            if not selected and not args.members:
                sys.stdout.buffer.write(_line(
                    f"{PREFIX} no test case changed since {args.changed_since}"))
                sys.stdout.buffer.flush()
                if results_path is not None:
                    write_report(results_path, results_form([]))
                return 0
            args.members = with_changed(selected, args.members)
        validate_members(args.members, Path.cwd())
    except (UsageError, ValueError) as error:
        parser.error(str(error))
    try:
        shard = shard_from(os.environ)
    except UsageError as error:
        parser.error(str(error))
    try:
        # Issue 2586: every invocation reads the committed list for its place; a `--proof-base` run reports its skips
        # and never fails for them.
        skip_place = skip_list.place_from(os.environ)
        allowances = None if args.proof_base is not None else skip_list.load()
    except skip_list.AllowedSkipsError as error:
        parser.error(str(error))
    timings = load_timings()
    try:
        named = named_timings(os.environ, Path.cwd())
        if named is not None:
            timings = named
        alone = load_alone()
    except UsageError as error:
        parser.error(str(error))
    members = args.members
    if shard is not None:
        try:
            by_class = load_by_class()
        except UsageError as error:
            parser.error(str(error))
        with tempfile.TemporaryDirectory(prefix="suite-runner-pycache-") as cache:
            listing_environment = member_environment(os.environ, cache)
            try:
                members, timings = split_by_class(
                    members, by_class, timings,
                    lambda member: test_classes(member, listing_environment, Path.cwd()), Path.cwd())
            except UsageError as error:
                parser.error(str(error))
        index, count = shard
        if index <= len(members):  # a larger index is an empty shard; never allocate for it
            members = assign_shards(members, timings, min(count, len(members)))[index - 1]
        else:
            members = []
        if not members:
            parser.error(f"shard {index} of {count} has no member")
    try:
        # Issue 2492: a member variable naming a build slot variable is never resolved (its command could fail and
        # skip every member it matches); `run_suite` would drop its value anyway.
        text = os.environ.get(suite_member_env.ENV, "")
        if text and suite_member_env.parse(text)[1] in (build_slot.DIR_ENV, build_slot.ENV):
            text = ""
        kept, member_env, reason = suite_member_env.resolve(members, text, os.environ, Path.cwd(), sys.stderr)
    except ValueError as error:
        parser.error(str(error))
    skipped = {member: reason for member in members if member not in kept}
    if len(kept) < len(members) and not kept:
        sys.stdout.buffer.write(_line(f"{PREFIX} nothing left to run"))
        sys.stdout.buffer.flush()
        if results_path is not None:
            write_report(results_path, results_form([], untouched, texts, skipped))
        return 0
    members = kept
    try:
        return run_suite(members, jobs=args.jobs, out=sys.stdout.buffer,
                         timings=timings, shard=shard, results_path=results_path,
                         untouched=untouched, texts=texts, alone=alone, member_env=member_env, skipped=skipped,
                         allowed_skips=allowances, skip_place=skip_place)
    except KeyboardInterrupt:
        return INTERRUPT_EXIT


if __name__ == "__main__":
    raise SystemExit(main())
