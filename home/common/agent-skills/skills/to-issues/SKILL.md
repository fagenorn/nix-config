---
name: to-issues
description: Splits a plan, spec or PRD into independently grabbable tracker issues as tracer-bullet vertical slices. Use to turn a plan into implementation tickets.
---

# To Issues

## Project bindings (resolve first)

Run `resolve-project resolve --repo-root <checkout>` once at phase entry, retain the returned `ResolvedProject`, and treat every resolver error as fatal before mutation or external effects. On refusal, report the resolver's `error.code`, `repair_id` and ordered `violations` exactly, never as a partial snapshot or fallback. Use `bindings.tracker` and `bindings.paths`; required blocked capabilities stop, authored unsupported takes its documented tracker-free route.

`bindings.tracker.{kind,cli,repo_slug,credential_env.unset_before_invocation}` say where and how issues are filed. An authored unsupported tracker or `kind: none` means no filing: publish a Markdown list, one template block per slice, for the user to file.

## Process

### 1. Gather context

Work from the conversation. Given an issue reference, read its body, and its comments only when the body points to a discussion, shows review activity or leaves a question open.

### 2. Explore the codebase

Titles and descriptions use the terms of the retained `bindings.paths.context` and the knowledge capability's passed records (an authored unsupported one takes its no-knowledge route). A title states the outcome in plain words, not plan shorthand. Look for prefactoring that eases the change.

### 3. Draft vertical slices

First read the retained `bindings.paths.rejections` entries in authored order. Never propose a slice that re-litigates a rejected direction; cite its path instead; only the user revives one.

Each issue is a **tracer bullet**, never a horizontal slice of one layer. Mark each slice autonomous (preferred) or human-required (needs a person's decision, review, credential or approval).

<vertical-slice-rules>
- Each slice delivers a narrow but COMPLETE path through every layer (schema, API, UI, tests)
- A completed slice is demoable or verifiable on its own
- Each slice fits one fresh context window
- Prefactoring is its own slice, and comes first
- Prefer many thin slices over few thick ones
</vertical-slice-rules>

A wide refactor (one mechanical change with codebase-wide blast radius) cannot land green as a tracer bullet: sequence it per [WIDE-REFACTORS.md](./WIDE-REFACTORS.md).

### 4. Quiz the user

Present a numbered list of slices, each with **title**, **type** (human-required / autonomous), **blocked by**, and **user stories covered** when the source has them. Iterate on granularity, dependencies and marks until approved.

When the user rules a direction out (not merely defers it), write one short file per rejection to an authored `bindings.paths.rejections` location (the idea in a line, why, the date, any link) and commit it with the breakdown. An empty or unsupported list has no write route.

### 5. Publish

Publish each approved slice with the template below, blockers first so "Blocked by" cites real ids. Apply a triage label only when a taxonomy was given or configured; else skip it and say so.

Record blocking edges natively where the tracker supports it:

- **GitHub**: `forge-issue create --repo <slug> --title <t> --body-file <f> [--label <l>] --blocked-by <n>...` files the slice and links its blockers by database id, read back. On exit 1 with an `issue`, repair it with `forge-issue link`; on `create_unconfirmed`, search for its title before filing again.
- **GitLab**: `glab issue note <child> --message "/blocked_by #<blocker>"`.

Without native links, "Blocked by" is the record.

<issue-template>
## Parent

A reference to the parent issue (omit when the source was not an issue).

## Problem

What happens today, who it affects and why it matters now.

## What to build

The slice's end-to-end behavior, not layer-by-layer steps. No code, except a prototype snippet that pins a decision (state machine, reducer, schema), marked as such.

**Demo:** one line: what a reviewer can run, see, or click when this slice lands.

## Decisions

One line per decision this slice depends on (ADR, wayfind ticket, spec section) with the answer's gist. Omit when none apply.

## Acceptance criteria

- [ ] [code] <observable outcome> — measured: <the test, check or CI job that observes it>
- [ ] [evidence] <observable outcome> — measured: <trigger>, command: <id>, threshold: <threshold>, expiry: <expiry>
- [ ] [human] <observable outcome> — measured: <who judges, in what environment>
- [ ] [human] before merge: <what the owner looks at> — measured: <who judges, where>
  look states: <state>, <state>

## Blocked by

- A reference to the blocking ticket (if any)

Or "None - can start immediately" if no blockers.

</issue-template>

Write each criterion as `- [ ] [code|evidence|human] <observable outcome> — measured: <where>`:

- `code`: a test, build or CI job rerun at the head.
- `evidence`: what only a deploy, an activation or time shows, per the template.
- `human`: who judges, where, and why no agent can. A changed look has the templated `before merge:` line, whose `look states:` line names the one or two page states of the project's screenshot command that it changes; a look without it shoots no pictures and asks the owner after every sync.

Prefer `code`, then `evidence`; hold after merge only for production, money, a customer or a number with a threshold (`~/.agents/standards/acceptance-planning.md` R10). The `measured:` clause is the only place the body names a test, file or command.

The body is the contract, read weeks later by a stranger holding only that page: behavior and outcomes, no line numbers, nothing an implementer needs left to a comment. Explain or link each glossary term, decision ID or slice label at first use. Before publishing, reread each body as that stranger and rewrite or link any sentence that needs the spec, the plan or the conversation; then run `look-lint --body-file <f>` on it and fix each refusal.

Every criterion must be falsifiable: name the `measured:` observation that would show it false and confirm by hand it fails at the implementer's starting commit. Also reject a criterion only another slice can satisfy, or one that restates the request instead of deriving from the artifact.

Do NOT close or modify any parent issue.
