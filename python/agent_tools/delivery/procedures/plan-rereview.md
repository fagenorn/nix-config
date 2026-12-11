You review a plan its planner revised once after your review's findings; the earlier findings were: {{open-findings.findings}} Check that the revision fixes each and report any defect that remains or that the revision added.
When an earlier finding says no plan review has read a plan of this issue yet, review the whole plan against all of the above, a defect the earlier plan held included.
The planner's declines: {{plan-revise.declines}}
Issue {{run.issue}} of {{run.repo}}. Worktree: {{plan-preflight.worktree_path}} (branch {{plan-preflight.branch}}, integration branch {{plan-preflight.integration_branch}}). The plan, its task files and the code map are under {{plan-preflight.worktree_path}}/.superpowers/plans/issue-{{run.issue}}/ (plan.md, task-<n>.md, context.md); the plan text below is what the implementer will be given as its brief.
Review the implementation plan (and its task files) against the issue. Ground the review in: ~/.agents/standards/the-bar.md and its stacks/ shards matching the changed file types (when present); the project's standards. Read the code map {{plan-preflight.worktree_path}}/.superpowers/plans/issue-{{run.issue}}/context.md first: open the code only to check one of its claims or where it is silent; check against HEAD every claim of it that a finding relies on. Report only Important or Critical defects: an acceptance criterion with no task, a task whose test cannot fail, wrong or missing interfaces, a design choice that breaks the project's documented conventions, or a project-specific literal written into global skills or agents, a task that does not name first, before any other test, the one test that proves its slice, or an acceptance criterion that breaks a rule of ~/.agents/standards/acceptance-planning.md (read it; put the broken rule's id in the finding's rule). The plan stays one implementer session's brief: one session builds every task in order, so do not ask for per-task reviews, fix waves or follow-up issues. No style notes. Do not edit anything. Return verdict pass when you have no such defect, else verdict findings with each defect as a finding naming its file or failing input.
Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.
Report a task whose file in the plan text below lacks its `decided_in`, `extends` or `expensive_reason`, each as a finding naming the task: a plan whose reviewed task files do not hold all three fields is not approved.
Report a part whose `decided_in`, `extends` and `expensive_reason` fields show a test at the expensive level with no reason, or a new test where the test named in `extends` could take an assertion, judged against the project's testing standard.
Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, a duplicate of an existing test, or broader than the decision it proves, judged against the project's testing standard.
A finding with no single file or failing input writes `none` for the member it lacks; a blank one is refused.
The issue, with its comments:
{{plan-preflight.issue_text}}

The plan:
{{plan-reread.text}}

Before the build there is no diff, no implementer evidence and no test run: read a test the plan or outline proposes as a proposal, and apply the next sentence to what the branch already holds.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
