# Active Decisions — nix-config

High-level index of standing architectural choices in this repository. Detailed area glossaries and per-area ADRs live under [docs/areas/](../areas/) and are routed via [docs/CONTEXT-MAP.md](../CONTEXT-MAP.md).

## Agent Surface & Standards
- **Single entry point (`AGENTS.md`):** Root `AGENTS.md` (<100 lines) is the sole instruction entry point for Claude Code, Antigravity (`agy`), Codex, and Cursor. No `CLAUDE.md`, `.claude/`, or `.superpowers/` duplicates.
- **Three-layer engineering standards:** Layer 0 (`home/common/agent-skills/standards/the-bar.md`) and Layer 1 (`home/common/agent-skills/standards/stacks/*.md`) are installed globally to `~/.agents/standards/`; Layer 2 project deltas live in [docs/standards/](../standards/README.md).
- **Lean global skills:** `home/common/agent-skills/skills/` retains timeless engineering craft skills (`codebase-design`, `prototype`); legacy Claude-era issue/manager workflow skills are retired in `home/common/agent-skills/default.nix`.
- **Swarm (`workbench/`):** Model-agnostic, SQLite-first parallel agent console packaged via `lib/workbench.nix` (`nix eval --raw .#packages.aarch64-darwin.workbench.drvPath`), verified via `just swarm-test`.

## Nix & Platform Architecture
- **Flake & module layering:** See [docs/guides/architecture.md](architecture.md) for host composition (`mkDarwin` / `mkNixos`), `home/` layering, and `lib/` helpers.
- **CI & branch protection:** `.github/branch-protection.json` governs required checks on `main` (`Nix Eval`, `Agent Workflow Tests`, `Agent Workflow Tests .NET`, `Conformance`, `.NET Solution`); darwin builds (`mbp`, `eleven-m5`) remain local verification responsibilities (`just build`).
- **Area ADRs:**
  - `docs/areas/claims/adr/` — forge claims & land lock
  - `docs/areas/console/adr/` — console state, sessions, and owner flows
  - `docs/areas/delivery/adr/` — delivery engine, slots, and verification tiers
  - `docs/areas/guard/adr/` — Claude Code lifecycle guard policy
  - `docs/areas/hosts/adr/` — host profiles, accounts, and memory budgets
  - `docs/areas/system/adr/` — cross-area system decisions
