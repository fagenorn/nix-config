"""The local suite holds no file whose recorded time is over the 60 s ceiling (issue 2271).

The local suite is what `just test-touched` can run: the `agent-workflow-tests` recipe's members less the online-only
entries of the `test-touched` recipe, plus its `--pair` targets (the lifecycle guard's table, which the suite recipe
excludes); the times are the committed `suite_timings.json`, which each passed checks run rewrites (ADR-delivery-038).
"""

import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import local_suite, suite_runner

TIER = "fast"  # reads two committed files and the justfile; no process

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD_TABLE = "tests/test_claude_permission_guard.py"


def justfile_text() -> str:
    return (REPO_ROOT / "justfile").read_text(encoding="utf-8")


def local_members() -> list[str]:
    members = suite_runner.suite_members(justfile_text(), REPO_ROOT)
    return local_suite.local_run_members(members, justfile_text(), REPO_ROOT)


class CeilingTest(unittest.TestCase):
    def assert_none_over_ceiling(self, timings, members):
        over = local_suite.over_ceiling(timings, members, local_suite.CEILING_SECONDS)
        self.assertEqual([], over, "local suite files over 60 s: speed each up or add it to online_only.json")

    def test_no_local_suite_file_has_a_recorded_time_over_60_seconds(self):
        members = local_members()
        timings = suite_runner.load_timings()
        self.assertTrue(members, "the local suite has no member")
        self.assertEqual(60.0, local_suite.CEILING_SECONDS)
        self.assert_none_over_ceiling(timings, members)
        planted = next(m for m in members if m in timings)
        with self.assertRaises(AssertionError) as raised:
            self.assert_none_over_ceiling({**timings, planted: local_suite.CEILING_SECONDS + 1}, members)
        self.assertIn(planted, str(raised.exception))

    def test_the_local_suite_files_recorded_times_add_up_to_at_most_3000_seconds(self):
        members = local_members()
        timings = suite_runner.load_timings()
        total = local_suite.recorded_total(timings, members)
        self.assertLessEqual(total, local_suite.TOTAL_SECONDS,
                             f"local suite recorded {total:.0f} s: speed files up or add them to online_only.json")

    def test_the_local_suite_holds_the_guards_pair_target_the_suite_recipe_excludes(self):
        members = suite_runner.suite_members(justfile_text(), REPO_ROOT)
        self.assertNotIn(GUARD_TABLE, members)
        self.assertIn(GUARD_TABLE, local_members())
        timings = {GUARD_TABLE: local_suite.CEILING_SECONDS + 1}
        with self.assertRaises(AssertionError) as raised:
            self.assert_none_over_ceiling(timings, local_members())
        self.assertIn(GUARD_TABLE, str(raised.exception))
        self.assertEqual(timings[GUARD_TABLE], local_suite.recorded_total(timings, local_members()))


class LocalRunMembersTest(unittest.TestCase):
    JUSTFILE = (
        "build:\n  true\n\n"
        "test-touched:\n"
        "  python3 -m x --pair a.py=tests/test_pair.py --online-only 'tests/test_b.py' \\\n"
        "    --online-only-file lists.json --online-only-file=more.json --pair b.py=tests/test_member.py\n\n"
        "other:\n  --online-only tests/test_d.py\n"
    )

    def test_it_drops_every_online_only_form_and_adds_a_pair_target_that_is_no_member(self):
        """Checks the reader that fixes the local suite's members: globs from a list file, an extra `--online-only` and the `--opt=value` form all leave the run, and a pair target outside the suite joins it."""
        members = ["tests/test_engine_land_a.py", "tests/test_b.py", "tests/test_c.py",
                   "tests/test_d.py", "tests/test_member.py", "tests/test_e.py"]
        with tempfile.TemporaryDirectory() as scratch:
            Path(scratch, "lists.json").write_text('["tests/test_engine_land_*.py"]', encoding="utf-8")
            Path(scratch, "more.json").write_text('["tests/test_e.py"]', encoding="utf-8")
            local = local_suite.local_run_members(members, self.JUSTFILE, Path(scratch))
        self.assertEqual(["tests/test_c.py", "tests/test_d.py", "tests/test_member.py", "tests/test_pair.py"], local)

    def test_it_refuses_a_justfile_without_the_recipe(self):
        with self.assertRaises(ValueError):
            local_suite.local_run_members([], "build:\n  true\n", REPO_ROOT)


if __name__ == "__main__":
    unittest.main()
