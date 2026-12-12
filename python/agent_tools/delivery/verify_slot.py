"""`verify-slot`: run one command while holding one of this host's verify slots (issue 1383).

    verify-slot run [--wait-limit SECONDS] [--live] [--build] [--report PATH] -- ARGV...
    verify-slot report [--hours N]

A verify run is heavy, and several runs may start on one host at once. `run` admits at most
the host's declared count of them at a time: it takes one slot, runs `ARGV` with this
process's stdin, stdout, stderr, working directory and environment, and gives the slot back
when the command ends. Wrap each local verification command in it.

Slots. They are the files `slot-0.lock` .. `slot-<count-1>.lock` in one directory that
belongs to the host, never to an account: `DEFAULT_SLOT_DIR` (`/tmp/agent-verify-slots`), or
the directory named by the environment variable `VERIFY_SLOT_DIR` when it is set (a seam for
tests and for a host that keeps its slots elsewhere). The directory is made with mode 1777
and each lock file with mode 0666, so every local account takes its slots from the same
files. A slot is held by an exclusive `flock` on its file, taken by this process and never
passed to the command (the descriptor is not inheritable and the child starts with
`close_fds`). The kernel drops the lock when this process ends, whatever the cause, so a
holder killed by SIGKILL gives its slot back even while its command survives (D3); nothing is
recorded in the slot file beyond the holder's description and nothing goes stale. A live holder
is never preempted: a waiter takes a slot only once its holder has ended. Waiters poll every
`POLL_SECONDS` and are served in arrival order, every live waiter before every ordinary one (see
`--live` and Queue).

`--build` (issue 2447) makes the run a heavy start: before it joins the verify queue it takes one of the
host's build slots (`build_slot`, ADR-delivery-042), or uses the one its process inherited from an engine's heavy step or
another holder, and keeps it while the command runs. The wait for a build slot counts against the
same `--wait-limit` and into the run's history entry and `--report`; when none comes free the run prints `NO_SLOT_LINE`,
exits 75 and runs nothing, and a signal during the wait ends the run as one during the verify queue does. A command the
host declares short (ADR-delivery-024) takes no build slot, and a `--live` run is next for one, as for a verify slot
(ADR-delivery-016). A host that
declares no `build_slots` has no build bound, so `--build` changes nothing there. A run without `--build`, such as
a CI runner job, takes no build slot, so a run that holds one while it waits for
its CI cannot deadlock against that job. The engine's verify step holds a slot as a heavy step, around its own process only, and a nested
`--build` run inherits that step's slot, not a whole-walk one. A hand-started trial is wrapped as `verify-slot run --build -- <argv>`.

The memory budget (issue 2638, ADR-delivery-051). On a host whose declaration states `memory_budget_gib`, a long-lane run of any account but a
`_github-runner-*` one is admitted by the pool of `build_slot`, whether or not `--build` was given: it takes its kind's
charge through `build_slot.hold` once, then one of its repository's locks as below, and takes no verify slot and no
`verify_memory` wait, so it is counted in no verify slot count. The run's sampler (`verify_tree.TreePeak`) publishes each tree reading as the `used` of the claim of the
pool slot the run took (`build_slot.publish_use`), never of an inherited slot, and a run with no pool slot publishes nothing. A `_github-runner-*` run keeps the `verify_slots` count and
the `verify_memory` gate (that count then holds only CI runs, so CI never queues behind a session) and takes no build slot,
`--build` or not, so a CI job never waits on the sessions that wait for it. The repository lock is shared by both paths, so a
repository's limit holds across them. The short lane and a host without the member are unchanged.

`--live` (issue 1434) marks a live-fault run, which waits ahead of every ordinary run and
never stops one in progress. While it waits it holds a shared `flock` on the marker file
`LIVE_MARKER` (`live-waiting.lock`) in the slot directory, created with mode 0666 like a slot
file so every account can lock it; it is not a slot and no slot count includes it. The live
run registers with a non-blocking lock retried every `REGISTER_RETRY_SECONDS` inside its
timed, signal-aware wait, so a process that stalls while probing the marker delays neither
`--wait-limit` nor a signal. The run drops the marker once it holds a slot or ends for any
other reason, and the kernel drops it when the waiter dies, so a SIGKILLed live waiter frees
the ordinary runs at once. An ordinary run that took a slot checks the marker last and, while
any live waiter holds it, gives the slot back and waits: it prints `DEFERRING_LINE` once
instead of `WAITING_LINE`. A slot that a live run did not yet hold is thereby left to the live
waiter, and a run in progress is never preempted.

The check is an exclusive non-blocking probe of the marker, which another ordinary run's
probe would also fail, so ordinary probes take turns: each holds an exclusive `flock` on the
guard file `LIVE_PROBE` (`live-probe.lock`, also mode 0666) around its probe, and a live run
never takes it. A probe that finds the guard taken retries for up to `PROBE_SECONDS`; a probe
that still cannot take it gives its slot back and waits one poll without deferring. A marker
or guard that cannot be opened, for example a directory in its place, is a setup error (exit
2) and the slot just taken is closed.

Admission counts every live holder, in whichever slot file. A run that took a slot checks
that the holders of all `slot-*.lock` files, itself included, number at most the declared
count, and gives its slot back and waits otherwise. A count lowered while a higher-numbered
slot is still held therefore never admits a run beside that holder.

Repositories. `verify-slot run` admits at most a repository's declared number of holders at
once (`verify_repository_slots`, 1 for a repository the declaration does not name), since
two suites of one project may share resources such as a single test database. The
repository is the `origin` remote of the working directory, normalized to `owner/repo` and
lowercased (a remote it cannot normalize is kept whole, minus any `user:password@` after its scheme);
a run outside a repository, or in one without `origin`, is its own group and is excluded by no other
run. A holder takes an exclusive non-blocking `flock` on one of its repository's `repository_lock_paths`,
never past the slot count (`GROUP_LOCK` names the first),
in the slot directory only after it took its slot and passed the count recheck, and gives the
slot back and waits while another holder has each. The lock is taken after the slot so a
waiter holds neither and a live waiter still goes first (ADR-delivery-016 D6): ordinary
runs of other repositories defer to a live run only while its repository is under the limit:
a live waiter that its repository holds back holds no marker and gets no priority. Live runs
take the repository lock like ordinary ones. The lock file is not a slot file and no count
includes it, and it is held like a slot (a descriptor the command does not inherit), so a
SIGKILLed holder frees its repository at once.

Queue (ADR-delivery-022). A waiter joins by creating a numbered ticket file in the slot
directory under `queue.lock` (see `agent_tools.delivery.verify_queue`) and holds an exclusive
`flock` on it while it waits, so a SIGKILLed waiter leaves the queue at once. A holder writes
its repository and command into its slot file, which is how a waiter counts the holders of each
repository. Free slots go one at a time, in service order (live waiters, then ticket number),
to the waiters whose repository holds fewer slots than the limit in their own ticket; only the
first admitted waiter takes a slot, so no later waiter takes one before it. A waiter that its
repository holds back keeps its place and blocks no one. An ordinary run still probes the live
marker when it takes a slot, so it defers to a waiting live run of an older `verify-slot`; while
a live ticket is queued the marker is not probed, since the queue already serves live waiters first
and a queued live waiter that its repository holds back may hold the marker until its next poll.
A run that reaches `--wait-limit` keeps its ticket reserved, unlocked and holding back no
waiter; the same argv in the same working directory takes the place back while the reservation is
under `RESUME_SECONDS` old or while a waiter that joined after it still waits. A run ended by a
signal or an error gives its ticket up.

Short lane. The `verify_short_lane` member of the host declaration lists, per repository, the
exact argv vectors of short commands and the count of short slots. A run whose repository and
whole argv match one runs in the short lane: it queues on `short-ticket-*.lock` tickets and
takes one of `short-slot-<i>.lock` (`verify_queue.slot_name`), so it never takes a long slot or
a long ticket and a long run never takes a short one. It takes no repository lock, so any number
of short runs of one repository may hold slots at once, and no marker: it neither registers one
nor defers to one. Within the lane free slots go to the first waiters in service order, live
waiters first, then ticket number. Any other run, including the same argv in another repository,
takes the long lane as before.

Prepare (issue 2642). A short command's entry in the declaration may carry a `prepare` argv, which builds what the
command needs before the command's bound starts. Before the run joins the short queue, `run` runs the prepare in the
working directory with this process's stdin, stdout and stderr, no bound, no verify slot and no history entry, in the
build slot this run holds or inherited (the command's own rule: its build_slot.hold starts at once and takes no claim). A
signal during it is forwarded to it and ends the run with `128 + signal`; a prepare that cannot start ends the run
with 127 and the cannot-start line; a prepare that exits non-zero makes the run print `PREPARE_FAILED_LINE` (its argv
and its code) and exit with that code, and the command never starts. A bounded child's environment has
`VERIFY_SLOT_BOUND_SECONDS` (`BOUND_ENV`) set to its bound, and an unbounded child's has it removed.

Doing log (issue 2642). A short command that has a bound gets a per-run doing log: an append-only file of
JSON lines (`agent_tools.delivery.bound_doing`) in the slot directory, created when the child starts (`O_EXCL`,
`O_NOFOLLOW`, mode 0600, named `doing-<pid>-<start microseconds>.jsonl`) and named in `VERIFY_SLOT_DOING` in the
child's environment. A program the command runs notes its member, a lock it waits on or a build it runs in it. A
file that cannot be made leaves the variable unset. An unbounded child's environment has `VERIFY_SLOT_DOING`
removed. At the bound the run reads the file before it signals the group and prints `SHORT_DOING_LINE` after
`SHORT_BOUND_LINE`: the last member and the lock still waited on or the build still running, or that nothing was
recorded. `--report` then carries the same fold as `"doing"` (`member`, `lock` and `build`, each a string or null).
The run also writes the fold to its history line, in `at_bound` (issue 2716): `seconds` (the bound), `member`, `lock`
and `build`, and `last_output`, the last non-empty line the command wrote to stdout or stderr, cut to 200 characters,
null when it wrote none. To know it, a bounded child's stdout and stderr that are not terminals go through pipes that
`agent_tools.delivery.output_tail` relays, byte for byte, to this process's own stdout and stderr in daemon threads; a
stream that is a terminal is inherited as before and gives no line. The group is reaped and the relays joined (a short
timeout) before the line is made, and a run that ends within its bound joins them too, so it loses no output. A run
that passes has no `at_bound`.
`at_bound` also names the machine at the bound (`agent_tools.delivery.bound_state`): `load_1min`, the 1-minute load;
`disk_read_bytes_per_second` and `disk_write_bytes_per_second`, the disk rates over the last `DISK_WINDOW_SECONDS` of the
run (or since the child started, for a shorter bound), each null when either of its two counter readings is missing;
`held_slots`, `[{"slot": "verify-long" | "verify-short" | "build", "kind"}]` of every slot held then, the run's own
included, the build slots counted by the host's declaration (none read without one), null when unreadable; and
`switch_on`, whether a process holds the build slots' activation marker (the console's switch-on does through its
platform rebuild; a hand `just switch` does not). The first counters reading is taken in `_wait_bounded` at the later of
the child's start and `DISK_WINDOW_SECONDS` before the bound, so a run that ends sooner pays for none and is held in
memory for the one run; the second, `held_slots` and `switch_on` are read right after the doing log and before the group
is signalled, each reader with a short timeout. `VERIFY_SLOT_MACHINE`, a program that prints `{"load_1min",
"read_bytes", "written_bytes"}`, replaces the load and disk readers, a test seam beside `VERIFY_SLOT_FOOTPRINT`. None of
it changes the bound, the exit code or the lines printed.
The file is removed when the run ends; a run killed by SIGKILL leaves it, and since its name carries the pid and the
start time no later run reads it.

Memory. When the host declares `verify_memory` (`agent_tools.delivery.host_admission`), a long-lane
run that is first in line also waits for memory before it tries a slot. It reads the memory floor's
record (`agent_tools.hosts.memory_floor`) and starts only on a usable, fresh reading whose
`available_bytes` is at least `floor_bytes` plus the repository's run bound in GiB (its
`repository_run_gib` entry, else `default_run_gib`). A reading is fresh when its `available_at`, the
time memory was last read, is at most `MEMORY_STALE_SECONDS` (60) old; the record's `at` is not
consulted, because it moves on a failed read too. A record that is absent, unreadable, malformed,
stamped after the current time (the clock stepped back) or stale makes the run wait, never start (fail closed). A reading cannot show a run admitted after it was
sampled, so each run holding a slot that took it at or after the reading's `available_at` counts its
bound as already used (its slot file records the time and the bound): one reading with room for one
run admits one run, and the next waits for a newer reading or for that run to finish. The wait keeps the run's place, so the runs
behind it wait too; it is bounded by `--wait-limit` like any other wait, and the slot count stays
the upper bound. A short-lane run and a host without `verify_memory` never wait for memory.

History. Every run that got past setup appends one line to `history.jsonl` in the slot directory
(see `agent_tools.delivery.verify_history`), after it gave its slot and repository lock back:
a run that took a slot, one that reached `--wait-limit` and one signalled while it waited. A run
that held no slot records `held_seconds: null`. The line's `place` is the place the run joined the
queue at, the place it took back for a resumed request, or null when it never joined. Its `lane` is
`long` or `short`, the lane the run queued in (`build-slot` is the lane of `build-slot run`'s lines). Its `owner` is
`CLAUDE_CODE_SESSION_ID` when set and non-empty, else null. Its `kind` is the repository and the argv's normalized command
and its `ci` is true only for a run under a `_github-runner-*` account (`verify_history.job_kind`, `is_ci_account`, issue 2638). Its `head` and `tree` are the commit and
tree of the working directory's repository when the command started (null outside one),
each read with every git call bounded by `GIT_TIMEOUT_SECONDS` while the slot is held, so a stalled
git filter leaves both null instead of holding the slot. Its `command_digest` is the SHA-256 of the
whole argv, the working directory relative to the repository root and the non-empty
`VERIFIED_TREE_BASE` and `VERIFIED_TREE_MEMBERS` of the run, and `started_micros` the start in whole microseconds since the epoch.
Its `tree_peak_bytes` and `tree_peak_at`
are the largest footprint of the command's whole process tree and the time it was read, measured
while the command ran by `agent_tools.delivery.verify_tree` (both null when nothing was read, as
when the command never started, the run was shorter than the first read at 5 s or the host has no `footprint`);
`VERIFY_SLOT_FOOTPRINT` names another footprint program beside `VERIFY_SLOT_DIR`, a test seam.
One sampler reads a tree: the run exports `AGENT_TREE_SAMPLED=<its pid>` to its command, and a run whose environment
carries that variable naming a live pid starts no sampler, as an outer run's already reads its tree; it writes null
peak keys and `tree_peak_outer` true (false otherwise, and in `--report` too). A dead pid is ignored and the run samples.
A short run that had a declared prepare (see Prepare) that ended 0 also carries `prepare_started`, the UTC instant the
prepare began (as `started`), and `prepare_seconds`, its run time to one decimal, timed on the monotonic clock around
`_prepare`, on a run that passed and on one ended at its bound alike; a run with no prepare has neither key, nor does a
line of an older generation, and a prepare that failed or was signalled records no line at all.
A short run ended at its bound also carries `at_bound` (see Doing log); a run that passed, and an older line, has none.
A setup or usage error records nothing.
A failed append prints `HISTORY_FAILED_LINE` once and leaves the exit code alone. `--report PATH`
writes the run's history entry, the same JSON object as its `history.jsonl` line, to PATH, plus
`"bound_seconds"` (the bound it was ended at) when a short command reached its bound and was ended, so a
caller tells that end from a command that exited 124 itself, and `"doing"` (the doing log's fold, see Doing log) then. A caller
reads it to learn the run's wait and hold, and a path that cannot be written is reported and changes nothing.

Report. `verify-slot report [--hours N]` reads `history.jsonl` and prints one stdout line per
repository and runner whose runs started in the last N hours (`DEFAULT_REPORT_HOURS`, 24; a positive
integer): the runs, the median, 90th percentile and total of the hold, and the median and 90th
percentile of the wait, in whole seconds (`agent_tools.delivery.verify_history` has the exact
line). A repository's `build-slot` runs (lane `build-slot`, written by `build-slot run`) and its
`verify-slot` runs (lane `long`, `short` or none) are two lines, each labelled `runner=<runner>`. A
`verify-slot` line whose hold median is strictly above the `verify_budget_seconds` member of the
host declaration is marked ` over budget <budget>s`; with no declaration file or no such member
nothing is marked. A line of the history that cannot be read is skipped, and `REPORT_SKIPPED_LINE`
goes once to stderr when any was. The report creates no file and no directory, and an absent
history prints nothing. It exits 0, or 2 for a usage error (`--`, a bad `--hours`), an invalid
declaration or a history that cannot be read.

Count (D1). It is the `verify_slots` member of the host declaration
(`agent_tools.delivery.host_admission`), `DEFAULT_VERIFY_SLOTS` (1) when the declaration
file is absent; a repository's limit is its `verify_repository_slots` member. A declaration
entry that exists and is invalid, or is not a file, is a setup error: nothing runs. `HOME`
locates the declaration, so an unset or empty `HOME` is a setup error too.

`--wait-limit SECONDS` (a positive integer) bounds the wait for a slot; without it the wait
has no limit. The limit is checked before each further try, so a slot freed after it is not
taken.

stderr lines of its own (stdout is the command's alone). A run that finds every slot taken
prints `WAITING_LINE` once when it starts to wait; an ordinary run that gave a slot back to a
live waiter prints `DEFERRING_LINE` once; a run that gave a slot back because another holder
has its repository prints `SAME_REPOSITORY_LINE` once; one that waits behind earlier waiters
prints `QUEUED_LINE` once; one that waits for memory prints `MEMORY_LINE` once, or
`MEMORY_UNREAD_LINE` once when the reading cannot be used. A waiter follows its reason line with `PLACE_LINE`, its place in line
and the slots' holders, and prints it again whenever either changes. A run that waited and then
took a slot prints `WAITED_LINE` once, before the command starts. A run that took a slot at once
prints nothing of its own. A run that reaches `--wait-limit` prints `NO_SLOT_LINE` and runs
nothing. A short command still running at its bound prints `SHORT_BOUND_LINE` once, then `SHORT_DOING_LINE`. A command
that cannot start prints `verify-slot: cannot start <argv0>: <error>`. A run
whose history line cannot be appended prints `HISTORY_FAILED_LINE` once.

Exit codes (D8). The command's own code when it ran; a command ended by signal `s` gives
`128 + s`. 2 for a usage or setup error (no `--`, no command after it, a bad `--wait-limit`,
an unset or empty `HOME`, an invalid declaration, a slot directory that cannot be made),
with nothing run. 75 (`NO_SLOT_EXIT`) when no slot came free within `--wait-limit`, with
nothing run and its place in line reserved. 124 (`BOUND_EXIT`) when a short command was still
running at its lane's bound and was ended (see Signals). 127 when the command cannot start; the
slot is freed.

Signals. SIGTERM, SIGHUP and SIGINT are handled. While the command runs, the signal is
forwarded to it and the exit code is `128 + signal` once it has ended (SIGTERM gives 143); a
short command runs in its own process group and the signal goes to the whole group. A short
command still running its bound after it started (its own `bound_seconds` when its entry in the
declaration carries one, else the lane's) has its group sent SIGTERM and, once
`SHORT_GRACE_SECONDS` have passed with a member left, SIGKILL; the slot is given back only
after the group is gone, and a signal received meanwhile still gives `128 + signal`. The group
is told before the bound line is written, and a stderr that cannot be written changes neither.
A forwarded signal gets the same wait and KILL for a member that ignores it; a long command
that ignores it for `SHORT_GRACE_SECONDS` is sent SIGKILL by pid (its descendants are out of reach). When stdin is a
terminal this run holds in the foreground, the short command's group takes the foreground and
this run takes it back when the command ends. A `bound_seconds` above `threading.TIMEOUT_MAX`
is an invalid declaration.
While waiting for a slot, the signal ends the wait with `128 + signal` and nothing runs.
The slot is released on every outcome. SIGKILL cannot be forwarded: the command goes on
running, and the slot is free as soon as this process is gone.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import shlex
import signal
import stat
import subprocess
import sys
import time

from agent_tools.delivery import (
    bound_doing, bound_state, host_admission, output_tail, verify_history, verify_queue, verify_tree,
)
from agent_tools.hosts import build_slot
from agent_tools.project_contract.derived_values import normalize_remote_url
from agent_tools.verification import verified_tree

CREDENTIALS = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/@]*@")
NO_ROOM_LINE = "verify-slot: no room in the memory budget of this host came free within {limit}s; nothing ran"
NO_SLOT_LINE ="verify-slot: no verify slot came free within {limit}s; nothing ran"
BUILD_WAITING_LINE = "verify-slot: all {count} build slots of this host are taken; waiting"
WAITING_LINE = "verify-slot: all {count} verify slots of this host are taken; waiting"
WAITED_LINE = "verify-slot: waited {seconds:.1f}s for a verify slot"
DEFERRING_LINE = "verify-slot: a live-fault verify run is waiting for a slot; this run waits behind it"
SAME_REPOSITORY_LINE = "verify-slot: a verify run of this repository holds a verify slot; waiting"
PLACE_LINE = "verify-slot: this run is number {place} in line for a verify slot; now running: {holders}"
QUEUED_LINE = "verify-slot: earlier verify runs are waiting for a slot; this run waits its turn"
MEMORY_LINE = ("verify-slot: available memory {available:.1f} GiB is under the {floor:.1f} GiB floor "
               "plus this repository's {bound} GiB run bound; waiting")
MEMORY_UNREAD_LINE = "verify-slot: available memory is unread ({why}); waiting"
MEMORY_STALE_SECONDS = 60
GIB = 1 << 30
HISTORY_FAILED_LINE = "verify-slot: cannot record this run in {path}: {error}"
REPORT_FAILED_LINE = "verify-slot: cannot write the report {path}: {error}"
REPORT_SKIPPED_LINE = "verify-slot: skipped {count} unreadable lines of {path}"
GIT_TIMEOUT_SECONDS = 10
LIVE_MARKER = "live-waiting.lock"
LIVE_PROBE = "live-probe.lock"
NO_SLOT_EXIT = 75
DEFAULT_REPORT_HOURS = 24
POLL_SECONDS = 0.2
REGISTER_RETRY_SECONDS = 0.005
PROBE_RETRY_SECONDS = 0.005
PROBE_SECONDS = 1.0
DEFAULT_SLOT_DIR = "/tmp/agent-verify-slots"
SLOT_DIR_ENV = "VERIFY_SLOT_DIR"
OWNER_ENV = "CLAUDE_CODE_SESSION_ID"
USAGE_EXIT = 2
CANNOT_START_EXIT = 127
SHORT_BOUND_LINE = "verify-slot: this short command ran past its {bound}s bound and was ended"
SHORT_DOING_LINE = "verify-slot: at the bound it was doing: {doing}"
PREPARE_FAILED_LINE = "verify-slot: the prepare {argv} failed with exit {code}"
BOUND_ENV = "VERIFY_SLOT_BOUND_SECONDS"
BOUND_EXIT = 124
SHORT_GRACE_SECONDS = 5.0
DISK_WINDOW_SECONDS = 5.0  # the disk rates at the bound are those of at most this many last seconds

_open_slot = verify_queue.open_shared
_held = verify_queue.held
GROUP_LOCK = verify_queue.GROUP_LOCK
group_lock_name = verify_queue.group_lock_name

_WAIT_LINES = {"taken": WAITING_LINE, "deferred": DEFERRING_LINE,
               "same_repository": SAME_REPOSITORY_LINE, "queued": QUEUED_LINE}
_HANDLED_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


class SlotError(Exception):
    """A usage or setup error; the command exits 2 and runs nothing."""


def _declaration() -> dict | None:
    """The validated host declaration, None when the file is absent; an invalid one is a `SlotError`."""
    try:
        return host_admission.load_optional_declaration()
    except host_admission.DeclarationError as error:
        raise SlotError(f"the host declaration is invalid: {error}") from None


def _limits(declaration: dict | None, group: str | None) -> tuple[int, int]:
    """`declaration`'s verify slot count and `group`'s repository limit, capped at the count; defaults without one."""
    if declaration is None:
        return host_admission.DEFAULT_VERIFY_SLOTS, host_admission.DEFAULT_REPOSITORY_VERIFY_SLOTS
    limit = (host_admission.DEFAULT_REPOSITORY_VERIFY_SLOTS if group is None
             else host_admission.repository_verify_slots(declaration, group))
    count = host_admission.verify_slots(declaration)
    return count, min(limit, count)


def host_limits(group: str | None) -> tuple[int, int]:
    """The declared verify slot count and `group`'s repository limit, capped at the count; defaults without one."""
    return _limits(_declaration(), group)


def slot_count() -> int:
    """The declared verify slot count, `DEFAULT_VERIFY_SLOTS` when no declaration exists."""
    return host_limits(None)[0]


def slot_dir() -> Path:
    """The host's slot directory: `$VERIFY_SLOT_DIR` when set, else `DEFAULT_SLOT_DIR`."""
    return Path(os.environ.get(SLOT_DIR_ENV) or DEFAULT_SLOT_DIR)


def prepare_dir(directory: Path) -> None:
    """Make the shared slot directory (sticky, world-writable) and refuse a non-directory."""
    directory.parent.mkdir(parents=True, exist_ok=True)
    old = os.umask(0)
    try:
        os.mkdir(directory, 0o1777)
    except FileExistsError:
        pass
    finally:
        os.umask(old)
    status = os.lstat(directory)
    if not stat.S_ISDIR(status.st_mode):
        raise SlotError(f"{directory} is not a directory")
    if status.st_uid == os.getuid() and stat.S_IMODE(status.st_mode) != 0o1777:
        os.chmod(directory, 0o1777)


def repository_group(cwd: Path) -> str | None:
    """The repository `cwd` belongs to: its normalized, lowercased `origin` remote, else None."""
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), "remote", "get-url", "origin"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    url = result.stdout.strip()
    if result.returncode != 0 or not url:
        return None
    return (normalize_remote_url(url) or CREDENTIALS.sub(r"\1", url)).lower()


def repository_revision(cwd: Path) -> tuple[str | None, str | None, str | None]:
    """The (HEAD commit, tree, `cwd` relative to the repository root) of `cwd`'s repository.

    (None, None, None) outside a repository or when unreadable; the directory is "" at the root."""
    try:  # bytes, not text: a repository path need not be UTF-8, and a decoding error must not stop the command
        head = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--verify", "HEAD"], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
        root = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel", "--show-prefix"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
        if head.returncode != 0 or root.returncode != 0:
            return None, None, None
        top, _, prefix = os.fsdecode(root.stdout).rstrip("\n").partition("\n")
        return os.fsdecode(head.stdout).strip(), verified_tree.current_tree(
            Path(top), timeout=GIT_TIMEOUT_SECONDS), prefix.rstrip("/")
    except (OSError, subprocess.TimeoutExpired, verified_tree.VerifiedTreeError):
        return None, None, None


def _say(line: str) -> None:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


class _Run:
    """One run's signal state: the signal received so far and the child to forward it to."""

    def __init__(self) -> None:
        self.received: int | None = None
        self.child: subprocess.Popen | None = None
        self.grouped = False
        self.tree: tuple[int | None, str | None] = (None, None)
        self.tree_outer = False  # an outer run's sampler reads the child's tree, so this run started none
        self.bound_ended: int | None = None  # the bound a short command reached and was ended at
        self.doing_path: str | None = None  # the bounded child's doing log, removed when the run ends
        self.doing: dict[str, str | None] | None = None  # its fold, read at the bound before the group is signalled
        self.relay: output_tail.Relay | None = None  # relays the bounded child's non-terminal output, keeping its last line
        self.at_bound: dict | None = None  # what the run knew at the bound, written to its history line
        self.first_reading: bound_state.Reading | None = None  # the disk counters read a few seconds before the bound

    def handle(self, signum: int, _frame: object) -> None:
        self.received = signum
        if self.child is not None:
            try:
                if self.grouped:
                    os.killpg(self.child.pid, signum)
                else:
                    self.child.send_signal(signum)
            except (OSError, ProcessLookupError):
                pass


def _live_waiting(directory: Path) -> bool | None:
    """Whether a live waiter holds the marker; `None` when another ordinary probe kept the guard.

    Ordinary probes take turns on the guard, so a probe never mistakes another probe's
    exclusive lock for a live waiter. An unopenable marker or guard raises `OSError`.
    """
    guard = _open_slot(directory / LIVE_PROBE)
    try:
        give_up = time.monotonic() + PROBE_SECONDS
        while True:
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= give_up:
                    return None
                time.sleep(PROBE_RETRY_SECONDS)
        try:
            marker = os.open(directory / LIVE_MARKER, os.O_RDWR)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(marker)
        return False
    finally:
        os.close(guard)


def _register_live(directory: Path) -> int | None:
    """The marker descriptor holding a shared lock, `None` while a probe holds it exclusively."""
    marker = _open_slot(directory / LIVE_MARKER)
    try:
        fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(marker)
        return None
    except BaseException:
        os.close(marker)
        raise
    return marker


def _holders_beside(directory: Path, own: Path, lane: str = verify_queue.LONG_LANE) -> int:
    """The live holders of every slot file of `lane` but `own`, whatever their index."""
    return sum(1 for path in verify_queue.slot_files(directory, lane) if path != own and _held(path))


def _take_repository(directory: Path, group: str, repository_limit: int, count: int) -> int | None:
    """The first repository lock of `group` this process gets without blocking, else None."""
    for path in verify_queue.repository_lock_paths(directory, group, repository_limit, count):
        descriptor = _open_slot(path)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            continue
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor
    return None


def _try_slots(directory: Path, count: int, live: bool, group: str | None, repository_limit: int,
               probe_marker: bool = True,
               lane: str = verify_queue.LONG_LANE) -> tuple[tuple[int, int | None] | None, str | None]:
    """`((slot, group lock or None), None)` on a slot kept, else `(None, reason)` with nothing taken.

    A slot file that cannot be opened counts as taken, as it does for every holder count. A taken
    slot is kept only while the holders of all slot files, this one included, number at most
    `count`: a count lowered beneath a still-held higher slot is honoured (`taken`). Then, when
    `group` is set, it also takes one of the repository's first `repository_limit` locks, never
    past `count`, and gives the slot back while every one is held (`same_repository`). An ordinary
    run lastly gives both back while a live waiter holds the marker (`deferred`); a live run skips
    that check, and so does a caller that passes `probe_marker=False`. The slot files are `lane`'s.
    """
    for index in range(count):
        path = directory / verify_queue.slot_name(lane, index)
        try:
            descriptor = _open_slot(path)
        except OSError:
            continue
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            continue
        except BaseException:
            os.close(descriptor)
            raise
        if 1 + _holders_beside(directory, path, lane) > count:
            os.close(descriptor)
            return None, "taken"
        held_group = None
        if group is not None:
            try:
                held_group = _take_repository(directory, group, repository_limit, count)
            except BaseException:
                os.close(descriptor)
                raise
            if held_group is None:
                os.close(descriptor)
                return None, "same_repository"
        if not live and probe_marker:
            try:
                waiting = _live_waiting(directory)
            except BaseException:
                _close_all(descriptor, held_group)
                raise
            if waiting is not False:
                _close_all(descriptor, held_group)
                return None, "deferred" if waiting is True else "taken"
        return (descriptor, held_group), None
    return None, "taken"


def _wait_repository(directory: Path, group: str, repository_limit: int, count: int, wait_limit: float | None,
                     run: _Run, shown: int | None) -> tuple[int | None, int | None]:
    """`(lock, None)` once one of `group`'s repository locks is taken, else `(None, exit code)` with nothing taken.

    The pool path's wait for the lock a CI run takes in `_try_slots` (issue 2638), so the repository limit holds across both
    paths; it polls, a signal ends it as `128 + signal` and `wait_limit` ends it as `NO_SLOT_EXIT`."""
    start = time.monotonic()
    said = False
    while True:
        if run.received is not None:
            return None, 128 + run.received
        descriptor = _take_repository(directory, group, repository_limit, count)
        if descriptor is not None:
            return descriptor, None
        if not said:
            said = True
            _say(SAME_REPOSITORY_LINE)
        if wait_limit is not None and time.monotonic() - start >= wait_limit:
            _say(NO_SLOT_LINE.format(limit=shown))
            return None, NO_SLOT_EXIT
        time.sleep(_bounded(POLL_SECONDS, start, wait_limit))


def _close_all(*descriptors: int | None) -> None:
    for descriptor in descriptors:
        if descriptor is not None:
            os.close(descriptor)


def _bounded(pause: float, start: float, wait_limit: float | None) -> float:
    if wait_limit is None:
        return pause
    return max(0.0, min(pause, start + wait_limit - time.monotonic()))


@dataclass
class MemoryRule:
    """The floor record and the GiB one run of this repository needs beyond the floor.

    `wait` is the last `memory_wait` result `_decide` stored, for `_acquire` to print.
    """

    record: Path
    run_gib: int
    wait: tuple | None = field(default=None, compare=False)


def memory_wait(rule: MemoryRule, now: float, holders: Sequence[verify_queue.Holder] = ()) -> tuple | None:
    """None when the floor record shows room for one run, else `("short", available_gib, floor_gib)`
    or `("unread", why)`, `why` being missing, unreadable, malformed, future or stale (by `available_at`).
    The run bounds of the `holders` admitted at or after `available_at` come off `available_gib`.
    """
    try:
        text = rule.record.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ("unread", "missing")
    except (OSError, UnicodeDecodeError):
        return ("unread", "unreadable")
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return ("unread", "unreadable")
    if not isinstance(value, dict):
        return ("unread", "malformed")
    floor, available, stamp = (value.get(name) for name in ("floor_bytes", "available_bytes", "available_at"))
    if type(floor) is not int or type(available) is not int or not isinstance(stamp, str):
        return ("unread", "malformed")
    try:
        read_at = datetime.fromisoformat(stamp)
    except ValueError:
        return ("unread", "malformed")
    if read_at.tzinfo is None or read_at.utcoffset() is None:
        return ("unread", "malformed")
    sampled = read_at.timestamp()
    if sampled > now:
        # The floor stamps whole seconds below the time it read, so a stamp ahead of the clock means the
        # clock stepped back: no run admitted before the stamp could be told from the reading, so wait.
        return ("unread", "future")
    if now - sampled > MEMORY_STALE_SECONDS:
        return ("unread", "stale")
    available -= sum(holder.run_gib * GIB for holder in holders
                     if holder.run_gib is not None and holder.at is not None and holder.at >= sampled)
    if available >= floor + rule.run_gib * GIB:
        return None
    return ("short", available / GIB, floor / GIB)


def _decide(directory: Path, count: int, live: bool, group: str | None, key: str, command: str,
            ticket: verify_queue.Ticket | None, limit: int, lane: str = verify_queue.LONG_LANE,
            memory: MemoryRule | None = None) -> tuple:
    """One decision under the queue lock: `(ticket, held, reason, eligible, place, holders)`.
    `held` is the slot taken, `reason` why the run waits (None while it waits for an earlier admitted
    waiter; `memory` and `memory_unread` leave their detail in `memory.wait`) and `eligible` whether
    its repository is under the limit.
    """
    short = lane == verify_queue.SHORT_LANE
    if ticket is None:
        ticket = verify_queue.join(directory, key, live, group, time.time(), limit=limit, lane=lane)
    queue = verify_queue.waiters(directory, ticket, time.time())
    holders = verify_queue.read_holders(directory, lane)
    free = max(0, count - len(holders))
    if short:
        admitted, eligible = verify_queue.short_admitted(queue, free), True
    else:
        counts = verify_queue.holder_counts(
            directory, holders, {waiter.repository for waiter in queue if waiter.repository})
        admitted = verify_queue.admitted(queue, counts, free)
        eligible = group is None or counts.get(group, 0) < ticket.limit
    place = verify_queue.place(queue, ticket.seq)
    reason = None
    if admitted and admitted[0].seq == ticket.seq:
        # A live waiter in the queue is ordered ahead by `admitted`, and one held back by its
        # repository may still hold a marker it drops only at its next poll, so the marker speaks
        # only for a live waiter of an older `verify-slot`, which no ticket shows.
        if not short and memory is not None:
            memory.wait = memory_wait(memory, time.time(), holders)
            if memory.wait is not None:
                reason = "memory" if memory.wait[0] == "short" else "memory_unread"
                return ticket, None, reason, eligible, place, holders
        if short:
            held, reason = _try_slots(directory, count, live, None, ticket.limit,
                                      probe_marker=False, lane=lane)
        else:
            held, reason = _try_slots(directory, count, live, group, ticket.limit,
                                      probe_marker=not any(waiter.live for waiter in queue))
        if held is not None:
            try:
                gated = memory is not None and not short
                verify_queue.record_holder(held[0], group, command,
                                           (time.time(), memory.run_gib) if gated else None)
            except BaseException:
                _close_all(*held)
                raise
            verify_queue.leave(ticket)
            return None, held, None, eligible, place, holders
    elif not any(waiter.seq == ticket.seq for waiter in admitted):
        reason = "same_repository" if not eligible else "taken" if free == 0 else "queued"
    elif memory is not None and not short:
        reason = "queued"  # behind the first admitted run, which may be waiting for memory
    return ticket, None, reason, eligible, place, holders


def _acquire(directory: Path, count: int, wait_limit: float | None, run: _Run, live: bool,
             group: str | None, key: str, command: str, limit: int,
             lane: str = verify_queue.LONG_LANE,
             memory: MemoryRule | None = None, shown: int | None = None
             ) -> tuple[tuple[int, int | None] | None, int | None, int | None]:
    """`(held, None, place)` on a taken slot, else `(None, exit code, place)` with nothing to run.

    `place` is where the run joined the queue, None if it never did. A live long-lane run holds the
    marker while it waits under the limit; a run leaving without a slot gives its ticket up.
    """
    marker = None
    ticket = None
    joined_place = None
    try:
        start = time.monotonic()
        waiting = contended = False
        eligible = True
        said: set[str] = set()
        last_place = None
        while True:
            if run.received is not None:
                return None, 128 + run.received, joined_place
            registering = live and lane == verify_queue.LONG_LANE and marker is None and eligible
            if ((waiting or contended or registering) and wait_limit is not None
                    and time.monotonic() - start >= wait_limit):
                _say(NO_SLOT_LINE.format(limit=wait_limit if shown is None else shown))
                if ticket is not None:
                    reserved, ticket = ticket, None
                    verify_queue.reserve(reserved, time.time())
                return None, NO_SLOT_EXIT, joined_place
            if registering:
                marker = _register_live(directory)
                if marker is None:
                    contended = True
                    time.sleep(_bounded(REGISTER_RETRY_SECONDS, start, wait_limit))
                    continue
            lock = verify_queue.lock_queue(directory)
            if lock is None:
                contended = True
                time.sleep(_bounded(REGISTER_RETRY_SECONDS, start, wait_limit))
                continue
            try:
                ticket, held, reason, eligible, place, holders = _decide(
                    directory, count, live, group, key, command, ticket, limit, lane, memory)
                if joined_place is None:
                    joined_place = place
                if marker is not None and not eligible and held is None:
                    os.close(marker)
                    marker = None
            finally:
                os.close(lock)
            if held is not None:
                if waiting:
                    _say(WAITED_LINE.format(seconds=time.monotonic() - start))
                return held, None, joined_place
            if reason is None:
                contended = True
            else:
                waiting = True
                if reason not in said:
                    said.add(reason)
                    if reason == "memory":
                        _say(MEMORY_LINE.format(
                            available=memory.wait[1], floor=memory.wait[2], bound=memory.run_gib))
                    elif reason == "memory_unread":
                        _say(MEMORY_UNREAD_LINE.format(why=memory.wait[1]))
                    else:
                        _say(_WAIT_LINES[reason].format(count=count))
            if waiting:
                text = (place, verify_queue.holders_text(holders))
                if text != last_place:
                    last_place = text
                    _say(PLACE_LINE.format(place=place, holders=text[1]))
            time.sleep(_bounded(POLL_SECONDS, start, wait_limit))
    finally:
        if marker is not None:
            os.close(marker)
        if ticket is not None:
            verify_queue.leave(ticket)


def _group_alive(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except (ProcessLookupError, PermissionError):  # macOS refuses a group of only zombies
        return False
    return True


def _kill_group(pid: int, signum: int) -> None:
    try:
        os.killpg(pid, signum)
    except (ProcessLookupError, OSError):
        pass


def _foreground(pgrp: int) -> None:
    """Make `pgrp` the foreground group of the terminal on stdin, whatever the signals say."""
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
    try:
        os.tcsetpgrp(0, pgrp)
    except OSError:
        pass
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


def _owns_terminal() -> bool:
    """Whether this process's group is the foreground group of the terminal on stdin."""
    try:
        return os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp()
    except OSError:
        return False


def _reap_group(child: subprocess.Popen) -> None:
    """Wait the grace for a short child's group to go, KILL what is left, then wait for it to go."""
    pid = child.pid
    grace_end = time.monotonic() + SHORT_GRACE_SECONDS
    while (child.poll() is None or _group_alive(pid)) and time.monotonic() < grace_end:
        time.sleep(0.05)
    _kill_group(pid, signal.SIGKILL)  # a member that outlived the leader and the grace
    try:
        child.wait(timeout=SHORT_GRACE_SECONDS)
    except subprocess.TimeoutExpired:  # the group refused both signals; end the leader itself, once
        try:
            child.kill()
        except OSError:
            pass
        try:
            child.wait(timeout=SHORT_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass  # nothing more can be signalled; the bound is still reported
    settled = time.monotonic() + 1.0
    while _group_alive(pid) and time.monotonic() < settled:
        time.sleep(0.05)


def _doing_text(doing: dict[str, str | None]) -> str:
    """The doing line's text for the fold `doing`."""
    parts = [f"member {doing['member']}" if doing["member"] else "",
             f"waiting on lock {doing['lock']}" if doing["lock"] else "",
             f"running build {doing['build']}" if doing["build"] else ""]
    return "; ".join(part for part in parts if part) or "nothing was recorded"


def _end_group(child: subprocess.Popen, bound: int, run: _Run) -> int:
    """End a short child's whole group past its bound; the doing log is read and the group told before the report."""
    run.bound_ended = bound
    run.doing = bound_doing.doing(run.doing_path) if run.doing_path else {"member": None, "lock": None, "build": None}
    reading = bound_state.counters()  # the machine at the bound, read before the group is told
    read_rate, write_rate = bound_state.rates(run.first_reading, reading)
    held = bound_state.held_slots(slot_dir(), build_slot.slot_dir(), _build_count())
    switch = bound_state.switch_on(build_slot.slot_dir())
    _kill_group(child.pid, signal.SIGTERM)
    try:
        _say(SHORT_BOUND_LINE.format(bound=bound))
        _say(SHORT_DOING_LINE.format(doing=_doing_text(run.doing)))
    except OSError:  # a caller that closed its stderr still gets the group ended and its slot held
        os.dup2(os.open(os.devnull, os.O_WRONLY), 2)  # the unwritten text must not fail the exit flush
    _reap_group(child)
    if run.relay is not None:
        run.relay.join()
    run.at_bound = {"seconds": bound, **run.doing,
                    "last_output": run.relay.last_output() if run.relay is not None else None,
                    "load_1min": reading.load_1min, "disk_read_bytes_per_second": read_rate,
                    "disk_write_bytes_per_second": write_rate, "held_slots": held, "switch_on": switch}
    return BOUND_EXIT


def _build_count() -> int | None:
    """The host's declared build slot count, `None` without a declaration or when it cannot be read."""
    try:
        return build_slot.declared()
    except Exception:  # a value that cannot be read costs the line that value and nothing else
        return None


def _wait_bounded(child: subprocess.Popen, bound: int, run: _Run) -> int:
    """The child's code, or `BOUND_EXIT` once it ran `bound` seconds and its group was ended."""
    end = time.monotonic() + bound
    first = max(time.monotonic(), end - DISK_WINDOW_SECONDS)  # the disk counters are read here, so a short run pays nothing
    while (remaining := end - time.monotonic()) > 0:
        try:
            if run.first_reading is None:
                return child.wait(timeout=max(0.0, min(remaining, first - time.monotonic())))
            return child.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            if run.first_reading is None and time.monotonic() >= first:
                run.first_reading = bound_state.counters()
    return _end_group(child, bound, run)


def _wait_forwarded(child: subprocess.Popen, run: _Run) -> int:
    """The long child's code; one that ignores a forwarded signal for `SHORT_GRACE_SECONDS` is killed by pid.
    The grace is shorter than a caller's own, so the command ends before the slot is given back even when
    the caller's signal to the whole group was refused."""
    deadline: float | None = None
    while True:
        try:
            return child.wait(timeout=0.1)
        except subprocess.TimeoutExpired:
            pass
        if run.received is None:
            continue
        if deadline is None:
            deadline = time.monotonic() + SHORT_GRACE_SECONDS
        elif time.monotonic() >= deadline:
            try:
                child.kill()
            except OSError:
                pass  # refused; nothing more can be signalled
            deadline = time.monotonic() + SHORT_GRACE_SECONDS


def _doing_file(directory: Path, run: _Run) -> None:
    """Make the bounded child's doing log in `directory`, never through a link; `run.doing_path` stays None when it cannot be."""
    path = directory / f"doing-{os.getpid()}-{time.time_ns() // 1000}.jsonl"
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    except OSError:
        return
    run.doing_path = str(path)


def _prepare(argv: list[str], run: _Run) -> int | None:
    """Run a short command's declared prepare to its end; `None` when it exited 0, else the code the run exits with."""
    if run.received is not None:
        return 128 + run.received
    # The prepare builds what the bounded command needs, so it sees neither the bound nor a doing log. It runs in the
    # build slot this run holds or inherited, as the command does (`_run_child`): its own build_slot.hold then finds the
    # slot inherited and takes no claim, where a prepare without the descriptor would queue behind the check's own charge.
    env = {name: value for name, value in build_slot.dotnet_off(os.environ).items() if name not in (BOUND_ENV, bound_doing.ENV)}
    try:
        child = subprocess.Popen(argv, env=env, pass_fds=build_slot.fds())
    except OSError as error:
        _say(f"verify-slot: cannot start {argv[0]}: {error}")
        return CANNOT_START_EXIT
    run.child = child
    if run.received is not None:  # a signal that arrived while the child was being created found no child
        run.handle(run.received, None)
    try:
        code = _wait_forwarded(child, run)
    finally:
        run.child = None
    if run.received is not None:
        return 128 + run.received
    code = 128 - code if code < 0 else code
    if code:
        _say(PREPARE_FAILED_LINE.format(argv=shlex.join(argv), code=code))
    return code or None


def _run_child(argv: list[str], run: _Run, bound: int | None = None, directory: Path | None = None,
               slot: build_slot.Slot | None = None) -> int:
    if run.received is not None:
        return 128 + run.received
    interactive = bound is not None and _owns_terminal()
    try:
        # The child inherits the build slot's descriptor, so the slot stays held while the command's work outlives this process.
        slots = build_slot.fds()
        env = build_slot.dotnet_off(os.environ)  # a .NET build leaves no server holding the slot
        env.pop(bound_doing.ENV, None)  # only a bounded child has a doing log, and it is this run's own
        env.pop(BOUND_ENV, None)
        if bound is not None:
            env[BOUND_ENV] = str(bound)
        if bound is not None and directory is not None:
            _doing_file(directory, run)
            if run.doing_path:
                env[bound_doing.ENV] = run.doing_path
        outer = verify_tree.outer_sampled(os.environ)
        if not outer:
            env = verify_tree.sampled_env(env, os.getpid())  # a run inside the command starts no sampler of its own
        if bound is None:
            child = subprocess.Popen(argv, pass_fds=slots, env=env)
        else:
            run.relay = output_tail.Relay()  # a stream that is not a terminal goes through it to the caller's own
            out, err = run.relay.streams()
            if interactive:
                # Its own group, made the terminal's foreground before it runs, so a read of stdin does not stop it.
                child = subprocess.Popen(
                    argv, process_group=0, preexec_fn=lambda: _foreground(os.getpgrp()), pass_fds=slots,
                    env=env, stdout=out, stderr=err)
            else:
                child = subprocess.Popen(argv, process_group=0, pass_fds=slots, env=env, stdout=out, stderr=err)
            run.relay.start(child)
    except OSError as error:
        _say(f"verify-slot: cannot start {argv[0]}: {error}")
        return CANNOT_START_EXIT
    run.grouped = bound is not None
    run.child = child
    run.tree_outer = outer
    # A signal that arrived while the child was being created found no child to forward to.
    if run.received is not None:
        run.handle(run.received, None)
    first, interval = verify_tree.schedule()
    publish = None if slot is None or slot.inherited else (lambda used: build_slot.publish_use(slot, used))  # the claim of the slot this run took
    sampler = None if outer else verify_tree.TreePeak(child.pid, verify_tree.footprint_path(), first, interval, on_reading=publish)
    if sampler is not None:
        sampler.start()
    try:
        code = _wait_forwarded(child, run) if bound is None else _wait_bounded(child, bound, run)
        if bound is not None and (interactive or run.received is not None):
            # A forwarded signal ends the leader, not a member that ignores it; and the terminal's own
            # interrupt goes to the child's foreground group alone, so the wrapper never learns of it.
            _reap_group(child)
    finally:
        if run.relay is not None:
            if run.bound_ended is not None or interactive or run.received is not None:
                run.relay.join()  # the group was ended, so a command that ended loses none of its output
            else:
                run.relay.finish()  # a passing command's background member keeps its output, and is not waited for
        if sampler is not None:
            run.tree = sampler.stop()
        if interactive:
            _foreground(os.getpgrp())
    if run.received is not None:
        return 128 + run.received
    return 128 - code if code < 0 else code


def _record(directory: Path, entry: dict) -> None:
    """Append this run's history line; a failure is reported and never changes the exit code."""
    path = verify_history.history_path(directory)
    try:
        verify_history.append(path, entry)
    except (OSError, ValueError) as error:
        _say(HISTORY_FAILED_LINE.format(path=path, error=error))


def _report(path: Path, entry: dict) -> None:
    """Write this run's entry to `path`, replacing a file and never following a symlink."""
    line = json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(line)
    except (OSError, ValueError) as error:
        _say(REPORT_FAILED_LINE.format(path=path, error=error))


def run_command(argv: list[str], wait_limit: int | None, live: bool = False,
                report: str | None = None, build: bool = False) -> int:
    """Run `argv` in a verify slot; with `build`, inside one of the host's build slots taken first.

    A command the host declares short takes no build slot (ADR-delivery-024), and a live run is next for a build slot
    as for a verify slot (ADR-delivery-016). The build slot's wait counts against `wait_limit` and into the run's
    history entry, and a signal that arrives during it ends the run as one that arrives while it waits for a verify slot."""
    home = os.environ.get("HOME")
    if not home:
        raise SlotError("HOME is unset or empty")
    try:
        group = repository_group(Path.cwd())
    except OSError:
        group = None
    declaration = _declaration()
    count, limit = _limits(declaration, group)
    lane = verify_queue.LONG_LANE
    bound = None
    short = None if declaration is None else host_admission.short_command(declaration, group, argv)
    if short is not None:
        count, lane, bound = short[0], verify_queue.SHORT_LANE, short[1]
    account = verify_history.running_account()
    budgeted = (short is None and declaration is not None and host_admission.memory_budget_gib(declaration) is not None)
    pooled = budgeted and not verify_history.is_ci_account(account)  # a session's run draws on the pool, a CI run does not
    rule = None
    if short is None and declaration is not None and not pooled:
        declared = host_admission.verify_memory(declaration, group)
        if declared is not None:
            rule = MemoryRule(*declared)
    directory = slot_dir()
    try:
        prepare_dir(directory)
    except OSError as error:
        raise SlotError(f"cannot create {directory}: {error}") from None
    key = verify_queue.request_key(Path.cwd(), argv)
    command = " ".join(" ".join(argv).split()[:verify_history.COMMAND_WORDS])
    run = _Run()
    previous = {number: signal.signal(number, run.handle) for number in _HANDLED_SIGNALS}
    held = None
    joined = None
    acquired = False
    code = USAGE_EXIT
    started = datetime.now(timezone.utc)
    begin = taken = time.monotonic()
    waited, held_seconds = 0.0, None
    revision: tuple[str | None, str | None, str | None] | None = None
    build_held = contextlib.ExitStack()
    pool_slot = None
    remaining = wait_limit
    prepare_started: datetime | None = None
    prepare_seconds: float | None = None
    try:
        if short is not None and short[2] is not None:
            prepare_started, prepare_begin = datetime.now(timezone.utc), time.monotonic()
            if (prepared := _prepare(short[2], run)) is not None:
                return prepared  # a prepare that failed or was signalled records nothing
            # The prepare is no history entry's wait or hold: the run starts when it has ended.
            begin = taken = time.monotonic()
            prepare_seconds = begin - prepare_begin
            started = datetime.now(timezone.utc)
        try:
            if (build and short is None and (pooled or not budgeted)) or pooled:
                taken_slot = build_held.enter_context(build_slot.hold(
                    None if declaration is None else build_slot.count(declaration),
                    on_wait=lambda: None if budgeted else _say(BUILD_WAITING_LINE.format(count=build_slot.count(declaration))),
                    on_waited=lambda: None, wait_limit=wait_limit, stop=lambda: run.received is not None, live=live,
                    kind=verify_history.job_kind(group, argv), say=lambda text: _say(f"verify-slot: {text}")))
                pool_slot = taken_slot if pooled else None  # only the pool's own slot carries a claim of this run
                remaining = None if wait_limit is None else max(0.0, wait_limit - (time.monotonic() - begin))
        except (build_slot.NoBuildSlot, build_slot.WaitStopped) as error:
            acquired = True
            taken = time.monotonic()
            waited = taken - begin
            if isinstance(error, build_slot.NoBuildSlot):
                _say((NO_ROOM_LINE if budgeted else NO_SLOT_LINE).format(limit=wait_limit))  # a budget host waited for memory, not a slot
            code = NO_SLOT_EXIT if isinstance(error, build_slot.NoBuildSlot) else 128 + run.received
            return code
        except OSError as error:
            raise SlotError(f"cannot take a build slot: {error}") from None
        try:
            if pooled:  # the pool's charge is the memory wait; only the repository lock is left
                lock, code = (None, None) if group is None else _wait_repository(directory, group, limit, count, remaining, run, wait_limit)
                held = None if code is not None else (None, lock)
            else:
                held, code, joined = _acquire(
                    directory, count, remaining, run, live, group, key, command, limit, lane, rule, wait_limit)
        except OSError as error:
            raise SlotError(f"cannot take a slot in {directory}: {error}") from None
        acquired = True
        taken = time.monotonic()
        waited = taken - begin
        if held is None:
            return code
        revision = repository_revision(Path.cwd())
        code = _run_child(argv, run, bound, directory, pool_slot)
        return code
    finally:
        if held is not None:
            if held[0] is not None:
                try:
                    verify_queue.clear_holder(held[0])
                except OSError:
                    pass
            _close_all(held[1], held[0])
            held_seconds = time.monotonic() - taken
        build_held.close()
        if run.doing_path:
            with contextlib.suppress(OSError):
                os.unlink(run.doing_path)
        for number, handler in previous.items():
            signal.signal(number, handler)
        if acquired:
            head, tree, subdirectory = revision if revision is not None else repository_revision(Path.cwd())
            entry = verify_history.entry(group, argv, started, waited, held_seconds, code, joined,
                                         owner=os.environ.get(OWNER_ENV) or None, lane=lane,
                                         tree_peak_bytes=run.tree[0], tree_peak_at=run.tree[1],
                                         tree_peak_outer=run.tree_outer,
                                         head=head, tree=tree, directory=subdirectory,
                                         account=account,
                                         prepare_started=prepare_started, prepare_seconds=prepare_seconds,
                                         at_bound=run.at_bound,
                                         selection={name: os.environ[name] for name in
                                                    (verified_tree.BASE_ENV, verified_tree.MEMBERS_ENV,
                                                     *verified_tree.SELECTION_ENVIRONMENT)
                                                    if os.environ.get(name)})
            _record(directory, entry)
            if report is not None:
                _report(Path(report), entry if run.bound_ended is None
                        else {**entry, "bound_seconds": run.bound_ended, "doing": run.doing})


def report_command(hours: int) -> int:
    """Print each repository's hold and wait figures for the last `hours` hours."""
    declaration = _declaration()
    budget = None if declaration is None else host_admission.verify_budget_seconds(declaration)
    path = verify_history.history_path(slot_dir())
    try:
        records, skipped = verify_history.read(path)
    except OSError as error:
        raise SlotError(f"cannot read {path}: {error}") from None
    try:
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
    except OverflowError:
        since = datetime.min.replace(tzinfo=timezone.utc)
    for summary in verify_history.summarize(records, since):
        print(verify_history.report_line(summary, budget))
    if skipped:
        _say(REPORT_SKIPPED_LINE.format(count=skipped, path=path))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify-slot", description="Run a command while holding one of this host's verify slots.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run ARGV in a verify slot (use `--` before ARGV)",
                              usage="verify-slot run [--wait-limit SECONDS] [--live] [--build] [--report PATH] -- ARGV...")
    run.add_argument("--wait-limit", type=int, default=None, metavar="SECONDS",
                     help="give up with exit 75 when no slot comes free within this many seconds")
    run.add_argument("--live", action="store_true",
                     help="wait ahead of every ordinary run, never stopping a run in progress")
    run.add_argument("--build", action="store_true",
                     help="take one of the host's build slots, or use the inherited one, before the verify queue")
    run.add_argument("--report", default=None, metavar="PATH",
                     help="write this run's history entry to PATH")
    report = commands.add_parser("report", help="print each repository's hold and wait figures",
                                 usage="verify-slot report [--hours N]")
    report.add_argument("--hours", type=int, default=DEFAULT_REPORT_HOURS, metavar="N",
                        help="report the runs that started in the last N hours (default 24)")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if "--" in arguments:
        split = arguments.index("--")
        arguments, command = arguments[:split], arguments[split + 1:]
        found_separator = True
    else:
        found_separator = False
    parser = build_parser()
    args = parser.parse_args(arguments)
    if args.command == "report":
        if found_separator:
            parser.error("report takes no command")
        if args.hours < 1:
            parser.error("--hours must be a positive integer")
    else:
        if args.wait_limit is not None and args.wait_limit < 1:
            parser.error("--wait-limit must be a positive integer")
        if not found_separator or not command:
            parser.error("run needs `--` followed by the command to run")
    try:
        if args.command == "report":
            return report_command(args.hours)
        return run_command(command, args.wait_limit, args.live, args.report, args.build)
    except SlotError as error:
        _say(f"verify-slot: {error}")
        return USAGE_EXIT


if __name__ == "__main__":
    sys.exit(main())
