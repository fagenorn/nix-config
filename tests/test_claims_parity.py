"""The claims commands' recorded parity corpus replays the same on today's Python (issue 2071).

`tests/claims_parity.py` replays `tests/fixtures/claims-parity/*.json` against the implementation on
its command line, by default the Python source entries. A stand-in that prints a different line is
reported `differs (stdout)` and the replay exits 1, so a difference cannot pass unseen.
"""
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TIER = "integration"

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "claims_parity.py"
CORPUS = HERE / "fixtures" / "claims-parity"
SOURCE_ENTRY = [sys.executable, "-m", "agent_tools.claims.forge_claim"]
VERBS = ("acquire", "renew", "release", "status")

# Runs the real Python entry and changes the one line it prints.
DIFFERENT = '''\
import subprocess, sys
done = subprocess.run([sys.executable, "-m", "agent_tools.claims.forge_claim", *sys.argv[1:]],
                      capture_output=True, text=True)
sys.stderr.write(done.stderr)
sys.stdout.write("a different line\\n" + done.stdout)
sys.exit(done.returncode)
'''


def replay(*args: str) -> tuple[int, str]:
    done = subprocess.run([sys.executable, str(HARNESS), *args], capture_output=True, text=True, timeout=600)
    return done.returncode, done.stdout


class ClaimsParityTest(unittest.TestCase):
    def test_forge_claim_verbs_replay_same_on_python(self):
        self.assertTrue((CORPUS / "forge-claim.json").is_file(), "the recorded corpus is missing")
        self.assertTrue(HARNESS.is_file(), "the replay harness is missing")
        code, out = replay()
        lines = out.splitlines()
        summary = re.fullmatch(r"parity: (\d+) cases, 0 differ", lines[-1]) if lines else None
        self.assertIsNotNone(summary, out)
        count = int(summary.group(1))
        self.assertGreater(count, 0)
        self.assertEqual(code, 0, out)
        self.assertEqual([line for line in lines[:-1] if line.endswith(": same")], lines[:-1])
        self.assertEqual(len(lines) - 1, count)
        for verb in VERBS:
            self.assertTrue(any(line.startswith(f"{verb}/") for line in lines), f"no {verb} case in {out}")

        with tempfile.TemporaryDirectory() as tmp:
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(DIFFERENT, encoding="utf-8")
            code, out = replay("--forge-claim", f"{sys.executable} {stand_in}")
        lines = out.splitlines()
        self.assertEqual(code, 1, out)
        self.assertEqual(lines[-1], f"parity: {count} cases, {count} differ")
        self.assertEqual([line for line in lines[:-1] if line.endswith(": differs (stdout)")], lines[:-1])
        self.assertEqual(len(lines) - 1, count)

    def test_owner_action_replays_same_on_python(self):
        code, out = replay("--only", "owner-action/")
        lines = out.splitlines()
        summary = re.fullmatch(r"parity: (\d+) cases, 0 differ", lines[-1]) if lines else None
        self.assertIsNotNone(summary, out)
        count = int(summary.group(1))
        self.assertGreater(count, 0, "the corpus holds no owner-action case")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(lines) - 1, count)
        self.assertEqual([line for line in lines[:-1] if line.startswith("owner-action/") and line.endswith(": same")],
                         lines[:-1])


if __name__ == "__main__":
    unittest.main()
