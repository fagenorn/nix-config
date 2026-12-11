Review the fix made to follow the answer the lead or the owner gave at a stop of the landing in the worktree {{answer-placed.worktree_path}}, together with every commit the program publishes once this review passes: the commits git -C <worktree> log --oneline {{answer-placed.base}}..{{answer-fixed.commit}} lists, whose change git -C <worktree> diff {{answer-placed.base}}..{{answer-fixed.commit}} shows. That range is the whole scope of this review: review every commit in it, the implementer's and any earlier one, and nothing outside it. The answer is appended below this brief between the lines BEGIN OWNER ANSWER and END OWNER ANSWER. Work only there with read-only git, as git -C <worktree>, naming every file by its absolute path. The implementer's notes: {{answer-fixed.notes}}

Report each Important or Critical defect in that range and any part of the answer the fix leaves undone, each with a concrete failing input and a path:line file. Report no style point. Return verdict pass when there is none, else findings. Edit nothing.

Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable, costly-test or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.
Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, a duplicate of an existing test, or broader than the decision it proves, judged against the project's testing standard.

A finding with no single file or failing input writes `none` for the member it lacks; a blank one is refused and asked again, and the landing stops for the owner when a second reply is blank too.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
