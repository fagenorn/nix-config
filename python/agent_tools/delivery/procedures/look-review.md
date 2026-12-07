Re-review the fix of the owner's finding in the worktree {{looked.worktree_path}}: the commits git -C <worktree> diff {{owner-fix.start_head}}..{{owner-fix.commit}} shows. The owner's finding, quoted as given: {{reread.words}} Work only there with read-only git, as git -C <worktree>, naming every file by its absolute path. The implementer's notes: {{owner-fix.notes}}

Check only that finding against the fix. Report the finding when it is still unresolved, and any new Important or Critical defect the fix introduced, each with a concrete failing input and a path:line file. Report no style point and no defect outside the fix. Return verdict pass when there is none, else findings. Edit nothing.

Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.
Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, a duplicate of an existing test, or broader than the decision it proves, judged against the project's testing standard.

A reply with a finding that names neither a file nor a failing input is discarded and this step runs once more.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
