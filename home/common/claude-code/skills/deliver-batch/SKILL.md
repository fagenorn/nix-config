---
name: deliver-batch
description: Delivers a batch of one repository's tracker issues with `engine batch`. Use for "deliver issues X, Y, Z".
---

# deliver-batch

Claude-only. The request opts in; one issue goes to `deliver-standard`.

Start a batch with Bash `run_in_background: true`: `engine batch <issues>` or `engine batch --label <label>`, plus `--unattended` when no owner answers and `--needs-file <file>` for person-only needs; ask by hand each `start_needs` it prints. Render its `rows` as a Markdown table (issue, end, PR, detail) with `owner_ask`. Exit 3 is open rows, no fault; exit 4: another process holds the batch.

A dependent starts on its blocker's verified branch and lands after it; a `blocker-unlanded` row is open and reruns.

`engine status <n>` reads a row's run. `engine stop <n>` stops that issue alone. A stopped row continues by rerunning `engine batch` (`retry`) or `engine deliver <n> --answer <file>` (`owner-decision`); a stop whose result line or `engine status <n>` stop holds `answerable: false` takes no answer and continues by a plain `engine deliver <n>`.

Fallback, only when `engine batch` refuses (exit 2): report that you fell back, run `program-copies --repo-root <checkout> --from <sibling deliver-standard skill dir>`, then the Workflow tool with `scriptPath` its `deliver-batch.js` copy and `args` `{repo_root, issues|label, batch_id, child_script, decisions?}`: `batch_id` `<host>-<yyyymmdd-hhmm>`, `child_script` its `deliver-standard.js` copy. Render by `stage`: `args`: report `error`, stop; `setup`: report `result` with any `missing`, `invalid`, `holder`, stop; `done` or `breaker`: report `breaker` first, render `table` (issue, outcome, PR, reason), then `questions` and `owner_actions`. Run a non-null `relaunch` with `scriptPath` and `child_script` newly placed, adding user answers as `decisions` `{"<issue>": answer}`, unless its args, `reasons` aside, equal the previous run's: then stop, reporting open rows as awaiting the owner. Only a cut-off run resumes with `resumeFromRunId` and its original `args`.

A stop holding work raises a card at once for whoever it waits on: what is held, why and the action that releases it.
