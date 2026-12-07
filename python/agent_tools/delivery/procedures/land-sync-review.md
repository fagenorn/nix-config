Review the conflict resolution of the branch in the worktree {{prepare.worktree_path}} (origin/{{prepare.integration_branch}} is the base). It is merge commit {{merge-of.merge_commit}}, whose first parent is the branch and whose second is origin/{{prepare.integration_branch}}: read it against each parent, git -C <worktree> diff {{merge-of.merge_commit}}^1 {{merge-of.merge_commit}} and git -C <worktree> diff {{merge-of.merge_commit}}^2 {{merge-of.merge_commit}}, because a file the resolution took whole from one parent shows in only one of them. Work only there with read-only git, as git -C <worktree>, naming every file by its absolute path. Edit nothing.

Report Important or Critical defects only: a dropped change from either side, a broken merge of intent, a resolved file whose tests were not run, a leftover conflict marker.
A change of either side that the merge drops is a finding: a branch hunk that the first diff reverts, or an origin/{{prepare.integration_branch}} hunk that the second diff reverts.

The branch head is {{merge-of.head}}. When it is not the merge commit, the resolution carries commits on top of its merge: review them too, with git -C <worktree> diff {{merge-of.merge_commit}}..{{merge-of.head}}, above all for a test or check they weaken, skip or delete, and report any conflict marker that git -C <worktree> diff --check {{merge-of.merge_commit}} {{merge-of.head}} shows in them.

Return verdict pass when there is no defect, else findings. Every critical or important finding names a file (path:line) and a concrete failing input. Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.
Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, a duplicate of an existing test, or broader than the decision it proves, judged against the project's testing standard.

A reply with a critical or important finding that names neither is discarded and this step runs once more.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
