"""The jarbird runner takes a verify slot, and holds at most two of the four (issue 2306).

The declaration is read from `eleven-m5.json`, the runners' packages from the evaluated
`eleven-m5` configuration (`tests/host_readings.py`, a pure evaluation), and the activation step
is the fragment of `system.activationScripts.launchd.text` that installs the declarations, run with a fake
`install` against a scratch root, so it runs on any machine and records the owners and modes.
Run: just agent-workflow-tests
"""
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    from . import host_readings
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import host_readings

TIER = "integration"

ROOT = Path(__file__).resolve().parents[1]
DECLARATION = ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json"
ACCOUNT = "_github-runner-jarbird"
HOME = "/var/lib/github-runners/eleven-m5-jarbird"
# Records its argument line, then does what the call asks of a scratch root: make directories, copy a file.
INSTALL = """#!/bin/bash
echo "$*" >> "$CALLS"
dirs=0
while getopts dm:o:g: opt; do [ "$opt" = d ] && dirs=1; done
shift $((OPTIND - 1))
if [ "$dirs" = 1 ]; then mkdir -p "$@"; else cp "$1" "$2"; fi
"""


class DeclarationTest(unittest.TestCase):
    def test_jarbird_may_hold_two_of_the_four_slots(self):
        declared = json.loads(DECLARATION.read_text(encoding="utf-8"))
        self.assertEqual(declared["verify_slots"], 4)
        self.assertEqual(declared["verify_repository_slots"]["elevenyellow/jarbird"], 2)


class RunnerVerifySlotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "runner-verify-slot")

    def test_only_the_jarbird_runner_has_the_verify_slot_command(self):
        runners = self.got["packages"]
        self.assertEqual(sorted(runners), sorted(f"eleven-m5-{n}" for n in ("arcwave", "argus", "nix-config", "jarbird")))
        holders = {name for name, packages in runners.items()
                   if any(p["mainProgram"] == "verify-slot" for p in packages)}
        self.assertEqual(holders, {"eleven-m5-jarbird"})

    def test_the_command_is_the_agent_tools_launcher_of_the_owners_accounts(self):
        packages = [p for p in self.got["packages"]["eleven-m5-jarbird"] if p["mainProgram"] == "verify-slot"]
        self.assertEqual([p["launcher"] for p in packages], [self.got["launcher"]])
        self.assertRegex(self.got["launcher"], r"^/nix/store/[0-9a-z]{32}-[^/]+/bin/verify-slot$")

    def test_the_launchd_activation_runs_the_fragment(self):
        self.assertIn(self.got["fragment"], self.got["activation"])

    def run_activation(self):
        root = Path(tempfile.mkdtemp(prefix="runner-verify-slot-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(root)])
        (root / "bin").mkdir()
        fake = root / "bin/install"
        fake.write_text(INSTALL, encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        text = re.sub(r"/nix/store/[0-9a-z]{32}-coreutils-[^/\s]+/bin/install", str(fake), self.got["fragment"])
        text = re.sub(r"(?<![\w.-])/var/lib/", f"{root}/var/lib/", text)
        calls = root / "calls"
        done = subprocess.run(["/bin/bash", "-c", "set -e\n" + text], capture_output=True, text=True, timeout=60,
                              env={"PATH": "/usr/bin:/bin", "CALLS": str(calls)})
        self.assertEqual(done.returncode, 0, done.stderr)
        return root, [line.split() for line in calls.read_text(encoding="utf-8").splitlines()]

    def test_activation_installs_the_declaration_root_owned_and_beyond_the_runners_writing(self):
        root, calls = self.run_activation()
        installed = root / f"{HOME[1:]}/.agents/share/host-declaration.json"
        self.assertEqual(installed.read_bytes(), DECLARATION.read_bytes())
        for path in (f"{HOME}/.agents", f"{HOME}/.agents/share", f"{HOME}/.agents/share/host-declaration.json"):
            with self.subTest(path=path):
                made = [c for c in calls if c[-1] == f"{root}{path}"]
                self.assertEqual(len(made), 1, calls)
                args = [a for a in made[0][:-1] if a != "-d"]
                options = dict(zip(args[::2], args[1::2]))
                self.assertEqual(options.get("-o"), "root")
                self.assertNotIn(options.get("-g"), (None, ACCOUNT))
                self.assertEqual(int(options["-m"], 8) & 0o022, 0, "group or others could write it")
                self.assertEqual(int(options["-m"], 8) & 0o444, 0o444, "the runner could not read it")

    def test_no_other_runner_gets_a_declaration(self):
        root, calls = self.run_activation()
        self.assertEqual([c for c in calls if "/.agents" in c[-1] and HOME not in c[-1]], [])
        self.assertEqual(sorted(p.name for p in (root / "var/lib/github-runners").iterdir()), ["eleven-m5-jarbird"])


if __name__ == "__main__":
    unittest.main()
