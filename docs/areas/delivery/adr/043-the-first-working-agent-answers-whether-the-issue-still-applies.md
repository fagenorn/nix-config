# ADR-delivery-043 — The first working agent answers whether the issue still applies

Issue 2478. Setup ended with an `applies` step, a `reviewer-lite` session that answered `applies` 98.4% of 246 runs in the week of 1 December 2026, at 19.6 USD and one more session wait per issue. The first working agent reads the same issue and code, so it answers at no extra cost, and setup has no agent step: `existing` goes to `acquire`.

- **The answer.** The first agent's reply gains the outcome `no-longer-applies` and a required string `obsolete_facts`. Each procedure's `gone-note` command step posts the facts and maps `posted`, `error` and `refused` to its `setup` owner-decision stop, with the claim and worktree held.
- **The `nonblank` rule.** An agent step may carry `nonblank`, outcome -> reply members that must hold text; a breaking reply is handled like a schema break, so a note is never posted with empty facts (`procedure_check`).
- **`plan-blocked`.** `outline-fix`, `outline-revise` and `plan-revise` share the schema, so they map the new outcome to `plan-blocked`, an owner-decision stop, not the retry stop `plan-failed`.
- **The `details` setup facts** nothing reads any more are dropped; old approved records that hold one stay readable.
- **`engine-applies-in-bound`** judges a step that is gone and is retired in its own change.

Out of scope: `deliver-direct` and `deliver-standard` keep their own claim-time check.
