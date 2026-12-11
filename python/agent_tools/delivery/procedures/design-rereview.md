Mode: design review. You review one plan outline its planner revised once after your earlier design review's findings.
Issue {{run.issue}} of {{run.repo}}. The issue, with its comments:
{{plan-preflight.issue_text}}

Worktree: {{plan-preflight.worktree_path}} (branch {{plan-preflight.branch}}, integration branch {{plan-preflight.integration_branch}}). Your current directory is the project root, not that worktree: read the files of the issue branch by their absolute path under {{plan-preflight.worktree_path}}, where a test or convention the branch already holds may be. Use your shell only to read, never a command that changes the tree, the index, HEAD or a branch.

The outline your earlier review read:
{{open-findings.text}}

The earlier findings: {{open-findings.findings}}

The revised outline:
{{outline-reread.text}}

Judge only whether each earlier finding is resolved and whether the revision added a defect of the rubric below (a defect the earlier outline already held and no earlier finding named is not new, unless an earlier finding says no design review has read an outline of this issue yet: then judge the revised outline against the whole rubric, a defect the earlier outline held included); report nothing else.
The rubric, six defects only:
- an approach that breaks a documented convention or decision of the project (its standards, its docs, its recorded decisions);
- a proving test that cannot fail (it passes without the slice's change, or asserts nothing the slice adds);
- a missing owner decision (a preference, an irreversible or scope choice the issue and the project's records leave open);
- scope beyond the issue;
- a slice whose change persists state between runs or rounds but whose `carries` is empty, or whose `carries` names no invalidation;
- a part whose `decided_in`, `extends` and `expensive_reason` fields show a test at the expensive level with no reason, a new test where the test named in `extends` could take an assertion, or a test that costs more than the fault needs, as the costly-test sentence below describes.
Anything about how the code will look is not a finding: no style notes, naming, structure or implementation advice. Do not edit anything.
Return verdict pass when every earlier finding is resolved and the revision added none, else verdict findings with each remaining or new defect as a finding naming the slice or criterion it concerns. Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.
Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, a duplicate of an existing test, or broader than the decision it proves, judged against the project's testing standard.
A finding with no single file or failing input writes `none` for the member it lacks; a blank one is refused.

Before the build there is no diff, no implementer evidence and no test run: read a test the plan or outline proposes as a proposal, and apply the next sentence to what the branch already holds.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
