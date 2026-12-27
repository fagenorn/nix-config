{
  config,
  inputs,
  lib,
  pkgs,
  ...
}:
let
  singBox = inputs.nixpkgs-unstable.legacyPackages.${pkgs.stdenv.hostPlatform.system}.sing-box;
  geoipCnSrs = pkgs.fetchurl {
    url = "https://raw.githubusercontent.com/SagerNet/sing-geoip/c948ee42f8a031c96bda72b172dc97a9906083d5/geoip-cn.srs";
    hash = "sha256-1uUBRa04VRdWloRT2qRHekuERocNuT1HIP4aLlo5BZI=";
  };
  geositeCnSrs = pkgs.fetchurl {
    url = "https://raw.githubusercontent.com/SagerNet/sing-geosite/ed62e028649df8e8120d5b304e268417768c1089/geosite-cn.srs";
    hash = "sha256-LYx0sEBukN0txyFwGIBf4Sidd0PM/9A3UD72wkyfJZM=";
  };
  # Put .srs files in a dedicated 2-file directory so sing-box's fswatch does not
  # watch all of /nix/store and exhaust open file descriptors.
  cnRuleSetDir = pkgs.runCommand "china-vpn-rule-sets" { } ''
    mkdir -p "$out"
    cp "${geoipCnSrs}" "$out/geoip-cn.srs"
    cp "${geositeCnSrs}" "$out/geosite-cn.srs"
  '';
  host = "cdn-eu.fagenorn.com";
  uuidPath = config.sops.secrets.china_vpn_uuid.path;
  wsPathFile = config.sops.secrets.china_vpn_ws_path.path;

  chinaVpn = pkgs.writeShellScriptBin "china-vpn" ''
    set -euo pipefail

    SINGBOX="${lib.getExe singBox}"
    PYTHON="${lib.getExe pkgs.python3}"
    CURL="${lib.getExe pkgs.curl}"
    GEOIP_CN_SRS="${cnRuleSetDir}/geoip-cn.srs"
    GEOSITE_CN_SRS="${cnRuleSetDir}/geosite-cn.srs"
    HOST="${host}"
    UUID_FILE="${uuidPath}"
    WS_PATH_FILE="${wsPathFile}"
    STATE_DIR="''${XDG_STATE_HOME:-$HOME/.local/state}/china-vpn"
    PROXY_CFG="$STATE_DIR/client-proxy.json"
    TUN_CFG="$STATE_DIR/client-tun.json"
    IOS_CFG="$STATE_DIR/china-vpn-ios.json"
    PROXY_CACHE="$STATE_DIR/cache-proxy.db"
    TUN_CACHE="$STATE_DIR/cache-tun.db"
    EDGE_FILE="$STATE_DIR/edge-ip"
    LOG_FILE="$STATE_DIR/client.log"
    TUN_LOG_FILE="$STATE_DIR/tun.log"
    PID_FILE="$STATE_DIR/client.pid"
    DNS_SCUTIL_KEY="State:/Network/Service/china-vpn-tun/DNS"
    TS_DNS_SCUTIL_KEY="State:/Network/Service/china-vpn-ts-dns/DNS"
    TUN_DNS_IP="198.19.0.2"
    PORT=7890
    API_PORT=19090
    SERVICES=("Wi-Fi" "iPhone USB")

    mkdir -p "$STATE_DIR"
    chmod 700 "$STATE_DIR"

    current_edge() {
      if [[ -s "$EDGE_FILE" ]]; then
        tr -d '[:space:]' < "$EDGE_FILE"
      else
        printf '%s' "$HOST"
      fi
    }

    phys_iface() {
      if [[ "$(uname -s)" == "Darwin" ]]; then
        /sbin/route -n get default 2>/dev/null | awk '/interface:/ {print $2; exit}'
      fi
    }

    ts_iface() {
      if [[ "$(uname -s)" == "Darwin" ]]; then
        local iface
        iface=$(/sbin/route -n get 100.100.100.100 2>/dev/null | awk '/interface:/ {print $2; exit}' || true)
        if [[ "$iface" == utun* && "$iface" != "utun99" ]]; then
          printf '%s' "$iface"
        fi
      fi
    }

    tun_running() {
      if [[ "$(uname -s)" == "Darwin" ]]; then
        /sbin/ifconfig utun99 >/dev/null 2>&1
      else
        pgrep -f "sing-box run -c $TUN_CFG" >/dev/null 2>&1
      fi
    }

    render_configs() {
      if [[ ! -r "$UUID_FILE" || ! -r "$WS_PATH_FILE" ]]; then
        echo "ERROR: sops secrets not decrypted yet ($UUID_FILE / $WS_PATH_FILE)." >&2
        echo "Run 'just switch' or ensure ~/.config/sops/age/keys.txt is present." >&2
        exit 1
      fi
      local edge log_level mux_mode ts_if
      edge="$(current_edge)"
      log_level="''${SING_BOX_LOG_LEVEL:-warn}"
      mux_mode="''${CHINA_VPN_MUX:-smux}"
      ts_if="$(ts_iface)"

      "$PYTHON" - "$UUID_FILE" "$WS_PATH_FILE" "$HOST" "$edge" "$PORT" "$API_PORT" "$log_level" "$mux_mode" "$ts_if" "$PROXY_CFG" "$TUN_CFG" "$IOS_CFG" "$PROXY_CACHE" "$TUN_CACHE" "$TUN_LOG_FILE" "$GEOIP_CN_SRS" "$GEOSITE_CN_SRS" << 'PYEOF'
import json, os, sys

(
    uuid_file,
    ws_file,
    host,
    edge,
    port,
    api_port,
    log_level,
    mux_mode,
    ts_if,
    proxy_cfg,
    tun_cfg,
    ios_cfg,
    proxy_cache,
    tun_cache,
    tun_log_file,
    geoip_cn_srs,
    geosite_cn_srs,
) = sys.argv[1:18]
port = int(port)
api_port = int(api_port)
uuid = open(uuid_file).read().strip()
ws_path = open(ws_file).read().strip()

def make_vless(tag, server):
    out = {
        "type": "vless",
        "tag": tag,
        "server": server,
        "server_port": 443,
        "uuid": uuid,
        "tls": {
            "enabled": True,
            "server_name": host,
            "utls": {
                "enabled": True,
                "fingerprint": "chrome",
            },
        },
        "transport": {
            "type": "ws",
            "path": ws_path,
            "headers": {"Host": host},
            "max_early_data": 2048,
            "early_data_header_name": "Sec-WebSocket-Protocol",
        },
    }
    # smux uses a large 4 MB window and active keepalive pings, avoiding both
    # per-request WS handshake overhead and h2mux's zombie-pool stalls.
    if mux_mode in ("smux", "1", "h2mux", "yamux"):
        proto = "smux" if mux_mode in ("smux", "1") else mux_mode
        out["multiplex"] = {
            "enabled": True,
            "protocol": proto,
            "max_connections": 2,
            "min_streams": 4,
            "padding": True,
        }
    return out

# Diverse 8-edge Cloudflare Anycast pool across FRA, AMS, LAX, SJC, SIN, and Auto DNS.
pool_specs = [
    ("Portugal (Pinned)", edge),
    ("Portugal (FRA 172.67)", "172.67.70.1"),
    ("Portugal (FRA 162.159.136)", "162.159.136.42"),
    ("Portugal (FRA 162.159.138)", "162.159.138.42"),
    ("Portugal (AMS 172.67)", "172.67.180.1"),
    ("Portugal (LAX 198.41)", "198.41.192.1"),
    ("Portugal (SJC 104.16)", "104.16.248.249"),
    ("Portugal (SIN 104.18)", "104.18.32.7"),
    ("Portugal (Auto DNS)", host),
]
seen_servers = set()
edge_outbounds = []
edge_tags = []
for tag, srv in pool_specs:
    if srv in seen_servers:
        continue
    seen_servers.add(srv)
    edge_outbounds.append(make_vless(tag, srv))
    edge_tags.append(tag)

urltest_proxy = {
    "type": "urltest",
    "tag": "proxy",
    "outbounds": edge_tags,
    "url": "https://www.gstatic.com/generate_204",
    "interval": "90s",
    "tolerance": 80,
    "interrupt_exist_connections": False,
}

# Local Nix-bundled binary rule-sets: instant offline startup with zero GitHub dependency.
cn_rule_sets = [
    {
        "tag": "geoip-cn",
        "type": "local",
        "format": "binary",
        "path": geoip_cn_srs,
    },
    {
        "tag": "geosite-cn",
        "type": "local",
        "format": "binary",
        "path": geosite_cn_srs,
    },
]

# Explicit private/CGNAT CIDRs (excludes 198.18.0.0/16 fakeip and 198.19.0.1/30 TUN).
local_cidrs = [
    "10.0.0.0/8",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
]

direct_domain_suffixes = [
    ".local",
    "fagenorn.com",
    "tailscale.com",
    "tailscale.io",
    ".cn",
    "qq.com",
    "wechat.com",
    "weixin.com",
    "alipay.com",
    "alipayobjects.com",
    "antgroup.com",
    "antfin.com",
    "amap.com",
    "autonavi.com",
    "didiglobal.com",
    "xiaojukeji.com",
    "meituan.com",
    "dianping.com",
    "baidu.com",
    "taobao.com",
    "tmall.com",
    "alicdn.com",
    "jd.com",
    "bilibili.com",
    "xiaohongshu.com",
    "ctrip.com",
]

mac_outbounds = [urltest_proxy, *edge_outbounds, {"type": "direct", "tag": "direct"}]
ts_dns_servers = []
ts_dns_rules = []
ts_route_rules = []
if ts_if:
    mac_outbounds.append({
        "type": "direct",
        "tag": "tailscale",
        "bind_interface": ts_if,
        "domain_resolver": "dns-tailscale",
    })
    ts_dns_servers.append({
        "type": "udp",
        "tag": "dns-tailscale",
        "server": "100.100.100.100",
        "bind_interface": ts_if,
    })
    ts_dns_rules.extend([
        {"domain_suffix": [".ts.net"], "server": "dns-tailscale"},
        {"domain_regex": ["^[^.]+$"], "server": "dns-tailscale"},
    ])
    ts_route_rules.extend([
        {"domain_suffix": [".ts.net"], "outbound": "tailscale"},
        {"ip_cidr": ["100.64.0.0/10"], "outbound": "tailscale"},
    ])
else:
    ts_dns_rules.append({"domain_regex": ["^[^.]+$"], "action": "predefined", "rcode": "NXDOMAIN"})
    ts_route_rules.append({"domain_suffix": [".ts.net"], "outbound": "direct"})

proxy_doc = {
    "log": {"level": "warn", "timestamp": True},
    "dns": {
        "servers": [
            # DoH to 223.5.5.5 works on both China Wi-Fi and hotspots that block UDP/53.
            {"type": "https", "tag": "dns-direct", "server": "223.5.5.5"},
            {"type": "https", "tag": "dns-remote", "server": "1.1.1.1", "detour": "proxy"},
            *ts_dns_servers,
        ],
        "rules": ts_dns_rules,
        "final": "dns-direct",
    },
    "inbounds": [
        {
            "type": "mixed",
            "tag": "mixed-in",
            "listen": "127.0.0.1",
            "listen_port": port,
        }
    ],
    "outbounds": mac_outbounds,
    "route": {
        "default_domain_resolver": "dns-direct",
        "rule_set": cn_rule_sets,
        "rules": [
            *ts_route_rules,
            {"domain_suffix": direct_domain_suffixes, "outbound": "direct"},
            {"rule_set": ["geosite-cn"], "outbound": "direct"},
            {"ip_cidr": local_cidrs, "outbound": "direct"},
            {"rule_set": ["geoip-cn"], "outbound": "direct"},
        ],
        "final": "proxy",
    },
    "experimental": {
        "cache_file": {
            "enabled": True,
            "path": proxy_cache,
        },
        "clash_api": {
            "external_controller": f"127.0.0.1:{api_port}",
        },
    },
}

tun_doc = {
    "log": {"level": log_level, "timestamp": True, "output": tun_log_file},
    "dns": {
        "servers": [
            {"type": "https", "tag": "dns-remote", "server": "1.1.1.1", "detour": "proxy"},
            {"type": "https", "tag": "dns-direct", "server": "223.5.5.5"},
            {"type": "fakeip", "tag": "dns-fakeip", "inet4_range": "198.18.0.0/16"},
            *ts_dns_servers,
        ],
        "rules": [
            # Answer Chrome/Chromium .invalid probes and reverse-DNS .arpa locally so they
            # never cross the tunnel or spam logs.
            {"domain_suffix": [".invalid", ".arpa"], "action": "predefined", "rcode": "NXDOMAIN"},
            # Route all *.ts.net (including shared tailnets) and bare hostnames to Tailscale MagicDNS.
            *ts_dns_rules,
            # utun99 is IPv4-only; returning empty NOERROR for AAAA/HTTPS/SVCB avoids
            # GFW AAAA poisoning and prevents 2-3s macOS HTTPS/SVCB DoH stalls.
            {"query_type": ["AAAA", "HTTPS", "SVCB"], "action": "predefined", "rcode": "NOERROR"},
            {"domain_suffix": direct_domain_suffixes, "server": "dns-direct"},
            {"rule_set": ["geosite-cn"], "server": "dns-direct"},
            {"query_type": ["A"], "server": "dns-fakeip"},
        ],
        "final": "dns-remote",
        "strategy": "ipv4_only",
    },
    "inbounds": [
        {
            "type": "tun",
            "tag": "tun-in",
            "interface_name": "utun99",
            # 198.19.0.1/30 sits outside 172.16.0.0/12 (excluded) and 198.18.0.0/16 (fakeip),
            # so 198.19.0.2 is always routed into utun99 for hijack-dns.
            "address": ["198.19.0.1/30"],
            "mtu": 1500,
            "auto_route": True,
            "strict_route": True,
            "route_exclude_address": [
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
                "100.64.0.0/10",
            ],
            "stack": "mixed",
        },
        {
            "type": "mixed",
            "tag": "mixed-in",
            "listen": "127.0.0.1",
            "listen_port": port,
        },
    ],
    "outbounds": mac_outbounds,
    "route": {
        "auto_detect_interface": True,
        "default_domain_resolver": "dns-direct",
        "rule_set": cn_rule_sets,
        "rules": [
            {"action": "sniff"},
            {"protocol": "dns", "action": "hijack-dns"},
            {"protocol": "quic", "action": "reject"},
            {"network": "udp", "port": 443, "action": "reject"},
            {
                "process_name": [
                    "slskd",
                    "Tailscale",
                    "io.tailscale.ipn.macsys.network-extension",
                ],
                "outbound": "direct",
            },
            *ts_route_rules,
            {"domain_suffix": direct_domain_suffixes, "outbound": "direct"},
            {"rule_set": ["geosite-cn"], "outbound": "direct"},
            {"ip_cidr": local_cidrs, "outbound": "direct"},
            {"rule_set": ["geoip-cn"], "outbound": "direct"},
        ],
        "final": "proxy",
    },
    "experimental": {
        "cache_file": {
            "enabled": True,
            "path": tun_cache,
            "store_fakeip": True,
        },
        "clash_api": {
            "external_controller": f"127.0.0.1:{api_port}",
        },
    },
}

# iOS (sing-box SFI) profile: Auto (Fastest) urltest + manual edge selector, smux,
# fakeip (0ms DNS), Alibaba DoH for China cellular/Wi-Fi, and full China split-tunneling.
ios_urltest = {
    "type": "urltest",
    "tag": "Auto (Fastest)",
    "outbounds": edge_tags,
    "url": "https://www.gstatic.com/generate_204",
    "interval": "90s",
    "tolerance": 80,
    "interrupt_exist_connections": False,
}
ios_selector = {
    "type": "selector",
    "tag": "proxy",
    "outbounds": ["Auto (Fastest)", *edge_tags],
    "default": "Auto (Fastest)",
}
ios_doc = {
    "log": {"level": "warn", "timestamp": True},
    "dns": {
        "servers": [
            {"type": "https", "tag": "dns-remote", "server": "1.1.1.1", "detour": "proxy"},
            {"type": "https", "tag": "dns-direct", "server": "223.5.5.5"},
            {"type": "fakeip", "tag": "dns-fakeip", "inet4_range": "198.18.0.0/16"},
        ],
        "rules": [
            {"domain_suffix": [".invalid", ".arpa"], "action": "predefined", "rcode": "NXDOMAIN"},
            {"query_type": ["AAAA", "HTTPS", "SVCB"], "action": "predefined", "rcode": "NOERROR"},
            {"domain_suffix": direct_domain_suffixes, "server": "dns-direct"},
            {"rule_set": ["geosite-cn"], "server": "dns-direct"},
            {"query_type": ["A"], "server": "dns-fakeip"},
        ],
        "final": "dns-remote",
        "strategy": "ipv4_only",
    },
    "inbounds": [
        {
            "type": "tun",
            "tag": "tun-in",
            "address": ["198.19.0.1/30"],
            "auto_route": True,
            "strict_route": True,
            "route_exclude_address": [
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
                "100.64.0.0/10",
            ],
        }
    ],
    "outbounds": [ios_selector, ios_urltest, *edge_outbounds, {"type": "direct", "tag": "direct"}],
    "route": {
        "default_domain_resolver": "dns-direct",
        "rule_set": [
            {
                "tag": "geosite-cn",
                "type": "remote",
                "format": "binary",
                "url": "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-cn.srs",
                "http_client": {"detour": "proxy"},
                "update_interval": "7d",
            },
            {
                "tag": "geoip-cn",
                "type": "remote",
                "format": "binary",
                "url": "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set/geoip-cn.srs",
                "http_client": {"detour": "proxy"},
                "update_interval": "7d",
            },
        ],
        "rules": [
            {"action": "sniff"},
            {"protocol": "dns", "action": "hijack-dns"},
            {"protocol": "quic", "action": "reject"},
            {"network": "udp", "port": 443, "action": "reject"},
            {"domain_suffix": direct_domain_suffixes, "outbound": "direct"},
            {"rule_set": ["geosite-cn"], "outbound": "direct"},
            {"ip_cidr": local_cidrs, "outbound": "direct"},
            {"rule_set": ["geoip-cn"], "outbound": "direct"},
        ],
        "final": "proxy",
    },
    "experimental": {
        "cache_file": {
            "enabled": True,
            "store_fakeip": True,
        }
    },
}

for path, doc in ((proxy_cfg, proxy_doc), (tun_cfg, tun_doc), (ios_cfg, ios_doc)):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=2)
PYEOF
    }

    set_sys_proxy() {
      local mode="$1"
      if [[ "$(uname -s)" != "Darwin" ]]; then
        if [[ "$mode" == "on" ]]; then
          echo "Non-macOS host: export http_proxy=http://127.0.0.1:$PORT https_proxy=http://127.0.0.1:$PORT"
        fi
        return 0
      fi
      for svc in "''${SERVICES[@]}"; do
        if /usr/sbin/networksetup -getinfo "$svc" >/dev/null 2>&1; then
          if [[ "$mode" == "on" ]]; then
            /usr/sbin/networksetup -setwebproxy "$svc" 127.0.0.1 "$PORT"
            /usr/sbin/networksetup -setsecurewebproxy "$svc" 127.0.0.1 "$PORT"
            /usr/sbin/networksetup -setsocksfirewallproxy "$svc" 127.0.0.1 "$PORT"
            /usr/sbin/networksetup -setproxybypassdomains "$svc" \
              localhost 127.0.0.1 "*.local" "169.254/16" \
              "10.0.0.0/8" "172.16.0.0/12" "192.168.0.0/16" \
              "100.64.0.0/10" "*.ts.net" "$HOST"
            /usr/sbin/networksetup -setwebproxystate "$svc" on
            /usr/sbin/networksetup -setsecurewebproxystate "$svc" on
            /usr/sbin/networksetup -setsocksfirewallproxystate "$svc" on
          else
            /usr/sbin/networksetup -setwebproxystate "$svc" off 2>/dev/null || true
            /usr/sbin/networksetup -setsecurewebproxystate "$svc" off 2>/dev/null || true
            /usr/sbin/networksetup -setsocksfirewallproxystate "$svc" off 2>/dev/null || true
          fi
        fi
      done
    }

    is_running() {
      if [[ -f "$PID_FILE" ]]; then
        local pid
        pid=$(cat "$PID_FILE" 2>/dev/null || true)
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
          return 0
        fi
      fi
      return 1
    }

    check_exit_ip() {
      local ip_info
      ip_info=$("$CURL" -s --noproxy "" --max-time 8 -x "http://127.0.0.1:$PORT" https://ipinfo.io/json 2>/dev/null || true)
      if [[ -z "$ip_info" ]]; then
        return 1
      fi
      "$PYTHON" - "$ip_info" << 'PYEOF'
import sys, json
d = json.loads(sys.argv[1])
if not d.get("ip"):
    sys.exit(1)
print(f"Exit IP: {d.get('ip')} ({d.get('city')}, {d.get('country')} - {d.get('org')})")
PYEOF
    }

    wait_for_port() {
      "$PYTHON" - "$PORT" << 'PYEOF'
import socket, sys, time
port = int(sys.argv[1])
deadline = time.time() + 8.0
while time.time() < deadline:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            sys.exit(0)
    except OSError:
        time.sleep(0.15)
sys.exit(1)
PYEOF
    }

    start_proxy() {
      render_configs
      if is_running; then
        echo "sing-box proxy already running (PID $(cat "$PID_FILE"))."
      else
        "$SINGBOX" run -c "$PROXY_CFG" >>"$LOG_FILE" 2>&1 </dev/null &
        echo $! >"$PID_FILE"
        if ! wait_for_port || ! is_running; then
          echo "ERROR: sing-box failed to start. System proxy was NOT changed." >&2
          tail -n 20 "$LOG_FILE" >&2 || true
          local pid
          pid=$(cat "$PID_FILE" 2>/dev/null || true)
          [[ -n "$pid" ]] && kill "$pid" 2>/dev/null || true
          rm -f "$PID_FILE"
          exit 1
        fi
      fi

      if ! check_exit_ip; then
        echo "ERROR: Tunnel health check failed! Stopping sing-box and leaving system proxy OFF." >&2
        local pid
        pid=$(cat "$PID_FILE" 2>/dev/null || true)
        [[ -n "$pid" ]] && kill "$pid" 2>/dev/null || true
        rm -f "$PID_FILE"
        exit 1
      fi

      set_sys_proxy on
      echo "VPN ON — sing-box (PID $(cat "$PID_FILE")) active on 127.0.0.1:$PORT + system proxy enabled."
    }

    stop_proxy() {
      set_sys_proxy off
      if is_running; then
        local pid
        pid=$(cat "$PID_FILE")
        kill "$pid" 2>/dev/null || true
        rm -f "$PID_FILE"
        echo "VPN OFF — stopped sing-box (PID $pid) and disabled system proxy."
      else
        pkill -f "sing-box run -c $PROXY_CFG" 2>/dev/null || true
        rm -f "$PID_FILE"
        echo "VPN OFF — system proxy disabled."
      fi
    }

    dns_reset() {
      if [[ "$(uname -s)" != "Darwin" ]]; then
        return 0
      fi
      sudo /usr/sbin/scutil >/dev/null << SCUTIL
remove $DNS_SCUTIL_KEY
remove $TS_DNS_SCUTIL_KEY
SCUTIL
      /usr/bin/dscacheutil -flushcache 2>/dev/null || true
      sudo /usr/bin/killall -HUP mDNSResponder 2>/dev/null || true
      echo "Cleared TUN DNS overrides ($DNS_SCUTIL_KEY, $TS_DNS_SCUTIL_KEY) and flushed macOS DNS cache."
    }

    run_tun() {
      stop_proxy
      render_configs
      : > "$TUN_LOG_FILE"
      chmod 600 "$TUN_LOG_FILE"
      echo "Starting full system-wide TUN VPN (Ctrl-C to stop cleanly)..."
      echo "Logs: $TUN_LOG_FILE"
      local rc=0
      local ts_if
      ts_if="$(ts_iface)"
      if [[ "$(uname -s)" == "Darwin" ]]; then
        sudo /bin/bash -c '
          set -euo pipefail
          SINGBOX="$1"
          TUN_CFG="$2"
          DNS_KEY="$3"
          TS_DNS_KEY="$4"
          TUN_DNS="$5"
          TS_IF="$6"
          sb_pid=""
          waiter_pid=""

          cleanup() {
            [[ -n "$waiter_pid" ]] && kill "$waiter_pid" 2>/dev/null || true
            /usr/sbin/scutil >/dev/null 2>&1 << SCUTIL || true
remove $DNS_KEY
remove $TS_DNS_KEY
SCUTIL
            /usr/bin/dscacheutil -flushcache 2>/dev/null || true
            /usr/bin/killall -HUP mDNSResponder 2>/dev/null || true
          }

          forward_stop() {
            [[ -n "$sb_pid" ]] && kill -INT "$sb_pid" 2>/dev/null || true
          }

          trap cleanup EXIT
          trap forward_stop INT TERM

          "$SINGBOX" run -c "$TUN_CFG" &
          sb_pid=$!

          (
            for _ in $(seq 1 60); do
              if ! kill -0 "$sb_pid" 2>/dev/null; then
                exit 0
              fi
              if /sbin/ifconfig utun99 >/dev/null 2>&1; then
                # Verify TUN DNS hijack actually answers with a fakeip BEFORE modifying macOS DNS.
                probe=$(/usr/bin/dig +short +time=2 +tries=1 @"$TUN_DNS" probe.china-vpn.test A 2>/dev/null | head -1 || true)
                if [[ "$probe" == 198.18.* ]]; then
                  /usr/sbin/scutil >/dev/null << SCUTIL
d.init
d.add InterfaceName utun99
d.add ServerAddresses * $TUN_DNS
d.add SupplementalMatchDomains * ""
d.add SupplementalMatchOrders * # 50000
d.add SearchOrder # 50000
set $DNS_KEY
SCUTIL
                  if [[ -n "$TS_IF" ]]; then
                    /usr/sbin/scutil >/dev/null << SCUTIL
d.init
d.add InterfaceName $TS_IF
d.add ServerAddresses * 100.100.100.100
d.add SupplementalMatchDomains * ts.net
d.add SupplementalMatchOrders * # 40000
set $TS_DNS_KEY
SCUTIL
                    echo "Tailscale MagicDNS active (*.ts.net -> 100.100.100.100 via $TS_IF)"
                  fi
                  /usr/bin/dscacheutil -flushcache 2>/dev/null || true
                  /usr/bin/killall -HUP mDNSResponder 2>/dev/null || true
                  echo "TUN DNS active ($TUN_DNS -> $probe)"
                  exit 0
                fi
              fi
              sleep 0.25
            done
            echo "WARNING: TUN DNS probe to $TUN_DNS did not return a fakeip; leaving macOS DNS unchanged." >&2
          ) &
          waiter_pid=$!

          rc=0
          while kill -0 "$sb_pid" 2>/dev/null; do
            wait "$sb_pid" && rc=0 || rc=$?
          done
          wait "$waiter_pid" 2>/dev/null || true
          exit "$rc"
        ' _ "$SINGBOX" "$TUN_CFG" "$DNS_SCUTIL_KEY" "$TS_DNS_SCUTIL_KEY" "$TUN_DNS_IP" "$ts_if" || rc=$?
      else
        sudo "$SINGBOX" run -c "$TUN_CFG" || rc=$?
      fi
      if [[ $rc -eq 0 || $rc -eq 130 || $rc -eq 143 ]]; then
        echo "VPN TUN stopped cleanly."
        return 0
      fi
      return $rc
    }

    show_edges() {
      local raw
      raw=$("$CURL" -s --noproxy "*" --max-time 2 "http://127.0.0.1:$API_PORT/proxies" 2>/dev/null || true)
      if [[ -z "$raw" ]]; then
        return 0
      fi
      "$PYTHON" - "$raw" << 'PYEOF'
import json, sys
try:
    proxies = json.loads(sys.argv[1]).get("proxies", {})
except Exception:
    sys.exit(0)
grp = proxies.get("proxy")
if not grp:
    sys.exit(0)
active = grp.get("now") or "(pending)"
print(f"Active edge (urltest): {active}")
for tag in grp.get("all", []):
    hist = proxies.get(tag, {}).get("history") or []
    delay = hist[-1].get("delay", 0) if hist else 0
    mark = "*" if tag == active else " "
    dstr = f"{delay:4d} ms" if delay > 0 else "   --  "
    print(f"  {mark} {tag:28s} {dstr}")
PYEOF
    }

    retest_edges() {
      if ! is_running && ! tun_running; then
        echo "ERROR: Neither TUN nor proxy daemon is running." >&2
        exit 1
      fi
      echo "Probing all edges via live Clash API (127.0.0.1:$API_PORT)..."
      "$PYTHON" - "$API_PORT" << 'PYEOF'
import concurrent.futures, json, sys, urllib.parse, urllib.request

api_port = int(sys.argv[1])
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
base = f"http://127.0.0.1:{api_port}"

try:
    proxies = json.loads(opener.open(f"{base}/proxies", timeout=3).read()).get("proxies", {})
except Exception as e:
    print(f"ERROR: Clash API on 127.0.0.1:{api_port} did not respond (restart 'china-vpn tun' if running an older config).", file=sys.stderr)
    sys.exit(1)

tags = (proxies.get("proxy") or {}).get("all") or []
if not tags:
    print("ERROR: No 'proxy' urltest group found.", file=sys.stderr)
    sys.exit(1)

test_url = urllib.parse.quote("https://www.gstatic.com/generate_204", safe="")

def probe(tag):
    quoted = urllib.parse.quote(tag, safe="")
    u = f"{base}/proxies/{quoted}/delay?url={test_url}&timeout=5000"
    try:
        opener.open(u, timeout=7).read()
    except Exception:
        pass

with concurrent.futures.ThreadPoolExecutor(max_workers=len(tags)) as ex:
    list(ex.map(probe, tags))
PYEOF
      show_edges
    }

    show_status() {
      echo "Configured server/edge: $(current_edge) (SNI: $HOST)"
      if tun_running; then
        echo "TUN mode: RUNNING (utun99, mixed proxy on 127.0.0.1:$PORT, log: $TUN_LOG_FILE)"
      else
        echo "TUN mode: STOPPED"
      fi
      if is_running; then
        echo "Proxy daemon: RUNNING (PID $(cat "$PID_FILE"), port 127.0.0.1:$PORT)"
      else
        echo "Proxy daemon: STOPPED"
      fi
      if [[ "$(uname -s)" == "Darwin" ]]; then
        local wf_state
        wf_state=$(/usr/sbin/networksetup -getwebproxy "Wi-Fi" 2>/dev/null | awk '/^Enabled:/ {print $2}' || echo "Unknown")
        echo "Wi-Fi system proxy: $wf_state"
      fi
      if is_running || tun_running; then
        show_edges
        check_exit_ip || echo "Exit IP check failed"
      fi
    }

    run_test() {
      local temp_pid=""
      if ! is_running && ! tun_running; then
        render_configs
        "$SINGBOX" run -c "$PROXY_CFG" >>"$LOG_FILE" 2>&1 </dev/null &
        temp_pid=$!
        trap '[[ -n "$temp_pid" ]] && kill "$temp_pid" 2>/dev/null || true' RETURN
        sleep 2
      fi
      echo "Testing through 127.0.0.1:$PORT (without changing system proxy)..."
      check_exit_ip || { echo "Exit IP check failed!"; return 1; }
      "$CURL" -s -o /dev/null --max-time 10 -x "http://127.0.0.1:$PORT" \
        -w "YouTube: HTTP %{http_code} | TTFB %{time_starttransfer}s\n" https://www.youtube.com/
      "$CURL" -s -o /dev/null --max-time 25 -x "http://127.0.0.1:$PORT" \
        -w "%{speed_download} %{time_total}\n" "https://speed.cloudflare.com/__down?bytes=10000000" \
        | awk '{
            if ($1+0 > 0) printf "10MB Download: %.1f Mbps (%.2fs)\n", ($1*8)/1000000, $2;
            else print "10MB Download failed";
          }'
    }

    optimize_edge() {
      local iface
      iface="$(phys_iface)"
      if tun_running && [[ -z "$iface" ]]; then
        echo "ERROR: TUN is active and no physical default interface could be detected." >&2
        exit 1
      fi
      if [[ -n "$iface" ]]; then
        echo "Benchmarking Cloudflare Anycast edges directly via $iface (3 probes per top edge)..."
      else
        echo "Benchmarking Cloudflare Anycast edges (3 probes per top edge)..."
      fi
      "$PYTHON" - "$HOST" "$EDGE_FILE" "$CURL" "$iface" << 'PYEOF'
import sys, statistics, subprocess, concurrent.futures

host, edge_file, curl_bin, iface = sys.argv[1:5]
candidates = [
    host,
    "162.159.135.42", "162.159.136.42", "162.159.137.42", "162.159.138.42",
    "162.159.192.1", "162.159.200.1",
    "104.16.0.1", "104.16.248.249",
    "104.17.2.81", "104.17.148.22",
    "104.18.0.1", "104.18.32.7",
    "104.19.240.93", "104.21.16.1",
    "104.26.10.233", "104.27.192.1",
    "172.64.32.1", "172.64.155.1",
    "172.67.70.1", "172.67.180.1",
]

def base_cmd():
    cmd = [curl_bin, "-s", "--noproxy", "*", "--max-time", "5"]
    if iface:
        cmd += ["--interface", iface]
    return cmd

def probe_once(ip):
    cmd = base_cmd() + [
        "-o", "/dev/null",
        "-w", "%{http_code} %{size_download} %{time_appconnect} %{time_starttransfer}",
    ]
    if ip != host:
        cmd += ["--resolve", f"{host}:443:{ip}"]
    cmd.append(f"https://{host}/")
    r = subprocess.run(cmd, capture_output=True, text=True)
    parts = r.stdout.strip().split()
    if len(parts) == 4 and parts[0] == "404" and int(parts[1]) == 0:
        return (float(parts[3]), float(parts[2]))
    return None

def get_colo(ip):
    cmd = base_cmd()
    if ip != host:
        cmd += ["--resolve", f"www.cloudflare.com:443:{ip}"]
    cmd.append("https://www.cloudflare.com/cdn-cgi/trace")
    r = subprocess.run(cmd, capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if line.startswith("colo="):
            return line.split("=", 1)[1].strip()
    return "?"

# Pass 1: quick filter across all candidates
initial = []
with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
    futs = {ex.submit(probe_once, ip): ip for ip in candidates}
    for fut, ip in futs.items():
        res = fut.result()
        if res:
            initial.append((res[0], res[1], ip))

initial.sort()
if not initial:
    print("No verified tunnel-capable Cloudflare edges found. Keeping existing edge.")
    sys.exit(1)

# Pass 2: 2 extra probes + PoP lookup on the top 8 to penalize lossy/jittery edges
top_candidates = initial[:8]

def verify_edge(item):
    t1, tls1, ip = item
    ttfbs = [t1]
    tlss = [tls1]
    failures = 0
    for _ in range(2):
        res = probe_once(ip)
        if res:
            ttfbs.append(res[0])
            tlss.append(res[1])
        else:
            failures += 1
    colo = get_colo(ip)
    return (failures, statistics.median(ttfbs), statistics.median(tlss), len(ttfbs), colo, ip)

verified = []
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
    for res in ex.map(verify_edge, top_candidates):
        verified.append(res)

verified.sort()
print("Top 5 verified Cloudflare edges (all reached eleven-m5 tunnel):")
for failures, ttfb, tls, ok, colo, ip in verified[:5]:
    print(f"  {ip:20s} [{colo:3s}]  {ok}/3 ok | TLS {tls*1000:4.0f} ms | Tunnel TTFB {ttfb*1000:4.0f} ms")

best_fail, best_ttfb, best_tls, best_ok, best_colo, best_ip = verified[0]
with open(edge_file, "w") as f:
    f.write(best_ip + "\n")
print(f"\nSwitched server edge to: {best_ip} [{best_colo}] ({best_ok}/3 ok, Tunnel TTFB {best_ttfb*1000:.0f} ms)")
PYEOF
      render_configs
      if tun_running; then
        echo "TUN mode is active — restart 'china-vpn tun' when ready to use $(current_edge)."
      elif is_running; then
        stop_proxy
        start_proxy
      fi
    }

    reset_ip() {
      rm -f "$EDGE_FILE"
      render_configs
      echo "Reset server edge to default DNS: $HOST"
      if tun_running; then
        echo "TUN mode is active — restart 'china-vpn tun' when ready to apply."
      elif is_running; then
        stop_proxy
        start_proxy
      fi
    }

    print_uri() {
      local edge
      edge="$(current_edge)"
      "$PYTHON" - "$UUID_FILE" "$WS_PATH_FILE" "$HOST" "$edge" << 'PYEOF'
import sys, urllib.parse
uuid_file, ws_file, host, edge = sys.argv[1:5]
uuid = open(uuid_file).read().strip()
ws_path = open(ws_file).read().strip() + "?ed=2048"
q = urllib.parse.urlencode({
    "encryption": "none",
    "security": "tls",
    "sni": host,
    "fp": "chrome",
    "type": "ws",
    "host": host,
    "path": ws_path,
})
print(f"vless://{uuid}@{edge}:443?{q}#eleven-m5-cf")
PYEOF
    }

    render_ios() {
      render_configs
      echo "Updated iOS (sing-box SFI) profile: $IOS_CFG"
      echo "Import via AirDrop or Files into sing-box (Profiles -> New -> Local -> Import)."
    }

    case "''${1:-status}" in
      on|start) start_proxy ;;
      off|stop) stop_proxy ;;
      tun) run_tun ;;
      status) show_status ;;
      retest) retest_edges ;;
      test) run_test ;;
      optimize) optimize_edge ;;
      reset-ip) reset_ip ;;
      dns-reset) dns_reset ;;
      ios) render_ios ;;
      uri) print_uri ;;
      *)
        echo "Usage: china-vpn {on|off|tun|status|retest|test|optimize|reset-ip|dns-reset|ios|uri}"
        exit 1
        ;;
    esac
  '';
in
{
  sops.secrets = {
    "china_vpn_uuid" = { };
    "china_vpn_ws_path" = { };
  };

  home.packages = [
    singBox
    chinaVpn
  ];
}
