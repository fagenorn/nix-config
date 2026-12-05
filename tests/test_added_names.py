"""Tests for `agent_tools.delivery.added_names`: the names a test file adds and the tests that reach them (issue 2232)."""

from __future__ import annotations

import unittest

from agent_tools.delivery.added_names import changed_members, changed_names, inheritors, reach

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
        text = (REACHED.replace("self.assertEqual(self.helper(), 1)", "self.assertEqual(self.added(), 1)")
                .replace("    def helper(self):", "    def added(self):\n        return 1\n\n    def helper(self):"))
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


class ReachResolutionTests(unittest.TestCase):
    def test_a_test_that_calls_a_changed_member_of_a_class_outside_its_lineage_through_the_class_is_reached(self):
        text = ("import unittest\n\n\nclass Base:\n    def helper(self):\n        return 2\n\n\n"
                "class Other(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(Base.helper(self), 2)\n\n"
                "    def test_unrelated(self):\n        pass\n")

        reached = reach(text, set(), {"Other": ["test_value", "test_unrelated"]}, {"Base": {"helper"}})

        self.assertEqual(reached, ["Other.test_value"])

    def test_a_name_that_both_branches_of_an_unchanged_conditional_bind_reaches_the_test_that_reads_it(self):
        text = ("import unittest\n\nFLAG = 1\nif FLAG:\n    EXPECTED = 1\nelse:\n    EXPECTED = 2\n\n\n"
                "class T(unittest.TestCase):\n    def test_reads(self):\n        self.assertEqual(EXPECTED, 1)\n\n"
                "    def test_unrelated(self):\n        pass\n")

        reached = reach(text, {"FLAG"}, {"T": ["test_reads", "test_unrelated"]})

        self.assertEqual(reached, ["T.test_reads"])

    def test_a_changed_member_is_reached_through_self_only_by_the_class_whose_lookup_finds_it(self):
        text = ("import unittest\n\n\nclass Base(unittest.TestCase):\n    def helper(self):\n        return 1\n\n"
                "    def test_a(self):\n        self.assertEqual(self.helper(), 1)\n\n\n"
                "class Child(Base):\n    def helper(self):\n        return 2\n\n"
                "class Delegating(Base):\n    def helper(self):\n        return super().helper() + 1\n")
        tests = {"Base": ["test_a"], "Child": ["test_a"], "Delegating": ["test_a"]}

        reached = reach(text, set(), tests, {"Base": {"helper"}})

        self.assertEqual(reached, ["Base.test_a", "Delegating.test_a"])

    def test_a_base_named_in_a_class_header_does_not_bring_its_other_methods_into_a_subclass_test(self):
        text = ("import unittest\n\nfrom feature import old as origin\n\n\nclass Walk(unittest.TestCase):\n"
                "    def test_added(self):\n        self.assertEqual(origin(), 0)\n\n"
                "    def test_walk_untouched(self):\n        pass\n\n\n"
                "class SyncWalk(Walk):\n    def test_sync_untouched(self):\n        pass\n\n\n"
                "class Helper:\n    def value(self):\n        return origin()\n\n"
                "    def unused(self):\n        return origin()\n\n\n"
                "class Sub(Helper, unittest.TestCase):\n    def test_uses_value(self):\n"
                "        self.assertEqual(self.value(), 0)\n\n    def test_other(self):\n        pass\n")
        tests = {"Walk": ["test_added", "test_walk_untouched"],
                 "SyncWalk": ["test_added", "test_walk_untouched", "test_sync_untouched"],
                 "Sub": ["test_uses_value", "test_other"]}

        reached = reach(text, {"origin"}, tests)

        self.assertEqual(reached, ["Walk.test_added", "SyncWalk.test_added", "Sub.test_uses_value"])


class LineageTests(unittest.TestCase):
    def test_an_inherited_test_follows_the_method_resolution_order_of_a_diamond(self):
        text = ("import unittest\n\n\nclass Root(unittest.TestCase):\n    def test_x(self):\n        pass\n\n\n"
                "class Left(Root):\n    pass\n\n\nclass Right(Root):\n    def test_x(self):\n        pass\n\n\n"
                "class Leaf(Left, Right):\n    pass\n")
        tests = {name: ["test_x"] for name in ("Root", "Left", "Right", "Leaf")}

        self.assertEqual(inheritors(text, "Root", "test_x", tests), ["Left.test_x"])
        self.assertEqual(inheritors(text, "Right", "test_x", tests), ["Leaf.test_x"])


class GlobalTests(unittest.TestCase):
    def test_an_edit_under_an_existing_global_declaration_keeps_the_file_whole(self):
        base = "VALUE = 0\n\n\ndef configure():\n    global VALUE\n    VALUE = 1\n\n\nconfigure()\n"

        self.assertIsInstance(changed_names(base, base.replace("VALUE = 1", "VALUE = 2"), ()), str)
        self.assertIsInstance(changed_names(base, base + "NEW = 3\n", ()), str)


class ModuleFixtureTests(unittest.TestCase):
    def test_an_edited_module_fixture_keeps_the_file_whole_and_an_edited_helper_narrows(self):
        base = ("import unittest\n\n\ndef setUpModule():\n    pass\n\n\ndef tearDownModule():\n    pass\n\n\n"
                "def helper():\n    return 1\n")

        for fixture in ("setUpModule", "tearDownModule"):
            with self.subTest(fixture):
                work = base.replace(f"def {fixture}():\n    pass", f"def {fixture}():\n    return None")

                self.assertEqual(changed_names(base, work, ()), f"the module fixture `{fixture}` is edited")
        self.assertEqual(changed_names(base, base.replace("return 1", "return 2"), ()), frozenset({"helper"}))


if __name__ == "__main__":
    unittest.main()
