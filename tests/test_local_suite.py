"""The local suite holds no file whose recorded time is over the 60 s ceiling (issue 2271).

The local suite is the `agent-workflow-tests` recipe's members less the entries of `online_only.json`;
the times are the committed `suite_timings.json`, which each passed checks run rewrites (ADR-delivery-038).
"""

import unittest
from pathlib import Path

from agent_tools.delivery import local_suite, suite_runner

TIER = "fast"  # reads two committed files and the justfile; no process

REPO_ROOT = Path(__file__).resolve().parents[1]
ONLINE_ONLY_LIST = REPO_ROOT / "python" / "agent_tools" / "delivery" / "online_only.json"


def local_members() -> list[str]:
    members = suite_runner.suite_members((REPO_ROOT / "justfile").read_text(encoding="utf-8"), REPO_ROOT)
    return local_suite.local_members(members, local_suite.load_online_only(ONLINE_ONLY_LIST))


class CeilingTest(unittest.TestCase):
    def test_no_local_suite_file_has_a_recorded_time_over_60_seconds(self):
        members = local_members()
        timings = suite_runner.load_timings()
        self.assertTrue(members, "the local suite has no member")
        over = local_suite.over_ceiling(timings, members, local_suite.CEILING_SECONDS)
        self.assertEqual([], over, "local suite files over 60 s: speed each up or add it to online_only.json")
        planted = next(m for m in members if m in timings)
        with self.assertRaises(AssertionError) as raised:
            self.assertEqual([], local_suite.over_ceiling({**timings, planted: 61.0}, members, 60.0), planted)
        self.assertIn(planted, str(raised.exception))

    def test_the_local_suite_files_recorded_times_add_up_to_at_most_3000_seconds(self):
        members = local_members()
        timings = suite_runner.load_timings()
        total = local_suite.recorded_total(timings, members)
        self.assertLessEqual(total, local_suite.TOTAL_SECONDS,
                             f"local suite recorded {total:.0f} s: speed files up or add them to online_only.json")


if __name__ == "__main__":
    unittest.main()
