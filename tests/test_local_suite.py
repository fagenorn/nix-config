"""The local suite holds no file whose recorded time is over the 60 s ceiling and adds up to at most 3,000 s (issues 2271, 2574, 2830).

The local suite is what `just test-touched` can run: the `agent-workflow-tests` recipe's members with a case the online
runners (Linux) skip (the online checks run every other member), plus its `--pair` targets (the lifecycle guard's table, which the
suite recipe excludes); the times are the committed `suite_timings.json`, which each passed checks run rewrites (ADR-delivery-038).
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


class LocalSuiteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.members = suite_runner.suite_members(justfile_text(), REPO_ROOT)
        cls.local = local_suite.local_run_members(cls.members, justfile_text(), REPO_ROOT)

    def assert_none_over_ceiling(self, timings, members):
        over = local_suite.over_ceiling(timings, members, local_suite.CEILING_SECONDS)
        self.assertEqual([], over, "local suite files over 60 s: speed each up")

    def test_no_local_suite_file_has_a_recorded_time_over_60_seconds(self):
        members = self.local
        timings = suite_runner.load_timings()
        self.assertTrue(members, "the local suite has no member")
        self.assertEqual(60.0, local_suite.CEILING_SECONDS)
        self.assert_none_over_ceiling(timings, members)
        planted = next(m for m in members if m in timings)
        with self.assertRaises(AssertionError) as raised:
            self.assert_none_over_ceiling({**timings, planted: local_suite.CEILING_SECONDS + 1}, members)
        self.assertIn(planted, str(raised.exception))

    def test_the_local_suite_files_recorded_times_add_up_to_at_most_3000_seconds(self):
        members = self.local
        timings = suite_runner.load_timings()
        total = local_suite.recorded_total(timings, members)
        self.assertLessEqual(total, local_suite.TOTAL_SECONDS,
                             f"local suite recorded {total:.0f} s: speed files up")

    def test_the_local_suite_holds_the_guards_pair_target_the_suite_recipe_excludes(self):
        self.assertNotIn(GUARD_TABLE, self.members)
        self.assertIn(GUARD_TABLE, self.local)
        timings = {GUARD_TABLE: local_suite.CEILING_SECONDS + 1}
        with self.assertRaises(AssertionError) as raised:
            self.assert_none_over_ceiling(timings, self.local)
        self.assertIn(GUARD_TABLE, str(raised.exception))
        self.assertEqual(timings[GUARD_TABLE], local_suite.recorded_total(timings, self.local))


class LocalRunMembersTest(unittest.TestCase):
    JUSTFILE = (
        "build:\n  true\n\n"
        "test-touched:\n"
        "  python3 -m x --pair a.py=tests/test_pair.py --online-suite \\\n"
        "    --pair=b.py=tests/test_skip.py --pair c.py=tests/test_pair.py\n\n"
        "other:\n  --pair d.py=tests/test_other.py\n"
    )
    SKIPPING = "import sys\nimport unittest\n\n\n@unittest.skipIf(sys.platform == 'linux', 'r')\nclass T:\n    pass\n"

    def test_it_keeps_the_members_with_a_platform_skip_and_adds_a_pair_target_that_is_no_member(self):
        """Checks the reader that fixes the local suite's members: a member with a platform skip stays, a plain member and a member that is a pair target leave, and each pair target outside the suite joins once, in either option form."""
        members = ["tests/test_skip.py", "tests/test_plain.py", "tests/test_skip_b.py", "tests/test_data.json"]
        with tempfile.TemporaryDirectory() as scratch:
            (Path(scratch) / "tests").mkdir()
            for name, text in (("test_skip.py", self.SKIPPING), ("test_skip_b.py", self.SKIPPING.replace("skipIf(sys.platform == 'linux'", "skipUnless(sys.platform == 'darwin'")),
                               ("test_plain.py", "import unittest\n"), ("test_data.json", self.SKIPPING)):
                (Path(scratch) / "tests" / name).write_text(text, encoding="utf-8")
            local = local_suite.local_run_members(members, self.JUSTFILE, Path(scratch))
        self.assertEqual(["tests/test_skip.py", "tests/test_skip_b.py", "tests/test_pair.py"], local)

    def test_it_refuses_a_justfile_without_the_recipe(self):
        with self.assertRaises(ValueError):
            local_suite.local_run_members([], "build:\n  true\n", REPO_ROOT)


DARWIN = local_suite.Host("darwin", "Darwin", False)
LINUX = local_suite.ONLINE


class PlatformSkipTest(unittest.TestCase):
    DARWIN_CLASS = (
        "import platform\nimport unittest\n\n\n"
        "@unittest.skipUnless(platform.system() == \"Darwin\", \"needs darwin\")\n"
        "class DarwinTest(unittest.TestCase):\n    def test_it(self):\n        pass\n"
    )
    HELPER = ("import sys\nimport unittest\n\n"
              "IS_MAC = sys.platform == 'darwin'\n"
              "ON_DARWIN = unittest.skipUnless(sys.platform == 'darwin', 'darwin only')\n"
              "ON_LINUX = unittest.skipIf(sys.platform != 'linux', 'linux only')\n"
              "ANY_HOST = unittest.skipUnless(True, 'always')\n")
    BODY = "class T(unittest.TestCase):\n    def test_it(self):\n"

    def in_tree(self, files, call):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "tests").mkdir()
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            return call(root, [n for n in sorted(files) if n.startswith("tests/test_")])

    def platform_skipped(self, files):
        return self.in_tree(files, local_suite.platform_skipped)

    def cases(self, text, host=DARWIN):
        return self.in_tree({"tests/test_m.py": text}, lambda root, members: local_suite.local_cases(root, members[0], host))

    def test_a_member_with_a_darwin_only_class_is_found_and_a_plain_one_is_not(self):
        files = {"tests/test_darwin.py": self.DARWIN_CLASS, "tests/test_local.py": "import unittest\n"}
        self.assertEqual(["tests/test_darwin.py"], self.platform_skipped(files))

    def test_a_platform_condition_is_found_in_a_call_a_sys_platform_read_and_an_imported_decorator(self):
        files = {
            "tests/helper.py": self.HELPER,
            "tests/test_call.py": "import platform\nimport unittest\n\n\nclass T(unittest.TestCase):\n"
                                  "    @unittest.skipIf(platform.system() == 'Linux', 'r')\n    def test_it(self):\n        pass\n",
            "tests/test_sys.py": "import sys\nfrom unittest import skipUnless\n\n\n"
                                 "class T:\n    @skipUnless(sys.platform == 'darwin', 'r')\n    def test_it(self):\n        pass\n",
            "tests/test_imported.py": "from .helper import ON_DARWIN\n\n\nclass T:\n    @ON_DARWIN\n    def test_it(self):\n        pass\n",
            "tests/test_other.py": "from .helper import ANY_HOST\n\n\nclass T:\n    @ANY_HOST\n    def test_it(self):\n        pass\n",
            "tests/test_plain.py": "import unittest\n\n\n@unittest.skipIf(False, 'never')\nclass T:\n    pass\n",
        }
        self.assertEqual(["tests/test_call.py", "tests/test_imported.py", "tests/test_sys.py"],
                         self.platform_skipped(files))

    def test_a_platform_condition_bound_to_a_constant_or_skipped_in_the_body_is_found(self):
        files = {
            "tests/helper.py": self.HELPER,
            "tests/test_const.py": "import platform\nimport unittest\n\nDARWIN = platform.system() == 'Darwin'\n\n\n"
                                   "@unittest.skipUnless(DARWIN, 'needs darwin')\nclass T:\n    pass\n",
            "tests/test_chain.py": "import sys\nfrom unittest import skipIf\n\nBASE = sys.platform\n"
                                   "OTHER = BASE.startswith('linux')\n\n\n@skipIf(OTHER, 'r')\nclass T:\n    pass\n",
            "tests/test_imported_const.py": "import unittest\nfrom .helper import IS_MAC\n\n\n"
                                            "@unittest.skipUnless(IS_MAC, 'r')\nclass T:\n    pass\n",
            "tests/test_skip_test.py": "import sys\nimport unittest\n\n\n" + self.BODY +
                                       "        if sys.platform != 'darwin':\n            self.skipTest('needs darwin')\n",
            "tests/test_raise.py": "import platform\nimport unittest\n\nDARWIN = platform.system() == 'Darwin'\n\n\n" + self.BODY +
                                   "        if not DARWIN:\n            raise unittest.SkipTest('needs darwin')\n",
            "tests/test_module.py": "from . import helper\n\n\nclass T:\n    @helper.ON_DARWIN\n"
                                    "    def test_it(self):\n        pass\n",
            "tests/test_dotted.py": "import tests.helper\n\n\nclass T:\n    @tests.helper.ON_DARWIN\n"
                                    "    def test_it(self):\n        pass\n",
            "tests/test_plain_constant.py": "import unittest\n\nFAST = True\n\n\n@unittest.skipUnless(FAST, 'r')\nclass T:\n    pass\n",
            "tests/test_other_condition.py": "import os\nimport unittest\n\n\n" + self.BODY +
                                             "        if os.environ.get('X'):\n            self.skipTest('r')\n",
            "tests/test_platform_branch.py": "import sys\nimport unittest\n\n\n" + self.BODY +
                                             "        if sys.platform == 'darwin':\n            return\n",
        }
        self.assertEqual(["tests/test_chain.py", "tests/test_const.py", "tests/test_dotted.py",
                          "tests/test_imported_const.py", "tests/test_module.py", "tests/test_raise.py",
                          "tests/test_skip_test.py"],
                         self.platform_skipped(files))

    def test_a_skip_a_linux_run_does_not_take_is_no_member_of_the_local_suite(self):
        """The online runners are Linux: a case they run is the online checks' to run, whatever platform names its condition."""
        files = {
            "tests/helper.py": self.HELPER,
            "tests/test_both.py": "import sys\nimport unittest\n\n\n@unittest.skipUnless(sys.platform == 'darwin' or sys.platform.startswith('linux'), 'r')\n"
                                  "class T:\n    pass\n",
            "tests/test_linux_only.py": "import sys\nimport unittest\n\n\n@unittest.skipIf(sys.platform == 'darwin', 'r')\nclass T:\n    pass\n",
            "tests/test_system.py": "import platform\nimport unittest\n\n\n@unittest.skipUnless(platform.system() in ('Linux', 'Darwin'), 'r')\nclass T:\n    pass\n",
            "tests/test_helper_linux.py": "from .helper import ON_LINUX\n\n\n@ON_LINUX\nclass T:\n    pass\n",
            "tests/test_undecided.py": "import sys\nimport unittest\nfrom x import supported\n\n\n@unittest.skipUnless(supported(sys.platform), 'r')\nclass T:\n    pass\n",
            "tests/test_else.py": "import sys\nimport unittest\n\n\n" + self.BODY +
                                  "        if sys.platform == 'linux':\n            pass\n        else:\n            self.skipTest('r')\n",
        }
        self.assertEqual([], self.platform_skipped(files))

    def test_the_local_cases_of_a_member_are_the_classes_and_tests_a_linux_run_skips(self):
        text = (
            "import sys\nimport unittest\n\n\n"
            "@unittest.skipUnless(sys.platform == 'darwin', 'r')\nclass MacTest(unittest.TestCase):\n"
            "    @unittest.skipUnless(sys.platform == 'darwin', 'r')\n    def test_a(self):\n        pass\n\n\n"
            "class PortableTest(unittest.TestCase):\n    def test_b(self):\n        pass\n\n"
            "    @unittest.skipUnless(sys.platform == 'darwin', 'r')\n    def test_mac(self):\n        pass\n\n\n"
            "class SetUpTest(unittest.TestCase):\n    def setUp(self):\n        if sys.platform != 'darwin':\n"
            "            self.skipTest('r')\n\n    def test_c(self):\n        pass\n")
        self.assertEqual(["tests/test_m.py::MacTest", "tests/test_m.py::PortableTest.test_mac", "tests/test_m.py::SetUpTest"],
                         self.cases(text))

    def test_a_skip_outside_any_class_makes_the_whole_member_local_and_a_plain_member_has_no_local_case(self):
        text = ("import sys\nimport unittest\n\n\ndef setUpModule():\n    if sys.platform != 'darwin':\n"
                "        raise unittest.SkipTest('r')\n\n\nclass T(unittest.TestCase):\n"
                "    @unittest.skipUnless(sys.platform == 'darwin', 'r')\n    def test_a(self):\n        pass\n")
        self.assertEqual(["tests/test_m.py"], self.cases(text))
        self.assertEqual([], self.cases("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"))

    def test_a_case_a_linux_run_skips_runs_locally_only_where_the_host_does_not_skip_it(self):
        """Linux skips a darwin-only case and a Linux host skips it too: it has nothing to run there, and a run of only skipped cases exits 5."""
        text = ("import sys\nimport unittest\n\n\n"
                "@unittest.skipUnless(sys.platform == 'darwin', 'r')\nclass MacTest(unittest.TestCase):\n"
                "    def test_a(self):\n        pass\n\n\n"
                "class PortableTest(unittest.TestCase):\n"
                "    @unittest.skipUnless(sys.platform == 'darwin', 'r')\n    def test_mac(self):\n        pass\n\n"
                "    def test_b(self):\n        pass\n")
        self.assertEqual(["tests/test_m.py::MacTest", "tests/test_m.py::PortableTest.test_mac"], self.cases(text, DARWIN))
        self.assertEqual([], self.cases(text, LINUX))
        whole = "import sys\nimport unittest\n\n\ndef setUpModule():\n    if sys.platform != 'darwin':\n        raise unittest.SkipTest('r')\n"
        self.assertEqual(["tests/test_m.py"], self.cases(whole, DARWIN))
        self.assertEqual([], self.cases(whole, LINUX))

    def test_a_skip_call_that_decorates_nothing_skips_no_test(self):
        """`skipIf(...)(lambda: None)` builds a decorator and applies it to a discarded function: the test beside it runs on Linux."""
        text = ("import platform\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
                "        if platform.system() == 'Linux':\n            unittest.skipIf(platform.system() == 'Linux', 'r')(lambda: None)\n")
        self.assertEqual([], self.cases(text, DARWIN))
        self.assertEqual([], self.in_tree({"tests/test_m.py": text}, local_suite.platform_skipped))

    def test_a_skip_for_a_case_sensitive_volume_runs_locally_on_a_volume_that_is_not(self):
        """Linux's volume is case sensitive, so the online runners skip these probes; a host whose volume tells `A` from `a` skips them too."""
        text = ("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_alias(self):\n"
                "        if not self.path.exists():\n            self.skipTest('the temporary volume is case-sensitive')\n\n"
                "    def test_checkout(self):\n        if not self.path.exists():\n"
                "            raise unittest.SkipTest(\"the checkout's filesystem is case sensitive\")\n\n"
                "    def test_other(self):\n        if not self.path.exists():\n            self.skipTest('no procfs')\n")
        blind, sensitive = local_suite.Host("darwin", "Darwin", False), local_suite.Host("darwin", "Darwin", True)
        self.assertEqual(["tests/test_m.py::T.test_alias", "tests/test_m.py::T.test_checkout"], self.cases(text, blind))
        self.assertEqual([], self.cases(text, sensitive))
        self.assertEqual([], self.cases(text, LINUX))


if __name__ == "__main__":
    unittest.main()
