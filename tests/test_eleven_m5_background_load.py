"""What the eleven-m5 host declares to quiet its background load (issue 1790).

Reads the host's evaluated `postActivation` text and its statement file `/etc/memory-watch/background-load.json`
from `tests/host_readings.py`, which evaluates the flake from this checkout's git tree, so new files must be
`git add`-ed first. The activation text needs a darwin machine to evaluate, so the tests that read it are
skipped elsewhere; the statement is pure and is read everywhere.
Run: just agent-workflow-tests
"""
import json
import platform
import unittest

from . import host_readings
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "integration"


DARWIN = platform.system() == "Darwin"
DAEMONS = ("audiomxd", "configd")
ROUTES = ("security-service", "product-component", "not-found")


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class BackgroundLoadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.statement = json.loads(host_readings.read("eleven-m5", "background-load-statement")["statement"])
        cls.post = host_readings.read("eleven-m5", "background-load")["post"] if DARWIN else None

    def lines(self):
        return [line.strip() for line in self.post.splitlines()]

    @unittest.skipUnless(DARWIN, "the activation text needs a darwin builder")
    def test_activation_turns_spotlight_indexing_off_on_every_volume(self):
        # `-a` covers every volume mounted at activation; the Nix store volume is hidden (`nobrowse`), so
        # it is named too.
        for command in ("/usr/bin/mdutil -a -i off", "/usr/bin/mdutil -i off /nix"):
            with self.subTest(command=command):
                self.assertTrue(any(line.startswith(command) for line in self.lines()), self.post)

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
