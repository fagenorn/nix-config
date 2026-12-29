# Issue 856: the console's darwin service (the page and service of home/common/console).
#
# Declared with `command`, not with program arguments, so launchd waits for the Nix
# volume before starting it (see docs/learnings.md). `RunAtLoad` starts it and `KeepAlive`
# restarts it whenever it exits. On a login host it is a user agent in gui/<uid>, started
# at login. On a boot host (`ownerServices.atBoot`, issue 1290) it is a system daemon that
# runs as the owner, started at boot with nobody logged in; launchd restarts it on exit.
#
# A Mac runs the service only when its own `hosts/darwin/<host>/default.nix` sets
# `ownerServices.console = true`. The option has no default, so every Mac decides. A Mac whose
# `127.0.0.1:27184` is an ssh forward to another Mac's console sets it to false, because a
# local console would take that address.
#
# launchd gives the job no login-shell environment, so `PATH` carries gh's bin (the
# tracker calls run `gh` by name) and `HOME` is set because the console's state root is
# read from `$HOME` with no fallback. Output goes to one log file in ~/Library/Logs.
{
  config,
  lib,
  pkgs,
  username,
  ...
}:
let
  atBoot = config.ownerServices.atBoot;
  user = config.home-manager.users.${username};
  ac = user.agentConsole;
  home = user.home.homeDirectory;
  ownerEmail =
    let
      gitEmail = lib.attrByPath [ "programs" "git" "settings" "user" "email" ] "" user;
    in
    if gitEmail != "" then gitEmail else "anisanissakkaf@gmail.com";
  log = "${home}/Library/Logs/agent-console.log";
  # Pass the local oMLX API key in the environment (never on argv or inside the plist) when
  # the host has the sops age key, so Workbench can call http://127.0.0.1:8000/v1/audio/transcriptions
  # without hardcoding secrets. Missing age key or sops failure falls through cleanly.
  launchText = ''
    set -euo pipefail
    if [ -z "''${SWARM_OMLX_API_KEY:-}" ] && [ -r "${home}/.config/sops/age/keys.txt" ]; then
      if key=$(SOPS_AGE_KEY_FILE="${home}/.config/sops/age/keys.txt" \
        ${lib.getExe pkgs.sops} -d --extract '["omlx_api_key"]' ${../../secrets/secrets.yaml} 2>/dev/null); then
        export SWARM_OMLX_API_KEY="$key"
      fi
    fi
    exec ${ac.command}
  '';
  launch = (pkgs.writeShellScript "agent-console-launch" launchText).overrideAttrs (_: {
    passthru.text = launchText;
  });
  job = {
    command = "${launch}";
    serviceConfig = {
      Label = "org.nixos.agent-console";
      RunAtLoad = true;
      KeepAlive = true;
      # The manager the console starts runs in its own session (ADR-console-075), but launchd
      # kills the process group of a dying job; this key turns that off, so a restart of the
      # console or an activation never ends a manager (issue 894).
      AbandonProcessGroup = true;
      EnvironmentVariables = {
        PATH = ac.path;
        HOME = home;
        SWARM_OWNER_LOGINS = ownerEmail;
      };
      StandardOutPath = log;
      StandardErrorPath = log;
    };
  };
in
{
  options.ownerServices.console = lib.mkOption {
    type = lib.types.bool;
    description = ''
      Run the owner's console (`org.nixos.agent-console`, loopback port 27184) on this Mac. Off on a Mac whose 127.0.0.1:27184 is an ssh forward to the shared Mac's console.
    '';
  };

  config = lib.mkIf config.ownerServices.console {
    system.build.agentConsoleLaunch = launch;
    launchd.user.agents.agent-console = lib.mkIf (!atBoot) job;
    launchd.daemons.agent-console = lib.mkIf atBoot (
      lib.recursiveUpdate job { serviceConfig.UserName = username; }
    );
  };
}
