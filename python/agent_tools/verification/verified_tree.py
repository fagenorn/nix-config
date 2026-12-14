"""Record a verification pass against the git tree it verified (#263).

`verified-tree check` resolves the worktree's project, computes the current
tree and the verification plan, and exits 0 printing one line of canonical
JSON, {"run": ["<id>", ...], "skipped": [{"id": "<id>", "reason": "<text>"},
...], "status": "verified" | "unverified", "tree": "<tree id>"}. It answers
`verified` only when a record exists, its `tree` equals the current tree and
its `verification` list equals `run`, element for element, which is how a planned run's final gate
lets the ship stage skip a rerun.

The plan reads `bindings.workflow.verification`,
`bindings.workflow.verification_conditions` and `bindings.vcs.integration_branch`
from `resolve_project.resolve(<worktree top level>, ["verification"])`. `run`
holds the declared ids, in declared order, that have no condition (an entry
holding only `pre_commit` is none) or whose `when_changed` globs match a changed path under
`resolve_project.any_path_matches`; `skipped` holds the rest, in declared order,
each with its authored `skip_reason`. The changed paths are the names
`git diff-tree -r --no-renames` prints between
`git merge-base HEAD refs/remotes/origin/<integration_branch>` and the current
tree, so a rename counts as both of its paths and a deletion counts. They are
computed only when some declared id has a condition, so a contract without
conditions needs no `origin` ref and runs every id.

`bindings.workflow.verification_conditions` (issue 437) is an optional `resolve-project` member;
absent or `null` means no id is conditional. It maps a `workflow.verification` id to
`{"when_changed": [<glob>, ...], "skip_reason": "<text>"}`, with those two members, which come
together; an entry may also carry an optional boolean `pre_commit` (issue 771) marking the id a
fast pre-commit check that deliver-standard names to every implementer, and an entry holding only
`pre_commit` leaves its id unconditional. `when_changed` is a non-empty list of globs under the
contract glob rules: repository-relative, canonically spelled, and matched with
`fnmatch.fnmatchcase`, so `*` crosses `/`. `skip_reason` is a non-empty string, reported
verbatim. At least one declared id must stay unconditional (the resolver validates all of this).

`check` also persists the plan it printed, atomically replacing
`<git rev-parse --absolute-git-dir>/verified-tree-plan.json` with exactly
{"run": ["<id>", ...], "schema": "verified-tree-plan/v1", "tree": "<tree id>"},
after every read has succeeded. When the file already holds a plan for the
same tree that no `record` has consumed, `run` becomes the ids, in the
earlier plan's order, that both plans run, so a later `check` can narrow a
pending plan but never widen it: whichever caller records, every recorded id
is one it was told to run. An empty intersection removes the file, and a file
`check` cannot parse is replaced.

`verified-tree record --tree <id>` recomputes the tree. When it differs from
`--tree` it writes nothing, leaves any previous record byte-identical and exits
3 printing {"reason": "tree_changed", "recorded": false, "tree": "<current
tree>"}; this comparison comes before resolving. Otherwise it resolves,
recomputes the plan and reads the persisted plan. It exits 2 when no persisted
plan exists for that tree (no `check` of it) or when the recomputed `run`
differs from the persisted one (the plan changed since `check`, as when
`origin/<integration_branch>` moved). A persisted plan for that tree is
consumed, removed once read, whether or not `record` then records, so each
`check` backs at most one `record`. Otherwise it atomically replaces the
record with `verification` set to the persisted `run` and exits 0 printing
{"recorded": true, "tree": "<id>"}. So only ids that `check` told the caller to
run are ever recorded, and a skip never reads as a pass. `check` and `record`
read and write the plan under an exclusive lock on `verified-tree-plan.lock`
beside it.

`verified-tree fresh --since <commit> --record <path>` answers whether evidence
measured at a commit still describes the current tree. `--since` must resolve
under `git rev-parse --verify --end-of-options <since>^{commit}`. `--record`,
resolved against the current directory with symlinks followed, must lie
strictly inside the worktree's top level; it need not exist. `fresh` lists the
paths that differ between that commit's tree and the current tree, in the same
`git diff-tree -r --no-renames` form as the changed paths above, drops the
record's repository-relative path, and exits 0 printing {"changed": ["<path>",
...], "since": "<commit sha>", "status": "fresh" | "stale", "tree": "<tree
id>"}, `fresh` exactly when `changed` is empty. It reads no project contract
and takes no lock; a planned run's final review and conformance reviewer run it instead of
judging a measured surface by hand (issue 477).

`verified-tree run --worktree-path <path>` runs `workflow.verification_before_pull_request`
when the contract sets it, else every declared `workflow.verification` id, once each, in
that worktree, and prints one line of canonical JSON, {"clean": <bool>, "head": "<full
sha>", "results": [<result>, ...], "tree": "<tree id>", "verdict": "passed" | "failed" |
"dirty"}, exiting 0. The root is `git -C <path> rev-parse --show-toplevel`; the snapshot is
`resolve_project.resolve(<root>, ["verification"])`, so each command's argv and cwd are the
worktree's own contract (its cwd is absolute, rooted at the worktree). `results` holds exactly
one entry per run id, in declared order: `{"id", "status": "pass" | "fail" | "skipped",
"summary"}`, plus `"exit": <int>` when the command ran, `"reason": <skip_reason>` when skipped
(only an id the plan above skipped, with its `skip_reason`), and `"no_slot": true` only on a
`fail` where no slot came free, and, on every id that ran a command, `"waited_seconds"` and
`"held_seconds"` (each a number or null, from `verify-slot`'s report, the wait summed over the
attempts and the hold that of the last) and `"selection"` (the JSON object the command wrote to
the file `VERIFIED_TREE_SELECTION` names, left out when it wrote none or not an object). A tree
that is not clean before (`git status --porcelain` prints anything) runs nothing: verdict
`dirty`, `results` empty. Each run id runs as
`verify-slot run --wait-limit SLOT_WAIT_SECONDS --report <file> -- <argv>` in its cwd, stdin
closed and output captured: stdout carries only the one line, and each command's captured output goes to stderr
after it ends. Exit 75 retries, `SLOT_ATTEMPTS` runs in all, then `fail` with `no_slot` and
summary `no verify slot came free in <SLOT_ATTEMPTS> attempts`; a run past
`COMMAND_TIMEOUT_SECONDS` is terminated and is `fail` with `bound_seconds` (that bound) and
`elapsed_seconds` (the timed attempt, to 0.1 s), and a summary whose first line is
`timed out after <elapsed> s (bound <bound> s)` and whose next lines are the last `SUMMARY_LINES`
non-blank output lines, so the reader sees what was running
(`verify-slot` runs in its own session: the timeout sends SIGTERM to that whole process group,
then SIGKILL to it after `TERMINATE_GRACE_SECONDS`, so a command that ignores SIGTERM or leaves
descendants cannot outlive it; output is captured in a file, never a pipe, so a descendant
that outlives the command and keeps its stdout open delays nothing; a group that refuses the signal,
as macOS does one holding only zombies, is gone and not an error, and one that refuses both signals is
followed by a SIGTERM and then a SIGKILL of `verify-slot` itself (so it ends its command first), each with a wait of
at most `TERMINATE_GRACE_SECONDS` and a refusal of either as well not an error, never a wait without end);
a short command `verify-slot` ended at its own bound (its exit 124 with `bound_seconds` in its report, which
a command's own exit 124 does not carry) is the same `fail` with that bound and the slot's hold as `elapsed_seconds`;
any other exit is the command's own (0 `pass`, else `fail` whose summary is `suite_output.failure_summary` of the output: the failed
members' blocks of every launch, then the output outside any block, each cut to `SUMMARY_LINES` non-blank lines, because a command
that launches the suite runner more than once, as `test-touched` does, exits non-zero when an earlier launch failed and its last
launch may be green). Every id runs even after an earlier one failed.

A `fail` that is not `no_slot` also carries `"failed"`, the sorted members the command's suite-runner
failure lines record as failed (the same three lines as below; a `failed part <label>` line records none), `[]` when its output records none, so a
failure is keyed by its id and each failed member; the last verification file stores it on each such row.
It also carries `"named"`, the sorted branch changed paths (the
`changed_paths` above against `origin/<integration_branch>`, read once per run) that the
command's whole output names, and `"outside_diff"`, true only when those paths were read and
`named` is empty; when they cannot be read (the origin ref is missing) `named` is `[]`, `outside_diff`
false and nothing is rerun. A changed path `p` is named when a candidate occurs in the output
with no character of `[A-Za-z0-9_.-]` right before it and, right after it, neither a character of
`[A-Za-z0-9_-]` nor a `.` followed by a character of `[A-Za-z0-9_]`; the candidates are `p` and,
when the command's cwd is a directory under the root other than the root and `p` lies under it,
`p` relative to that cwd. So `notes.txt:12`, `notes.txt.` at a sentence end and `/abs/notes.txt`
name `notes.txt`, and `notes.txt.bak` does not. A line of the output that starts with `test-touched: `
is the test wrapper's own status line (it names the path that made it build or the members it runs), so it
names nothing. A line that starts with `suite-runner: ` is the suite runner's status or report line, which
names every member it ran, a passing changed test file included, so it names nothing either, except the
lines that record a failed member (`end <member> failed`, a timing row of a `failed` member and `failed
<member>`): those name the failing member.

After every planned id ran, one rerun happens only when at least one result is `fail`, every `fail`
has `outside_diff` true (a `no_slot` result has none, so it blocks), the tree is clean and HEAD
still equals the head read before the runs: each failed id's whole command runs exactly once more,
nothing else reruns. The outcome has this precedence over the whole batch. (1) When any rerun
answered `no_slot`, each such result replaces its first one and every other result stays the first
one, whatever the tree or the head. (2) Else, when the tree is dirty or HEAD moved after the reruns,
every first result stays. (3) Else per id: a `pass` replaces the result with the rerun's plus
`"flaky"`, the first run's `summary`, and `"flaky_members"`, the first result's `failed` members
(its id when it named none); any other outcome keeps the first result and adds `"reran": true`. A check
that fails once and passes on its retry counts as a pass: it is stored, recorded and written as any pass,
with its `flaky_members` (issue 2675, which reverses the issue 2442 rule that withheld every record).

One head per run: the verdict is `failed` when any result is `fail`, else `dirty` when the tree is
not clean after the runs or HEAD differs from the head read before them, else `passed`; `clean`
reports `git status --porcelain` after the last command and `tree` the tree that was run. A run
whose HEAD moved writes no record, no pass record and no last verification file.

The last verification file, `<git rev-parse --absolute-git-dir>/verified-tree-last.json`, is
exactly {"head", "results", "schema": "verified-tree-last/v1", "tree"}, the final results of the
latest run that ran its plan (verdict `passed`, `failed` or `dirty` after the runs, narrowed runs
included, its HEAD not moved); a dirty-before run, a sync skip and an error never write it.

`verified-tree run --worktree-path <path> --head <sha> --commit <sha> --digest <hex>` is the narrowed run,
the three flags given together or not at all (else a usage error); `--digest` is `results_digest` of the
results the caller graded (the SHA-256 of their canonical JSON), so another run at the same head that
rewrote the last verification file carries nothing. HEAD must equal `--commit`, else the verdict
is `error` with detail `the narrowed verification would run at <HEAD>, not at the fix <commit>, so
no result was carried` and nothing runs. The run binds only when all of these hold of the last
verification file, never of the caller: it parses (that schema, a 40-hex `head`, a list `results`); its
`head` equals `--head` and the `results_digest` of its `results` equals `--digest`; `--head` differs
from `--commit`; and no stored result is `no_slot`. The stored results need not hold a `fail`: a run
from an all-pass head carries a pass only when its id is conditional and no path the fix changed
(`git diff-tree` of `--head` against HEAD, a rename counting as both paths) matches its `when_changed` globs,
because only such an id declares what it covers; an unconditional id, a selection id (base `--head`), a `pre_commit`
id, an id the change activated and any id when the fix's paths cannot be read run. When it binds, every planned id runs or is carried, with
no fallback to the whole touched set and no rerun of a failure outside the diff:
- each stored `fail` runs with its declared argv, except a failed id that carries a `selection` (the
  touched-tests command), which runs with `VERIFIED_TREE_BASE` set to `--head` (the pre-fix head) and
  `VERIFIED_TREE_MEMBERS` set to the JSON list of its stored `failed`, so it selects the tests the fix
  changed and the members that failed;
  a failed one whose stored `failed` is empty (a build, an `--env-from` command or a .NET project failed, which names
  no member), that timed out (no `exit`) or whose `selection` holds .NET projects runs plainly instead, its whole
  original selection, and is not marked narrowed;
- each stored `pass` that carries a `selection` runs with `VERIFIED_TREE_BASE` set to `--head`;
- each id whose contract entry sets `pre_commit` runs with its declared argv, whatever it stored;
- a planned id with no stored `pass` or `fail` (a check the fix activated) runs with its declared argv;
- every other stored `pass` is carried, as that result plus `"carried_from"` (its own when it has one, else
  `--head`).
Each result that ran is marked `"narrowed": true` and `"base"`, `--head`, and is stored so, in the stdout
document and in the last verification file, as a carried result keeps its `carried_from`; the digest and the
head binding invalidate them when another run rewrites the file or the head moves. Any `fail` makes the
verdict `failed`; otherwise it is `passed` and the record lists every `pass` id, carried ones included.
The sync skip never applies to a narrowed run. When the run does not bind, every planned id runs as in a
plain run.

`fix_range` answers {"whitespace_only", "changed_paths"}: the paths of `git diff --no-renames
--name-only <start> <commit>`, and true only when there is a path and each path, stripped, matches `WS_INSENSITIVE` and has the same
lines at both commits once each line is stripped of its leading and trailing whitespace and the blank
lines are dropped (a path absent at one commit has none; a change inside a line, such as `a b` to `a  b`,
is not whitespace-only); a git failure on the names raises.

The checks run writes the project's test record (issue 2140). When the contract declares
`bindings.workflow.tests.record` and `results.file`, a full or narrowed `run` deletes the declared results file
before its commands, so a stale report is never read. After a `passed` verdict (its tree clean, HEAD unmoved) it
reads the declared report (the file, or the stdout of the `results.command`), merges it into the timings through
`suite_record.merge_timings`, adds, through `suite_record.record_fault`, the fault of the branch's fail-proof hand-off
file (`<git common dir>/agent-fail-proof/<percent-encoded branch>.json`, written by `fail-proof prove --branch`)
when the proof's head is HEAD or an ancestor of it, writes both record files and, when their bytes changed,
commits only those two paths with the subject `Record the suite timings of the checks run`. The `head` and `tree` of
the stdout document, the record, the pass record and the last verification file then name that commit.
A declared path on which a symbolic link lies (the results file, either record file) is never deleted, read or written:
timing collection is given up for that run, with the reason, and the verdict stands. The commit is made only while HEAD
is still the head the checks ran at and the tree is still clean, else nothing is committed and a run whose report
command moved HEAD or dirtied the tree is `dirty`. A changed test path the report has no row of is dropped from the
timings, being no longer run by the checks (a test moved to nightly keeps its path). A passed
run's document carries `"timings"`: `{"path": <timings path or null>, "commit": <sha or null>}` plus `"reason"` when
nothing was committed (no declaration, no report, an unreadable report or record, nothing changed, a failed commit,
after which the two files are put back); the reason never changes the verdict (but for the `dirty` one above). A failed, dirty or error run, and a
sync skip, write nothing.

A `passed` run writes the record below for the tree it ran, its `verification` the ids whose
status is `pass` (a run that passed no id writes none, the record's list being non-empty), so
`check` then answers `verified` for that tree; a `failed` or `dirty` run, a usage error and an
error verdict write nothing and leave an earlier record as it was.
A usage error, a path that is not a git worktree, a resolver refusal or a missing
`origin/<integration_branch>` when some id is conditional prints `{"detail": "<text>",
"verdict": "error"}` and exits 1.

A `run` that passes, while `workflow.verification_before_pull_request` is set, atomically
replaces `<git rev-parse --absolute-git-dir>/verified-tree-run.json` with exactly
{"head": "<full sha>", "schema": "verified-tree-run/v1", "verification": ["<id>", ...]}, the HEAD
it ran at and the ids it ran; a failed or dirty run writes nothing and leaves an earlier record in
place, and a record that cannot be written prints `verified-tree: cannot record the pass:
<error>` on stderr while the verdict stands. After the dirty check and the plan, a `run` skips
every command, starting no `verify-slot`, when all of these hold for the record's head H0: the
record parses strictly (those keys, that schema, a tree-id `head`, a non-empty list of non-empty
strings); its `verification` equals the plan's `run`; H0 is an ancestor of HEAD; `git rev-list
--no-merges H0..HEAD ^refs/remotes/origin/<integration_branch>` prints nothing, so only merges
and commits already on the integration branch came since; and no path that differs between H0's
tree and the current tree is among the changed paths above. A skip prints {"clean": true, "head",
"results", "synced_since": "<H0>", "tree", "verdict": "passed"}, `synced_since` a string, each
result of the plan's `run` `skipped` with the summary and reason `passed at <H0>; the sync since
changed none of the pull request's files` and a condition-skipped id keeping its own reason. It
applies only while the binding is set, and an unreadable record or a git failure in that check
verifies instead of erroring; a run at H0 itself with nothing changed also skips.
A skip also records the current tree as verified, as a passing run does, with the plan's `run` ids.

Whatever the bindings, a `run` also skips a single command that already passed at the tree it is
about to run. A run that left the tree clean and HEAD unmoved appends each command
that ran and passed to `<git rev-parse --absolute-git-dir>/verified-tree-passes.json`, exactly
{"passes": [{"changed": "<hex>", "command": {"argv": [...], "cwd": "<relative to the root>"},
"contract": "<hex>", "head": "<full sha>", "id": "<id>", "tree": "<tree id>"}, ...], "schema":
"verified-tree-passes/v1"}, a pass kept after a retry also holding `"flaky_members"` (a non-empty list
of strings), the newest `MAX_PASSES` kept (every pass of the latest run when it has
more, so no id of the run just made is dropped), a carried or narrowed result never stored and a pass
stored at the tree the commands ran at, not the one a timings commit then makes. `contract`
is the SHA-256 of the canonical JSON of the snapshot's `bindings.commands` (each `cwd` relative to
the root), `bindings.workflow` and the current value (null when unset) of each environment variable
any command's `env` declares, since a command receives those as they are, so the same tree with another
`TARGET` is not the same input. `changed` is the SHA-256 of the canonical JSON of {"base": <the tree of the merge
base with the integration branch>, "paths": <the paths the tree changes against it>} (the SHA-256 of JSON
null when either cannot be read, e.g. no integration ref), because a command may select its work from that diff: the same tree with
another merge base is not the same input, even when the changed names are the same (a modified file
that the new base lacks is an added one). Before running a planned id when no narrowing binds (a narrowed run that binds
decides its ids as above), `run` looks for a stored pass with the same `id`, `tree`, `command`, `contract` and `changed`; found, the id is
`skipped` with the summary and reason `passed at <head> at this same tree <tree>; same command and
contract, not rerun` (and the stored pass's `flaky_members`, when it has them), one stderr line `verified-tree: <id> skipped: <reason>` and no `verify-slot`.
A run whose `changed` is the unknown digest never finds a pass, whatever is stored (a pass stored then
is kept for the record, never matched). A failed id is never stored, so it runs again, and an id that ran and failed (a narrowed run's too; not a
carried failure, not a `no_slot` one) removes the stored passes of the same `id`, `tree`, `command`,
`contract` and `changed`, so a later plain run runs it. The id `bindings.workflow.tests.run` names always
runs when the contract declares `tests.record` and `results.file`, since a skipped one would leave the
report deleted above unwritten and its timings uncollected; when that report is still absent after the
loop, the skipped ids run in order until it exists, whichever check writes it. A write of the ledger holds an exclusive
`flock` on `verified-tree-passes.lock` beside it from the read to the replace, so concurrent runs
keep each other's passes. The record `verified-tree.json` then lists every id
that passed or was skipped this way. A run stores no pass while a variable of `SELECTION_ENVIRONMENT`
(`SUITE_RUNNER_SHARD`, `SUITE_RUNNER_PART`, `SUITE_RUNNER_MEMBER_ENV`, `PYTEST_ADDOPTS`) is set and non-empty, since
it may have run only part of the tests: it reads no stored pass and no sync record, so every command runs and is
graded as usual; it writes no ledger entry, no `verified-tree.json` and no run record, the answer carries
`"pass_not_stored"` with the reason and stderr prints `verified-tree: <reason>`; it still drops the passes its own
failures refute. A run stores no pass either, in the ledger, in `verified-tree.json` or in the run record, while
`worktree_inspection.hidden_from_status` names a reason (read before the passes are, and again after the commands
ran): an untracked file or dirty submodule the configuration hides from the clean check, an ignored file matching a
`bindings.workflow.tests.paths` glob (in a submodule too), or git failing to say, since the commands read their
tests from files the tree does not hold; stderr prints `verified-tree: no same-tree pass stored: <reason>`, the
verdict is unchanged, and no stored pass or sync record is read while the reason holds. An id that failed at any
point of a run, then passed on its rerun, is stored as a pass with its `flaky_members` and refutes nothing; an id
that failed and did not pass on its rerun (or whose rerun found no slot) stores no pass and drops the pass stored
for its input, so it runs again. A ledger that cannot be read or parsed counts as
empty and is replaced by the next write; one that cannot be written prints `verified-tree: cannot record the
passes: <error>` on stderr and changes no verdict.

The tree is what a Git-backed build sees: the index's entries, staged new
files included, with tracked files' working-tree edits and deletions applied,
built by `git add -u` and `git write-tree` against a temporary copy of the
index, so on a clean worktree it equals `HEAD^{tree}`. An untracked file is not
in it, as such a build excludes it; committing one changes the tree, so the
next `check` answers `unverified`. No verb changes the real index, HEAD or
any working-tree file.

The record is one latest-pass file per worktree,
`<git rev-parse --absolute-git-dir>/verified-tree.json`, holding exactly
{"schema": "verified-tree/v1", "tree": "<id>", "verification": ["<id>", ...]}:
`tree` is 40 or 64 lowercase hex characters and `verification` is a non-empty
list of non-empty strings, the ids that ran and passed on that tree. It
carries no run, attempt or launch identity. `verified-tree-run.json`, written by `run` only,
sits beside it. `covers(root)` (a clean worktree whose current tree the record names) is the one rule
`landing prepare` and `verify-rounds early` both read the record by (issue 2675).

The persisted plan is parsed as strictly as the record: `tree` is a tree id
and `run` is a non-empty list of non-empty strings.

A resolver refusal (its line is `verified-tree: resolve-project refused:
<code> <repair_id>`), a git failure (a missing `origin/<integration_branch>`
ref or merge base included, when some id is conditional), a record that exists
but fails strict parsing or that closed schema, a persisted plan that `record`
reads and that fails them, a missing check of the tree, or a plan changed
since `check`, prints one `verified-tree: <message>` line on stderr and exits
2 with empty stdout, writing no record (a plan changed since `check` is still
consumed). `fresh` exits 2 the same way for a `--since` that names no commit,
a `--record` outside the worktree or a git failure. argparse's usage errors
also exit 2: no verb but the narrowed `run` takes a commit.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse

from agent_tools.project_contract import resolve_project
from agent_tools.hosts import build_slot
from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.system.siblings import sibling_argv
from agent_tools.verification import suite_record
from agent_tools.verification.suite_output import SUITE_PREFIX, failure_summary, output_summary
from agent_tools.verification.worktree_inspection import hidden_from_status
from agent_tools.verification.pass_ledger import (
    MAX_PASSES, PASSES_NAME, PASSES_SCHEMA, TREE_PATTERN, changed_digest as _changed_digest,
    command_key as _command_key, contract_digest as _contract_digest,
    passes_lock as _passes_lock, read_passes as _read_passes, same_tree_pass as _same_tree_pass)

SCHEMA = "verified-tree/v1"
RECORD_NAME = "verified-tree.json"
PLAN_SCHEMA = "verified-tree-plan/v1"
PLAN_NAME = "verified-tree-plan.json"
PLAN_LOCK_NAME = "verified-tree-plan.lock"
RUN_RECORD_SCHEMA = "verified-tree-run/v1"
RUN_RECORD_NAME = "verified-tree-run.json"
LAST_SCHEMA = "verified-tree-last/v1"
LAST_NAME = "verified-tree-last.json"
WRAPPER_PREFIX = "test-touched: "
# The suite runner's lines that record a failed member: its `end` line, its timing row and its `failed` line.
SUITE_FAILURE = re.compile(
    re.escape(SUITE_PREFIX) + r"(?:end (?P<end>\S+) failed |\s*[\d.]+s wall\s+[\d.]+s cpu failed (?P<row>\S+)"
    r"|failed (?:part (?P<part>\S+)|(?P<line>\S+)))")
# Copied from deliver-standard.js: the file types whose meaning a whitespace-only change keeps.
WS_INSENSITIVE = re.compile(
    r"\.(c|cc|cpp|cxx|h|hh|hpp|cs|css|scss|less|dart|go|java|js|jsx|mjs|cjs|ts|tsx|mts|cts|json|kt|kts"
    r"|rs|scala|swift|php|html|xml|vue|svelte|sql|proto)$", re.I)
SYNC_SKIP_REASON = "passed at {head}; the sync since changed none of the pull request's files"
SAME_TREE_REASON = "passed at {head} at this same tree {tree}; same command and contract, not rerun"
# Variables that change which tests a command runs: a run with one set is no full pass, so it stores none.
# `suite_runner.py` reads SUITE_RUNNER_SHARD and SUITE_RUNNER_PART as a selection, and SUITE_RUNNER_MEMBER_ENV can
# skip every member it matches; no other SUITE_RUNNER_* narrows.
SELECTION_ENVIRONMENT = ("SUITE_RUNNER_SHARD", "SUITE_RUNNER_PART", "SUITE_RUNNER_MEMBER_ENV", "PYTEST_ADDOPTS")
PASS_NOT_STORED_REASON = "no same-tree pass stored: {names} set, so the run may not have selected every test"
ERROR_EXIT = 2
NOT_STARTED_EXIT = 127
REFUSED_EXIT = 3
SLOT_WAIT_SECONDS = 600
SLOT_ATTEMPTS = 12
COMMAND_TIMEOUT_SECONDS = 3600
NO_SLOT_EXIT = 75
SLOT_BOUND_EXIT = 124  # `verify-slot`'s exit for a short command it ended at its bound
TIMINGS_SUBJECT = "Record the suite timings of the checks run"
REPORT_SECONDS = 600
SELECTION_ENV = "VERIFIED_TREE_SELECTION"  # the selector's name for it, which this package may not import
BASE_ENV = "VERIFIED_TREE_BASE"  # the selector's base override, named here for the same reason
MEMBERS_ENV = "VERIFIED_TREE_MEMBERS"  # and its list of members to run in addition to the selection
TERMINATE_GRACE_SECONDS = 30


class VerifiedTreeError(Exception):
    """A resolver refusal, a git failure, an unreadable or malformed record or persisted plan,
    a missing check of the tree or a plan changed since check; main prints one stderr
    line and exits 2."""


def limits_line(cap) -> str:
    """The `Limits:` line of an agent step's prompt for `cap`, the role's `Bounds` (wall seconds, turns, spend in USD)."""
    return (f"Limits: this session ends at {cap.wall_seconds / 60:g} minutes of wall time, {cap.turns} turns or "
            f"{cap.spend_usd:g} USD of spend, whichever comes first; a test run waits up to {SLOT_WAIT_SECONDS} "
            "seconds for a check slot before anything runs.")


def _canonical(document: Mapping[str, object]) -> str:
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def _git_bytes(args: Sequence[str], root: Path | None,
               env: Mapping[str, str] | None = None, timeout: float | None = None) -> bytes:
    """Run `git <args>` in `root`; its raw stdout, or VerifiedTreeError naming the subcommand.

    A `timeout` in seconds kills git when it runs longer and raises VerifiedTreeError."""
    try:
        completed = subprocess.run(["git", *args], cwd=root, env=env, timeout=timeout,
                                   capture_output=True, check=False)
    except subprocess.TimeoutExpired as error:
        raise VerifiedTreeError(f"git {args[0]}: timed out after {timeout} s") from error
    except OSError as error:
        raise VerifiedTreeError(f"git {args[0]}: {error}") from error
    if completed.returncode != 0:
        lines = os.fsdecode(completed.stderr).strip().splitlines()
        detail = lines[-1] if lines else f"exit {completed.returncode}"
        raise VerifiedTreeError(f"git {args[0]}: {detail}")
    return completed.stdout


def _git(args: Sequence[str], root: Path | None,
         env: Mapping[str, str] | None = None, timeout: float | None = None) -> str:
    """Run `git <args>` in `root`; its stripped stdout, or VerifiedTreeError naming the subcommand."""
    return os.fsdecode(_git_bytes(args, root, env, timeout)).strip()


def worktree_root() -> Path:
    """The top level of the worktree containing the current directory."""
    return Path(_git(["rev-parse", "--show-toplevel"], None))


def record_path(root: Path) -> Path:
    """The record file in the worktree's own git directory."""
    return Path(_git(["rev-parse", "--absolute-git-dir"], root)) / RECORD_NAME


def run_record_path(root: Path) -> Path:
    """The last passed `run`'s record, beside the record."""
    return record_path(root).with_name(RUN_RECORD_NAME)


def last_path(root: Path) -> Path:
    """The last verification file `run` wrote, beside the record."""
    return record_path(root).with_name(LAST_NAME)


def plan_path(root: Path) -> Path:
    """The plan `check` last printed, beside the record."""
    return record_path(root).with_name(PLAN_NAME)


@contextmanager
def plan_lock(root: Path) -> Iterator[None]:
    """Hold the exclusive lock under which `check` and `record` read and write the plan."""
    path = record_path(root).with_name(PLAN_LOCK_NAME)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as error:
        raise VerifiedTreeError(f"cannot open {path}: {error}") from error
    with os.fdopen(descriptor, "r+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _remove(path: Path) -> None:
    """Remove `path` if it exists."""
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        raise VerifiedTreeError(f"cannot remove {path}: {error}") from error


def current_tree(root: Path, timeout: float | None = None) -> str:
    """The index's entries with tracked working-tree edits applied, built in a temporary index.

    Each git call is bounded by `timeout` seconds when given (VerifiedTreeError on a stalled one)."""
    index = root / _git(["rev-parse", "--git-path", "index"], root, timeout=timeout)
    with tempfile.TemporaryDirectory() as scratch:
        temporary = Path(scratch) / "index"
        if index.is_file():
            shutil.copy2(index, temporary)
        env = {**os.environ, "GIT_INDEX_FILE": str(temporary)}
        _git(["add", "-u"], root, env=env, timeout=timeout)
        return _git(["write-tree"], root, env=env, timeout=timeout)


def _read_ids_file(path: Path, kind: str, schema: str, ids_key: str) -> dict | None:
    """The strictly parsed {"schema", "tree", <ids_key>} file, or None only when it does not exist."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise VerifiedTreeError(f"cannot read {path}: {error}") from error
    try:
        document = json.loads(text, object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except ValueError as error:
        raise VerifiedTreeError(f"malformed {kind} {path}: {error}") from error
    keys = {"schema", "tree", ids_key}
    if not isinstance(document, dict) or set(document) != keys:
        raise VerifiedTreeError(f"malformed {kind} {path}: keys must be {sorted(keys)}")
    if document["schema"] != schema:
        raise VerifiedTreeError(f"malformed {kind} {path}: schema must be {schema}")
    tree = document["tree"]
    if not isinstance(tree, str) or not re.fullmatch(TREE_PATTERN, tree):
        raise VerifiedTreeError(f"malformed {kind} {path}: tree is not a tree id")
    ids = document[ids_key]
    if (not isinstance(ids, list) or not ids
            or not all(isinstance(item, str) and item for item in ids)):
        raise VerifiedTreeError(
            f"malformed {kind} {path}: {ids_key} must be a non-empty list of ids")
    return document


def read_record(path: Path) -> dict | None:
    """The validated record, or None only when the file does not exist."""
    return _read_ids_file(path, "record", SCHEMA, "verification")


def covers(root: Path) -> bool:
    """True when the worktree is clean (`git status --porcelain --untracked-files=no` prints nothing) and its
    `verified-tree.json` record names its current tree: the one rule `landing prepare` and `verify-rounds early` share."""
    if _git(["status", "--porcelain", "--untracked-files=no"], root):
        return False
    recorded = read_record(record_path(root))
    return recorded is not None and recorded["tree"] == current_tree(root)


def read_plan(path: Path) -> dict | None:
    """The validated persisted plan, or None only when the file does not exist."""
    return _read_ids_file(path, "plan", PLAN_SCHEMA, "run")


def _write_atomically(path: Path, document: Mapping[str, object]) -> None:
    """Replace `path` with `document`'s canonical JSON line, or leave it untouched."""
    body = _canonical(document) + "\n"
    try:
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".verified-tree-")
    except OSError as error:
        raise VerifiedTreeError(f"cannot write {path}: {error}") from error
    replaced = False
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        replaced = True
    except OSError as error:
        raise VerifiedTreeError(f"cannot write {path}: {error}") from error
    finally:
        if not replaced:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _resolved(root: Path) -> dict:
    """The `["verification"]` snapshot of `root`'s project contract."""
    try:
        return resolve_project.resolve(str(root), ["verification"])
    except resolve_project.ContractError as error:
        raise VerifiedTreeError(
            f"resolve-project refused: {error.code} {error.repair_id}") from error


def _policy(snapshot: Mapping) -> dict:
    """The declared ids, their conditions (`{}` when none) and the integration branch."""
    bindings = snapshot["bindings"]
    workflow = bindings["workflow"]
    return {"verification": workflow["verification"],
            "before_pull_request": workflow.get("verification_before_pull_request"),
            "conditions": workflow.get("verification_conditions") or {},
            "integration_branch": bindings["vcs"]["integration_branch"]}


def _run_ids(policy: Mapping) -> list[str]:
    """The ids `run` runs: the pre-pull-request list when the contract sets one, else all."""
    before = policy["before_pull_request"]
    return list(before) if isinstance(before, list) else list(policy["verification"])


def verification_policy(root: Path) -> dict:
    """The declared ids, their conditions (`{}` when none) and the integration branch."""
    return _policy(_resolved(root))


def _tree_diff(root: Path, left: str, right: str) -> list[str]:
    """Every path whose entry differs between tree-ish `left` and `right`, in git's order.

    `--no-renames` lists both sides of a rename, and a deletion is listed."""
    names = _git_bytes(["diff-tree", "-r", "--no-renames", "--name-only", "-z", left, right], root)
    return [os.fsdecode(name) for name in names.split(b"\0") if name]


def changed_paths(root: Path, integration_branch: str, tree: str) -> list[str]:
    """Every path `tree` changes against its merge base with `origin/<integration_branch>`."""
    base = _git(["merge-base", "HEAD", f"refs/remotes/origin/{integration_branch}"], root)
    return _tree_diff(root, base, tree)


def merge_base_tree(root: Path, integration_branch: str) -> str:
    """The tree of the merge base of HEAD and `origin/<integration_branch>`."""
    base = _git(["merge-base", "HEAD", f"refs/remotes/origin/{integration_branch}"], root)
    return _git(["rev-parse", f"{base}^{{tree}}"], root)


def base_and_changed_paths(root: Path, integration_branch: str, tree: str) -> tuple[str, list[str]]:
    """The merge base's tree and the paths `tree` changes against it, both from one read of the merge base."""
    base = _git(["merge-base", "HEAD", f"refs/remotes/origin/{integration_branch}"], root)
    return _git(["rev-parse", f"{base}^{{tree}}"], root), _tree_diff(root, base, tree)


def _stripped(root: Path, revision: str, path: str) -> list[str] | None:
    """The non-blank lines of `path` at `revision`, each stripped; `[]` when absent, None when not UTF-8."""
    try:
        text = _git_bytes(["show", f"{revision}:{path}"], root).decode("utf-8")
    except VerifiedTreeError:
        return []
    except UnicodeDecodeError:
        return None
    return [line.strip() for line in text.split("\n") if line.strip()]


def fix_range(root: Path, start: str, commit: str) -> dict:
    """{"whitespace_only", "changed_paths"} of the fix `start`..`commit`; VerifiedTreeError on a git failure."""
    names = _git_bytes(["diff", "--no-renames", "--name-only", "-z", start, commit], root)
    paths = [os.fsdecode(name) for name in names.split(b"\0") if name]
    return {"whitespace_only": bool(paths)
            and all(WS_INSENSITIVE.search(path.strip()) for path in paths)
            and all(before is not None and before == _stripped(root, commit, path)
                    for path in paths for before in [_stripped(root, start, path)]),
            "changed_paths": paths}


def plan(verification: Sequence[str], conditions: Mapping[str, Mapping],
         changed: Sequence[str]) -> dict:
    """{"run", "skipped"}: a conditional id runs only when a changed path matches its globs."""
    run: list[str] = []
    skipped: list[dict] = []
    for verification_id in verification:
        condition = conditions.get(verification_id)
        if (condition is None or not resolve_project.is_conditional(condition)
                or resolve_project.any_path_matches(list(changed), condition["when_changed"])):
            run.append(verification_id)
        else:
            skipped.append({"id": verification_id, "reason": condition["skip_reason"]})
    return {"run": run, "skipped": skipped}


def _plan_of(root: Path, tree: str, policy: Mapping) -> dict:
    """The plan for `tree` under `policy`; the change is read only when some id is conditional."""
    conditions = policy["conditions"]
    conditional = any(
        verification_id in conditions
        and resolve_project.is_conditional(conditions[verification_id])
        for verification_id in policy["verification"])
    changed = (changed_paths(root, policy["integration_branch"], tree) if conditional else [])
    return plan(policy["verification"], conditions, changed)


def current_plan(root: Path, tree: str) -> dict:
    """The plan for `tree`; the change is read only when some declared id is conditional."""
    return _plan_of(root, tree, verification_policy(root))


def check() -> dict:
    """{"run", "skipped", "status", "tree"}: verified only for the recorded tree and `run` ids.

    Persists the printed plan's `tree` and `run` for `record`, narrowed to the ids a
    pending plan for the same tree also runs."""
    root = worktree_root()
    tree = current_tree(root)
    planned = current_plan(root, tree)
    stored = read_record(record_path(root))
    verified = (stored is not None and stored["tree"] == tree
                and stored["verification"] == planned["run"])
    with plan_lock(root):
        try:
            pending = read_plan(plan_path(root))
        except VerifiedTreeError:
            pending = None
        run = planned["run"]
        if pending is not None and pending["tree"] == tree:
            run = [item for item in pending["run"] if item in run]
        if run:
            _write_atomically(plan_path(root), {"run": run, "schema": PLAN_SCHEMA,
                                                "tree": tree})
        else:
            _remove(plan_path(root))
    return {**planned, "status": "verified" if verified else "unverified", "tree": tree}


def record(tree: str) -> tuple[int, dict]:
    """Record the `run` ids `check` printed for `tree`; (3, refusal) when the tree moved.

    The tree is compared before resolving. The plan recomputed now must equal
    the one `check` persisted for `tree`, so an id `check` skipped is never
    recorded. The persisted plan is consumed once read."""
    root = worktree_root()
    current = current_tree(root)
    if current != tree:
        return REFUSED_EXIT, {"recorded": False, "reason": "tree_changed", "tree": current}
    run = current_plan(root, tree)["run"]
    with plan_lock(root):
        checked = read_plan(plan_path(root))
        if checked is None or checked["tree"] != tree:
            raise VerifiedTreeError(f"no check of tree {tree} to record")
        _remove(plan_path(root))
        if checked["run"] != run:
            raise VerifiedTreeError(
                f"plan changed since check: run {checked['run']} is now {run}")
        _write_atomically(record_path(root), {"schema": SCHEMA, "tree": tree,
                                              "verification": checked["run"]})
    return 0, {"recorded": True, "tree": tree}


def _record_relative(root: Path, record: str) -> str:
    """`record`, resolved against the current directory, as a repository-relative POSIX path."""
    top = root.resolve()
    resolved = (Path.cwd() / record).resolve()
    try:
        relative = resolved.relative_to(top)
    except ValueError:
        relative = None
    if relative is None or not relative.parts:
        raise VerifiedTreeError(f"--record {record} is not a path inside the worktree {top}")
    return relative.as_posix()


def fresh(since: str, record: str) -> dict:
    """{"changed", "since", "status", "tree"}: fresh when only `record` differs from `since`."""
    root = worktree_root()
    try:
        commit = _git(["rev-parse", "--verify", "--end-of-options", f"{since}^{{commit}}"], root)
    except VerifiedTreeError as error:
        raise VerifiedTreeError(f"--since {since} names no commit") from error
    excluded = _record_relative(root, record)
    tree = current_tree(root)
    changed = [path for path in _tree_diff(root, commit, tree) if path != excluded]
    return {"changed": changed, "since": commit,
            "status": "stale" if changed else "fresh", "tree": tree}


def _clean(root: Path) -> bool:
    """True when `git status --porcelain` prints nothing."""
    return not _git(["status", "--porcelain"], root)


def _signal_group(child: subprocess.Popen, number: int) -> None:
    """Send `number` to the whole process group `child` leads (it was started in its own session).
    A group already gone is not an error, and neither is the refusal macOS answers a group of only zombies."""
    try:
        os.killpg(child.pid, number)
    except (ProcessLookupError, PermissionError):
        pass


def _ended(child: subprocess.Popen) -> bool:
    """Whether `child` has exited, waiting at most `TERMINATE_GRACE_SECONDS` for it."""
    try:
        child.wait(timeout=TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return True


def _number(value: object) -> bool:
    """A finite non-negative number, not a bool."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def _read_json_object(path: Path) -> dict | None:
    """The JSON object in `path`, or None for a missing or empty file, bad JSON or a non-object."""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _read_report(path: Path) -> dict | None:
    """`verify-slot`'s report when readable: a wait and a hold that is a number or null."""
    report = _read_json_object(path)
    if (report is None or not _number(report.get("waited_seconds"))
            or not (report.get("held_seconds") is None or _number(report.get("held_seconds")))):
        return None
    return report


def _slot_seconds(reports: Sequence[Mapping | None]) -> tuple[float | None, float | None]:
    """(summed wait, last hold) over the attempts' readable reports; None when none was readable."""
    readable = [report for report in reports if report is not None]
    if not readable:
        return None, None
    return round(sum(report["waited_seconds"] for report in readable), 1), readable[-1]["held_seconds"]


def _slotted(argv: Sequence[str], cwd: str, report: Path, selection: Path,
             base: str | None = None, members: Sequence[str] | None = None) -> tuple[int | None, str]:
    """One `verify-slot run` of `argv` in `cwd`: (exit code, output), or (None, output) on timeout.
    The command sees `VERIFIED_TREE_BASE` only when `base` is given and `VERIFIED_TREE_MEMBERS` only when
    `members` is, whatever the caller's environment holds.
    verify-slot leads its own session so a timeout reaches the command and its descendants, which
    verify-slot's SIGKILL cannot forward. Output goes to a file, never a pipe, so a descendant
    that outlives the command and holds its stdout cannot delay the exit code or hang a read.
    """
    command = [*sibling_argv("delivery.verify_slot"), "run", "--wait-limit",
               str(SLOT_WAIT_SECONDS), "--report", str(report), "--", *argv]
    env = {key: value for key, value in os.environ.items() if key not in (BASE_ENV, MEMBERS_ENV)}
    env[SELECTION_ENV] = str(selection)
    if base is not None:
        env[BASE_ENV] = base
    if members is not None:
        env[MEMBERS_ENV] = json.dumps(list(members))
    with tempfile.TemporaryFile() as captured:
        try:
            child = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                                     stdout=captured, stderr=subprocess.STDOUT,
                                     env=env, pass_fds=build_slot.fds(),
                                     start_new_session=True)
        except OSError as error:
            return NOT_STARTED_EXIT, f"cannot start {argv[0]}: {error}"
        code: int | None
        try:
            code = child.wait(timeout=COMMAND_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _signal_group(child, signal.SIGTERM)  # verify-slot also forwards it and gives the slot back
            try:
                child.wait(timeout=TERMINATE_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            _signal_group(child, signal.SIGKILL)  # whatever still holds the group, verify-slot included
            if not _ended(child):
                # The group refused both signals. The leader is asked first, so verify-slot ends its command
                # and gives the slot back after it; only then is the leader itself killed.
                for send in (child.terminate, child.kill):
                    try:
                        send()
                    except OSError:
                        pass  # refused as well; nothing more can be signalled
                    if _ended(child):
                        break
            code = None
        captured.seek(0)
        return code, os.fsdecode(captured.read())


def _under(root: Path, cwd: str) -> str | None:
    """`cwd` relative to `root` when it is a directory under it other than it, else None."""
    for base, path in ((root, Path(cwd)), (root.resolve(), Path(cwd).resolve())):
        try:
            parts = path.relative_to(base).parts
        except ValueError:
            continue
        return "/".join(parts) if parts else None
    return None


def _named(output: str, changed: Sequence[str], root: Path, cwd: str) -> list[str]:
    """The sorted `changed` paths `output` names, as the path or relative to the command's `cwd`."""
    output = "".join(line for line in output.splitlines(keepends=True)
                     if not line.startswith(WRAPPER_PREFIX)
                     and (not line.startswith(SUITE_PREFIX) or SUITE_FAILURE.match(line)))
    prefix = _under(root, cwd)
    named = []
    for path in changed:
        candidates = [path]
        if prefix is not None and path.startswith(prefix + "/"):
            candidates.append(path[len(prefix) + 1:])
        if any(re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(candidate)
                         + r"(?![A-Za-z0-9_-])(?!\.[A-Za-z0-9_])", output)
               for candidate in candidates):
            named.append(path)
    return sorted(named)


def _failed_members(output: str) -> list[str]:
    """The sorted suite members the suite runner's failure lines in `output` record as failed."""
    found = (SUITE_FAILURE.match(line) for line in output.splitlines())
    return sorted({match["end"] or match["row"] or match["line"] for match in found if match and not match["part"]})


def _run_command(verification_id: str, command: Mapping, changed: Sequence[str] | None,
                 root: Path, base: str | None = None, members: Sequence[str] | None = None) -> dict:
    """The result of one declared id, retried while no verify slot comes free.

    A failure that is not `no_slot` names the `changed` paths its whole output names. `base` and
    `members`, when given, are the `VERIFIED_TREE_BASE` and `VERIFIED_TREE_MEMBERS` the command runs with."""
    code: int | None = None
    reports: list[dict | None] = []
    selection: dict | None = None
    elapsed = 0.0
    for _ in range(SLOT_ATTEMPTS):
        with tempfile.TemporaryDirectory() as scratch:
            report_path, selection_path = Path(scratch) / "report.json", Path(scratch) / "selection.json"
            began = time.monotonic()
            code, output = _slotted(command["argv"], command["cwd"], report_path, selection_path, base, members)
            elapsed = time.monotonic() - began
            reports.append(_read_report(report_path))
            selection = _read_json_object(selection_path)
        if output:
            sys.stderr.write(f"verified-tree: output of {verification_id}\n{output}")
            if not output.endswith("\n"):
                sys.stderr.write("\n")
        if code != NO_SLOT_EXIT:
            break
    waited, held = _slot_seconds(reports)
    ended = reports[-1].get("bound_seconds") if reports and reports[-1] is not None else None
    slot_bound = ended if code == SLOT_BOUND_EXIT and _number(ended) and ended > 0 else None
    if code is None or slot_bound is not None:
        # this attempt's wall time, or the slot's own hold when `verify-slot` ended the command at its bound
        bound = COMMAND_TIMEOUT_SECONDS if slot_bound is None else slot_bound
        elapsed = round(elapsed if slot_bound is None or held is None else held, 1)
        headline = f"timed out after {elapsed} s (bound {bound} s)"
        result = {"id": verification_id, "status": "fail", "bound_seconds": bound,
                  "elapsed_seconds": elapsed, "summary": "\n".join(filter(None, [headline, output_summary(output)]))}
    elif code == NO_SLOT_EXIT:
        result = {"id": verification_id, "status": "fail", "exit": code, "no_slot": True,
                  "summary": f"no verify slot came free in {SLOT_ATTEMPTS} attempts"}
    else:
        status = "pass" if code == 0 else "fail"
        summary = "passed" if code == 0 else failure_summary(output) or f"exit {code}"
        result = {"id": verification_id, "status": status, "exit": code, "summary": summary}
    if result["status"] == "fail" and not result.get("no_slot"):
        named = [] if changed is None else _named(output, changed, root, command["cwd"])
        result["named"], result["outside_diff"] = named, changed is not None and not named
        result["failed"] = _failed_members(output)
    result["waited_seconds"], result["held_seconds"] = waited, held
    if selection is not None:
        result["selection"] = selection
    return result


def _read_run_record(path: Path) -> dict | None:
    """The strictly parsed run record, or None when it is absent or malformed; never raises."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"),
                              object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict) or set(document) != {"head", "schema", "verification"}:
        return None
    head, ids = document["head"], document["verification"]
    if (document["schema"] != RUN_RECORD_SCHEMA or not isinstance(head, str)
            or not re.fullmatch(TREE_PATTERN, head) or not isinstance(ids, list) or not ids
            or not all(isinstance(item, str) and item for item in ids)):
        return None
    return document


def _synced_since(root: Path, tree: str, planned: Mapping, policy: Mapping) -> str | None:
    """The head a pass was recorded at when only a clean sync has changed the branch since, else None.

    Any git failure or unreadable record answers None: the run verifies instead."""
    try:
        recorded = _read_run_record(run_record_path(root))
        if recorded is None or recorded["verification"] != planned["run"]:
            return None
        origin = f"refs/remotes/origin/{policy['integration_branch']}"
        earlier = recorded["head"]
        if subprocess.run(["git", "merge-base", "--is-ancestor", earlier, "HEAD"], cwd=root,
                          capture_output=True, check=False).returncode != 0:
            return None
        if _git(["rev-list", "--no-merges", f"{earlier}..HEAD", f"^{origin}"], root):
            return None
        if not set(_tree_diff(root, earlier, tree)).isdisjoint(
                changed_paths(root, policy["integration_branch"], tree)):
            return None
    except (VerifiedTreeError, OSError):
        return None
    return earlier


def _record_pass(root: Path, head: str, run_ids: Sequence[str]) -> None:
    """Record that `run_ids` passed at `head`; a failure is reported on stderr, never raised."""
    try:
        _write_atomically(run_record_path(root), {"head": head, "schema": RUN_RECORD_SCHEMA,
                                                  "verification": list(run_ids)})
    except VerifiedTreeError as error:
        print(f"verified-tree: cannot record the pass: {error}", file=sys.stderr)


def _base_unmoved(root: Path, policy: Mapping, base_tree: str | None) -> bool:
    """Whether the merge base still has the tree the run keyed its passes on (a fetch can move it mid-run).

    True when it was unknown at the start: such a pass is keyed on `UNKNOWN_CHANGED` and never matches."""
    if base_tree is None:
        return True
    try:
        return merge_base_tree(root, policy["integration_branch"]) == base_tree
    except VerifiedTreeError:
        return False


def _record_passes(root: Path, head: str, tree: str, contract: str, changed: str,
                   commands: Mapping, results: Sequence[Mapping], store: bool = True,
                   observed: Sequence[Mapping] = ()) -> None:
    """Store each command that ran and passed at `tree` when `store`, and drop each pass of an id that ran and
    failed for the same input; a failure is reported on stderr, never raised.

    `observed` are failures seen earlier in the run that `results` no longer shows (a retry that found no
    slot replaced one): each still refutes the pass stored for its input, unless a pass kept after a retry
    (its result carries `flaky_members`) replaced it, which is stored with those members."""
    def key(entry: Mapping, command: Mapping) -> tuple:
        return (entry["id"], tree, command, contract, changed)

    ran = [entry for entry in results if "carried_from" not in entry]
    kept_flaky = {entry["id"] for entry in ran if entry["status"] == "pass" and "flaky_members" in entry}
    refuting = [entry for entry in [*ran, *observed] if entry["status"] == "fail" and not entry.get("no_slot")
                and entry["id"] not in kept_flaky]  # a failure a flaky pass replaced refutes nothing
    refuted = {entry["id"] for entry in refuting}
    fresh = [{"changed": changed, "command": _command_key(root, commands[entry["id"]]),
              "contract": contract, "head": head, "id": entry["id"], "tree": tree,
              **({"flaky_members": entry["flaky_members"]} if "flaky_members" in entry else {})}
             for entry in ran if store and entry["status"] == "pass" and "narrowed" not in entry
             and entry["id"] not in refuted]
    failed = [key(entry, _command_key(root, commands[entry["id"]])) for entry in refuting]
    if not fresh and not failed:
        return
    path = record_path(root).with_name(PASSES_NAME)
    try:
        with _passes_lock(path):
            kept = [entry for entry in _read_passes(path)
                    if (entry["id"], entry["tree"], entry["command"], entry["contract"], entry["changed"])
                    not in failed
                    and not any(entry["id"] == new["id"] and entry["tree"] == tree
                                and entry["command"] == new["command"] and entry["contract"] == contract
                                and entry["changed"] == changed for new in fresh)]
            _write_atomically(path, {"passes": (kept + fresh)[-max(MAX_PASSES, len(fresh)):],
                                     "schema": PASSES_SCHEMA})
    except (VerifiedTreeError, OSError) as error:
        print(f"verified-tree: cannot record the passes: {error}", file=sys.stderr)


@dataclass(frozen=True)
class Narrowing:
    """The head a first run measured, the fix commit a narrowed run verifies and the digest of the results graded."""
    head: str
    commit: str
    digest: str


def results_digest(results: Sequence[Mapping]) -> str:
    """The SHA-256 of the canonical JSON of `results`: what binds a narrowed run to the results graded."""
    return hashlib.sha256(json.dumps(results, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _read_last(root: Path) -> dict | None:
    """The strictly parsed last verification file, or None when absent or malformed; never raises."""
    try:
        document = json.loads(last_path(root).read_text(encoding="utf-8"),
                              object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (VerifiedTreeError, OSError, ValueError):
        return None
    if (not isinstance(document, dict) or document.get("schema") != LAST_SCHEMA
            or not isinstance(document.get("head"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", document["head"])
            or not isinstance(document.get("results"), list)
            or not all(isinstance(entry, dict) and isinstance(entry.get("id"), str)
                       and isinstance(entry.get("status"), str) for entry in document["results"])):
        return None
    return document


def _bound(root: Path, head: str, commit: str, digest: str) -> list[dict] | None:
    """The stored results a narrowed run starts from, or None when the stored evidence does not bind.

    They bind only when the last verification file is at `head`, holds the results graded (`digest`),
    `head` differs from `commit` and no stored result is `no_slot`; a failure among them is not required, and a
    run from an all-pass head carries only the conditional passes the fix's paths cannot affect (`_narrowed`)."""
    last = _read_last(root)
    if last is None or last["head"] != head or head == commit or results_digest(last["results"]) != digest:
        return None
    results = last["results"]
    if any(entry.get("no_slot") for entry in results):
        return None
    return results


def _unaffected_by(root: Path, head: str, conditions: Mapping) -> Callable[[str], bool]:
    """Whether an id's stored pass at `head` still stands at HEAD: it is conditional and no path that differs
    between `head` and HEAD matches its `when_changed` globs; False for every id when the paths cannot be read."""
    try:
        fixed = _tree_diff(root, head, "HEAD")
    except VerifiedTreeError:
        return lambda item: False
    return lambda item: (item in conditions and resolve_project.is_conditional(conditions[item])
                         and isinstance(conditions[item].get("when_changed"), list)
                         and not resolve_project.any_path_matches(fixed, conditions[item]["when_changed"]))


def _failed_names(entry: Mapping) -> list[str] | None:
    """The members a stored failed touched-tests result names as failed, or None when they cannot stand for it.

    A failure with no attributed member (a build, an `--env-from` command or a .NET project failing), a timeout
    (no `exit`) and a selection that holds .NET projects are not attributable to the members, so none narrows."""
    found = entry.get("failed")
    selection = entry.get("selection")
    names = [m for m in found if isinstance(m, str)] if isinstance(found, list) else []
    if not names or "exit" not in entry or (isinstance(selection, dict) and selection.get("dotnet")):
        return None
    return names


def _narrowed(root: Path, stored: Sequence[Mapping], head: str, planned: Sequence[str], guards: Sequence[str],
              commands: Mapping, changed: Sequence[str] | None,
              unaffected: Callable[[str], bool] | None = None) -> dict[str, dict]:
    """The result of each id in `planned` after a narrowed run: the failed ids, the touched-tests commands and
    the `guards` run, every other stored pass is carried as itself plus `carried_from`.

    `unaffected` narrows what is carried: when given, a stored pass is carried only for an id it answers True
    for (the run from an all-pass head, where no reviewed failure says what the fix leaves alone).

    A failed touched-tests id (one that stored a `selection`) runs with `VERIFIED_TREE_BASE` set to `head` and
    `VERIFIED_TREE_MEMBERS` to its stored `failed`; a passing one runs with the base alone. A failed one whose
    `failed` cannot stand for the failure (`_failed_names`) runs plainly, its whole original selection, unmarked."""
    by_id = {entry["id"]: entry for entry in stored}
    done: dict[str, dict] = {}
    for item in planned:
        entry = by_id.get(item)
        status = None if entry is None else entry["status"]
        touched = entry is not None and isinstance(entry.get("selection"), dict)
        if (status == "pass" and not touched and item not in guards
                and (unaffected is None or unaffected(item))):
            done[item] = {**entry, "carried_from": entry.get("carried_from", head)}
            continue
        members = None
        if touched and status == "fail":
            members = _failed_names(entry)
            if members is None:  # the failure names no member to rerun: run the id's whole original selection
                done[item] = _run_command(item, commands[item], changed, root)
                continue
        ran = _run_command(item, commands[item], changed, root, base=head if touched else None, members=members)
        done[item] = {**ran, "narrowed": True, "base": head} if status in ("pass", "fail") else ran
    return done


def _rerun_outside(root: Path, head: str, commands: Mapping, results: list[dict],
                   changed: Sequence[str] | None) -> list[dict]:
    """`results` after the one rerun of every failure outside the diff, when the rerun applies."""
    failed = [entry for entry in results if entry["status"] == "fail"]
    if (not failed or changed is None or not all(entry.get("outside_diff") is True for entry in failed)
            or not _clean(root) or _git(["rev-parse", "HEAD"], root) != head):
        return results
    again = {entry["id"]: _run_command(entry["id"], commands[entry["id"]], changed, root)
             for entry in failed}
    unslotted = {item for item, second in again.items() if second.get("no_slot")}
    if unslotted:
        return [again[entry["id"]] if entry["id"] in unslotted else entry for entry in results]
    if not _clean(root) or _git(["rev-parse", "HEAD"], root) != head:
        return results
    kept = []
    for entry in results:
        second = again.get(entry["id"])
        if second is None:
            kept.append(entry)
        elif second["status"] == "pass":
            kept.append({**second, "flaky": entry["summary"],
                         "flaky_members": list(entry.get("failed") or [entry["id"]])})
        else:
            kept.append({**entry, "reran": True})
    return kept


def run(worktree: Path, narrowing: Narrowing | None = None) -> tuple[int, dict]:
    """Run every declared id in `worktree`: (0, verdict document) or (1, error document).

    A failure outside the branch's files is rerun once; a `narrowing` that binds runs the failed ids, the
    touched-tests commands from the pre-fix head and the `pre_commit` guards, and carries the other passes."""
    try:
        root = Path(_git(["rev-parse", "--show-toplevel"], worktree))
        snapshot = _resolved(root)
        policy = _policy(snapshot)
        tree = current_tree(root)
        head = _git(["rev-parse", "HEAD"], root)
        if narrowing is not None and head != narrowing.commit:
            return 1, {"detail": f"the narrowed verification would run at {head}, not at the fix "
                                 f"{narrowing.commit}, so no result was carried",
                       "verdict": "error"}
        if not _clean(root):
            return 0, {"clean": False, "head": head, "results": [], "tree": tree,
                       "verdict": "dirty"}
        tests = snapshot["bindings"]["workflow"].get("tests")
        selecting = [name for name in SELECTION_ENVIRONMENT if os.environ.get(name)]
        hidden_before = None if selecting else hidden_from_status(root, tests)
        ids = _run_ids(policy)
        planned = _plan_of(root, tree, {**policy, "verification": ids})
        reasons = {entry["id"]: entry["reason"] for entry in planned["skipped"]}
        bound = isinstance(policy["before_pull_request"], list)
        earlier = (_synced_since(root, tree, planned, policy)
                   if bound and narrowing is None and not selecting and hidden_before is None else None)
        if earlier is not None:
            if planned["run"]:  # the synced tree is the verified one, so landing can ready it
                _write_atomically(record_path(root), {"schema": SCHEMA, "tree": tree,
                                                      "verification": list(planned["run"])})
            reasons.update({item: SYNC_SKIP_REASON.format(head=earlier) for item in planned["run"]})
            return 0, {"clean": True, "head": head, "synced_since": earlier, "tree": tree,
                       "verdict": "passed",
                       "results": [{"id": item, "status": "skipped",
                                    "summary": reasons[item], "reason": reasons[item]}
                                   for item in ids]}
        commands = snapshot["bindings"]["commands"]
        not_collected = None
        if tests is not None and "record" in tests and "file" in tests["results"]:
            try:  # a stale report is never read as this run's
                _remove(_declared(root, tests["results"]["file"]))
            except VerifiedTreeError as error:
                not_collected = str(error)  # the checks still run: only the timings are given up
        try:  # one read of the merge base gives both the paths the commands select from and the digest key
            base_tree: str | None
            base_tree, changed = base_and_changed_paths(root, policy["integration_branch"], tree)
        except VerifiedTreeError:
            base_tree, changed = None, None
        stored = (None if narrowing is None
                  else _bound(root, narrowing.head, narrowing.commit, narrowing.digest))
        conditions = policy["conditions"]
        phase = None if stored is None else _narrowed(
            root, stored, narrowing.head, [item for item in ids if item not in reasons],
            [item for item in ids if isinstance(conditions.get(item), dict)
             and conditions[item].get("pre_commit") is True], commands, changed,
            None if stored is None or any(entry["status"] == "fail" for entry in stored)
            else _unaffected_by(root, narrowing.head, conditions))
        # a narrowed run whose evidence did not bind runs every id: no stored pass stands in for one
        passes = (_read_passes(record_path(root).with_name(PASSES_NAME))
                  if (narrowing is None or phase is not None) and not selecting and hidden_before is None
                  else [])
        contract = _contract_digest(root, snapshot)
        changed_digest = _changed_digest(changed, base_tree)
        results = []
        repeated: set[str] = set()
        # the id that writes the results file always runs: a skipped one leaves the deleted file unwritten
        report_file = (_declared(root, tests["results"]["file"]) if not_collected is None and tests is not None
                       and "record" in tests and "file" in tests["results"] else None)
        writes_report = set() if report_file is None else {tests["run"]}
        for verification_id in ids:
            if verification_id in reasons:
                reason = reasons[verification_id]
                results.append({"id": verification_id, "status": "skipped",
                                "summary": reason, "reason": reason})
            elif phase is not None:
                results.append(phase[verification_id])
            else:
                earlier = (None if verification_id in writes_report else
                           _same_tree_pass(passes, verification_id, tree,
                                           _command_key(root, commands[verification_id]), contract,
                                           changed_digest))
                if earlier is None:
                    results.append(_run_command(verification_id, commands[verification_id],
                                                changed, root))
                    continue
                reason = SAME_TREE_REASON.format(head=earlier["head"], tree=tree)
                print(f"verified-tree: {verification_id} skipped: {reason}", file=sys.stderr)
                repeated.add(verification_id)
                carried = {"flaky_members": earlier["flaky_members"]} if "flaky_members" in earlier else {}
                results.append({"id": verification_id, "status": "skipped",
                                "summary": reason, "reason": reason, **carried})
        if report_file is not None and not report_file.exists():  # a skipped check may be the one that writes it
            for position, entry in enumerate(results):
                if entry["id"] in repeated:
                    results[position] = _run_command(entry["id"], commands[entry["id"]], changed, root)
                    repeated.discard(entry["id"])
                    if report_file.exists():
                        break
        if repeated and not _base_unmoved(root, policy, base_tree):
            # a fetch moved the merge base while the others ran: a skipped pass was keyed on the old one
            for position, entry in enumerate(results):
                if entry["id"] in repeated:
                    results[position] = _run_command(entry["id"], commands[entry["id"]], changed, root)
            repeated.clear()
        observed = [entry for entry in results if entry["status"] == "fail" and not entry.get("no_slot")]
        if phase is None:
            results = _rerun_outside(root, head, commands, results, changed)
        clean = _clean(root)
        moved = _git(["rev-parse", "HEAD"], root) != head
        verdict = ("failed" if any(entry["status"] == "fail" for entry in results)
                   else "dirty" if moved or not clean else "passed")
        timings = None
        ran_head, ran_tree = head, tree  # what the commands ran at, before a timings commit moves them
        if verdict == "passed":
            commit, timings = (
                (None, {"path": tests["record"]["timings"], "commit": None, "reason": not_collected})
                if not_collected is not None else _record_timings(root, tests, commands, head, changed))
            if commit is not None:
                head, tree = commit, _git(["rev-parse", "HEAD^{tree}"], root)
            else:  # a report command that moved HEAD or dirtied the tree leaves nothing verified
                moved, clean = _git(["rev-parse", "HEAD"], root) != head, _clean(root)
                verdict = "dirty" if moved or not clean else verdict
        passed = [entry["id"] for entry in results
                  if entry["status"] == "pass" or entry["id"] in repeated]
        hidden = hidden_before or (hidden_from_status(root, tests) if not selecting and not moved and clean else None)
        withheld = hidden is not None  # a pass kept after a retry proves the tree; only a hidden file withholds
        if verdict == "passed" and passed and not selecting and not withheld:
            _write_atomically(record_path(root), {"schema": SCHEMA, "tree": tree,
                                                  "verification": passed})
        if selecting:
            print(f"verified-tree: {PASS_NOT_STORED_REASON.format(names=', '.join(selecting))}", file=sys.stderr)
        if hidden is not None:
            print(f"verified-tree: no same-tree pass stored: {hidden}", file=sys.stderr)
        _record_passes(root, ran_head, ran_tree, contract, changed_digest, commands, results,
                       observed=observed, store=not selecting and not moved and clean and hidden is None
                       and _base_unmoved(root, policy, base_tree))
        if not moved:
            try:
                _write_atomically(last_path(root), {"head": head, "results": results,
                                                    "schema": LAST_SCHEMA, "tree": tree})
            except VerifiedTreeError as error:
                print(f"verified-tree: cannot record the results: {error}", file=sys.stderr)
    except (VerifiedTreeError, OSError) as error:
        return 1, {"detail": str(error), "verdict": "error"}
    if bound and verdict == "passed" and not selecting and not withheld:
        _record_pass(root, head, planned["run"])
    return 0, {"clean": clean, "head": head, "results": results, "tree": tree,
               "verdict": verdict, **({"timings": timings} if timings is not None else {}),
               **({"pass_not_stored": PASS_NOT_STORED_REASON.format(names=", ".join(selecting))}
                  if selecting else {})}


def _proof_of(root: Path, head: str) -> dict | None:
    """The branch's kept fail proof when its head is `head` or an ancestor of it; else None.

    `fail_proof` writes the file, `<git common dir>/agent-fail-proof/<percent-encoded branch>.json`."""
    try:
        branch = _git(["symbolic-ref", "--short", "--quiet", "HEAD"], root)
        common = Path(_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], root))
    except VerifiedTreeError:
        return None
    proof = suite_record.read_proof(common / "agent-fail-proof" / f"{urllib.parse.quote(branch, safe='')}.json")
    if proof is None or subprocess.run(["git", "merge-base", "--is-ancestor", proof["head"], head], cwd=root,
                                       capture_output=True, check=False).returncode != 0:
        return None
    return proof


def _declared(root: Path, relative: str) -> Path:
    """`root/relative`, refused when a symbolic link lies on its path, so no write or delete leaves the worktree."""
    here = root
    for part in Path(relative).parts:
        here = here / part
        if here.is_symlink():
            raise VerifiedTreeError(f"{relative} goes through a symbolic link")
    return here


def _report_rows(root: Path, tests: Mapping, commands: Mapping) -> list[dict]:
    """The `tests` rows of the declared report; VerifiedTreeError with the reason when there is none to read."""
    results = tests["results"]
    try:
        if "file" in results:
            raw = _declared(root, results["file"]).read_bytes()
        else:
            command = commands[results["command"]]
            raw = subprocess.run(command["argv"], cwd=command["cwd"], stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=REPORT_SECONDS, check=False).stdout
    except FileNotFoundError:
        raise VerifiedTreeError("the checks run wrote no report") from None
    except (OSError, subprocess.SubprocessError) as error:
        raise VerifiedTreeError(f"the report could not be read: {error}") from None
    try:
        rows = json.loads(raw.decode("utf-8"))["tests"]
        assert isinstance(rows, list) and all(
            isinstance(row, dict) and isinstance(row["name"], str) and isinstance(row["passed"], bool)
            and _number(row["seconds"]) for row in rows)
    except (ValueError, KeyError, TypeError, AssertionError):
        raise VerifiedTreeError("the report is not the common results form") from None
    return rows


def _read_record_file(path: Path, empty: object, kind: type) -> object:
    """The JSON of a record file, `empty` when it does not exist; VerifiedTreeError when it is not a `kind`."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    except (OSError, ValueError) as error:
        raise VerifiedTreeError(f"{path.name} could not be read: {error}") from None
    if not isinstance(value, kind):
        raise VerifiedTreeError(f"{path.name} is not a {kind.__name__}")
    return value


def _commit_record(root: Path, files: Mapping[str, str], head: str) -> str:
    """Write `files` (path -> text) and commit exactly those paths on `head`; the new HEAD. On failure the files are put back."""
    for path in files:
        _declared(root, path)
    if _git(["rev-parse", "HEAD"], root) != head or not _clean(root):
        raise VerifiedTreeError("the tree changed while the report was read")
    before = {path: ((root / path).read_bytes() if (root / path).exists() else None) for path in files}
    try:
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")
        _git(["--literal-pathspecs", "add", "--", *files], root)
        _git(["--literal-pathspecs", "commit", "-q", "-m", TIMINGS_SUBJECT, "--", *files], root)
        return _git(["rev-parse", "HEAD"], root)
    except (VerifiedTreeError, OSError):
        subprocess.run(["git", "--literal-pathspecs", "reset", "-q", "--", *files], cwd=root,
                       capture_output=True, check=False)
        for path, data in before.items():
            if data is None:
                (root / path).unlink(missing_ok=True)
            else:
                (root / path).write_bytes(data)
        raise


def _record_timings(root: Path, tests: Mapping | None, commands: Mapping, head: str,
                    changed: Sequence[str] | None = None) -> tuple[str | None, dict]:
    """The checks run's record of the suite after a passed verdict: (the new HEAD or None, the `timings` member)."""
    record = None if tests is None else tests.get("record")
    if record is None:
        return None, {"path": None, "commit": None, "reason": "the contract declares no test record"}
    path = record["timings"]
    separator = record.get("case_separator")
    try:
        rows = _report_rows(root, tests, commands)
        timings = _read_record_file(_declared(root, path), {}, dict)
        faults = _read_record_file(_declared(root, record["catches"]), [], list)
        reported = {suite_record.path_of(row["name"], separator) for row in rows}
        edited = set(changed or ())  # a changed test file the run reported nothing of is no longer run by it
        merged = suite_record.merge_timings(
            timings, rows, lambda name: (root / name).exists() and not (name in edited and name not in reported),
            separator, tests["paths"])
        proof = _proof_of(root, head)
        if proof is not None:
            faults = suite_record.record_fault(faults, proof["head"], proof["tests"])
        files = {path: suite_record.dump_timings(merged), record["catches"]: suite_record.dump_catches(faults)}
        files = {name: text for name, text in files.items()
                 if not (root / name).is_file() or (root / name).read_text(encoding="utf-8") != text}
        if not files:
            raise VerifiedTreeError("the record is unchanged")
        commit = _commit_record(root, files, head)
        return commit, {"path": path, "commit": commit}
    except (VerifiedTreeError, OSError, KeyError, TypeError) as error:
        return None, {"path": path, "commit": None, "reason": str(error)}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verified-tree", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("check", help="print the plan; is the current tree verified?")
    record_verb = verbs.add_parser("record", help="record a pass against a tree")
    record_verb.add_argument("--tree", required=True, help="the tree the pass verified")
    run_verb = verbs.add_parser("run", help="run every declared id once in a worktree")
    run_verb.add_argument("--worktree-path", required=True, help="the worktree to verify")
    fresh_verb = verbs.add_parser("fresh", help="has the tree changed since a commit?")
    fresh_verb.add_argument("--since", required=True, help="the commit the evidence measured")
    fresh_verb.add_argument("--record", required=True, help="the acceptance record's path")
    return parser


class _UsageError(Exception):
    """A usage error of `run`, which answers as an error verdict instead of exiting 2."""


class _RunParser(argparse.ArgumentParser):
    def error(self, message: str):
        raise _UsageError(message)


def _run_main(argv: Sequence[str]) -> int:
    parser = _RunParser(prog="verified-tree run")
    parser.add_argument("--worktree-path", required=True)
    parser.add_argument("--head")
    parser.add_argument("--commit")
    parser.add_argument("--digest")
    try:
        args = parser.parse_args(argv)
        if len({args.head is None, args.commit is None, args.digest is None}) != 1:
            raise _UsageError("--head, --commit and --digest come together")
    except _UsageError as error:
        status, result = 1, {"detail": f"usage: {error}", "verdict": "error"}
    else:
        narrowing = None if args.head is None else Narrowing(args.head, args.commit, args.digest)
        status, result = run(Path(args.worktree_path), narrowing)
    print(_canonical(result))
    return status


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["run"] and not {"-h", "--help"} & set(argv):
        return _run_main(argv[1:])
    args = _parser().parse_args(argv)
    try:
        if args.verb == "check":
            status, result = 0, check()
        elif args.verb == "fresh":
            status, result = 0, fresh(args.since, args.record)
        else:
            status, result = record(args.tree)
    except VerifiedTreeError as error:
        print(f"verified-tree: {error}", file=sys.stderr)
        return ERROR_EXIT
    print(_canonical(result))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
