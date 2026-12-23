# Workbench

A lean, model-agnostic, SQLite-first Agent Console that replaces the 233k-line legacy Claude-coupled console + delivery FSM.

## Key Design Principles
- **Model-Agnostic (`agy` default)**: First-class support for **Antigravity CLI (`agy`)**, **Claude Code CLI (`claude`)**, and **Codex CLI (`codex`)**. Switch backend/model globally, per project, or per task.
- **SQLite WAL Single Source of Truth (`~/.workbench/workbench.db`)**: Zero GitHub-as-database overhead (no synthetic issues, milestones, HTML comment markers, or git-ref locks). GitHub is used only for pushing code, optional PRs, and cloning/creating repos.
- **Zero-Bureaucracy Loop**:
  1. Fast 10s read-only **Clarify** triage — asks clickable questions ONLY if genuinely ambiguous; otherwise starts coding immediately.
  2. Direct execution in an isolated git worktree (`~/.workbench/worktrees/<project>/<task>`), streaming tokens and tool calls live over SSE.
  3. Fast local verification sensor (`verify_cmd`) with up to 2 automatic fix rounds in the same session.
  4. 1-click or automatic **Ship** (merge, push, optional `deploy_cmd`, clean worktree) or **PR**.
- **Effortless Onboarding & Bootstrapping**: Auto-scan local repos, clone any GitHub repo, or bootstrap brand-new projects from a plain-English description in seconds.

## Running Locally

```bash
# Build UI (only needed after frontend changes)
cd workbench/web && npm install && npm run build

# Start server (localhost + optional Tailscale Serve Unix socket)
python3 -m workbench --port 27184 --unix-socket ~/.agents/state/console/guest/guest.sock

# Run tests
python3 -m unittest -v workbench/tests/test_workbench.py
```
