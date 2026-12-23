"""The verify-pending schedule as each host's configuration evaluates it (issue 632).

Reads the host evaluations from `tests/host_readings.py`, which evaluates the flake from this
checkout's git tree once per checkout content, so new files must be `git add`-ed first.
Run: just agent-workflow-tests (the file also runs directly).
"""
import os
import platform
import plistlib
import subprocess
import sys
import unittest
from pathlib import Path

try:
    from . import host_readings
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import host_readings

ROOT = Path(__file__).resolve().parents[1]
LABEL = "org.nixos.verify-pending"


def check_command(case, command, host):
    words = command.split(" ")
    case.assertEqual(len(words), 2, command)
    case.assertRegex(words[0], r"^/nix/store/[0-9a-z]{32}-verify-pending-pass$")
    case.assertEqual(words[1], host)


def check_kick(case, kick):
    case.assertRegex(kick, r"^/nix/store/[0-9a-z]{32}-verify-pending-kick$")


def check_kick_text(case, got):
    """The built kick runs this host's probe, then its start line, and keeps no @placeholder@ (issue 668)."""
    lines = got["kickText"].splitlines()
    case.assertIn(f"if {{ {got['probe']}; }} >/dev/null 2>&1; then", lines)
    case.assertIn(f"  {{ {got['start']}; }} >/dev/null || true", lines)
    case.assertNotRegex(got["kickText"], r"@[A-Za-z]+@")


class LinuxUnits(unittest.TestCase):
    HOST = "anis-desktop"

    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read(cls.HOST, "verify-pending")

    def test_the_command_carries_this_hosts_flake_hostname(self):
        check_command(self, self.got["command"], self.HOST)
        self.assertEqual(self.got["label"], LABEL)

    def test_the_service_is_a_oneshot_of_the_command_started_only_by_timer_and_kick(self):
        service = self.got["service"]
        # home-manager 25.11 normalizes ExecStart to a list and defaults Environment to [].
        self.assertEqual(service["Service"],
                         {"Type": "oneshot", "ExecStart": [self.got["command"]], "Environment": []})
        self.assertEqual(service.get("Install", {}).get("WantedBy", []), [])

    def test_a_switch_leaves_a_running_pass_alone(self):
        # A pass can outlast sd-switch's two-minute wait; without keep-old, reloadSystemd
        # restarts the oneshot on a changed store path and waits for it, failing activation.
        self.assertEqual(self.got["service"]["Unit"].get("X-SwitchMethod"), "keep-old")

    def test_the_timer_fires_every_fifteen_minutes(self):
        timer = self.got["timer"]
        self.assertEqual(timer["Timer"], {"OnBootSec": "2min", "OnUnitActiveSec": "15min", "Persistent": True})
        self.assertEqual(timer["Install"]["WantedBy"], ["timers.target"])

    def test_the_switch_trigger_is_the_activation_kick_not_a_path_unit(self):
        self.assertNotIn("verify-pending", self.got["paths"])
        check_kick(self, self.got["kickScript"])
        kick = self.got["kick"]
        self.assertIn("reloadSystemd", kick["after"])
        self.assertIn("writeBoundary", kick["after"])
        self.assertEqual(kick["data"].strip(), f"run {self.got['kickScript']} || true")
        self.assertIn("systemctl --user start --no-block verify-pending.service", self.got["start"])
        self.assertNotIn("launchctl", self.got["start"])

    def test_the_linux_kick_always_starts(self):
        # NixOS behaviour is unchanged (issue 668 D4): the probe never stops the start line.
        self.assertEqual(self.got["probe"], "true")
        check_kick_text(self, self.got)


class DarwinHosts(unittest.TestCase):
    HOSTS = ("mbp", "eleven-m5")
    # A login host runs the job as a user agent in gui/<uid>; a boot host (issue 1290) as a
    # system daemon of the owner.
    LOGIN_HOSTS = ("mbp",)
    BOOT_HOSTS = ("eleven-m5",)

    @classmethod
    def setUpClass(cls):
        # Read from a pure evaluation: this part must evaluate on any machine, as the required CI job runs on Linux.
        cls.got = {host: host_readings.read(host, "verify-pending-darwin") for host in cls.HOSTS}

    def test_each_command_carries_its_own_flake_hostname(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                check_command(self, self.got[host]["command"], host)
                self.assertEqual(self.got[host]["label"], LABEL)

    def test_only_eleven_m5_runs_the_owners_services_at_boot(self):
        self.assertEqual({host: self.got[host]["atBoot"] for host in self.HOSTS},
                         {"mbp": False, "eleven-m5": True})

    def test_a_login_host_runs_the_job_as_a_user_agent(self):
        for host in self.LOGIN_HOSTS:
            with self.subTest(host=host):
                got = self.got[host]
                if not got["enabled"]:
                    self.assertIs(got["inUserAgents"], False)
                    self.assertIs(got["inDaemons"], False)
                    self.assertIsNone(got["agentCommand"])
                    self.assertIsNone(got["daemonCommand"])
                    self.assertIsNone(got["plist"])
                    continue
                self.assertIs(got["inUserAgents"], True)
                self.assertIs(got["inDaemons"], False)
                self.assertEqual(got["agentCommand"], got["command"])
                self.assertIsNone(got["daemonCommand"])

    def test_a_boot_host_runs_the_job_as_a_daemon_of_the_owner(self):
        for host in self.BOOT_HOSTS:
            with self.subTest(host=host):
                got = self.got[host]
                if not got["enabled"]:
                    self.assertIs(got["inDaemons"], False)
                    self.assertIs(got["inUserAgents"], False)
                    self.assertIsNone(got["daemonCommand"])
                    self.assertIsNone(got["agentCommand"])
                    self.assertIsNone(got["plist"])
                    continue
                self.assertIs(got["inDaemons"], True)
                self.assertIs(got["inUserAgents"], False)
                self.assertEqual(got["daemonCommand"], got["command"])
                self.assertIsNone(got["agentCommand"])
                plist = self.plist(host)
                self.assertEqual(plist["UserName"], got["user"])
                self.assertEqual(plist["EnvironmentVariables"], {"HOME": got["home"]})

    def test_the_kick_starts_the_agent_without_killing_a_running_round(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                check_kick(self, self.got[host]["kickScript"])
                if host in self.BOOT_HOSTS and self.got[host]["enabled"]:
                    expected = f"/usr/bin/sudo -n /bin/launchctl kickstart system/{LABEL}"
                else:
                    expected = f"/bin/launchctl kickstart gui/$(id -u)/{LABEL}"
                self.assertEqual(self.got[host]["start"], expected)
                self.assertIs(self.got[host]["homeKick"], False,
                              "on darwin the kick runs from nix-darwin postActivation, not home-manager")

    def test_the_kick_probes_the_job_in_its_domain(self):
        # A login host with nobody logged in at the console has no gui/<uid> domain (issue 668);
        # a boot host's job lives in the system domain (issue 1290) when enabled.
        for host in self.HOSTS:
            with self.subTest(host=host):
                if host in self.BOOT_HOSTS and self.got[host]["enabled"]:
                    expected = f"/bin/launchctl print system/{LABEL}"
                else:
                    expected = f"/bin/launchctl print gui/$(id -u)/{LABEL}"
                self.assertEqual(self.got[host]["probe"], expected)
                check_kick_text(self, self.got[host])

    def plist(self, host):
        return plistlib.loads(self.got[host]["plist"].encode())

    def test_the_agent_runs_the_command_through_command_not_program_arguments(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                if not self.got[host]["enabled"]:
                    self.assertIsNone(self.got[host]["plist"])
                    continue
                command = self.got[host]["command"]
                key = "daemonCommand" if host in self.BOOT_HOSTS else "agentCommand"
                self.assertEqual(self.got[host][key], command)
                plist = self.plist(host)
                self.assertEqual(plist["ProgramArguments"],
                                 ["/bin/sh", "-c", f"/bin/wait4path /nix/store && exec {command}"])
                self.assertTrue(plist["ProgramArguments"][2].endswith(f" {host}"))
                self.assertNotIn("Program", plist)

    def test_the_agent_runs_every_fifteen_minutes_and_at_load(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                if not self.got[host]["enabled"]:
                    self.assertIsNone(self.got[host]["plist"])
                    continue
                plist = self.plist(host)
                self.assertEqual(plist["Label"], LABEL)
                self.assertEqual(plist["StartInterval"], 900)
                self.assertIs(plist["RunAtLoad"], True)
                keys = {"Label", "ProgramArguments", "StartInterval", "RunAtLoad"}
                if host in self.BOOT_HOSTS:
                    keys |= {"UserName", "EnvironmentVariables"}
                self.assertEqual(set(plist), keys)

    def test_the_agent_has_no_watch_paths(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                if not self.got[host]["enabled"]:
                    self.assertIsNone(self.got[host]["plist"])
                    continue
                self.assertNotIn("WatchPaths", self.plist(host))


@unittest.skipUnless(platform.system() == "Darwin", "the darwin activation text needs a darwin builder")
class DarwinActivation(unittest.TestCase):
    HOSTS = DarwinHosts.HOSTS

    @classmethod
    def setUpClass(cls):
        cls.got = {host: host_readings.read(host, "verify-pending-activation") for host in cls.HOSTS}
        cls.darwin = {host: host_readings.read(host, "verify-pending-darwin") for host in cls.HOSTS}

    REPOINT = 'ln -sfn "$(readlink -f "$systemConfig")" /run/current-system'

    def kick_line(self, host):
        user, kick = self.got[host]["user"], self.got[host]["kickScript"]
        if host in DarwinHosts.BOOT_HOSTS:
            return f'sudo -u {user} --set-home {kick} "$(readlink -f "$systemConfig")" || true'
        return f'launchctl asuser "$(id -u {user})" sudo -u {user} --set-home {kick} "$(readlink -f "$systemConfig")" || true'

    def test_the_switch_trigger_is_the_activation_kick_after_home_manager(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                post, line = self.got[host]["post"], self.kick_line(host)
                if not self.darwin[host]["enabled"]:
                    self.assertEqual(post.count(line), 0, post)
                    continue
                self.assertEqual(post.count(line), 1, post)
                self.assertLess(post.index("Activating home-manager configuration"), post.index(line))

    def test_a_boot_host_kicks_without_the_gui_domain(self):
        for host in DarwinHosts.BOOT_HOSTS:
            with self.subTest(host=host):
                user, kick = self.got[host]["user"], self.got[host]["kickScript"]
                asuser = f'launchctl asuser "$(id -u {user})" sudo -u {user} --set-home {kick}'
                self.assertNotIn(asuser, self.got[host]["post"])

    def test_the_kick_names_the_new_system_which_is_made_current_after_it(self):
        # The kick cannot run after the repoint (no hook does), so it hands the pass the
        # system to wait for; this pins the ordering that makes that wait necessary.
        for host in self.HOSTS:
            with self.subTest(host=host):
                activate, line = self.got[host]["activate"], self.kick_line(host)
                self.assertIn(self.REPOINT, activate)
                if not self.darwin[host]["enabled"]:
                    self.assertNotIn(line, activate)
                    continue
                self.assertLess(activate.index(line), activate.index(self.REPOINT))
                self.assertLess(activate.rindex(line), activate.index(self.REPOINT))


class DirectRunTest(unittest.TestCase):
    def test_the_file_still_runs_directly(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "tests/test_verify_pending_units.py"), "-h"],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "python")},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("usage", done.stdout.lower())


if __name__ == "__main__":
    unittest.main()
