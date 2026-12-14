"""`landing`: the readings an engine landing of one issue makes; none changes anything.

Every call prints exactly one compact JSON object on one stdout line with a `verdict`.
Exit 0 carries any verdict but `error`; exit 1 is `error` (`{verdict, error, transient,
detail}`, `error` the closed code, `transient` true for a failure worth retrying); a usage
error is exit 2 with `error` `usage`.

`prepare --repo-root <path> --issue <n> --repo <owner/name> [--holder <h>]` prints `{verdict, branch,
worktree_path, integration_branch, head, title, body, closes, detail}`. The branch and the
worktree are `issue-branch`'s. The verdict is `ready` exactly when the worktree is clean
(`git status --porcelain --untracked-files=no` prints nothing: an untracked file is no edit of the
task, and the verified tree leaves it out) and its current tree equals the tree in its
`verified-tree.json` record, so `ready` is never said for a tree that was not verified or for
a dirty worktree; else `unverified`. With `--holder`, first, a `HEAD` that holds a merge `land_tally.held_refusal`
names is `unreviewed` (the same fields, `merge_commit`, a `detail` naming it and a `named` entry), whatever the tree, so no
land attempt goes on from a head a merge review refused (issue 2389); a holder naming no run holds none, and a refused merge
the object store no longer has is held by nothing. With `--holder`, a clean worktree whose tree is not the recorded verified tree
(a verified record exists) is `synced` instead when `land_tally.unreviewed(holder)` is false and `HEAD` is the head of the
delivery's latest `merge-of` result graded `clean`, or of its latest `expect` result that followed a passing `merge-review`,
`merge-rereview`, `ci-review` or a held `ci-mechanical` or `merge-mechanical` (`land_tally.synced_head`): a head the
landing's own sync made, with no commit of its own, or
one whose fix commits a review passed. The engine's landing sends it on to the push and the gate, whose required checks on that head are its
verification; a new commit or a dirty worktree makes `HEAD` another head, which stays `unverified`. `head` is the worktree's `HEAD`. `title` is the issue
title with `"`, `'`, `$`, a backtick, a backslash, `!` and line breaks removed and runs of
spaces collapsed, so the guard accepts it in a command line. `closes` is `criteria_close` of
the issue body, and `body` is `Closes #<n>. Delivered by the engine.` when it is true and no criterion's
measure asks for a posted result (`issue_body.posted_measures`: the merge would close the issue before
close-out checks that result, which closes it itself once it is posted), else `Refs #<n>. Delivered by the engine.`, a space and `Size findings: ` and the size findings of the worktree
against the merge base with `refs/remotes/origin/<integration>` (`size_findings.worktree_size_findings`: the
reporting rules' findings, then the cap breaches of the worktree's own engine the merge base does not carry)
joined by `; `, each encoded by `guard_safe` (a character the guard refuses in a quoted word, or `%`, becomes
`%` and its two hex digits, so a path reads back exactly). The section holds at most `FINDINGS_BYTES` bytes:
the findings that fit, then `and <n> more; the conformance ci job log lists every one`. When none is found
nothing is added, and when they cannot be read it ends `Size findings unavailable: <reason>`. When the contract declares
`bindings.workflow.tests.record` (issue 2140), `Suite time: ...` follows (`suite_record.suite_line` of the declared timings file
at the merge base with `refs/remotes/origin/<integration>`, read by `git show`, and in the worktree, the changed paths being
those of `git diff` between them, made guard-safe; `Suite time unavailable: <reason>` when it cannot be read). The body ends in ` Accepted head: <head>`, the worktree's `HEAD`. Findings and the
suite line inform and never gate: the verdict is that of the worktree and the tree alone (a `Review calibration` sentence, `calibration_body`, follows the fallback sentence).

`body --repo <o/n> --pr <n> --body <text> [--head <sha>]` refreshes the findings and the head of a pull request already
open for a pushed head: with `--head`, `<text>` is first made to end in `Accepted head: <sha>` (an earlier such closing
line replaced); when the pull request's body begins with the engine's own lead (the part of `<text>` up to and including
`Delivered by the engine.`) and is not `<text>`, it is replaced by `<text>` and the verdict is `refreshed`; a
body someone else wrote, or one already equal, is `unchanged`.

`ready --repo <o/n> --pr <n>` marks an open draft pull request ready for review with `gh pr ready`, through the forge runner:
`ready` when the pull request was a draft (the call is made), `already` when it is not one (nothing is called). The
draft state is the forge's, read on every call and stored nowhere; a pull request that is not open, or a read or a
call that fails, is `error`.

`pushed --repo-root <path> --branch <b> --head <sha>` reads `git ls-remote origin
refs/heads/<b>` and prints `pushed` (origin holds `<sha>`), `head-moved` (it holds another
sha, the `remote` member) or `absent` (origin has no such branch).

`pull --repo <owner/name> --branch <b> --integration-branch <i>` reads the open pull requests
headed at `<b>` and keeps those into `<i>`: `open` (`pr`, `head`, `url` of the one), `absent`
(none); more than one is `error` `ambiguous_pull`. With `--holder <h>` and no open pull request into `<i>`, a pull
request the delivery's ledger recorded (`land_tally.OPENED`, whether it created that pull request or reused it)
answers `closed` (`pr`) instead of `absent`, so no second pull request replaces it; an `opened` answer with no
integer `pr` (an `error`, `absent` or `refused` one) is passed over for the latest one that has it.

`looked --repo-root <path> --issue <n> --repo <owner/name> --holder <h>` is the look's re-entry read of the delivery's
ledger. It needs a recorded published pull request (`land_tally.OPENED`, an integer `pr` and a 40-hex `head`), else it
answers `first` (`worktree_path`, `branch`, `integration_branch`). Then it reads the published pull request: `closed`
(`pr`, `state`) when it is not `OPEN`; `moved` (`pr`, `head` published, `remote`, `worktree`, `dirty`, `detail` naming
the first of: the remote head, the worktree head, uncommitted edits) when the remote head is not the published head
(unless the owner pushed the worktree's reviewed commit), the worktree's `HEAD` is not the published head and the
delivery's ledger may hold a commit no review passed (`land_tally.unreviewed`: a fix whose review rejected it or
stopped the run, or a fix that stopped untested, not done or silent, which may have committed), or the worktree is
dirty, so such a commit is never verified and pushed by a continue, while a reviewed one that a later stop kept from
the push is published by the look run's first path; else `open` (`pr`, `head`, and the placement) when the look read
(`land_tally.LOOK_READS` verdict `approved` or `needed`) names that pull request and head and the worktree and the
pull request are both still at that head, and `first` otherwise: no look read of that head, a reviewed commit past
it (the owner was asked about the old head, not this one), or a read of verdict `look` (a land attempt's hand-back
of a head it moved, never verified or read for its required checks). The look run then verifies the head and reads
its checks before the owner is asked about it, and `land` hands such a head to that run, not to an owner stop.
With no publication yet it answers `moved` (`pr`, `head` and `remote` None, `worktree`, `dirty`, `detail`) instead of
`first` when an answer fix's commit no review passed is pending (`land_tally.answer_unreviewed`: a verify, check or
merge fix is not) and the worktree's `HEAD` is not the `base` of the answer fix's placement (`land_tally.PLACED`), or when the commit the answer's review covered is not the
worktree's `HEAD`; after a publication that is one more `moved` cause, after the unreviewed one and before uncommitted
edits. The covered commit is the optional `--commit`, else the one a `relooked` that stopped `moved` left held
(`land_tally.moved_commit`), so a continue's plain `looked` still stops at a worktree that advanced past it.

`merged --repo <owner/name> --pr <n> --head <sha>` reads the pull request: `merged` (its
state is `MERGED`; `merge_commit` is the merge commit's sha) or `open` (it is not merged).
`head` is the pull request's own head sha, for the caller to compare with `<sha>`.

`lock --repo <owner/name> --integration-branch <i> --head <sha>` takes the land lock of `<i>` at
`<sha>`, waiting its turn (`forge-claim land acquire --wait`): `held` (the lock's verdict is
`acquired`, `already_held` or `moved`), `contended` (another pull request holds it past the wait),
`no-pull` (no open pull request into `<i>` is headed at `<sha>`, so no lock was taken) or `error`.
The lock's own answer is the `lock` member. `held` with the same flags reads the lock once and
never waits: `held` (`already_held` or `moved`), `retaken` (`acquired`: the lock was lost and taken
again, which is never `held`), `contended`, `no-pull` or `error`. A lock is freed only by `free` and `release`.
`held` takes the optional `--holder <h>`, `--issue <n>` and `--pr <n>`: when the lock reading is `held`, `--holder`
is given and the delivery has a look run (`land_tally.looked`, a marked delivery), it also reads the look at
`--head` (`look_approval.read_status`; `--issue` and `--pr` are then required): `approved` (an exact marker, or an
approval the look step keeps from an earlier head, `kept_from`) keeps `held` and adds `pr` and `head`. `held` reads the
look as the look step's `answer` does, and a kept look holds, so a head moved by a clean merge of the integration
branch is merged with no second look (issue 2790). A `needed` reading answers `look` (`pr`, `head`, `lock`), which
leads to awaiting-look: the owner is
asked, as a host that cannot shoot is; any other look verdict or a forge failure answers `look-refused` (`look`,
`detail`). An unmarked delivery reads no look.

`checks --repo-root <path> --repo <owner/name> --pr <n> --head <sha>` reads the pull request's check
rollup every `CHECK_POLL_SECONDS` for at most `CHECK_BOUND_SECONDS`: `green`, `red` (`failing`, the
names), `pending`, `moved` (the rollup was read at another head, `remote`), `conflicted` or `error`. The forge's
`mergeable` is read in the same call: once the head is the asked one, `CONFLICTING` answers `conflicted` at once, before
the rollup is judged and with no wait (a pull request that conflicts runs no workflow, so its rollup never settles);
`UNKNOWN` and `MERGEABLE` are judged by the rollup as before, and every poll reads the field again. A pull request
that cannot be merged runs no workflow either, so a head with no check run at all (an empty rollup) answers `conflicted`
too once `NO_RUN_GRACE_SECONDS` (300, ten polls) have passed since the read began, but only while `mergeable` is still
`UNKNOWN`, the forge not having computed a merge. `MERGEABLE` with no run is left to `pending`: the forge has computed a
clean merge, so a missing run is a workflow that did not trigger, and a sync would merge nothing and push no head; a view
with no `mergeable` field is likewise never judged so. A bound below the grace answers `pending` first. A `CheckRun`
is green when it is `COMPLETED` with conclusion `SUCCESS`, `SKIPPED` or `NEUTRAL`, a `StatusContext`
when its state is `SUCCESS`. With required checks declared in the contract each must be named by an
entry and every entry naming it green; with none declared every entry counts and one is needed. A check is judged
by its latest runs only: an entry is skipped when another of the same name, type and `workflowName`
has a strictly later readable `startedAt` (the guard's rule; a tie or an unreadable one stays).

`mergeable --repo <owner/name> --pr <n> --head <sha>` is the conflict read of a look that never runs `checks` (a
carried look, asked about again): it reads the same fields and judges them as `checks` does. `moved` (another head,
`remote`), `conflicted` (`CONFLICTING`, or no check run while `UNKNOWN` once `NO_RUN_GRACE_SECONDS` have passed since the
read began), else `clear`, after re-reading an `UNKNOWN` mergeability every `CHECK_POLL_SECONDS` for at most
`NO_RUN_GRACE_SECONDS` (never past `CHECK_BOUND_SECONDS`, so a zero `LANDING_BOUND_SECONDS` answers after one read);
a forge failure is `error`.

`required --repo <owner/name> --pr <n> --head <sha>` is the look's second green read, judged by the forge's required
checks and their apps as `verify_checks.pr_green_state` judges them (classic protection and the active rulesets, an
app-bound check met only by that app's run); land's procedure does not use it. It reads the pull request's REST state
and head: `closed` (`state`, a pull request that is not `open`, whatever its head; no check is read), `moved` (another
head, `remote`; no check is read), else `red` (`failing`, the names), `pending` (`pending`, the names of the runs not
completed and of the required checks not met) or `green`; a forge failure or an invalid payload is `error`. A
`pending` read is repeated as `checks` repeats its own, every `CHECK_POLL_SECONDS` for at most `CHECK_BOUND_SECONDS`,
so a required check that has not reported yet is waited for and not counted against the look's pending waits.

`pending --holder <h>` reads the current look or attempt run of the delivery's ledger (`land_tally`): `wait` or
`spent` (in an attempt, the last check read that was pending used up `PENDING_WAITS`: reads before the lock reset on
any other answer, reads under it never; in a look run, its pending check reads, counted whether the branch was
behind or not, used up `PENDING_WAITS`, with no reset).
`red --holder <h> --worktree-path <w> --integration-branch <i>` answers what a red check read does next: `stale`
(the first poll after a rerun of the failed jobs), else `sync` (the worktree is behind `origin/<i>`, after a fetch,
and the lock is held) or `presync` (behind, no lock), else `checks` (a red-check fix was already entered in any look or
attempt run of the delivery) or `fix`; `failing` carries the names of the latest check read and `behind` is true when
the worktree is behind. `lock-budget --holder <h>` answers `again` or `spent` by the lock wait budget of the
current attempt, with `waits` the contended answers counted. `sync-fixes --holder <h>` answers `spent` when a sync
review fix was already entered in any look or attempt run of the delivery, else `fix`. Each of the four is `error` (`no_run`,
`no_attempt`, `ledger_unreadable`) when the ledger cannot be counted.

`unrelated --holder <h> --worktree-path <w> --integration-branch <i> --repo <owner/name> --pr <n> --head <sha>` (issue 2166)
is the reading a red head gets before a CI fix, none of it a forge write: `rerun` (`run`, `runs`, `members`, `touched`, `head`)
when each failed newest run of a workflow of the pull request at the head has a failed job that names a `suite-runner:
failed <member>` (a failed job that names none is a gate over the others and is ignored), no member is a path the change
(`origin/<i>...HEAD`) touches and every run of the head is at its first attempt, `run` the next run to start again;
`rerun-done` once every run of the stored set has a `ci-rerun` visit; `related` (a member is touched), `unread` (no failed job of a failed run names a member), `rerun-seen` (a run of the head is past its first
attempt and the delivery did not rerun it) or `spent` (the delivery already ran its one rerun). `land_tally` holds the set
and the visits; `unrelated_red`'s docstring has the rules.

`main --repo-root <path> --repo <owner/name> --integration-branch <i> --head <sha>` (issue 1999, ADR-delivery-033) is
the reading a landing makes between its green checks and the lock: is `main` red? It fetches `origin`, lists the
`MAIN_COMMITS` newest first-parent commits of `origin/<i>` and reads each one's check runs (newest first, until every
check the contract declares as required has a completed run): each declared check is judged by its newest completed run
(the latest `completed_at`; a check with no completed run on those commits is not judged, and a contract declaring none
judges nothing). `green` when each judged run concluded `success`, `neutral` or `skipped`; `red` (`failing`, the names, and
`commit`, the newest of the commits that carry a red run) otherwise; `fixing` (the same members) when it is red but
`--head` contains `commit` and every declared check has a completed passing run at `--head`, so the head is the fix and
may land; `error` when the commits or the runs cannot be read. `main-wait --holder <h>` sleeps one `MAIN_POLL_SECONDS`
poll (none when `LANDING_BOUND_SECONDS` bounds the waits to 0) and answers `again` or `spent` by the attempt's
`land_tally.main_budget`, `waits` the visits counted; it is `error` when the ledger cannot be counted. `move-budget
--holder <h>` answers `again` while the attempt's `merge-of` has answered `moved` fewer than `land_tally.MAIN_MOVES`
times (`land_tally.main_moves`, `moves` the count), else `spent` with `moves` and a `report` naming how many times the
integration branch moved during this landing; it is `error` when the ledger cannot be counted.

`free --repo <owner/name> --integration-branch <i> --holder <h>` frees the land lock of `<i>` when it is at a sha
a lock step of any attempt of the delivery held (`land_tally.held_shas`, so a continue's new attempt still frees
what an earlier one took): `released` (freed, free already, at another sha, or the delivery has no attempt) or
`unreleased` (any failure, `detail`); it never answers `error`. `release --repo-root <path> --issue <n> --repo
<owner/name> --holder <h> --items <json>` frees it the same way after a call of the attempt and answers
`items[0].end` when it is one of `RELEASE_ENDS` (which includes `awaiting-look`, a head that needs a new look; else
`land`), or `unreleased`; it never answers `error` either. An answer `sync-review` also carries `merge_commit` and `named` when
the worktree's `HEAD` still holds a refused merge, so the parent's stop names it (issue 2389).

`head --worktree-path <w> [--holder <h>]` prints `clean` or `dirty` (`git status --porcelain --untracked-files=no` prints anything, so an untracked file the fix left is not dirty) with `head`, the
worktree's `HEAD`; with `--holder`, a `HEAD` that holds a merge `land_tally.held_refusal` names is `unreviewed` instead, with that `head`,
`merge_commit` and `named`: the `head` it answers is the one the attempt pushes and merges, so the refusal is checked against that sha (issue 2389). `probe --worktree-path <w> --integration-branch <i>` fetches `origin`, then runs `git merge-tree
--write-tree --name-only --no-messages HEAD origin/<i>` and prints `clean` (exit 0, `origin/<i>` an ancestor of
`HEAD`), `behind` (exit 0, not an ancestor) or `conflicted` (exit 1 whose first line is a 40 hex tree id; `files`
the remaining non-empty lines); any other exit or output is `error` `probe_failed`, for exit 1 alone proves no
conflict. It changes nothing in the worktree or its index. `merge-of --worktree-path <w> --integration-branch <i>`
fetches `origin` first (main may have moved since the resolver's own fetch) and reads M, the newest first-parent
merge commit of `HEAD`: `none` (no M, or `origin/<i>` is not an ancestor of `HEAD` and no merge made by this landing
merged it, `merge_commit` empty), `moved` (a merge of the integration branch made by this landing, M's second parent
being an ancestor of `origin/<i>`, but `origin/<i>` is not an ancestor of `HEAD`; `merge_commit` is that merge, the
newest in `<since>..HEAD` with `--since`, else M), `clean` (`HEAD` is M and a fresh merge of M's parents has M's tree)
or `review` (a conflicted merge, an evil merge, or commits on top of M); `merge_commit` is M and `head` is `HEAD`.
`--since <sha>` (also spelled `--head`, the flag the procedure's `expect.head` input makes) limits `moved` to merges
in `<sha>..HEAD`, so a merge the branch inherited is no move, and widens `clean` and `review` to every first-parent
commit there: `clean` only when `HEAD` is a merge and each commit there is a merge a fresh merge of its parents
reproduces, else `review` with `merge_commit` the oldest merge in that range (a range with no merge, or no `--since`,
grades the newest merge alone).

`fresh --worktree-path <w> --integration-branch <i> --repo <owner/name> --pr <n> --holder <h> [--repo-root <p> --head <sha>]`
is `probe` for the lock-time reading, after one reading of `main` when `--repo-root` and `--head` are given (issue 1999: main
may have gone red while the landing waited for the lock): `red` (`failing`, `commit`, as `main` answers it) when it is red
and `--head` is not its fix, so the landing frees the lock and waits, else `clean` and `conflicted` as `probe` answers them. For a branch that is behind it compares what
the change touched with what `origin/<i>` moved, each selected with the touched-tests rules the delivery's
verification recorded (`land_tally.selection_rules`, `touched_tests.compare`), and answers `behind` when the two
share anything (`overlap`, a side being full included). With nothing shared, or no rules recorded (nothing is
compared then), it reads the
pull request's `mergeStateStatus`: `BEHIND` is `forced` (the rule `required_status_checks.strict`, branch
protection makes the branch sync), `CLEAN`, `UNSTABLE` or `HAS_HOOKS` is `disjoint` (the checks already green
stand for the merge, but never with no rules recorded), any other state is `behind`. Each carries `files`, `overlap` and `moved` (the paths
`origin/<i>` changed); a side that cannot be read is `error` `compare_failed`.

`forced-wait --holder <h>` reads the delivery's attempt ledgers (`land_tally.forced_waits`): each `fresh` result
graded `forced` is paired with the first `CHECK_STEPS` result graded `green` stored after it. `forced` carries
`waits` (`rule`, `minutes` to one decimal, `since` and `until`, the two stored times) and a `report` sentence that
names branch protection's up-to-date rule, the minutes waited and a merge queue as the proposed replacement, a
decision for the project lead and owner; `none` has no `waits`. Each carries `gate_minutes` and `lock_minutes` and ends its
`report` with them, so the engine's summary shows the minutes of every landing (issue 1999). A ledger that cannot be read is `error`.

`fixed --status X --start-head S --commit C --tests T --notes N --head H` (its members may come on standard input as
`--stdin-args` and a JSON list of `[flag, word]` pairs, as `stdin_args` reads them) reads a fix reply: `untested` (C is not
empty and not H, and `T` is not a JSON list with at least one non-blank string), else `not-done` (X is not `done`,
S is not H or C is empty), else `unchanged` (C is H with non-blank N), `silent` (C is H with blank N) or `committed`.
With the optional `--worktree-path W`, a C that is not H must also be `W`'s `HEAD` with H as its one parent (a second
commit, a merge or another tip is `not-done`), so a fix review sees, and a push publishes, exactly one commit on H.
A C that is `W`'s `HEAD` cut to a prefix of at least 7 digits and filled out with zeros is read as that `HEAD` (issue 2470),
by the flag form as by `fixed --holder`, which prints it as `commit`; no other value is padded or truncated.
With `--integration-branch I` and `--worktree-path W` (issue 2745; only the two owner-answer `answer-fixed` steps pass it), a done
reply with start head H whose C is `W`'s `HEAD`, a merge with H as its first parent and a second parent that is an ancestor of
`origin/I` as it is now (no fetch), and whose tree a fresh merge of its parents reproduces (`merge-of`'s clean rule), is `committed`
whether or not it names a test: a clean sync with main, which carries no change of its own. Any other merge, and every call
without the flag, keeps the rules above.

`answer-place --repo-root <path> --issue <n> --holder <h>` places an owner answer's fix: `placed` with `worktree_path`,
`branch`, `integration_branch`, `head` (the worktree's `HEAD`), `base` (the head the delivery published, else `head`) and
`read` (whether a step read the standing answer, `land_tally.answer_read`). The location is the one the issue's title and
refs derive, unless `--worktree-path`, `--branch` and `--integration-branch` (all three or none) name it, as a build
names the one its approved preflight read (issue 2362). A worktree with uncommitted tracked edits is
`error` `dirty_worktree`, a worktree not checked out on the issue's branch is `error` `wrong_branch`, and a `base` that
is not under `HEAD` is `error` `base_unreachable`. An answer fix cut after its fixer started, before its check ran
(`land_tally.answer_fix_pending`), is placed again as unread (`read` false) over the recorded placement's `base`, so the
answer is applied once more on the head the fixer left, and its review covers that range; a build's `answer-apply` session
cut before it finished (`land_tally.answer_apply_pending`) is placed again as unread too, and its uncommitted edits are no
`dirty_worktree`: the session that applies the answer again finishes them; an unreviewed commit it may have
left holds a plain `looked` as a committed one does. With `--worktree-path`, a
reply that names `head` as its commit (`unchanged`, `silent`) while the worktree's `HEAD` is another commit is `not-done`.
With the optional `--base B` of `fixed --holder`, an `unchanged` reply with `B` not `H` while a commit the answer review
can settle is pending (`land_tally.answer_owed`: an answer, owner, check or merge fix commit, never a verify fix) is
`committed`: the commit is `H`, the range `B..H` still owes its review.

`fixed --holder X --worktree-path W --head H` reads the latest `ci-fix` or `answer-fix` result of the run's ledger instead of the
flags (which stay accepted, for a procedure copy saved before issue 2062, and are then all required but
`--worktree-path`), and prints `start_head`, `commit` and `notes` beside the verdict. With a reply every rule above
stands, `untested` included. A session cut by its bound stored no reply (its result holds only the fired `bound`):
the verdict is `committed` only when W's `HEAD` is exactly one commit on H and the tree is clean (untracked files
included), with `commit` that HEAD and `notes` saying the session was cut by its wall bound after committing; any
other tree is `not-done`. The cut session recorded no test: the pull request's required checks, which run after the
push, are its test. Nothing is stored: the reply, or its absence, is re-read from the ledger on each call.
With the `mechanical-fix` trial switch on for the run (`mechanical_fix.switched_on` of `land_tally.current`, read from
its `run_started` event on each call), a `committed` verdict is `mechanical` instead when the latest fix reply of the
run is a `ci-fix` reply: the route runs the skipped-test lint, not the CI review. An `answer-fix` reply, and a run with the switch
off or no record of it, keep `committed`. With the flags and `--holder` both (a merge fix's step), the flags carry the
reply as without `--holder` and the holder only names the run whose switch is read: `committed` is `mechanical` with the
switch on, the lint of the merge fix standing in for the re-review. With the switch on the step also carries
`--worktree-path` and `--integration-branch`, so the commit the reply names is verified in the worktree as no review reads it;
with it off the worktree is not read, as before.

`merge-state --repo <o/n> --pr <n>` reads `mergeStateStatus`: `behind` (`BEHIND`), `blocked` (`BLOCKED`) or `other`,
with `state` the raw string; a missing or non-string value is `error`. `pr-head --repo <o/n> --pr <n> --head <sha>`
prints `pushed` (the pull request's `headRefOid` is `<sha>`) or `head-moved`, with `remote`; a missing one is
`error`.

`LANDING_BOUND_SECONDS`, when a decimal integer from 0 up, replaces the check poll bound and the land lock wait
bound for the process (0: `checks` answers `pending` after one read and `lock` answers `contended` without
waiting); any other value is ignored. The lock wait is the `--bound` of the `forge-claim land acquire --wait` child
(`LANDING_BOUND_SECONDS` capped at 3000, the child's own bound when the variable is unset).

Every lock call is one `forge-claim land` child, run and graded by `lock_child` (the answer's `verdict` and `error`, not
an exit status). `free` reads `land status` only when a lock step held a sha, passing one of them. `release` ends the
attempt with one `land forget --repo --branch --pr <opened pr>` child. The land lock itself is the .NET `forge-claim` (dotnet/Claims, `ForgeLand`); landing runs it only as a child.

`criteria_close(body)` and `placement(repo_root, issue)` are the policy the engine's later
steps import: whether the issue's criteria let a pull request close it, and the branch, the
worktree path, the integration branch and the tracker slug of the issue.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from collections.abc import Iterator, Mapping
from pathlib import Path

from agent_tools.claims import issue_body
from agent_tools.delivery import (calibration_body, dotnet_format_lint, issue_branch, land_tally, lock_child,
                                  look_approval, mechanical_fix, stdin_args, touched_tests, unrelated_red)
from agent_tools.delivery.lock_child import Failure
from agent_tools.delivery.rereview_brief import abbreviates
from agent_tools.project_contract import resolve_project, size_findings
from agent_tools.system import forge_api
from agent_tools.verification import suite_record, verified_tree, verify_checks

GIT_TIMEOUT = 120
CUT_FIX_NOTES = "the session was cut by its wall bound after committing, so it returned no notes"
CHECK_POLL_SECONDS = 30
CHECK_BOUND_SECONDS = 3000
LOCK_BOUND: int | None = None  # `LANDING_BOUND_SECONDS` for `land acquire --wait --bound`; none leaves the child's own bound
NO_RUN_GRACE_SECONDS = 300
CHECK_FIELDS = "headRefOid,mergeable,statusCheckRollup"
GREEN_CONCLUSIONS = ("SUCCESS", "SKIPPED", "NEUTRAL")
PROTECTION_PATH = ".github/branch-protection.json"  # the committed protection `main` reads its required checks from
MAIN_COMMITS = 5  # `main`: the newest first-parent commits of the integration branch it reads
MAIN_POLL_SECONDS = 60  # `main-wait`: the time between two readings of a red `main`
RUN_PASSED = ("success", "neutral", "skipped")  # a completed check run's conclusions that are green
UNSETTLED_STATES = ("PENDING", "EXPECTED")
# GitHub's `YYYY-MM-DDTHH:MM:SSZ`, a year from 1970 on (the guard's `ROLLUP_STARTED_AT_PATTERN`).
TREE_ID = re.compile(r"^[0-9a-f]{40}$")
STARTED_AT = re.compile(r"^(19[7-9][0-9]|[2-9][0-9]{3})-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
STATUS_HELD = ("held_by", "stale")  # the `land status` verdicts of a lock that exists, with its `lock_sha`
# `mergeStateStatus` readings that let a branch behind `main` merge as it is, and the rule a `BEHIND` one names.
DISJOINT_STATES = ("CLEAN", "UNSTABLE", "HAS_HOOKS")
FORCED_RULE = land_tally.FORCED_RULE
# The ends of a land attempt that `release` passes on once the lock is free.
RELEASE_ENDS = ("done", "land", "claim-lost", "claim", "head-moved", "checks", "checks-pending", "checks-fix",
                "checks-fix-review", "sync", "sync-contention", "sync-review", "sync-fix", "land-contended",
                "merge", "unreleased-lock", "awaiting-look", "main-red")
# The poll's clock and sleep, module level so a test can move time.
monotonic = time.monotonic
sleep = time.sleep
PULL_FIELDS = "number,headRefOid,baseRefName,url"
MERGE_FIELDS = "state,headRefOid,mergeCommit"
CRITERIA_HEADING = re.compile(r"^##\s+acceptance criteria\s*$", re.IGNORECASE)
HEADING = re.compile(r"^##\s")
CRITERION = re.compile(r"^\s*[-*+]\s+\[[ xX]\]\s*(?:\[([a-z]+)\])?")
REMOVED_FROM_TITLE = re.compile("[\"'$`\\\\!\r\n]")
# The variables that select another repository than the one `-C` names (a copy of the engine's list).
REPOSITORY_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                  "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                  "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        emit({"verdict": "error", "error": "usage", "transient": False, "detail": message})
        raise SystemExit(2)


def emit(value: Mapping) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def criteria_close(body: str) -> bool:
    """True when the body has a criterion under `## Acceptance criteria` and each is `[code]` or `[note]`."""
    kinds: list[str | None] = []
    inside = False
    for line in body.splitlines():
        if CRITERIA_HEADING.match(line.strip()):
            inside = True
        elif HEADING.match(line):
            inside = False
        elif inside and (found := CRITERION.match(line)):
            kinds.append(found[1])
    return bool(kinds) and all(kind in ("code", "note") for kind in kinds)


GUARD_REFUSED = re.compile("[%\"'$`\\\\!\r\n\t]")
FINDINGS_BYTES = 6000
ENGINE_LEAD = "Delivered by the engine."
ACCEPTED_HEAD = "Accepted head: "
ACCEPTED_LINE = re.compile(r" Accepted head: [0-9a-f]{40}$")


def with_head(text: str, head: str) -> str:
    """`text` ending in `Accepted head: <head>`, any earlier such closing line replaced."""
    return f"{ACCEPTED_LINE.sub('', text)} {ACCEPTED_HEAD}{head}"


def guard_safe(text: str) -> str:
    """The text with every character the guard refuses in a quoted word, and `%`, as `%` and two hex digits."""
    return GUARD_REFUSED.sub(lambda match: f"%{ord(match.group()):02X}", text)


def safe_title(title: str) -> str:
    """The title with every character the guard refuses in a quoted word removed."""
    return re.sub(" +", " ", REMOVED_FROM_TITLE.sub("", title)).strip()


def _resolve(repo_root: str) -> dict:
    try:
        return resolve_project.resolve(repo_root)
    except resolve_project.ContractError as error:
        raise Failure("resolver_refused", {"code": error.code, "repair_id": error.repair_id,
                                           "violations": error.violations}) from None


def placement(repo_root: str, issue: int) -> dict:
    """{branch, worktree_path, integration_branch, slug} of the issue, as `issue-branch` derives them."""
    snapshot = _resolve(repo_root)
    try:
        derived = issue_branch.derive(repo_root, issue)
    except issue_branch.BranchRefusal as refusal:
        wrapped = refusal.detail if isinstance(refusal.detail, dict) else {}
        raise Failure(refusal.code, refusal.detail,
                      refusal.transient or wrapped.get("transient") is True) from None
    return {"branch": derived["branch"], "worktree_path": derived["worktree_path"],
            "integration_branch": snapshot["bindings"]["vcs"]["integration_branch"],
            "slug": snapshot["bindings"]["tracker"]["repo_slug"]}


@contextmanager
def _own_repository() -> Iterator[None]:
    """Run with `REPOSITORY_ENV` removed from the process environment, restored on exit."""
    held = {name: os.environ.pop(name) for name in REPOSITORY_ENV if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(held)


def _git(root: str, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in REPOSITORY_ENV}
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT, check=False, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Failure("git_failed", "timeout", transient=True) from None
    except OSError as error:
        raise Failure("git_failed", str(error)) from None
    if done.returncode != 0:
        raise Failure("git_failed", done.stderr.strip())
    return done.stdout


def _forge(argv: list[str]):
    try:
        return forge_api.gh_json(argv)
    except forge_api.ForgeError as error:
        raise Failure(error.code, error.detail, error.transient) from None


def findings_text(repo_root: str, worktree: str) -> str:
    """`Size findings: ...` for the pull request's body, `Size findings unavailable: ...` when unread, else ``."""
    try:
        with _own_repository():
            found = size_findings.worktree_size_findings(
                Path(worktree), _resolve(repo_root), GIT_TIMEOUT)
    except Exception as error:
        reason = error.detail if isinstance(error, Failure) else str(error)
        return guard_safe(f"Size findings unavailable: {' '.join((reason or type(error).__name__).split())}")
    if not found:
        return ""
    shown: list[str] = []
    for number, finding in enumerate(found):
        text = guard_safe(finding.text)
        if len(("Size findings: " + "; ".join([*shown, text])).encode("utf-8")) > FINDINGS_BYTES and shown:
            shown.append(f"and {len(found) - number} more; the conformance ci job log lists every one")
            break
        shown.append(text)
    return "Size findings: " + "; ".join(shown)


def _timings_of(text: str | None) -> dict[str, float] | None:
    try:
        timings = suite_record.load_timings(text) if text is not None else None
    except ValueError:
        return None
    return timings if isinstance(timings, dict) else None


def suite_text(repo_root: str, worktree: str) -> str:
    """`Suite time: ...` for the pull request's body (`suite_record.suite_line` of the declared timings record at the
    merge base with `origin/<integration>` and in the worktree), `` with no declaration, and
    `Suite time unavailable: <reason>` when git cannot be read."""
    try:
        with _own_repository():
            contract = _resolve(worktree)  # the delivery's own declaration, which may be the one that adds the record
        record = (contract["bindings"]["workflow"].get("tests") or {}).get("record")
        if record is None:
            return ""
        integration = contract["bindings"]["vcs"]["integration_branch"]
        base = _git(worktree, "merge-base", f"refs/remotes/origin/{integration}", "HEAD").strip()
        changed = _git(worktree, "diff", "--name-only", "-z", base, "HEAD").split("\0")
        try:
            at_base = _git(worktree, "show", f"{base}:{record['timings']}")
        except Failure:
            at_base = None
        try:
            at_head = (Path(worktree) / record["timings"]).read_text(encoding="utf-8")
        except OSError:
            at_head = None
        return guard_safe(suite_record.suite_line(
            _timings_of(at_base), _timings_of(at_head), changed, record.get("case_separator")))
    except Exception as error:
        reason = error.detail if isinstance(error, Failure) else str(error)
        return guard_safe(f"Suite time unavailable: {' '.join((str(reason) or type(error).__name__).split())}")


def fallback_text(holder: str | None) -> str:
    """The body sentence naming an independent review that ran on Claude; empty with no holder, no run or no fallback."""
    if not holder:
        return ""
    try:
        found = land_tally.review_fallback(holder)
    except land_tally.TallyError:
        return ""
    if found is None:
        return ""
    return ("Independent review: ran on Claude because Codex was unavailable: "
            + guard_safe(found["reason"]) + ".")


def prepare(args: argparse.Namespace) -> dict:
    place = placement(args.repo_root, args.issue)
    issue = _forge(["api", f"repos/{args.repo}/issues/{args.issue}"])
    if not isinstance(issue, dict) or not isinstance(issue.get("title"), str):
        raise Failure("payload_invalid", "the issue title is not a string")
    body = issue.get("body")
    text = body if isinstance(body, str) else ""
    closes = criteria_close(text)
    # a merge that closes the issue would settle it before close-out finds a missing posted result
    keyword = "Closes" if closes and not issue_body.posted_measures(
        issue_body.acceptance_criteria(text)) else "Refs"
    path = place["worktree_path"]
    head = _git(path, "rev-parse", "HEAD").strip()
    clean = not _git(path, "status", "--porcelain", "--untracked-files=no").strip()
    try:
        with _own_repository():
            recorded = verified_tree.read_record(verified_tree.record_path(Path(path)))
            tree = verified_tree.current_tree(Path(path))
    except verified_tree.VerifiedTreeError as error:
        raise Failure("verified_tree_failed", str(error)) from None
    merge = _refused_merge(args.holder, path)
    ready = clean and recorded is not None and recorded["tree"] == tree
    synced = (not ready and clean and recorded is not None and args.holder is not None
              and not _tally(land_tally.unreviewed, args.holder)
              and _tally(land_tally.synced_head, args.holder) == head)
    detail = (f"HEAD holds merge {merge}, which no landing review passed" if merge
              else "the worktree is clean and its tree is the verified one" if ready
              else "the worktree's head is the one the landing's own sync made, with no commit of its own" if synced
              else "the worktree is dirty" if not clean
              else "the worktree's tree is not the recorded verified tree")
    return {"verdict": "unreviewed" if merge else "ready" if ready else "synced" if synced else "unverified",
            **({"merge_commit": merge, "named": land_tally.refusal_named(merge)} if merge else {}),
            "branch": place["branch"],
            "worktree_path": path, "integration_branch": place["integration_branch"],
            "head": head, "title": safe_title(issue["title"]), "closes": closes,
            "body": with_head(" ".join(filter(None, (
                f"{keyword} #{args.issue}. Delivered by the engine.",
                fallback_text(getattr(args, "holder", None)),
                calibration_body.sentence(getattr(args, "holder", None), FINDINGS_BYTES, guard_safe),
                findings_text(args.repo_root, path),
                suite_text(args.repo_root, path)))), head),
            "detail": detail}


def pushed(args: argparse.Namespace) -> dict:
    ref = f"refs/heads/{args.branch}"
    lines = _git(args.repo_root, "ls-remote", "origin", ref).splitlines()
    remote = next((line.split()[0] for line in lines if line.split()[1:] == [ref]), None)
    if remote is None:
        return {"verdict": "absent"}
    if remote == args.head:
        return {"verdict": "pushed"}
    return {"verdict": "head-moved", "remote": remote}


def pull(args: argparse.Namespace) -> dict:
    listing = _forge(["pr", "list", "--repo", args.repo, "--head", args.branch, "--state", "open",
                      "--json", PULL_FIELDS])
    if not isinstance(listing, list) or not all(isinstance(entry, dict) for entry in listing):
        raise Failure("payload_invalid", "the pull request list is not an array of objects")
    into = [entry for entry in listing if entry.get("baseRefName") == args.integration_branch]
    if not into:
        opened = (_tally(land_tally.recorded, args.holder, land_tally.OPENED, None,
                         lambda result: _int_pr(result) is not None) if args.holder else None)
        if opened is not None:
            return {"verdict": "closed", "pr": opened["pr"]}
        return {"verdict": "absent"}
    if len(into) > 1:
        raise Failure("ambiguous_pull", [entry.get("number") for entry in into])
    only = into[0]
    if not isinstance(only.get("number"), int) or not isinstance(only.get("headRefOid"), str):
        raise Failure("payload_invalid", "the pull request has no number or head")
    return {"verdict": "open", "pr": only["number"], "head": only["headRefOid"],
            "url": only.get("url") or ""}


def _int_pr(result: dict | None) -> int | None:
    pr = result.get("pr") if isinstance(result, dict) else None
    return pr if isinstance(pr, int) and not isinstance(pr, bool) else None


def _head_of(result: dict | None) -> str | None:
    head = result.get("head") if isinstance(result, dict) else None
    return head if isinstance(head, str) and TREE_ID.match(head) else None


def _owed(holder: str) -> bool:
    """Whether an answer fix may have left a commit no review passed: one it committed (`land_tally.answer_unreviewed`)
    or one a run cut after the fixer started may hold (`land_tally.answer_fix_pending`, its check never ran)."""
    return _tally(land_tally.answer_unreviewed, holder) or _tally(land_tally.answer_fix_pending, holder)


def _pending_base(holder: str) -> str | None:
    """The `base` the latest answer placement of the delivery's ledger recorded while an answer fix's commit no review
    passed is pending (`_owed`), which is the head the review of that commit must cover; None when no answer commit
    is pending or no placement has a base."""
    if not _owed(holder):
        return None
    placed = _tally(land_tally.recorded, holder, land_tally.PLACED, None,
                    lambda result: _head_of({"head": result.get("base")}) is not None)  # base is a 40-hex id
    return placed["base"] if isinstance(placed, dict) else None


def looked(args: argparse.Namespace) -> dict:
    """The look's re-entry read (see the module docstring). The covered commit is the answer fix's reviewed commit,
    `--commit` or else the one a `moved` re-entry left held: a worktree whose `HEAD` is another is `moved`. Before the
    first publication an answer fix's commit no review passed (`land_tally.answer_unreviewed`, whose head is not the
    pending placement's `base`) is `moved` too, never `first`; a verify, check or merge fix pending then is not held,
    as no answer placement covers it."""
    place = placement(args.repo_root, args.issue)
    where = {key: place[key] for key in ("worktree_path", "branch", "integration_branch")}
    read = _tally(land_tally.recorded, args.holder, land_tally.LOOK_READS)
    published = _tally(land_tally.recorded, args.holder, land_tally.OPENED, None,
                       lambda result: _int_pr(result) is not None and _head_of(result) is not None)
    worktree = _git(place["worktree_path"], "rev-parse", "HEAD").strip()
    dirty = bool(_git(place["worktree_path"], "status", "--porcelain", "--untracked-files=no").strip())
    covered = args.commit or _tally(land_tally.moved_commit, args.holder)
    uncovered = "the worktree's head is not the commit the answer's review covered"
    if _int_pr(published) is None or _head_of(published) is None:
        detail = ("the worktree holds a commit no review passed"
                  if _owed(args.holder) and worktree != _pending_base(args.holder)
                  else uncovered if covered and worktree != covered else "")
        if detail:
            return {"verdict": "moved", "pr": None, "head": None, "remote": None, "worktree": worktree,
                    "dirty": dirty, "detail": detail}
        return {"verdict": "first", **where}
    pr, head = published["pr"], published["head"]
    view = _forge(["pr", "view", str(pr), "--repo", args.repo, "--json", "state,headRefOid"])
    if not isinstance(view, dict) or not isinstance(view.get("state"), str):
        raise Failure("payload_invalid", "the pull request has no state")
    if view["state"] != "OPEN":
        return {"verdict": "closed", "pr": pr, "state": view["state"]}
    remote = view.get("headRefOid") if isinstance(view.get("headRefOid"), str) else ""
    # a commit made after publishing is the delivery's own, to be verified and pushed, once its reviews passed;
    # one that no review passed (or that a review rejected) is never pushed by a continue
    unreviewed = worktree != head and (_tally(land_tally.unreviewed, args.holder) or _owed(args.holder))
    pushed_by_hand = remote == worktree and worktree != head and not unreviewed
    detail = ("the pull request's head is not the one the delivery published" if remote != head and not pushed_by_hand
              else "the worktree's head is not the one the delivery published" if unreviewed
              else uncovered if covered and worktree != covered
              else "the worktree has uncommitted edits" if dirty else "")
    if detail:
        return {"verdict": "moved", "pr": pr, "head": head, "remote": remote, "worktree": worktree,
                "dirty": dirty, "detail": detail}
    # the owner was asked about the published head only while the worktree and the pull request still sit at it: a
    # reviewed commit kept from the push (or pushed by hand) is a new head, taken by the first path to publish it
    asked = (read is not None and read.get("verdict") in ("approved", "needed") and read.get("pr") == pr
             and read.get("head") == head and worktree == head and remote == head)
    if asked:
        return {"verdict": "open", "pr": pr, "head": head, **where}
    return {"verdict": "first", **where}


def answer_place(args: argparse.Namespace) -> dict:
    """`{verdict: placed, worktree_path, branch, integration_branch, head, base, read, merge}`: where an owner answer's fix
    works. `head` is the worktree's `HEAD`, `base` the head the delivery published, else the `base` of the placement a
    pending review covers (`_pending_base`), else `head`, `read` whether a step read the standing answer and `merge` what
    `_refused_merge` names for `head` (issue 2823). A worktree with uncommitted tracked edits is `dirty_worktree`, a
    published head that is not under `HEAD` is `base_unreachable`, and a pending review with no published head and no
    recorded base is refused, as its base is unknown."""
    bound = (args.worktree_path, args.branch, args.integration_branch)
    if any(bound) and not all(bound):
        raise Failure("usage", "answer-place takes --worktree-path, --branch and --integration-branch together")
    place = (dict(zip(("worktree_path", "branch", "integration_branch"), bound)) if all(bound)
             else placement(args.repo_root, args.issue))
    path = place["worktree_path"]
    if _git(path, "branch", "--show-current").strip() != place["branch"]:
        raise Failure("wrong_branch", f"{path} is not checked out on the branch {place['branch']}")
    head = _git(path, "rev-parse", "HEAD").strip()
    # a build's answer session cut before it finished may have left edits: the session that applies the answer again
    # finishes them, so they are not the dirty worktree that refuses a placement
    cut_apply = _tally(land_tally.answer_apply_pending, args.holder)
    if _git(path, "status", "--porcelain", "--untracked-files=no").strip() and not cut_apply:
        raise Failure("dirty_worktree", "the worktree has uncommitted edits")
    published = _tally(land_tally.recorded, args.holder, land_tally.OPENED, None,
                       lambda result: _int_pr(result) is not None and _head_of(result) is not None)
    base = _head_of(published) or _pending_base(args.holder)
    if base is None:
        if _owed(args.holder):
            raise Failure("review_base_unknown",
                          "an answer fix's commit no review passed is pending and no placement recorded its base")
        base = head
    if base != head and _git_exit(path, "merge-base", "--is-ancestor", base, "HEAD")[0] != 0:
        raise Failure("base_unreachable", f"the published head {base} is not under the worktree's head")
    # an answer fix cut after its fixer started has not applied the answer: its read does not count
    read = (_tally(land_tally.answer_read, args.holder) and not cut_apply
            and not _tally(land_tally.answer_fix_pending, args.holder))
    return {"verdict": "placed", **{key: place[key] for key in ("worktree_path", "branch", "integration_branch")},
            "head": head, "base": base, "read": read, "merge": _refused_merge(args.holder, path, head)}


def merged(args: argparse.Namespace) -> dict:
    view = _forge(["pr", "view", str(args.pr), "--repo", args.repo, "--json", MERGE_FIELDS])
    if not isinstance(view, dict) or not isinstance(view.get("state"), str):
        raise Failure("payload_invalid", "the pull request has no state")
    head = view.get("headRefOid") if isinstance(view.get("headRefOid"), str) else ""
    if view["state"] != "MERGED":
        return {"verdict": "open", "head": head}
    commit = view.get("mergeCommit")
    oid = commit.get("oid") if isinstance(commit, dict) else None
    if not isinstance(oid, str):
        raise Failure("payload_invalid", "the merged pull request has no merge commit")
    return {"verdict": "merged", "merge_commit": oid, "head": head}


def _land_lock(action: str, args: argparse.Namespace, *, wait: bool, tries: int | None = None,
               bound: int | None = None) -> dict:
    """`lock_child.ask` on the delivery's repository, integration branch and head; a failure is a `Failure`."""
    return lock_child.ask(action, args.repo, args.integration_branch, args.head, wait=wait, tries=tries, bound=bound)


def lock(args: argparse.Namespace) -> dict:
    answer = _land_lock("acquire", args, wait=True, bound=LOCK_BOUND)
    return lock_child.reading(answer, {"acquired": "held", "already_held": "held", "moved": "held"})


def held(args: argparse.Namespace) -> dict:
    answer = _land_lock("acquire", args, wait=False, tries=1)
    reading = lock_child.reading(answer, {"acquired": "retaken", "already_held": "held", "moved": "held"})
    if reading["verdict"] != "held" or args.holder is None or not _tally(land_tally.looked, args.holder):
        return reading
    if args.issue is None or args.pr is None:
        raise Failure("usage", "held in a marked delivery needs --issue and --pr")
    try:
        look = look_approval.read_status(args.repo, args.issue, args.pr, args.head)
    except forge_api.ForgeError as error:
        return {"verdict": "look-refused", "look": error.code, "detail": error.detail}
    if look["verdict"] == "approved":
        return {**reading, "pr": args.pr, "head": args.head}
    if look["verdict"] == "needed":
        return {"verdict": "look", "pr": args.pr, "head": args.head, "lock": reading["lock"]}
    return {"verdict": "look-refused", "look": look["verdict"], "detail": f"the look reads {look['verdict']}"}


def _tally(read, *args):
    """`read(*args)` of `land_tally`, a `TallyError` made a `Failure`."""
    try:
        return read(*args)
    except land_tally.TallyError as error:
        raise Failure(error.code, error.detail) from None


def _refused_merge(holder: str | None, path: str, ref: str = "HEAD") -> str | None:
    """The first merge `land_tally.held_refusal` names that `ref` holds in the worktree; None without a holder, for a
    holder naming no run and when `ref` holds none. A merge the object store no longer has is held by nothing."""
    if holder is None:
        return None
    try:
        return land_tally.held_refusal(holder, lambda *git: _git_exit(path, *git), ref)
    except land_tally.TallyError as error:
        if error.code == "no_run":
            return None
        raise Failure(error.code, error.detail) from None


def _git_exit(root: str, *args: str) -> tuple[int, str]:
    """`git -C root args` as (exit status, stdout); a failure to run it is a `Failure`."""
    env = {k: v for k, v in os.environ.items() if k not in REPOSITORY_ENV}
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT, check=False, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Failure("git_failed", "timeout", transient=True) from None
    except OSError as error:
        raise Failure("git_failed", str(error)) from None
    return done.returncode, done.stdout if done.returncode in (0, 1) else done.stderr.strip()


def _is_ancestor(worktree: str, integration_branch: str) -> bool:
    """Whether `origin/<integration_branch>` is an ancestor of the worktree's `HEAD`, as it is now."""
    status, detail = _git_exit(worktree, "merge-base", "--is-ancestor", f"origin/{integration_branch}", "HEAD")
    if status not in (0, 1):
        raise Failure("git_failed", detail)
    return status == 0


def _is_behind(worktree: str, integration_branch: str) -> bool:
    """Whether `origin/<integration_branch>`, fetched now, is not an ancestor of the worktree's `HEAD`."""
    _git(worktree, "fetch", "origin")
    return not _is_ancestor(worktree, integration_branch)


def pending(args: argparse.Namespace) -> dict:
    attempt = _tally(land_tally.current, args.holder)
    trans = _tally(land_tally.transitions, attempt)
    look = _tally(land_tally._procedure, attempt) == land_tally.LOOK
    spent = land_tally.look_pending_spent(trans) if look else land_tally.pending_spent(trans)
    return {"verdict": "spent" if spent else "wait"}


def red(args: argparse.Namespace) -> dict:
    attempt = _tally(land_tally.current, args.holder)
    trans = _tally(land_tally.transitions, attempt)
    latest = _tally(land_tally.latest_result, attempt, land_tally.CHECK_STEPS)
    failing = latest.get("failing") if isinstance(latest, dict) else None
    failing = failing if isinstance(failing, list) else []
    behind = _is_behind(args.worktree_path, args.integration_branch)
    if land_tally.stale_eligible(trans):
        verdict = "stale"
    elif behind:
        verdict = "sync" if land_tally.held(trans) else "presync"
    elif _tally(land_tally.entered, _tally(land_tally.counting, args.holder), land_tally.CI_FIX) >= 1:
        verdict = "checks"
    else:
        verdict = "fix"
    return {"verdict": verdict, "failing": failing, "behind": behind}


def unrelated(args: argparse.Namespace) -> dict:
    try:
        with _own_repository():
            return unrelated_red.unrelated(args.holder, args.repo, args.pr, args.head, args.worktree_path,
                                           args.integration_branch)
    except unrelated_red.Unreadable as error:
        raise Failure(error.code, error.detail, error.transient) from None


def lock_budget(args: argparse.Namespace) -> dict:
    runs = _tally(land_tally.lock_answers, _tally(land_tally.current, args.holder))
    return {"verdict": "again" if land_tally.lock_budget(runs) else "spent",
            "waits": sum(len(run) for run in runs)}


def sync_fixes(args: argparse.Namespace) -> dict:
    spent = _tally(land_tally.entered, _tally(land_tally.counting, args.holder), land_tally.SYNC_FIX) >= 1
    return {"verdict": "spent" if spent else "fix"}


def _held_shas(holder: str) -> set[str]:
    """The shas the delivery's lock steps held; none when the holder has no run."""
    try:
        return land_tally.held_shas(holder)
    except land_tally.TallyError as error:
        if error.code == "no_run":
            return set()
        raise


def _free(repo: str, integration_branch: str, holder: str, *, keep_place: bool = False) -> dict:
    """Free the land lock when it is at a sha a lock step of any attempt of the delivery held. With `keep_place` the
    release keeps the delivery's first place in the lock's queue (`land_tally.first_since`), when it has one."""
    try:
        shas = _held_shas(holder)
        if not shas:
            return {"verdict": "released"}  # a lock no step held is none of this delivery's: no forge read
        reading = lock_child.ask("status", repo, integration_branch, min(shas))
        if reading["verdict"] == "error":
            raise lock_child.failure(reading)
        if reading["verdict"] == "free":
            return {"verdict": "released"}
        sha = reading.get("lock_sha")
        if reading["verdict"] not in STATUS_HELD or not isinstance(sha, str):
            raise Failure("payload_invalid", f"the land status answered {reading['verdict']} with no lock sha")
        if sha not in shas:
            return {"verdict": "released"}
        since = _tally(land_tally.first_since, holder) if keep_place else None
        if since is None:
            answer = lock_child.ask("release", repo, integration_branch, sha, tries=1)
        else:
            answer = lock_child.ask("release", repo, integration_branch, sha, since=since)
        if answer["verdict"] == "error":
            raise lock_child.failure(answer)
    except (Failure, land_tally.TallyError) as failure:
        return {"verdict": "unreleased", "detail": f"{failure.code}: {failure.detail}"}
    if answer["verdict"] in ("released", "not_held"):
        return {"verdict": "released", "lock": answer}
    return {"verdict": "unreleased", "detail": f"the land lock answered {answer['verdict']}"}


def free(args: argparse.Namespace) -> dict:
    return _free(args.repo, args.integration_branch, args.holder, keep_place=args.keep_place)


def _forget_place(repo: str, integration_branch: str, holder: str) -> None:
    """Delete the return registration (and its free time) of the delivery's pull request: the attempt is over.

    One `land forget` child; its answer is ignored, as a forge failure was: the registration lapses by itself
    after `LEASE_LAPSE`."""
    try:
        opened = land_tally.recorded(holder, land_tally.OPENED)
        pr = opened.get("pr") if isinstance(opened, dict) else None
        if not isinstance(pr, int) or isinstance(pr, bool):
            return
        lock_child.forget(repo, integration_branch, pr)
    except land_tally.TallyError:
        pass  # it lapses by itself after LEASE_LAPSE


def release(args: argparse.Namespace) -> dict:
    try:
        items = json.loads(args.items)
        first = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
        place = placement(args.repo_root, args.issue)
        branch = place["integration_branch"]
    except Failure as failure:
        return {"verdict": "unreleased", "detail": f"{failure.code}: {failure.detail}"}
    except ValueError as error:
        return {"verdict": "unreleased", "detail": f"the items are not JSON: {error}"}
    freed = _free(args.repo, branch, args.holder)
    _forget_place(args.repo, branch, args.holder)
    if freed["verdict"] != "released":
        return freed
    end = first.get("end")
    verdict = end if end in RELEASE_ENDS else "land"
    if verdict == "sync-review":  # the parent's stop names the refused merge the attempt's `prepare` named (issue 2389)
        try:
            merge = _refused_merge(args.holder, place["worktree_path"])
        except Failure:
            merge = None
        if merge:
            return {"verdict": verdict, "merge_commit": merge, "named": land_tally.refusal_named(merge)}
    return {"verdict": verdict}


def _entry_name(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    name = entry.get("name") if entry.get("__typename") == "CheckRun" else entry.get("context")
    return name if isinstance(name, str) else None


def _entry_state(entry: dict) -> str:
    """`green`, `red` (settled and not green) or `pending` (still running or unknown)."""
    if entry.get("__typename") == "CheckRun":
        if entry.get("status") != "COMPLETED":
            return "pending"
        return "green" if entry.get("conclusion") in GREEN_CONCLUSIONS else "red"
    state = entry.get("state")
    if state == "SUCCESS":
        return "green"
    return "pending" if state in UNSETTLED_STATES or not isinstance(state, str) else "red"


def _started(entry: dict) -> str | None:
    """The entry's `startedAt` when it is a readable UTC instant from 1970 on, else None."""
    started = entry.get("startedAt")
    if isinstance(started, str) and STARTED_AT.match(started):
        try:
            datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
        return started
    return None


def _latest_runs(entries: list[dict]) -> list[dict]:
    """The entries of one check that no later run supersedes: the guard's rule (its `latest_runs`).

    An entry drops only when another of its group (same type and string `workflowName`) has a
    strictly later readable `startedAt` and its own is readable; a tie and an unstamped entry stay."""
    def group(entry: dict) -> tuple:
        workflow = entry.get("workflowName")
        return entry.get("__typename"), workflow if isinstance(workflow, str) else None

    latest: dict[tuple, str] = {}
    for entry in entries:
        stamp = _started(entry)
        if stamp is not None and (group(entry) not in latest or stamp > latest[group(entry)]):
            latest[group(entry)] = stamp
    return [entry for entry in entries
            if _started(entry) is None or _started(entry) == latest[group(entry)]]


def _rollup_reading(rollup: object, declared: list[str]) -> tuple[str, list[str]]:
    """(`green`, `red` or `pending`, the names of the failing checks) of one rollup read.

    Each check is judged by its latest runs only, as the guard's floor judges it."""
    if not isinstance(rollup, list) or not all(_entry_name(entry) for entry in rollup):
        raise Failure("payload_invalid", "the check rollup is not a list of named checks")
    entries: dict[str, list[dict]] = {}
    for entry in rollup:
        entries.setdefault(_entry_name(entry), []).append(entry)
    groups = {name: [_entry_state(entry) for entry in _latest_runs(runs)] for name, runs in entries.items()}
    if declared:
        groups = {name: groups.get(name, ["pending"]) for name in declared}
    failing = sorted(name for name, states in groups.items() if "red" in states)
    if failing:
        return "red", failing
    settled = bool(groups) and all(state == "green" for states in groups.values() for state in states)
    return ("green" if settled else "pending"), []


def _conflicting(view: dict) -> bool:
    """Whether the forge reports the pull request in `view` (read with `mergeable`) as conflicting with its base."""
    return view.get("mergeable") == "CONFLICTING"


def _unrun(view: dict, waited: float) -> bool:
    """Whether the head has no check run (an empty rollup) after the grace while the forge still reports `UNKNOWN`."""
    return (view.get("statusCheckRollup") == [] and view.get("mergeable") == "UNKNOWN"
            and waited >= NO_RUN_GRACE_SECONDS)


def _conflict(view: dict, waited: float) -> bool:
    """Whether `view`, read `waited` seconds into a poll, is a pull request that conflicts with its base."""
    return _conflicting(view) or _unrun(view, waited)


def _check_view(args: argparse.Namespace) -> dict:
    """The pull request read with `CHECK_FIELDS`, one that names a head."""
    view = _forge(["pr", "view", str(args.pr), "--repo", args.repo, "--json", CHECK_FIELDS])
    if not isinstance(view, dict) or not isinstance(view.get("headRefOid"), str):
        raise Failure("payload_invalid", "the pull request has no head")
    return view


def mergeable(args: argparse.Namespace) -> dict:
    """One read of whether the pull request conflicts, for a look that never runs `checks`: `moved`, `conflicted` (by
    `_conflict`) or `clear`, re-reading an `UNKNOWN` mergeability every `CHECK_POLL_SECONDS` for at most
    `NO_RUN_GRACE_SECONDS` (never past `CHECK_BOUND_SECONDS`, so a zero bound reads once)."""
    started = monotonic()
    while True:
        view = _check_view(args)
        if view["headRefOid"] != args.head:
            return {"verdict": "moved", "remote": view["headRefOid"]}
        waited = monotonic() - started
        if _conflict(view, waited):
            return {"verdict": "conflicted"}
        spent = min(NO_RUN_GRACE_SECONDS, CHECK_BOUND_SECONDS)
        if view.get("mergeable") != "UNKNOWN" or waited >= spent:
            return {"verdict": "clear"}
        sleep(min(CHECK_POLL_SECONDS, spent - waited))


def checks(args: argparse.Namespace) -> dict:
    declared = _resolve(args.repo_root)["bindings"]["vcs"]["merge"].get("required_checks") or []
    started = monotonic()
    while True:
        view = _check_view(args)
        if view["headRefOid"] != args.head:
            return {"verdict": "moved", "remote": view["headRefOid"]}
        if _conflict(view, monotonic() - started):
            return {"verdict": "conflicted"}
        verdict, failing = _rollup_reading(view.get("statusCheckRollup"), declared)
        if verdict == "red":
            return {"verdict": "red", "failing": failing}
        if verdict == "green":
            return {"verdict": "green", "head": args.head}
        waited = monotonic() - started
        if waited >= CHECK_BOUND_SECONDS:
            return {"verdict": "pending"}
        sleep(min(CHECK_POLL_SECONDS, CHECK_BOUND_SECONDS - waited))  # never past the bound, so no grace is read past it


def _run_pages(repo: str, sha: str) -> list[dict]:
    """The check runs of the commit `sha`, every page, each a dict with a name."""
    try:
        pages = forge_api.api_pages(f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
    except forge_api.ForgeError as error:
        raise Failure(error.code, error.detail, error.transient) from None
    found: list[dict] = []
    for page in pages:
        listed = page.get("check_runs") if isinstance(page, dict) else None
        if not isinstance(listed, list) or not all(isinstance(run, dict) and isinstance(run.get("name"), str)
                                                    for run in listed):
            raise Failure("payload_invalid", f"the check runs of {sha} are not a list of named runs")
        found.extend(listed)
    return found


def _newest_completed(runs: list[dict], name: str, app_id: int | None = None) -> dict | None:
    """The completed run of `name` with the latest `completed_at` (the later in the listing on a tie); with an `app_id`,
    only a run made by that GitHub App counts, as the branch protection's `app_id` binds a required context to its app."""
    done = [run for run in runs if run["name"] == name and run.get("status") == "completed"
            and (app_id is None or (run.get("app") or {}).get("id") == app_id)]
    stamps = [run.get("completed_at") if isinstance(run.get("completed_at"), str) else "" for run in done]
    best = None
    for run, stamp in zip(done, stamps):
        if best is None or stamp >= best[0]:
            best = (stamp, run)
    return best[1] if best else None


def _required_checks(repo_root: str, ref: str) -> list[tuple[str, int | None]]:
    """(name, app id) of each check `main` is judged by: the names the contract declares as required, else the contexts
    of the branch protection committed at `ref`; the app id is that protection's `app_id` for the name, or None (any app)
    when it names none or the file is absent. A schema-2 contract that declares none still judges what main requires."""
    declared = _resolve(repo_root)["bindings"]["vcs"]["merge"].get("required_checks") or []
    status, text = _git_exit(repo_root, "show", f"{ref}:{PROTECTION_PATH}")
    apps: dict[str, int | None] = {}
    if status == 0:
        try:
            section = json.loads(text).get("required_status_checks")
            entries = section.get("checks") if isinstance(section, dict) else []
            for entry in entries or []:
                app = entry.get("app_id")
                apps[entry["context"]] = app if isinstance(app, int) and not isinstance(app, bool) and app > 0 else None
        except (ValueError, AttributeError, KeyError, TypeError):
            raise Failure("payload_invalid", f"{PROTECTION_PATH} at {ref} is not a branch protection") from None
    return [(name, apps.get(name)) for name in (declared or list(apps))]


def _main_reading(args: argparse.Namespace) -> dict:
    _git(args.repo_root, "fetch", "origin")
    declared = _required_checks(args.repo_root, f"origin/{args.integration_branch}")
    if not declared:
        return {"verdict": "green"}
    commits = _git(args.repo_root, "rev-list", "--first-parent", "-n", str(MAIN_COMMITS),
                   f"origin/{args.integration_branch}").split()
    judged: dict[str, tuple[str, dict]] = {}
    for commit in commits:
        runs = _run_pages(args.repo, commit)
        for name, app in declared:
            found = _newest_completed(runs, name, app) if name not in judged else None
            if found is not None:
                judged[name] = (commit, found)
        if len(judged) == len(declared):
            break
    red = [(commits.index(commit), name, commit) for name, (commit, run) in judged.items()
           if run.get("conclusion") not in RUN_PASSED]
    if not red:
        return {"verdict": "green"}
    failing, commit = sorted(name for _, name, _ in red), min(red)[2]
    verdict = "red"
    status, detail = _git_exit(args.repo_root, "merge-base", "--is-ancestor", commit, args.head)
    if status not in (0, 1):
        raise Failure("git_failed", detail)
    if status == 0:
        runs = _run_pages(args.repo, args.head)
        own = [_newest_completed(runs, name, app) for name, app in declared]
        if all(run is not None and run.get("conclusion") in RUN_PASSED for run in own):
            verdict = "fixing"
    return {"verdict": verdict, "failing": failing, "commit": commit}


def push_run(repo_root: str, repo: str, sha: str, branch: str) -> tuple[str, list[str]]:
    """(`green`, `red` or `pending`, the failing check names) of the push run of the commit `sha` on `branch` (issue 1999).

    Each check `main` is judged by (`_required_checks`) is judged by its newest completed run on `sha` alone, as `main`
    judges it over `main`'s commits: `red` as soon as one concluded other than `RUN_PASSED`, `pending` while another has no
    completed run, else `green`; a project requiring no check judges nothing and is `green`."""
    declared = _required_checks(repo_root, f"origin/{branch}")
    runs = _run_pages(repo, sha)
    judged = {name: _newest_completed(runs, name, app) for name, app in declared}
    failing = sorted(name for name, run in judged.items() if run is not None and run.get("conclusion") not in RUN_PASSED)
    if failing:
        return "red", failing
    return ("pending" if any(run is None for run in judged.values()) else "green"), []


def main_red(args: argparse.Namespace) -> dict:
    return _main_reading(args)


def main_wait(args: argparse.Namespace) -> dict:
    attempt = _tally(land_tally.current, args.holder)
    again = _tally(land_tally.main_budget, attempt)
    if again:
        sleep(min(MAIN_POLL_SECONDS, CHECK_BOUND_SECONDS))
    return {"verdict": "again" if again else "spent", "waits": _tally(land_tally.main_waits, attempt)}


def move_budget(args: argparse.Namespace) -> dict:
    moves = _tally(land_tally.main_moves, _tally(land_tally.current, args.holder))
    if moves < land_tally.MAIN_MOVES:
        return {"verdict": "again", "moves": moves}
    return {"verdict": "spent", "moves": moves,
            "report": f"The integration branch moved {moves} times during this landing, each after the branch had merged it, "
                      f"so the landing stopped syncing."}


def required(args: argparse.Namespace) -> dict:
    """`_required_reading`, repeated every `CHECK_POLL_SECONDS` while pending, for at most `CHECK_BOUND_SECONDS`."""
    started = monotonic()
    while True:
        reading = _required_reading(args)
        if reading["verdict"] != "pending" or monotonic() - started >= CHECK_BOUND_SECONDS:
            return reading
        sleep(CHECK_POLL_SECONDS)


def _required_reading(args: argparse.Namespace) -> dict:
    try:
        pull_request = forge_api.api_get(f"repos/{args.repo}/pulls/{args.pr}")
        state = pull_request.get("state") if isinstance(pull_request, dict) else None
        if not isinstance(state, str):
            raise Failure("payload_invalid", "the pull request has no state")
        if state != "open":
            return {"verdict": "closed", "state": state}
        head_ref = pull_request.get("head") if isinstance(pull_request, dict) else None
        remote = head_ref.get("sha") if isinstance(head_ref, dict) else None
        if not isinstance(remote, str) or not remote:
            raise Failure("payload_invalid", "the pull request has no head sha")
        if remote != args.head:
            return {"verdict": "moved", "remote": remote}
        state, detail = verify_checks.pr_green_state(args.repo, args.pr)
    except forge_api.ForgeError as error:
        raise Failure(error.code, error.detail, error.transient) from None
    if detail["head"] != args.head:
        # `pr_green_state` reads the pull request afresh: judge no head but the one asked about.
        return {"verdict": "moved", "remote": detail["head"]}
    if state == "failed":
        return {"verdict": "red", "failing": sorted(detail.get("failing") or [])}
    if state == "pending":
        return {"verdict": "pending",
                "pending": sorted({*(detail.get("pending") or []), *(detail.get("missing") or [])})}
    return {"verdict": "green"}


def head(args: argparse.Namespace) -> dict:
    sha =_git(args.worktree_path, "rev-parse", "HEAD").strip()
    dirty = bool(_git(args.worktree_path, "status", "--porcelain", "--untracked-files=no").strip())
    merge = _refused_merge(args.holder, args.worktree_path, sha)  # the sha this answer hands on, not a later HEAD
    if merge:
        return {"verdict": "unreviewed", "head": sha, "merge_commit": merge, "named": land_tally.refusal_named(merge)}
    return {"verdict": "dirty" if dirty else "clean", "head": sha}


def probe(args: argparse.Namespace) -> dict:
    _git(args.worktree_path, "fetch", "origin")
    return _probe_reading(args.worktree_path, args.integration_branch)


def _probe_reading(worktree: str, integration_branch: str) -> dict:
    """`probe`'s verdict and `files` of the worktree against the `origin/<i>` already fetched."""
    status, out = _git_exit(worktree, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                            "HEAD", f"origin/{integration_branch}")
    if status == 0:
        return {"verdict": "clean" if _is_ancestor(worktree, integration_branch) else "behind", "files": []}
    lines = out.splitlines() if status == 1 else []
    if lines and TREE_ID.match(lines[0]):
        return {"verdict": "conflicted", "files": [line for line in lines[1:] if line]}
    raise Failure("probe_failed", f"merge-tree answered exit {status}: {out}")


def _compare(worktree: str, integration_branch: str, rules: Mapping) -> dict:
    """`touched_tests.compare` of the worktree against `origin/<i>`; a failure to read a side is a `Failure`."""
    try:
        with _own_repository():
            return touched_tests.compare(Path(worktree), f"origin/{integration_branch}", rules)
    except (touched_tests.GitError, OSError, KeyError, TypeError, ValueError,
            dotnet_format_lint.Refusal) as error:
        raise Failure("compare_failed", str(getattr(error, "reason", error))) from None


def fresh(args: argparse.Namespace) -> dict:
    """`red` (`failing`, `commit`) when `main` is red and `--head` is not its fix, read under the lock the landing has just
    taken (`--repo-root` and `--head` given): main may have gone red while the landing waited for it. Else `probe`, then,
    for a branch that is behind, what `main` moved against what the change touched."""
    if args.repo_root and args.head:
        reading = _main_reading(argparse.Namespace(repo_root=args.repo_root, repo=args.repo,
                                                   integration_branch=args.integration_branch, head=args.head))
        if reading["verdict"] == "red":
            return reading
    reading = probe(args)
    if reading["verdict"] != "behind":
        return reading
    rules = _tally(land_tally.selection_rules, args.holder)
    if rules:
        compared = _compare(args.worktree_path, args.integration_branch, rules)
        shown = {"files": [], "overlap": compared["overlap"], "moved": compared["moved"]["changed"]}
        if compared["overlap"] or compared["full"]:
            return {"verdict": "behind", **shown}
    else:
        shown = {"files": [], "overlap": [], "moved": []}
    state = merge_state(args)["state"]
    if not rules:
        return {"verdict": "forced", "rule": FORCED_RULE, **shown} if state == "BEHIND" else {"verdict": "behind", **shown}
    if state == "BEHIND":
        return {"verdict": "forced", "rule": FORCED_RULE, **shown}
    return {"verdict": "disjoint" if state in DISJOINT_STATES else "behind", **shown}


def forced_wait(args: argparse.Namespace) -> dict:
    waits = _tally(land_tally.forced_waits, args.holder)
    minutes = _tally(land_tally.minutes_waited, args.holder)
    spent = (f"This landing waited {minutes['gate_minutes']} minutes for checks and {minutes['lock_minutes']} minutes "
             f"for the land lock.")  # the engine's summary reads only `report` (issue 1999 AC5)
    if not waits:
        return {"verdict": "none", "waits": [], **minutes, "report": spent}
    total = round(sum(wait["minutes"] for wait in waits), 1)
    rules = ", ".join(sorted({wait["rule"] for wait in waits}))
    return {"verdict": "forced", "waits": waits, **minutes,
            "report": f"Branch protection's up-to-date rule ({rules}) made this landing wait {total} minutes for "
                      f"a second green check after main moved; a merge queue "
                      f"would replace that wait, a decision for the project lead and owner. {spent}"}


def merge_of(args: argparse.Namespace) -> dict:
    path = args.worktree_path
    _git(path, "fetch", "origin")  # main may have moved since the resolver's own fetch
    sha = _git(path, "rev-parse", "HEAD").strip()
    merge = _git(path, "rev-list", "--first-parent", "--min-parents=2", "--max-count=1", "HEAD").strip()
    if not merge:
        return {"verdict": "none", "merge_commit": "", "head": sha}
    if not _is_ancestor(path, args.integration_branch):
        made = _git(path, "rev-list", "--first-parent", "--min-parents=2", "--max-count=1",
                    f"{args.since}..HEAD" if args.since else "HEAD").strip()  # a merge the landing itself made
        if made:
            status, detail = _git_exit(path, "merge-base", "--is-ancestor", f"{made}^2",
                                       f"origin/{args.integration_branch}")
            if status not in (0, 1):
                raise Failure("git_failed", detail)
            if status == 0:
                return {"verdict": "moved", "merge_commit": made, "head": sha}
        return {"verdict": "none", "merge_commit": "", "head": sha}
    if args.since:
        commits = _git(path, "rev-list", "--first-parent", f"{args.since}..HEAD").split()
        merges = _git(path, "rev-list", "--first-parent", "--min-parents=2", "--reverse", f"{args.since}..HEAD").split()
        if merges:
            clean = len(merges) == len(commits) and all(_reproduces(path, one) for one in merges)
            return {"verdict": "clean" if clean else "review", "merge_commit": merges[0], "head": sha}
    clean = sha == merge and _reproduces(path, merge)
    return {"verdict": "clean" if clean else "review", "merge_commit": merge, "head": sha}


def _reproduces(path: str, merge: str) -> bool:
    """Whether a fresh merge of `merge`'s parents has `merge`'s tree: no conflict was resolved and nothing was added."""
    status, out = _git_exit(path, "merge-tree", "--write-tree", f"{merge}^1", f"{merge}^2")
    tree = _git(path, "rev-parse", f"{merge}^{{tree}}").strip()
    return status == 0 and out.splitlines()[:1] == [tree]


def _one_commit(worktree: str, commit: str, head: str) -> bool:
    """Whether `commit` is the worktree's `HEAD` and has `head` as its one parent: the fix is one commit on `head`."""
    try:
        tip = _git(worktree, "rev-parse", "HEAD").strip()
        parents = _git(worktree, "rev-list", "--parents", "--max-count=1", commit).split()
    except Failure:
        return False
    return tip == commit and parents == [commit, head]


def _tip_is(worktree: str, head: str) -> bool:
    """Whether the worktree's `HEAD` is `head`; a worktree git cannot read is not."""
    try:
        return _git(worktree, "rev-parse", "HEAD").strip() == head
    except Failure:
        return False


def _read_commit(worktree: str | None, commit: str) -> str:
    """The commit a fix reply names: the worktree's `HEAD` the engine reads when `commit` is that tip's short sha filled
    out with zeros (issue 2470), else `commit` as typed. No other value is padded, truncated or replaced."""
    if not worktree or not commit:
        return commit
    try:
        tip = _git(worktree, "rev-parse", "HEAD").strip()
    except Failure:
        return commit
    return tip if abbreviates(commit, tip) else commit


def _syncs_main(worktree: str, commit: str, head: str, integration_branch: str) -> bool:
    """Whether `commit` is the worktree's `HEAD` and a merge of `origin/<integration_branch>`, as it is now, onto
    `head`, with the tree a fresh merge of its parents has: a clean sync that carries no change of its own."""
    try:
        tip = _git(worktree, "rev-parse", "HEAD").strip()
        parents = _git(worktree, "rev-list", "--parents", "--max-count=1", commit).split()
        if tip != commit or len(parents) != 3 or parents[1] != head:
            return False
        status, _ = _git_exit(worktree, "merge-base", "--is-ancestor", parents[2], f"origin/{integration_branch}")
        return status == 0 and _reproduces(worktree, commit)
    except Failure:
        return False


def _fix_verdict(status: str, start_head: str, commit: str, tests: object, notes: str, head: str,
                 worktree: str | None, integration_branch: str | None = None) -> str:
    """The verdict for a fix reply's members against `head`, by the rules `fixed` documents; `commit` is the one
    `_read_commit` returned."""
    if (integration_branch and worktree and status == "done" and start_head == head and commit and commit != head
            and _syncs_main(worktree, commit, head, integration_branch)):
        return "committed"
    tested = isinstance(tests, list) and any(isinstance(test, str) and test.strip() for test in tests)
    if commit and commit != head and not tested:
        return "untested"
    if status != "done" or start_head != head or not commit:
        return "not-done"
    if worktree and commit != head and not _one_commit(worktree, commit, head):
        return "not-done"
    if worktree and commit == head and not _tip_is(worktree, head):
        return "not-done"  # an unchanged reply while the worktree's tip moved: a commit the reply does not report
    if commit == head:
        return "unchanged" if notes.strip() else "silent"
    return "committed"


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _cut_fix(worktree: str, head: str) -> dict:
    """The verdict and members of a `ci-fix` or `answer-fix` session that stored no reply: `committed` when the worktree's HEAD is
    exactly one commit on `head` and the tree is clean, else `not-done`."""
    try:
        tip = _git(worktree, "rev-parse", "HEAD").strip()
        clean = not _git(worktree, "status", "--porcelain", "--untracked-files=all").strip()
    except Failure:
        tip, clean = "", False
    committed = clean and tip != head and _one_commit(worktree, tip, head)
    return {"verdict": "committed" if committed else "not-done", "start_head": head,
            "commit": tip if committed else "", "notes": CUT_FIX_NOTES}


def _mechanical(answer: dict, attempt: Path, fix: str | None) -> dict:
    """`answer` with `mechanical` for `committed` when the fix is a check fix (`ci-fix`) or a merge fix (`merge-fix`)
    and the run recorded the `mechanical-fix` trial switch on: the lint stands in for the review. An answer fix never is."""
    if (answer["verdict"] == "committed" and fix in (land_tally.CI_FIX, land_tally.SYNC_FIX)
            and mechanical_fix.switched_on(attempt)):
        return {**answer, "verdict": "mechanical"}
    return answer


def _holder_fixed(args: argparse.Namespace) -> dict:
    """`fixed --holder`: the latest `ci-fix` or `answer-fix` reply of the run's ledger, or its absence when the session
    was cut."""
    if not args.worktree_path or not args.head:
        raise Failure("usage", "--holder needs --worktree-path and --head")
    attempt = _tally(land_tally.current, args.holder)
    reply = _tally(land_tally.latest_result, attempt, land_tally.FIX_REPLIES)
    if not reply or "bound" in reply:
        return _mechanical(_cut_fix(args.worktree_path, args.head), attempt,
                           land_tally.latest_step(attempt, land_tally.FIX_REPLIES))
    start_head, commit, notes = (_text(reply.get(name)) for name in ("start_head", "commit", "notes"))
    commit = _read_commit(args.worktree_path, commit)
    verdict = _fix_verdict(_text(reply.get("status")), start_head, commit, reply.get("tests"), notes, args.head,
                           args.worktree_path, args.integration_branch)
    if (verdict == "unchanged" and args.base and args.base != args.head
            and _tally(land_tally.answer_owed, args.holder)):
        verdict = "committed"  # the answer changed nothing, and a commit in base..head awaits the answer review
    return _mechanical({"verdict": verdict, "start_head": start_head, "commit": commit, "notes": notes}, attempt,
                       land_tally.latest_step(attempt, land_tally.FIX_REPLIES))


def fixed(args: argparse.Namespace) -> dict:
    if args.holder and args.status is None:
        return _holder_fixed(args)
    missing = [name for name in ("status", "start_head", "commit", "tests", "notes", "head")
               if getattr(args, name) is None]
    if missing:
        raise Failure("usage", f"fixed needs --holder or the flags {', '.join(missing)}")
    try:
        tests = json.loads(args.tests)
    except ValueError:
        tests = None
    attempt = _tally(land_tally.current, args.holder) if args.holder else None
    # a merge fix's step: the flags carry its reply; with the trial switch on its commit is read in the worktree, as no review reads it
    where = args.worktree_path if attempt is None or mechanical_fix.switched_on(attempt) else None
    commit = _read_commit(where, args.commit)
    answer = {"verdict": _fix_verdict(args.status, args.start_head, commit, tests, args.notes, args.head, where,
                                      args.integration_branch)}
    return answer if attempt is None else _mechanical(answer, attempt, land_tally.SYNC_FIX)


def merge_state(args: argparse.Namespace) -> dict:
    view = _forge(["pr", "view", str(args.pr), "--repo", args.repo, "--json", "mergeStateStatus"])
    state = view.get("mergeStateStatus") if isinstance(view, dict) else None
    if not isinstance(state, str):
        raise Failure("payload_invalid", "the pull request has no merge state")
    return {"verdict": {"BEHIND": "behind", "BLOCKED": "blocked"}.get(state, "other"), "state": state}


def body(args: argparse.Namespace) -> dict:
    text = with_head(args.body, args.head) if args.head else args.body
    lead = text.split(ENGINE_LEAD, 1)[0] + ENGINE_LEAD if ENGINE_LEAD in text else None
    view = _forge(["api", f"repos/{args.repo}/pulls/{args.pr}"])
    current = view.get("body") if isinstance(view, dict) else None
    if not isinstance(current, str):
        raise Failure("payload_invalid", "the pull request has no body")
    if lead is None or not current.startswith(lead) or current == text:
        return {"verdict": "unchanged"}
    _forge(["api", "-X", "PATCH", f"repos/{args.repo}/pulls/{args.pr}", "-f", f"body={text}"])
    return {"verdict": "refreshed"}


def ready(args: argparse.Namespace) -> dict:
    view = _forge(["pr", "view", str(args.pr), "--repo", args.repo, "--json", "state,isDraft"])
    draft = view.get("isDraft") if isinstance(view, dict) else None
    if not isinstance(draft, bool) or not isinstance(view.get("state"), str):
        raise Failure("payload_invalid", "the pull request has no state or draft flag")
    if view["state"] != "OPEN":
        raise Failure("not_open", view["state"])
    if not draft:
        return {"verdict": "already"}
    try:
        forge_api.run_gh(["pr", "ready", str(args.pr), "--repo", args.repo])
    except forge_api.ForgeError as error:
        raise Failure(error.code, error.detail, error.transient) from None
    return {"verdict": "ready"}


def pr_head(args: argparse.Namespace) -> dict:
    view = _forge(["pr", "view", str(args.pr), "--repo", args.repo, "--json", "headRefOid"])
    remote = view.get("headRefOid") if isinstance(view, dict) else None
    if not isinstance(remote, str):
        raise Failure("payload_invalid", "the pull request has no head")
    return {"verdict": "pushed" if remote == args.head else "head-moved", "remote": remote}


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="landing", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    def number(text: str) -> int:
        if not text.isdigit() or int(text) < 1:
            raise argparse.ArgumentTypeError(f"not a positive integer: {text!r}")
        return int(text)

    sub = commands.add_parser("prepare")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--holder", default=None)
    sub = commands.add_parser("pushed")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--branch", required=True)
    sub.add_argument("--head", required=True)
    sub = commands.add_parser("pull")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--branch", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub.add_argument("--holder")
    sub = commands.add_parser("looked")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--holder", required=True)
    sub.add_argument("--commit")
    sub = commands.add_parser("answer-place")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--holder", required=True)
    sub.add_argument("--worktree-path")
    sub.add_argument("--branch")
    sub.add_argument("--integration-branch")
    sub = commands.add_parser("merged")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--head", required=True)
    for name in ("lock", "held"):
        sub = commands.add_parser(name)
        sub.add_argument("--repo", required=True)
        sub.add_argument("--integration-branch", required=True)
        sub.add_argument("--head", required=True)
        if name == "held":
            sub.add_argument("--holder")
            sub.add_argument("--issue", type=number)
            sub.add_argument("--pr", type=number)
    for name in ("pending", "lock-budget", "sync-fixes"):
        sub = commands.add_parser(name)
        sub.add_argument("--holder", required=True)
    sub = commands.add_parser("red")
    sub.add_argument("--holder", required=True)
    sub.add_argument("--worktree-path", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub = commands.add_parser("unrelated")
    sub.add_argument("--holder", required=True)
    sub.add_argument("--worktree-path", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--head", required=True)
    sub = commands.add_parser("main")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub.add_argument("--head", required=True)
    for name in ("main-wait", "move-budget"):
        sub = commands.add_parser(name)
        sub.add_argument("--holder", required=True)
    for name in ("free", "unlock"):
        sub = commands.add_parser(name)
        sub.add_argument("--repo", required=True)
        sub.add_argument("--integration-branch", required=True)
        sub.add_argument("--holder", required=True)
        if name == "free":
            sub.add_argument("--keep-place", action="store_true")
        else:
            sub.set_defaults(keep_place=True)
    sub = commands.add_parser("release")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--holder", required=True)
    sub.add_argument("--items", required=True)
    sub = commands.add_parser("head")
    sub.add_argument("--worktree-path", required=True)
    sub.add_argument("--holder")
    for name in ("probe", "merge-of"):
        sub = commands.add_parser(name)
        sub.add_argument("--worktree-path", required=True)
        sub.add_argument("--integration-branch", required=True)
        if name == "merge-of":
            sub.add_argument("--since", "--head")  # the procedure's `expect.head` input arrives as `--head`
    sub = commands.add_parser("fresh")
    sub.add_argument("--worktree-path", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--holder", required=True)
    sub.add_argument("--repo-root")
    sub.add_argument("--head")
    sub = commands.add_parser("forced-wait")
    sub.add_argument("--holder", required=True)
    sub = commands.add_parser("fixed")
    for name in ("status", "start-head", "commit", "tests", "notes", "head"):
        sub.add_argument(f"--{name}")
    sub.add_argument("--worktree-path")
    sub.add_argument("--holder")
    sub.add_argument("--base")
    sub.add_argument("--integration-branch")
    sub = commands.add_parser("merge-state")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub = commands.add_parser("pr-head")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--head", required=True)
    sub = commands.add_parser("ready")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub = commands.add_parser("body")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--body", required=True)
    sub.add_argument("--head")
    sub = commands.add_parser("checks")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--head", required=True)
    sub = commands.add_parser("mergeable")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--head", required=True)
    sub = commands.add_parser("required")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--head", required=True)
    return parser


COMMANDS = {"prepare": prepare, "pushed": pushed, "pull": pull, "looked": looked, "answer-place": answer_place, "merged": merged, "lock": lock,
            "checks": checks, "mergeable": mergeable, "required": required, "held": held, "pending": pending, "red": red,
            "lock-budget": lock_budget, "sync-fixes": sync_fixes, "unrelated": unrelated, "free": free, "unlock": free, "release": release,
            "main": main_red, "main-wait": main_wait, "move-budget": move_budget,
            "head": head, "probe": probe, "fresh": fresh, "forced-wait": forced_wait,
            "merge-of": merge_of, "fixed": fixed, "merge-state": merge_state,
            "pr-head": pr_head, "body": body, "ready": ready}


def _apply_bound() -> None:
    """`LANDING_BOUND_SECONDS`, a decimal integer from 0 up, bounds the check poll and, capped at the child's largest
    `--bound`, the lock wait (`LOCK_BOUND`)."""
    text = os.environ.get("LANDING_BOUND_SECONDS", "")
    if text.isascii() and text.isdigit():
        global CHECK_BOUND_SECONDS, LOCK_BOUND
        CHECK_BOUND_SECONDS = int(text)
        LOCK_BOUND = min(int(text), lock_child.LOCK_BOUND_MAX)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(stdin_args.expand(argv, parser))
    _apply_bound()
    try:
        emit(COMMANDS[args.command](args))
    except Failure as failure:
        emit({"verdict": "error", "error": failure.code, "transient": failure.transient,
              "detail": failure.detail})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
