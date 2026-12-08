# Background load on eleven-m5 that nothing here uses (issue 1790).
#
# Spotlight (mds, mds_stores) indexes ~/Projects, every worktree, the build directories and the CI
# runners' work trees, which change by the thousand per delivery. This host searches nothing with
# Spotlight, so indexing is turned off rather than excluded: no supported declarative switch excludes
# arbitrary directories (the Privacy list lives in each volume's protected .Spotlight-V100 store, and
# macOS no longer honours .metadata_never_index).
#
# Measured on eleven-m5 on 2026-12-08, four `ps -o %cpu` readings 20 s apart in a quiet minute (share of
# one core, `%cpu` being the kernel's decaying average over about a minute): mds 0.0-0.2, mds_stores
# 0.0-0.1, configd 43.3-43.9, audiomxd 58.6-70.7. The mds/mds_stores figure under a delivery's file churn
# is on the pull request, from the branch's CPU reader (agent_tools.hosts.omlx_cpu_watch).
#
# `mdutil -a -i off` covers every volume mounted at activation. The Nix store volume is mounted
# `nobrowse`, which `-a` skips, so it is named as well. A volume attached later (a RAM disk) is not
# covered; the README's Background load section says so.
{ ... }:
{
  system.activationScripts.postActivation.text = ''
    /usr/bin/mdutil -a -i off || true
    /usr/bin/mdutil -i off /nix || true
  '';
}
