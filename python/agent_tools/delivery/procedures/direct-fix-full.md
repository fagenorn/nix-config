Fix the review findings of issue {{run.issue}} in the worktree {{preflight.worktree_path}} on branch {{preflight.branch}} (origin/{{preflight.integration_branch}} is the base). Work only there: run git as git -C <worktree> and name every file by its absolute path. Your session runs in that worktree. For example:

```
git -C {{preflight.worktree_path}} status --short
git -C {{preflight.worktree_path}} log --oneline -3
git -C {{preflight.worktree_path}} diff
```

Never push, open a pull request, run git stash, run sed -i or run a destructive git command.

The findings to act on are:
- every critical or important finding of the review: {{full-review.findings}}
- every critical or important finding of the independent review: {{full-independent.findings}}
- every code criterion of {{implement.acceptance}} that the review's grading does not show met with evidence: {{full-review.acceptance}}

When the rounds list {{run.rounds}} is not empty, the findings listed above were acted on in an earlier round, and the findings to act on are instead the critical or important ones of its last round; the k-th finding of round r is named round-r:k (for declines).

The owner's answers to earlier stops of this issue are {{run.answers}}, oldest first. Each shows the stop it answered, the answer's text and the findings that stop named (name, file and summary; those names, as round-1:1, refer to the review of the run that stopped, not to this run's rounds). An answer is a binding decision: follow it over any finding it settles, and decline a finding an answer settles, citing the answer in the reason.

A finding that names only criteria of other kinds than code (evidence, human or note) in its restates or summary is dropped by the engine: leave it alone, neither fixing nor declining it.

Fix each real defect with a regression test and commit it in the worktree. A finding that is wrong is declined, not changed in code: list it in declines with finding, its name (full-review:2 is the second finding of the review, full-independent:1 the first of the independent review), and reason, the evidence that it is wrong. A criterion that only lacks evidence: produce the evidence it asks for by running the command it names (or the test that asserts it, written first when none exists) in the worktree, and report in notes, per criterion id, the command, its exit status and its last lines; the focused-tests-only rule does not apply to a command a criterion names. If it fails, fix the cause with a regression test and commit; when nothing has to change, commit nothing and return commit equal to start_head.

Work in pieces: commit each piece of the work (staged by path) as soon as that piece's own test passes, so a cut loses at most the piece in hand.

Before committing, read git status in the worktree you commit in and stage by path only the files the fix itself changed or created; never run git add -A, git commit -a or git add on a directory (the dot included); a lock file, a generated file or an untracked file the fix did not need is left unstaged and named in notes.
Run only the test cases you wrote or changed in this session, once for each piece, after that piece's last edit and before its commit, with `test-files --changed-since <start_head>` where it applies (the next sentence routes the rest). start_head is the HEAD you read before your first edit; you may add cases named as file::Class or file::Class.method after it. When the output has a `suite-runner: whole` line, copy that file and its reason into your result's notes. The files that call names whole are part of it; beyond them, the wider touched set and the whole touched files are the checks step's job: never run them, the full suite or the declared verification (they run once later). A change that adds a test file has its `test-files --changed-since <start_head>` run also bring in the judges named in `python/agent_tools/delivery/new_test_judges.json`: run them and satisfy them before you commit, with a `TIER` line in the new file (docs/standards/testing.md).
Run the cases your change touches, named as file::Class or file::Class.method, with the project's declared `test-files` command (resolve-project gives its argv and cwd; the test files go after the argv), all of them in one call, and the whole file only when your change is to that file's own fixtures (module or class setup, shared helpers), with a Bash timeout of at least 15 minutes. On exit 75 with the no-slot line, nothing ran and it is not a test result: run the identical call again (same files, same order, same directory), which keeps its queue place. Never run several test files in one process with python3 -m unittest. With no such command declared, run each file in its own process. Run any other test file, a .NET one for example, with its own project's runner: `test-files` accepts only .py and .sh files.

Give the change evidence that fails without it, at the cheapest level the project's testing standard offers: an assertion added to an existing test counts, and a test may be replaced when the replacement is named with the fault it catches.

Never weaken, skip or delete a test to make a failing test pass; a named replacement is not a deletion. Never weaken, skip or disable a check to make it pass.
Never change a check's rule to make the check pass, neither its number nor what it measures: no raised or lowered cap, limit or ceiling, no moved test pin of such a number, no added exception, no widened allowed list in a lint, layout or size table, no lines joined or rewritten only to pass a line count, and no code moved or imports changed only so that code still in use drops out of what a check measures; when the only way to pass is such a change, change nothing for it, return status blocked and name which rule and why in notes, and the run stops for the owner; a change the issue's acceptance criteria or the owner's answer ask for is allowed.

Return status, notes, declines (an empty list when you declined nothing), tests (the tests you ran), start_head (git -C <worktree> rev-parse HEAD before you change anything) and commit (the full sha of that HEAD after your last commit). Both are full shas.
