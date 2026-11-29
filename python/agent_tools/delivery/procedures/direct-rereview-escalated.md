Re-review only the previously reported findings against the fix: git diff {{escalated-fix.start_head}}..{{escalated-fix.commit}} (read-only git in the current directory, which shares the branch). The implementer's notes: {{escalated-fix.notes}}
The implementer's declines: {{escalated-fix.declines}}
Each decline names a finding by its step and its 1-based place in that step's list (escalated:2 is the second finding of the review, lite-independent:1 the first of the independent review) and gives the reason no code changed for it. A declined finding whose reason holds is resolved; one whose reason does not hold is still unresolved.

The previously reported findings come from three sources: the review's findings {{escalated.findings}}, the independent review's findings {{lite-independent.findings}}, and the code criteria of {{implement.acceptance}} that the review's grading {{escalated.acceptance}} did not show met with evidence.

Report any finding still unresolved and any new Important or Critical defect the fix introduced, each with a concrete failing input and a path:line file. A finding that is still unresolved names in restates the earlier finding it is, as escalated:2; a new defect leaves restates out. Return verdict pass when there is none, else findings. These findings may be acceptance criteria the review did not see shown met, and the notes then carry the evidence produced for each (the command, its exit status and last lines; the diff is empty when nothing had to change): a criterion that evidence shows met is resolved, and one without it, or whose command failed, is still unresolved. A code criterion that is not met, or has no evidence, is an Important finding; criteria of other kinds are graded (give what you observed), never findings. A finding of the review that names only criteria of other kinds than code (evidence, human or note) in its restates or summary was dropped by the engine: do not report it again. Do not edit anything.

Give each finding a kind, one of edge-or-failure-path, weak-test, missing-test, contract-mismatch, stale-docs, security, concurrency, plan-step-not-executable or other, and a rule only when the finding breaches a standard: that standard's id, as B12; leave rule out otherwise.

A reply with a critical or important finding that names neither a file nor a failing input is discarded and this step runs once more.

Read the diff, the named tests and the evidence the implementer gave; do not run test suites or the project's checks, which verify runs; run one named test only when a finding depends on it.
