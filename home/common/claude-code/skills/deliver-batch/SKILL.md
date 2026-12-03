---
name: deliver-batch
description: Delivers a batch of one repository's tracker issues with `engine batch`. Use for "deliver issues X, Y, Z".
---

# deliver-batch

Claude-only. The request opts in; one issue goes to `deliver-standard`.

Start a new batch with Bash `run_in_background: true`: `engine batch <issues>` or `engine batch --label <label>`, plus `--unattended` when no owner answers. Add `--needs-file <file>` (a JSON list of `{issue, text}`, what only a person can supply) so the batch asks those needs, and those under each issue's `## Needs from a person`, as one start round; each entry no card was asked for is named with its reason in a stderr line `start_needs: <JSON list>` before any issue starts, and again in the table's `start_needs`, for the manager to ask. It prints one JSON table: render `rows` as a Markdown table (issue, end, PR, detail), `owner_ask` beside it. Exit 3 is open rows, not a fault; exit 4 means another process holds the batch.

`engine status <n>` reads a row's run. `engine stop <n>` stops that issue alone and the others keep being admitted; to halt the whole batch, stop the batch process. A stopped row continues by rerunning `engine batch` (`retry`) or `engine deliver <n> --answer <file>` (`owner-decision`).

Fallback, only when `engine batch` refuses (exit 2): report that you fell back, run `program-copies --repo-root <checkout> --from <sibling deliver-standard skill dir>`, then the Workflow tool with `scriptPath` its `deliver-batch.js` copy and `args` `{repo_root, issues|label, batch_id, child_script, decisions?}`: `batch_id` `<host>-<yyyymmdd-hhmm>`, `child_script` its `deliver-standard.js` copy. Render by `stage`: `args`: report `error`, stop; `setup`: report `result` with any `missing`, `invalid`, `holder`, stop; `done` or `breaker`: report `breaker` first, render `table` (issue, outcome, PR, reason), then `questions` and `owner_actions`. Run a non-null `relaunch` with `scriptPath` and `child_script` newly placed, adding user answers as `decisions` `{"<issue>": answer}`, unless its args, `reasons` aside, equal the previous run's: then stop, reporting open rows as awaiting the owner. Only a run cut off before returning resumes with `resumeFromRunId` and its original `args`.

A stop holding work raises a card at once for whoever it waits on: what is held, why and the action that releases it.
