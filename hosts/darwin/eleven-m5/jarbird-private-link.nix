# Staged private direct link from the JarBird production VPS to eleven-m5's oMLX over Tailscale.
#
# Exposes oMLX strictly inside the tailnet on https://eleven-m5.<tailnet>.ts.net:8444 using
# `tailscale serve --bg --yes --tls-terminated-tcp=8444 tcp://127.0.0.1:8000` (raw TCP passthrough
# after TLS 1.3 termination: zero HTTP proxy buffering, system-trusted Let's Encrypt cert,
# non-Funnel port outside {443, 8443, 10000} so public Funnel exposure is structurally impossible).
#
# Keeps port 443 (Workbench guest Unix socket), oMLX Bearer auth, and `com.jarbird.omlx-tunnel`
# (`cloudflared`) completely intact as fallback until cutover is verified.
#
# Staged with `jarbirdPrivateLink.enable = false` by default so activation does not mutate live
# Tailscale serve state until the owner applies the Tailscale ACL restriction for `tag:jarbird-prod`
# and activates via `sudo jarbird-omlx-private-link apply` (or sets `jarbirdPrivateLink.enable = true`).
{
  config,
  lib,
  pkgs,
  username,
  ...
}:
let
  cfg = config.jarbirdPrivateLink;
  home = "/Users/${username}";
  budget = import ./memory-budget.nix;
  tailscaleBin = "${lib.getExe config.services.tailscale.package}";
  funnelPorts = [
    443
    8443
    10000
  ];

  # Require the first argument to be a subcommand (or -h/--help) so callers cannot pass
  # top-level argparse overrides (--port, --upstream-port, --tailscale-bin, etc.) before
  # the subcommand when invoked under sudo.
  cliText = ''
    set -euo pipefail
    case "''${1:-}" in
      apply|status|remove|acl-snippet|-h|--help)
        ;;
      *)
        echo "jarbird-omlx-private-link: first argument must be a subcommand (apply|status|remove|acl-snippet)" >&2
        exit 2
        ;;
    esac
    exec ${lib.getExe pkgs.python3} ${./jarbird-private-link.py} \
      --tailscale-bin ${tailscaleBin} \
      --port ${toString cfg.port} \
      --upstream-port ${toString cfg.upstreamPort} \
      --vps-tag ${lib.escapeShellArg cfg.vpsTag} \
      --state-dir ${home}/.omlx \
      --expected-ceiling-gib ${toString budget.omlxCeilingGiB} \
      "$@"
  '';

  cli =
    (pkgs.writeShellScriptBin "jarbird-omlx-private-link" cliText).overrideAttrs (_: {
      passthru = {
        inherit (cfg) enable port upstreamPort vpsTag;
        expectedCeilingGiB = budget.omlxCeilingGiB;
        inherit cliText reconcileText;
      };
    });

  # Boot-time reconciliation script when `jarbirdPrivateLink.enable = true`.
  # Runs via `launchd.daemons.<name>.command` so nix-darwin wraps it in `/bin/wait4path /nix/store`.
  reconcileText = ''
    set -euo pipefail
    exec ${cli}/bin/jarbird-omlx-private-link apply --wait-online-seconds 120 --no-probe
  '';
  reconcile = pkgs.writeShellScript "jarbird-omlx-private-link-reconcile" reconcileText;
in
{
  options.jarbirdPrivateLink = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Reconcile the tailnet-only TLS-terminated TCP serve listener for JarBird's private direct
        oMLX link at boot. Leave false until the tailnet ACL restricts `tag:jarbird-prod` to this
        port only; the `jarbird-omlx-private-link` CLI is always installed for staged verification and apply.
      '';
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8444;
      description = ''
        Tailnet-only TLS-terminated TCP port forwarding to local oMLX.
        Must not be a Tailscale Funnel-eligible port (443, 8443, 10000).
      '';
    };

    upstreamPort = lib.mkOption {
      type = lib.types.port;
      default = 8000;
      description = "Localhost oMLX port receiving raw decrypted TCP traffic.";
    };

    vpsTag = lib.mkOption {
      type = lib.types.str;
      default = "tag:jarbird-prod";
      description = "Tailscale ACL tag assigned exclusively to the JarBird production VPS.";
    };
  };

  config = {
    assertions = [
      {
        assertion = !(builtins.elem cfg.port funnelPorts);
        message = "jarbirdPrivateLink.port must not be a Tailscale Funnel-eligible / reserved port (443, 8443, 10000).";
      }
      {
        assertion = config.services.tailscale.enable;
        message = "jarbirdPrivateLink requires services.tailscale.enable = true.";
      }
    ];

    environment.systemPackages = [ cli ];
    system.build.jarbirdPrivateLink = cli;

    launchd.daemons.jarbird-omlx-private-link = lib.mkIf cfg.enable {
      command = "${reconcile}";
      serviceConfig = {
        RunAtLoad = true;
        # Retry cleanly after slow boot / ISP outage until converged, then stop.
        KeepAlive = {
          SuccessfulExit = false;
        };
        ThrottleInterval = 30;
        StandardOutPath = "/var/log/jarbird-omlx-private-link.log";
        StandardErrorPath = "/var/log/jarbird-omlx-private-link.log";
      };
    };
  };
}
