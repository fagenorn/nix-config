"""The eleven-m5 weekly test upkeep as the host configuration evaluates it (issue 2140).

Reads the host evaluation from `tests/host_readings.py`, which evaluates the flake from this
checkout's git tree, so new files must be `git add`-ed first.
Run: just agent-workflow-tests
"""
import plistlib
import re
import unittest

from . import host_readings
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "nightly"  # quarantined retired legacy daemon / console browser test


class ScheduleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "suite-upkeep")
        cls.owner = host_readings.username()

    def test_eleven_m5_runs_the_upkeep_weekly_through_command(self):
        if not self.got["enabled"]:
            self.assertIsNone(self.got["command"])
            self.assertIsNone(self.got["plist"])
            return
        plist = plistlib.loads(self.got["plist"].encode())

        self.assertRegex(self.got["command"],
                         r"^/nix/store/[0-9a-z]{32}-\S+/bin/suite-upkeep file --host eleven-m5$")
        # only `command` makes launchd wait for the Nix volume; a hand-written ProgramArguments would not
        self.assertEqual(plist["ProgramArguments"],
                         ["/bin/sh", "-c", "/bin/wait4path /nix/store && exec " + self.got["command"]])
        self.assertEqual(plist["Label"], "org.nixos.suite-upkeep")
        (when,) = plist["StartCalendarInterval"]
        self.assertEqual(when, {"Weekday": 1, "Hour": 7, "Minute": 0})  # Mondays at 07:00
        self.assertNotIn("StartInterval", plist)
        self.assertEqual(plist["UserName"], self.owner)
        path = plist["EnvironmentVariables"]["PATH"].split(":")
        self.assertTrue(any(re.fullmatch(r"/nix/store/\S+-gh-[^/]+/bin", entry) for entry in path), path)
        self.assertIn("/run/current-system/sw/bin", path)
        log = f"/Users/{self.owner}/Library/Logs/suite-upkeep.log"
        self.assertEqual((plist["StandardOutPath"], plist["StandardErrorPath"]), (log, log))


if __name__ == "__main__":
    unittest.main()
