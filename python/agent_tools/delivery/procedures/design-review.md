Mode: design review. You review one plan outline before any code exists.
Issue {{run.issue}} of {{run.repo}}. The issue, with its comments:
{{plan-preflight.issue_text}}

Worktree: {{plan-preflight.worktree_path}} (branch {{plan-preflight.branch}}, integration branch {{plan-preflight.integration_branch}}). Your current directory is the project root, not that worktree: read the files of the issue branch by their absolute path under {{plan-preflight.worktree_path}}, where a test or convention the branch already holds may be. Use your shell only to read, never a command that changes the tree, the index, HEAD or a branch.

The outline:
{{outline-read.text}}

Judge only this rubric, and report a finding only for one of these six:
- an approach that breaks a documented convention or decision of the project (its standards, its docs, its recorded decisions);
- a proving test that cannot fail (it passes without the slice's change, or asserts nothing the slice adds);
- a missing owner decision (a preference, an irreversible or scope choice the issue and the project's records leave open);
- scope beyond the issue;
- a slice whose change persists state between runs or rounds but whose `carries` is empty, or whose `carries` names no invalidation;
- a part whose `decided_in`, `extends` and `expensive_reason` fields show a test at the expensive level with no reason, a new test where the test named in `extends` could take an assertion, or a test that costs more than the fault needs, as the costly-test sentence below describes.
Anything about how the code will look is not a finding: no style notes, naming, structure or implementation advice. Read the code only to check a claim a finding relies on. Do not edit anything.
Return verdict pass when you have none of the six, else verdict findings with each defect as a finding naming the slice or criterion it concerns. Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.
Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, a duplicate of an existing test, or broader than the decision it proves, judged against the project's testing standard.
A finding with no single file or failing input writes `none` for the member it lacks; a blank one is refused.

Before the build there is no diff, no implementer evidence and no test run: read a test the plan or outline proposes as a proposal, and apply the next sentence to what the branch already holds.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
