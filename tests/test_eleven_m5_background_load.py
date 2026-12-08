"""What the eleven-m5 host declares to quiet its background load (issue 1790, split by issue 2472).

Reads the host's evaluated `postActivation` text and its statement file `/etc/memory-watch/background-load.json`
from `tests/host_readings.py`, which evaluates the flake from this checkout's git tree, so new files must be
`git add`-ed first. The activation text needs a darwin machine to evaluate, so the tests that read it are
skipped elsewhere; the statement is pure and is read everywhere.
Run: just agent-workflow-tests
"""
import json
import platform
import unittest
from pathlib import Path

from . import host_readings
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "integration"


DARWIN = platform.system() == "Darwin"
DAEMONS = ("audiomxd", "configd")
ROUTES = ("security-service", "product-component", "not-found")
DECLARATION = Path(__file__).resolve().parents[1] / "hosts" / "darwin" / "eleven-m5" / "background-load.nix"


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class BackgroundLoadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.statement = json.loads(host_readings.read("eleven-m5", "background-load-statement")["statement"])
        reading = host_readings.read("eleven-m5", "background-load") if DARWIN else {}
        cls.post, cls.activate = reading.get("post"), reading.get("activate")

    def test_the_activation_runs_no_mdutil_command(self):  # suppress-standard:B23 the evaluated half needs a darwin builder; the source half runs everywhere
        # Spotlight stays on (issue 2472): no line of the declaration outside a `#` comment names mdutil.
        source = [line for line in DECLARATION.read_text().splitlines() if not line.strip().startswith("#")]
        self.assertEqual([line for line in source if "mdutil" in line], [])
        if DARWIN:
            # The assembled script holds every phase (pre, extra, post), not only `postActivation`.
            self.assertIn(self.post, self.activate)
            self.assertEqual([line for line in self.activate.splitlines() if "mdutil" in line], [], self.activate)

    def test_the_declaration_states_for_audiomxd_and_configd_the_cause_and_either_the_stop_it_runs_or_where_the_stop_went(self):
        # Each daemon is stated with its cause and share, and then either the stop the activation runs or
        # the routing of the stop to a follow-up issue (a security service, a product component, or no cause
        # found): never both, never neither, and never a stop the activation does not run.
        daemons = self.statement["daemons"]
        for name in DAEMONS:
            with self.subTest(daemon=name):
                self.assertIn(name, daemons)
                entry = daemons[name]
                self.assertIsInstance(entry["cause"], str)
                self.assertTrue(entry["cause"].strip(), entry)
                self.assertTrue(number(entry["share_pct"]), entry)
                if entry["stop"] is not None:
                    self.assertTrue(isinstance(entry["stop"], str) and entry["stop"].strip(), entry)
                    self.assertIsNone(entry["routed"], entry)
                    if self.post is not None:
                        self.assertIn(entry["stop"], self.post)
                else:
                    self.assertIn(entry["routed"], ROUTES, entry)
                    follow_up = entry["follow_up"]
                    self.assertTrue(isinstance(follow_up, int) and not isinstance(follow_up, bool) and follow_up > 0, entry)


if __name__ == "__main__":
    unittest.main()
