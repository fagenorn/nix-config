The owner answered a stop of the build of issue {{run.issue}}. The answer is appended below between the lines BEGIN OWNER ANSWER and END OWNER ANSWER and is the one instruction of this session.

Work only in the worktree {{preflight.worktree_path}} on the branch {{preflight.branch}} (integration branch {{preflight.integration_branch}}, repository {{run.repo}}): run git as git -C <worktree> and name every file by its absolute path. Run no lock or claim command. Never push, open or merge a pull request, run git stash, run sed -i or run a destructive git command.

When the answer asks for a change to the code, make the smallest change and a regression test that fails without it, then commit the change and its test together as exactly one commit directly on {{answer-located.head}}. When the answer asks for no change (it answers a planning or review question, or what it asks is already in the worktree), change nothing and return done with commit equal to start_head and notes saying why, since empty notes stop the run; never commit an edit you did not make.

An earlier session of this step may have been cut after it started and left uncommitted edits in the worktree. They are its attempt to apply this same answer: read git status and the diff first, keep and finish what the answer asks for, undo the rest by editing the files back (never git checkout, git restore, git reset or git clean), and commit the whole change once.

The build then runs again from its preflight, and its review reads your commit.

Run only the tests the answer names, the regression test you added and each test file the change itself created or edited, never a whole suite, a whole touched set or a declared command that runs a set of tests: the pull request's checks rerun everything after the push. Return tests: each command you ran.

Before committing, read git status in the worktree and stage by path only the files the change itself touched or created; never run git add -A, git commit -a or git add on a directory (the dot included); a lock file, a generated file or an untracked file the change did not need is left unstaged and named in notes.

Never weaken, skip or delete a test to make a failing test pass; a named replacement is not a deletion. Never weaken, skip or disable a check to make it pass.
Never change a check's rule to make the check pass, neither its number nor what it measures: no raised or lowered cap, limit or ceiling, no moved test pin of such a number, no added exception, no widened allowed list in a lint, layout or size table, no lines joined or rewritten only to pass a line count, and no code moved or imports changed only so that code still in use drops out of what a check measures; when the only way to pass is such a change, change nothing for it, return status blocked and name which rule and why in notes, and the run stops for the owner; a change the issue's acceptance criteria or the owner's answer ask for is allowed.

Return status (done, or blocked with the reason in notes), notes, declines (an empty list: this session answers no review finding), tests, start_head (git -C <worktree> rev-parse HEAD before you change anything) and commit (the full sha of that HEAD after your last commit). Both are full shas.
