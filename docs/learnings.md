# Learnings & Gotchas — nix-config

Recurring, non-obvious traps and platform conventions for this repository.

## Nix & macOS (`nix-darwin`)
- **launchd `/nix/store` binaries:** Every nix-darwin `launchd.daemons` or `launchd.user.agents` entry that runs a `/nix/store` binary must use `command` or `script`, never `serviceConfig.ProgramArguments`. Only `command`/`script` waits for the Nix volume at boot; a daemon that fails to find `/nix/store` at boot stays down until the next switch.
- **zsh rc fragment ordering:** `home/{darwin,linux}-common.nix` merges `data/zshrc/<platform>` then `data/zshrc/common` by numeric filename prefix (`<platform>/00-*` → `common/50-*` → `common/51-*`), appending to base `programs.zsh.initContent` in `home/default.nix`. Always edit shell behavior in `data/zshrc/`.
- **Ghostty on darwin:** Installed via Homebrew cask with `programs.ghostty.package = null` (nixpkgs Ghostty is broken on darwin); Linux uses the nixpkgs package.
- **Per-host dock:** `mkDarwin` picks `hosts/darwin/<hostname>/` when present and falls back to `hosts/common/darwin-common-dock.nix`.
- **SSH commit signing:** Git commits are SSH-signed by default with `~/.ssh/id_ed25519`.

## Homebrew (darwin)
- **Tap key prefix:** `nix-homebrew` tap keys must keep the `homebrew-` prefix (e.g. `fagenorn/homebrew-palmier`) even though casks are referenced without it (`fagenorn/palmier/darktable`).
- **Homebrew 6.0 tap trust:** Third-party taps' casks and formulae must be listed in `trust.casks` / `trust.formulae` (also emitted to the Brewfile, because `brew bundle cleanup --force` resets the trust store).
- **Unmanaged cleanup:** Shared casks in `hosts/common/darwin-common.nix` use `onActivation.extraFlags = [ "--zap" "--force-cleanup" ]` with `cleanup = "none"`; home modules tied to an app gate on `libx.hasCask`.

## Secrets (`sops-nix` + `age`)
- Encrypted store is `secrets/secrets.yaml` (recipient in `.sops.yaml`); decryption requires `~/.config/sops/age/keys.txt` on the machine (with `~/.ssh/id_ed25519` as fallback). Declare secrets in `home/common/sops/default.nix` and reference `${config.sops.secrets.<name>.path}`.
- No GitHub token is stored in sops or exported to the shell — `gh` authenticates through `gh auth login` (macOS keychain / gh store).

## Claude Code & Agent Tooling
- **Writable settings copy:** `home/common/claude-code/default.nix` materializes `~/.claude/settings.json` as a writable copy via an activation script (not a read-only `programs.claude-code.settings` symlink, which breaks `/config`). Edit `default.nix`, never `~/.claude/settings.json`.
- **MCP server merge:** MCP servers are merged into `~/.claude.json` via an idempotent `jq` activation script rather than `programs.claude-code.mcpServers` (whose `--mcp-config` wrapper breaks subcommands).
- **Lifecycle guard:** `home/common/claude-code/lifecycle_guard.py` is a fail-closed `PreToolUse` hook guarding `git push`, `gh pr create`, `git branch -d`, `gh pr merge`, `gh release create`, and refusing `nohup`/`setsid`/`disown`. Keep `tests/test_claude_permission_guard.py` green when editing it.
- **Zero-context codex patch:** `patches/agent-plugins/codex-plugin-cc.patch` is zero-context (`git apply --unidiff-zero`); reconcile conflicts on patched source trees and regenerate rather than merging patch text.
- **Local Claude Code (Linux only):** `home/linux/claude-local/default.nix` wraps the pinned binary against NInfer (`127.0.0.1:8080`). Never pass `--bare` — it skips hooks and disables the lifecycle guard.
