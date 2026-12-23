# nix-config

Personal Nix flake managing **nix-darwin** (`mbp`, `eleven-m5`), **NixOS-on-WSL** (`anis-desktop`), **home-manager**, and **Swarm / Workbench** (`workbench/`). Pinned to Nix 25.11 (`stateVersion` 25.05).

## Commands

- Build current host (no activation): `just build` (or `just build <host>`, `just trace` for `--show-trace`, `just nix-eval-fast` for fast Tier-1 eval)
- Switch / activate host config: `just switch`
- Swarm / Workbench tests & UI build: `just swarm-test`, `just swarm-build`, `just swarm`
- Evaluate workbench Nix package: `nix eval --raw .#packages.aarch64-darwin.workbench.drvPath`
- Fast affected-only verification (Two-Tier TIA): `just test-touched`
- Repo lints & agent workflow tests: `just lint`, `just test`, `just conformance`
- Print generated Claude Code settings: `just show-claude-settings`
- Advance all flake inputs: `just update`
- Garbage-collect old generations: `just gc 5`

## Stack

- **System & Home:** Nix flakes, `nix-darwin`, NixOS (WSL), `home-manager`, Homebrew (darwin), `sops-nix` + `age`, Catppuccin (macchiato)
- **Swarm (`workbench/`):** Python 3 (stdlib + SQLite), React + TypeScript + Vite (`workbench/web/`)
- **Agent Platform & Tooling:** `python/agent_tools/`, `dotnet/`, global engineering standards in `home/common/agent-skills/standards/`

## Boundaries

### Always
- Validate `.nix` edits with `just build` (and `nix eval --raw .#packages.aarch64-darwin.workbench.drvPath` when touching `workbench/` or `lib/workbench.nix`) before claiming done.
- Run `just swarm-test` after modifying `workbench/` and write focused behavioral tests for real outcomes.
- Edit shell behavior in `data/zshrc/` fragments (not inline in `.nix` files), and Claude Code settings in `home/common/claude-code/default.nix`.
- Keep this file concise (<100 lines); place deeper conventions in `docs/standards/` and recurring gotchas in `docs/guides/learnings.md`.

### Ask First
- Before running `just switch`, `just update`, `just protect-main` / `just unprotect-main`, or modifying encrypted `secrets/secrets.yaml`.
- Before changing host hardware/runner topology (`hosts/darwin/eleven-m5/`), branch protection (`.github/branch-protection.json`), or retiring installed packages/casks.

### Never
- Never commit secrets, API keys, age private keys, or credentials to git, logs, or PRs.
- Never push directly to `main` (**`.github/branch-protection.json` makes five contexts required on `main`: `Nix Eval`, `Agent Workflow Tests`, `Conformance`, `.NET Solution`, `Agent Workflow Tests .NET`**).
- Never edit `~/.claude/settings.json` directly (it is materialized from `home/common/claude-code/default.nix` on switch).
- Never use `serviceConfig.ProgramArguments` for nix-darwin `launchd` jobs invoking `/nix/store` binaries — use `command`/`script` so launchd waits for the Nix volume.
- Never add `CLAUDE.md`, `.claude/`, or `.superpowers/` duplicates (`AGENTS.md` is the single universal entry point).

## References

- **Engineering bar & stack traps (machine-global):** `~/.agents/standards/the-bar.md` and `~/.agents/standards/stacks/*.md` (source: `home/common/agent-skills/standards/`)
- **Project standards (Layer 2 deltas):** [docs/standards/](docs/standards/README.md)
- **Active architectural decisions:** [docs/guides/active-decisions.md](docs/guides/active-decisions.md) (and area ADRs in [docs/CONTEXT-MAP.md](docs/CONTEXT-MAP.md))
- **Recurring gotchas & platform learnings:** [docs/guides/learnings.md](docs/guides/learnings.md)
- **Flake & module architecture:** [docs/guides/architecture.md](docs/guides/architecture.md)
