---
name: deliver-direct
description: Delivers one small, concrete issue to merge with no spec or plan. Use for direct-lane issues.
---

# deliver-direct

**Session.** A session follows only this paragraph and the lane stops. In the checkout, start `engine deliver <n>` with the Bash tool's `run_in_background: true` and, once it exits, read the JSON line it printed (`end`, `need`, `detail`, `run`). Exit 0, `end` `done`: report. Exit 3, a stop: a lane stop goes where it says; `stopped-by-request` is the owner's stop, so report it, rerun nothing; else on `need` `retry` run `engine deliver <n>` again, on `owner-decision` ask the owner with `detail`, on `owner-look` show the owner the open pull request, then run it again (once the look is recorded). With no --plan, a small issue runs the small route and a planned issue the outline route. Exit 4: another run holds the issue; start none. Exit 1 or 2: report stderr. Never claim, branch, push or merge by hand.

**Lane stops.** Judge Eligibility below before the start. A standard-lane issue starts the same way. An open design decision or preference, or the end `ineligible`, waits for the owner. An issue marked for the owner's look goes to `deliver-standard` with `lane: direct`; after the end `look-not-on-engine` first run `forge-claim release --repo <slug> --issue <n> --holder <host>/<run>`, then do the same.

**Delivery programs.** They read the rest of this file as their single source.

Run `resolve-project resolve --repo-root <checkout>`. Resolve once at phase entry, retain the returned `ResolvedProject` in memory, and treat every resolver error as fatal before mutation or external effects. On refusal, preserve and report the resolver's `error.code`, `repair_id`, and ordered `violations` exactly; never translate it into a partial snapshot or fallback. Use `bindings.tracker`, `bindings.vcs`, `bindings.commands`, `bindings.workflow.review.code` and `bindings.workflow.verification`.

`<slug>` is `bindings.tracker.repo_slug`, `<int>` `vcs.integration_branch`, `<branch>` per `vcs.branch_pattern`, `<dir>` the worktree.

**Eligibility.** Concrete, checkable criteria; a few-file fix, no open design decision or preference. Else stop; recommend `deliver-standard`.

1. **Claim.** Refuse on an open PR (`gh pr list --repo <slug> --search <n>`) or a `needs-verification` label, unless resuming at awaiting look (acquire, then step 6). `forge-claim acquire --repo <slug> --issue <n> --holder <host>/session-<id> --branch <branch>`; stop unless `acquired` or `already_held`. `forge-claim release` (no `--branch`) last. Fetch; confirm the issue still applies at `origin/<int>`; else comment the evidence, release, close it.
2. **Worktree.** `git -C <checkout> worktree add --no-track -b <branch> <vcs.worktree.root>/<branch> origin/<int>`; work only there. Never `git stash` or `sed -i`.
3. **Test first.** Write the criteria's tests, see them fail, implement. Run targeted tests and changed scripts or recipes once. Once per criterion, remove its code: its filtered tests, no clean build, fail; zero run fails.
4. **Review.** One fresh reviewer, not you, foreground: `reviewer-lite` with `lane: direct`, the criteria and `git -C <dir> diff origin/<int>...HEAD`, for Important+ defects, unmet criteria; full `reviewer` if the diff touches auth, permission or command guards, secrets, CI/CD or deploy config, or data migrations. If `capabilities.review.code` is `available`, also run `bindings.workflow.review.code` on that range via `codex-collaboration`'s `diff-review` with no review package; `blocked` or failing: stop, report, never skip. Fix real Important+ findings; re-review a behaviour change. Then run each `workflow.verification` id once, foreground, by its `bindings.commands` argv, cwd rebased to `<dir>`; skip one whose `verification_conditions` `when_changed` globs match no changed path (record `skip_reason`).
5. **Ship.** Each lifecycle command alone in one Bash call: no `cd` prelude, chain, `;`, pipe or redirect; the one prefix unsets `tracker.credential_env.unset_before_invocation`:
   - `git -C <dir> push origin <branch>`
   - `gh pr create --repo <slug> --base <int> --head <branch> --title '<title>' --body '<body>'`: this flag order, inline body, no double quote, dollar, backtick or backslash. Body: why, changes, evidence, merge danger; `Closes #<n>` only when its tests or commands show every criterion, else `Refs #<n>`.
   - `gh pr merge <pr> --repo <slug> --<vcs.merge.strategy>`, plus `--delete-branch` when `vcs.merge.delete_branch`

   `forge-claim renew` (step 1's flags) before each push and the merge; stop unless `renewed`. No sleep workaround; stop on second refusal.
6. **Land in order.** End no turn with a test, reviewer or CI run pending. PR open: `look-approval status --repo <slug> --issue <n> --pr <pr> --head <head>`; `unmarked`: go on, not on a resume; else follow `~/.agents/standards/look-before-merge.md`; `needed` stops. `forge-claim land acquire --repo <slug> --branch <int> --sha <head> --wait`; if behind, merge `origin/<int>`, rerun touched files' tests, `git -C <dir> push origin <branch>` then acquire, no `--wait`; wait (`gh pr checks <pr> --repo <slug> --watch` can return early) until each required check from `gh api repos/<slug>/rules/branches/<int>` (or classic protection; else every check) passed, resyncing when behind, twice, then report contention; acquire again, merge only on `already_held` or `moved`; `forge-claim land release --repo <slug> --branch <int> --sha <lock sha>`. Stop on any acquire not `acquired`, `already_held` or `moved`; on any later stop release `<lock sha>`, the last head held.
7. **Close out.** `git -C <checkout> worktree remove <dir>`; fetch; if the checkout is clean and on `<int>`, `git -C <checkout> merge --ff-only origin/<int>`; then `git -C <checkout> branch -d <branch>`, each alone. If `-d` refuses, keep it, report (never `-D`). Open criteria: regrade each `code` once required checks pass; none left: close the issue. Else hold per `~/.agents/standards/acceptance-planning.md`: a hold comment with a verify block `verify-pending lint` accepts, the `needs-verification` label (create if missing), then `verify-pending run --host <host> --repo <slug> --issue <n>` once. File any new issue with `forge-issue create`.

**Report** under 150 words: PR state, tests, mutation, review verdict, open items, time, tokens, friction.
