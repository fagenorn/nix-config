---
name: deliver-standard
description: Runs the standard-lane Workflow program for one issue. Use for deliver-standard.
---

# deliver-standard

Claude-only; settled criteria (fuzzy: `design`, `grill-with-docs` first).

Run `program-copies --repo-root <checkout> --from <this skill dir>`, then the Workflow tool with `scriptPath` its `deliver-standard.js` copy and `args` `{repo_root, issue, session_id: ${CLAUDE_SESSION_ID}, batch_id?, mode?, lane?, decisions?, spec?, look?}` (`spec`: its path). `mode`: `plan` stops after the plan, `ready` after verify, `ship` (default) merges; `lane: direct|live`: one implementer and reviewer, no plan.

Returns `{stage, ...}`. `done`, `planned`, `ready` succeed; keep `cont` for a later `mode`. No `cont`: report. Else fix it (`needs_user`: ask, set `decisions`; `awaiting-look` (show the owner `pr`), `look-pictures`: set `look` per `ways`), rerun with `args.cont`. A resume with no `look` first carries the recorded approval (`look-approval latest`).

A stop holding work raises a card at once for whoever it waits on: what is held, why and the action that releases it.

Batches: `deliver-batch`.
