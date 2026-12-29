"""Staged private Tailscale direct link from JarBird VPS to eleven-m5 oMLX.

Tests both the nix-darwin declaration (via tests/host_readings.py) and the real
`hosts/darwin/eleven-m5/jarbird-private-link.py` tool across security, rollback,
Funnel-impossibility, and boot-resilience invariants.
Run: just test-files tests/test_jarbird_private_link.py
"""

import http.server
import importlib.util
import io
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from . import host_readings

TIER = "integration"

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "hosts/darwin/eleven-m5/jarbird-private-link.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("jarbird_private_link", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


JPL = _load_module()

SAMPLE_STATUS = {
    "BackendState": "Running",
    "Self": {
        "Online": True,
        "DNSName": "eleven-m5.tail9eece7.ts.net.",
        "TailscaleIPs": ["100.114.0.34", "fd7a:115c:a1e0::4236:23"],
        "CapMap": {"https": []},
    },
}

WORKBENCH_443 = {
    "TCP": {"443": {"HTTPS": True}},
    "Web": {
        "eleven-m5.tail9eece7.ts.net:443": {
            "Handlers": {"/": {"Proxy": "unix:/Users/anis/.agents/state/console/guest/guest.sock"}}
        }
    },
}

ACTIVE_8444_AND_443 = {
    "TCP": {
        "443": {"HTTPS": True},
        "8444": {
            "TCPForward": "127.0.0.1:8000",
            "TerminateTLS": "eleven-m5.tail9eece7.ts.net",
        },
    },
    "Web": WORKBENCH_443["Web"],
}


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class JarBirdPrivateLinkDeclarationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "jarbird-private-link")

    def test_private_link_is_staged_disabled_on_non_funnel_port_and_wrapper_locks_subcommand(self):
        self.assertIs(self.got["enable"], False)
        self.assertIs(self.got["daemonEnabled"], False)
        self.assertIsNone(self.got["daemonCommand"])
        self.assertIn("jarbird-omlx-private-link", self.got["systemPackages"])
        self.assertEqual(self.got["port"], 8444)
        self.assertNotIn(self.got["port"], {443, 8443, 10000})
        self.assertEqual(self.got["upstreamPort"], 8000)
        self.assertEqual(self.got["vpsTag"], "tag:jarbird-prod")
        self.assertEqual(self.got["expectedCeilingGiB"], 192)
        self.assertIs(self.got["tailscaleEnabled"], True)
        self.assertEqual(self.got["sleepComputer"], "never")
        self.assertIn("apply --wait-online-seconds 120 --no-probe", self.got["reconcileText"])
        # Wrapper must reject pre-subcommand flag overrides before exec-ing Python.
        self.assertIn("apply|status|remove|acl-snippet|-h|--help", self.got["cliText"])

    def test_wrapper_script_rejects_pre_subcommand_flag_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "omlx-private-link"
            # Replace final exec line with a no-op so we test the real wrapper guard shell logic.
            guarded = self.got["cliText"].split("\nexec ", 1)[0] + "\necho ALLOWED\n"
            script.write_text("#!/bin/sh\n" + guarded, encoding="utf-8")
            script.chmod(0o755)

            for bad_argv in (
                ["--port", "443", "remove"],
                ["--upstream-port", "22", "apply"],
                ["--tailscale-bin", "/tmp/evil", "apply"],
            ):
                with self.subTest(bad_argv=bad_argv):
                    proc = subprocess.run([str(script), *bad_argv], text=True, capture_output=True)
                    self.assertEqual(proc.returncode, 2)
                    self.assertIn("first argument must be a subcommand", proc.stderr)

            ok = subprocess.run([str(script), "status", "--json"], text=True, capture_output=True)
            self.assertEqual(ok.returncode, 0)
            self.assertEqual(ok.stdout.strip(), "ALLOWED")


class JarBirdPrivateLinkBehaviorTest(unittest.TestCase):
    def test_apply_uses_tls_terminated_tcp_yes_preserves_443_and_skips_when_already_converged(self):
        commands: list[list[str]] = []
        serve_state = [WORKBENCH_443]

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            commands.append(cmd)
            if cmd[1:] == ["status", "--json"]:
                return _cp(json.dumps(SAMPLE_STATUS))
            if cmd[1:] == ["serve", "status", "--json"]:
                return _cp(json.dumps(serve_state[0]))
            if cmd[1:4] == ["serve", "--bg", "--yes"]:
                serve_state[0] = ACTIVE_8444_AND_443
                return _cp("")
            raise AssertionError(f"unexpected command: {cmd}")

        result = JPL.apply_link(
            tailscale_bin="/usr/bin/tailscale",
            port=8444,
            upstream_port=8000,
            probe=True,
            runner=fake_runner,
            loopback_probe_fn=lambda p: (True, f"401 on 127.0.0.1:{p}"),
            probe_fn=lambda dns, ip, port: (True, f"401 on {dns} ({ip}:{port})"),
        )
        self.assertTrue(result["changed"])
        self.assertEqual(result["endpoint"], "https://eleven-m5.tail9eece7.ts.net:8444")
        self.assertEqual(result["target"], "tcp://127.0.0.1:8000")
        self.assertTrue(result["funnel_disabled"])
        self.assertTrue(result["port_443_preserved"])
        apply_cmd = next(c for c in commands if "--tls-terminated-tcp=8444" in c)
        self.assertEqual(
            apply_cmd,
            ["/usr/bin/tailscale", "serve", "--bg", "--yes", "--tls-terminated-tcp=8444", "tcp://127.0.0.1:8000"],
        )
        for cmd in commands:
            self.assertNotIn("funnel", cmd)
            self.assertNotIn("--funnel", cmd)
            self.assertNotIn("reset", cmd)

        # Second apply is idempotent and does not invoke mutating `tailscale serve --bg`.
        commands.clear()
        second = JPL.apply_link(
            tailscale_bin="/usr/bin/tailscale",
            port=8444,
            upstream_port=8000,
            probe=True,
            runner=fake_runner,
            loopback_probe_fn=lambda p: (True, "401"),
            probe_fn=lambda dns, ip, port: (True, "401"),
        )
        self.assertFalse(second["changed"])
        self.assertFalse(any("--bg" in c for c in commands))

    def test_apply_rolls_back_serve_port_when_post_apply_probe_fails(self):
        commands: list[list[str]] = []
        serve_state = [WORKBENCH_443]

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            commands.append(cmd)
            if cmd[1:] == ["status", "--json"]:
                return _cp(json.dumps(SAMPLE_STATUS))
            if cmd[1:] == ["serve", "status", "--json"]:
                return _cp(json.dumps(serve_state[0]))
            if cmd[1:4] == ["serve", "--bg", "--yes"]:
                serve_state[0] = ACTIVE_8444_AND_443
                return _cp("")
            if cmd[1:] == ["serve", "--tls-terminated-tcp=8444", "off"]:
                serve_state[0] = WORKBENCH_443
                return _cp("")
            raise AssertionError(f"unexpected command: {cmd}")

        with self.assertRaisesRegex(RuntimeError, "HTTP 200"):
            JPL.apply_link(
                tailscale_bin="/usr/bin/tailscale",
                port=8444,
                upstream_port=8000,
                probe=True,
                runner=fake_runner,
                loopback_probe_fn=lambda p: (True, "401"),
                probe_fn=lambda dns, ip, port: (False, "expected HTTP 401 without Bearer token, got HTTP 200"),
            )
        # Must roll back port 8444 immediately so an unauthenticated backend is never left exposed.
        self.assertIn(["/usr/bin/tailscale", "serve", "--tls-terminated-tcp=8444", "off"], commands)
        self.assertEqual(serve_state[0], WORKBENCH_443)

    def test_apply_refuses_before_opening_port_if_loopback_auth_check_fails(self):
        commands: list[list[str]] = []

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            commands.append(cmd)
            if cmd[1:] == ["status", "--json"]:
                return _cp(json.dumps(SAMPLE_STATUS))
            raise AssertionError(f"must not call serve when loopback auth check fails: {cmd}")

        with self.assertRaisesRegex(RuntimeError, "pre-apply loopback auth check failed"):
            JPL.apply_link(
                tailscale_bin="/usr/bin/tailscale",
                port=8444,
                upstream_port=8000,
                probe=True,
                runner=fake_runner,
                loopback_probe_fn=lambda p: (False, "got HTTP 200"),
            )
        self.assertEqual(len(commands), 1)

    def test_apply_waits_for_tailscale_to_come_online(self):
        attempts = [0]
        sleeps: list[float] = []
        serve_state = [WORKBENCH_443]

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            if cmd[1:] == ["status", "--json"]:
                attempts[0] += 1
                if attempts[0] < 3:
                    offline = {**SAMPLE_STATUS, "BackendState": "Starting", "Self": {**SAMPLE_STATUS["Self"], "Online": False}}
                    return _cp(json.dumps(offline))
                return _cp(json.dumps(SAMPLE_STATUS))
            if cmd[1:] == ["serve", "status", "--json"]:
                return _cp(json.dumps(serve_state[0]))
            if cmd[1:4] == ["serve", "--bg", "--yes"]:
                serve_state[0] = ACTIVE_8444_AND_443
                return _cp("")
            raise AssertionError(f"unexpected command: {cmd}")

        res = JPL.apply_link(
            tailscale_bin="/usr/bin/tailscale",
            port=8444,
            upstream_port=8000,
            wait_online_seconds=30,
            probe=False,
            runner=fake_runner,
            sleep_fn=sleeps.append,
        )
        self.assertTrue(res["changed"])
        self.assertEqual(attempts[0], 3)
        self.assertEqual(len(sleeps), 2)

    def test_funnel_detection_checks_foreground_and_fails_closed_on_malformed_types(self):
        dns = "eleven-m5.tail9eece7.ts.net"
        self.assertFalse(JPL.funnel_enabled_for_port(ACTIVE_8444_AND_443, dns, 8444))
        self.assertTrue(
            JPL.funnel_enabled_for_port({"AllowFunnel": {"ELEVEN-M5.TAIL9EECE7.TS.NET:8444 ": True}}, dns, 8444)
        )
        self.assertTrue(
            JPL.funnel_enabled_for_port(
                {"Foreground": {"sess1": {"AllowFunnel": {f"{dns}:8444": True}}}}, dns, 8444
            )
        )
        self.assertTrue(JPL.funnel_enabled_for_port({"AllowFunnel": "unexpected"}, dns, 8444))
        self.assertTrue(JPL.funnel_enabled_for_port({"Foreground": ["bad"]}, dns, 8444))

    def test_loopback_probe_and_tls_probe_real_sockets(self):
        # Spin up a real ephemeral loopback HTTP server returning 401, then 200.
        status_code = [401]

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(status_code[0])
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A002
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ok_401, _ = JPL.verify_loopback_unauth_refusal(port)
            self.assertTrue(ok_401)
            status_code[0] = 200
            ok_200, detail = JPL.verify_loopback_unauth_refusal(port)
            self.assertFalse(ok_200)
            self.assertIn("200", detail)
        finally:
            server.shutdown()
            server.server_close()

        # Verify verify_unauth_refusal cleanly fails closed on a closed local port.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        ok_tls, detail_tls = JPL.verify_unauth_refusal("eleven-m5.tail9eece7.ts.net", "127.0.0.1", closed_port, timeout=2)
        self.assertFalse(ok_tls)
        self.assertIn("HTTPS probe failed", detail_tls)

    def test_remove_turns_off_only_port_8444_and_preserves_port_443(self):
        commands: list[list[str]] = []
        serve_state = [ACTIVE_8444_AND_443]

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            commands.append(cmd)
            if cmd[1:] == ["status", "--json"]:
                return _cp(json.dumps(SAMPLE_STATUS))
            if cmd[1:] == ["serve", "status", "--json"]:
                return _cp(json.dumps(serve_state[0]))
            if cmd[1:] == ["serve", "--tls-terminated-tcp=8444", "off"]:
                serve_state[0] = WORKBENCH_443
                return _cp("")
            raise AssertionError(f"unexpected command: {cmd}")

        result = JPL.remove_link(tailscale_bin="/usr/bin/tailscale", port=8444, runner=fake_runner)
        self.assertTrue(result["port_443_preserved"])
        self.assertIn(["/usr/bin/tailscale", "serve", "--tls-terminated-tcp=8444", "off"], commands)
        for cmd in commands:
            self.assertNotIn("reset", cmd)

    def test_check_launchd_requires_running_and_pmset_ignores_battery_section(self):
        ok, _ = JPL.check_launchd_loaded("org.nixos.omlx", runner=lambda _: _cp("  state = running\n"))
        self.assertTrue(ok)
        not_running, detail = JPL.check_launchd_loaded("org.nixos.omlx", runner=lambda _: _cp("  state = not running\n"))
        self.assertFalse(not_running)
        self.assertIn("not running", detail)

        pmset_output = (
            "Battery Power:\n"
            " sleep                10\n"
            "AC Power:\n"
            " displaysleep         15\n"
            " sleep                0 (sleep prevented by powerd)\n"
        )
        sleep_ok, _ = JPL.check_pmset_ac_sleep(runner=lambda _: _cp(pmset_output))
        self.assertTrue(sleep_ok)

    def test_status_checks_all_security_resilience_ceiling_and_burst_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            settings_path = state_dir / "settings.json"
            settings_path.write_text(
                json.dumps(
                    {
                        "memory": {"memory_guard_tier": "custom", "memory_guard_custom_ceiling_gb": 192.0},
                        "server": {"burst_decode_mode": "off"},
                    }
                ),
                encoding="utf-8",
            )

            def make_runner(serve_cfg: dict, pmset_sleep: int = 0, launchd_state: str = "running"):
                def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                    if cmd[1:] == ["status", "--json"]:
                        return _cp(json.dumps(SAMPLE_STATUS))
                    if cmd[1:] == ["serve", "status", "--json"]:
                        return _cp(json.dumps(serve_cfg))
                    if cmd[0].endswith("launchctl") and cmd[1] == "print":
                        return _cp(f"state = {launchd_state}\n")
                    if cmd[0].endswith("pmset"):
                        return _cp(f"AC Power:\n sleep                {pmset_sleep}\n")
                    raise AssertionError(f"unexpected command: {cmd}")

                return fake_runner

            ok_report = JPL.collect_status(
                tailscale_bin="/usr/bin/tailscale",
                port=8444,
                upstream_port=8000,
                state_dir=state_dir,
                expected_ceiling_gib=192,
                probe=True,
                runner=make_runner(ACTIVE_8444_AND_443, pmset_sleep=0),
                probe_fn=lambda dns, ip, port: (True, "TLS verified and HTTP 401"),
            )
            self.assertTrue(ok_report["ok"], ok_report)
            self.assertTrue(ok_report["checks"]["omlx_burst_decode"]["required"])

            # Fail closed if burst_decode_mode drifts back to aggressive
            settings_path.write_text(
                json.dumps(
                    {
                        "memory": {"memory_guard_tier": "custom", "memory_guard_custom_ceiling_gb": 192.0},
                        "server": {"burst_decode_mode": "aggressive"},
                    }
                ),
                encoding="utf-8",
            )
            burst_bad = JPL.collect_status(
                tailscale_bin="/usr/bin/tailscale",
                port=8444,
                upstream_port=8000,
                state_dir=state_dir,
                expected_ceiling_gib=192,
                probe=True,
                runner=make_runner(ACTIVE_8444_AND_443, pmset_sleep=0),
                probe_fn=lambda dns, ip, port: (True, "ok"),
            )
            self.assertFalse(burst_bad["ok"])
            self.assertFalse(burst_bad["checks"]["omlx_burst_decode"]["ok"])

            # Fail closed if org.nixos.omlx is loaded but not running
            stopped_bad = JPL.collect_status(
                tailscale_bin="/usr/bin/tailscale",
                port=8444,
                upstream_port=8000,
                state_dir=state_dir,
                expected_ceiling_gib=192,
                probe=True,
                runner=make_runner(ACTIVE_8444_AND_443, pmset_sleep=0, launchd_state="not running"),
                probe_fn=lambda dns, ip, port: (True, "ok"),
            )
            self.assertFalse(stopped_bad["ok"])
            self.assertFalse(stopped_bad["checks"]["launchd_omlx"]["ok"])

    def test_main_rejects_funnel_ports_and_invalid_ip_or_tag(self):
        for bad_args in (
            ["--port", "443", "remove"],
            ["--port", "8443", "apply"],
            ["--port", "10000", "apply"],
            ["--vps-tag", "not-a-tag", "acl-snippet", "--ipv4", "100.114.0.34"],
            ["acl-snippet", "--ipv4", "not-an-ip"],
        ):
            with self.subTest(bad_args=bad_args), mock.patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(JPL.main(bad_args), 1)

    def test_acl_snippet_enforces_least_privilege_and_ipv4_ipv6_deny_tests(self):
        acl = JPL.render_acl_snippet(
            ipv4="100.114.0.34",
            ipv6="fd7a:115c:a1e0::4236:23",
            port=8444,
            vps_tag="tag:jarbird-prod",
        )
        parsed = json.loads(json.dumps(acl))
        self.assertEqual(parsed["tagOwners"], {"tag:jarbird-prod": ["autogroup:admin"]})
        self.assertEqual(parsed["hosts"]["eleven-m5"], "100.114.0.34")
        self.assertEqual(parsed["hosts"]["eleven-m5-v6"], "fd7a:115c:a1e0::4236:23")
        for grant in parsed["grants"]:
            self.assertNotIn("*", grant["src"])
        vps_grants = [g for g in parsed["grants"] if "tag:jarbird-prod" in g["src"]]
        self.assertEqual(len(vps_grants), 1)
        self.assertEqual(vps_grants[0]["ip"], ["tcp:8444"])
        self.assertEqual(set(vps_grants[0]["dst"]), {"eleven-m5", "eleven-m5-v6"})
        tests = parsed["tests"]
        self.assertEqual(len(tests), 1)
        self.assertEqual(set(tests[0]["accept"]), {"eleven-m5:8444", "eleven-m5-v6:8444"})
        for denied in (
            "eleven-m5:22",
            "eleven-m5:443",
            "eleven-m5:8000",
            "eleven-m5:27184",
            "eleven-m5-v6:22",
            "eleven-m5-v6:443",
            "eleven-m5-v6:8000",
            "eleven-m5-v6:27184",
        ):
            self.assertIn(denied, tests[0]["deny"])


if __name__ == "__main__":
    unittest.main()
