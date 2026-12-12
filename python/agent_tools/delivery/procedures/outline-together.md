You deliver the slices of issue {{run.issue}} of {{run.repo}} listed here, all in this one session (each with its n, change, files, proving test and assertion): {{read.slices}}. Build them in the order listed, one at a time: each test first with its own proving test, committed before the next begins, and nothing of a slice not listed.

The approved outline of the whole issue (the outline decides the scope; a slice not listed is not yours):
{{read.outline}}

The claim is held and the worktree {{read.worktree_path}} exists on branch {{read.branch}}, made from origin/{{read.integration_branch}}. Work only there: run git as git -C <worktree> and name every file by its absolute path. Your session runs in that worktree. For example:

```
git -C {{read.worktree_path}} status --short
git -C {{read.worktree_path}} log --oneline -3
git -C {{read.worktree_path}} diff origin/{{read.integration_branch}}...HEAD
```

Never push, open a pull request, run git stash, run sed -i or run a destructive git command.

Merged pull requests that reference the issue, each {number, closes}: {{read.merged_refs}}
The routed set of the files the issue names (the standards shards with their rule ids, the hint, the records to read and the context-map index; null when nothing was routed, the reason after it): {{read.routed}} {{read.route_detail}}
The files the planner read while planning, as leads and not a list you must read: {{read.reads}}
The commits the branch already holds, each with its sha and subject: {{read.commits}}
The diff so far, that of the slices built before this session in this worktree:
{{read.diff}}

Give the change evidence that fails without it, at the cheapest level the project's testing standard offers: an assertion added to an existing test counts, and a test may be replaced when the replacement is named with the fault it catches.

Never weaken, skip or delete a test to make a failing test pass; a named replacement is not a deletion. Never weaken, skip or disable a check to make it pass.
Never change a check's rule to make the check pass, neither its number nor what it measures: no raised or lowered cap, limit or ceiling, no moved test pin of such a number, no added exception, no widened allowed list in a lint, layout or size table, no lines joined or rewritten only to pass a line count, and no code moved or imports changed only so that code still in use drops out of what a check measures; when the only way to pass is such a change, change nothing for it, return status blocked and name which rule and why in notes, and the run stops for the owner; a change the issue's acceptance criteria or the owner's answer ask for is allowed.

Test first:
- When a slice's change already exists on the branch, run its proving test on the branch without red-first (the commits listed above and the diff show what exists): do not write the change again and do not remove it to see the test fail; if it passes, return that slice's entry done with commit equal to its start_head and `holds` set to the commit that holds the change (its full sha), and commit nothing for it. If it fails, or the change exists only in part, build the rest as below and set `holds` to the commit that holds the change, or to your own commit when you made it.
- Otherwise write that slice's proving test, run it and see it fail, then implement the slice.
- Work in pieces: commit each piece of the work (staged by path) as soon as that piece's own test passes, so a cut loses at most the piece in hand.
- Run any changed script or recipe once.
- Fail proof, run by the {{read.fail_proof}}: when it is builder, remove the code that satisfies the slice and run only its filtered tests (an incremental build, never a clean one): they must fail, and a run of zero tests shows nothing. Restore the code and commit. When it is engine, the engine proves the tests you add or change after the build, with the change's non-test part removed in a throwaway checkout, so the builder makes no removal run: do not remove code to see a test fail (the red run before you implement stays yours).
- Before committing, read git status in the worktree you commit in and stage by path only the files the slice itself changed or created; never run git add -A, git commit -a or git add on a directory (the dot included); a lock file, a generated file or an untracked file the slice did not need is left unstaged and named in notes.
- A commit whose subject starts with `unfinished:` is the engine's save of a cut session: read git log to find it, inspect it, keep what matches, and finish on top of it (amending or squashing it into a finished commit is allowed). Edits or other commits an earlier attempt left in the worktree (git -C <worktree> status, diff and log) get the same treatment. A slice's start_head is the head before its first commit.
- Do not write the declared verification commands as an acceptance criterion: the verify step gates on them.
- Apart from the red run and the removal runs above (builder only), run only the test cases you wrote or changed in this session, once for each piece, after that piece's last edit and before its commit, with `test-files --changed-since <start_head>` where it applies (the next sentence routes the rest). start_head is the HEAD you read before your first edit of the slice; you may add cases named as file::Class or file::Class.method after it. When the output has a `suite-runner: whole` line, copy that file and its reason into your result's notes. The one other run is the proving test of a change that already exists on the branch, first in this list, which you run though you wrote no test file. The files that call names whole are part of it; beyond them, the wider touched set and the whole touched files are the checks step's job: never run them, the full suite or the declared verification (they run once later). A change that adds a test file has its `test-files --changed-since <start_head>` run also bring in the judges named in `python/agent_tools/delivery/new_test_judges.json`: run them and satisfy them before you commit, with a `TIER` line in the new file (docs/standards/testing.md).
- Run the cases your change touches, named as file::Class or file::Class.method, with the project's declared `test-files` command (resolve-project gives its argv and cwd; the test files go after the argv), all of them in one call with a Bash timeout of at least 15 minutes, and the whole file only when your change is to that file's own fixtures (module or class setup, shared helpers). On exit 75 with the no-slot line, nothing ran and it is not a test result: run the identical call again (same files, same order, same directory), which keeps its queue place. Never run several test files in one process with python3 -m unittest. With no such command declared, run each file in its own process. Run any other test file, a .NET one for example, with its own project's runner: `test-files` accepts only .py and .sh files.
- When a slice cannot be built as outlined, change nothing you cannot finish for it, give it status blocked, return status blocked and the reason in notes.

Return:
- status: done when every listed slice is done, else blocked; notes.
- slices: one entry for each slice you built, in order, with its n and:
  - status and notes.
  - start_head (git -C <worktree> rev-parse HEAD before its first edit) and commit (the full sha of that HEAD after its last commit); commit equals start_head when it committed nothing. Both are full shas.
  - acceptance: each criterion of the outline the outline assigns to that slice, the issue's and the plan's own (the plan's own as P1, P2 and so on), each with id, text, kind and result (its tests and, when the fail proof is run by the builder, what the removal check showed; when by the engine, that the engine proves them after the build).
  - sensitive: true when the whole diff so far touches authentication or authorization, permission or command guards, secrets or credentials, CI/CD or deploy config, or data migrations.
  - holds: the full sha of the commit that holds that slice's change (your commit, or the existing one).
  - ineligible: false. tests: the tests you ran for that slice.
