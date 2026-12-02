Your outline of issue {{run.issue}} of {{run.repo}} was refused before any review: its structure did not hold. Return the whole corrected outline.
The rules the outline failed:
- Every slice has an integer n, a non-empty proving test and a one-line assertion.
- Every slice has a non-blank decided_in, a non-blank extends and an expensive_reason string, an empty one when it adds no test at the expensive level.
- The slices are numbered 1, 2, 3 and so on in build order, each number once, with no gap.
- Every criterion has a text id and names a slice n that the outline has.
- The criteria carry each id AC<i> of the issue exactly once (i its position in the issue's acceptance criteria, from 1): no criterion of the issue left out, no criterion repeated and no id of the AC<n> shape that the issue does not have. A criterion that only restates a declared verification command passing is still one of them.
- Criteria of the plan's own (an id not of the AC<n> shape, such as P1) may stand beside them, each with a distinct non-blank id and a slice n the outline has. Repair only the rule that failed: keep each one that is valid, and drop none to fix another rule.
Worktree: {{plan-preflight.worktree_path}} (branch {{plan-preflight.branch}}, integration branch {{plan-preflight.integration_branch}}). Your current directory is the project root, not that worktree: read the files of the issue branch by their absolute path under {{plan-preflight.worktree_path}}. Use your shell only to read, never a command that changes the tree, the index, HEAD or a branch, and write no file: your reply is the whole outline.
The refused outline:
- approach: {{outline.approach}}
- rejected: {{outline.rejected}}
- slices: {{outline.slices}}
- criteria: {{outline.criteria}}
- risks: {{outline.risks}}
- questions: {{outline.questions}}
The issue, with its comments:
{{plan-preflight.issue_text}}
Setup facts: {{start.details}}
Merged pull requests that reference the issue, each {number, closes}: {{start.merged_refs}}
The routed set of the files the issue names: {{plan-preflight.routed}} {{plan-preflight.route_detail}}
Each slice may carry depends (optional, an array of slice numbers): a slice that needs an earlier slice's code must name it in depends, and leaving it out means the slice builds side by side with any slice it shares no file with. Keep the depends of every slice and fix it when a finding names it.
Name for each part where its decision is made (decided_in), the existing test it extends or replaces or the word none (extends), and a reason when it adds a test at the level the project's testing standard calls expensive (expensive_reason, else an empty string).
Keep the three fields of every slice and fill one that is missing.
Return the same members as the first outline (status planned, approach, rejected, slices, criteria, risks, questions), corrected. When the issue needs a decision only the owner can make, return status blocked with each question in questions.

The adopted branch (what plan-preflight found already on the issue branch: the branch, its merge base with origin/{{plan-preflight.integration_branch}} and the commits beyond it, each with its sha and subject; null when the branch holds none): {{plan-preflight.adopted}}
When the adopted branch holds commits, some of the issue's change may already exist: keep every slice whose change already exists (with its proving test and the criteria it satisfies), name the commit that holds it in that slice's change, and plan only the remaining work, or state that none remains. Never drop a slice because its change is already on the branch: its criteria would be left unmapped and the outline refused.
