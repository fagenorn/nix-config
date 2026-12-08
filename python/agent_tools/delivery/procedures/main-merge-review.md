Review the resolution of the conflict with the integration branch in the worktree {{prepare.worktree_path}} (origin/{{prepare.integration_branch}} is the base). It is merge commit {{merge-of.merge_commit}}: read it with git -C <worktree> show --cc {{merge-of.merge_commit}}. Work only there with read-only git, as git -C <worktree>, naming every file by its absolute path. Edit nothing.

Read what each side meant before judging. The branch's side: run gh issue view {{run.issue}} --repo {{run.repo}} --comments, which holds the issue and its approved plan comment. The side of the integration branch: the pull requests that changed each conflicted file since the merge base are {{prepare.intent}} (a list of files, each with its pull requests); run gh pr view <n> --repo {{run.repo}} for each pull request listed.

show --cc omits a file whose resolution equals one parent: each file in {{sides.named}} is a file whose resolution is one side's whole version; report each as a critical finding of kind contract-mismatch, its failing_input the change of the other side it drops. An empty list names none.

show --cc also omits any single hunk resolved exactly as one parent, so a file whose two separated conflict hunks took opposite parents shows neither and is in no list. For each conflicted file read the resolution against each parent with git -C <worktree> diff {{merge-of.merge_commit}}^1 {{merge-of.merge_commit}} -- <file> and git -C <worktree> diff {{merge-of.merge_commit}}^2 {{merge-of.merge_commit}} -- <file>: every change either parent made that the resolution does not hold, and every hunk the resolution took whole from one parent that drops the other parent's change there, is a dropped change to report.

Report only Important or Critical defects: a change of either side dropped, a file taken whole from one side, a broken merge of intent, a leftover conflict marker, a test weakened in a commit on top.

The branch head is {{merge-of.head}}. When it is not the merge commit, the resolution carries commits on top of its merge: review them too, with git -C <worktree> diff {{merge-of.merge_commit}}..{{merge-of.head}}, above all for a test or check they weaken, skip or delete, and report any conflict marker that git -C <worktree> diff --check {{merge-of.merge_commit}} {{merge-of.head}} shows in them.

Return verdict pass when there is no defect, else findings. Every critical or important finding names a file (path:line) and a concrete failing input. Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.

A reply with a critical or important finding that names neither is discarded and this step runs once more.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
