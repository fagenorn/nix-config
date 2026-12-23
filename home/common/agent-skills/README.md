# Agent skills & standards

Machine-global engineering standards and lean, reusable craft skills installed via Home Manager (`home/common/agent-skills/default.nix`).

## Layout

| Path | Installed to | Purpose |
|---|---|---|
| `standards/the-bar.md` | `~/.agents/standards/the-bar.md` | Layer 0 — universal engineering bar (quality, security, concurrency, TDD). |
| `standards/stacks/*.md` | `~/.agents/standards/stacks/*.md` | Layer 1 — version-stamped stack trap libraries (`.NET`, `Node`, `Python`, `TypeScript + React`). |
| `skills/` | `~/.claude/skills/<name>/` (via `home/common/claude-code`) | Timeless engineering craft skills (`codebase-design`, `prototype`). |
| `host-declarations/` | `~/.agents/share/host-declaration.json` | Per-host concurrency and verification slot policy. |
| `platform-manifest.json` | `~/.agents/share/platform-manifest.json` | Agent platform schema manifest. |

## Standards precedence

`Direct user instruction > Layer 2 (repo docs/standards/) > Layer 1 (stacks/*.md) > Layer 0 (the-bar.md) > convention`

See [standards/README.md](./standards/README.md) for rule ID conventions and Layer-2 shard authoring.

## Vendored skills

A directory under `skills/` may be a vendored adaptation of an upstream skill. Its upstream `LICENSE` file records the provenance (URL, pinned revision, inspection date, and adaptations) while keeping `SKILL.md` concise.

## Impeccable

Impeccable (`pbakaus/impeccable`) is pinned by the `impeccable` flake input and built by `lib/impeccable.nix` into `~/.claude/skills/impeccable` and `~/.agents/bin/impeccable` (`IMPECCABLE_NO_UPDATE_CHECK=1`).

## Retired skills

Legacy workflow skills (`deliver-direct`, `design`, `doc-grounded-questions`, `grill-with-docs`, `handoff`, `improve-codebase-architecture`, `orchestrate-issues`, `research`, `retro`, `ship-release`, `to-issues`, `ui-ux-pro-max`, `wayfind`, `worktrees`, `writing-plans`) are listed in `retiredSkillNames` in `default.nix` so Home Manager cleans up old links on switch and warns if any unmanaged leftover files remain.
