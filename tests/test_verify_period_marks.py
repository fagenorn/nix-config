"""The check scripts that declare a period that is already over (`# verify-period: fixed`).

Reads every committed check script and compares the set that carries the mark with the set that cannot
measure a fresh period: a script that measures from the anchor (or its own start) stays unmarked.
Run: just agent-workflow-tests
"""

import unittest
from pathlib import Path

from agent_tools.verification.verify_run import FIXED_PERIOD, fixed_period_of

TIER = "fast"

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ROOT / "home/common/verify-pending/checks"

WHOLE = (
    "agent-workflow-tests-wall", "bypass-proof-managers", "cleanup-fix-checks", "console-look-answered",
    "console-manager-permission", "dotnet-job-wall", "dotnet-store-reuse-wall", "engine-applies-in-bound",
    "engine-deliver-past-setup", "engine-direct-past-implement", "land-queue-ci-runs", "land-queue-syncs",
    "live-fault-first-use", "lock-bump-merged", "omlx-memory-census-day", "omlx-memory-verify-day",
    "omlx-reactive-restart-day", "proof-run-green",
    # a window fixed at the activation of `--since`: once it is over, its answer cannot change
    "console-approved-action", "console-manager-merge", "console-production-rerun", "console-release-rerun",
    "console-takeover-merge", "engine-direct-delivered",
)
EXPECTED = {name: [""] for name in WHOLE} | {"memory-floor": ["ci-order", "priority"]}


class MarksTest(unittest.TestCase):
    def test_the_declared_fixed_periods_are_exactly_the_expected_set(self):
        observed = {
            path.name: sorted(m.group("first") or "" for m in FIXED_PERIOD.finditer(path.read_text(encoding="utf-8")))
            for path in sorted(CHECKS.iterdir())
            if path.is_file() and FIXED_PERIOD.search(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(observed, EXPECTED)

    def test_memory_floor_offers_run_again_only_for_the_subcommands_that_measure_afresh(self):
        text = (CHECKS / "memory-floor").read_text(encoding="utf-8")
        self.assertEqual(
            {arg: fixed_period_of(text, [arg]) for arg in ("week", "priority", "ci-order", "session-kill")},
            {"week": False, "priority": True, "ci-order": True, "session-kill": False},
        )


if __name__ == "__main__":
    unittest.main()
