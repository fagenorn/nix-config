"""The jarbird runner takes a verify slot, and holds at most two of the four (issue 2306).

The declaration is read from `eleven-m5.json`, the runners' packages from the evaluated
`eleven-m5` configuration (`tests/host_readings.py`: a pure evaluation, and on darwin the built packages),
and the activation step is the fragment of `system.activationScripts.launchd.text` that installs the
declarations, run with fakes of `install`, `mv`, `rm` and `chflags` against a scratch root, so it runs on any
machine, records the owners it asks for, and leaves the modes it asks for on disk; on darwin one test runs the
host's own `chflags` instead, since only it shows whether a flag change follows a symlink.
Run: just agent-workflow-tests
"""
import json
import os
import platform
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
STATE = "/var/lib/github-runners/eleven-m5-jarbird"
# Each fake records `<tool> <arguments>`, then does what the call asks of a scratch root and no more: `install`
# makes directories (mode applied to the last component, parents as a default mkdir -p makes them) or copies a
# file and sets its mode, `mv` drops `-T` (a rename that never follows a symlink at its target; the host's mv
# would move into a directory there), `chflags` records. Ownership needs root, so it is read from the record.
FAKES = {
    "install": """#!/bin/bash
echo "install $*" >> "$CALLS"
dirs=0; mode=
while getopts dm:o:g: opt; do case $opt in d) dirs=1;; m) mode=$OPTARG;; esac; done
shift $((OPTIND - 1))
if [ "$dirs" = 1 ]; then
  for d in "$@"; do mkdir -p "$d"; [ -z "$mode" ] || chmod "$mode" "$d"; done
else
  cp "$1" "$2"; [ -z "$mode" ] || chmod "$mode" "$2"
fi
""",
    "mv": """#!/bin/bash
echo "mv $*" >> "$CALLS"
args=(); for a in "$@"; do [ "$a" = -T ] || args+=("$a"); done
exec /bin/mv "${args[@]}"
""",
    "rm": """#!/bin/bash
echo "rm $*" >> "$CALLS"
exec /bin/rm "$@"
""",
    "chflags": """#!/bin/bash
echo "chflags $*" >> "$CALLS"
""",
}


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
        holders = {name for name, packages in self.got["packages"].items()
                   if any(p["mainProgram"] == "verify-slot" for p in packages)}
        self.assertEqual(holders, {"eleven-m5-jarbird"})

    def test_the_command_is_the_agent_tools_launcher_of_the_owners_accounts(self):
        packages = [p for p in self.got["packages"]["eleven-m5-jarbird"] if p["mainProgram"] == "verify-slot"]
        self.assertEqual([p["launcher"] for p in packages], [self.got["launcher"]])
        self.assertRegex(self.got["launcher"], r"^/nix/store/[0-9a-z]{32}-[^/]+/bin/verify-slot$")

    def test_the_launchd_activation_runs_the_fragment(self):
        self.assertIn(self.got["fragment"], self.got["activation"])

    def run_activation(self, prepare=None, real_chflags=False):
        """Run the fragment against a scratch root; `prepare(root)` plants what a job left before it runs."""
        root = Path(tempfile.mkdtemp(prefix="runner-verify-slot-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(root)])
        (root / "bin").mkdir()
        for name, body in FAKES.items():
            (root / "bin" / name).write_text(body, encoding="utf-8")
            (root / "bin" / name).chmod(0o755)
        text = re.sub(r"/nix/store/[0-9a-z]{32}-coreutils-[^/\s]+/bin/(\w+)", rf"{root}/bin/\1", self.got["fragment"])
        if real_chflags:  # immutable flags would block the scratch root's removal
            self.addCleanup(subprocess.run, ["/usr/bin/chflags", "-R", "nouchg", str(root)])
        else:
            text = text.replace("/usr/bin/chflags", f"{root}/bin/chflags")
        text = re.sub(r"(?<![\w.-])/var/lib/", f"{root}/var/lib/", text)
        if prepare:
            prepare(root)
        calls = root / "calls"
        done = subprocess.run(["/bin/bash", "-c", "set -e\n" + text], capture_output=True, text=True, timeout=60,
                              env={"PATH": "/usr/bin:/bin", "CALLS": str(calls)})
        self.assertEqual(done.returncode, 0, done.stderr)
        return root, [line.split() for line in calls.read_text(encoding="utf-8").splitlines()]

    @staticmethod
    def options(call):
        args = [a for a in call[1:-1] if a != "-d"]
        return dict(zip(args[::2], args[1::2]))

    def test_activation_installs_the_declaration_root_owned_and_beyond_the_runners_writing(self):
        root, calls = self.run_activation()
        agents = root / f"{STATE[1:]}/.agents"
        self.assertEqual((agents / "share/host-declaration.json").read_bytes(), DECLARATION.read_bytes())
        staged = f"{root}/var/lib/github-runner-host-declarations/eleven-m5-jarbird/.agents"
        for suffix in ("", "/share", "/share/host-declaration.json"):
            with self.subTest(path=suffix):
                made = [c for c in calls if c[0] == "install" and c[-1] == staged + suffix]
                self.assertEqual(len(made), 1, calls)
                options = self.options(made[0])
                self.assertEqual(options.get("-o"), "root")
                self.assertNotIn(options.get("-g"), (None, ACCOUNT))
        # The runner is neither owner nor in the group, so it reaches the file through the "other" bits on disk.
        for path, needed in ((agents, 0o505), (agents / "share", 0o505), (agents / "share/host-declaration.json", 0o404)):
            with self.subTest(mode=str(path)):
                mode = stat.S_IMODE(path.stat().st_mode)
                self.assertEqual(mode & 0o022, 0, "group or others could write it")
                self.assertEqual(mode & needed, needed, "the runner could not search or read it")
        self.assertIn(["mv", "-T", staged, f"{root}{STATE}/.agents"], calls)
        self.assertEqual([c for c in calls if c[0] == "chflags"][-1], ["chflags", "-h", "uchg", f"{root}{STATE}/.agents"])

    def test_the_state_dir_is_made_first_with_the_mode_nix_darwin_gives_it(self):
        root, calls = self.run_activation()
        state = f"{root}{STATE}"
        first = next(c for c in calls if c[0] == "install" and c[-1].startswith(state))
        self.assertEqual(first[-1], state, "a descendant would create the state dir as a 0755 parent")
        self.assertEqual(self.options(first), {"-m": "0750", "-o": "root", "-g": ACCOUNT})
        self.assertEqual(stat.S_IMODE(Path(state).stat().st_mode), 0o750)

    def test_the_state_dir_is_root_s_from_a_root_owned_parent_until_the_declaration_is_in_place(self):
        root, calls = self.run_activation()
        state = f"{root}{STATE}"
        parent = f"{root}/var/lib/github-runners"

        def first(match):
            return next(i for i, c in enumerate(calls) if match(c))

        made_parent = first(lambda c: c[0] == "install" and c[-1] == parent)
        locked = first(lambda c: c[0] == "install" and c[-1] == state)
        moved = first(lambda c: c[0] == "mv")
        flagged = first(lambda c: c[0] == "chflags" and c[1:3] == ["-h", "uchg"])
        handed_back = max(i for i, c in enumerate(calls) if c[0] == "install" and c[-1] == state)
        self.assertLess(made_parent, locked, "the shared account's parent must be root's before the state dir is used")
        self.assertLess(locked, moved)
        self.assertLess(moved, flagged)
        self.assertLess(flagged, handed_back, "the runner could rename .agents before it is immutable")
        self.assertEqual(self.options(calls[made_parent]), {"-m": "0755", "-o": "root", "-g": "wheel"})
        self.assertEqual(self.options(calls[handed_back]), {"-m": "0750", "-o": ACCOUNT, "-g": ACCOUNT})

    def test_a_state_dir_swapped_for_a_symlink_is_never_followed(self):
        victims = {}

        def plant(root):
            victim = root / "victim"
            victim.mkdir(mode=0o700)
            victim.chmod(0o700)
            victims["dir"] = victim
            (root / "var/lib/github-runners").mkdir(parents=True)
            (root / STATE[1:]).symlink_to(victim)

        root, calls = self.run_activation(plant)
        victim = victims["dir"]
        self.assertEqual(list(victim.iterdir()), [], "root wrote through the symlink")
        self.assertEqual(stat.S_IMODE(victim.stat().st_mode), 0o700, "root re-moded the symlink's target")
        self.assertEqual([c for c in calls if str(victim) in " ".join(c)], [])
        state = root / STATE[1:]
        self.assertFalse(state.is_symlink())
        self.assertEqual((state / ".agents/share/host-declaration.json").read_bytes(), DECLARATION.read_bytes())

    def test_what_the_runner_planted_at_agents_is_never_followed(self):
        victims = {}

        def plant(root):
            victim = root / "victim"
            victim.mkdir(mode=0o700)
            victim.chmod(0o700)
            victims["dir"] = victim
            state = root / STATE[1:]
            state.mkdir(parents=True)
            (state / ".agents").symlink_to(victim)

        root, calls = self.run_activation(plant)
        victim = victims["dir"]
        self.assertEqual(list(victim.iterdir()), [], "root wrote through the symlink")
        self.assertEqual(stat.S_IMODE(victim.stat().st_mode), 0o700, "root re-moded the symlink's target")
        self.assertEqual([c for c in calls if c[0] != "chflags" and str(victim) in " ".join(c)], [])
        agents = root / STATE[1:] / ".agents"
        self.assertFalse(agents.is_symlink())
        self.assertEqual((agents / "share/host-declaration.json").read_bytes(), DECLARATION.read_bytes())

    @unittest.skipUnless(platform.system() == "Darwin", "only the host's chflags shows whether it follows a symlink")  # suppress-standard:B23 only darwin's chflags can follow a symlink; no other host can run it
    def test_clearing_flags_never_reaches_through_what_the_runner_planted_at_agents(self):
        victims = {}

        def plant(root):
            victim = root / "victim"
            victim.mkdir()
            os.chflags(victim, stat.UF_IMMUTABLE)
            victims["dir"] = victim
            state = root / STATE[1:]
            state.mkdir(parents=True)
            (state / ".agents").symlink_to(victim)

        root, _ = self.run_activation(plant, real_chflags=True)
        self.assertTrue(os.stat(victims["dir"]).st_flags & stat.UF_IMMUTABLE, "chflags followed the symlink")
        self.assertTrue(os.stat(root / STATE[1:] / ".agents").st_flags & stat.UF_IMMUTABLE)

    def test_a_directory_the_runner_left_at_agents_is_replaced_whole(self):
        def plant(root):
            (root / STATE[1:] / ".agents/share").mkdir(parents=True)
            (root / STATE[1:] / ".agents/share/host-declaration.json").write_text("{}", encoding="utf-8")
            (root / STATE[1:] / ".agents/extra").write_text("x", encoding="utf-8")

        root, _ = self.run_activation(plant)
        agents = root / STATE[1:] / ".agents"
        self.assertEqual([p.name for p in agents.iterdir()], ["share"])
        self.assertEqual((agents / "share/host-declaration.json").read_bytes(), DECLARATION.read_bytes())

    def test_no_other_runner_gets_a_declaration(self):
        root, calls = self.run_activation()
        homes = f"{root}/var/lib/github-runners/"
        self.assertEqual([c for c in calls if homes in c[-1] and not c[-1].startswith(f"{root}{STATE}")], [])
        self.assertEqual([c for c in calls if "/var/lib/github-runner-host-declarations/" in c[-1]
                          and "eleven-m5-jarbird" not in c[-1] and c[-1] != f"{root}/var/lib/github-runner-host-declarations"], [])
        self.assertEqual(sorted(p.name for p in (root / "var/lib/github-runners").iterdir()), ["eleven-m5-jarbird"])


@unittest.skipUnless(platform.system() == "Darwin", "the built packages need a darwin builder")  # suppress-standard:B23 the built packages exist only on a darwin builder; CI's linux runs the evaluated tests
class RunnerVerifySlotBuiltTest(unittest.TestCase):
    """What the runners' packages contain once built, which their metadata does not show."""

    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "runner-verify-slot-built")

    def test_only_the_jarbird_runner_has_a_verify_slot_executable_and_it_is_the_launcher(self):
        holders = {name: entries for name, entries in self.got["holders"].items() if entries}
        self.assertEqual(list(holders), ["eleven-m5-jarbird"])
        (entry,) = holders["eleven-m5-jarbird"]
        link = Path(entry["path"])
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), self.got["launcher"])
        self.assertTrue(os.access(link, os.X_OK), "the command does not run")


if __name__ == "__main__":
    unittest.main()
