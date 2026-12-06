{
  inputs,
  pkgs,
  ...
}:
let
  launcher =
    inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.agent-platform.launchers.verify-slot;
  # The agent tools' launcher alone, so the runner's PATH gains one command.
  verifySlot =
    pkgs.runCommand "verify-slot"
      {
        meta.mainProgram = "verify-slot";
        passthru.launcher = launcher;
      }
      ''
        mkdir -p $out/bin
        ln -s ${launcher} $out/bin/verify-slot
      '';
in
{
  # A runner for elevenyellow/jarbird Tests jobs (`runs-on: [self-hosted, jarbird]`,
  # tracked in elevenyellow/jarbird#516).
  #
  # One registration means one concurrent job.
  #
  # uid and gid 534 were free on eleven-m5 on 2026-11-08; the account guard
  # refuses them if that ever changes.
  #
  # A job needing more than 256 open files raises its own soft limit with
  # `ulimit -n`: launchd limits on a system daemon also set system-wide sysctls,
  # so none are set here.
  #
  # Port 5433 could also be held by a Colima container or by a teammate's own
  # `devenv up` on this host, so a Tests job that needs it can fail for that reason.
  #
  # verify-slot: the jarbird Tests step waits for a slot like every local run, and jarbird
  # holds at most two of the four (`verify_repository_slots` in the host declaration, which
  # the runner reads from its HOME).
  #
  # Capacity: memory-budget.nix sets what the runners may take alongside oMLX, Colima,
  # verification runs and macOS.
  githubRunners.repos = [
    {
      owner = "elevenyellow";
      name = "jarbird";
      extraLabels = [ "jarbird" ];
      extraPackages = [ verifySlot ];
      hostDeclaration = ../../../home/common/agent-skills/host-declarations/eleven-m5.json;
      account = {
        name = "_github-runner-jarbird";
        id = 534;
      };
    }
  ];
}
