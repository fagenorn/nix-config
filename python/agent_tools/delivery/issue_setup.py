"""`issue-setup`: the reads and writes an engine setup of one issue makes.

Every call prints exactly one compact JSON object on one stdout line with a `verdict`.
Exit 0 carries any verdict but `error`; exit 1 is `error` (`{verdict, error, transient,
detail}`, `error` the closed code, `transient` true for a failure worth retrying); a usage
error is exit 2 with `error` `usage`.

`preflight --repo-root <path> --issue <n> [--holder <h>]` prints `{verdict, branch, worktree_path,
integration_branch, base, issue_text, plan, pr, published, detail}`. `base` is the revision the issue's own work is measured from
(`git diff <base>...HEAD` is that work): `origin/<integration>`, or, for a run whose `stack.json` the holder names, the
blocker's current tip, else the recorded blocker head when it is dropped (`blocker_reading.own_base`),
so no review reads the blocker's change as the issue's. The branch is `issue-branch`'s (it fetches
origin). The verdict is the first gate that refuses, in this order: `closed` (the issue is
not open), `parked` (it carries the label `needs-verification` or `parked`), `duplicate` (a
merged pull request whose closing references list the issue; one that only mentions it does
not count), `open-pr` (an open pull request found by searching the issue number whose head
is not the branch and is not closable, see below); else `clear`. `pr` is the number for `duplicate` and `open-pr`. `merged_refs` is
`[{number, closes}]`, one per merged pull request the search found, in order, `closes` true only when
its closing references list the issue. `published` is the number of the open pull request headed at the issue
branch into the integration branch, or null when there is none (one into another base does not count): it is read
with `gh pr list --repo <slug> --head <branch> --state open --json number,baseRefName`, as `landing pull` reads
it, and does not change the verdict. A forge failure of that read is the forge error of the other reads. Preflight
holds `read`, so every walk runs it again and the number is never carried stale into a later one.
An open pull request on a retired branch (`retiredbranch.<b>.run` in the clone's git config, `issue_branch.retired_branches`:
no live run holds it) that is headed in this repository (`isCrossRepository` false; a fork's same-named branch is not) and
whose branch is one of this issue's own under `vcs.branch_pattern` (another issue's retired pull request that only
mentions this one is not) is closable and does not refuse: when the gates before `open-pr` pass, preflight closes each with one
`gh pr close <n> --repo <slug> --comment <text>` (the text says the run that retired the branch has ended and names the
run's branch and its `published` pull request), reports the numbers as `closed_pulls` and goes on, so the next walk no
longer lists it as open. A failed close is the forge error of the other reads.

`plan-preflight --repo-root <path> --issue <n> --branch <b> --worktree-path <p> [--holder <h>]` takes a holder only to find
the run's `stack.json`: it runs
`preflight` (same verdicts, exit codes and forge reads) for the branch and worktree the setup adopted, which
it is handed and never derives again (a title edited since may select another branch), and prints its members
but `merged_refs`, plus `routed`, `route_detail` and `adopted`.
`adopted` is `{branch, merge_base, commits}` (`commits` the `{sha, subject}` of the branch's commits beyond its
merge base with `origin/<integration>`, oldest first), or null when the worktree is absent or the branch holds none.
A run with a `stack.json` (a stacked issue, ADR-delivery-040) counts them beyond the recorded blocker head instead, which
is then the `merge_base`, so the blocker's commits are never shown as the dependent's own.
`routed` is `router`'s document at `planning` for the paths the issue text names (the lane rule's path
grammar after a `:<line>` reference is dropped; a file the issue proposes to create counts), read in the
issue worktree, never `--repo-root`; it is null, with `route_detail` saying why, when the text names no
path, the worktree does not exist or the router refuses. Neither changes the verdict.

`worktree --repo-root <path> --branch <b> --worktree-path <p> [--holder <h>]` prints `{verdict, worktree,
branch, head, base_sha, status, detail}` after `git fetch origin`. It makes or adopts the
worktree: an existing worktree on the branch is adopted; else the local branch is added at
`<p>`; else the remote branch; else the branch is made from the integration branch
(`made`); a run whose `stack.json` the holder names makes the branch at the recorded blocker head instead: `made` with
`base_sha` that head, `stacked` the blocker's issue number and a detail that says so; an existing branch of such a run
that does not hold that head is `mismatch`, never adopted. `dirty` reports a worktree on the branch with changes (`status` holds the first 40
lines of `git status --porcelain`); `mismatch` is `<p>` on another branch, the branch
checked out at another path, or a detached HEAD that is not at the branch tip with a clean
tree. A clean detached HEAD at the branch tip is switched back to the branch (`adopted`).
It never resets, cleans, restores, stashes or deletes.

`stack-sync --holder <h> --issue <n> --worktree-path <p>` brings a stacked run's blocker up to date in the worktree
(ADR-delivery-040), at a stage boundary. The run `<h>` names has no `stack.json`: `free`. The tip is the blocker
branch's, or, once the blocker has landed (`blocker_reading.blocker_state`), `origin/<integration>`'s commit, which holds
all its work. HEAD already holds the tip: `current`. Else `git merge --no-ff <tip>` with the message `Merge #<blocker> head
into <branch>` (`Merge origin/<integration> into <branch>` once landed): `merged` with `head`; a conflict aborts the merge
and is `conflict` with the unmerged `files`, so a resolver is given the tip to merge in either state. A merge already in
progress in the worktree is never aborted: it is `error`. Every answer but `free` names the `blocker`, its `branch` and
the `tip`. Which tip the run last took in is read from git ancestry each time, never
stored, so a run cut between the merge and its result answers `current` on its next visit. A blocker branch that is
gone, or reset so that it no longer holds the recorded head, while the blocker is unlanded is `dropped`, with the `blocker`,
its `branch` and a detail that names `#<blocker>` and the reason (`blocker_reading.blocker_state`'s text); a merge git
refuses for another reason is `error`. Once the blocker has landed, a `merged` or `current` answer also renumbers the branch's
records against the tip, an `origin/<integration>` commit, as `integration-sync` does (`renumbered`, `report`, `renumber_refused`
below); a live blocker's head is not main, so nothing is renumbered against it.

`stack-landed --holder <h> --issue <n> --worktree-path <p>` is the landing gate of a stacked run (ADR-delivery-040), after
`git fetch origin`: the run `<h>` names has no `stack.json`: `free`. Its blocker is live and unlanded: `waiting`, with the
blocker's `tip`. Its blocker has landed (`blocker_reading.blocker_state`) and HEAD already holds `origin/<integration>`:
`landed`; else `git merge --no-ff origin/<integration>`, which holds the blocker: `merged` with `head`, or, once the merge is
aborted, `conflict` with the unmerged `files`. A blocker that was dropped is `dropped`, naming `#<blocker>`; a git failure is
`error`. After `merged` or `landed` the branch's records are renumbered against `origin/<integration>` as `integration-sync` does
(`renumbered`, `report`, `renumber_refused`); a `landed` answer that renumbered is `merged` with the new `head`, so the run is
verified again before it lands.

`integration-sync --holder <h> --issue <n> --branch <b> --worktree-path <p>` is the re-entry sync of a continued verification
(issue 2301): it takes `origin/<integration>` into the branch when the branch is behind it. It is also the re-entry sync of a refused
merge review (`sync-review`, `sync-fix`): first, before the stacked read and any fetch, a branch that holds the merge
`land_tally.held_refusal` names is `unreviewed` with `merge_commit` and one `named` entry, merging and fetching nothing
(issue 2389); a ledger it cannot read, or a holder naming no run, is `error`. A stacked run is `stacked`, with its
`blocker`, read before any fetch and left to `stack-sync`. A worktree not on `<b>` is `error`, before any fetch. Else the
integration branch is fetched by an explicit refspec (a failed fetch is `error`, never `current`); HEAD already holding
`origin/<integration>` is `current`; else `fail_proof.sync_branch` merges it in (`--no-ff --commit`, its result checked):
`merged` with `head`, and `behind`, the commits the branch was behind. A conflict is aborted, leaving HEAD, the index and the
tree as they were; a merge in progress is left untouched; an ignored local file at a path main adds is never overwritten; each
is `behind`, with `files` (empty unless a conflict) and one `named` entry (`finding` the gap, `restates` the reason).
After a `merged` or `current` answer (never after a conflict) the branch's own ADR numbers are made distinct from main's: each
record HEAD added whose number `origin/<integration>` also uses (`adr_number.taken`, read from git on each visit, never stored, so
a run cut after the merge renumbers on its next `current`) is renumbered by `adr_number.renumber` in one commit, `Renumber
<from> to <to> after taking in main` (`branch_renumber`). It runs from a clean tree only: no uncommitted change, untracked files
included whatever `status.showUntrackedFiles` says, and no merge in progress. It is all or nothing: a refusal or a failed
commit puts the worktree back at the HEAD it started from. The answer then gains `renumbered` (`{from, to, record, commit}`
of each move made now), the new `head` and the same sentences in `detail`; its `report` names every renumber commit the
branch holds beyond main, so a move whose answer a cut run never stored is still reported. A refusal of the tool, a dirty tree
or a merge in progress is `error` `renumber_refused` (nothing committed), with one `named` entry (`finding` the record that
shares its number with main's, `restates` `adr-number refused: <code> (<detail>)`, or the dirty tree) that a procedure's `error`
route reads into the stop, so continue-sync stops at out-of-date naming the tool's reason. `outline-lanes` renumbers the same
way after it takes main in, before it makes any lane, and `fail-proof`'s sync of a branch does so before it selects the tests.

`worktree-check` takes the same flags (the holder changes nothing it judges) and makes the same judgement with no fetch and no
change: `absent`, `adopted`, `dirty` or `mismatch`. A clean detached HEAD at the branch tip is
`absent` there, so a recheck runs `worktree`, which reattaches it.

`note --repo <owner/name> --issue <n> --obsolete-facts <text>` posts `<text>` as one issue
comment: `{verdict: "posted", comment_id}`.

`plan-read --issue <n> --worktree-path <p> --task-numbers <json>` prints `{verdict: "read", text, digest}`: the plan the
planner wrote under `<p>/.superpowers/plans/issue-<n>/` (`plan.md`, then `task-<k>.md` for each k of the JSON list of
distinct positive integers the planner declared, in order of k under `## task-<k>.md`; another task file there, left by
an earlier plan, is never read) with its edges trimmed, and the first 16 hex digits of the SHA-256 of that text. Each
directory below `<p>` is opened relative to its parent's descriptor with no-follow semantics and only regular files
are read (a link on the way is `error` `plan_unsafe`, so is a directory or a pipe named like a plan file); a missing
`plan.md` or declared task file is `error` `plan_missing`. The files together are bounded by `PLAN_LIMIT` characters
(one comment's budget): a larger plan is `error` `plan_too_large` before any review. The review reads this text, so the
plan that is reviewed is the one `plan-note` posts.

`plan-note --repo <owner/name> --issue <n> --worktree-path <p> --holder <h> --digest <d> --task-numbers <json>` reads
the plan again and refuses with `error` `plan_changed` when its digest is not `<d>` (the files changed after the
review). Else it posts the text as one comment whose first line is `<!-- engine-plan:<digest> run:<h> -->`, `<h>` the
holder of the run that approved it: `{verdict: "posted", comment_id}`. The latest comment of the issue that carries
`<h>` answers a retry only when its whole body is that line and this text, so a retry after an interrupted post adds
no second comment, and an older plan comment of the run or an edited one never stands for the current one. It then
records the comment's id, the digest and `<h>` in `approved.json` beside the plan. The plan travels by reference (the
path), never as an argument, so no word in it reaches the lifecycle guard.

The outline route (D6) keeps the outline in the run store of the root run, never in the worktree, so each of
`outline-read`, `outline-note`, `outline-preflight`, `outline-slice`, `outline-together` and `outline-built` takes `--holder <h>` and
`--issue <n>` (and nothing longer): no outline or setup text is put on a command line. A holder or issue that names no
such root run is `error` `run_unknown`; a store lacking what the command reads is `error` `plan_missing`.

`outline-read --holder <h> --issue <n>` prints `{verdict: "read", text, digest}`: the latest outline reply rendered
(`outline_record.render`) and the digest of that text. It refuses no length: the design review reads any outline.

`outline-note --repo <owner/name> --issue <n> --holder <h> --digest <d>` renders the latest outline again and refuses
with `error` `plan_changed` when its digest is not `<d>`, and with `error` `plan_too_large` above `PLAN_LIMIT` (the
forge's limit, applied only at publication); neither posts. Else it posts the text once per run under the plan marker
(a retry finds the run's own comment) and prints the approved record `{verdict: "posted", comment_id, digest, text,
outline, reads, ...snapshot}`: the reply, the files the planner sessions read and the setup facts the build is given.
It writes nothing in the worktree. `outline-note-check` takes the same arguments, posts nothing and prints the same
record when the run's own comment of this outline exists, else `{verdict: "absent"}` (the check of the mutating
`outline-note` step: the claim is renewed before the comment is published).

`outline-preflight --holder <h> --issue <n>` prints `{verdict: "clear", worktree_path, branch, integration_branch, base,
slices, digest}` (`base` as `preflight`'s), `slices` the approved slices' numbers in order and `digest` the approved outline's. The location is the
approved record's, never derived again.

`outline-lanes --holder <h> --issue <n>` first reads the trial switches the root run recorded on its first `run_started`
event (`engine_trials.recorded`: a continue keeps the arm whatever the host sets later): with `one-builder` on it prints
`{verdict: "together"}`, makes no lane worktree or branch and does none of the fetch or merge below. With it off it splits the
approved slices into lanes (`outline_lanes.lanes`). One lane is
`{verdict: "one"}`: the slices build one after another in the issue worktree. Several are `{verdict: "several", lanes}`,
`lanes` each lane's first slice number in order, after it made, or found, a worktree and a branch for each lane: the
worktree `<worktree>-lane-<digest8>-<k>` (a sibling of the issue worktree) on the branch `<branch>-lane-<digest8>-<k>`,
`<digest8>` the first eight characters of the approved digest and `k` the lane's place from 1, both made from the issue
branch head. A lane whose slices are all built under the approved digest gets none made. Before it makes any lane,
and only when at least one lane to build has no worktree, branch or path yet (a lane that exists is reused at its own
head, so a retry never moves the issue branch under it), it checks that the issue worktree is on the approved branch
(else `error` `branch_mismatch`, nothing merged), fetches `origin/<integration>` into its tracking ref and, when the issue worktree's HEAD
is a strict ancestor of it (the branch holds no commit of its own and is behind), fast-forwards HEAD with
`git merge --ff-only`, so every lane starts from a head that holds current main. A branch that already contains
origin/<integration> takes in nothing. Once main is in, the branch's records whose number main also uses are renumbered as `integration-sync` does (`error` `renumber_refused` when it cannot), before any lane forks. A branch that is behind it and has commits of its own takes it in with
`git merge --no-ff` (the message `Merge origin/<integration> into <branch>`). When that merge leaves unmerged paths it is
aborted (`git merge --abort`), so the issue worktree is clean at its pre-merge head, no lane worktree or branch is made,
and the step prints `{verdict: "conflict", against: "origin/<integration>", files}`; a merge that fails without an
unmerged path is `error` `merge_failed`, with the MERGE_HEAD it left aborted; a merge already in progress in the issue
worktree (the owner's, on a conflict) is never started over or aborted: `error` `merge_failed`. The build ends at the `slice-conflict` stop, which
re-enters `lanes`, and what the owner does before continuing depends on the stop's output. A conflict with main (it carries
`against`): in the issue worktree run `git merge origin/<integration>`, resolve the named files and commit, then
`engine deliver <issue>`; the re-entered step finds main contained (a no-op) and makes the lanes from that head. A conflict
between slices (it carries `slice` and `lane`, from `outline-merge`): merge the named slice's lane branch into the issue
branch by hand and resolve it, then continue. A failed fetch is `error` `git_failed` (transient true), which ends at the
`setup` route. An existing lane worktree is reused only when it is on its lane branch, else `error` `lane_mismatch`.

`outline-lane --holder <h> --issue <n> --item <k>` prints `{verdict: "read", slices}`, the numbers of the slices of the
lane whose first slice is `k`, in order; a `k` that starts no lane is `error` `lane_unknown`.

`outline-merge --holder <h> --issue <n>` merges the built slices into the issue branch in slice order: each slice
whose built commit is not yet an ancestor of the issue worktree's HEAD gets `git merge --no-ff <commit>`, with the
message `Merge slice <k> of issue <n>`. Once every slice's commit is in HEAD it removes the lane worktrees and deletes
the lane branches (`git branch -d`). It prints `{verdict: "merged", merged}`, `merged` the slices it merged now, none on a
repeat. A slice without a done build is `error` `slice_unbuilt`; a merge that fails without an unmerged path (the signing of
its commit failed, for one) is aborted too when it left a MERGE_HEAD, and is `error` `merge_failed` with git's stderr, every
lane kept: the build ends at the `task` stop, which re-enters `lanes`. A merge
that leaves unmerged paths (`git diff --name-only --diff-filter=U`) is aborted (`git merge --abort`), so the issue worktree
is clean at its pre-merge head, and prints `{verdict: "conflict", slice, lane, files}`: the slice, its lane's slices and the
conflicting files. Every lane worktree and branch is kept; a later visit, after the owner's resolution, merges only the
slices not yet in HEAD and removes them.

`outline-slice --holder <h> --issue <n> --item <k>` prints `{verdict: "built"}` when slice `k` has a done build made
under the approved outline's digest (a build made under an earlier approved outline never counts), else
`{verdict: "read", digest, worktree_path, branch, integration_branch, slice, outline, merged_refs, routed,
route_detail, reads, diff, commits}` from the approved record (`diff` is `git diff <base>...HEAD` in
the worktree, `commits` the `{sha, subject}` of the commits the branch already holds beyond that base, `<base>` being
`origin/<integration>` or a stacked run's `base` as `preflight` gives it); a `k` the approved outline lacks is `error` `slice_unknown`.
With several lanes `worktree_path` and `branch` are those of slice `k`'s lane and `commits` are the lane's own non-merge
commits that are in neither the issue branch nor origin/<integration>: the lane's earlier slices only. `diff` is taken in
the lane worktree against a base tree, the merge (`git merge-tree --write-tree`) of the merge bases of HEAD and the
issue branch with the merge base of HEAD and origin/<integration> (where the lane forked plus the main it took in; the
issue branch's own head is not used, for it may have taken in main since the lane forked): a lane that took no newer main gets the tree it forked
from, and a lane that merged main shows no main change. When that merge-tree conflicts, `diff` is the patches
of the lane's own non-merge commits.

`outline-together --holder <h> --issue <n> [--repo-root <path>]` is the read of the one session the `one-builder` switch
gives the build: `{verdict: "built"}` when every approved slice is in `outline_record.built` under the approved digest
(with an entry for each criterion assigned to it, as for `outline-slice`) and its commit is in the issue branch, else `{verdict: "read", digest,
worktree_path, branch, integration_branch, slices, outline, merged_refs, routed, route_detail, reads, diff, commits,
fail_proof}`: `slices` the unbuilt approved slices in outline order, the rest as `outline-slice`'s single-lane read of the
issue worktree.

`open-findings --holder <h> --issue <n>` prints `{verdict: "read", findings, text?}` for the revise step of a plan or outline
route: `findings` those of the run's latest review (a first review or a re-review), `[]` when it has none, and, on an
outline route, `text` the latest outline rendered; an outline refused at its mapping before any review has one finding
naming the refusal. A plan-refused stop re-enters this step.

`criteria-form --repo-root <path> --repo <owner/name> --issue <n>` reads the issue body from the forge and prints
`{verdict, detail}`: `plain` when the `Acceptance criteria` sections, outside fences, hold plain `AC<n>` lines
(`issue_body.plain_ids`) and no checkbox criterion, whose `detail` names the form the outline route reads
(`- [ ] [code|evidence|human|note] ... — measured: ...`); `undeclared` when an `[evidence]` criterion's
`command:` (`issue_body.command_clause`) is an id the contract at `--repo-root` does not declare, whose `detail`
names each criterion and id and says to fix the id, name a declared command, or write the check in prose for a person
(a prose command is `clear`: the hold asks for it later, issue 2183); `no-criteria` when the body holds no checkbox
criterion as `holding.criteria` reads it (the reader close-out's `hold-facts` grades by: the first `Acceptance criteria`
section, outside fences), checked after `plain`, whose `detail` says the issue has no acceptance criteria, names the first `Acceptance criteria` heading's line
(`issue_body.first_acceptance_heading`) when there is one, so the owner fixes that section, and names the
checkbox form and whose `named` (finding `no acceptance criteria`) the stop line names (issue 2305);
a refused contract is `refused` or `error`; otherwise `clear`.

`outline-built --holder <h> --issue <n>` prints the build result of all slices, `{verdict: "built", status: "done",
start_head, commit, acceptance, sensitive, ineligible: false, notes, tests}`: the first slice's start, the head of the
issue branch (the merged head when the slices built in lanes), `notes` each slice's notes followed by `Holds: <the commit its build reported in `holds`>` and, for each approved criterion in order, its acceptance entry from the build of the slice the outline
assigns it to (none at all for an outline with no criterion); a slice without a done build is `error`
`slice_unbuilt`, and a criterion whose slice returned no entry for it is `error` `acceptance_missing`. Git output is
decoded as UTF-8 with undecodable bytes replaced.

`preflight` prints `plan` too: with `--holder <h>`, the text of the plan the run `<h>` approved, else `""`. The
implementer is given that text, never a comment it picks by its marker: `plan` is the body of the comment
`approved.json` names, and only while that body still is the marker line of the recorded digest and run followed by
text of that digest, so a later comment that merely carries a marker and an edit of the approved comment are no plan.

`worktree` also makes git ignore `.superpowers/` in the repository (its `info/exclude`) when no rule does, so the
planner's untracked files never keep the worktree from being removed after the merge.

`read --repo-root <path> --repo <owner/name> --issue <n>` prints
`{verdict: "read", text, body, marked, lane_paths}`: `text` is `issue_text(issue, comments)`
(the title, the body and every comment in order), `body` the issue body (`""` when null),
`marked` whether the body carries a look marker (`look_marker`), and `lane_paths` the
repository's lane path sets (`lane_paths`, null when none are declared). The engine's lane
step grades these members by the lane rule.

`lane --repo-root <path> --repo <owner/name> --issue <n>` prints `{verdict, reason}`, `verdict`
`direct` or `standard`: the lane rule (`lane_rule`) applied to the issue body, the look marker
read by `look_marker`, and the repository's `.github/lane-paths.json`. That file is
`{"version": 1, "sets": {<name>: [<entry>, ...]}}`: each name matches `[a-z0-9][a-z0-9-]*`,
each set is a non-empty list of path entries (a directory ends in `/`; no leading `/`, no `.`
or `..` segment). A missing or malformed file declares no lane paths, so every issue is standard.

`branch-head --worktree-path <p> --branch <b>` prints `{verdict: "read", began_from}`, the full sha of the local
branch (`rereview_brief.branch_head`), read before a fix starts. A worktree that is not a repository, or a branch it
does not hold, is `error` `git_failed`.

`rereview-brief --worktree-path <p> --branch <b> --began-from <h> --start-head <s> --commit <c> --notes <text>
[--head <r>]` (the first six required) prints the verdict of `rereview_brief.judge` on a fix's reported start head,
commit and notes against the head it began from: `filled`, `empty` or `unfillable`, whose result shapes and causes are
that module's contract. A blank `--began-from` (no head was recorded) is filled from `--start-head`, else from `--head`
(the head the review's checks ran on), or is `unfillable` naming the missing head when neither names a commit. A worktree that is not a repository, a branch it does not hold, or a non-blank
`--began-from` that names no commit is `error` `git_failed`. It only reads git.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from agent_tools.claims import issue_body
from agent_tools.delivery import (blocker_reading, branch_renumber, engine_graders, engine_ledger, engine_trials, holding, issue_branch,issue_reads, land_tally, lane_rule, look_marker, outline_builds, outline_lanes,
                                  outline_record, planner_reads, rereview_brief, router, session_spend, stacked_branch, stdin_args)
from agent_tools.delivery import fail_proof as proof  # `fail_proof` is this module's own function
from agent_tools.project_contract import agent_platform, resolve_project
from agent_tools.system import forge_api

GIT_TIMEOUT = 120
STATUS_LINES = 40
LANE_PATHS = ".github/lane-paths.json"
PARKED_LABELS = ("needs-verification", "parked")
PLAN_DIRECTORY = ".superpowers/plans"
# The characters of plan text one issue comment can hold with its marker line (the forge refuses a body over 65,536).
PLAN_LIMIT = 60000
# Beside the plan: which comment holds the plan the run approved (`plan-note` writes it, `preflight` verifies it).
PLAN_APPROVED = "approved.json"
APPROVED_LIMIT = 4096
# The first line of a plan comment, with the digest of the plan text it holds: the implementer's brief names it.
PLAN_MARKER = "<!-- engine-plan:"
# Between the digest and the closing of the first line, the run that approved the plan: its holder.
PLAN_RUN = " run:"
PR_FIELDS = "number,state,headRefName,closingIssuesReferences,isCrossRepository"
HEAD_FIELDS = "number,baseRefName"
# The variables that select another repository than the one `-C` names (a copy of the engine's list).
REPOSITORY_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                  "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                  "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE")


class Failure(Exception):
    """A closed failure: the code, its detail, whether a retry may succeed and, when given, the `named` restated findings
    `main` emits with the error (`engine_rounds.stop_names` reads them off the stored result)."""

    def __init__(self, code: str, detail: object, transient: bool = False, named: list[dict] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.transient = transient
        self.named = named


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        emit({"verdict": "error", "error": "usage", "transient": False, "detail": message})
        raise SystemExit(2)


def emit(value: Mapping) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def issue_text(issue: Mapping, comments: Sequence[Mapping]) -> str:
    """The title, the body, then each comment under `## Comment <index>`, in order."""
    parts = [f"# {issue.get('title') or ''}", issue.get("body") or ""]
    for index, comment in enumerate(comments, 1):
        parts += [f"## Comment {index}", comment.get("body") or ""]
    return "\n\n".join(parts)


def judge(issue: Mapping, pulls: Sequence[Mapping], branch: str, number: int,
          closable: Collection[int]) -> tuple[str, int | None]:
    """The first refusing gate for the issue, with the pull request number when one decides it. An open pull
    request whose number is in `closable` does not refuse."""
    if str(issue.get("state", "")).lower() != "open":
        return "closed", None
    if any(label.get("name") in PARKED_LABELS for label in issue.get("labels") or ()):
        return "parked", None
    for pull in pulls:
        referenced = {ref.get("number") for ref in pull.get("closingIssuesReferences") or ()}
        if pull.get("state") == "MERGED" and number in referenced:
            return "duplicate", pull.get("number")
    for pull in pulls:
        if pull.get("state") == "OPEN" and pull.get("headRefName") != branch and pull.get("number") not in closable:
            return "open-pr", pull.get("number")
    return "clear", None


def merged_refs(pulls: Sequence[Mapping], number: int) -> list[dict]:
    """Each merged pull request, in list order, with whether its closing references list the issue."""
    return [{"number": pull.get("number"),
             "closes": number in {ref.get("number") for ref in pull.get("closingIssuesReferences") or ()}}
            for pull in pulls if pull.get("state") == "MERGED"]


# A `:<line>` or `:<from>-<to>` reference after an extension, which the path grammar would refuse whole.
LINE_REF = re.compile(r"(\.[A-Za-z][A-Za-z0-9]{0,9}):\d+(?:[-:]\d+)?(?![\w/])")


def planning_paths(text: str) -> list[str]:
    """The paths the issue text names by the lane rule's grammar, line references dropped, no existence test."""
    return sorted(set(lane_rule.named_paths(LINE_REF.sub(r"\1", text))))


def _refusal(refusal: issue_branch.BranchRefusal) -> Failure:
    """`issue-branch`'s refusal as a failure; a forge failure it wrapped keeps its own flag."""
    wrapped = refusal.detail if isinstance(refusal.detail, dict) else {}
    return Failure(refusal.code, refusal.detail, refusal.transient or wrapped.get("transient") is True)


def _forge_failure(error: forge_api.ForgeError) -> Failure:
    return Failure(error.code, error.detail, error.transient)


_issue = issue_reads.issue
_comments = issue_reads.comments


def _resolve(repo_root: str) -> dict:
    try:
        return resolve_project.resolve(repo_root)
    except resolve_project.ContractError as error:
        raise Failure("resolver_refused", {"code": error.code, "repair_id": error.repair_id,
                                           "violations": error.violations}) from None


def fail_proof(snapshot: Mapping) -> str:
    """Who proves that the tests fail without the change (issue 2139): `engine` when the contract declares
    `workflow.tests` with its `paths` and `run`, else `builder`, whose prompt keeps its own removal run."""
    tests = snapshot["bindings"]["workflow"].get("tests")
    return "engine" if isinstance(tests, Mapping) and tests.get("paths") and tests.get("run") else "builder"


def preflight(args: argparse.Namespace) -> dict:
    snapshot = _resolve(args.repo_root)
    try:
        derived = issue_branch.derive(args.repo_root, args.issue)
    except issue_branch.BranchRefusal as refusal:
        raise _refusal(refusal) from None
    out = _judged(args, snapshot, derived)
    out["base"] = own_base(args.holder, args.repo_root, out["integration_branch"])
    return out


def _judged(args: argparse.Namespace, snapshot: Mapping, derived: Mapping) -> dict:
    """`preflight`'s report for the issue on the `derived` branch and worktree path."""
    slug = snapshot["bindings"]["tracker"]["repo_slug"]
    branch = derived["branch"]
    try:
        issue = _issue(slug, args.issue)
        pulls = forge_api.gh_json(["pr", "list", "--repo", slug, "--state", "all", "--search",
                                   str(args.issue), "--json", PR_FIELDS])
        if not isinstance(pulls, list):
            raise forge_api.ForgeError("payload_invalid", "pull request list is not an array")
        comments = _comments(slug, args.issue)
        headed = forge_api.gh_json(["pr", "list", "--repo", slug, "--head", branch, "--state", "open",
                                    "--json", HEAD_FIELDS])
        if not isinstance(headed, list) or not all(isinstance(entry, dict) for entry in headed):
            raise forge_api.ForgeError("payload_invalid", "pull request list is not an array of objects")
    except forge_api.ForgeError as error:
        raise _forge_failure(error) from None
    integration = snapshot["bindings"]["vcs"]["integration_branch"]
    published = next((entry.get("number") for entry in headed if entry.get("baseRefName") == integration), None)
    try:
        retired = issue_branch.retired_branches(snapshot["project"]["root"])
    except issue_branch.BranchRefusal as refusal:
        raise _refusal(refusal) from None
    own = issue_branch.matcher(snapshot["bindings"]["vcs"]["branch_pattern"], args.issue)
    closable = [pull for pull in pulls if own and pull.get("state") == "OPEN" and pull.get("isCrossRepository") is False
                and pull.get("headRefName") in retired and pull.get("headRefName") != branch
                and own.fullmatch(str(pull.get("headRefName")))]
    verdict, pr = judge(issue, pulls, branch, args.issue, {pull.get("number") for pull in closable})
    closed_pulls = []
    if verdict in ("clear", "open-pr"):
        for pull in closable:
            text = (f"The run that retired branch {pull.get('headRefName')} has ended, so this pull request is closed. "
                    f"The issue's run now works on branch {branch}"
                    + (f" (pull request #{published})." if published is not None else "."))
            try:
                forge_api.run_gh(["pr", "close", str(pull.get("number")), "--repo", slug, "--comment", text])
            except forge_api.ForgeError as error:
                raise _forge_failure(error) from None
            closed_pulls.append(pull.get("number"))
    plan = approved_plan(derived["worktree_path"], args.issue, args.holder, comments) if args.holder else ""
    detail = {"clear": "the issue may be delivered", "closed": "the issue is not open",
              "parked": "the issue is parked or awaits verification",
              "duplicate": f"pull request {pr} merged and closes the issue",
              "open-pr": f"pull request {pr} is open for the issue on another branch"}[verdict]
    return {"verdict": verdict, "branch": branch, "worktree_path": derived["worktree_path"],
            "integration_branch": integration,
            "issue_text": issue_text(issue, comments), "plan": plan, "pr": pr, "published": published,
            "detail": detail, "merged_refs": merged_refs(pulls, args.issue), "fail_proof": fail_proof(snapshot),
            "closed_pulls": closed_pulls}


def run_stack(holder: str | None) -> stacked_branch.Stack | None:
    """The `stack.json` of the root run `holder` (`<host>/<run id>`) names, None when it names none or the run has none."""
    name = holder.partition("/")[2] if holder else ""
    if "/" not in (holder or "") or name in ("", ".", "..") or "/" in name:
        return None
    try:
        return stacked_branch.read(engine_ledger.runs_root() / name)
    except stacked_branch.StackError as error:
        raise Failure("stack_invalid", str(error)) from None


def stack_sync(args: argparse.Namespace) -> dict:
    """Bring the blocker branch's tip of a stacked run into the worktree (see `stack-sync`)."""
    stack = run_stack(args.holder)
    if stack is None:
        return {"verdict": "free", "detail": "the run is not stacked"}
    path = args.worktree_path
    integration = _resolve(path)["bindings"]["vcs"]["integration_branch"]
    try:
        reading = blocker_reading.blocker_state(stack, Path(path), integration)
    except stacked_branch.StackError as error:
        raise Failure("git_failed", str(error)) from None
    if reading.state == "dropped":
        return {"verdict": "dropped", "blocker": stack.blocker, "branch": stack.branch, "detail": reading.detail}
    tip = reading.tip
    landed = reading.state == "landed"  # the integration commit holds the blocker's work: it is what the run takes in
    what = f"origin/{integration} {tip[:12]}, which holds #{stack.blocker}" if landed else f"the head {tip[:12]} of #{stack.blocker}"
    out = {"blocker": stack.blocker, "branch": stack.branch, "tip": tip}
    own = (lambda answer: _with_renumber(answer, path, tip)) if landed else (lambda answer: answer)  # a live head is not main
    if _git(path, "merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode == 0:
        return own({**out, "verdict": "current", "detail": f"HEAD holds {what}"})
    message = f"Merge origin/{integration} into {{here}}" if landed else f"Merge #{stack.blocker} head into {{here}}"
    merged = {**out, **_merge_in(path, tip, message, what)}
    return own(merged) if merged["verdict"] == "merged" else merged


def _merge_in(path: str, ref: str, message: str, what: str) -> dict:
    """`git merge --no-ff ref` in `path` (`{here}` in `message` is its branch): the `merged` answer with the new `head`, or
    the `conflict` answer with the unmerged `files` once the merge is aborted; a merge git refuses otherwise is a Failure."""
    if _git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        # a merge already in progress holds work (a resolution begun) that an abort would discard: it is left as it is
        raise Failure("git_failed", f"a merge is already in progress in {path}; conclude or abort it before {what} is merged")
    here = _git(path, "branch", "--show-current").stdout.strip() or "HEAD"
    done = _git(path, "merge", "--no-ff", "-m", message.format(here=here), ref, check=False)
    if done.returncode == 0:
        return {"verdict": "merged", "head": _git(path, "rev-parse", "HEAD").stdout.strip(), "detail": f"merged {what}"}
    if _git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode != 0:
        raise Failure("git_failed", (done.stderr or done.stdout).strip())
    files = _git(path, "diff", "--name-only", "--diff-filter=U").stdout.split()
    _git(path, "merge", "--abort")
    return {"verdict": "conflict", "files": files, "detail": f"merging {what} conflicts in {', '.join(files)}"}


def stack_landed(args: argparse.Namespace) -> dict:
    """The landing gate of a stacked run: its blocker must have landed, and HEAD must hold the integration branch that holds it
    (see `stack-landed`)."""
    stack = run_stack(args.holder)
    if stack is None:
        return {"verdict": "free", "detail": "the run is not stacked"}
    path = args.worktree_path
    integration = _resolve(path)["bindings"]["vcs"]["integration_branch"]
    try:  # beside the blocker's own landing, which fetches the same repository: a lost race is run once more
        issue_branch.fetch_origin(path)
    except issue_branch.BranchRefusal as refusal:
        raise _refusal(refusal) from None
    try:
        reading = blocker_reading.blocker_state(stack, Path(path), integration)
    except stacked_branch.StackError as error:
        raise Failure("git_failed", str(error)) from None
    out = {"blocker": stack.blocker, "branch": stack.branch}
    if reading.state == "dropped":
        return {**out, "verdict": "dropped", "detail": reading.detail}
    if reading.state == "live":
        return {**out, "verdict": "waiting", "tip": reading.tip,
                "detail": f"#{stack.blocker} has not landed: {reading.detail}"}
    target = f"origin/{integration}"
    if _git(path, "merge-base", "--is-ancestor", target, "HEAD", check=False).returncode == 0:
        answer = _with_renumber({**out, "verdict": "landed", "detail": f"#{stack.blocker} landed and HEAD holds {target}"}, path, target)
        # a renumber commit no verification ran must not be landed: the run goes back through `merged`'s route to verification
        return {**answer, "verdict": "merged"} if "renumbered" in answer else answer
    merged = {**out, **_merge_in(path, target, f"Merge {target} into {{here}}", f"{target}, which holds #{stack.blocker}")}
    return _with_renumber(merged, path, target) if merged["verdict"] == "merged" else merged


def _with_renumber(answer: dict, path: str, base_ref: str) -> dict:
    """`answer` with the renumber of the branch's colliding records taken into it (`branch_renumber.with_renumber`); a
    renumber that cannot be made is `error` `renumber_refused`, with its `named` entry."""
    try:
        return branch_renumber.with_renumber(answer, path, base_ref)
    except branch_renumber.Refused as refused:
        raise Failure("renumber_refused", refused.detail, named=refused.named) from None


def integration_sync(args: argparse.Namespace) -> dict:
    """Take `origin/<integration>` into the worktree's branch when it is behind (see `integration-sync`)."""
    path = args.worktree_path

    def git(*git_args: str) -> tuple[int, str]:
        done = _git(path, *git_args, check=False)
        return done.returncode, done.stderr.strip()

    try:
        merge = land_tally.held_refusal(args.holder, git, f"refs/heads/{args.branch}")
    except land_tally.TallyError as error:
        raise Failure(error.code, error.detail) from None
    if merge is not None:
        named = land_tally.refusal_named(merge)
        return {"verdict": "unreviewed", "merge_commit": merge,
                "detail": f"{named[0]['finding']}; reset the branch off it or resolve the merge again, then continue",
                "named": named}
    stack = run_stack(args.holder)
    if stack is not None:
        return {"verdict": "stacked", "blocker": stack.blocker,
                "detail": f"the run is stacked on #{stack.blocker}: its blocker sync takes the integration branch in"}
    integration = _resolve(path)["bindings"]["vcs"]["integration_branch"]
    if _git(path, "branch", "--show-current").stdout.strip() != args.branch:
        raise Failure("git_failed", f"{path} is not checked out on the branch {args.branch}")
    target = f"origin/{integration}"
    try:  # an explicit refspec: a restricted `remote.origin.fetch` leaves the tracking ref stale
        proof.fetch_integration(Path(path), integration)
    except proof.ProofError as error:
        raise Failure("git_failed", str(error)) from None
    behind = int(_git(path, "rev-list", "--count", f"HEAD..{target}").stdout.strip())
    if behind == 0:
        return _with_renumber({"verdict": "current", "behind": 0, "detail": f"HEAD holds {target}"}, path, target)
    gap = f"the branch is {behind} {'commit' if behind == 1 else 'commits'} behind {target}"
    files: list[str] = []
    try:
        head = proof.sync_branch(Path(path), args.branch, integration)
    except proof.SyncConflict as conflict:
        files, reason = conflict.files, f"merging {target} conflicts in {', '.join(conflict.files)}"
    except proof.ProofError as error:
        reason = str(error)
    else:
        return _with_renumber({"verdict": "merged", "head": head, "behind": behind, "detail": f"merged {target}"},
                              path, target)
    return {"verdict": "behind", "behind": behind, "files": files, "detail": f"{gap}; {reason}",
            "named": [{"finding": gap, "restates": reason}]}


def own_base(holder: str | None, repo_root: str, integration: str) -> str:
    """The revision the run's own work is measured from: `origin/<integration>`, or for a stacked run its blocker's
    current tip (`blocker_reading.own_base`), so no review shows the blocker's change."""
    stack = run_stack(holder)
    if stack is None:
        return f"origin/{integration}"
    return blocker_reading.own_base(stack, Path(repo_root), integration)


def _commit_list(path: str, *span: str) -> list[dict] | None:
    """The `{sha, subject}` of the commits of `span` (revision arguments) in `path`, oldest first; None when git refuses."""
    log = _git(path, "log", "--reverse", "--format=%H%x00%s", *span, check=False)
    if log.returncode != 0:
        return None
    return [{"sha": sha, "subject": subject} for sha, _, subject in (line.partition("\0") for line in log.stdout.splitlines())]


def _branch_commits(path: str, integration: str, start: str | None = None) -> tuple[str, list[dict]]:
    """(merge base, commits) of HEAD in `path` beyond its merge base with origin/`integration`, or beyond `start`
    (a stacked run's recorded blocker head); ("", []) when unknown."""
    if not Path(path).is_dir():
        return "", []
    try:
        if start is not None:
            merge_base = start
        else:
            base = _git(path, "merge-base", f"origin/{integration}", "HEAD", check=False)
            if base.returncode != 0 or not base.stdout.strip():
                return "", []
            merge_base = base.stdout.strip()
        commits = _commit_list(path, f"{merge_base}..HEAD")
    except Failure:
        return "", []
    return (merge_base, commits) if commits is not None else ("", [])


def adopted_work(path: str, branch: str, integration: str, start: str | None = None) -> dict | None:
    """The work an adopted branch already holds, or None when it holds none (see `plan-preflight`)."""
    merge_base, commits = _branch_commits(path, integration, start)
    return {"branch": branch, "merge_base": merge_base, "commits": commits} if commits else None


def plan_preflight(args: argparse.Namespace) -> dict:
    adopted = {"branch": args.branch, "worktree_path": args.worktree_path}
    out = _judged(argparse.Namespace(issue=args.issue, holder=None), _resolve(args.repo_root), adopted)
    del out["merged_refs"], out["fail_proof"]
    out["routed"] = None
    out["base"] = own_base(args.holder, args.repo_root, out["integration_branch"])
    out["adopted"] = adopted_work(out["worktree_path"], args.branch, out["integration_branch"],
                                  out["base"] if run_stack(args.holder) else None)
    worktree = Path(out["worktree_path"])
    paths = planning_paths(out["issue_text"])
    if not paths:
        out["route_detail"] = "the issue names no path"
    elif not worktree.is_dir():
        out["route_detail"] = f"the worktree {worktree} does not exist"
    else:
        try:
            out["routed"] = router.routed(worktree, "planning", paths, agent_platform.standards_dir())
            out["route_detail"] = ""
        except (ValueError, OSError) as error:
            out["route_detail"] = f"router: {error}"
    return out


def read(args: argparse.Namespace) -> dict:
    try:
        issue = _issue(args.repo, args.issue)
        text = issue_text(issue, _comments(args.repo, args.issue))
    except forge_api.ForgeError as error:
        raise _forge_failure(error) from None
    body = issue.get("body") or ""
    return {"verdict": "read", "text": text, "body": body, "marked": look_marker.read_look(body).marked,
            "lane_paths": lane_paths(args.repo_root)}


def lane_paths(repo_root: str) -> dict[str, list[str]] | None:
    """The repository's declared lane path sets, or None when the file is absent or malformed."""
    try:
        data = json.loads(Path(repo_root, LANE_PATHS).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    sets = data.get("sets")
    if (set(data) != {"version", "sets"} or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(sets, dict) or not sets):
        return None
    for name, entries in sets.items():
        if (re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) is None or not isinstance(entries, list)
                or not entries or not all(_entry(e) for e in entries)):
            return None
    return sets


def _entry(entry: object) -> bool:
    return (isinstance(entry, str) and re.fullmatch(lane_rule.SHAPE, entry) is not None
            and not entry.startswith("/") and not {".", ".."} & set(entry.split("/")))


CRITERIA_FORM = "- [ ] [code|evidence|human|note] ... \u2014 measured: ..."
def _no_criteria(first: int | None) -> tuple[str, dict]:
    """The `detail` and `named` of the `no-criteria` answer: `first` is the line of the first `Acceptance criteria`
    heading outside a fence, the only section close-out reads, or None when the body has none."""
    if first is None:
        place, restates = ("no checkbox line stands under an `Acceptance criteria` heading outside a fence",
                           "no checkbox line under an Acceptance criteria heading outside a fence")
    else:
        place = (f"no checkbox line stands under the first `Acceptance criteria` heading (line {first}), outside a "
                 "fence, and the close-out reads only that first section")
        restates = (f"no checkbox line under the first Acceptance criteria heading (line {first}) outside a fence")
    detail = (f"the issue has no acceptance criteria: {place}, so nothing could grade the change at close-out. Add each "
              f"as a checkbox line of the form `{CRITERIA_FORM}`")
    return detail, {"finding": "no acceptance criteria", "restates": f"the close-out criteria check, which finds {restates}"}


def criteria_form(args: argparse.Namespace) -> dict:
    try:
        body = _issue(args.repo, args.issue).get("body") or ""
    except forge_api.ForgeError as error:
        raise _forge_failure(error) from None
    plain = issue_body.plain_ids(body)
    criteria = holding.criteria(body)
    if plain and not criteria and not lane_rule.criteria(body):
        return {"verdict": "plain",
                "detail": f"the acceptance criteria {', '.join(plain)} are plain lines, which the outline route does not read; "
                          f"write each as a checkbox line of the form `{CRITERIA_FORM}`"}
    if not criteria:
        detail, named = _no_criteria(issue_body.first_acceptance_heading(body))
        return {"verdict": "no-criteria", "detail": detail, "named": [named]}
    undeclared = _undeclared_commands(args.repo_root, body)
    if undeclared:
        named = "; ".join(f"{ac} names `{command}`" for ac, command in undeclared)
        return {"verdict": "undeclared",
                "detail": f"the contract declares no command for an evidence criterion: {named}. Fix the id, name a "
                          "command the contract declares, or write the check in prose for a person to perform"}
    return {"verdict": "clear", "detail": "the acceptance criteria are in the checkbox form"}


def _undeclared_commands(repo_root: str, body: str) -> list[tuple[str, str]]:
    """The (criterion id, command id) of each `[evidence]` criterion whose `command:` is an id the contract does not declare.

    The contract is resolved only when some criterion names an id, and a resolver refusal is raised, never read as clear."""
    named = [(issue_body.ac_id(item), found.command)
             for item in issue_body.acceptance_criteria(body) if item.kind == "evidence"
             and (found := issue_body.command_clause(item.text)) is not None and found.shape == "id"]
    if not named:
        return []
    declared = _resolve(repo_root)["bindings"]["commands"]
    return [(ac, command) for ac, command in named if command not in declared]


def lane(args: argparse.Namespace) -> dict:
    try:
        body = _issue(args.repo, args.issue).get("body")
    except forge_api.ForgeError as error:
        raise _forge_failure(error) from None
    chosen = lane_rule.choose(body, marked=look_marker.read_look(body).marked,
                              lane_paths=lane_paths(args.repo_root))
    return {"verdict": chosen.lane, "reason": chosen.reason}


def rereview_brief_check(args: argparse.Namespace) -> dict:
    try:
        return rereview_brief.judge(args.worktree_path, args.branch, args.began_from, args.start_head, args.commit,
                                    args.notes, args.head)
    except rereview_brief.Unreadable as error:
        raise Failure("git_failed", str(error)) from None


def branch_head(args: argparse.Namespace) -> dict:
    try:
        return rereview_brief.branch_head(args.worktree_path, args.branch)
    except rereview_brief.Unreadable as error:
        raise Failure("git_failed", str(error)) from None


def _post(repo: str, issue: int, body: str) -> dict:
    try:
        _, out = forge_api.run_gh(["api", "-X", "POST", f"repos/{repo}/issues/{issue}/comments",
                                   "-f", f"body={body}"])
        comment = json.loads(out)
    except forge_api.ForgeError as error:
        raise _forge_failure(error) from None
    except ValueError:
        raise Failure("payload_invalid", "the comment reply is not JSON") from None
    if not isinstance(comment, dict) or "id" not in comment:
        raise Failure("payload_invalid", "the comment reply has no id")
    return {"verdict": "posted", "comment_id": comment["id"]}


def note(args: argparse.Namespace) -> dict:
    return _post(args.repo, args.issue, args.obsolete_facts)


def _open_below(parent: int, name: str, flags: int, shown: str, mode: int = 0o644) -> int:
    """`name` opened relative to the directory descriptor `parent`, never through a symbolic link.

    A name that is absent is `plan_missing`; one that is there but cannot be opened as the kind of file `flags`
    asks for without following a link (a link, a file where a directory is wanted) is `plan_unsafe`.
    """
    try:
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0), mode, dir_fd=parent)
    except OSError as error:
        try:
            os.lstat(name, dir_fd=parent)
        except OSError:
            raise Failure("plan_missing", f"{shown} cannot be opened: {error}") from None
        raise Failure("plan_unsafe", f"{shown} is a symbolic link or not the kind of file expected: {error}") from None


@contextlib.contextmanager
def _plan_directory(worktree_path: str, issue: int):
    """The descriptor of the planner's directory, opened one component at a time below the worktree.

    Each directory is opened relative to its parent's descriptor with no-follow semantics, so a directory
    replaced by a link after it was checked redirects nothing.
    """
    try:
        held = [os.open(worktree_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))]
    except OSError as error:
        raise Failure("plan_missing", f"the worktree {worktree_path} cannot be opened: {error}") from None
    try:
        shown = worktree_path
        for part in (*PLAN_DIRECTORY.split("/"), f"issue-{issue}"):
            shown = f"{shown}/{part}"
            held.append(_open_below(held[-1], part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0), shown))
        yield held[-1]
    finally:
        for descriptor in held:
            os.close(descriptor)


def _plain_file(directory: int, name: str, limit: int) -> bytes:
    """At most `limit` + 1 bytes of `name` below the directory descriptor: a regular file, never through a link.

    The type is read from the descriptor before anything wraps it, so a directory or a pipe named like the file
    is `plan_unsafe`, and a file larger than `limit` is never read whole.
    """
    descriptor = _open_below(directory, name, os.O_RDONLY | os.O_NONBLOCK, name)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise Failure("plan_unsafe", f"the plan file {name} is not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            return handle.read(limit + 1)
    except OSError as error:
        raise Failure("plan_missing", f"the plan file {name} cannot be read: {error}") from None
    finally:
        os.close(descriptor)


def _too_large(size: int) -> Failure:
    return Failure("plan_too_large", f"the plan holds more than the {PLAN_LIMIT} characters one issue comment "
                                     f"takes (at least {size})")


def plan_text(worktree_path: str, issue: int, tasks: Sequence[int]) -> str:
    """`plan.md`, then `task-<n>.md` for each declared n in order of n under `## task-<n>.md`.

    Only declared task files and regular files below real directories are read (a link is `plan_unsafe`); the
    files together are bounded by `PLAN_LIMIT` characters (at most four bytes each) before any text is built.
    """
    budget = PLAN_LIMIT * 4
    parts: list[str] = []
    with _plan_directory(worktree_path, issue) as directory:
        for name, heading in [("plan.md", None), *((f"task-{n}.md", f"## task-{n}.md") for n in sorted(tasks))]:
            data = _plain_file(directory, name, budget)
            budget -= len(data)
            if budget < 0:
                raise _too_large(PLAN_LIMIT * 4 - budget)
            try:
                parts += ([heading] if heading else []) + [data.decode("utf-8")]
            except ValueError as error:
                raise Failure("plan_missing", f"the plan file {name} cannot be read: {error}") from None
    # trimmed: the forge trims a comment's edges, so the posted body is exactly what was digested
    text = "\n\n".join(parts).strip()
    if len(text) > PLAN_LIMIT:
        raise _too_large(len(text))
    return text


def plan_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def plan_read(args: argparse.Namespace) -> dict:
    """The plan as the files hold it now with its digest: the one text the review reads and `plan-note` posts."""
    text = plan_text(args.worktree_path, args.issue, args.task_numbers)
    return {"verdict": "read", "text": text, "digest": plan_digest(text)}


def _plan_marker(digest: str, holder: str) -> str:
    return f"{PLAN_MARKER}{digest}{PLAN_RUN}{holder} -->"


def _record_approval(worktree_path: str, issue: int, comment_id: object, digest: str, holder: str) -> None:
    """Record which comment holds the approved plan, in the planner's directory (never in the issue)."""
    record = json.dumps({"comment_id": comment_id, "digest": digest, "holder": holder}, sort_keys=True)
    with _plan_directory(worktree_path, issue) as directory:
        descriptor = _open_below(directory, PLAN_APPROVED, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PLAN_APPROVED)
        try:
            os.write(descriptor, record.encode("utf-8"))
        except OSError as error:
            raise Failure("plan_missing", f"the approval record cannot be written: {error}") from None
        finally:
            os.close(descriptor)


def plan_note(args: argparse.Namespace) -> dict:
    """Post the plan the review read, once for this run: the files must still hold the text of `--digest`."""
    text = plan_text(args.worktree_path, args.issue, args.task_numbers)
    digest = plan_digest(text)
    if digest != args.digest:
        raise Failure("plan_changed", f"the plan files hold {digest}, the plan that was reviewed is {args.digest}")
    posted = _post_plan(args.repo, args.issue, args.holder, digest, text)
    _record_approval(args.worktree_path, args.issue, posted["comment_id"], digest, args.holder)
    return posted


def _own_plan(repo: str, issue: int, holder: str, body: str) -> dict | None:
    """The run's own comment of exactly `body` as `{verdict: posted, comment_id}`, else None."""
    try:
        comments = _comments(repo, issue)
    except forge_api.ForgeError as error:
        raise _forge_failure(error) from None
    # this run's latest plan comment answers a retry only when it holds exactly this plan (an edited one, or an
    # older plan of the run, never does)
    mine = [c for c in comments if "id" in c
            and (first := str(c.get("body") or "").split("\n", 1)[0].strip()).startswith(PLAN_MARKER)
            and first.endswith(f"{PLAN_RUN}{holder} -->")]
    if mine and str(mine[-1].get("body") or "").strip() == body.strip():
        return {"verdict": "posted", "comment_id": mine[-1]["id"]}
    return None


def _post_plan(repo: str, issue: int, holder: str, digest: str, text: str) -> dict:
    """Post `text` under the marker of `digest` and `holder` once per run: a retry finds its own comment."""
    body = f"{_plan_marker(digest, holder)}\n\n{text}"
    return _own_plan(repo, issue, holder, body) or _post(repo, issue, body)


def outline_read(args: argparse.Namespace) -> dict:
    """The outline as the run's store holds it now, rendered, with its digest: the one text the review reads."""
    text = outline_record.render(args.issue, outline_record.outline(outline_record.root_run(args.holder, args.issue)))
    return {"verdict": "read", "text": text, "digest": plan_digest(text)}


def outline_note(args: argparse.Namespace) -> dict:
    """Post the outline the review read, once for this run, and print the record the build is given."""
    return _outline_record(args, post=True)


def outline_note_check(args: argparse.Namespace) -> dict:
    """`outline-note` without posting: the record when the run's own comment of this outline exists, else `absent`."""
    return _outline_record(args, post=False)


def _outline_record(args: argparse.Namespace, *, post: bool) -> dict:
    run = outline_record.root_run(args.holder, args.issue)
    reply = outline_record.outline(run)
    text = outline_record.render(args.issue, reply)
    digest = plan_digest(text)
    if digest != args.digest:
        raise Failure("plan_changed", f"the outline now renders {digest}, the one that was reviewed is {args.digest}")
    if len(text) > PLAN_LIMIT:
        raise _too_large(len(text))
    if post:
        posted = _post_plan(args.repo, args.issue, args.holder, digest, text)
    else:
        posted = _own_plan(args.repo, args.issue, args.holder, f"{_plan_marker(digest, args.holder)}\n\n{text}")
        if posted is None:
            return {"verdict": "absent"}
    facts = outline_record.snapshot(run)
    reads = planner_reads.planner_reads(run, session_spend.projects_roots(os.environ, Path.home()))
    return {**posted, "digest": digest, "text": text, "outline": reply, "reads": reads, **facts}


REVIEW_REPLY = "plan-review.reply.json"
PLAN_REPLY = "plan.reply.json"
REFUSED_OUTLINE = {
    "severity": "important", "file": "outline", "kind": "other",
    "failing_input": "the outline was refused before any review: a criterion of the issue is mapped to no slice of it, "
                     "or a slice names no proving test and assertion, or a slice lacks its decided_in, extends "
                     "or expensive_reason",
    "summary": "revise the outline so that every criterion of the issue is mapped to a slice and every slice names its "
               "proving test and what it asserts, and names its decided_in, extends and expensive_reason"}


NO_DESIGN_REVIEW = "no design review has read an outline of this issue yet, so judge the whole rubric of the revised outline"
NO_PLAN_REVIEW = "no plan review has read a plan of this issue yet, so review the whole revised plan"


def _refused_plan(drafted: Mapping, reviewed: bool) -> dict | None:
    """The finding that names why the latest plan reply was refused before a review read it (each task and field it
    lacks, or its `task_numbers` that name no task of `tasks`), or None when the reply holds no such defect."""
    problems = engine_graders.plan_problems(drafted.get("tasks"), drafted.get("task_numbers"))
    if not problems:
        return None
    return {"severity": "important", "file": "plan.md", "kind": "other",
            "failing_input": "the plan was refused before a review read it: " + "; ".join(problems),
            "summary": "revise the plan so that each task of the reply, and its task file, names its decided_in, extends "
                       "and expensive_reason, and so that task_numbers are the n of the tasks, in order"
                       + ("" if reviewed else "; " + NO_PLAN_REVIEW)}


def open_findings(args: argparse.Namespace) -> dict:
    """The findings a revise step answers, from the root run's store: `{verdict: "read", findings, text?}`.

    `findings` are those of the run's latest review (a first review or a re-review: the last stored result of a step whose
    reply is `plan-review.reply.json`), `[]` when it holds none. On an outline route `text` is the run's latest outline,
    rendered; an outline refused at its mapping before the review that is stored read it (none, or a revision made after
    it) adds one finding that names the refusal. On a blueprint route a plan reply refused for a task or a `task_numbers`
    entry that lacks its plan fields, before the review that is stored read it, adds one finding that names each of them.
    A finding added while no review is stored says so, so the re-review judges the whole rubric."""
    run = outline_record.root_run(args.holder, args.issue)
    found = outline_record.latest_at(run, lambda step: step.get("reply") == REVIEW_REPLY,
                                     lambda result: isinstance(result.get("findings"), list))
    review = found[1] if found else None
    out: dict = {"verdict": "read", "findings": [f for f in review["findings"] if isinstance(f, dict)] if review else []}
    try:
        out["text"] = outline_record.render(args.issue, outline_record.outline(run))
    except outline_record.RecordError:
        plan = outline_record.latest_at(run, lambda step: step.get("reply") == PLAN_REPLY,
                                        lambda result: result.get("status") == "planned")
        refusal = _refused_plan(plan[1], found is not None) if plan and (found is None or plan[0] > found[0]) else None
        if refusal:
            out["findings"] = [*out["findings"], refusal]
        return out  # a route that plans no outline
    drafted = outline_record.latest_at(run, lambda step: step.get("reply") == outline_record.OUTLINE_REPLY)
    if found is None or (drafted is not None and drafted[0] > found[0]):
        refusal = REFUSED_OUTLINE if found else {**REFUSED_OUTLINE,
                                                 "summary": f"{REFUSED_OUTLINE['summary']}; {NO_DESIGN_REVIEW}"}
        out["findings"] = [*out["findings"], refusal]  # the latest outline was refused before a review read it
    return out


def outline_preflight(args: argparse.Namespace) -> dict:
    record = outline_record.approved(outline_record.root_run(args.holder, args.issue))
    return {"verdict": "clear", "worktree_path": record["worktree_path"], "branch": record["branch"],
            "integration_branch": record["integration_branch"],
            "base": own_base(args.holder, record["worktree_path"], record["integration_branch"]),
            "slices": [s["n"] for s in record["outline"]["slices"]], "digest": record["digest"]}


def _lane_worktree(record: Mapping, k: int) -> None:
    """Make lane `k`'s worktree and branch from the issue branch head, or find them as a stop left them."""
    path, branch = outline_builds.lane_names(record, k)
    issue_path = record["worktree_path"]
    registered = {entry["real"]: entry for entry in _worktrees(issue_path)}
    found = registered.get(os.path.realpath(path))
    if found is not None:
        if found.get("branch") != f"refs/heads/{branch}":
            raise Failure("lane_mismatch", f"the lane worktree {path} is not on its branch {branch}")
    elif Path(path).exists():
        raise Failure("lane_mismatch", f"{path} exists and is no worktree of the repository")
    elif _rev(issue_path, f"refs/heads/{branch}"):  # a stop left the branch behind its removed worktree
        _git(issue_path, "worktree", "add", path, branch)
    else:
        _git(issue_path, "worktree", "add", "--no-track", "-b", branch, path, _issue_head(record))


def _lane_present(record: Mapping, k: int) -> bool:
    """Whether lane `k` already has a worktree, a branch or a path: `_lane_worktree` reuses (or refuses) it, never makes it."""
    path, branch = outline_builds.lane_names(record, k)
    issue_path = record["worktree_path"]
    return (os.path.realpath(path) in {entry["real"] for entry in _worktrees(issue_path)} or Path(path).exists()
            or _rev(issue_path, f"refs/heads/{branch}") is not None)


def _issue_head(record: Mapping) -> str:
    return _git(record["worktree_path"], "rev-parse", "HEAD").stdout.strip()


def _on_approved_branch(record: Mapping) -> None:
    """`error` `branch_mismatch` unless the issue worktree is on the approved branch: HEAD is then that branch's head."""
    path, checked_out = record["worktree_path"], _git(record["worktree_path"], "symbolic-ref", "-q", "HEAD",
                                                      check=False).stdout.strip()
    if checked_out != f"refs/heads/{record['branch']}":
        raise Failure("branch_mismatch", f"the issue worktree {path} is on {checked_out or 'a detached HEAD'}, "
                                         f"not on its branch {record['branch']}")


def _sync_issue_branch(record: Mapping) -> dict | None:
    """Bring the issue branch up to origin/<integration>: a conflict verdict when the merge of main clashes, else None.

    The issue worktree must be on the approved branch (else `error` `branch_mismatch`, nothing merged). A branch that
    already contains origin/<integration> takes in nothing; one that holds no commit of its own is fast-forwarded to it,
    and one with commits of its own takes it in with `git merge --no-ff`. Then its records whose number main also uses are
    renumbered (`branch_renumber`), so the lanes fork from that head; a renumber refused is `error` `renumber_refused`.
    """
    path, integration = record["worktree_path"], record["integration_branch"]
    remote = f"origin/{integration}"
    _on_approved_branch(record)
    try:  # explicit destination: a restricted fetch refspec would otherwise leave the tracking ref stale or absent
        _git(path, "fetch", "--quiet", "origin", f"+refs/heads/{integration}:refs/remotes/{remote}")
    except Failure as failure:
        raise Failure(failure.code, failure.detail, True) from None
    if _rev(path, remote) is None:
        return None
    if not _contains(path, remote):
        ahead = _git(path, "merge-base", "--is-ancestor", "HEAD", remote, check=False)
        if ahead.returncode > 1:
            raise Failure("git_failed", ahead.stderr.strip())
        if ahead.returncode == 0:
            _git(path, "merge", "--ff-only", "--quiet", remote)
        elif conflicting := _merge(path, "-m", f"Merge {remote} into {record['branch']}", remote):
            return {"verdict": "conflict", "against": remote, "files": conflicting}
    _with_renumber({"detail": ""}, path, remote)  # the lanes fork from the renumbered head
    return None


def outline_lane_worktrees(args: argparse.Namespace) -> dict:
    """Split the approved slices into lanes and make the worktree of each lane that still has a slice to build.

    A root run that recorded the `one-builder` switch on gets `together` first: one session builds every slice in the
    issue worktree, so no lane is made and main is neither fetched nor merged."""
    run = outline_record.root_run(args.holder, args.issue)
    if engine_trials.recorded(engine_ledger.replay(run / "events.jsonl")).get("one-builder"):
        return {"verdict": "together"}
    record = outline_record.approved(run)
    lanes = outline_lanes.lanes(record["outline"]["slices"])
    if len(lanes) < 2:
        return {"verdict": "one"}
    built = outline_record.built(run, record["digest"])
    unbuilt = [k for k, lane in enumerate(lanes, 1) if not all(outline_builds.is_built(record, built, s["n"]) for s in lane)]
    # a lane that already exists is reused at its own head, so main is taken in only for a lane still to be made
    if any(not _lane_present(record, k) for k in unbuilt) and (conflict := _sync_issue_branch(record)):
        return conflict
    for k in unbuilt:
        _lane_worktree(record, k)
    return {"verdict": "several", "lanes": [lane[0]["n"] for lane in lanes]}


def outline_lane(args: argparse.Namespace) -> dict:
    """The numbers of the slices of the lane whose first slice is `--item`."""
    record = outline_record.approved(outline_record.root_run(args.holder, args.issue))
    lane = next((found for found in outline_lanes.lanes(record["outline"]["slices"]) if found[0]["n"] == args.item), None)
    if lane is None:
        raise Failure("lane_unknown", f"no lane of the approved outline starts at slice {args.item}")
    return {"verdict": "read", "slices": [s["n"] for s in lane]}


def _entitled_tree(path: str, issue_branch: str, remote: str) -> str | None:
    """The tree a lane may hold before its own slices: where it forked from the issue branch, plus the main it took in.

    The fork points are the merge bases of HEAD and the issue branch (more than one when both took in the same main),
    and the merge base of HEAD and `remote`; their trees are merged (`git merge-tree`). The issue branch's head is not
    one of them, for it may have moved on since the lane forked. None when that merge conflicts.
    """
    bases = _git(path, "merge-base", "--all", "HEAD", issue_branch).stdout.split()
    bases.append(_git(path, "merge-base", "HEAD", remote).stdout.strip())
    bases = list(dict.fromkeys(bases))
    tree, commit = None, bases[0]
    for other in bases[1:]:
        merged = _git(path, "merge-tree", "--write-tree", commit, other, check=False)
        if merged.returncode == 1:
            return None
        if merged.returncode != 0:
            raise Failure("git_failed", merged.stderr.strip())
        tree = merged.stdout.split()[0]
        # a throwaway commit read only to find the next merge base: it needs no identity of the user's
        commit = _git(path, "-c", "commit.gpgsign=false", "-c", "user.name=entitled", "-c", "user.email=entitled@localhost",
                      "commit-tree", tree, "-p", commit, "-p", other,
                      "-m", "entitled").stdout.strip()
    return tree or _git(path, "rev-parse", f"{commit}^{{tree}}").stdout.strip()


def _lane_view(path: str, issue_branch: str, remote: str) -> tuple[str, list[dict]]:
    """(diff, commits) of the lane worktree `path`: its own earlier slices, and no main it took in.

    The commits are the lane's non-merge commits in neither the issue branch nor `remote`. The diff is taken against
    the tree the lane was entitled to (`_entitled_tree`), whatever the issue branch took in after the lane forked;
    when that merge conflicts, it is the patches of those commits.
    """
    own = [f"{issue_branch}..HEAD", f"^{remote}", "--no-merges"]
    commits = _commit_list(path, *own) or []
    base = _entitled_tree(path, issue_branch, remote)
    if base is not None:
        return _git(path, "diff", base, "HEAD").stdout, commits
    return _git(path, "log", "--reverse", "--patch", "--format=", *own).stdout, commits


def outline_slice(args: argparse.Namespace) -> dict:
    run = outline_record.root_run(args.holder, args.issue)
    record = outline_record.approved(run)
    # a built slice whose reply left out an assigned criterion is built again: keeping it would fail every build
    built = outline_record.built(run, record["digest"])
    if outline_builds.is_built(record, built, args.item):
        return {"verdict": "built"}
    chosen = next((s for s in record["outline"]["slices"] if s["n"] == args.item), None)
    if chosen is None:
        raise Failure("slice_unknown", f"the approved outline has no slice {args.item}")
    path, branch, integration = record["worktree_path"], record["branch"], record["integration_branch"]
    lanes = outline_lanes.lanes(record["outline"]["slices"])
    if len(lanes) > 1:  # the lane's own worktree, and only the slices built there before this one
        path, branch = outline_builds.lane_names(record, outline_builds.lane_of(lanes, args.item))
        diff, commits = _lane_view(path, record["branch"], f"origin/{integration}")
    else:
        diff, commits = _issue_view(args, path, integration)
    proof = fail_proof(_resolve(args.repo_root or str(Path.cwd())))
    return {**outline_builds.facts(record, path, branch, diff, commits, proof), "slice": chosen}


def _issue_view(args: argparse.Namespace, path: str, integration: str) -> tuple[str, list[dict]]:
    """(diff, commits) of the issue worktree `path` beyond its base: the single-lane read of a slice."""
    base = own_base(args.holder, path, integration)  # a stacked run's blocker change is not this slice's
    diff = _git(path, "diff", f"{base}...HEAD").stdout
    return diff, _branch_commits(path, integration, base if run_stack(args.holder) else None)[1]


def outline_together(args: argparse.Namespace) -> dict:
    """The approved slices not yet on the issue branch, in outline order, for the one session of the one-builder switch.

    A slice built on a lane branch by a run that recorded no switch counts only once its commit is in the issue branch
    (`outline-merge` takes it in): the session builds it again rather than the run skipping the merge."""
    run = outline_record.root_run(args.holder, args.issue)
    record = outline_record.approved(run)
    path, integration = record["worktree_path"], record["integration_branch"]
    _on_approved_branch(record)  # a commit counts as built only on the approved branch, not on another one checked out
    built = {n: result for n, result in outline_record.built(run, record["digest"]).items()
             if _contains(path, result["commit"])}
    unbuilt = outline_builds.unbuilt(record, built)
    if not unbuilt:
        return {"verdict": "built"}
    diff, commits = _issue_view(args, path, integration)
    proof = fail_proof(_resolve(args.repo_root or str(Path.cwd())))
    return {**outline_builds.facts(record, path, record["branch"], diff, commits, proof), "slices": unbuilt}


def _contains(path: str, commit: str) -> bool:
    """Whether `commit` is an ancestor of HEAD in `path`; a commit that names no commit object is not."""
    if commit.startswith("-") or _git(path, "rev-parse", "-q", "--verify", f"{commit}^{{commit}}", check=False).returncode:
        return False
    done = _git(path, "merge-base", "--is-ancestor", commit, "HEAD", check=False)
    if done.returncode > 1:
        raise Failure("git_failed", done.stderr.strip())
    return done.returncode == 0


def _remove_lanes(record: Mapping, lanes: Sequence[Sequence[Mapping]]) -> None:
    """Remove each lane's worktree and delete its branch, whatever a stop or an earlier merge left of them."""
    issue_path = record["worktree_path"]
    registered = {entry["real"] for entry in _worktrees(issue_path)}
    for k in range(1, len(lanes) + 1):
        path, branch = outline_builds.lane_names(record, k)
        if os.path.realpath(path) in registered:
            _git(issue_path, "worktree", "remove", path)
        if _rev(issue_path, f"refs/heads/{branch}"):
            _git(issue_path, "branch", "-d", branch)


def _merge(path: str, *args: str) -> list[str]:
    """`git merge --no-ff <args>` in `path`: the conflicting files after a textual conflict, else `[]`.

    A conflict is aborted, so the worktree is back at its pre-merge head. A failure with no unmerged path (the signing
    of its commit failed, for one) is aborted too when it left a MERGE_HEAD, and is `error` `merge_failed`.
    """
    if _git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:  # not ours to abort
        raise Failure("merge_failed", f"a merge is already in progress in {path}: conclude or abort it first")
    done = _git(path, "merge", "--no-ff", *args, check=False)
    if done.returncode == 0:
        return []
    conflicting = [name for name in _git(path, "diff", "--name-only", "-z", "--diff-filter=U", check=False)
                   .stdout.split("\0") if name]
    if _git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        _git(path, "merge", "--abort")
    if conflicting:
        return conflicting
    raise Failure("merge_failed", (done.stderr or done.stdout).strip())


def outline_merge(args: argparse.Namespace) -> dict:
    """Merge the built slices into the issue branch in slice order, then remove the lanes."""
    run = outline_record.root_run(args.holder, args.issue)
    record = outline_record.approved(run)
    built = outline_record.built(run, record["digest"])
    path, merged = record["worktree_path"], []
    lanes = outline_lanes.lanes(record["outline"]["slices"])
    for item in sorted(s["n"] for s in record["outline"]["slices"]):
        if item not in built:
            raise Failure("slice_unbuilt", f"no built slice {item}")
        commit = built[item]["commit"]
        if not outline_record.full_sha(commit):  # git would read an option-shaped or symbolic commit as something else
            raise Failure("slice_unbuilt", f"slice {item} names no full commit id: {commit!r}")
        if _contains(path, commit):
            continue
        conflicting = _merge(path, "-m", f"Merge slice {item} of issue {args.issue}", commit)
        if conflicting:
            lane = next(found for found in lanes if any(s["n"] == item for s in found))
            return {"verdict": "conflict", "slice": item, "lane": [s["n"] for s in lane], "files": conflicting}
        merged.append(item)
    _remove_lanes(record, lanes)
    return {"verdict": "merged", "merged": merged}


def outline_built(args: argparse.Namespace) -> dict:
    """The slices' builds as one build result: the first slice's start and the issue branch's head.

    The acceptance is each approved criterion's entry from the build of the slice the outline assigns it to, in the
    outline's order; a criterion whose slice returned none is `error` `acceptance_missing`.
    """
    run = outline_record.root_run(args.holder, args.issue)
    record = outline_record.approved(run)
    numbers = [s["n"] for s in record["outline"]["slices"]]
    done = outline_record.built(run, record["digest"])
    if engine_trials.recorded(engine_ledger.replay(run / "events.jsonl")).get("one-builder"):  # a reply names its own commit: it must be on the issue branch
        _on_approved_branch(record)
        done = {n: result for n, result in done.items() if _contains(record["worktree_path"], result["commit"])}
    missing = [n for n in numbers if n not in done]
    if not numbers or missing:
        raise Failure("slice_unbuilt", f"no built slice {missing or 'in an outline with no slice'}")
    results = [done[n] for n in numbers]
    acceptance, absent = outline_builds.criteria(record, done)
    if absent:
        raise Failure("acceptance_missing", f"the build of the slice assigned to {absent} returned no acceptance for it")
    return {"verdict": "built", "status": "done", "start_head": results[0]["start_head"],
            "commit": _issue_head(record), "acceptance": acceptance,
            "sensitive": any(r["sensitive"] for r in results), "ineligible": False,
            "notes": "\n\n".join(f"{r['notes']}\nHolds: {r.get('holds', '')}" for r in results),
            "tests": list(dict.fromkeys(t for r in results for t in r["tests"]))}


def approved_plan(worktree_path: str, issue: int, holder: str, comments: Sequence[Mapping]) -> str:
    """The text of the plan the run `holder` approved, or "" when it approved none that still stands.

    The run's record (written by `plan-note`) names the comment and the digest; the plan is that comment's body
    only while it is exactly the marker line of that digest and run followed by text of that digest.
    """
    try:
        with _plan_directory(worktree_path, issue) as directory:
            record = json.loads(_plain_file(directory, PLAN_APPROVED, APPROVED_LIMIT).decode("utf-8"))
    except (Failure, ValueError):
        return ""
    if not isinstance(record, dict) or record.get("holder") != holder or not isinstance(record.get("digest"), str):
        return ""
    comment = next((c for c in comments if c.get("id") == record.get("comment_id")), None)
    first, _, text = str((comment or {}).get("body") or "").strip().partition("\n\n")
    if first == _plan_marker(record["digest"], holder) and plan_digest(text) == record["digest"]:
        return text
    return ""


def _git(root: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in REPOSITORY_ENV}
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=GIT_TIMEOUT, check=False, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Failure("git_failed", "timeout") from None
    except OSError as error:
        raise Failure("git_failed", str(error)) from None
    if check and done.returncode != 0:
        raise Failure("git_failed", done.stderr.strip())
    return done


def _worktrees(root: str) -> list[dict]:
    entries = []
    for block in _git(root, "worktree", "list", "--porcelain").stdout.split("\n\n"):
        entry: dict = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            entry[key] = value or True
        if "worktree" in entry:
            entry["real"] = os.path.realpath(entry["worktree"])
            entries.append(entry)
    return entries


def _rev(root: str, ref: str) -> str | None:
    done = _git(root, "rev-parse", "--verify", "--quiet", ref, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def _judge_worktree(args: argparse.Namespace) -> tuple[str, str]:
    """(verdict, detail) of the worktree at the path, from what git holds now; no change.

    The verdict is internal `detached` for a clean detached HEAD at the branch tip: `worktree`
    reattaches it as `adopted`, `worktree-check` reports it `absent` so a recheck runs `worktree`.
    """
    wanted = os.path.realpath(args.worktree_path)
    ref = f"refs/heads/{args.branch}"
    entries = _worktrees(args.repo_root)
    here = next((e for e in entries if e["real"] == wanted), None)
    elsewhere = next((e for e in entries if e.get("branch") == ref and e["real"] != wanted), None)
    if elsewhere is not None:
        return "mismatch", f"{args.branch} is checked out at {elsewhere['worktree']}"
    if here is None:
        return "absent", "no worktree at the path"
    path = here["worktree"]
    clean = not _git(path, "status", "--porcelain").stdout.strip()
    if here.get("branch") == ref:
        return ("adopted", "the worktree is on the branch") if clean else ("dirty", "the worktree has changes")
    if "detached" in here:
        if clean and here.get("HEAD") == _rev(args.repo_root, ref):
            return "detached", "a clean detached HEAD at the branch tip"
        return "mismatch", "the worktree is on a detached HEAD that is not the branch tip"
    return "mismatch", f"the worktree is on {here.get('branch', 'another branch')}"


def _report(args: argparse.Namespace, verdict: str, detail: str, integration: str,
            made_base: str | None = None) -> dict:
    out = {"verdict": verdict, "worktree": args.worktree_path, "branch": args.branch,
           "head": "", "base_sha": "", "status": "", "detail": detail}
    if verdict in ("made", "adopted", "dirty"):
        path = args.worktree_path
        out["head"] = _git(path, "rev-parse", "HEAD").stdout.strip()
        if made_base is not None:
            out["base_sha"] = made_base
        else:
            base = _git(path, "merge-base", f"origin/{integration}", "HEAD", check=False)
            out["base_sha"] = base.stdout.strip()
        status = _git(path, "status", "--porcelain").stdout.splitlines()[:STATUS_LINES]
        out["status"] = "\n".join(status)
    return out


def _integration(args: argparse.Namespace) -> str:
    return _resolve(args.repo_root)["bindings"]["vcs"]["integration_branch"]


def worktree_check(args: argparse.Namespace) -> dict:
    verdict, detail = _judge_worktree(args)
    if verdict == "detached":
        verdict, detail = "absent", "the worktree is detached at the branch tip and worktree reattaches it"
    return _report(args, verdict, detail, _integration(args))


def _ignore_plans(path: str) -> None:
    """Make git ignore the planner's directory in the worktree at `path` when no rule of the repository does.

    A planner session leaves its files there untracked, and `git worktree remove` refuses such a worktree after
    the merge. The rule goes into the repository's `info/exclude` (never a tracked file) once.
    """
    probe = f"{PLAN_DIRECTORY}/issue-0/plan.md"
    if _git(path, "check-ignore", "--quiet", probe, check=False).returncode == 0:
        return
    exclude = Path(_git(path, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude").stdout.strip())
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(f"{PLAN_DIRECTORY.split('/')[0]}/\n")
    except OSError as error:
        raise Failure("git_failed", f"cannot write {exclude}: {error}") from None


def worktree(args: argparse.Namespace) -> dict:
    out = _worktree(args)
    if out["verdict"] in ("made", "adopted"):
        _ignore_plans(args.worktree_path)
    return out


def _worktree(args: argparse.Namespace) -> dict:
    integration = _integration(args)
    try:
        issue_branch.fetch_origin(args.repo_root)
    except issue_branch.BranchRefusal as refusal:
        raise _refusal(refusal) from None
    verdict, detail = _judge_worktree(args)
    base = None
    if verdict == "absent":
        branch, path = args.branch, args.worktree_path
        if _rev(args.repo_root, f"refs/heads/{branch}"):
            _git(args.repo_root, "worktree", "add", path, branch)
        elif _rev(args.repo_root, f"refs/remotes/origin/{branch}"):
            _git(args.repo_root, "worktree", "add", "--no-track", "-b", branch, path, f"origin/{branch}")
        else:
            stack = run_stack(args.holder)
            if stack is not None:
                if _rev(args.repo_root, f"{stack.head}^{{commit}}") is None:
                    raise Failure("git_failed", f"the recorded head {stack.head} of #{stack.blocker} is not in the repository")
                _git(args.repo_root, "worktree", "add", "--no-track", "-b", branch, path, stack.head)
                out = _report(args, "made", f"the branch was made at the head {stack.head[:12]} of the verified branch "
                              f"{stack.branch} of its blocker #{stack.blocker}", integration, stack.head)
                out["stacked"] = stack.blocker
                return out
            base = _rev(args.repo_root, f"refs/remotes/origin/{integration}")
            if base is None:
                raise Failure("git_failed", f"origin/{integration} does not exist")
            _git(args.repo_root, "worktree", "add", "--no-track", "-b", branch, path, f"origin/{integration}")
            return _report(args, "made", "the branch was made from the integration branch", integration, base)
        verdict, detail = "adopted", "the existing branch was checked out"
    elif verdict == "detached":
        _git(args.worktree_path, "switch", args.branch)
        verdict = "adopted"
    stack = run_stack(args.holder) if verdict == "adopted" else None
    if stack is not None and _git(args.worktree_path, "merge-base", "--is-ancestor", stack.head, "HEAD",
                                  check=False).returncode != 0:
        # an adopted branch of a stacked run must start on the blocker's verified head, or the run never holds it
        return _report(args, "mismatch", f"the branch {args.branch} does not hold the head {stack.head[:12]} of the verified "
                       f"branch {stack.branch} of its blocker #{stack.blocker}", integration)
    return _report(args, verdict, detail, integration)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="issue-setup", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    def number(text: str) -> int:
        if not text.isdigit() or int(text) < 1:
            raise argparse.ArgumentTypeError(f"not a positive integer: {text!r}")
        return int(text)

    def task_numbers(text: str) -> list[int]:
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        if (not isinstance(value, list) or len(set(value)) != len(value)
                or not all(type(n) is int and n >= 1 for n in value)):
            raise argparse.ArgumentTypeError(f"not a JSON list of distinct positive integers: {text!r}")
        return value

    sub = commands.add_parser("preflight")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--holder")
    sub = commands.add_parser("plan-preflight")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--branch", required=True)
    sub.add_argument("--worktree-path", required=True)
    sub.add_argument("--holder")
    for name in ("stack-sync", "stack-landed", "integration-sync"):
        sub = commands.add_parser(name)
        sub.add_argument("--holder", required=True)
        sub.add_argument("--issue", required=True, type=number)
        sub.add_argument("--worktree-path", required=True)
        if name == "integration-sync":
            sub.add_argument("--branch", required=True)
    for name in ("worktree", "worktree-check"):
        sub = commands.add_parser(name)
        sub.add_argument("--repo-root", required=True)
        sub.add_argument("--branch", required=True)
        sub.add_argument("--worktree-path", required=True)
        sub.add_argument("--holder")
    sub = commands.add_parser("note")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--obsolete-facts", "--evidence", dest="obsolete_facts", required=True)  # --evidence only for procedure copies stored before #2478
    sub = commands.add_parser("plan-read")
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--worktree-path", required=True)
    sub.add_argument("--task-numbers", required=True, type=task_numbers)
    sub = commands.add_parser("plan-note")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--worktree-path", required=True)
    sub.add_argument("--holder", required=True)
    sub.add_argument("--digest", required=True)
    sub.add_argument("--task-numbers", required=True, type=task_numbers)
    for name in ("outline-read", "outline-note", "outline-note-check", "outline-preflight", "outline-lanes", "outline-lane",
                 "outline-slice", "outline-together", "outline-merge", "outline-built", "open-findings"):
        sub = commands.add_parser(name)
        sub.add_argument("--holder", required=True)
        sub.add_argument("--issue", required=True, type=number)
        if name.startswith("outline-note"):
            sub.add_argument("--repo", required=True)
            sub.add_argument("--digest", required=True)
        if name in ("outline-slice", "outline-lane"):
            sub.add_argument("--item", required=True, type=number)
        if name in ("outline-slice", "outline-together"):
            sub.add_argument("--repo-root", default=None)  # a staged run's procedure passes none: the command's own working directory is the project root
    sub = commands.add_parser("read")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub = commands.add_parser("criteria-form")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub = commands.add_parser("lane")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub = commands.add_parser("rereview-brief")
    for option in ("--worktree-path", "--branch", "--began-from", "--start-head", "--commit", "--notes"):
        sub.add_argument(option, required=True)
    sub.add_argument("--head", default="")
    sub = commands.add_parser("branch-head")
    for option in ("--worktree-path", "--branch"):
        sub.add_argument(option, required=True)
    return parser


COMMANDS = {"preflight": preflight, "plan-preflight": plan_preflight, "stack-sync": stack_sync, "stack-landed": stack_landed, "integration-sync": integration_sync,
            "worktree": worktree,
            "worktree-check": worktree_check, "note": note, "plan-read": plan_read,
            "plan-note": plan_note, "read": read, "lane": lane, "criteria-form": criteria_form, "outline-read": outline_read,
            "outline-note": outline_note, "outline-note-check": outline_note_check,
            "outline-preflight": outline_preflight, "open-findings": open_findings,
            "outline-lanes": outline_lane_worktrees, "outline-lane": outline_lane, "outline-slice": outline_slice,
            "outline-together": outline_together,
            "outline-merge": outline_merge, "outline-built": outline_built, "rereview-brief": rereview_brief_check,
            "branch-head": branch_head}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(stdin_args.expand(argv, parser))
    try:
        emit(COMMANDS[args.command](args))
    except Failure as failure:
        emit({"verdict": "error", "error": failure.code, "transient": failure.transient,
              "detail": failure.detail, **({"named": failure.named} if failure.named else {})})
        return 1
    except outline_record.RecordError as error:
        emit({"verdict": "error", "error": error.code, "transient": False, "detail": error.detail})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
