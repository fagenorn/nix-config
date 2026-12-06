# agent_tools — the agent helper package

Every agent-workflow helper is a module of one standard-library Python package, `agent_tools`; this file is its overview. A command's contract is its module docstring, or for a `"dotnet"` row the head comment of its .NET command class (forge-issue: `dotnet/Claims/ForgeIssueCommand.cs`; forge-claim: `dotnet/Claims/ForgeClaimCommand.cs`; owner-actions: `dotnet/Claims/OwnerActionsCommand.cs`), so read the code's own head, not a copy of it.

## Layout

- `python/agent_tools/` holds the modules in one subpackage per docs area (`claims`, `console`, `delivery`, `guard`, `hosts`, `project_contract`, `release`, `verification`, and `system` for code no area owns) beside the gate-pinned top level (`instruction_load`, `skill_lint`, `agent_model_matrix`, `canonical`), and `python/pyproject.toml` declares the package. The layout rule is [`docs/standards/package-layout.md`](../docs/standards/package-layout.md).
- `lib/agent-tools.nix` builds the platform package (the commands, the standards directory and the manifest, and the .NET `agent-tools` executable that its `"dotnet"` rows run; flake attribute `packages.<system>.agent-platform`) from the package in one Python environment, import-checks every module so that a broken import fails `just build`, and holds the command table. Each command is a module plus one row of that table, and the row is its only install route (ADR-system-002).
- `home/common/agent-tools/default.nix` hands every home configuration the flake's `packages.<system>.agent-platform` as the `agentTools` module argument, which agent-skills, claude-code, console and verify-pending consume; `~/.agents/bin`, `~/.agents/standards` and `~/.agents/share/platform-manifest.json` link into it.
- Each row becomes a `~/.agents/bin/<command>` launcher of the platform package's `bin/<command>`. It unsets the `NIX_PYTHON*` variables and exports `AGENT_PLATFORM_ROOT` and runs `python3 -I -m agent_tools.<area>.<module>` (`agent_tools.<module>` for a top-level module) from the built environment, so nothing on `PYTHONPATH` or in the working directory can shadow the store copy. A `"dotnet"` row's launcher instead unsets every inherited `DOTNET_*`, `COMPlus_*` and `CORECLR_*` variable (the startup hook, GC and JIT library, profiler and dependency variables among them), exports `DOTNET_EnableDiagnostics=0` and `AGENT_PLATFORM_ROOT`, and runs `libexec/agent-platform/agent-tools <command>` as `bash -p -e <script>` (the link is a makeWrapper bash script, whose own shebang shell would read an inherited `BASH_ENV` and import an exported `BASH_FUNC_*` function), so no inherited variable loads code into the runtime or the script.
- The installed-layout check pins the built system closure to one `agent_tools` package build, every launcher to the platform package's `bin/` and one Python environment, and that environment's imports to the closure's package build. `just agent-installed-skill-tests` passes `AGENT_TOOLS_SYSTEM_RESULT` to the check.

## Running a command

- Installed: call the launcher by its command name, for example `forge-issue` or `resolve-project`.
- From source: `PYTHONPATH=python python3 -m agent_tools.<area>.<module>`, or `-m agent_tools.<module>` for a top-level module, from the repository root.
- The `just` recipes that run package code (`agent-workflow-tests`, `agent-run-profile`, `verify` and the others) set `PYTHONPATH` to `python/` themselves.
- A command's contract (arguments, output, exit codes) is its module docstring (for a `"dotnet"` row, the head comment of its command class). Read it with `python3 -m pydoc agent_tools.<area>.<module>` (`agent_tools.<module>` for a top-level module) or from the head of the file.

## Testing

- `just agent-workflow-tests` runs the whole suite, whose members are found by pattern from the tree (a new `tests/test_*.py` needs no line; the recipe's `!` entries are the exceptions), one process per member and, unless `--jobs N` or `SUITE_RUNNER_JOBS` sets the cap, the host declaration's `suite_jobs` (9 on eleven-m5, so its four verify slots start 36 workers on its 36 cores) or else `min(8, CPUs - 2)` at a time. `--jobs 1` runs serially with live output. A member listed in `python/agent_tools/delivery/suite_alone.json` runs after the parallel part with no other member running, in every runner invocation.
- One member: `PYTHONPATH=python python3 -m unittest -v <test file>`, for example `tests/test_docs_tree.py`.
- A test module that runs the account launcher, or code that hands an environment on to it, binds `setUpModule` and `tearDownModule` from `tests/accounts_sandbox.py`. `HOME`, `CLAUDE_ACCOUNTS_DIR` and `CLAUDE_CONFIG_DIR` then point at a temporary directory even when the code under test drops its environment. Every `tests/test_console_*.py` does this. `tests/test_console_accounts_sandbox.py` checks that, and that the real `~/.claude-accounts` stays untouched (#1027). Its detector runs its child with the filesystem read-only under bwrap, and skips where it cannot, unless it is on CI with no accounts directory. A run that changes code to prove a test fails runs with the real accounts directory unreachable: `bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --tmpfs "$HOME/.claude-accounts" --bind "$PWD" "$PWD" --chdir "$PWD" --setenv PYTHONPATH python -- python3 -m unittest -v <test file>`, from the repository root.
- A test that reads a host configuration reads a named part through `tests/host_readings.py`, which evaluates each host once per checkout content and caches the answer under the git directory (`HOST_READINGS_CACHE` overrides); a new attribute is a new part there.
- `just agent-activated-skill-tests` compares the skills activated under `~/.claude/skills` with the skill source; run it after a switch, since `test` does not (#1580).
- `just agent-installed-skill-tests` checks the skill contracts, the launchers, the generated Claude settings and the Claude launchers against what the Nix build installs.
- `just lint` and `just test` are the contract's verification commands (`agent_tools.delivery.verification_command`). `lint` runs agnostic-lint, context-map-lint and skill-lint, and `test` runs `just build` then `just agent-workflow-tests` with `WORKFLOW_POLICY_SURFACE=source`, as CI does, so before activation the skills are checked from source only. Each runs every member and names each one that fails.
- `just build` is the import check for the package and the Nix side.

## Where docs live

- A command's contract is its module docstring.
- A decision is an ADR under `docs/areas/<area>/adr/`, and each area's terms are in its `CONTEXT.md`. [`docs/CONTEXT-MAP.md`](../docs/CONTEXT-MAP.md) is the one place that says which area governs a module.
- A measurement is a comment or attachment on the pull request or issue it proves, and a procedure is a guide under `docs/guides/`.
- [`docs/README.md`](../docs/README.md) routes new knowledge, procedures included.
