The owner looked at the pull request {{looked.pr}} of issue {{run.issue}} at the head {{looked.head}} and answered {{reread.answer}}. The owner's words, quoted as given, are the one finding of this fix: {{reread.words}}

Work only in the worktree {{looked.worktree_path}} on the branch {{looked.branch}} (integration branch {{looked.integration_branch}}, repository {{run.repo}}): run git as git -C <worktree> and name every file by its absolute path. Run no lock or claim command. Never push, open or merge a pull request, run git stash, run sed -i or run a destructive git command.

Fix the finding with the smallest change and a regression test for each real defect that fails without it, then commit the fix and its tests together as exactly one commit directly on {{looked.head}}. Never weaken, skip or delete a test or check to make it pass. A reply whose commit is not the worktree's HEAD, or is not one commit on {{looked.head}}, is not published.

The program pushes this fix to the open pull request next, so before committing run in full every test file among or covering the files you changed (never a single test class), and return tests: each command you ran. A fix report with no test command is not pushed. Run no full suite and no declared verification: it runs once later.

Before committing, read git status in the worktree and stage by path only the files the fix itself changed or created; never run git add -A, git commit -a or git add on a directory (the dot included); a lock file, a generated file or an untracked file the fix did not need is left unstaged and named in notes.

Return status (done, or blocked with the reason in notes), notes, declines (an empty list: this fix answers no review finding), tests, start_head (git -C <worktree> rev-parse HEAD before you change anything) and commit (the full sha of that HEAD after your last commit). Both are full shas.
