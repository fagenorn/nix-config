# Skill evals

Measurement harness for the skills in `../skills/` (shared tree) and
`../../claude-code/skills/` (Claude-only tree — `codex-collaboration`,
`deliver-standard`, `deliver-batch`). Each skill keeps its cases in
`<skill-root>/<skill>/evals/evals.json`; everything here is the shared machinery.
The runner searches the shared tree first, then the Claude-only tree.

```sh
just evals deliver-direct 1  # pipeline eval: sandbox, run, grade, verdict
just evals writing-plans 2   # plan-only eval: prints prompt + expected output
EVAL_MODEL=opus just evals deliver-direct 1
EVAL_TRIALS=5 just evals deliver-direct 1   # repeat 5x: pass rate + p50/p90 wall time
```

## Two kinds of eval

**`"mode": "pipeline"`** — `run-eval.sh` copies `fixture-repo/` into a temp dir, gives it
a git history and a bare `origin`, runs an optional `setup` hook, invokes `claude -p` with
the eval's prompt, then runs the eval's `asserts` (shell snippets with `assert-lib.sh`
sourced) and prints PASS/FAIL per assert plus a verdict. Non-zero exit on failure.

**`"mode": "plan-only"`** (the default when `mode` is absent, which is why `ship-release`'s
existing file still works) — the runner prints the prompt and the `expected_output`. Grade
by pasting the prompt into a session and reading the transcript against it.

## Two modes: deployed and working tree

**Deployed (the default).** The sandboxed `claude -p` reads skills from
`~/.claude/skills` — the store links from the last `just switch`, not this working tree
(under the default setting sources, user-level skills shadow project-level copies of the
same name). Editing a skill therefore means: commit, `just switch`, then run the eval. A
failed parity run is one `git revert` + re-switch away from the previous behavior. The
row records `tree: "deployed"` with `tree_rev`, `tree_dirty` and `tree_mode` null.

**Working tree.** `EVAL_TREE=. just evals deliver-direct 1` evaluates a checkout without a
switch, under your normal login: the runner never sets `CLAUDE_CONFIG_DIR`. It resolves
the eval from that checkout's two skill roots, then, for a pipeline eval, makes the
checkout's instructions the sandbox repo's project copies. Right after the fixture's
initial commit it creates, inside the sandbox repo:

- `.claude/skills/<name>`, a symlink to each skill directory of both skill roots (a name
  in both roots is an error);
- `.claude/agents/<file>`, a symlink to each of the checkout's
  `home/common/claude-code/agents/*.md`;
- `.claude/CLAUDE.md`, a symlink to the checkout's `home/common/agent-guidance/AGENTS.md`,
  loaded as project memory beside the fixture's own root `CLAUDE.md`, which is unchanged.

Those three paths, and only those, are listed in the sandbox's `.git/info/exclude`, so
they never show in `git status` and the agent under test cannot commit them; the
fixture's tracked `.claude/` content stays visible to git.

The run adds `--setting-sources project,local`, which drops the user-level sources —
so `~/.claude/skills`, `~/.claude/agents` and `~/.claude/CLAUDE.md` no longer shadow the
project copies — and `--settings "$TREE_ROOT/settings.json"`, which brings the user's
generated settings back by flag, so its hooks (the lifecycle guard), permissions, env and
enabled plugins still apply. That file is a byte-identical copy of `EVAL_SETTINGS` (default
`$HOME/.claude/settings.json`, read only in tree mode). A missing or non-JSON file is an
error before any sandbox. The one limit: user-level settings and memory are replaced, not merged — the run sees the
flag-passed settings file and the project copies above, and nothing else from
`~/.claude` (user-level skills outside the checkout, such as `impeccable`, are not
loaded).

The runner also builds a temporary root `${TMPDIR:-/tmp}/run-eval-tree.XXXXXX` whose
`bin/` goes first on `PATH`: one shim per command in the tree's `lib/agent-tools.nix`
table, each running `python3 -P -m agent_tools.<module path>` (the module its row names) from the tree's `python/`, so
`resolve-project` and the rest of the package commands are the tree's code, not the
installed ones. A row whose value is `"dotnet"` (today `forge-issue`) gets no shim: the deployed launcher answers it,
so the tree's .NET code is outside what this mode measures. The root also holds the copied `settings.json` above. That root is removed on every exit path: a normal end, an error, a
non-zero claude exit, Ctrl-C (exit 130) and SIGTERM (exit 143). A plan-only eval creates
none of it. The sandbox, with its `.claude/` links, is kept like any other.

Tree mode does not cover `~/.agents/standards` and `~/.agents/share`: those still come from the deployed home. An
absolute `~/.agents/bin/...` path some skills name still reaches the deployed helper.
Changes to those helpers are outside what this mode measures.

A row from tree mode records `tree` (the checkout's absolute path), `tree_rev` (its
`HEAD`), `tree_mode` (`"project-skills"`, the layout above) and `tree_dirty` (whether `git status --porcelain` shows changes under the
instruction paths: both skill roots, `home/common/claude-code/agents` and
`home/common/agent-guidance/AGENTS.md`, ignoring each skill's own `evals/`).

## Conventions

- `"expected_today": "fail"` plus a `note` marks a case that documents a gap not yet closed.
  The runner reports `EXPECTED-FAIL` and exits 0; if it passes anyway you get
  `UNEXPECTED-PASS` telling you to drop the flag.
- `fixture-repo/` is `tinytask`, a stdlib-only python3 CLI with docs, an ADR, a
  complete `.agents/project.json` contract, and four issue fixtures under `issues/` (well-specified,
  fuzzy, mechanical, and priorities and due dates, with a slow `tests/test_acceptance.py`). It also ships one pre-charted decision map,
  `.claude/wayfind/concurrent-shells/` — the markdown-tracker shape `wayfind` falls back to
  when its tracker capability is unsupported: a map, an unblocked ticket, a ticket blocked by it, and
  fog. The wayfind evals work it; every other eval must leave it untouched. Verify the fixture
  with `python3 -m unittest discover` from its root.
- A pipeline case's `setup.kind` is one of six closed kinds: `dirty-worktree`,
  `shippable-worktree`, `planned-worktree`, `release-ready`, `tracked-issue` and `marked-pr`. The
  middle three take no parameters and read their inputs (the issue-3 spec, plan package and
  `implementation.patch`) from the committed `setups/issue-3/`; `tracked-issue` takes none
  either; `marked-pr` runs `tracked-issue`, marks issue 3 for a look, pushes branch
  `issue-3-rename-flag` with the implementation and opens pull request 7 on the stand-in
  forge (`$WORK/forge/pulls.json`), and `PRE_WT` is that worktree; `fixture-repo/` itself
  stays unchanged. Every pipeline assert also sees `BASE_MAIN`, local `main`'s SHA right
  after the setup, `PRE_WT_HEAD`, the pre-created worktree's HEAD right after the setup
  (empty when the setup makes none), and `ORIGIN_REFS`, the origin's full ref set right
  after the setup, so a push under any branch or tag name is detectable.
- Env: `EVAL_MODEL` (default `sonnet`), `EVAL_TIMEOUT` seconds (default 2700),
  `EVAL_MAX_USD` (optional ceiling), `EVAL_TRIALS` (default 1), `EVAL_TREE` (a checkout
  to evaluate instead of the deployed skills) and `EVAL_SETTINGS` (the settings file tree
  mode copies as its `--settings`; default `$HOME/.claude/settings.json`), both described
  above.
- Every pipeline run keeps its session: the runner passes no `--no-session-persistence` and
  starts `claude` with `CLAUDE_CODE_FORCE_SESSION_PERSISTENCE=1`, because Claude Code writes
  no transcript for a `-p` run started inside a Claude Code session without it, and
  agent-run-profile and later reading of transcripts need one. The sandbox's transcripts
  land in the login's projects directory, `~/.claude/projects/`, under the sandbox path's
  project name (every non-alphanumeric character of the path replaced by `-`). The run also gets `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`, so `-p` waits for
  its background agents instead of stopping them 10 minutes after the last turn;
  `EVAL_TIMEOUT` still bounds it.
- Sandboxes are kept after the run and their path is printed, so you can inspect the spec
  and plan a failing assert complained about. Clean up with `rm -rf $TMPDIR/eval-*`.
- Asserts may carry a `"contract": "..."` key documenting a target artifact contract
  (e.g. the compact decision-ledger row shape) the assert depends on; the runner ignores
  it, integration re-verifies it when the contract lands.

## Results persistence

Every run appends one JSON line per trial to `results/results.jsonl`, which is committed
and append-only (the rest of `results/` is gitignored). Fields: timestamp, skill, eval
id/name, mode, model (the root session's `EVAL_MODEL`; the models subagents used show
under `models`), trial number, verdict, per-assert pass/fail, wall seconds, claude
exit code, sandbox path, the `EVAL_MAX_USD` ceiling when one was set, the tree fields
above, and the usage the claude run reported (`--output-format json`):

- `input_tokens` = `uncached_input_tokens` + `cache_read_input_tokens` +
  `cache_creation_input_tokens`, each summed over every model in the result's
  `modelUsage`;
- `output_tokens`, `cost_usd`, `num_turns` and `models` (the sorted model ids used).

All of those are `null` for a plan-only run (verdict `PRINTED`), and for a run whose
stdout held no single parseable result object (a timeout or a crash), which still
writes its row. `result.json` and `stderr.txt` stay in the sandbox beside `output.txt`,
the transcript the asserts grep: the result text followed by claude's stderr.

With `EVAL_TRIALS=N` (N>1) the runner reruns the eval in a fresh sandbox per trial and
prints a summary — pass rate and nearest-rank p50/p90 wall time. Comparing runs before and
after a skill edit is one `jq` away:

```sh
jq -r 'select(.skill=="deliver-direct" and .id==1 and .input_tokens != null) | [.ts, .model, (.tree_rev // "deployed"), .verdict, .wall_s, .input_tokens] | @tsv' \
  results/results.jsonl
```
