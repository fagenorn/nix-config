"""Tests for `agent_tools.delivery.added_names`: the names a test file adds and the tests that reach them (issue 2232)."""

from __future__ import annotations

import unittest

from agent_tools.delivery.added_names import changed_members, changed_names, reach

TIER = "fast"

REACHED = '''import unittest

TARGET = 1


def other():
    return 2


class Plain(unittest.TestCase):
    def helper(self):
        return TARGET

    def test_reaches_the_name(self):
        self.assertEqual(TARGET, 1)

    def test_reaches_it_through_a_helper(self):
        self.assertEqual(self.helper(), 1)

    def test_is_unrelated(self):
        self.assertEqual(other(), 2)


class Prepared(unittest.TestCase):
    def setUp(self):
        self.value = TARGET

    def test_first(self):
        self.assertEqual(other(), 2)

    def test_second(self):
        self.assertEqual(other(), 2)
'''


class ReachTests(unittest.TestCase):
    def test_a_test_is_reached_by_what_it_loads_directly_or_through_a_helper_or_a_hook_and_never_by_a_sibling(self):
        tests = {"Plain": ["test_reaches_the_name", "test_reaches_it_through_a_helper", "test_is_unrelated"],
                 "Prepared": ["test_first", "test_second"]}

        reached = reach(REACHED, {"TARGET"}, tests)

        self.assertEqual(reached, ["Plain.test_reaches_the_name", "Plain.test_reaches_it_through_a_helper",
                                   "Prepared.test_first", "Prepared.test_second"])

    def test_a_test_is_reached_by_an_added_member_of_its_class_only_through_self(self):
        text = REACHED.replace("self.assertEqual(self.helper(), 1)", "self.assertEqual(self.added(), 1)")
        tests = {"Plain": ["test_reaches_the_name", "test_reaches_it_through_a_helper", "test_is_unrelated"]}

        reached = reach(text, set(), tests, {"Plain": {"added"}})

        self.assertEqual(reached, ["Plain.test_reaches_it_through_a_helper"])


class AddedNamesTests(unittest.TestCase):
    def test_moving_a_statement_across_the_rebinding_of_a_name_it_loads_keeps_the_file_whole(self):
        base = "VALUE = 1\nEXPECTED = VALUE\nVALUE = 2\n"
        moved = "VALUE = 1\nVALUE = 2\nEXPECTED = VALUE\nNEW = 3\n"
        appended = base + "NEW = 3\n"

        self.assertIsInstance(changed_names(base, moved, ()), str)
        self.assertEqual(changed_names(base, appended, ()), frozenset({"NEW"}))

    def test_an_added_async_hook_keeps_the_whole_class_though_no_test_loads_it(self):
        base = "import unittest\n\n\nclass T(unittest.IsolatedAsyncioTestCase):\n    def test_a(self):\n        pass\n"
        rows = ["asyncSetUp", "asyncTearDown"]
        for hook in rows:
            with self.subTest(hook):
                work = base + f"\n    async def {hook}(self):\n        pass\n"

                self.assertIsInstance(changed_members(base, work, "T"), str)

        helper = base + "\n    def helper(self):\n        pass\n"
        self.assertEqual(changed_members(base, helper, "T"), frozenset({"helper"}))


if __name__ == "__main__":
    unittest.main()
