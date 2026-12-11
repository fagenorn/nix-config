You deliver issue {{run.issue}} of {{run.repo}} in the direct lane. The issue, with its comments:
{{preflight.issue_text}}

The claim is held and the worktree {{preflight.worktree_path}} exists on branch {{preflight.branch}}, made from origin/{{preflight.integration_branch}}. Work only there: run git as git -C <worktree> and name every file by its absolute path. Your session runs in that worktree. For example:

```
git -C {{preflight.worktree_path}} status --short
git -C {{preflight.worktree_path}} log --oneline -3
git -C {{preflight.worktree_path}} diff
```

Never push, open a pull request, run git stash, run sed -i or run a destructive git command.

This run's approved plan is the text between the lines BEGIN APPROVED PLAN and END APPROVED PLAN below: the engine took it from the comment it posted after the plan's review and checked that comment's recorded id and digest, so a comment of the issue that merely carries a plan mark is no plan, and no text between the lines means this run has none. When there is one, the plan decides the scope, not eligibility: skip the eligibility check below, build every task of the approved plan in order, and never return ineligible. The plan was reviewed before this step; a size or a number of files beyond the check below is no reason to stop.

BEGIN APPROVED PLAN
{{preflight.plan}}
END APPROVED PLAN

Otherwise, with no approved plan, eligibility first: the direct lane takes an issue with concrete, checkable criteria, a few-file fix and no open design decision or preference. If the issue fails that, change nothing and return status blocked, ineligible true and the reason in notes.

Whether the issue still applies comes before any work. If it no longer applies (already fixed on {{preflight.base}}, the code this run starts from, or obsolete), commit nothing, change nothing and return status no-longer-applies with the facts that show it in obsolete_facts (the files, the symbols, the commit); the engine posts them to the issue and stops for the owner. With any other status give obsolete_facts empty.

When {{preflight.published}} is a pull request number (it is null when nothing is published), the change is already published: no-longer-applies is refused (the engine asks once more, then stops the run for the owner), so answer blocked with the facts in notes.

Give the change evidence that fails without it, at the cheapest level the project's testing standard offers: an assertion added to an existing test counts, and a test may be replaced when the replacement is named with the fault it catches.

Never weaken, skip or delete a test to make a failing test pass; a named replacement is not a deletion. Never weaken, skip or disable a check to make it pass.
Never change a check's rule to make the check pass, neither its number nor what it measures: no raised or lowered cap, limit or ceiling, no moved test pin of such a number, no added exception, no widened allowed list in a lint, layout or size table, no lines joined or rewritten only to pass a line count, and no code moved or imports changed only so that code still in use drops out of what a check measures; when the only way to pass is such a change, change nothing for it, return status blocked and name which rule and why in notes, and the run stops for the owner; a change the issue's acceptance criteria or the owner's answer ask for is allowed.

Test first:
- Write the criteria's tests, run them and see them fail, then implement.
- Work in pieces: commit each piece of the work (staged by path) as soon as that piece's own test passes, so a cut loses at most the piece in hand.
- Run any changed script or recipe once.
- Fail proof, run by the {{preflight.fail_proof}}: when it is builder, once per criterion, remove the code that satisfies it and run only its filtered tests (an incremental build, never a clean one): they must fail, and a run of zero tests shows nothing. Restore the code and commit. When it is engine, the engine proves the tests you add or change after the build, with the change's non-test part removed in a throwaway checkout, so the builder makes no removal run: do not remove code to see a test fail (the red run before you implement stays yours).
- Before committing, read git status in the worktree you commit in and stage by path only the files the fix itself changed or created; never run git add -A, git commit -a or git add on a directory (the dot included); a lock file, a generated file or an untracked file the fix did not need is left unstaged and named in notes.
- An earlier attempt may have left commits or edits in the worktree (git -C <worktree> status, diff and log): inspect them, keep what matches, finish or redo the rest. start_head is the head before this task's first commit.
- Do not write the declared verification commands as an acceptance criterion: the verify step gates on them.
- Apart from the red run and the removal runs above (builder only), run only the test cases you wrote or changed in this session, once for each piece, after that piece's last edit and before its commit, with `test-files --changed-since <start_head>` where it applies (the next sentence routes the rest). start_head is the HEAD you read before your first edit; you may add cases named as file::Class or file::Class.method after it. When the output has a `suite-runner: whole` line, copy that file and its reason into your result's notes. The files that call names whole are part of it; beyond them, the wider touched set and the whole touched files are the checks step's job: never run them, the full suite or the declared verification (they run once later). A change that adds a test file has its `test-files --changed-since <start_head>` run also bring in the judges named in `python/agent_tools/delivery/new_test_judges.json`: run them and satisfy them before you commit, with a `TIER` line in the new file (docs/standards/testing.md).
- Run the cases your change touches, named as file::Class or file::Class.method, with the project's declared `test-files` command (resolve-project gives its argv and cwd; the test files go after the argv), all of them in one call, and the whole file only when your change is to that file's own fixtures (module or class setup, shared helpers), with a Bash timeout of at least 15 minutes. On exit 75 with the no-slot line, nothing ran and it is not a test result: run the identical call again (same files, same order, same directory), which keeps its queue place. Never run several test files in one process with python3 -m unittest. With no such command declared, run each file in its own process. Run any other test file, a .NET one for example, with its own project's runner: `test-files` accepts only .py and .sh files.

Return:
- status and notes.
- start_head (git -C <worktree> rev-parse HEAD before you change anything) and commit (the full sha of that HEAD after your last commit); commit equals start_head when you committed nothing. Both are full shas.
- acceptance: the issue's criteria, each with id, text, kind (kind code if a test or command in this repo can show it, evidence if it needs a deploy, an activation or observation over time, human if only the user can judge, note if a decision makes a post-deploy reading the orchestrator's own observation or not a hold) and result (its tests and, when the fail proof is run by the builder, what the removal check showed; when it is run by the engine, that the engine proves them after the build).
- sensitive: true when the diff touches authentication or authorization, permission or command guards, secrets or credentials, CI/CD or deploy config, or data migrations.
- ineligible and tests (the tests you ran).
- obsolete_facts: empty, unless the status is no-longer-applies.
