---
name: codex-collaboration
description: Runs and dispositions a read-only Codex plan or diff review. Use for a configured Codex review.
user-invocable: false
---

# Codex Collaboration

`plan-review` follows [PLAN-REVIEW.md](./PLAN-REVIEW.md); `diff-review` follows [DIFF-REVIEW.md](./DIFF-REVIEW.md).

## Entry and selection

Run `resolve-project resolve --repo-root <checkout>`. Resolve once at phase entry, retain
the returned `ResolvedProject` in memory, and treat every resolver error as fatal
before mutation or external effects. On refusal, preserve and report the
resolver's `error.code`, `repair_id`, and ordered `violations` exactly; never
translate it into a partial snapshot or fallback.
`plan-review` selects `bindings.workflow.review.plan` and `capabilities.review.plan`; `diff-review` selects `bindings.workflow.review.code` and `capabilities.review.code`. Route the capability before dereferencing any command: `blocked` stops with its reason and repair ID; `unsupported` makes no Codex call and returns to the caller with no result; only `available` keeps the selected `review_id` and dereferences `bindings.commands[review_id]`. No default, plugin bridge or second resolver. `bindings.paths.hints` is the only project-hint input, passed by path when available.

## Read-only packet rules

Every packet says: remain read-only; do not edit files, mutate Git, create commits, branches or worktrees, change issues or PRs, install dependencies or ship. Use read-only repository and Git inspection of live HEAD files, within the assigned scope. A limit of your own sandbox is never a finding: report what you could not verify as an unreadable artifact or unresolved unknown in the operation's unknowns field. An artifact defect exposed by a failed command is still a finding, anchored in the artifact with evidence.

## Direct configured review

Build the packet from the operation document. Before invoking, classify the selected command's authored argv. It is the one supported shape, the companion shape, only when:

- the basename of `argv[0]` is exactly `codex-companion`;
- `argv[1]` is `task`;
- the remaining tokens are exactly `--reviewer <op>` plus an optional `--fresh`, in any order;
- `<op>` equals the running operation (`plan-review` or `diff-review`).

Any other flag or positional token (this skill owns model, effort, cwd and output, and a positional would displace the stdin packet), and any other argv, bare `["codex"]` included, is a **binding shape error**: a configuration error with no Codex call and no retry. It stops the operation the way `blocked` does, without a repair ID, with one error naming the operation, the `review_id`, the authored argv, the expected form `codex-companion task [--fresh] --reviewer <op>`, and the first failing cause in this order: an executable other than `codex-companion` (bare `codex` included), a subcommand other than `task`, a missing or mismatched `--reviewer`, an unsupported companion token.

**Invocation.** Keep the command's base argv, cwd and declared env (unset only declared env names), append the exact tail, and send the whole packet on stdin, with no positional argument, in the foreground, keeping its packet, stdout and stderr in its own `mktemp -d` directory, never at a fixed shared path:

```text
bindings.commands[review_id].argv \
  --model gpt-6.2-astra --effort high \
  --cwd <absolute-worktree> --json
```

**Validation.** Require exit 0 and stdout that parses as exactly one JSON object with `status` `0`, empty `touchedFiles`, `runtime.model` `gpt-6.2-astra`, `runtime.reasoningEffort` `high` and a non-empty `rawOutput` string; then validate the operation's headings. Only that success establishes reviewer identity `Codex`.

On the `available` route a daemon, slot or capacity rejection, a failed run, a malformed or mismatched payload, or an operation-schema failure gets one fresh retry of the same packet. A second failure returns `available: false` with the failure class and verbatim message (a failed run's payload `error`, else stderr), unless `## Fallback reviewer` applies. A Codex call under `unsupported` is a routing error.

## Fallback reviewer

After a second failure naming a usage or quota limit, a missing sign-in or a missing install, a fresh Claude reviewer that built and reviewed nothing in the change (a subagent, else yourself if you qualify, else `available: false`) reviews the same packet, unsliced, returning its mapped result with `available: true` and a `raw_summary` opening `fallback: Claude reviewer; Codex unavailable: <class>: <message>`.

## Disposition

Both operations return the validated result to the calling controller as one object with the keys `available`, `verdict`, `findings` and `raw_summary`; a sliced `diff-review` is folded into it by DIFF-REVIEW.md `## Disposition`. The controller verifies, dispositions and revises; this skill edits nothing. The raw transcript stays out of the repository, plan, issue, PR and commits.
