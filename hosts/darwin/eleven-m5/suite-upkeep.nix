{
  config,
  inputs,
  lib,
  pkgs,
  username,
  ...
}:
let
  home = "/Users/${username}";
  launcher =
    inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.agent-platform.launchers.suite-upkeep;
  log = "${home}/Library/Logs/suite-upkeep.log";
  # The same search path as the verify-pending host job: gh and git for the forge and the project
  # sources, the home profile, then the system tools.
  path = lib.concatStringsSep ":" [
    (lib.makeBinPath [
      pkgs.gh
      pkgs.git
      pkgs.coreutils
    ])
    "${config.home-manager.users.${username}.home.profileDirectory}/bin"
    "/run/current-system/sw/bin"
    "/nix/var/nix/profiles/default/bin"
    "/usr/bin"
    "/bin"
    "/usr/sbin"
    "/sbin"
  ];
in
{
  # Files the weekly test upkeep issue (issue 2140) of every fleet-registry project whose record lists
  # tests with no alone catch, on Mondays at 07:00. It runs on this one host so that two hosts never
  # race to file; a marked issue that is still open makes the run file nothing. This host has no login
  # session (ownerServices.atBoot), where a user agent never loads, so it is a daemon that runs as the
  # owner, as verify-pending and proof-run are. It sets `command`, which nix-darwin runs after the Nix
  # volume is mounted, never `serviceConfig.ProgramArguments`.
  launchd.daemons.suite-upkeep = {
    command = "${launcher} file --host ${config.networking.hostName}";
    serviceConfig = {
      Label = "org.nixos.suite-upkeep";
      UserName = username;
      StartCalendarInterval = [
        {
          Weekday = 1;
          Hour = 7;
          Minute = 0;
        }
      ];
      EnvironmentVariables = {
        HOME = home;
        PATH = path;
      };
      StandardOutPath = log;
      StandardErrorPath = log;
    };
  };
}
