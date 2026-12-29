"""Manage and verify the private Tailscale TLS-terminated TCP link from JarBird VPS to eleven-m5 oMLX.

Exposes oMLX strictly inside the tailnet via `tailscale serve --bg --yes --tls-terminated-tcp=<port>
tcp://127.0.0.1:<upstream_port>` on a non-Funnel port (default 8444, outside Tailscale Funnel's
{443, 8443, 10000} allowlist so public internet exposure is structurally impossible), leaving:
- Tailscale Serve port 443 (Workbench guest Unix socket) untouched,
- oMLX bearer API key authentication intact (verified before and after apply, rolling back on failure),
- `com.jarbird.omlx-tunnel` (`cloudflared`) intact as fallback until cutover is verified.

No secret or API key is ever read, printed, or passed in argv.
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

DEFAULT_PORT = 8444
DEFAULT_UPSTREAM_PORT = 8000
DEFAULT_VPS_TAG = "tag:jarbird-prod"
DEFAULT_EXPECTED_CEILING_GIB = 192
# Tailscale Funnel only permits public internet exposure on ports 443, 8443, and 10000.
# Refusing all three makes public exposure via Funnel structurally impossible.
FUNNEL_PORTS = frozenset({443, 8443, 10000})
TAG_PATTERN = re.compile(r"^tag:[a-z0-9][a-z0-9-]*$")
COMMAND_TIMEOUT_SECONDS = 15
PROBE_TIMEOUT_SECONDS = 10


def _run(cmd: list[str], timeout: int = COMMAND_TIMEOUT_SECONDS) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def validate_config_inputs(port: int, upstream_port: int, vps_tag: str) -> None:
    if not (1 <= port <= 65535):
        raise ValueError(f"port must be in 1..65535, got {port}")
    if port in FUNNEL_PORTS:
        raise ValueError(
            f"port {port} is forbidden (Tailscale Funnel-eligible / Workbench reserved: {sorted(FUNNEL_PORTS)})"
        )
    if not (1 <= upstream_port <= 65535):
        raise ValueError(f"upstream port must be in 1..65535, got {upstream_port}")
    if not TAG_PATTERN.fullmatch(vps_tag):
        raise ValueError(f"invalid Tailscale tag: {vps_tag!r}")


def normalize_dns_name(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        raise ValueError("tailscale Self.DNSName is empty")
    dns = raw.strip().rstrip(".").lower()
    if not dns.endswith(".ts.net") or len(dns) <= len(".ts.net"):
        raise ValueError(f"unexpected tailnet DNS name: {raw!r}")
    return dns


def read_tailscale_identity(
    tailscale_bin: str,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run,
) -> dict[str, Any]:
    proc = runner([tailscale_bin, "status", "--json"])
    if proc.returncode != 0:
        raise RuntimeError(f"tailscale status failed (exit {proc.returncode}): {proc.stderr.strip()}")
    data = json.loads(proc.stdout)
    self_node = data.get("Self") or {}
    dns_name = normalize_dns_name(self_node.get("DNSName"))
    ips = [ip for ip in (self_node.get("TailscaleIPs") or []) if isinstance(ip, str) and ip]
    if not ips:
        raise RuntimeError("tailscale Self.TailscaleIPs is empty")
    ipv4 = next((ip for ip in ips if ":" not in ip), None)
    ipv6 = next((ip for ip in ips if ":" in ip), None)
    cap_map = self_node.get("CapMap")
    caps = self_node.get("Capabilities")
    https_capable = (isinstance(cap_map, dict) and "https" in cap_map) or (
        isinstance(caps, list) and "https" in caps
    )
    return {
        "online": bool(self_node.get("Online")),
        "backend_state": data.get("BackendState"),
        "dns_name": dns_name,
        "tailscale_ips": ips,
        "ipv4": ipv4,
        "ipv6": ipv6,
        "https_capable": https_capable,
    }


def read_serve_config(
    tailscale_bin: str,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run,
) -> dict[str, Any]:
    proc = runner([tailscale_bin, "serve", "status", "--json"])
    if proc.returncode != 0:
        raise RuntimeError(f"tailscale serve status failed (exit {proc.returncode}): {proc.stderr.strip()}")
    raw = proc.stdout.strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError("tailscale serve status did not return a JSON object")
    return data


def port_443_snapshot(serve_cfg: dict[str, Any], dns_name: str) -> dict[str, Any]:
    tcp = (serve_cfg.get("TCP") or {}).get("443")
    web = (serve_cfg.get("Web") or {}).get(f"{dns_name}:443")
    return {"tcp_443": tcp, "web_443": web}


def _allow_funnel_matches_port(allow: Any, dns_name: str, port: int) -> bool:
    if allow is None:
        return False
    if not isinstance(allow, dict):
        # Fail closed on unexpected non-dict AllowFunnel shapes.
        return True
    suffix = f":{port}"
    target_key = f"{dns_name}:{port}"
    for key, enabled in allow.items():
        if not enabled:
            continue
        norm = str(key).strip().lower()
        if norm == target_key or norm.endswith(suffix):
            return True
    return False


def funnel_enabled_for_port(serve_cfg: dict[str, Any], dns_name: str, port: int) -> bool:
    if _allow_funnel_matches_port(serve_cfg.get("AllowFunnel"), dns_name, port):
        return True
    foreground = serve_cfg.get("Foreground")
    if foreground is not None:
        if not isinstance(foreground, dict):
            return True
        for session_cfg in foreground.values():
            if not isinstance(session_cfg, dict):
                return True
            if _allow_funnel_matches_port(session_cfg.get("AllowFunnel"), dns_name, port):
                return True
    return False


def validate_serve_config(
    serve_cfg: dict[str, Any],
    dns_name: str,
    port: int,
    upstream_port: int,
) -> list[str]:
    """Return a list of problems with the Tailscale Serve config for the private link."""
    errors: list[str] = []
    if port in FUNNEL_PORTS:
        errors.append(f"port {port} is a Tailscale Funnel-eligible / reserved port")
    if funnel_enabled_for_port(serve_cfg, dns_name, port):
        errors.append(f"Tailscale Funnel is enabled for port {port} (must stay tailnet-only)")
    tcp_map = serve_cfg.get("TCP")
    if not isinstance(tcp_map, dict) or str(port) not in tcp_map:
        errors.append(f"port {port} is not configured in tailscale serve TCP handlers")
        return errors
    entry = tcp_map[str(port)]
    if not isinstance(entry, dict):
        errors.append(f"port {port} serve entry is malformed")
        return errors
    expected_target = f"127.0.0.1:{upstream_port}"
    actual_target = entry.get("TCPForward")
    if actual_target != expected_target:
        errors.append(f"port {port} TCPForward is {actual_target!r}, expected {expected_target!r}")
    actual_tls = entry.get("TerminateTLS")
    if actual_tls != dns_name:
        errors.append(f"port {port} TerminateTLS is {actual_tls!r}, expected {dns_name!r}")
    return errors


def verify_loopback_unauth_refusal(
    upstream_port: int,
    timeout: int = PROBE_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Verify local oMLX on 127.0.0.1:<upstream_port> refuses unauthenticated /v1/models with HTTP 401."""
    conn = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=timeout)
    try:
        conn.request("GET", "/v1/models", headers={"User-Agent": "omlx-private-link-probe/1.0"})
        resp = conn.getresponse()
        status = resp.status
        resp.read()
        if status == 401:
            return True, f"loopback 127.0.0.1:{upstream_port}/v1/models refused unauthenticated request with HTTP 401"
        return False, f"loopback expected HTTP 401 without Bearer token, got HTTP {status}"
    except Exception as exc:  # noqa: BLE001
        return False, f"loopback probe failed: {type(exc).__name__}: {exc}"
    finally:
        conn.close()


def verify_unauth_refusal(
    dns_name: str,
    connect_ip: str,
    port: int,
    timeout: int = PROBE_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Verify valid CA-trusted TLS on https://<dns_name>:<port>/v1/models and HTTP 401 without Bearer auth."""
    ctx = ssl.create_default_context()
    raw_sock: socket.socket | None = None
    tls_sock: ssl.SSLSocket | None = None
    try:
        raw_sock = socket.create_connection((connect_ip, port), timeout=timeout)
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=dns_name)
        req = (
            f"GET /v1/models HTTP/1.1\r\n"
            f"Host: {dns_name}:{port}\r\n"
            f"User-Agent: omlx-private-link-probe/1.0\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        tls_sock.sendall(req)
        resp = http.client.HTTPResponse(tls_sock)
        resp.begin()
        status = resp.status
        resp.close()
        if status == 401:
            return True, f"TLS verified for {dns_name} and unauthenticated /v1/models refused with HTTP 401"
        return False, f"expected HTTP 401 without Bearer token, got HTTP {status}"
    except Exception as exc:  # noqa: BLE001
        return False, f"HTTPS probe failed: {type(exc).__name__}: {exc}"
    finally:
        if tls_sock is not None:
            try:
                tls_sock.close()
            except OSError:
                pass
        elif raw_sock is not None:
            try:
                raw_sock.close()
            except OSError:
                pass


def check_launchd_loaded(
    label: str,
    launchctl_bin: str = "/bin/launchctl",
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run,
) -> tuple[bool, str]:
    proc = runner([launchctl_bin, "print", f"system/{label}"])
    if proc.returncode != 0:
        return False, f"system/{label} not loaded"
    state_match = re.search(r"^\s*state = (.+)$", proc.stdout, re.MULTILINE)
    state = state_match.group(1).strip() if state_match else "unknown"
    if state != "running":
        return False, f"system/{label} is not running (state={state})"
    return True, f"system/{label} running"


def check_pmset_ac_sleep(
    pmset_bin: str = "/usr/bin/pmset",
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run,
) -> tuple[bool, str]:
    proc = runner([pmset_bin, "-g", "custom"])
    if proc.returncode != 0:
        return False, f"pmset failed (exit {proc.returncode})"
    in_ac = False
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("AC Power:"):
            in_ac = True
            continue
        if stripped.endswith(":") and not stripped.startswith("AC Power:"):
            in_ac = False
            continue
        if in_ac:
            match = re.match(r"^sleep\s+(\d+)\b", stripped)
            if match:
                val = int(match.group(1))
                if val == 0:
                    return True, "AC Power sleep=0"
                return False, f"AC Power sleep={val} (expected 0)"
    return False, "could not read AC Power sleep from pmset"


def check_omlx_settings(
    state_dir: Path,
    expected_ceiling_gib: int = DEFAULT_EXPECTED_CEILING_GIB,
) -> dict[str, tuple[bool, str]]:
    settings_path = state_dir / "settings.json"
    if not settings_path.exists():
        return {
            "omlx_memory_ceiling": (False, f"{settings_path} missing"),
            "omlx_burst_decode": (False, f"{settings_path} missing"),
        }
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        msg = f"cannot read {settings_path}: {exc}"
        return {
            "omlx_memory_ceiling": (False, msg),
            "omlx_burst_decode": (False, msg),
        }
    memory = data.get("memory") or {}
    tier = memory.get("memory_guard_tier")
    ceiling = memory.get("memory_guard_custom_ceiling_gb")
    mem_ok = tier == "custom" and ceiling is not None and float(ceiling) == float(expected_ceiling_gib)
    mem_msg = f"memory_guard_tier={tier!r}, ceiling_gb={ceiling!r} (expected 'custom', {expected_ceiling_gib})"

    server = data.get("server") or {}
    burst = server.get("burst_decode_mode")
    burst_ok = burst == "off"
    burst_msg = f"burst_decode_mode={burst!r} (expected 'off')"
    return {
        "omlx_memory_ceiling": (mem_ok, mem_msg),
        "omlx_burst_decode": (burst_ok, burst_msg),
    }


def render_acl_snippet(
    ipv4: str,
    ipv6: str | None = None,
    port: int = DEFAULT_PORT,
    vps_tag: str = DEFAULT_VPS_TAG,
) -> dict[str, Any]:
    """Generate a strict least-privilege Tailscale ACL policy snippet with built-in IPv4/IPv6 deny tests."""
    validate_config_inputs(port, DEFAULT_UPSTREAM_PORT, vps_tag)
    ipaddress.IPv4Address(ipv4)
    if ipv6 is not None:
        ipaddress.IPv6Address(ipv6)

    hosts: dict[str, str] = {"eleven-m5": ipv4}
    dst_hosts = ["eleven-m5"]
    accept_tests = [f"eleven-m5:{port}"]
    deny_tests = [
        "eleven-m5:22",
        "eleven-m5:443",
        "eleven-m5:8000",
        "eleven-m5:27184",
        "100.64.0.1:443",
    ]
    if ipv6:
        hosts["eleven-m5-v6"] = ipv6
        dst_hosts.append("eleven-m5-v6")
        accept_tests.append(f"eleven-m5-v6:{port}")
        deny_tests.extend(
            [
                "eleven-m5-v6:22",
                "eleven-m5-v6:443",
                "eleven-m5-v6:8000",
                "eleven-m5-v6:27184",
            ]
        )

    return {
        "tagOwners": {
            vps_tag: ["autogroup:admin"],
        },
        "hosts": hosts,
        "grants": [
            {
                "src": ["autogroup:member"],
                "dst": ["*"],
                "ip": ["*"],
            },
            {
                "src": [vps_tag],
                "dst": dst_hosts,
                "ip": [f"tcp:{port}"],
            },
        ],
        "tests": [
            {
                "src": vps_tag,
                "accept": accept_tests,
                "deny": deny_tests,
            }
        ],
    }


def apply_link(
    *,
    tailscale_bin: str,
    port: int,
    upstream_port: int,
    wait_online_seconds: int = 0,
    probe: bool = True,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run,
    probe_fn: Callable[[str, str, int], tuple[bool, str]] = verify_unauth_refusal,
    loopback_probe_fn: Callable[[int], tuple[bool, str]] = verify_loopback_unauth_refusal,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    validate_config_inputs(port, upstream_port, DEFAULT_VPS_TAG)

    deadline = time.monotonic() + max(0, wait_online_seconds)
    identity: dict[str, Any] | None = None
    last_err: str | None = None
    while True:
        try:
            identity = read_tailscale_identity(tailscale_bin, runner=runner)
            if identity["online"]:
                break
            last_err = f"tailscale node is not online (state={identity['backend_state']!r})"
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        if time.monotonic() >= deadline:
            raise RuntimeError(last_err or "tailscale did not come online")
        sleep_fn(2.0)

    assert identity is not None
    if not identity["https_capable"]:
        raise RuntimeError("tailnet HTTPS certificates capability is not enabled on this node")

    if probe:
        lb_ok, lb_detail = loopback_probe_fn(upstream_port)
        if not lb_ok:
            raise RuntimeError(f"pre-apply loopback auth check failed (not opening port {port}): {lb_detail}")

    before_cfg = read_serve_config(tailscale_bin, runner=runner)
    if funnel_enabled_for_port(before_cfg, identity["dns_name"], port):
        raise RuntimeError(f"refusing to apply: Tailscale Funnel is already enabled on port {port}")
    before_443 = port_443_snapshot(before_cfg, identity["dns_name"])

    already_configured = not validate_serve_config(before_cfg, identity["dns_name"], port, upstream_port)
    mutated = False
    if not already_configured:
        cmd = [
            tailscale_bin,
            "serve",
            "--bg",
            "--yes",
            f"--tls-terminated-tcp={port}",
            f"tcp://127.0.0.1:{upstream_port}",
        ]
        proc = runner(cmd)
        if proc.returncode != 0:
            raise RuntimeError(f"tailscale serve apply failed (exit {proc.returncode}): {proc.stderr.strip()}")
        mutated = True

    def _rollback_if_mutated() -> None:
        if mutated:
            try:
                runner([tailscale_bin, "serve", f"--tls-terminated-tcp={port}", "off"])
            except Exception:  # noqa: BLE001
                pass

    try:
        after_cfg = read_serve_config(tailscale_bin, runner=runner)
        errors = validate_serve_config(after_cfg, identity["dns_name"], port, upstream_port)
        if errors:
            raise RuntimeError("post-apply serve validation failed: " + "; ".join(errors))
        after_443 = port_443_snapshot(after_cfg, identity["dns_name"])
        if before_443 != after_443:
            raise RuntimeError("post-apply safety check failed: port 443 serve configuration changed")

        probe_result: dict[str, Any] | None = None
        if probe:
            connect_ip = identity["ipv4"] or identity["tailscale_ips"][0]
            ok, detail = probe_fn(identity["dns_name"], connect_ip, port)
            probe_result = {"ok": ok, "detail": detail}
            if not ok:
                raise RuntimeError(f"post-apply TLS/auth probe failed: {detail}")
    except Exception:
        _rollback_if_mutated()
        raise

    return {
        "action": "apply",
        "changed": mutated,
        "endpoint": f"https://{identity['dns_name']}:{port}",
        "target": f"tcp://127.0.0.1:{upstream_port}",
        "tailscale_ip": identity["ipv4"] or identity["tailscale_ips"][0],
        "funnel_disabled": True,
        "port_443_preserved": True,
        "probe": probe_result,
    }


def remove_link(
    *,
    tailscale_bin: str,
    port: int,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run,
) -> dict[str, Any]:
    validate_config_inputs(port, DEFAULT_UPSTREAM_PORT, DEFAULT_VPS_TAG)
    identity = read_tailscale_identity(tailscale_bin, runner=runner)
    before_cfg = read_serve_config(tailscale_bin, runner=runner)
    before_443 = port_443_snapshot(before_cfg, identity["dns_name"])

    proc = runner([tailscale_bin, "serve", f"--tls-terminated-tcp={port}", "off"])
    if proc.returncode != 0:
        raise RuntimeError(f"tailscale serve remove failed (exit {proc.returncode}): {proc.stderr.strip()}")

    after_cfg = read_serve_config(tailscale_bin, runner=runner)
    after_443 = port_443_snapshot(after_cfg, identity["dns_name"])
    if before_443 != after_443:
        raise RuntimeError("post-remove safety check failed: port 443 serve configuration changed")
    if str(port) in (after_cfg.get("TCP") or {}):
        raise RuntimeError(f"port {port} still present after remove")

    return {
        "action": "remove",
        "port": port,
        "port_443_preserved": True,
    }


def collect_status(
    *,
    tailscale_bin: str,
    port: int,
    upstream_port: int,
    state_dir: Path,
    expected_ceiling_gib: int = DEFAULT_EXPECTED_CEILING_GIB,
    probe: bool = True,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run,
    probe_fn: Callable[[str, str, int], tuple[bool, str]] = verify_unauth_refusal,
) -> dict[str, Any]:
    validate_config_inputs(port, upstream_port, DEFAULT_VPS_TAG)
    checks: dict[str, dict[str, Any]] = {}

    def record(name: str, ok: bool, detail: str, *, required: bool = True) -> None:
        checks[name] = {"ok": ok, "detail": detail, "required": required}

    identity: dict[str, Any] | None = None
    try:
        identity = read_tailscale_identity(tailscale_bin, runner=runner)
        record(
            "tailscale_online",
            identity["online"] and identity["https_capable"],
            f"online={identity['online']} https={identity['https_capable']} dns={identity['dns_name']} ip={identity['ipv4']}",
        )
    except Exception as exc:  # noqa: BLE001
        record("tailscale_online", False, str(exc))

    if identity is not None:
        try:
            serve_cfg = read_serve_config(tailscale_bin, runner=runner)
            errors = validate_serve_config(serve_cfg, identity["dns_name"], port, upstream_port)
            if errors:
                record("tailscale_serve_private_link", False, "; ".join(errors))
            else:
                record(
                    "tailscale_serve_private_link",
                    True,
                    f"https://{identity['dns_name']}:{port} -> 127.0.0.1:{upstream_port} (TLS-terminated TCP, Funnel OFF)",
                )
            p443 = port_443_snapshot(serve_cfg, identity["dns_name"])
            has_443 = p443["tcp_443"] is not None
            record(
                "workbench_port_443",
                True,
                "present (preserved)" if has_443 else "not configured",
                required=False,
            )
            if probe and not errors:
                connect_ip = identity["ipv4"] or identity["tailscale_ips"][0]
                ok, detail = probe_fn(identity["dns_name"], connect_ip, port)
                record("tls_and_bearer_auth", ok, detail)
            elif probe:
                record("tls_and_bearer_auth", False, "skipped because serve listener is not valid")
        except Exception as exc:  # noqa: BLE001
            record("tailscale_serve_private_link", False, str(exc))

    for name, label, required in (
        ("launchd_tailscaled", "com.tailscale.tailscaled", True),
        ("launchd_omlx", "org.nixos.omlx", True),
        ("fallback_cloudflared_tunnel", "com.jarbird.omlx-tunnel", False),
    ):
        ok, detail = check_launchd_loaded(label, runner=runner)
        record(name, ok, detail, required=required)

    sleep_ok, sleep_detail = check_pmset_ac_sleep(runner=runner)
    record("ac_power_no_sleep", sleep_ok, sleep_detail, required=True)

    for key, (ok, detail) in check_omlx_settings(state_dir, expected_ceiling_gib).items():
        record(key, ok, detail, required=True)

    all_required_ok = all(item["ok"] for item in checks.values() if item["required"])
    return {
        "ok": all_required_ok,
        "endpoint": f"https://{identity['dns_name']}:{port}" if identity else None,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tailscale-bin", default="/run/current-system/sw/bin/tailscale")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--upstream-port", type=int, default=DEFAULT_UPSTREAM_PORT)
    parser.add_argument("--vps-tag", default=DEFAULT_VPS_TAG)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".omlx")
    parser.add_argument("--expected-ceiling-gib", type=int, default=DEFAULT_EXPECTED_CEILING_GIB)
    sub = parser.add_subparsers(dest="command", required=True)

    p_apply = sub.add_parser("apply", help="Enable tailnet-only TLS-terminated TCP serve for oMLX")
    p_apply.add_argument("--wait-online-seconds", type=int, default=0)
    p_apply.add_argument("--no-probe", action="store_true")

    p_status = sub.add_parser("status", help="Verify private link, TLS/auth, Funnel-off, fallback, and boot resilience")
    p_status.add_argument("--no-probe", action="store_true")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    sub.add_parser("remove", help="Disable ONLY the private oMLX serve port (never touches port 443)")

    p_acl = sub.add_parser("acl-snippet", help="Print least-privilege Tailscale ACL JSON with built-in deny tests")
    p_acl.add_argument("--ipv4", help="Override eleven-m5 Tailscale IPv4")
    p_acl.add_argument("--ipv6", help="Override eleven-m5 Tailscale IPv6")

    args = parser.parse_args(argv)

    try:
        validate_config_inputs(args.port, args.upstream_port, args.vps_tag)

        if args.command == "apply":
            res = apply_link(
                tailscale_bin=args.tailscale_bin,
                port=args.port,
                upstream_port=args.upstream_port,
                wait_online_seconds=args.wait_online_seconds,
                probe=not args.no_probe,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0

        if args.command == "remove":
            res = remove_link(
                tailscale_bin=args.tailscale_bin,
                port=args.port,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0

        if args.command == "acl-snippet":
            ipv4 = args.ipv4
            ipv6 = args.ipv6
            if not ipv4:
                identity = read_tailscale_identity(args.tailscale_bin)
                ipv4 = identity["ipv4"]
                ipv6 = ipv6 or identity["ipv6"]
            if not ipv4:
                raise RuntimeError("could not determine eleven-m5 Tailscale IPv4 address")
            snippet = render_acl_snippet(ipv4=ipv4, ipv6=ipv6, port=args.port, vps_tag=args.vps_tag)
            print(json.dumps(snippet, indent=2))
            return 0

        if args.command == "status":
            res = collect_status(
                tailscale_bin=args.tailscale_bin,
                port=args.port,
                upstream_port=args.upstream_port,
                state_dir=args.state_dir,
                expected_ceiling_gib=args.expected_ceiling_gib,
                probe=not args.no_probe,
            )
            if args.as_json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                for name, info in res["checks"].items():
                    tag = "ok" if info["ok"] else ("FAIL" if info["required"] else "WARN")
                    print(f"{tag:4s} {name}: {info['detail']}")
            return 0 if res["ok"] else 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"jarbird-omlx-private-link: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
