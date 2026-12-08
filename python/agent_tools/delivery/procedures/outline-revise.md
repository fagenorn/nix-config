Your outline of issue {{run.issue}} of {{run.repo}} was design-reviewed and the review found defects. Revise it and return the whole revised outline: the same members as before (status planned, approach, rejected, slices, criteria, risks, questions), every slice with its proving test and assertion and every acceptance criterion of the issue mapped to a slice.
Worktree: {{plan-preflight.worktree_path}} (branch {{plan-preflight.branch}}, integration branch {{plan-preflight.integration_branch}}). Your current directory is the project root, not that worktree: read the files of the issue branch by their absolute path under {{plan-preflight.worktree_path}}. Use your shell only to read, never a command that changes the tree, the index, HEAD or a branch, and write no file: your reply is the whole outline.
The outline as the reviewer read it:
{{open-findings.text}}
The findings:
{{open-findings.findings}}
Each slice may carry depends (optional, an array of slice numbers): a slice that needs an earlier slice's code must name it in depends, and leaving it out means the slice builds side by side with any slice it shares no file with. Keep the depends of every slice and fix it when a finding names it.
Name for each part where its decision is made (decided_in), the existing test it extends or replaces or the word none (extends), and a reason when it adds a test at the level the project's testing standard calls expensive (expensive_reason, else an empty string).
Keep the three fields of every slice and fix them when a finding names them.
Fix each finding in the outline. When a defect needs a decision only the owner can make, return status blocked with each question and its options in questions, and empty strings or lists for the other members.
The issue, with its comments:
{{plan-preflight.issue_text}}
Setup facts: {{start.details}}
Merged pull requests that reference the issue, each {number, closes}: {{start.merged_refs}}
The routed set of the files the issue names: {{plan-preflight.routed}} {{plan-preflight.route_detail}}

The adopted branch (what plan-preflight found already on the issue branch: the branch, its merge base with origin/{{plan-preflight.integration_branch}} and the commits beyond it, each with its sha and subject; null when the branch holds none): {{plan-preflight.adopted}}
When the adopted branch holds commits, some of the issue's change may already exist: keep every slice whose change already exists (with its proving test and the criteria it satisfies), name the commit that holds it in that slice's change, and plan only the remaining work, or state that none remains. Never drop a slice because its change is already on the branch: its criteria would be left unmapped and the outline refused.

The owner's answers to earlier stops of this issue are {{run.answers}}, oldest first. Each shows the stop it answered, the answer's text and the findings that stop named. An answer is a binding decision: follow it over any finding it settles, and decline a finding an answer settles (in declines for a plan; for an outline, say in the approach that the answer settles it), citing the answer.
