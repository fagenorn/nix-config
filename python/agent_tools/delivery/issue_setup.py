"""`issue-setup`: the reads and writes an engine setup of one issue makes.

Every call prints exactly one compact JSON object on one stdout line with a `verdict`.
Exit 0 carries any verdict but `error`; exit 1 is `error` (`{verdict, error, transient,
detail}`, `error` the closed code, `transient` true for a failure worth retrying); a usage
error is exit 2 with `error` `usage`.

`preflight --repo-root <path> --issue <n> [--holder <h>]` prints `{verdict, branch, worktree_path,
integration_branch, base, issue_text, plan, pr, detail}`. `base` is the revision the issue's own work is measured from
(`git diff <base>...HEAD` is that work): `origin/<integration>`, or, for a run whose `stack.json` the holder names, the
blocker's current tip, else the recorded blocker head when it is dropped (`stacked_branch.own_base`),
so no review reads the blocker's change as the issue's. The branch is `issue-branch`'s (it fetches
origin). The verdict is the first gate that refuses, in this order: `closed` (the issue is
not open), `parked` (it carries the label `needs-verification` or `parked`), `duplicate` (a
merged pull request whose closing references list the issue; one that only mentions it does
not count), `open-pr` (an open pull request found by searching the issue number whose head
is not the branch); else `clear`. `pr` is the number for `duplicate` and `open-pr`. `merged_refs` is
`[{number, closes}]`, one per merged pull request the search found, in order, `closes` true only when
its closing references list the issue.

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
branch's, or, once the blocker has landed (`stacked_branch.blocker_state`), `origin/<integration>`'s commit, which holds
all its work. HEAD already holds the tip: `current`. Else `git merge --no-ff <tip>` with the message `Merge #<blocker> head
into <branch>` (`Merge origin/<integration> into <branch>` once landed): `merged` with `head`; a conflict aborts the merge
and is `conflict` with the unmerged `files`, so a resolver is given the tip to merge in either state. A merge already in
progress in the worktree is never aborted: it is `error`. Every answer but `free` names the `blocker`, its `branch` and
the `tip`. Which tip the run last took in is read from git ancestry each time, never
stored, so a run cut between the merge and its result answers `current` on its next visit. A blocker branch that is
gone, or reset so that it no longer holds the recorded head, while the blocker is unlanded is `dropped`, with the `blocker`,
its `branch` and a detail that names `#<blocker>` and the reason (`stacked_branch.blocker_state`'s text); a merge git
refuses for another reason is `error`.

`stack-landed --holder <h> --issue <n> --worktree-path <p>` is the landing gate of a stacked run (ADR-delivery-040), after
`git fetch origin`: the run `<h>` names has no `stack.json`: `free`. Its blocker is live and unlanded: `waiting`, with the
blocker's `tip`. Its blocker has landed (`stacked_branch.blocker_state`) and HEAD already holds `origin/<integration>`:
`landed`; else `git merge --no-ff origin/<integration>`, which holds the blocker: `merged` with `head`, or, once the merge is
aborted, `conflict` with the unmerged `files`. A blocker that was dropped is `dropped`, naming `#<blocker>`; a git failure is
`error`.

`integration-sync --holder <h> --issue <n> --branch <b> --worktree-path <p>` is the re-entry sync of a continued verification
(issue 2301): it takes `origin/<integration>` into the branch when the branch is behind it. It is also the re-entry sync of a refused
merge review (`sync-review`, `sync-fix`): first, before the stacked read and any fetch, the branch (`refs/heads/<b>`) is read
by `main_merge.judge` against the local `origin/<integration>` with no fetch, over the delivery's record of the `--holder`
(`land_tally.merge_reviews`). A refused merge, or one that came in only through a branch the run merged (`imported`), is
`unreviewed` with `merge_commit` and one `named` entry, merging and fetching nothing (issues 2389, 2368); a merge no review
of the run accepted (and the run did not itself make as a plain merge), or a commit the run's record lacks (`unrecorded`: not a
commit a session of the run made, issue 2415), is `held`, with `merge_commit`, `since` (its first
parent), `tip` (the local `origin/<integration>`), one `named` entry and `detail`, so the run reads it through `main-merge`. A reading that cannot be made (no run, an
unreadable or short record, a git failure) is `error` whose code is the judge's reason. A stacked run is `stacked`, with its
`blocker`, read after that and before any fetch and left to `stack-sync`. A worktree not on `<b>` is `error`, before any
fetch. Else the integration branch is fetched by an explicit refspec (a failed fetch is `error`, never `current`) and the
branch is judged again, with no fetch, against the tip just fetched (a merge of a main tip the local tracking ref did not
yet hold), answering as above; HEAD already holding
`origin/<integration>` is `current`; else `fail_proof.sync_branch` merges it in (`--no-ff --commit`, its result checked):
`merged` with `head`, and `behind`, the commits the branch was behind. A conflict is aborted, leaving HEAD, the index and the
tree as they were, and is `conflict` (issue 2368), with `behind`, the unmerged `files`, the `tip` merged and one `named` entry
(`finding` the gap, `restates` the reason); a merge in progress is left untouched and an ignored local file at a path main
adds is never overwritten; each is `behind`, with `files` `[]` and the same one `named` entry. Both readings are made before
the command's own merge, so the merge the command makes is the run's own and is never judged by it: the engine records it as
the continue's `merged` answer with its `head`.

`main-conflict --worktree-path <p> --branch <b> [--tip <t>] [--holder <h>]` (issue 2368) reads, without changing the worktree, the index, HEAD or
any branch, what merging the integration branch into the branch would conflict in (`main_merge.conflicted`). A worktree not on
`<b>` is `error`, before any fetch. Without `--tip` the integration branch is fetched by the explicit refspec and `<t>` is
`origin/<integration>`; with `--tip` that commit is read and nothing is fetched. Every non-error answer carries
`worktree_path`, `branch`, `integration_branch`, `head`, `since` (`head`, but for `resolved`, and for a `current`, `resolved` or
`conflict` while HEAD holds a merge of the integration branch no review of the run accepted, the first parent of the oldest such
merge: the commit `landing merge-of` reads merges from, so the review covers every held merge and every merge on top of them),
`tip`, `files`, `intent`, `unrecorded` (`main_merge.unrecorded`: the commits the run did not record that no review accepted and
main does not hold, oldest first, whatever the standing's reason (an older unreviewed merge of main does not hide a later
commit), `[]` with no holder or no standing; the `main-merge` review reads each one as a change to accept), `named` and `detail`. Only with `--holder <h>` is the branch's standing read (`main_merge.judge` against the
local `origin/<integration>`, no fetch, over the record of the run `<h>` names); with no holder nothing is read and `since`
is `head`. A refused merge, or one that came in only through a branch the run merged (`imported`), is the verdict `unreviewed`
(`named` one entry for it), whatever the tip; a reading that cannot be made is `error`. Else: `current` (the tip is
already in HEAD; `files` is `[]`), `clean` (no conflict; `files` is `[]`), `resolved` (no conflict, but HEAD holds a merge no
review of the run accepted: to be reviewed before the branch goes on; `files` is `[]`) or `conflict` (`files` the conflicted paths,
`intent` the pull requests that changed each on main since the merge base, `main_merge.intent`, and `named` one
`{finding: <file>, restates: "a file that conflicts with origin/<integration> at <tip[:12]>"}` per file; `named` is `[]`
otherwise). Whenever `since` starts before such a merge, `named` also ends with its entry (`main_merge.standing_named`), so a
stop that reads it names the merge.
A merge already in progress, or an ignored local file at a path the tip adds (`fail_proof.ignored_at_added_paths`, which reads
the disk's spelling where git ignores case), is `error` (`merge_in_progress`, `ignored_file`) before the builder can merge; every
`error` of this command carries `named`, one entry for what could not be read or one per ignored file.

`main-held --worktree-path <p> --branch <b> [--tip <t>] [--holder <h>]` (issue 2368) reads, as `main-conflict` does and changing
nothing, only whether HEAD holds a merge of the integration branch that the record of the run `<h>` does not clear
(`main_merge.judge`, any standing). It is the landing gate: the run lands only on `none` (`named` `[]`). `held` is a merge
no review accepted yet (`merge_commit`, `since` the commit `landing merge-of --since` reads from, `named` one entry,
`main_merge.standing_named`), which the `main-merge` child reviews; `unreviewed` is a merge no review of the run can accept,
refused or imported (`merge_commit`, `named` one entry). Every answer carries `head`, `tip` and `detail`. A failure, a missing
holder included, is `error` with one `named` entry, as in `main-conflict`.

`merge-sides --worktree-path <p> --integration-branch <i> --merge-commit <m>` reads a merge commit's resolution
(`main_merge.one_sided`): `one-sided` with `files` and one `named` entry per file, `restates` "a resolution that keeps the
branch's whole version of the file" or "... keeps origin/<i>'s whole version of the file", when a file the two parents conflict
in, of that merge or of a later first-parent merge on HEAD, equals one parent's version at HEAD; else `kept` (`files` and `named` empty). A file git merges cleanly is never judged. A `<m>` that is no merge (the first commit of a range of commits the run did not record) holds no resolution, so only the merges after it are read.

`merge-unsettled --worktree-path <p> --head <h> --files <json list> [--notes <n>] [--tip <t>]` reads the state a builder left when it
gave up a merge, first aborting a merge it left open when it is the builder's (`main_merge.builders_merge`: `MERGE_HEAD` is the
tip `<t>` and the message opens with `main_merge.RESOLVE_MESSAGE`, which `prove-resolve.md` has the builder's merge carry); a
merge open without that evidence, an owner's begun after `main-conflict` refused none, is left as it is and is `left`, as is a
failed abort: `aborted` (no `MERGE_HEAD`, HEAD is `<h>`, `git status --porcelain --untracked-files=no` empty) with `named` one
`{finding: <file>, restates: <n>}` per file (a blank `<n>` is "the builder gave no reason", no `--notes` "the builder gave no reply or made no merge"; with no `--files` the per-file entries are one "no resolved merge of the integration branch was found"), or `left` with `named` one entry
naming the state ("a merge is in progress in <p> and git merge --abort failed", "the branch moved from <h[:12]> to <head[:12]>" or "the worktree <p> has
uncommitted changes", restating `<n>`) followed by the per-file entries. Both carry `files` and `detail`; `--files` that is not
a JSON list of strings is `error` `usage`.

`worktree-check` takes the same flags (the holder changes nothing it judges) and makes the same judgement with no fetch and no
change: `absent`, `adopted`, `dirty` or `mismatch`. A clean detached HEAD at the branch tip is
`absent` there, so a recheck runs `worktree`, which reattaches it.

`note --repo <owner/name> --issue <n> --evidence <text>` posts `<text>` as one issue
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
`outline-read`, `outline-note`, `outline-preflight`, `outline-slice` and `outline-built` takes `--holder <h>` and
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

`outline-lanes --holder <h> --issue <n>` splits the approved slices into lanes (`outline_lanes.lanes`). One lane is
`{verdict: "one"}`: the slices build one after another in the issue worktree. Several are `{verdict: "several", lanes}`,
`lanes` each lane's first slice number in order, after it made, or found, a worktree and a branch for each lane. It also
carries `synced`, the merge commit (the issue worktree's new HEAD), when the step committed a `--no-ff` merge of main, and no
`synced` after a fast-forward or when nothing was merged; the delivery's merge-review record reads it as the run's own merge
(`land_tally.MADE`). It carries `forwarded`, the issue worktree's new HEAD, only when the step fast-forwarded the branch,
and an error that follows the fast-forward (a lane that fails to be made) carries it too; the record reads it as a move of
the branch's own base (`land_tally`). The
worktree `<worktree>-lane-<digest8>-<k>` (a sibling of the issue worktree) on the branch `<branch>-lane-<digest8>-<k>`,
`<digest8>` the first eight characters of the approved digest and `k` the lane's place from 1, both made from the issue
branch head. A lane whose slices are all built under the approved digest gets none made. Before it makes any lane,
and only when at least one lane to build has no worktree, branch or path yet (a lane that exists is reused at its own
head, so a retry never moves the issue branch under it), it checks that the issue worktree is on the approved branch
(else `error` `branch_mismatch`, nothing merged), fetches `origin/<integration>` into its tracking ref and, when the issue worktree's HEAD
is a strict ancestor of it (the branch holds no commit of its own and is behind), fast-forwards HEAD with
`git merge --ff-only`, so every lane starts from a head that holds current main. A branch that already contains
origin/<integration> is left as it is. A branch that is behind it and has commits of its own takes it in with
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
the lane branches (`git branch -d`). It prints `{verdict: "merged", merged, merges}`, `merged` the slices it merged now and
`merges` the merge commits it made for them, in order (the merge-review record counts them as the run's own), both empty on a
repeat. A slice without a done build is `error` `slice_unbuilt`; a merge that fails without an unmerged path (the signing of
its commit failed, for one) is aborted too when it left a MERGE_HEAD, and is `error` `merge_failed` with git's stderr, every
lane kept: the build ends at the `task` stop, which re-enters `lanes`. A merge
that leaves unmerged paths (`git diff --name-only --diff-filter=U`) is aborted (`git merge --abort`), so the issue worktree
is clean at its pre-merge head, and prints `{verdict: "conflict", slice, lane, files, merges}`: the slice, its lane's slices and the
conflicting files. Every lane worktree and branch is kept; a later visit, after the owner's resolution, merges only the
slices not yet in HEAD and removes them.

`outline-slice --holder <h> --issue <n> --item <k>` prints `{verdict: "built"}` when slice `k` has a done build made
under the approved outline's digest (a build made under an earlier approved outline never counts), else
`{verdict: "read", digest, worktree_path, branch, integration_branch, slice, outline, details, merged_refs, routed,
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
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_tools.claims import issue_body
from agent_tools.delivery import (engine_graders, engine_ledger, holding, issue_branch,issue_reads, lane_rule, look_marker, main_merge, outline_lanes,
                                  outline_record, planner_reads, rereview_brief, router, stacked_branch, stdin_args)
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
PR_FIELDS = "number,state,headRefName,closingIssuesReferences"
# The variables that select another repository than the one `-C` names (a copy of the engine's list).
REPOSITORY_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                  "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                  "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE")


class Failure(Exception):
    """A closed failure: the code, its detail and whether a retry may succeed."""

    def __init__(self, code: str, detail: object, transient: bool = False, named: list[dict] | None = None,
                 extra: dict | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.transient = transient
        self.named = named  # restated findings the failure's answer carries, for a stop's card (None: it carries none)
        self.extra = extra  # members the failure's answer carries as they are (None: it carries none)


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


def judge(issue: Mapping, pulls: Sequence[Mapping], branch: str, number: int) -> tuple[str, int | None]:
    """The first refusing gate for the issue, with the pull request number when one decides it."""
    if str(issue.get("state", "")).lower() != "open":
        return "closed", None
    if any(label.get("name") in PARKED_LABELS for label in issue.get("labels") or ()):
        return "parked", None
    for pull in pulls:
        referenced = {ref.get("number") for ref in pull.get("closingIssuesReferences") or ()}
        if pull.get("state") == "MERGED" and number in referenced:
            return "duplicate", pull.get("number")
    for pull in pulls:
        if pull.get("state") == "OPEN" and pull.get("headRefName") != branch:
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
    except forge_api.ForgeError as error:
        raise _forge_failure(error) from None
    verdict, pr = judge(issue, pulls, branch, args.issue)
    plan = approved_plan(derived["worktree_path"], args.issue, args.holder, comments) if args.holder else ""
    detail = {"clear": "the issue may be delivered", "closed": "the issue is not open",
              "parked": "the issue is parked or awaits verification",
              "duplicate": f"pull request {pr} merged and closes the issue",
              "open-pr": f"pull request {pr} is open for the issue on another branch"}[verdict]
    return {"verdict": verdict, "branch": branch, "worktree_path": derived["worktree_path"],
            "integration_branch": snapshot["bindings"]["vcs"]["integration_branch"],
            "issue_text": issue_text(issue, comments), "plan": plan, "pr": pr, "detail": detail,
            "merged_refs": merged_refs(pulls, args.issue), "fail_proof": fail_proof(snapshot)}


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
        reading = stacked_branch.blocker_state(stack, Path(path), integration)
    except stacked_branch.StackError as error:
        raise Failure("git_failed", str(error)) from None
    if reading.state == "dropped":
        return {"verdict": "dropped", "blocker": stack.blocker, "branch": stack.branch, "detail": reading.detail}
    tip = reading.tip
    landed = reading.state == "landed"  # the integration commit holds the blocker's work: it is what the run takes in
    what = f"origin/{integration} {tip[:12]}, which holds #{stack.blocker}" if landed else f"the head {tip[:12]} of #{stack.blocker}"
    out = {"blocker": stack.blocker, "branch": stack.branch, "tip": tip}
    if _git(path, "merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode == 0:
        return {**out, "verdict": "current", "detail": f"HEAD holds {what}"}
    message = f"Merge origin/{integration} into {{here}}" if landed else f"Merge #{stack.blocker} head into {{here}}"
    return {**out, **_merge_in(path, tip, message, what)}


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
        reading = stacked_branch.blocker_state(stack, Path(path), integration)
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
        return {**out, "verdict": "landed", "detail": f"#{stack.blocker} landed and HEAD holds {target}"}
    return {**out, **_merge_in(path, target, f"Merge {target} into {{here}}", f"{target}, which holds #{stack.blocker}")}


def integration_sync(args: argparse.Namespace) -> dict:
    """Take `origin/<integration>` into the worktree's branch when it is behind (see `integration-sync`)."""
    path = args.worktree_path
    integration = _resolve(path)["bindings"]["vcs"]["integration_branch"]
    ref = f"refs/heads/{args.branch}"
    # the head the run has is judged before the stacked read and any fetch, and never after the command's own merge
    found = _standing(args.holder, Path(path), ref, integration, False)
    if found:
        return _sync_standing(found, path, integration)
    stack = run_stack(args.holder)
    if stack is not None:
        return {"verdict": "stacked", "blocker": stack.blocker,
                "detail": f"the run is stacked on #{stack.blocker}: its blocker sync takes the integration branch in"}
    if _git(path, "branch", "--show-current").stdout.strip() != args.branch:
        raise Failure("git_failed", f"{path} is not checked out on the branch {args.branch}")
    target = f"origin/{integration}"
    try:  # an explicit refspec: a restricted `remote.origin.fetch` leaves the tracking ref stale
        proof.fetch_integration(Path(path), integration)
    except proof.ProofError as error:
        raise Failure("git_failed", str(error)) from None
    found = _standing(args.holder, Path(path), ref, integration, False)  # against the tip just fetched
    if found:
        return _sync_standing(found, path, integration)
    behind = int(_git(path, "rev-list", "--count", f"HEAD..{target}").stdout.strip())
    if behind == 0:
        return {"verdict": "current", "behind": 0, "detail": f"HEAD holds {target}"}
    gap = f"the branch is {behind} {'commit' if behind == 1 else 'commits'} behind {target}"
    try:
        head = proof.sync_branch(Path(path), args.branch, integration)
    except proof.SyncConflict as conflict:
        reason = f"merging {target} conflicts in {', '.join(conflict.files)}"
        return {"verdict": "conflict", "behind": behind, "files": conflict.files, "tip": conflict.tip,
                "detail": f"{gap}; {reason}", "named": [{"finding": gap, "restates": reason}]}
    except proof.ProofError as error:
        reason = str(error)
    else:
        if head is None:  # another process took the tip in after the count: this command made no merge, so judge what it left
            found = _standing(args.holder, Path(path), ref, integration, False)
            if found:
                return _sync_standing(found, path, integration)
            return {"verdict": "current", "behind": 0, "detail": f"HEAD holds {target}"}
        return {"verdict": "merged", "head": head, "behind": behind, "detail": f"merged {target}"}
    return {"verdict": "behind", "behind": behind, "files": [], "detail": f"{gap}; {reason}",
            "named": [{"finding": gap, "restates": reason}]}


def _standing(holder: str | None, path: Path, ref: str, integration: str,
              fetch: bool) -> main_merge.Standing | None:
    """`main_merge.judge` of `ref` against `origin/<integration>`: None, or the standing of the first merge of the
    integration branch the delivery's record does not clear. A reading that failed (`merge` empty) is a `Failure` whose
    code is the standing's reason."""
    found = main_merge.judge(path, holder or None, ref, integration, fetch=fetch)
    if found is not None and not found.merge:
        raise Failure(found.reason, main_merge.standing_named(found, integration)[0]["finding"])
    return found


def _since(path: Path | str, found: main_merge.Standing) -> str:
    """The first parent of the merge `found` names: the commit `landing merge-of --since` reads from."""
    return _git(path, "rev-parse", f"{found.merge}^1").stdout.strip()


def _sync_standing(found: main_merge.Standing, path: str, integration: str) -> dict:
    """The `integration-sync` answer for a standing: `unreviewed` for a refused or imported merge (nothing a review of the
    run can settle), `held` for a merge, or a commit the run did not record, that no review accepted yet, which the
    `main-merge` child reads."""
    named = main_merge.standing_named(found, integration)
    if found.reason in main_merge.REVIEWABLE:
        tip = _git(path, "rev-parse", "--verify", f"origin/{integration}^{{commit}}").stdout.strip()
        return {"verdict": "held", "merge_commit": found.merge, "since": _since(path, found), "tip": tip, "named": named,
                "detail": f"{named[0]['finding']}; the main-merge review reads it"}
    return {"verdict": "unreviewed", "merge_commit": found.merge, "named": named,
            "detail": f"{named[0]['finding']}; reset the branch off it or resolve the merge again, then continue"}


def _main_merge(read, *args):
    """`main_merge`'s reading, its git failure a `Failure`."""
    try:
        return read(*args)
    except (main_merge.MergeError, proof.ProofError) as error:
        raise Failure("git_failed", str(error)) from None


def main_conflict(args: argparse.Namespace) -> dict:
    """What merging `origin/<integration>` (or `--tip`) into the worktree's branch would conflict in (see `main-conflict`);
    a failure carries one `named` entry, so the stop it leads to names what could not be read."""
    return _named_failure(_main_conflict, args)


def main_held(args: argparse.Namespace) -> dict:
    """Whether HEAD holds a hand-settled merge of the integration branch no review has passed (see `main-held`)."""
    return _named_failure(_main_held, args)


def _named_failure(read, args: argparse.Namespace) -> dict:
    try:
        return read(args)
    except Failure as failure:
        if failure.named is None:
            failure.named = [{"finding": "the conflict with the integration branch could not be read",
                              "restates": str(failure.detail)}]
        raise


def _main_held(args: argparse.Namespace) -> dict:
    path, integration, tip, head = _conflict_tip(args)
    found = _standing(args.holder, path, head, integration, False)
    out = {"worktree_path": args.worktree_path, "branch": args.branch, "integration_branch": integration, "head": head,
           "since": head, "tip": tip}
    if not found:
        return {**out, "verdict": "none", "named": [],
                "detail": f"HEAD holds no merge of origin/{integration} that no review of the run accepted"}
    named = main_merge.standing_named(found, integration)
    if found.reason not in main_merge.REVIEWABLE:  # a refused or imported merge: no review of the run can settle it
        return {**out, "verdict": "unreviewed", "merge_commit": found.merge, "named": named,
                "detail": f"{named[0]['finding']}; no review of the run can accept it"}
    return {**out, "verdict": "held", "merge_commit": found.merge, "since": _since(path, found), "named": named,
            "detail": f"HEAD holds a merge of origin/{integration} that no review of the run accepted"}


def _conflict_tip(args: argparse.Namespace) -> tuple[Path, str, str, str]:
    """The worktree, its integration branch, the tip to merge (`--tip`, else the freshly fetched integration branch) and
    HEAD, once the worktree is checked out on the branch."""
    path = Path(args.worktree_path)
    integration = _resolve(args.worktree_path)["bindings"]["vcs"]["integration_branch"]
    if _git(args.worktree_path, "branch", "--show-current").stdout.strip() != args.branch:
        raise Failure("git_failed", f"{path} is not checked out on the branch {args.branch}")
    if args.tip:
        tip = _git(args.worktree_path, "rev-parse", "--verify", f"{args.tip}^{{commit}}").stdout.strip()
    else:
        try:  # an explicit refspec: a restricted `remote.origin.fetch` leaves the tracking ref stale
            proof.fetch_integration(path, integration)
        except proof.ProofError as error:
            raise Failure("git_failed", str(error)) from None
        tip = _git(args.worktree_path, "rev-parse", "--verify", f"origin/{integration}^{{commit}}").stdout.strip()
    return path, integration, tip, _git(args.worktree_path, "rev-parse", "HEAD").stdout.strip()


def _main_conflict(args: argparse.Namespace) -> dict:
    path, integration, tip, head = _conflict_tip(args)
    out = {"worktree_path": args.worktree_path, "branch": args.branch, "integration_branch": integration, "head": head,
           "since": head, "tip": tip, "files": [], "intent": [], "unrecorded": [], "named": []}
    # with no holder nothing is read: `since` stays HEAD (the guarantee lives at landing)
    found = _standing(args.holder, path, head, integration, False) if args.holder else None
    if found and found.reason not in main_merge.REVIEWABLE:  # a refused or imported merge: no builder or review settles it
        return {**out, "verdict": "unreviewed", "named": main_merge.standing_named(found, integration),
                "detail": f"HEAD holds merge {found.merge} of origin/{integration} that no review of the run can accept"}
    if found:  # the commits the review reads as changes to accept, not as a merge, whichever flagged commit is oldest
        out["unrecorded"] = main_merge.unrecorded(path, args.holder, head, integration, fetch=False)
    held = _since(path, found) if found else None  # a merge no review of the run accepted
    held_named = main_merge.standing_named(found, integration) if found else []
    if _git(args.worktree_path, "merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode == 0:
        return {**out, "verdict": "current", "since": held or head, "named": held_named, "detail": f"HEAD holds {tip[:12]}"}
    files = _main_merge(main_merge.conflicted, path, head, tip)
    if not files:
        since = held
        if since:
            return {**out, "verdict": "resolved", "since": since, "named": held_named,
                    "detail": f"merging {tip[:12]} conflicts in no file, but HEAD holds a merge of origin/{integration} "
                              "that settled a conflict"}
        return {**out, "verdict": "clean", "detail": f"merging {tip[:12]} conflicts in no file"}
    target = f"origin/{integration} at {tip[:12]}"
    if _git(args.worktree_path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        raise Failure("merge_in_progress", f"a merge is already in progress in {path}: conclude or abort it first",
                      named=[{"finding": f"a merge is in progress in {path}", "restates": f"merging {target} cannot start"}])
    overwritten = _main_merge(proof.ignored_at_added_paths, path, tip)  # the builder's merge would destroy them
    if overwritten:
        raise Failure("ignored_file", f"merging {target} would overwrite the ignored local file {', '.join(overwritten)} "
                      f"in {path}: move it away first",
                      named=[{"finding": name, "restates": f"an ignored local file that merging {target} would overwrite"}
                             for name in overwritten])
    base = _git(args.worktree_path, "merge-base", head, tip).stdout.strip()
    restates = f"a file that conflicts with origin/{integration} at {tip[:12]}"
    # the builder's merge goes on top of a held resolution, so the review reads from before that resolution too
    return {**out, "verdict": "conflict", "since": held or head, "files": files,
            "intent": _main_merge(main_merge.intent, path, base, tip, files),
            "named": [{"finding": name, "restates": restates} for name in files] + held_named,
            "detail": f"merging origin/{integration} at {tip[:12]} conflicts in {', '.join(files)}"}


def merge_sides(args: argparse.Namespace) -> dict:
    """The conflicted files of a merge commit whose resolution keeps one side whole (see `merge-sides`)."""
    sides = _main_merge(main_merge.one_sided, Path(args.worktree_path), args.merge_commit, args.integration_branch)
    if not sides:
        return {"verdict": "kept", "files": [], "named": [], "detail": "every conflicted file keeps both sides' changes"}
    whole = {"branch": "a resolution that keeps the branch's whole version of the file",
             "main": f"a resolution that keeps origin/{args.integration_branch}'s whole version of the file"}
    return {"verdict": "one-sided", "files": [name for name, _ in sides],
            "named": [{"finding": name, "restates": whole[side]} for name, side in sides],
            "detail": f"{', '.join(name for name, _ in sides)} keeps one side's whole version"}


def merge_unsettled(args: argparse.Namespace) -> dict:
    """Whether a merge the builder gave up on was aborted, or left a state behind (see `merge-unsettled`)."""
    try:
        files = json.loads(args.files)
    except ValueError:
        files = None
    if not isinstance(files, list) or not all(isinstance(name, str) for name in files):
        raise Failure("usage", f"--files is not a JSON list of strings: {args.files!r}")
    path = args.worktree_path
    reason = ("the builder gave no reply or made no merge" if args.notes is None
              else args.notes.strip() or "the builder gave no reason")
    per_file = [{"finding": name, "restates": reason} for name in files] \
        or [{"finding": "no resolved merge of the integration branch was found", "restates": reason}]
    note = ""
    if _git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        if not _main_merge(main_merge.builders_merge, path, args.tip):
            # `main-conflict` refused a worktree with a merge in progress, so one that is not the builder's merge of the
            # tip began after it: the owner's work, which an abort would discard
            state = f"a merge is in progress in {path} that the builder did not start: it is left as it is"
            return {"verdict": "left", "files": files, "named": [{"finding": state, "restates": reason}, *per_file],
                    "detail": state}
        undone = _git(path, "merge", "--abort", check=False)
        if undone.returncode != 0:
            state = f"a merge is in progress in {path} and git merge --abort failed: {undone.stderr.strip()}"
            return {"verdict": "left", "files": files, "named": [{"finding": state, "restates": reason}, *per_file],
                    "detail": state}
        note = "; the merge the builder left open was aborted"
    head = _git(path, "rev-parse", "HEAD").stdout.strip()
    if head != args.head:
        state = f"the branch moved from {args.head[:12]} to {head[:12]}"
    elif _git(path, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        state = f"the worktree {path} has uncommitted changes"
    else:
        return {"verdict": "aborted", "files": files, "named": per_file,
                "detail": f"the merge was aborted: HEAD is {head[:12]} and the worktree is clean{note}"}
    return {"verdict": "left", "files": files, "named": [{"finding": state, "restates": reason}, *per_file],
            "detail": state}


def own_base(holder: str | None, repo_root: str, integration: str) -> str:
    """The revision the run's own work is measured from: `origin/<integration>`, or for a stacked run its blocker's
    current tip (`stacked_branch.own_base`), so no review shows the blocker's change."""
    stack = run_stack(holder)
    if stack is None:
        return f"origin/{integration}"
    return stacked_branch.own_base(stack, Path(repo_root), integration)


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
    return _post(args.repo, args.issue, args.evidence)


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


def _approved_slice(record: Mapping, item: int) -> dict:
    found = next((s for s in record["outline"]["slices"] if s["n"] == item), None)
    if found is None:
        raise Failure("slice_unknown", f"the approved outline has no slice {item}")
    return found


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
    reads = planner_reads.planner_reads(run, planner_reads.projects_roots(os.environ, Path.home()))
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


def _slice_acceptance(record: Mapping, item: int, result: Mapping) -> tuple[list, list]:
    """(entries, absent ids) of the criteria the approved outline assigns to slice `item`, from that slice's build."""
    entries = result.get("acceptance")
    entries = entries if isinstance(entries, list) else []
    found, absent = [], []
    for criterion in record["outline"]["criteria"]:
        if criterion["slice"] != item:
            continue
        match = [e for e in entries if isinstance(e, Mapping) and str(e.get("id")).upper() == criterion["id"].upper()]
        if match:
            found.append(match[0])
        else:
            absent.append(criterion["id"])
    return found, absent


def _is_built(record: Mapping, built: Mapping[int, Mapping], item: int) -> bool:
    """Whether slice `item` has a done build that left no assigned criterion without an acceptance entry."""
    return item in built and not _slice_acceptance(record, item, built[item])[1]


def _lane_names(record: Mapping, k: int) -> tuple[str, str]:
    """(worktree path, branch) of lane `k` of the approved outline: those of the issue, suffixed by its digest and `k`."""
    suffix = f"-lane-{record['digest'][:8]}-{k}"
    return record["worktree_path"] + suffix, record["branch"] + suffix


def _lane_of(lanes: Sequence[Sequence[Mapping]], item: int) -> int:
    return next(k for k, lane in enumerate(lanes, 1) if any(s["n"] == item for s in lane))


def _lane_worktree(record: Mapping, k: int) -> None:
    """Make lane `k`'s worktree and branch from the issue branch head, or find them as a stop left them."""
    path, branch = _lane_names(record, k)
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
    path, branch = _lane_names(record, k)
    issue_path = record["worktree_path"]
    return (os.path.realpath(path) in {entry["real"] for entry in _worktrees(issue_path)} or Path(path).exists()
            or _rev(issue_path, f"refs/heads/{branch}") is not None)


def _issue_head(record: Mapping) -> str:
    return _git(record["worktree_path"], "rev-parse", "HEAD").stdout.strip()


def _sync_issue_branch(record: Mapping) -> tuple[dict | None, str | None, str | None]:
    """Bring the issue branch up to origin/<integration>: `(conflict verdict or None, the merge or None, the fast-forward
    or None)`.

    The second member is the HEAD only when a `--no-ff` merge was committed; the third is the HEAD only when the branch
    was fast-forwarded. No change gives `(None, None, None)`.

    The issue worktree must be on the approved branch (else `error` `branch_mismatch`, nothing merged). A branch that
    already contains origin/<integration> is left alone; one that holds no commit of its own is fast-forwarded to it,
    and one with commits of its own takes it in with `git merge --no-ff`.
    """
    path, integration = record["worktree_path"], record["integration_branch"]
    remote = f"origin/{integration}"
    checked_out = _git(path, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    if checked_out != f"refs/heads/{record['branch']}":
        raise Failure("branch_mismatch", f"the issue worktree {path} is on {checked_out or 'a detached HEAD'}, "
                                         f"not on its branch {record['branch']}")
    try:  # explicit destination: a restricted fetch refspec would otherwise leave the tracking ref stale or absent
        _git(path, "fetch", "--quiet", "origin", f"+refs/heads/{integration}:refs/remotes/{remote}")
    except Failure as failure:
        raise Failure(failure.code, failure.detail, True) from None
    if _rev(path, remote) is None or _contains(path, remote):
        return None, None, None
    ahead = _git(path, "merge-base", "--is-ancestor", "HEAD", remote, check=False)
    if ahead.returncode > 1:
        raise Failure("git_failed", ahead.stderr.strip())
    if ahead.returncode == 0:
        _git(path, "merge", "--ff-only", "--quiet", remote)
        return None, None, _issue_head(record)
    conflicting = _merge(path, "-m", f"Merge {remote} into {record['branch']}", remote)
    if conflicting:
        return {"verdict": "conflict", "against": remote, "files": conflicting}, None, None
    return None, _issue_head(record), None


def outline_lane_worktrees(args: argparse.Namespace) -> dict:
    """Split the approved slices into lanes and make the worktree of each lane that still has a slice to build."""
    run = outline_record.root_run(args.holder, args.issue)
    record = outline_record.approved(run)
    lanes = outline_lanes.lanes(record["outline"]["slices"])
    if len(lanes) < 2:
        return {"verdict": "one"}
    built = outline_record.built(run, record["digest"])
    unbuilt = [k for k, lane in enumerate(lanes, 1) if not all(_is_built(record, built, s["n"]) for s in lane)]
    # a lane that already exists is reused at its own head, so main is taken in only for a lane still to be made
    conflict, synced, forwarded = (_sync_issue_branch(record) if any(not _lane_present(record, k) for k in unbuilt)
                                   else (None, None, None))
    if conflict:
        return conflict
    try:
        for k in unbuilt:
            _lane_worktree(record, k)
    except Failure as failure:  # the branch already moved: the failure's answer carries the fast-forward, a retry has none
        if forwarded is not None:
            failure.extra = {"forwarded": forwarded}
        raise
    return {"verdict": "several", "lanes": [lane[0]["n"] for lane in lanes],
            **({} if synced is None else {"synced": synced}), **({} if forwarded is None else {"forwarded": forwarded})}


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
    if _is_built(record, built, args.item):
        return {"verdict": "built"}
    chosen = _approved_slice(record, args.item)
    path, branch, integration = record["worktree_path"], record["branch"], record["integration_branch"]
    lanes = outline_lanes.lanes(record["outline"]["slices"])
    if len(lanes) > 1:  # the lane's own worktree, and only the slices built there before this one
        path, branch = _lane_names(record, _lane_of(lanes, args.item))
        diff, commits = _lane_view(path, record["branch"], f"origin/{integration}")
    else:
        base = own_base(args.holder, path, integration)  # a stacked run's blocker change is not this slice's
        diff = _git(path, "diff", f"{base}...HEAD").stdout
        commits = _branch_commits(path, integration, base if run_stack(args.holder) else None)[1]
    return {"verdict": "read", "digest": record["digest"], "worktree_path": path, "branch": branch,
            "integration_branch": integration, "slice": chosen, "outline": record["text"],
            "details": record["details"], "merged_refs": record["merged_refs"], "routed": record["routed"],
            "route_detail": record["route_detail"], "reads": record["reads"], "diff": diff,
            "commits": commits, "fail_proof": fail_proof(_resolve(args.repo_root or str(Path.cwd())))}


def _contains(path: str, commit: str) -> bool:
    """Whether `commit` is an ancestor of HEAD in `path`."""
    done = _git(path, "merge-base", "--is-ancestor", commit, "HEAD", check=False)
    if done.returncode > 1:
        raise Failure("git_failed", done.stderr.strip())
    return done.returncode == 0


def _remove_lanes(record: Mapping, lanes: Sequence[Sequence[Mapping]]) -> None:
    """Remove each lane's worktree and delete its branch, whatever a stop or an earlier merge left of them."""
    issue_path = record["worktree_path"]
    registered = {entry["real"] for entry in _worktrees(issue_path)}
    for k in range(1, len(lanes) + 1):
        path, branch = _lane_names(record, k)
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
    """Merge the built slices into the issue branch in slice order, then remove the lanes. `merges` names each merge commit
    it made, in order, which the merge-review record counts as the run's own (`land_tally.MADE`)."""
    run = outline_record.root_run(args.holder, args.issue)
    record = outline_record.approved(run)
    built = outline_record.built(run, record["digest"])
    path, merged, merges = record["worktree_path"], [], []
    lanes = outline_lanes.lanes(record["outline"]["slices"])
    for item in sorted(s["n"] for s in record["outline"]["slices"]):
        if item not in built:
            raise Failure("slice_unbuilt", f"no built slice {item}")
        commit = built[item]["commit"]
        if _contains(path, commit):
            continue
        conflicting = _merge(path, "-m", f"Merge slice {item} of issue {args.issue}", commit)
        if conflicting:
            lane = next(found for found in lanes if any(s["n"] == item for s in found))
            return {"verdict": "conflict", "slice": item, "lane": [s["n"] for s in lane], "files": conflicting,
                    "merges": merges}
        merged.append(item)
        merges.append(_git(path, "rev-parse", "HEAD").stdout.strip())
    _remove_lanes(record, lanes)
    return {"verdict": "merged", "merged": merged, "merges": merges}


def outline_built(args: argparse.Namespace) -> dict:
    """The slices' builds as one build result: the first slice's start and the issue branch's head.

    The acceptance is each approved criterion's entry from the build of the slice the outline assigns it to, in the
    outline's order; a criterion whose slice returned none is `error` `acceptance_missing`.
    """
    run = outline_record.root_run(args.holder, args.issue)
    record = outline_record.approved(run)
    numbers = [s["n"] for s in record["outline"]["slices"]]
    done = outline_record.built(run, record["digest"])
    missing = [n for n in numbers if n not in done]
    if not numbers or missing:
        raise Failure("slice_unbuilt", f"no built slice {missing or 'in an outline with no slice'}")
    results = [done[n] for n in numbers]
    by_slice = {n: _slice_acceptance(record, n, done[n]) for n in numbers}
    absent = [i for n in numbers for i in by_slice[n][1]]
    entries = {str(e["id"]).upper(): e for n in numbers for e in by_slice[n][0]}
    acceptance = [entries[c["id"].upper()] for c in record["outline"]["criteria"] if not absent]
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
    sub = commands.add_parser("main-conflict")
    for option in ("--worktree-path", "--branch"):
        sub.add_argument(option, required=True)
    sub.add_argument("--tip", default="")
    sub.add_argument("--holder", default="")
    sub = commands.add_parser("main-held")
    for option in ("--worktree-path", "--branch"):
        sub.add_argument(option, required=True)
    sub.add_argument("--tip", default="")
    sub.add_argument("--holder", default="")
    sub = commands.add_parser("merge-sides")
    for option in ("--worktree-path", "--integration-branch", "--merge-commit"):
        sub.add_argument(option, required=True)
    sub = commands.add_parser("merge-unsettled")
    for option in ("--worktree-path", "--head", "--files"):
        sub.add_argument(option, required=True)
    sub.add_argument("--notes")
    sub.add_argument("--tip", default="")
    for name in ("worktree", "worktree-check"):
        sub = commands.add_parser(name)
        sub.add_argument("--repo-root", required=True)
        sub.add_argument("--branch", required=True)
        sub.add_argument("--worktree-path", required=True)
        sub.add_argument("--holder")
    sub = commands.add_parser("note")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--evidence", required=True)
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
                 "outline-slice", "outline-merge", "outline-built", "open-findings"):
        sub = commands.add_parser(name)
        sub.add_argument("--holder", required=True)
        sub.add_argument("--issue", required=True, type=number)
        if name.startswith("outline-note"):
            sub.add_argument("--repo", required=True)
            sub.add_argument("--digest", required=True)
        if name in ("outline-slice", "outline-lane"):
            sub.add_argument("--item", required=True, type=number)
        if name == "outline-slice":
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
            "main-conflict": main_conflict, "main-held": main_held, "merge-sides": merge_sides, "merge-unsettled": merge_unsettled,
            "worktree": worktree,
            "worktree-check": worktree_check, "note": note, "plan-read": plan_read,
            "plan-note": plan_note, "read": read, "lane": lane, "criteria-form": criteria_form, "outline-read": outline_read,
            "outline-note": outline_note, "outline-note-check": outline_note_check,
            "outline-preflight": outline_preflight, "open-findings": open_findings,
            "outline-lanes": outline_lane_worktrees, "outline-lane": outline_lane, "outline-slice": outline_slice,
            "outline-merge": outline_merge, "outline-built": outline_built, "rereview-brief": rereview_brief_check,
            "branch-head": branch_head}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(stdin_args.expand(argv, parser))
    try:
        emit(COMMANDS[args.command](args))
    except Failure as failure:
        emit({"verdict": "error", "error": failure.code, "transient": failure.transient,
              "detail": failure.detail, **({"named": failure.named} if failure.named else {}), **(failure.extra or {})})
        return 1
    except outline_record.RecordError as error:
        emit({"verdict": "error", "error": error.code, "transient": False, "detail": error.detail})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
