"""What the eleven-m5 host declares to quiet its background load (issue 1790).

Reads the host's evaluated `postActivation` text from `tests/host_readings.py`, which evaluates the flake
from this checkout's git tree, so new files must be `git add`-ed first. The text needs a darwin machine
to evaluate, so the test is skipped elsewhere.
Run: just agent-workflow-tests
"""
import platform
import unittest

from . import host_readings
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "integration"


@unittest.skipUnless(platform.system() == "Darwin", "the activation text needs a darwin builder")
class BackgroundLoadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.post = host_readings.read("eleven-m5", "background-load")["post"]

    def lines(self):
        return [line.strip() for line in self.post.splitlines()]

    def test_activation_turns_spotlight_indexing_off_on_every_volume(self):
        # `-a` covers every volume mounted at activation; the Nix store volume is hidden (`nobrowse`), so
        # it is named too.
        for command in ("/usr/bin/mdutil -a -i off", "/usr/bin/mdutil -i off /nix"):
            with self.subTest(command=command):
                self.assertTrue(any(line.startswith(command) for line in self.lines()), self.post)


if __name__ == "__main__":
    unittest.main()
