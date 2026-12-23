# Workbench — the Nix-managed, model-agnostic Agent Console service.
# Runs on loopback port 27184 and exposes a Unix socket for Tailscale Serve.
# On Linux: systemd user service `agent-console`.
# On macOS: launchd agent or boot daemon via `hosts/common/darwin-console.nix`.
{
  config,
  inputs,
  lib,
  pkgs,
  ...
}:
let
  consolePort = 27184;
  home = config.home.homeDirectory;
  guestSocket = "${home}/.agents/state/console/guest/guest.sock";
  dataDir = "${home}/.workbench";

  workbenchPkg = inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.workbench;
  agyPkg = inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.agy-cli;

  command = "${workbenchPkg}/bin/workbench --port ${toString consolePort} --unix-socket ${lib.escapeShellArg guestSocket} --data-dir ${lib.escapeShellArg dataDir}";

  path = lib.concatStringsSep ":" (
    [
      (lib.makeBinPath [
        agyPkg
        config.programs.gh.package
        pkgs.git
      ])
    ]
    ++ lib.optionals pkgs.stdenv.isLinux [ "/run/wrappers/bin" ]
    ++ [
      "${config.home.profileDirectory}/bin"
      "/run/current-system/sw/bin"
      "/usr/bin"
      "/bin"
    ]
  );
in
{
  options.agentConsole = {
    screenshotDirs = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "${home}/tmp/clarity-screenshots" ];
      description = "Legacy option kept for host module compatibility.";
    };
    tailscale = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Legacy option kept for host module compatibility.";
    };
    hostAlerts = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Legacy option kept for host module compatibility.";
    };
    lockBump = lib.mkOption {
      type = lib.types.nullOr (
        lib.types.submodule {
          options = {
            project = lib.mkOption { type = lib.types.str; };
            branch = lib.mkOption { type = lib.types.str; };
            platformRepo = lib.mkOption { type = lib.types.str; };
          };
        }
      );
      default = null;
      description = "Legacy option kept for host module compatibility.";
    };
    command = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
      description = "The Workbench console command (Nix-managed binary, loopback port, Tailscale Unix socket).";
    };
    path = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
      description = "PATH for the Workbench service (agy, gh, git, user profile, system profile).";
    };
  };

  config = lib.mkMerge [
    {
      agentConsole = {
        inherit command path;
      };
    }
    (lib.mkIf pkgs.stdenv.isLinux {
      systemd.user.services.agent-console = {
        Unit = {
          Description = "Workbench — model-agnostic agent console";
          StartLimitIntervalSec = 0;
        };
        Service = {
          ExecStart = config.agentConsole.command;
          Environment = [ "PATH=${config.agentConsole.path}" ];
          Restart = "always";
          RestartSec = 3;
        };
        Install.WantedBy = [ "default.target" ];
      };
    })
  ];
}
