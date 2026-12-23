# China-resilient VLESS + WebSocket proxy behind a Cloudflare Named Tunnel (`eleven-m5-edge`).
# Runs as boot-time launchd daemons under the owner account (`command` waits for the Nix volume).
{
  lib,
  pkgs,
  unstablePkgs,
  username,
  ...
}:
let
  home = "/Users/${username}";
  stateDir = "${home}/.local/state/china-vpn-server";
  logDir = "${home}/.local/var/log";
  secretsFile = ../../../secrets/secrets.yaml;
  tunnelId = "8fb0b44f-8d47-4a5e-af68-795234614c27";
  hostname = "cdn-eu.fagenorn.com";
  listenPort = 18443;

  singBoxServe = pkgs.writeShellScript "china-vpn-sing-box-serve" ''
    set -euo pipefail
    mkdir -p "${stateDir}" "${logDir}"
    chmod 700 "${stateDir}"

    export SOPS_AGE_KEY_FILE="${home}/.config/sops/age/keys.txt"
    UUID=$(${lib.getExe pkgs.sops} -d --extract '["china_vpn_uuid"]' ${secretsFile})
    WS_PATH=$(${lib.getExe pkgs.sops} -d --extract '["china_vpn_ws_path"]' ${secretsFile})

    ${lib.getExe pkgs.python3} - "$UUID" "$WS_PATH" "${stateDir}/server.json" "${toString listenPort}" << 'PYEOF'
import json, os, sys
uuid, ws_path, out_path, port = sys.argv[1:5]
cfg = {
    "log": {"level": "warn", "timestamp": True},
    "inbounds": [
        {
            "type": "vless",
            "tag": "vless-ws-in",
            "listen": "127.0.0.1",
            "listen_port": int(port),
            "users": [{"uuid": uuid}],
            "multiplex": {"enabled": True, "padding": True},
            "transport": {
                "type": "ws",
                "path": ws_path,
                "max_early_data": 2048,
                "early_data_header_name": "Sec-WebSocket-Protocol",
            },
        }
    ],
    "outbounds": [{"type": "direct", "tag": "direct"}],
}
fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(cfg, f, indent=2)
PYEOF

    exec ${lib.getExe unstablePkgs.sing-box} run -c "${stateDir}/server.json"
  '';

  cloudflaredServe = pkgs.writeShellScript "china-vpn-cloudflared-serve" ''
    set -euo pipefail
    mkdir -p "${stateDir}" "${logDir}"
    chmod 700 "${stateDir}"

    export SOPS_AGE_KEY_FILE="${home}/.config/sops/age/keys.txt"
    WS_PATH=$(${lib.getExe pkgs.sops} -d --extract '["china_vpn_ws_path"]' ${secretsFile})

    umask 077
    ${lib.getExe pkgs.sops} -d --extract '["china_vpn_cf_tunnel_creds"]' ${secretsFile} > "${stateDir}/tunnel-creds.json"
    cat > "${stateDir}/config-edge.yml" << EOF
tunnel: ${tunnelId}
credentials-file: ${stateDir}/tunnel-creds.json
protocol: auto
ingress:
  - hostname: ${hostname}
    path: ^''${WS_PATH}
    service: http://127.0.0.1:${toString listenPort}
    originRequest:
      connectTimeout: 10s
      keepAliveConnections: 100
      keepAliveTimeout: 90s
  - hostname: ${hostname}
    service: http_status:404
  - service: http_status:404
EOF

    exec ${lib.getExe unstablePkgs.cloudflared} tunnel --no-autoupdate --config "${stateDir}/config-edge.yml" run "${tunnelId}"
  '';
in
{
  # Boot out any pre-Nix ad-hoc user agents on eleven-m5 so the Nix boot daemons own port 18443.
  system.activationScripts.launchd.text = lib.mkBefore ''
    uid=$(id -u -- ${username})
    for label in com.anis.sing-box com.anis.cloudflared-edge; do
      plist="${home}/Library/LaunchAgents/$label.plist"
      if [ -e "$plist" ]; then
        launchctl bootout "user/$uid/$label" 2>/dev/null || true
        rm -f "$plist"
      fi
    done
    rm -f "${home}/.local/bin/sing-box"
  '';

  launchd.daemons.china-vpn-sing-box = {
    command = "${singBoxServe}";
    serviceConfig = {
      Label = "org.nixos.china-vpn-sing-box";
      UserName = username;
      RunAtLoad = true;
      KeepAlive = true;
      ProcessType = "Interactive";
      EnvironmentVariables = {
        HOME = home;
      };
      StandardOutPath = "${logDir}/china-vpn-sing-box.log";
      StandardErrorPath = "${logDir}/china-vpn-sing-box.log";
    };
  };

  launchd.daemons.china-vpn-cloudflared = {
    command = "${cloudflaredServe}";
    serviceConfig = {
      Label = "org.nixos.china-vpn-cloudflared";
      UserName = username;
      RunAtLoad = true;
      KeepAlive = true;
      ProcessType = "Interactive";
      EnvironmentVariables = {
        HOME = home;
      };
      StandardOutPath = "${logDir}/china-vpn-cloudflared.log";
      StandardErrorPath = "${logDir}/china-vpn-cloudflared.log";
    };
  };
}
