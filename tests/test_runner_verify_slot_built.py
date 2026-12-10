"""The darwin-only tests of the jarbird runner's verify slot (issue 2586), in a local-suite file.

They moved out of `tests/test_runner_verify_slot.py`, an online-only file: online CI runs on linux, where a test skipped
for a darwin builder or the host's `chflags` runs nowhere (`local_suite.platform_skipped`). One runs the host's own
`chflags` through the activation step that file runs (`run_activation`), since only it shows whether a flag change
follows a symlink; the other reads what the runners' packages contain once built.
Run: just agent-workflow-tests
"""
import os
import platform
import stat
import unittest
from pathlib import Path

try:
    from . import host_readings, test_runner_verify_slot as slot
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import host_readings
    import test_runner_verify_slot as slot

TIER = "integration"


class RunnerVerifySlotFlagsTest(unittest.TestCase):
    run_activation = slot.RunnerVerifySlotTest.run_activation

    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "runner-verify-slot")

    @unittest.skipUnless(platform.system() == "Darwin", "only the host's chflags shows whether it follows a symlink")
    def test_clearing_flags_never_reaches_through_what_the_runner_planted_at_agents(self):  # suppress-standard:B23 only darwin's chflags can follow a symlink; no other host can run it
        victims = {}

        def plant(root):
            victim = root / "victim"
            victim.mkdir()
            os.chflags(victim, stat.UF_IMMUTABLE)
            victims["dir"] = victim
            state = root / slot.STATE[1:]
            state.mkdir(parents=True)
            (state / ".agents").symlink_to(victim)

        root, _ = self.run_activation(plant, real_chflags=True)
        self.assertTrue(os.stat(victims["dir"]).st_flags & stat.UF_IMMUTABLE, "chflags followed the symlink")
        self.assertTrue(os.stat(root / slot.STATE[1:] / ".agents").st_flags & stat.UF_IMMUTABLE)


@unittest.skipUnless(platform.system() == "Darwin", "the built packages need a darwin builder")
class RunnerVerifySlotBuiltTest(unittest.TestCase):
    """What the runners' packages contain once built, which their metadata does not show."""

    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "runner-verify-slot-built")

    def test_only_the_jarbird_runner_has_a_verify_slot_executable_and_it_is_the_launcher(self):  # suppress-standard:B23 the built packages exist only on a darwin builder; CI's linux runs the evaluated tests
        holders = {name: entries for name, entries in self.got["holders"].items() if entries}
        self.assertEqual(list(holders), ["eleven-m5-jarbird"])
        (entry,) = holders["eleven-m5-jarbird"]
        link = Path(entry["path"])
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), self.got["launcher"])
        self.assertTrue(os.access(link, os.X_OK), "the command does not run")


if __name__ == "__main__":
    unittest.main()
