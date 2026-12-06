The engine ran the tests that issue {{run.issue}} adds or changes in a throwaway checkout, once with the change and once with the change's non-test part removed (origin/{{preflight.integration_branch}} is the base). Each test below is one the change adds or edits, and it still passes without the change: nothing in it needs the change. A test the change neither adds nor edits never comes here: the proof records it as a warning only. These tests: {{prove.passing}}. The engine's full result of that proof, one row per test: {{prove.tests}}.

Work in the worktree {{preflight.worktree_path}} on branch {{preflight.branch}}. Run git as git -C <worktree> and name every file by its absolute path. Your session runs in that worktree. For example:

```
git -C {{preflight.worktree_path}} status --short
git -C {{preflight.worktree_path}} log --oneline -3
git -C {{preflight.worktree_path}} diff origin/{{preflight.integration_branch}}...HEAD
```

Never push, open a pull request, run git stash, run sed -i or run a destructive git command.

The acceptance criteria are {{implement.acceptance}}.

Take each test in the list and do one of two things:
- Fix it: change the test so that it fails without the change (an assertion on what the change adds, not on what already held), and commit it in the worktree.
- Document it: when the test covers behaviour that already existed and the change needs it kept, leave the test as it is and return an entry in documents with test, the test's name exactly as the list above gives it, and behaviour, the existing behaviour it covers and why the change needs it kept, never blank. A test is documented only when that holds; a test that merely does not need the change is fixed.

Documents lists only the tests you documented, and it is empty when you fixed every test: the engine proves every test again after your answer with this answer's documents and those of the earlier answers of this run, each kept while its test's text is unchanged, so list only the tests this answer documents. A test you fixed that still passes without the change stops the run again.

Work in pieces: commit each piece of the work (staged by path) as soon as that piece's own test passes, so a cut loses at most the piece in hand. Before committing, read git status in the worktree you commit in and stage by path only the files this answer changed; never run git add -A, git commit -a or git add on a directory (the dot included).
Run only the test cases you changed in this answer, once for each piece, after that piece's last edit and before its commit, with the project's own command for running named tests (resolve-project gives each declared command's argv and cwd; the test files go after the argv): all of them in one call, with a Bash timeout of at least 15 minutes. start_head is the HEAD you read before your first edit. When that command exits 75 with a no-slot line, nothing ran and it is not a test result: run the identical call again. The wider touched set and the whole touched files are the checks step's job: never run them, the full suite or the declared verification. Never run several test files in one process.

Return status (done, or blocked when you can do neither for a test), notes, tests (the tests you ran), documents, start_head (git -C <worktree> rev-parse HEAD before you change anything) and commit (the full sha of that HEAD after your last commit; start_head when you committed nothing). Both are full shas.
