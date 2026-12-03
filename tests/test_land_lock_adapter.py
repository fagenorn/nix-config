"""The land lock's JSON adapter: one child argv in, one parsed JSON line out, and the shared format constants."""
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent_tools.claims import forge_land_lock, land_lock_adapter

TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parents[1]


class RecordedRunner:
    """Stands in for the adapter's `subprocess`: records each `run` and answers one printed line."""

    def __init__(self, stdout: str):
        self.stdout = stdout
        self.calls: list[tuple[list[str], dict]] = []

    def run(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        return SimpleNamespace(stdout=self.stdout, returncode=3)


class LandLockAdapterTest(unittest.TestCase):
    def test_a_lock_action_is_one_child_argv_and_one_parsed_json_line(self):
        line = {"command": "land", "verdict": "land-contended", "pr": 9, "waited_on": [9]}
        runner = RecordedRunner(json.dumps(line) + "\n")
        argv = ["forge-claim", "land", "acquire", "--repo", "o/w", "--branch", "main", "--sha", "a" * 40]
        original = list(argv)
        self.addCleanup(setattr, land_lock_adapter, "subprocess", land_lock_adapter.subprocess)
        land_lock_adapter.subprocess = runner
        answer = land_lock_adapter.land(argv)
        self.assertEqual(line, answer)
        self.assertEqual([original], [call[0] for call in runner.calls])
        self.assertEqual({"capture_output": True, "text": True, "check": False}, runner.calls[0][1])

    def test_the_row_is_the_forge_claim_row_of_the_command_table(self):
        table = (REPO_ROOT / "lib/agent-tools.nix").read_text(encoding="utf-8")
        row = re.search(rf'^\s*"{re.escape(land_lock_adapter.NAME)}" = "([^"]+)";', table, re.M)
        self.assertEqual("forge-claim", land_lock_adapter.NAME)
        self.assertEqual("claims.forge_claim", land_lock_adapter.ROW)
        self.assertIsNotNone(row)
        self.assertEqual(row.group(1), land_lock_adapter.ROW)

    def test_the_land_ref_formats_are_pinned_to_their_literals(self):
        self.assertEqual("refs/agent-locks/land/", land_lock_adapter.LOCK_PREFIX)
        self.assertEqual("refs/agent-locks/land-beat/", land_lock_adapter.BEAT_PREFIX)
        self.assertEqual("refs/agent-locks/land-wait/", land_lock_adapter.WAIT_PREFIX)
        self.assertEqual("refs/agent-locks/land-return/", land_lock_adapter.RETURN_PREFIX)
        self.assertEqual("refs/agent-locks/land-lease/", land_lock_adapter.LEASE_PREFIX)
        self.assertEqual(r"(\d+)-(\d+)-(\d+)", land_lock_adapter.WAITER_PATTERN)
        self.assertEqual(r"freed-(\d+)-(\d+)", land_lock_adapter.FREED_PATTERN)
        self.assertEqual(390, land_lock_adapter.QUEUE_LIVE)
        self.assertEqual(60, land_lock_adapter.QUEUE_SKEW)

    def test_the_land_lock_takes_its_formats_from_the_adapter(self):
        lock = forge_land_lock
        self.assertEqual(3 * lock.POLL + 30, land_lock_adapter.QUEUE_LIVE)
        self.assertEqual(land_lock_adapter.QUEUE_LIVE, lock.QUEUE_LIVE)
        self.assertEqual(land_lock_adapter.QUEUE_SKEW, lock.QUEUE_SKEW)
        self.assertEqual(land_lock_adapter.LOCK_PREFIX, lock.LOCK_PREFIX)
        self.assertEqual(land_lock_adapter.BEAT_PREFIX, lock.BEAT_PREFIX)
        self.assertEqual(land_lock_adapter.WAIT_PREFIX, lock.WAIT_PREFIX)
        self.assertEqual(land_lock_adapter.RETURN_PREFIX, lock.RETURN_PREFIX)
        self.assertEqual(land_lock_adapter.LEASE_PREFIX, lock.LEASE_PREFIX)
        self.assertEqual(land_lock_adapter.WAITER_PATTERN, lock.WAITER.pattern)
        self.assertEqual(land_lock_adapter.FREED_PATTERN, lock.FREED.pattern)


if __name__ == "__main__":
    unittest.main()
