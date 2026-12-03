Review the fix of the failed verification in the worktree {{preflight.worktree_path}}: the commits git -C {{preflight.worktree_path}} diff {{round.head}}..HEAD shows, against the problems the verification reported: {{round.problems}} The implementer's notes: {{ws-check.notes}}

A problem with status finding is a defect an earlier review of this fix reported; the range holds the fix made for it, so judge that it removes that defect and introduces no other.

Work only there with read-only git, as git -C <worktree>, naming every file by its absolute path. Report only Important or Critical defects, above all a test or check the fix weakened, skipped or deleted to make a check pass, and a fix with no regression test that fails without it, each with a concrete failing input and a path:line file. Report no style point and no defect outside the fix.

Each file of {{ws-check.outside_diff}} was edited outside the branch's diff for its stated cause. A cause the code or the failure does not bear out is an Important defect.

The prefilter says whether the range is whitespace-only: {{ws-check.whitespace_only}} over the paths {{ws-check.changed_paths}}. When it is true, judge whether each whitespace change is insignificant: outside every string, template, character and regex literal, heredoc and raw block, and in no construct where whitespace changes behaviour or output. Return whitespace_insignificant true only when you read every hunk and that holds, with whitespace_evidence naming each changed path and why. Otherwise return false with the evidence.

Return verdict pass when there is no defect, else findings. Edit nothing.

Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.
Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, a duplicate of an existing test, or broader than the decision it proves, judged against the project's testing standard.

A reply with a finding that names neither a file nor a failing input is discarded and this step runs once more.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
