{
  config,
  inputs,
  lib,
  pkgs,
  ...
}:
let
  singBox = inputs.nixpkgs-unstable.legacyPackages.${pkgs.stdenv.hostPlatform.system}.sing-box;
  host = "cdn-eu.fagenorn.com";
  uuidPath = config.sops.secrets.china_vpn_uuid.path;
  wsPathFile = config.sops.secrets.china_vpn_ws_path.path;

  chinaVpn = pkgs.writeShellScriptBin "china-vpn" ''
    set -euo pipefail

    SINGBOX="${lib.getExe singBox}"
    PYTHON="${lib.getExe pkgs.python3}"
    CURL="${lib.getExe pkgs.curl}"
    HOST="${host}"
    UUID_FILE="${uuidPath}"
    WS_PATH_FILE="${wsPathFile}"
    STATE_DIR="''${XDG_STATE_HOME:-$HOME/.local/state}/china-vpn"
    PROXY_CFG="$STATE_DIR/client-proxy.json"
    TUN_CFG="$STATE_DIR/client-tun.json"
    EDGE_FILE="$STATE_DIR/edge-ip"
    LOG_FILE="$STATE_DIR/client.log"
    PID_FILE="$STATE_DIR/client.pid"
    PORT=7890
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

    render_configs() {
      if [[ ! -r "$UUID_FILE" || ! -r "$WS_PATH_FILE" ]]; then
        echo "ERROR: sops secrets not decrypted yet ($UUID_FILE / $WS_PATH_FILE)." >&2
        echo "Run 'just switch' or ensure ~/.config/sops/age/keys.txt is present." >&2
        exit 1
      fi
      local edge log_level
      edge="$(current_edge)"
      log_level="''${SING_BOX_LOG_LEVEL:-fatal}"

      "$PYTHON" - "$UUID_FILE" "$WS_PATH_FILE" "$HOST" "$edge" "$PORT" "$log_level" "$PROXY_CFG" "$TUN_CFG" << 'PYEOF'
import json, os, sys

uuid_file, ws_file, host, edge, port, log_level, proxy_cfg, tun_cfg = sys.argv[1:9]
port = int(port)
uuid = open(uuid_file).read().strip()
ws_path = open(ws_file).read().strip()

vless_outbound = {
    "type": "vless",
    "tag": "proxy",
    "server": edge,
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
    "multiplex": {
        "enabled": True,
        "protocol": "h2mux",
        "max_connections": 8,
        "min_streams": 4,
        "padding": True,
    },
    "transport": {
        "type": "ws",
        "path": ws_path,
        "headers": {"Host": host},
        "max_early_data": 2048,
        "early_data_header_name": "Sec-WebSocket-Protocol",
    },
}

proxy_doc = {
    "log": {"level": "warn", "timestamp": True},
    "dns": {
        "servers": [
            {"type": "udp", "tag": "dns-direct", "server": "223.5.5.5"},
            {"type": "udp", "tag": "dns-cf", "server": "1.1.1.1"},
        ],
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
    "outbounds": [vless_outbound, {"type": "direct", "tag": "direct"}],
    "route": {
        "default_domain_resolver": "dns-direct",
        "rules": [
            {"ip_is_private": True, "outbound": "direct"},
            {"ip_cidr": ["100.64.0.0/10"], "outbound": "direct"},
            {"domain_suffix": [".ts.net", ".local", "fagenorn.com"], "outbound": "direct"},
        ],
        "final": "proxy",
    },
}

tun_doc = {
    "log": {"level": log_level, "timestamp": True},
    "dns": {
        "servers": [
            {"type": "https", "tag": "dns-remote", "server": "1.1.1.1", "detour": "proxy"},
            {"type": "udp", "tag": "dns-direct", "server": "223.5.5.5"},
        ],
        "rules": [
            {"domain_suffix": ["fagenorn.com", ".ts.net"], "server": "dns-direct"}
        ],
        "final": "dns-remote",
    },
    "inbounds": [
        {
            "type": "tun",
            "tag": "tun-in",
            "interface_name": "utun99",
            "address": ["172.19.0.1/30"],
            "mtu": 4064,
            "auto_route": True,
            "strict_route": True,
            "route_exclude_address": [
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
                "100.64.0.0/10",
            ],
            "stack": "gvisor",
        },
        {
            "type": "mixed",
            "tag": "mixed-in",
            "listen": "127.0.0.1",
            "listen_port": port,
        },
    ],
    "outbounds": [vless_outbound, {"type": "direct", "tag": "direct"}],
    "route": {
        "auto_detect_interface": True,
        "default_domain_resolver": "dns-direct",
        "rules": [
            {"action": "sniff"},
            {"protocol": "dns", "action": "hijack-dns"},
            {"protocol": "quic", "action": "reject"},
            {"network": "udp", "port": 443, "action": "reject"},
            {"ip_is_private": True, "outbound": "direct"},
            {"ip_cidr": ["100.64.0.0/10"], "outbound": "direct"},
            {"domain_suffix": [".ts.net", ".local", "fagenorn.com"], "outbound": "direct"},
        ],
        "final": "proxy",
    },
}

for path, doc in ((proxy_cfg, proxy_doc), (tun_cfg, tun_doc)):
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

    start_proxy() {
      render_configs
      if is_running; then
        echo "sing-box proxy already running (PID $(cat "$PID_FILE"))."
      else
        "$SINGBOX" run -c "$PROXY_CFG" >>"$LOG_FILE" 2>&1 </dev/null &
        echo $! >"$PID_FILE"
        sleep 1.5
        if ! is_running; then
          echo "ERROR: sing-box failed to start. System proxy was NOT changed." >&2
          tail -n 20 "$LOG_FILE" >&2 || true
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

    run_tun() {
      stop_proxy
      render_configs
      echo "Starting full system-wide TUN VPN (Ctrl-C to stop cleanly)..."
      local rc=0
      sudo "$SINGBOX" run -c "$TUN_CFG" || rc=$?
      if [[ $rc -eq 0 || $rc -eq 130 ]]; then
        echo "VPN TUN stopped cleanly."
        return 0
      fi
      return $rc
    }

    show_status() {
      echo "Configured server/edge: $(current_edge) (SNI: $HOST)"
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
      if is_running; then
        check_exit_ip || echo "Exit IP check failed"
      fi
    }

    run_test() {
      render_configs
      local temp_pid=""
      if ! is_running; then
        "$SINGBOX" run -c "$PROXY_CFG" >>"$LOG_FILE" 2>&1 </dev/null &
        temp_pid=$!
        trap '[[ -n "$temp_pid" ]] && kill "$temp_pid" 2>/dev/null || true' RETURN
        sleep 1.5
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
      if ifconfig utun99 >/dev/null 2>&1; then
        echo "ERROR: Stop 'china-vpn tun' first (Ctrl-C) before running 'china-vpn optimize' so edges are benchmarked directly." >&2
        exit 1
      fi
      echo "Benchmarking Cloudflare Anycast edges that genuinely reach your eleven-m5 tunnel..."
      "$PYTHON" - "$HOST" "$EDGE_FILE" "$CURL" << 'PYEOF'
import sys, subprocess, concurrent.futures

host, edge_file, curl_bin = sys.argv[1:4]
candidates = [
    host,
    "104.16.0.1", "104.16.248.249",
    "104.17.2.81", "104.17.148.22",
    "104.18.0.1", "104.18.32.7",
    "104.19.240.93", "104.21.16.1",
    "104.26.10.233", "104.27.192.1",
    "162.159.135.42", "162.159.192.1", "162.159.200.1",
    "172.64.32.1", "172.64.155.1",
    "172.67.70.1", "172.67.180.1",
]

def probe(ip):
    cmd = [
        curl_bin, "-s", "-o", "/dev/null", "--noproxy", "*", "--max-time", "5",
        "-w", "%{http_code} %{size_download} %{time_appconnect} %{time_starttransfer}",
    ]
    if ip != host:
        cmd += ["--resolve", f"{host}:443:{ip}"]
    cmd.append(f"https://{host}/")
    r = subprocess.run(cmd, capture_output=True, text=True)
    parts = r.stdout.strip().split()
    if len(parts) == 4 and parts[0] == "404" and int(parts[1]) == 0:
        return (float(parts[3]), float(parts[2]), ip)
    return None

results = []
with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
    for res in ex.map(probe, candidates):
        if res:
            results.append(res)

results.sort()
if not results:
    print("No verified tunnel-capable Cloudflare edges found. Keeping existing edge.")
    sys.exit(1)

print("Top 5 verified Cloudflare edges (all reached eleven-m5 tunnel):")
for ttfb, tls, ip in results[:5]:
    print(f"  {ip:20s}  TLS {tls*1000:4.0f} ms | Tunnel TTFB {ttfb*1000:4.0f} ms")

best_ttfb, best_tls, best_ip = results[0]
with open(edge_file, "w") as f:
    f.write(best_ip + "\n")
print(f"\nSwitched server edge to: {best_ip} (Tunnel TTFB {best_ttfb*1000:.0f} ms)")
PYEOF
      render_configs
      if is_running; then
        stop_proxy
        start_proxy
      fi
    }

    reset_ip() {
      rm -f "$EDGE_FILE"
      render_configs
      echo "Reset server edge to default DNS: $HOST"
      if is_running; then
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

    case "''${1:-status}" in
      on|start) start_proxy ;;
      off|stop) stop_proxy ;;
      tun) run_tun ;;
      status) show_status ;;
      test) run_test ;;
      optimize) optimize_edge ;;
      reset-ip) reset_ip ;;
      uri) print_uri ;;
      *)
        echo "Usage: china-vpn {on|off|tun|status|test|optimize|reset-ip|uri}"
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
