"""The console's user service on each host as the configuration evaluates it (issue 856).

Reads the host evaluations from `tests/host_readings.py`, which evaluates the flake from this
checkout's git tree once per checkout content, so new files must be `git add`-ed first. Its
evaluations run with the environment from before the accounts sandbox, so they read the host's
Nix cache, while the sandbox still covers the module (#1286).
On a host whose nix cannot build x86_64-linux (its `system`, `extra-platforms` and `builders`),
`LinuxUnit` skips and says so; CI's Agent Workflow Tests runs it on Linux (#1286).
Run: just agent-workflow-tests
"""
import json
import os
import plistlib
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import manager, service

from . import accounts_sandbox, host_readings, test_verify_pending_units as units
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

PORT = 27184


def check_command(case, command, home, launcher, tailscale=None, *, host_alerts=False, lock_bump=None):
    """The command's words; the first word is `launcher`, the console launcher of the platform package the host installs (from the host's own reading), `tailscale` the client path a host reads Serve status from (#1237, #1299), `lock_bump` the project, branch and platform repository its lock bumps name (a host that bumps nothing has none)."""
    words = shlex.split(command)
    case.assertEqual(words[0], launcher)
    case.assertEqual(words[1:5], ["--port", str(PORT), "--guest-socket",
                                  f"{home}/.agents/state/console/guest/guest.sock"])
    rest = words[5:]
    if tailscale is not None:
        case.assertEqual(rest[:2], ["--tailscale", tailscale], command)
        rest = rest[2:]
    if host_alerts:
        case.assertEqual(rest[:1], ["--host-alerts"], command)
        rest = rest[1:]
    bumped = [] if lock_bump is None else [
        "--lock-bump-project", lock_bump["project"], "--lock-bump-branch", lock_bump["branch"],
        "--platform-repo", lock_bump["platformRepo"]]
    case.assertEqual(len(rest), 2 + len(bumped), command)
    # The one default screenshot folder a manual check's pictures may come from (issue 1112).
    case.assertEqual(rest[0], "--screenshots")
    case.assertRegex(rest[1], r"^/(home|Users)/[^/ ]+/tmp/clarity-screenshots$")
    case.assertEqual(rest[2:], bumped, command)


def assert_outside_sandbox(case, env):
    """`env` is the one from before the sandbox. A failure names variables, never prints the environment (it holds credentials)."""
    if env is None:
        env = os.environ
    for name in accounts_sandbox.VARIABLES:
        # `.get`: a variable unset before the sandbox must be unset here, not a KeyError.
        case.assertEqual(env.get(name), accounts_sandbox.ORIGINAL[name], name)
    root = str(accounts_sandbox.root())
    case.assertEqual(sorted(k for k, v in env.items() if root in v), [])  # no variable points into the sandbox
    others = set(env) | set(os.environ)
    case.assertEqual(
        sorted(k for k in others if k not in accounts_sandbox.VARIABLES and env.get(k) != os.environ.get(k)), [])


NO_LINUX_BUILDER = (
    "no x86_64-linux builder: nix's system, extra-platforms and builders name none, and evaluating "
    "anis-desktop builds x86_64-linux derivations; "
    "CI's Agent Workflow Tests runs these on Linux (#1286)"
)


class CheckCommandArguments(unittest.TestCase):
    """The helper's switches are keyword-only, so a positional value never lands in the wrong switch.

    One did once, silently, in a Linux call that skips on a Mac.
    """
    HOME = "/home/u"
    LAUNCHER = "/nix/store/x-console/bin/console"
    BASE = f"{LAUNCHER} --port {PORT} --guest-socket {HOME}/.agents/state/console/guest/guest.sock"
    SHOTS = f"--screenshots {HOME}/tmp/clarity-screenshots"
    BUMP = {"project": "o/p", "branch": "main", "platformRepo": "o/r"}

    def test_a_lock_bump_is_checked_by_keyword(self):
        command = (f"{self.BASE} --tailscale /ts {self.SHOTS} "
                   "--lock-bump-project o/p --lock-bump-branch main --platform-repo o/r")
        check_command(self, command, self.HOME, self.LAUNCHER, "/ts", lock_bump=self.BUMP)
        with self.assertRaises(AssertionError):
            check_command(self, command, self.HOME, self.LAUNCHER, "/ts")

    def test_a_positional_value_after_the_tailscale_client_is_refused(self):
        command = f"{self.BASE} --tailscale /ts {self.SHOTS}"
        with self.assertRaises(TypeError):
            check_command(self, command, self.HOME, self.LAUNCHER, "/ts", self.BUMP)


class LinuxUnit(unittest.TestCase):
    HOST = "anis-desktop"
    @classmethod
    def setUpClass(cls):
        if not host_readings.can_build("x86_64-linux"):
            raise unittest.SkipTest(NO_LINUX_BUILDER)
        cls.got = host_readings.read(cls.HOST, "console")

    def test_the_port_is_the_consoles_fixed_port(self):
        self.assertEqual(PORT, service.DEFAULT_PORT)
        check_command(self, self.got["command"], self.got["home"], self.got["launcher"],
                      "/mnt/c/Program Files/Tailscale/tailscale.exe", lock_bump=self.got["lockBump"])

    def test_the_linux_host_bumps_no_project(self):
        self.assertIsNone(self.got["lockBump"])
        self.assertNotIn("--lock-bump-project", shlex.split(self.got["command"]))

    def test_the_service_runs_the_console_command_and_restarts_it_on_exit(self):
        # home-manager 25.11 normalizes ExecStart and Environment to lists.
        service = {k: v for k, v in self.got["service"]["Service"].items() if k != "RestartSec"}
        self.assertEqual(service, {
            "ExecStart": [self.got["command"]],
            "Environment": [f"PATH={self.got['path']}"],
            "Restart": "always",
        })

    def test_the_service_retries_a_busy_port_without_limit(self):
        # Without these, five failed starts inside the default interval leave the unit failed for good.
        unit = self.got["service"]
        delay = unit["Service"]["RestartSec"]
        self.assertRegex(str(delay), r"^\d+$")
        self.assertGreaterEqual(int(delay), 2)
        self.assertEqual(unit["Service"]["Restart"], "always")
        self.assertEqual(str(unit["Unit"]["StartLimitIntervalSec"]), "0")

    def test_the_service_starts_with_the_users_session(self):
        self.assertEqual(self.got["service"]["Install"]["WantedBy"], ["default.target"])
        description = self.got["service"]["Unit"]["Description"]
        self.assertIsInstance(description, str)
        self.assertTrue(description.strip())

    def test_the_service_path_finds_gh_the_user_profile_and_the_system_tools(self):
        self.assertRegex(self.got["gh"], r"^/nix/store/[0-9a-z]{32}-gh-")
        self.assertEqual(self.got["path"].split(":"), [
            f"{self.got['gh']}/bin", "/run/wrappers/bin", f"{self.got['profile']}/bin",
            "/run/current-system/sw/bin", "/usr/bin", "/bin"])

    def test_the_unit_path_carries_every_launch_tool(self):
        packages = {"bash": "bash", "dirname": "coreutils", "mkdir": "coreutils",
                    "chmod": "coreutils", "ln": "coreutils", "systemd-run": "systemd"}
        self.assertEqual(set(packages), set(manager.LAUNCH_TOOLS))
        for tool, package in packages.items():
            with self.subTest(tool=tool):
                self.assertTrue(any(name.startswith(package) for name in self.got["system"]), package)
        self.assertIn(self.got["claude"], self.got["homePackages"])

    def test_the_manager_finds_the_sprint_command(self):
        self.assertEqual(sorted(self.got["agentBin"]),
                         [".agents/bin/resolve-project", ".agents/bin/sprint"])


class DarwinAgent(unittest.TestCase):
    HOSTS = units.DarwinHosts.HOSTS
    LABEL = "org.nixos.agent-console"
    @classmethod
    def setUpClass(cls):
        # Read from a pure evaluation: the required CI job runs on Linux, where only that works.
        cls.got = {host: host_readings.read(host, "console-darwin") for host in cls.HOSTS}
        cls.plist = {host: plistlib.loads(cls.got[host]["plist"].encode())
                     for host in cls.HOSTS if cls.got[host]["plist"] is not None}

    def hosts(self):
        for host in self.plist:
            with self.subTest(host=host):
                yield self.got[host], self.plist[host]

    def test_the_console_runs_only_where_its_host_enables_it(self):
        self.assertEqual({h: self.got[h]["enabled"] for h in self.HOSTS}, {"mbp": False, "eleven-m5": True})
        for host in self.HOSTS:
            with self.subTest(host=host):
                got = self.got[host]
                self.assertIs(got["inUserAgents"], got["enabled"] and not got["atBoot"])
                self.assertIs(got["inDaemons"], got["enabled"] and got["atBoot"])
        idle = self.got["mbp"]
        self.assertIsNone(idle["agentCommand"])
        self.assertIsNone(idle["daemonCommand"])
        self.assertIsNone(idle["plist"])

    def test_the_agent_runs_the_console_command_after_the_nix_volume_is_mounted(self):
        for host in self.plist:
            with self.subTest(host=host):
                got, plist = self.got[host], self.plist[host]
                command = got["command"]
                check_command(self, command, got["home"], got["launcher"], got["tailscaleClient"],
                              host_alerts=(host == "eleven-m5"), lock_bump=got["lockBump"])
                self.assertEqual(got["daemonCommand" if got["atBoot"] else "agentCommand"], command)
                self.assertEqual(plist["ProgramArguments"],
                                 ["/bin/sh", "-c", f"/bin/wait4path /nix/store && exec {command}"])
                self.assertNotIn("Program", plist)

    def test_only_a_mac_with_the_tailscale_daemon_reads_its_client(self):
        daemon = self.got["eleven-m5"]
        self.assertRegex(daemon["tailscaleClient"],
                         r"^/nix/store/[0-9a-z]{32}-tailscale-[^/]+/bin/tailscale$")
        words = shlex.split(daemon["command"])
        pairs = [words[i:i + 2] for i in range(len(words) - 1)]
        self.assertIn(["--tailscale", daemon["tailscaleClient"]], pairs)
        menu_bar = self.got["mbp"]
        self.assertIsNone(menu_bar["tailscaleClient"])
        self.assertNotIn("--tailscale", shlex.split(menu_bar["command"]))

    def test_only_the_host_that_watches_memory_shows_host_alerts(self):
        self.assertIn("--host-alerts", shlex.split(self.got["eleven-m5"]["command"]))
        self.assertNotIn("--host-alerts", shlex.split(self.got["mbp"]["command"]))

    def test_only_the_proof_host_bumps_and_only_the_fixture(self):
        bumping = self.got["eleven-m5"]
        self.assertEqual(bumping["lockBump"], {"project": "fagenorn/engine-fixture", "branch": "main",
                                               "platformRepo": "fagenorn/nix-config"})
        words = shlex.split(bumping["command"])
        self.assertEqual(words[-6:], ["--lock-bump-project", "fagenorn/engine-fixture", "--lock-bump-branch",
                                      "main", "--platform-repo", "fagenorn/nix-config"])
        for flag in ("--lock-bump-project", "--lock-bump-branch", "--platform-repo"):
            self.assertEqual(words.count(flag), 1, flag)
        idle = self.got["mbp"]
        self.assertIsNone(idle["lockBump"])
        self.assertEqual([flag for flag in ("--lock-bump-project", "--lock-bump-branch", "--platform-repo")
                          if flag in shlex.split(idle["command"])], [])

    def test_a_boot_host_runs_the_console_as_a_daemon_of_the_owner(self):
        for got, plist in self.hosts():
            if not got["atBoot"]:
                continue
            self.assertIs(got["inDaemons"], True)
            self.assertIs(got["inUserAgents"], False)
            self.assertEqual(plist["UserName"], got["user"])

    def test_the_agent_starts_at_login_and_is_restarted_on_exit(self):
        for _, plist in self.hosts():
            self.assertEqual(plist["Label"], self.LABEL)
            self.assertIs(plist["RunAtLoad"], True)
            self.assertIs(plist["KeepAlive"], True)

    def test_the_agent_finds_gh_and_home(self):
        for got, plist in self.hosts():
            self.assertEqual(plist["EnvironmentVariables"], {"PATH": got["path"], "HOME": got["home"]})

    def test_the_agent_leaves_a_managers_process_group_alone(self):
        for _, plist in self.hosts():
            self.assertIs(plist["AbandonProcessGroup"], True)

    def test_the_agent_path_is_gh_the_owner_and_system_profiles_then_the_system_tools(self):
        for got, _ in self.hosts():
            segments = got["path"].split(":")
            self.assertRegex(segments[0], r"^/nix/store/[0-9a-z]{32}-gh-[^/]+/bin$")
            self.assertEqual(got["profile"], f"/etc/profiles/per-user/{got['user']}")
            self.assertEqual(segments[1:], [f"{got['profile']}/bin", "/run/current-system/sw/bin",
                                            "/usr/bin", "/bin"])

    def test_the_agent_logs_to_one_file_and_has_no_other_keys(self):
        for got, plist in self.hosts():
            log = f"{got['home']}/Library/Logs/agent-console.log"
            self.assertEqual(plist["StandardOutPath"], log)
            self.assertEqual(plist["StandardErrorPath"], log)
            keys = {"Label", "ProgramArguments", "RunAtLoad", "KeepAlive", "AbandonProcessGroup",
                    "EnvironmentVariables", "StandardOutPath", "StandardErrorPath"}
            self.assertEqual(set(plist), keys | ({"UserName"} if got["atBoot"] else set()))

    def test_home_manager_declares_no_second_console_agent(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                self.assertIs(self.got[host]["homeAgent"], False)


class LinuxBuilderTest(unittest.TestCase):
    """Whether this host's nix can build x86_64-linux decides the Linux unit (#1286); nothing here evaluates."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = self.tmp.name
        self.machines = Path(self.t) / "machines"

    @staticmethod
    def config(system="aarch64-darwin", extra=(), builders=""):
        return json.dumps({
            "system": {"value": system},
            "extra-platforms": {"value": list(extra)},
            "builders": {"value": builders},
        })

    @staticmethod
    def act(stdout, returncode=0):
        calls = []

        def fake(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="broken nix")

        raised = None
        with mock.patch.object(subprocess, "run", fake), \
                mock.patch.object(host_readings, "read", return_value={"marker": 1}) as read, \
                mock.patch.object(LinuxUnit, "got", None, create=True):
            try:
                LinuxUnit.setUpClass()
            except BaseException as exc:  # noqa: BLE001 -- the case under test inspects it
                raised = exc
            got = LinuxUnit.got
        return calls, read, raised, got

    def test_a_host_with_no_x86_64_linux_builder_skips_the_linux_unit(self):
        self.machines.write_text("ssh://b aarch64-linux # x86_64-linux\n")
        cases = {
            "a": {},
            "b": {"extra": ("x86_64-darwin",)},
            "c": {"builders": "ssh://b aarch64-linux,aarch64-darwin - 4"},
            "d": {"builders": "ssh://b - /key 4"},
            "e": {"builders": "ssh://b"},
            "f": {"builders": f"@{self.t}/missing"},
            "g": {"builders": f"@{self.machines}"},
        }
        for name, settings in cases.items():
            with self.subTest(name):
                calls, read, raised, _ = self.act(self.config(**settings))
                self.assertTrue(isinstance(raised, unittest.SkipTest), repr(raised))
                self.assertIn("x86_64-linux builder", str(raised))
                read.assert_not_called()
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0][-3:], ["config", "show", "--json"])
                self.assertIsNotNone(accounts_sandbox.root())
                assert_outside_sandbox(self, calls[0][1].get("env"))

    def test_a_host_that_builds_x86_64_linux_runs_the_linux_unit(self):
        self.machines.write_text("# linux builders\nssh://b x86_64-linux /key\n")
        cases = {
            "a": {"system": "x86_64-linux"},
            "b": {"extra": ("x86_64-darwin", "x86_64-linux")},
            "c": {"builders": "ssh://a aarch64-linux ; ssh://b aarch64-linux,x86_64-linux - 4"},
            "d": {"builders": f"@{self.machines}"},
        }
        for name, settings in cases.items():
            with self.subTest(name):
                _, read, raised, got = self.act(self.config(**settings))
                self.assertIsNone(raised, repr(raised))
                read.assert_called_once_with("anis-desktop", "console")
                self.assertEqual(got, {"marker": 1})

    def test_a_failing_nix_config_errors_instead_of_skipping(self):
        _, read, raised, _ = self.act("", returncode=1)
        self.assertIs(type(raised), AssertionError)
        self.assertIn("nix config show failed", str(raised))
        self.assertIn("broken nix", str(raised))
        read.assert_not_called()


class NixCacheTest(unittest.TestCase):
    """The environment this module's `nix` children start with (#1286); nothing here evaluates."""

    def test_the_modules_setup_methods_run_nix_outside_the_sandbox(self):
        self.assertIsNotNone(accounts_sandbox.root())
        calls = []
        real_run = subprocess.run
        answer = json.dumps({name: {"plist": plistlib.dumps({}).decode()} for name in host_readings.PARTS})

        def fake(argv, **kwargs):
            if argv[0] != "nix":
                return real_run(argv, **kwargs)
            calls.append((argv, kwargs))
            if argv[-3:] == ["config", "show", "--json"]:
                out = LinuxBuilderTest.config(system="x86_64-linux")
            elif "--file" in argv:
                out = "tester"
            else:
                out = answer
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

        outputs = {LinuxUnit: [host_readings.output(LinuxUnit.HOST)],
                   DarwinAgent: [host_readings.output(h) for h in DarwinAgent.HOSTS]}
        with tempfile.TemporaryDirectory() as cache, \
                mock.patch.dict(os.environ, {host_readings.CACHE_ENV: cache}), \
                mock.patch.object(subprocess, "run", fake), \
                mock.patch.object(LinuxUnit, "got", None, create=True), \
                mock.patch.object(DarwinAgent, "got", None, create=True), \
                mock.patch.object(DarwinAgent, "plist", None, create=True):
            for case, wanted in outputs.items():
                with self.subTest(case.__name__):
                    before = len(calls)
                    case.setUpClass()
                    mine = calls[before:]
                    for output in wanted:
                        self.assertTrue(any(output in " ".join(argv) for argv, _ in mine), output)
                    for _, kwargs in mine:
                        assert_outside_sandbox(self, kwargs.get("env"))
        self.assertTrue(any(argv[-3:] == ["config", "show", "--json"] for argv, _ in calls))


if __name__ == "__main__":
    unittest.main()
