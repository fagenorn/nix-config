# Acceptance planning rules

Read on demand when writing acceptance criteria (`to-issues`), mapping them in a plan (`writing-plans`) or holding an issue after merge (`deliver-direct`). A criterion is `code` (a test, the build or a CI job shows it), `evidence` (only a deploy, an activation or observation over time shows it), `human` (only a person can judge it) or `note` (a post-deploy reading the orchestrator records itself, R9). A held issue is open, labelled `needs-verification`, and carries one verify block in its hold comment; the system runs the block and closes the issue when its checks pass.

## Rules

- **R1. Pre-merge evidence is `code`.** Evidence that exists before merge (the pull request's CI, a local evaluation, a test tier, the merge commit's CI run) is a `code` criterion, graded after CI at ship, never a post-merge check.
- **R2. Approvals happen on the pull request.** Design, ADR, runbook and path-list approvals are given on the pull request before merge, never as a post-merge hold.
- **R3. `human` is narrow.** Use `human` only for senses, hands, credentials, money or taste, and write which one, and why, in the criterion. A changed look's `before merge:` criterion names its page states on one indented `look states:` line of one or two states, the bound of 8 pictures a shoot. After merge it needs a named person outside the delivery who must act (R10).
- **R4. Every `evidence` criterion is a verify block.** It declares trigger, command, threshold and expiry, and is posted as a verify block that `verify-pending lint` accepts. Its measure clause names the gathering command (`command:`): an agent gathers the proof by it, and a person at most accepts numbers put in front of them.
- **R5. Metrics are reported, never gates.** A cost, timing or rate threshold that only a deploy or observation over time shows is a check with `mode: observe`: a miss files a follow-up issue instead of failing the hold. A bound that a test or a run before merge enforces is not a metric: it is part of its `code` criterion (R1).
- **R6. No hold over unmet code.** While a `code` criterion is unmet the issue is not held: finish it, or split the rest into a new issue filed by `forge-issue create --blocked-by <n>`.
- **R7. A human check blocks nothing.** A remaining human check goes into its own issue that blocks no other issue, so dependents wait only for the code.
- **R8. Do it, do not ask.** An action that stays within the owner's repositories, is reversible and needs no senses, hands, credentials, money or taste is done by the delivery itself and its evidence recorded at ship: creating and deleting refs, scratch branches or pull requests, a ready-mode run, pushing a branch. Ask only for an R3 reason, a change to a production system, or a genuine product or design decision. Evidence on infrastructure that exists for one run only is recorded when observed, never held as a recurring check.
- **R9. An orchestrator observation is a `note`.** When a decision says a post-deploy reading is the orchestrator's own observation, or not a hold, the criterion is a `note`, even when the reading is a cost, a time or a rate: it carries no verify block, no script and no metric, is never held and not graded at ship, and the close-out lists its text in a comment for the orchestrator to record.
- **R10. A hold needs one of two reasons.** After merge an issue is held only for an effect on production, money or a customer that only the live system shows, or for a number with a threshold that only a deploy, an activation or elapsed time shows. Three things are refused: an owner confirming internal tooling; a host file, setting or version check, which is a `code` test or a probe run before merge (R1); and an after-merge `human` check unless a named person outside the delivery must act, such as a customer who reported a fault or the owner's hands on production. The form "over the next N changes" is a number with a threshold: the count and the command are named and the runner alone judges it. The `before merge:` look is unchanged.

## Verify block fields

`verify-pending` owns the block's grammar, and its refusals name each field. The four parts R4 requires map to:

| Part | Block field |
|---|---|
| trigger | `when`: `deployed_includes`, `released_includes`, `ci_run_includes`, `not_before` or `days_after` |
| command | `run`: a command id declared by the contract (prefer a member of `workflow.verification` or a command whose contract entry declares typed `parameters`, the only ones that run unattended), a committed executable script or a built-in probe |
| threshold | the run's exit (0 met, 1 not met, 75 not yet) and the optional `expect`; `mode: observe` for metrics (R5) |
| count | `over`: `{runs, workflow, branch?}` with a verification command or a committed script run: the runner counts the next N runs of the workflow after the hold and hands them to the command in the file `VERIFY_PENDING_RUNS` names, which judges them (R10) |
| expiry | `expires_after_days` (default 21) and `on_expire` |

A `human` check uses an `ask` or `act` run and a `reason` (R3).

The unattended runner runs a command check only when its command id is in `workflow.verification` or its contract entry declares `parameters` (the check then gives its arguments in `args`). Any other declared command lints as valid and is held, and once its trigger fires it stops at `command_not_verification` and the runner asks the owner once, on the held issue, to perform the check by hand; an accept records `pass` and the command never runs (ADR-verification-011). Prefer a member of that list, a script or a probe when the check must complete without a person. An `[evidence]` criterion whose `command:` is prose is written as a `human` check with an `ask` run (never an `act`, never an evidence check), host `any` and a reason (R3), and the owner is asked for it the same way, so it is held as its own check and under R7 like any human one; a command id the contract does not declare is refused (`not_declared`).

## Linting a hold

`verify-pending lint --input <hold comment> --repo-root <checkout>` checks the block before it is posted. Give it what only the caller knows: `--code-unmet <AC>` for each unmet `code` criterion (R6), `--pr-workflow <name>` with `--pr-head <sha>` for the pull request's required workflows (R1), and `--blocks <issue>` for each issue this one blocks (R7). It refuses an ask for a document approval (R2) and a `human` check without a reason (R3). After the merge, regrade each `code` criterion once required checks pass. If a `code` criterion is still unmet, do not hold: follow R6. If no criterion of any kind is left open (a `note` is never open), close the issue with the evidence; there is no hold and no verify block. Otherwise every `code` criterion is met and only `evidence` or `human` checks remain: post the hold comment for them, add the `needs-verification` label, and run `verify-pending run --host <host> --repo <slug> --issue <n>` once: it closes the issue when a check is already met. `--repo` matters: `--issue` alone matches that number in every project the run covers.
