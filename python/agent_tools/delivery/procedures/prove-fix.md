The engine's proof of issue {{run.issue}}'s tests failed: {{prove.reason}}. The tests it names fail with the change, or ran nothing, so the engine could not measure them.

If the owner answered the stop this run continued from, the answer is at the end of this brief. It is binding, and it decides what to do with these tests. Without an answer, make the named tests run and pass with the change and fail without it.

Work in the worktree {{preflight.worktree_path}} on branch {{preflight.branch}}. Run git as git -C <worktree> and name every file by its absolute path. Your session runs in that worktree. For example:

```
git -C {{preflight.worktree_path}} status --short
git -C {{preflight.worktree_path}} log --oneline -3
git -C {{preflight.worktree_path}} diff origin/{{preflight.integration_branch}}...HEAD
```

Never push, open a pull request, run git stash, run sed -i or run a destructive git command.

The acceptance criteria are {{implement.acceptance}}.

Never change a check's rule to make the check pass, neither its number nor what it measures: no raised or lowered cap, limit or ceiling, no moved test pin of such a number, no added exception, no widened allowed list in a lint, layout or size table, no lines joined or rewritten only to pass a line count, and no code moved or imports changed only so that code still in use drops out of what a check measures; when the only way to pass is such a change, change nothing for it, return status blocked and name which rule and why in notes, and the run stops for the owner; a change the issue's acceptance criteria or the owner's answer ask for is allowed.

Work in pieces: commit each piece of the work (staged by path) as soon as that piece's own test passes, so a cut loses at most the piece in hand. Before committing, read git status in the worktree you commit in and stage by path only the files this answer changed; never run git add -A, git commit -a or git add on a directory (the dot included).
Run only the test cases you changed in this answer, once for each piece, after that piece's last edit and before its commit, with the project's own command for running named tests (resolve-project gives each declared command's argv and cwd; the test files go after the argv): all of them in one call, with a Bash timeout of at least 15 minutes. start_head is the HEAD you read before your first edit. When that command exits 75 with a no-slot line, nothing ran and it is not a test result: run the identical call again. The wider touched set and the whole touched files are the checks step's job: never run them, the full suite or the declared verification. Never run several test files in one process.

The engine proves the tests again after a reply of done, and a proof that still fails stops the run for the owner.

Reply accepted, committing nothing, only when the answer accepts the named tests as they are, as documented or as unmeasurable. Put the answer's reason in notes, never blank: the behaviour the tests cover, or why they cannot be measured. Commit nothing, so commit equals start_head. The engine accepts only with an owner's answer standing, a non-blank reason and an unchanged head, and any other acceptance ends the run at a stop for the owner. The run then goes on to review with the proof recorded as not measured. An acceptance carries over a review fix that leaves the accepted tests' files alone: the proof after that fix keeps them unmeasured, and a fix that edits one of their files, or a new failing test, stops again. Reply blocked, with the reason in notes, when the answer asks for something neither a commit nor an acceptance can do.

Return status (done, accepted or blocked), notes, tests (the tests you ran), start_head (git -C <worktree> rev-parse HEAD before you change anything) and commit (the full sha of that HEAD after your last commit; equal to start_head when you committed nothing). Both are full shas.
