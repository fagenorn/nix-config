"""A test file with no row in `suite_timings.json` gets a default estimate (issue 1999, AC9).

`DefaultEstimateTest` copies the source and test trees to a temporary directory, adds
`tests/test_engine_brand_new.py` there as a registered engine coverage module with no
timing row, runs the committed-timings test classes in that copy, and then orders and
shards the new member with the runner's own functions.
"""

from __future__ import annotations

import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import suite_runner

TIER = "integration"  # copies the trees and runs a child unittest process

REPO_ROOT = Path(__file__).resolve().parents[1]
NEW_MEMBER = "tests/test_engine_brand_new.py"
COMMITTED_TIMINGS_CLASSES = (
    "tests.test_suite_runner.CommittedTimingsTest",
    "tests.test_suite_runner_split.CommittedEngineTimingsTest",
)
BRAND_NEW = 'TIER = "fast"\n'


class DefaultEstimateTest(unittest.TestCase):
    def copy_with_new_member(self, root: Path) -> None:
        for name in ("python", "tests"):
            shutil.copytree(REPO_ROOT / name, root / name,
                            ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(REPO_ROOT / "justfile", root / "justfile")  # the committed-timings test reads the members from it
        (root / NEW_MEMBER).write_text(BRAND_NEW, encoding="utf-8")
        coverage = root / "tests" / "engine_step_coverage.py"
        text = coverage.read_text(encoding="utf-8")
        marker = "COVERAGE_MODULES = ("
        self.assertIn(marker, text)
        coverage.write_text(text.replace(marker, marker + '"tests.test_engine_brand_new", ', 1),
                            encoding="utf-8")

    def test_a_new_test_file_with_no_timing_row_fails_no_timing_test_and_is_ordered_by_the_default_estimate(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            self.copy_with_new_member(root)
            timings = suite_runner.load_timings(root / "python" / "agent_tools" / "delivery"
                                                / "suite_timings.json")
            self.assertNotIn(NEW_MEMBER, timings)
            environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                           "PYTHONPATH": os.pathsep.join([str(root / "python"), str(root)])}
            ran = subprocess.run([sys.executable, "-m", "unittest", *COMMITTED_TIMINGS_CLASSES],
                                 cwd=root, env=environment, capture_output=True, text=True,
                                 timeout=300, check=False)
            self.assertEqual(ran.returncode, 0, ran.stderr)

            recorded = sorted(timings)
            members = [NEW_MEMBER, *recorded]
            mean = statistics.fmean(timings[name] for name in recorded)
            self.assertEqual(suite_runner.default_estimate(members, timings), mean)
            self.assertEqual(suite_runner.default_estimate([NEW_MEMBER], timings), 0.0)
            self.assertEqual(suite_runner.schedule_order(members, timings)[0], 0)
            units = suite_runner.plan_units(members, timings, lambda _member: [])
            self.assertEqual(suite_runner.unit_order(units)[0], 0)

            stand_in = "tests/test_engine_stand_in.py"
            for count in (2, 3, 4, 7):
                with self.subTest(count=count):
                    shards = suite_runner.assign_shards(members, timings, count)
                    placed = next(i for i, shard in enumerate(shards) if NEW_MEMBER in shard)
                    twin = suite_runner.assign_shards(
                        [stand_in, *recorded], {**timings, stand_in: mean}, count)
                    twin_placed = next(i for i, shard in enumerate(twin) if stand_in in shard)
                    self.assertEqual(placed, twin_placed)


if __name__ == "__main__":
    unittest.main()
