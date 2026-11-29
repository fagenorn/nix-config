"""The rule behind the stubbed scenario modules' shared-helper guard: a run is built through `Scenario.stubbed` of
`tests/engine_stubbed_scenario.py` and nowhere else, so a split test class cannot override `stubbed` and bypass the shared
fixture and the recording of the visited steps."""

from __future__ import annotations

import unittest

from tests.engine_stubbed_scenario import SCENARIO_FILE, direct_stubbed_runs

TIER = "fast"  # parses source text only

OVERRIDE = "class Split(Scenario):\n    def stubbed(self):\n        return StubbedRun(self)\n"
SHARED = ("class Scenario(unittest.TestCase):\n"
          "    def stubbed(self, **members):\n"
          "        return StubbedRun(test_case=self, **members)\n")


class DirectStubbedRunsTest(unittest.TestCase):
    def test_a_split_class_that_overrides_stubbed_to_build_a_run_by_hand_is_named(self):
        self.assertEqual(direct_stubbed_runs(OVERRIDE, "tests/test_engine_stubbed_split.py"), [3])

    def test_a_stubbed_method_of_another_class_in_the_shared_scenario_file_is_named(self):
        source = OVERRIDE.replace("Split(Scenario)", "Landing(Scenario)")

        self.assertEqual(direct_stubbed_runs(source, SCENARIO_FILE), [3])

    def test_a_module_level_stubbed_function_in_the_shared_scenario_file_is_named(self):
        source = "def stubbed(test):\n    return StubbedRun(test)\n"

        self.assertEqual(direct_stubbed_runs(source, SCENARIO_FILE), [2])

    def test_a_run_built_by_hand_in_a_test_method_is_named(self):
        source = "class T(Scenario):\n    def test_a(self):\n        StubbedRun(self)\n"

        self.assertEqual(direct_stubbed_runs(source, "tests/test_engine_stubbed_split.py"), [3])

    def test_the_stubbed_method_of_the_scenario_class_in_the_shared_scenario_file_is_allowed(self):
        self.assertEqual(direct_stubbed_runs(SHARED, SCENARIO_FILE), [])

    def test_the_same_scenario_class_in_any_other_file_is_named(self):
        self.assertEqual(direct_stubbed_runs(SHARED, "tests/test_engine_stubbed_split.py"), [3])


if __name__ == "__main__":
    unittest.main()
