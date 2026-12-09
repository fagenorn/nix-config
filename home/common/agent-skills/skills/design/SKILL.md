---
name: design
description: Turns an idea or issue into an approved design spec through batched question rounds. Use to brainstorm, design or spec work before planning.
---

# Design

Run `resolve-project resolve --repo-root <checkout>`. Resolve once at phase entry, retain the returned `ResolvedProject` in memory, and treat every resolver error as fatal before mutation or external effects. On refusal, preserve and report the resolver's `error.code`, `repair_id`, and ordered `violations` exactly; never translate it into a partial snapshot or fallback. Use `bindings.tracker` for the issue the spec is written to.

## The interview: round-batched frontier

Model the design as a tree of decisions. The **frontier** is every question whose prerequisites are settled. Ask the whole frontier as one numbered round:

```
❓ **Q1** — **<short title>**: <the question, with the choices when there are choices>

➡️ <your recommended answer>
```

- Every question carries a `➡️` recommendation: commit to a defensible default before hearing the user's lean.
- Answers reshape the tree; recompute the frontier and ask the next round. Done when the frontier is empty and nothing was silently assumed.

**Ground before round 1**: invoke `doc-grounded-questions`, or read this phase's `GROUNDING.md` cache when the caller built one.

**Facts are your job; decisions are the user's.** Answer a trivial repository fact inline. When a fact needs a bounded read-only exploration pass, dispatch the explorer; when it needs cited primary sources, invoke `research`.

<!-- agent-dispatch: id=design-bounded-fact-lookup role=explorer model=sonnet effort=medium -->
Agent(subagent_type="Explore", model="sonnet", effort="medium") performs one sharply bounded read-only fact lookup without making the design decision.

An in-flight lookup blocks only the questions downstream of it; ask the rest now. If the lookup turns open-ended, ambiguous or judgment-bearing, stop the cheap-tier run and re-dispatch it to a `general-purpose` agent on Opus/high; record that escalation and the selected role in the phase's existing fixed-schema report.

## Authorized autonomous decisions

When the caller has authorized autonomous decisions within a stated scope, **the `➡️` recommendation is the answer**: post no round and wait for nothing. Record each non-obvious decision in the spec's `## Decision ledger`; a decision that expands the approved scope returns to the caller.

## Guards

- **Synthesize, never re-interview.** Everything the rounds and earlier phases settled enters the spec as a decision.
- **Agree the test seams before writing the spec**: the public boundaries this work is tested at, kept few.
  Test at the cheapest level the project's testing standard offers, an existing seam before a new one.
- **YAGNI**: strip unrequested configuration, abstraction and future-proofing.
- **Scope check first**: a request spanning several independent subsystems is decomposed before detail; design the first piece and hand the rest to `to-issues`.

## Output

Draft the spec at `<git-dir>/specs/<YYYY-MM-DD>-<topic>-design.md` (`<git-dir>`: `git rev-parse --absolute-git-dir` in the checkout you were called in). The draft is the new body of the parent issue (the issue you were called on unless the caller names its parent): the spec's sections, then each other section of the current body verbatim, criteria and links included.

Sections: **Problem** (from the user's perspective) · **Solution** · **Decisions** (modules, interfaces, schema and API contracts, behavior; no file paths or line numbers) · **Test seams** (the agreed seams and the prior art they follow) · **Out of scope** (mandatory and real) · **Decision ledger**, the issue's single decision store, cited later by row ID ("per D3"), never restated:

```markdown
| ID | Choice | Grounding | Rejected alternative |
|----|--------|-----------|----------------------|
| D1 | <what was decided, one line> | <doc/standard/user statement it rests on> | <the alternative and why not, one line> |
```

Only non-obvious decisions earn a row (scope, interface, behavioral, test-seam, irreversible, user-preference); merge related ones into one row.

A decision record is written only in design and grilling, never by a delivery agent, and only when it is hard to reverse, surprising without context, a real trade-off and names its rejected alternative. Else how it works goes to the code, its tests and module docstring; a rule for every change to a standard with an id; a word's meaning to the glossary; a one-off choice or a bug's story to the issue and commit message. Write it per `grill-with-docs`'s ADR-FORMAT.md.

Then reread the spec once and fix placeholders, contradictions, ambiguity and scope that needs decomposing. No reviewer dispatch.

## Artifact budget

Run `artifact-budget check --kind design-spec --root <spec-root> --format json`.

- Exit 0 with `within_budget`: measured.
- Exit 2: `failed`.
- First exit 3: compact repetition, examples and evidence references without weakening a required section or the ledger's meaning, then check again. Still over: keep the draft and return `decompose_required` with the checker's `violations`, its `notes` proposing the independently deliverable parts. A second-check exit 2 is `failed`.

The design is complete only in this order: final mutation, a `within_budget` check, the draft written as the parent issue's body, then `complete`. Commit nothing. Before the write, reread the issue body, merge any change since the draft was built into it and recheck the budget. Write the body with `bindings.tracker.cli` on `bindings.tracker.repo_slug` (GitHub: `gh issue edit <n> --repo <slug> --body-file <draft>`), unsetting `tracker.credential_env.unset_before_invocation` first, and read it back: a body other than the draft (trailing whitespace aside) or a failed write is `failed`. With an unsupported tracker or `kind: none`, write the draft over the issue file the caller named; with no issue the draft is the spec and `notes` say so.

## Code map

Before the report, write the spec's **code map** beside the draft, named like it with `.code-map.md` for `.md`: a title naming the draft file, then one entry per module, seam or contract the Decisions decide about.

```markdown
## <the spec's name for it>
- Why: <one line: why it matters to this change>
- Code: `<path>` (`<symbol>`, `<symbol>`); `<path>`
- Tests: `<path>` (`<test name>`)
```

Paths are repository-relative, outside the parentheses; `Tests:` may read `none read`. Use only what you already read: open no file for it and omit an entry you cannot fill. It holds no decision, requirement, rationale, line number or code excerpt, and is never committed or reported. If it cannot be written, still complete and say so in `notes`.

## Return control

Return one producer report `{state, artifact, notes}` with `state: complete | decompose_required | failed`:

- `complete`: `kind: design-spec`, the draft's `path`, the checker's `metrics` (`root_bytes`, `total_bytes`, `file_count`, `largest_member_bytes`) and `budget_status: within_budget`.
- `decompose_required`: the same with `budget_status: over_budget` and the checker's `violations`.
- `failed`: a null artifact, or only `kind` and `path` once the root is known.

`notes` stays within the shared policy's `phase_reports.notes_max_characters` and never inlines artifact contents, ledger rows, policy, logs or member lists.

After the last check, write the report to a candidate from `mktemp "${TMPDIR:-/tmp}/producer-report-XXXXXX.json"`, run `artifact-budget validate-report --boundary producer --input <report-candidate>`, and remove the candidate in a cleanup that runs on every outcome (a `trap` on `EXIT HUP INT TERM`, or `finally`). Return only the validated stdout; validation exit 2 is `failed`, with no fallback text. Do not invoke `writing-plans` or start implementing: the caller owns the next phase.
