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
  clashApiPort = 19091;

  singBoxServe = pkgs.writeShellScript "china-vpn-sing-box-serve" ''
    set -euo pipefail
    mkdir -p "${stateDir}" "${logDir}"
    chmod 700 "${stateDir}"

    export SOPS_AGE_KEY_FILE="${home}/.config/sops/age/keys.txt"
    UUID=$(${lib.getExe pkgs.sops} -d --extract '["china_vpn_uuid"]' ${secretsFile})
    WS_PATH=$(${lib.getExe pkgs.sops} -d --extract '["china_vpn_ws_path"]' ${secretsFile})

    umask 077
    WG_PEERS_TMP=$(mktemp "${stateDir}/wg-peers.XXXXXX")
    trap 'rm -f "$WG_PEERS_TMP"' EXIT
    ${lib.getExe pkgs.sops} -d --extract '["china_vpn_openai_wg_peers"]' ${secretsFile} > "$WG_PEERS_TMP"

    ${lib.getExe pkgs.python3} - "$UUID" "$WS_PATH" "$WG_PEERS_TMP" "${stateDir}/server.json" "${stateDir}/cache.db" "${toString listenPort}" "${toString clashApiPort}" << 'PYEOF'
import json, os, sys
uuid, ws_path, wg_peers_path, out_path, cache_path, port, api_port = sys.argv[1:8]
peers = json.load(open(wg_peers_path))

openai_domains = [
    "chatgpt.com",
    "openai.com",
    "oaistatic.com",
    "oaiusercontent.com",
    "oaistatsig.com",
    "sora.com",
    "livekit.cloud",
]

endpoints = []
ny_tags = []
jp_tags = []
all_tags = []

for p in peers:
    tag = p["tag"]
    endpoints.append({
        "type": "wireguard",
        "tag": tag,
        "system": False,
        "address": p["address"],
        "private_key": p["private_key"],
        "mtu": 1380,
        "peers": [
            {
                "address": p["peer_address"],
                "port": int(p["peer_port"]),
                "public_key": p["public_key"],
                "allowed_ips": ["0.0.0.0/0"],
                "persistent_keepalive_interval": 25,
            }
        ],
    })
    all_tags.append(tag)
    if p.get("region") == "us-ny":
        ny_tags.append(tag)
    else:
        jp_tags.append(tag)

outbounds = [{"type": "direct", "tag": "direct"}]
dns_servers = [{"type": "local", "tag": "dns-direct"}]
dns_rules = []
route_rules = [{"action": "sniff"}]

if all_tags:
    urltest_base = {
        "type": "urltest",
        "url": "https://www.gstatic.com/generate_204",
        "interval": "90s",
        "tolerance": 50,
        "interrupt_exist_connections": False,
    }
    selector_choices = ["openai-auto"]
    # Auto across all peers: Lisbon -> NY (~80ms) wins over Lisbon -> JP (~240ms),
    # with automatic failover across NY peers and down to JP if all NY peers fail.
    outbounds.append({**urltest_base, "tag": "openai-auto", "outbounds": all_tags})
    if ny_tags:
        outbounds.append({**urltest_base, "tag": "openai-ny", "outbounds": ny_tags})
        selector_choices.append("openai-ny")
    if jp_tags:
        outbounds.append({**urltest_base, "tag": "openai-jp", "outbounds": jp_tags})
        selector_choices.append("openai-jp")
    selector_choices.extend(all_tags)
    selector_choices.append("direct")
    outbounds.append({
        "type": "selector",
        "tag": "openai-exit",
        "outbounds": selector_choices,
        "default": "openai-auto",
    })
    dns_servers.append({
        "type": "https",
        "tag": "dns-openai",
        "server": "1.1.1.1",
        "detour": "openai-exit",
    })
    dns_rules.append({
        "domain_suffix": openai_domains,
        "server": "dns-openai",
        "strategy": "ipv4_only",
    })
    route_rules.append({
        "domain_suffix": openai_domains,
        "outbound": "openai-exit",
    })

cfg = {
    "log": {"level": "warn", "timestamp": True},
    "dns": {
        "servers": dns_servers,
        "rules": dns_rules,
        "final": "dns-direct",
    },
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
    "endpoints": endpoints,
    "outbounds": outbounds,
    "route": {
        "default_domain_resolver": "dns-direct",
        "rules": route_rules,
        "final": "direct",
    },
    "experimental": {
        "cache_file": {
            "enabled": True,
            "path": cache_path,
        },
        "clash_api": {
            "external_controller": f"127.0.0.1:{int(api_port)}",
        },
    },
}
fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(cfg, f, indent=2)
PYEOF

    rm -f "$WG_PEERS_TMP"
    trap - EXIT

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
