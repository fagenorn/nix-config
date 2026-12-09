# Background load on eleven-m5 that nothing here uses (issue 1790, with Spotlight left on by issue 2472).
#
# Measured on eleven-m5 on 2026-12-08, `ps -o %cpu` readings 20 s apart in a quiet minute (share of one
# core, `%cpu` being the kernel's decaying average over about a minute): configd 43.3-43.9, audiomxd
# 58.6-70.7. The share under a delivery's load comes from the branch's CPU reader
# (agent_tools.hosts.omlx_cpu_watch).
#
# Spotlight (mds, mds_stores) stays on, and its CPU share is not yet established. The earlier quiet-minute
# reading may not have seen mds and mds_stores at all. The memory watch's per-minute top_cpu runs as the
# owner. Before an mds or mds_stores figure goes to the owner, its first day line must show a non-zero CPU
# figure for at least one root process, such as configd; without one the reading cannot be trusted.
#
# `daemons` states, for audiomxd and configd, what keeps each busy and what the host does about it. Each
# entry is `{ cause; share_pct; stop; routed; follow_up; }` and is one of three outcomes:
#   (a) a cause the host can drop: `stop` is the command, `routed` is null, and the command runs in
#       postActivation (the stop lines below are built from the non-null `stop`s, so a stated stop runs);
#   (b) a cause in a security service or a product component: `stop` is null, `routed` is
#       "security-service" or "product-component";
#   (c) no cause found: `stop` is null, `routed` is "not-found".
# In (b) and (c) `follow_up` is the issue that carries the stop. The statement is written to
# /etc/memory-watch/background-load.json.
{ lib, ... }:
let
  # share_pct is the highest `ps -o %cpu` reading of the 2026-12-08 quiet-minute measurement above.
  daemons = {
    audiomxd = {
      cause = "Not found. Both daemons are SIP-protected Apple system daemons the host cannot unload. The log shows audiomxd retrying its Bluetooth audio-routing request in bursts of about five a minute (audioaccessoryd died, no console user), far too few events to explain a core, and neither daemon was spinning when root top and spindump were run. Under delivery load the spin was not caught.";
      share_pct = 70.7;
      stop = null;
      routed = "not-found";
      follow_up = 2443;
    };
    configd = {
      cause = "Not found. The log shows only ordinary en1 traffic (DHCP renew about every fifteen minutes, IPv6 RDNSS expiry, Apple80211 bind and close about every eight minutes), and no SCDynamicStore client loop. configd is a SIP-protected Apple system daemon the host cannot unload, and it was not spinning when root top was run.";
      share_pct = 43.9;
      stop = null;
      routed = "not-found";
      follow_up = 2443;
    };
  };
  stops = lib.filter (stop: stop != null) (lib.mapAttrsToList (_: entry: entry.stop) daemons);
in
{
  environment.etc."memory-watch/background-load.json".text = builtins.toJSON { inherit daemons; };

  system.activationScripts.postActivation.text = lib.concatMapStrings (stop: "${stop}\n") stops;
}
