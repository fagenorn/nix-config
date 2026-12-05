"""Tests for `agent_tools.delivery.added_names`: the names a test file adds and the tests that reach them (issue 2232)."""

from __future__ import annotations

import unittest
from unittest import mock

from agent_tools.delivery import added_names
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


class ImportTimeTests(unittest.TestCase):
    TESTS = {"T": ["test_reads", "test_unrelated"]}

    def test_a_statement_that_binds_no_name_reaches_every_test_through_what_it_calls(self):
        rows = [
            ("a call that fills a registry",
             "import unittest\n\nREGISTRY = {}\n\n\ndef register():\n    REGISTRY['value'] = 1\n\n\nregister()\n\n\n"
             "class T(unittest.TestCase):\n    def test_reads(self):\n        self.assertEqual(REGISTRY['value'], 1)\n\n"
             "    def test_unrelated(self):\n        pass\n", "register"),
            ("a class attribute set from a call",
             "import unittest\n\n\ndef limit():\n    return 1\n\n\nunittest.TestCase.maxDiff = limit()\n\n\n"
             "class T(unittest.TestCase):\n    def test_reads(self):\n        self.assertEqual(self.maxDiff, 1)\n\n"
             "    def test_unrelated(self):\n        pass\n", "limit"),
            ("a mutation of a module list",
             "import unittest\n\n\n\ndef value():\n    return 1\n\n\ncache = []\ncache.append(value())\n\n\n"
             "class T(unittest.TestCase):\n    def test_reads(self):\n        self.assertEqual(cache[0], 1)\n\n"
             "    def test_unrelated(self):\n        pass\n", "value"),
        ]
        for label, text, name in rows:
            with self.subTest(label):
                self.assertEqual(reach(text, {name}, self.TESTS), ["T.test_reads", "T.test_unrelated"])

    def test_a_statement_that_calls_and_also_binds_a_name_runs_at_import_and_reaches_every_test(self):
        head = ("import unittest\n\nREGISTRY = {}\n\n\ndef register(*args):\n    REGISTRY['value'] = 1\n    return args\n\n\n")
        tail = ("\n\nclass T(unittest.TestCase):\n    def test_reads(self):\n        self.assertEqual(REGISTRY['value'], 1)\n\n"
                "    def test_unrelated(self):\n        pass\n")
        rows = [
            ("a for loop", "for item in range(1):\n    register(item)"),
            ("an assignment of a call", "RESULT = register()"),
            ("a decorator", "@register\ndef case():\n    pass"),
            ("an if that calls and binds", "if True:\n    register()\n    FLAG = 1"),
        ]
        for label, statement in rows:
            with self.subTest(label):
                self.assertEqual(reach(head + statement + tail, {"register"}, self.TESTS), ["T.test_reads", "T.test_unrelated"])

    def test_a_statement_that_calls_nothing_does_not_reach_a_test_that_never_names_the_changed_helper(self):
        text = ("import unittest\n\n\ndef helper():\n    return 1\n\n\nLIMIT = 3\n\n\nclass T(unittest.TestCase):\n"
                "    def test_reads(self):\n        self.assertEqual(helper(), 1)\n\n    def test_unrelated(self):\n        pass\n")

        self.assertEqual(reach(text, {"helper"}, self.TESTS), ["T.test_reads"])

    def test_an_overridden_initializer_or_framework_call_reaches_every_test_through_what_it_calls(self):
        head = "import unittest\n\n\nclass T(unittest.TestCase):\n"
        tail = ("    def helper(self):\n        return 1\n\n    def test_reads(self):\n        self.assertEqual(self.helper(), 1)\n\n"
                "    def test_unrelated(self):\n        pass\n")
        rows = [
            ("__init__", "    def __init__(self, name):\n        super().__init__(name)\n        self.x = self.helper()\n\n"),
            ("shortDescription", "    def shortDescription(self):\n        return str(self.helper())\n\n"),
        ]
        for label, override in rows:
            with self.subTest(label):
                self.assertEqual(reach(head + override + tail, set(), self.TESTS, {"T": {"helper"}}),
                                 ["T.test_reads", "T.test_unrelated"])

    def test_an_overridden_run_reaches_every_test_through_what_it_calls(self):
        text = ("import unittest\n\n\ndef helper():\n    return 1\n\n\nclass T(unittest.TestCase):\n"
                "    def run(self, result=None):\n        self.value = helper()\n        return super().run(result)\n\n"
                "    def test_reads(self):\n        self.assertEqual(self.value, 1)\n\n    def test_unrelated(self):\n        pass\n")

        self.assertEqual(reach(text, {"helper"}, self.TESTS), ["T.test_reads", "T.test_unrelated"])


class ReceiverTests(unittest.TestCase):
    def test_a_member_reached_through_a_class_call_is_read_with_that_class_as_cls(self):
        text = ("import unittest\n\n\nclass Producer:\n    @classmethod\n    def wrapper(cls):\n        return cls.helper()\n\n"
                "    @classmethod\n    def helper(cls):\n        return 1\n\n\n"
                "class Caller(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(Producer.wrapper(), 1)\n\n"
                "    def test_y(self):\n        pass\n")

        reached = reach(text, set(), {"Caller": ["test_x", "test_y"]}, {"Producer": {"helper"}})

        self.assertEqual(reached, ["Caller.test_x"])

    def test_super_stops_at_the_nearest_base_that_defines_the_member(self):
        text = ("import unittest\n\n\nclass A(unittest.TestCase):\n    def helper(self):\n        return 1\n\n\n"
                "class B(A):\n    def helper(self):\n        return 2\n\n\n"
                "class C(B):\n    def test_x(self):\n        self.assertEqual(super().helper(), 2)\n")
        delegating = text.replace("        return 2\n", "        return super().helper() + 1\n")

        self.assertEqual(reach(text, set(), {"C": ["test_x"]}, {"A": {"helper"}}), [])
        self.assertEqual(reach(delegating, set(), {"C": ["test_x"]}, {"A": {"helper"}}), ["C.test_x"])

    def test_an_edited_member_of_a_helper_class_is_reached_by_a_call_through_the_class_to_it_or_by_an_instance(self):
        text = ("import unittest\n\n\nclass Helpers:\n    def one(self):\n        return 1\n\n    @staticmethod\n    def two():\n"
                "        return 2\n\n\nclass T(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(Helpers.one(None), 1)\n\n"
                "    def test_two(self):\n        self.assertEqual(Helpers.two(), 2)\n\n"
                "    def test_instance(self):\n        self.assertEqual(Helpers().two(), 2)\n")
        tests = {"T": ["test_one", "test_two", "test_instance"]}

        self.assertEqual(reach(text, {"Helpers"}, tests, {"Helpers": {"one"}}), ["T.test_one", "T.test_instance"])
        self.assertEqual(reach(text, {"Helpers"}, tests), ["T.test_one", "T.test_two", "T.test_instance"])


class InstanceOfATestClassTests(unittest.TestCase):
    def test_a_load_of_a_test_class_name_reaches_its_changed_member_but_a_class_header_does_not(self):
        text = ("import unittest\n\n\nclass Walk(unittest.TestCase):\n    def compute(self):\n        return 1\n\n"
                "    def test_a(self):\n        pass\n\n\nclass Other(Walk):\n    def test_b(self):\n"
                "        self.assertEqual(Walk('test_a').compute(), 1)\n\n    def test_c(self):\n        pass\n")

        reached = reach(text, set(), {"Other": ["test_b", "test_c"]}, {"Walk": {"compute"}})

        self.assertEqual(reached, ["Other.test_b"])


class InheritedMemberLoadTests(unittest.TestCase):
    def test_a_load_of_a_subclass_that_inherits_an_edited_member_reaches_it(self):
        text = ("import unittest\n\n\nclass Walk(unittest.TestCase):\n    def compute(self):\n        return 1\n\n"
                "    def test_a(self):\n        pass\n\n\nclass Sub(Walk):\n    def test_s(self):\n        pass\n\n\n"
                "class Other(unittest.TestCase):\n    def test_b(self):\n"
                "        self.assertEqual(Sub('test_a').compute(), 1)\n\n    def test_c(self):\n        pass\n")

        reached = reach(text, set(), {"Other": ["test_b", "test_c"]}, {"Walk": {"compute"}})

        self.assertEqual(reached, ["Other.test_b"])


class ClassMethodFactoryTests(unittest.TestCase):
    def test_an_instance_a_classmethod_builds_with_cls_reaches_the_edited_member(self):
        template = ("import unittest\n\n\nclass Walk(unittest.TestCase):\n    @classmethod\n    def create(cls):\n"
                    "        return {build}\n\n    def compute(self):\n        return 1\n\n    def test_a(self):\n        pass\n\n\n"
                    "class Other(unittest.TestCase):\n    def test_b(self):\n"
                    "        self.assertEqual(Walk.create().compute(), 1)\n\n    def test_c(self):\n        pass\n")

        for build in ("cls('test_a')", "type(cls('test_a'))('test_a')", "Walk('test_a')"):
            with self.subTest(build=build):
                reached = reach(template.format(build=build), set(), {"Other": ["test_b", "test_c"]}, {"Walk": {"compute"}})

                self.assertEqual(reached, ["Other.test_b"])

    def test_a_classmethod_that_passes_cls_on_as_a_value_reaches_the_edited_member(self):
        template = ("import unittest\n\n\nclass Walk(unittest.TestCase):\n    @classmethod\n    def create(cls):\n"
                    "        {body}\n\n    def compute(self):\n        return 1\n\n    def test_a(self):\n        pass\n\n\n"
                    "class Other(unittest.TestCase):\n    def test_b(self):\n"
                    "        self.assertEqual(Walk.create().compute(), 1)\n\n    def test_c(self):\n        pass\n")
        bodies = ("return cls.__new__(cls)", "return object.__new__(cls)", "return super().__new__(cls)",
                  "return [*map(cls, ['test_a'])][0]", "return functools.partial(cls, 'test_a')()",
                  "make = cls\n        return make('test_a')", "return (lambda make: make('test_a'))(cls)",
                  "return type(cls('test_a')).__call__(cls, 'test_a')", "return map(type(cls('test_a')), ['test_a'])",
                  "return cls.__call__('test_a')")

        for body in bodies:
            with self.subTest(body=body):
                reached = reach(template.format(body=body), set(), {"Other": ["test_b", "test_c"]}, {"Walk": {"compute"}})

                self.assertEqual(reached, ["Other.test_b"])

    def test_a_classmethod_that_builds_nothing_does_not_reach_the_edited_member(self):
        template = ("import unittest\n\n\nclass Walk(unittest.TestCase):\n    @classmethod\n    def create(cls):\n"
                    "        return {body}\n\n    def compute(self):\n        return 1\n\n    def test_a(self):\n        pass\n\n\n"
                    "class Other(unittest.TestCase):\n    def test_b(self):\n        self.assertEqual(Walk.create(), 1)\n")

        for body in ("1", "cls.__name__", "type(cls).__name__", "len(cls.__mro__)"):
            with self.subTest(body=body):
                self.assertEqual(reach(template.format(body=body), set(), {"Other": ["test_b"]}, {"Walk": {"compute"}}), [])


class SubscriptedBaseTests(unittest.TestCase):
    TEMPLATE = ("import unittest\n\nREGISTRY = {{}}\n\n\nclass Helper:\n{hook}\n\n\nclass Plugin(Helper[int]):\n    pass\n\n\n"
                "class T(unittest.TestCase):\n    def test_registry(self):\n        self.assertEqual(REGISTRY[{key}], 1)\n\n"
                "    def test_other(self):\n        pass\n")
    HOOKS = {
        "class_getitem": ("    def __class_getitem__(cls, item):\n        REGISTRY[item] = {value}\n        return cls", "int"),
        "init_subclass": ("    def __init_subclass__(cls):\n        REGISTRY[cls.__name__] = {value}", "'Plugin'"),
    }

    def test_a_subscripted_base_runs_its_helper_class_at_import(self):
        for label, (hook, key) in self.HOOKS.items():
            with self.subTest(hook=label):
                base = self.TEMPLATE.format(hook=hook.format(value=1), key=key)
                work = self.TEMPLATE.format(hook=hook.format(value=2), key=key)

                changed = changed_names(base, work, ("T",))

                self.assertEqual(changed, frozenset({"Helper"}))
                self.assertEqual(reach(work, changed, {"T": ["test_registry", "test_other"]}),
                                 ["T.test_registry", "T.test_other"])


class SubscriptAtImportTests(unittest.TestCase):
    TEMPLATE = ("import unittest\n\nREGISTRY = {{}}\n\n\nclass Helper:\n    def __class_getitem__(cls, item):\n"
                "        REGISTRY[item] = {value}\n        return cls\n\n\n{use}\n\n\nclass T(unittest.TestCase):\n"
                "    def test_a(self):\n        self.assertEqual(REGISTRY[int], 1)\n\n    def test_b(self):\n        pass\n")

    def test_a_subscript_of_a_class_outside_a_class_header_runs_it_at_import(self):
        uses = ("ALIAS = Helper[int]", "x: Helper[int] = 0", "def f(a: Helper[int]):\n    return a",
                "def g() -> Helper[int]:\n    return None", "class C:\n    field: Helper[int]",
                "class C:\n    ALIAS = Helper[int]", "Same = Helper\nALIAS = Same[int]", "ALIAS = (Helper)[int]")

        for use in uses:
            with self.subTest(use=use):
                base = self.TEMPLATE.format(value=1, use=use)
                work = self.TEMPLATE.format(value=2, use=use)

                changed = changed_names(base, work, ("T",))

                self.assertEqual(changed, frozenset({"Helper"}))
                self.assertEqual(reach(work, changed, {"T": ["test_a", "test_b"]}), ["T.test_a", "T.test_b"])

    def test_a_subscript_of_a_name_that_is_no_class_of_the_file_does_not_reach_every_test(self):
        base = ("import unittest\n\nTABLE = {1: 1}\n\n\nvalue = 1\nALIAS = TABLE[1]\n\n\nclass T(unittest.TestCase):\n"
                "    def test_a(self):\n        self.assertEqual(value, 1)\n\n    def test_b(self):\n        pass\n")
        work = base.replace("TABLE = {1: 1}", "TABLE = {1: 2}")

        changed = changed_names(base, work, ("T",))

        self.assertEqual(changed, frozenset({"TABLE"}))
        self.assertEqual(reach(work, changed, {"T": ["test_a", "test_b"]}), [])


class MetaclassTests(unittest.TestCase):
    def test_a_metaclass_runs_at_import_through_a_class_header_that_names_it(self):
        base = ("import unittest\n\nREGISTRY = {}\n\n\nclass Meta(type):\n    def __new__(mcs, name, bases, body):\n"
                "        REGISTRY[name] = 1\n        return super().__new__(mcs, name, bases, body)\n\n\n"
                "class Plugin(metaclass=Meta):\n    pass\n\n\nclass T(unittest.TestCase):\n"
                "    def test_registry(self):\n        self.assertEqual(REGISTRY['Plugin'], 1)\n\n"
                "    def test_other(self):\n        pass\n")
        work = base.replace("REGISTRY[name] = 1", "REGISTRY[name] = 2")

        changed = changed_names(base, work, ("T",))

        self.assertEqual(changed, frozenset({"Meta"}))
        self.assertEqual(reach(work, changed, {"T": ["test_registry", "test_other"]}), ["T.test_registry", "T.test_other"])


class LoadTestsHookTests(unittest.TestCase):
    BASE = ("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n\n"
            "    def test_b(self):\n        self.fail('b')\n\n\ndef names():\n    return ('test_a',)\n\n\n"
            "def load_tests(loader, tests, pattern):\n    return unittest.TestSuite(T(name) for name in names())\n")

    def test_an_edited_load_tests_keeps_the_file_whole(self):
        work = self.BASE.replace("for name in names()", "for name in ('test_a', 'test_b')")

        self.assertIsInstance(changed_names(self.BASE, work, ("T",)), str)

    def test_an_edited_helper_of_load_tests_reaches_every_test(self):
        work = self.BASE.replace("return ('test_a',)", "return ('test_a', 'test_b')")

        changed = changed_names(self.BASE, work, ("T",))

        self.assertEqual(changed, frozenset({"names"}))
        self.assertEqual(reach(work, changed, {"T": ["test_a", "test_b"]}), ["T.test_a", "T.test_b"])


class OverridingDescendantTests(unittest.TestCase):
    TEXT = ("import unittest\n\n\nclass Base(unittest.TestCase):\n    def test_x(self):\n        pass\n\n    def test_y(self):\n"
            "        pass\n\n\nclass Child(Base):\n    def test_x(self):\n        super().test_x()\n\n    def test_z(self):\n"
            "        pass\n")
    TESTS = {"Base": ["test_x", "test_y"], "Child": ["test_x", "test_y", "test_z"]}

    def test_a_descendant_that_overrides_a_test_and_calls_super_runs_the_edited_body(self):
        plain = self.TEXT.replace("super().test_x()", "pass")
        qualified = self.TEXT.replace("super().test_x()", "Base.test_x(self)")

        self.assertEqual(inheritors(self.TEXT, "Base", "test_x", self.TESTS), ["Child.test_x"])
        self.assertEqual(inheritors(qualified, "Base", "test_x", self.TESTS), ["Child.test_x"])
        self.assertEqual(inheritors(plain, "Base", "test_x", self.TESTS), [])

    def test_a_class_call_resolves_from_that_class_past_a_middle_override_that_never_calls_on(self):
        text = ("import unittest\n\n\nclass Base(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(1, 1)\n\n\n"
                "class Mid(Base):\n    def test_x(self):\n        pass\n\n\n"
                "class Child(Mid):\n    def test_x(self):\n        Base.test_x(self)\n")
        tests = {"Base": ["test_x"], "Mid": ["test_x"], "Child": ["test_x"]}

        self.assertEqual(inheritors(text, "Base", "test_x", tests), ["Child.test_x"])

    def test_a_class_call_to_the_class_itself_does_not_loop(self):
        text = ("import unittest\n\n\nclass Base(unittest.TestCase):\n    def test_x(self):\n        pass\n\n\n"
                "class Child(Base):\n    def test_x(self):\n        Child.test_x(self)\n")

        self.assertEqual(inheritors(text, "Base", "test_x", {"Base": ["test_x"], "Child": ["test_x"]}), [])


class LookupCostTests(unittest.TestCase):
    def test_the_members_of_a_class_are_read_once_however_many_tests_it_has(self):
        def reads(count: int) -> int:
            body = "".join(f"    def test_{index}(self):\n        self.assertEqual(self.helper(), {index})\n\n"
                           for index in range(count))
            text = "import unittest\n\n\nclass T(unittest.TestCase):\n    def helper(self):\n        return 1\n\n" + body
            with mock.patch.object(added_names, "_members", wraps=added_names._members) as spy:
                reach(text, set(), {"T": [f"test_{index}" for index in range(count)]}, {"T": {"helper"}})
            return spy.call_count

        self.assertEqual(reads(40), reads(10))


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
