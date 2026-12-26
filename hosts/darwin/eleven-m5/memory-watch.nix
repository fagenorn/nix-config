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
  budget = import ./memory-budget.nix;
  launcher = "${
    inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.agent-platform.launchers.omlx-memory-watch
  }";
  floorLauncher =
    inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.agent-platform.launchers.memory-floor;
  # gh for the card of a restart deferred for a day: the same PATH and HOME as suite-upkeep, no credential.
  ownerJobPath = import ./owner-job-path.nix { inherit config lib pkgs username; };
  record = "/var/db/memory-watch/fseventsd.json";
  censusRecord = "/var/db/memory-watch/census.json";
  startsRecord = "/var/db/memory-watch/starts.json";
  # Matched against process cwds only; quoted because nix-darwin runs `command` through /bin/sh -c.
  agentRoots = [
    "${home}/Projects/*/.worktrees/*"
    "${home}/.workbench/worktrees/*/*"
    "/private/tmp/verify-pending-*"
    "/private/var/folders/*/*/T/verify-pending-*"
  ];
  # The git directory of an agent worktree: a cwd there is a member of the workload of that directory.
  agentGitRoots = [ "${home}/Projects/*/.git/worktrees/*" ];
  # Agent session programs: an agent process outside every root ends with its tree below the nearest one.
  agentSessions = [
    "claude"
    ".claude-unwrapped"
    "agy"
    "codex"
  ];
  # A runner's user is null for the shared account.
  runnerUsers = lib.unique (
    map (r: if r.user == null then "_github-runner" else r.user) (
      builtins.attrValues config.services.github-runners
    )
  );
  watchLog = "${home}/.omlx/logs/memory-watch.log";
in
{
  # The watcher reads the settings file the console's Host alerts panel writes.
  home-manager.users.${username}.agentConsole.hostAlerts = true;

  # Samples memory every minute as the owner and records the day's peaks. Its alerts go through
  # the owner's host-alerts settings file, so no secret is declared here. The card of a restart deferred
  # for a day goes through gh, found on the owner-job PATH and read from gh's own login, never a token here.
  # The watcher may also restart oMLX, through the gate that waits for no request in flight.
  launchd.daemons.omlx-memory-watch = {
    command = "${launcher} sample --state-dir ${home}/.omlx/memory --floor-gib ${toString budget.floorGiB} --others-budget-gib ${toString budget.othersBudgetGiB} --omlx-jetsam-priority ${toString budget.omlxJetsamPriority} --host ${config.networking.hostName} --unowned-alert-gib ${toString budget.unownedAlertGiB} --verify-alert-gib ${toString budget.verifyAlertGiB} --restart-command ${config.system.build.omlxRestart}/bin/omlx-restart --restart-trigger-gib ${toString budget.omlxRestartTriggerGiB} --restart-samples ${toString budget.omlxRestartSamples} --restart-room-gib ${toString budget.omlxRestartRoomGiB} --restart-min-minutes ${toString budget.omlxRestartMinMinutes} --card-repo fagenorn/nix-config --starts-record ${startsRecord} --fseventsd-record ${record}";
    serviceConfig = {
      UserName = username;
      EnvironmentVariables = {
        HOME = home;
        PATH = ownerJobPath;
      };
      RunAtLoad = true;
      StartInterval = 60;
      StandardOutPath = watchLog;
      StandardErrorPath = watchLog;
    };
  };

  # Restarts fseventsd when its footprint passes the budgeted limit and records its size for the
  # watcher. It runs as root because only root reads fseventsd's footprint.
  launchd.daemons.fseventsd-trim = {
    command = "${launcher} fseventsd --record ${record} --limit-gib ${toString budget.fseventsdLimitGiB} --min-restart-minutes ${toString budget.fseventsdRestartMinutes}";
    serviceConfig = {
      RunAtLoad = true;
      StartInterval = 60;
      StandardOutPath = "/var/log/fseventsd-trim.log";
      StandardErrorPath = "/var/log/fseventsd-trim.log";
    };
  };

  # Reads every process's footprint, which only root can, and records the system's unowned memory
  # for the owner's sampler.
  launchd.daemons.memory-census = {
    command = "${launcher} census --record ${censusRecord}";
    serviceConfig = {
      RunAtLoad = true;
      StartInterval = 60;
      StandardOutPath = "/var/log/memory-census.log";
      StandardErrorPath = "/var/log/memory-census.log";
    };
  };

  # Counts the python processes that start, by parent command, from the kernel process table every 250 ms,
  # and records the last ten finished minutes for the owner's sampler. It runs as root because only root reads
  # every account's command lines; KeepAlive restarts it, and it counts nothing for the minutes it is down.
  launchd.daemons.python-starts = {
    command = "${launcher} starts --owner ${username} --record ${startsRecord}";
    serviceConfig = {
      RunAtLoad = true;
      KeepAlive = true;
      StandardOutPath = "/var/log/python-starts.log";
      StandardErrorPath = "/var/log/python-starts.log";
    };
  };

  # Ends the largest agent workload while memory stays under the floor and sets oMLX's kernel
  # jetsam priority. It runs as root and writes only its record and /var/log/memory-floor.log,
  # never a path the agent user can write; the owner's sampler reads the record and alerts.
  launchd.daemons.memory-floor = {
    command = lib.concatStringsSep " " (
      [
        "${floorLauncher} enforce"
        "--floor-gib ${toString budget.floorGiB}"
        "--floor-samples ${toString budget.floorSamples}"
        "--grace-seconds ${toString budget.floorGraceSeconds}"
        "--margin-gib ${toString budget.floorMarginGiB}"
        "--fall-gib ${toString budget.floorFallGiB}"
        "--fast-seconds ${toString budget.fastSampleSeconds}"
        "--slow-seconds ${toString budget.slowSampleSeconds}"
        "--run-bound-gib ${toString budget.runBoundGiB}"
        "--min-tree-gib ${toString budget.floorMinTreeGiB}"
        "--omlx-jetsam-priority ${toString budget.omlxJetsamPriority}"
        "--pressure-gib ${toString budget.floorPressureGiB}"
        "--pressure-gap-minutes ${toString budget.floorPressureGapMinutes}"
        "--census-record ${censusRecord}"
        "--agent-user ${username}"
      ]
      ++ map (root: "--agent-root ${lib.escapeShellArg root}") agentRoots
      ++ map (root: "--agent-git-root ${lib.escapeShellArg root}") agentGitRoots
      ++ map (program: "--agent-session ${lib.escapeShellArg program}") agentSessions
      ++ map (user: "--runner-user ${user}") runnerUsers
      ++ [ "--record /var/db/memory-watch/floor.json" ]
    );
    serviceConfig = {
      RunAtLoad = true;
      KeepAlive = true;
      StandardOutPath = "/var/log/memory-floor.log";
      StandardErrorPath = "/var/log/memory-floor.log";
    };
  };
}
