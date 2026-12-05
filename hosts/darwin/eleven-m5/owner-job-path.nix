# The search path of a host job that runs as the owner with no login session and reaches the forge: gh and
# git for the forge and the project sources, the home profile, then the system tools. suite-upkeep and the
# omlx-memory-watch daemon (its card of a restart deferred for a day) import it, so they keep one path.
{
  config,
  lib,
  pkgs,
  username,
}:
lib.concatStringsSep ":" [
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
]
