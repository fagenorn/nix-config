"""The local suite holds no file whose recorded time is over the 60 s ceiling and adds up to at most 3,000 s (issues 2271, 2574, 2830).

The local suite is what `just test-touched` can run: the `agent-workflow-tests` recipe's members whose source holds a
platform skip (the online checks run every other member), plus its `--pair` targets (the lifecycle guard's table, which the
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
    def test_the_local_suite_is_the_platform_skipped_members_and_the_guards_pair_target(self):
        members = suite_runner.suite_members(justfile_text(), REPO_ROOT)
        skipped = [m for m in members if m.endswith(".py")
                   and (tree := local_suite.parse(REPO_ROOT / m)) is not None
                   and local_suite.holds_platform_skip(REPO_ROOT, tree)]
        self.assertTrue(skipped, "no suite member holds a platform skip")
        self.assertEqual(skipped + [GUARD_TABLE], local_members())

    def assert_none_over_ceiling(self, timings, members):
        over = local_suite.over_ceiling(timings, members, local_suite.CEILING_SECONDS)
        self.assertEqual([], over, "local suite files over 60 s: speed each up")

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
                             f"local suite recorded {total:.0f} s: speed files up")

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
            for name, text in (("test_skip.py", self.SKIPPING), ("test_skip_b.py", self.SKIPPING.replace("linux", "win32")),
                               ("test_plain.py", "import unittest\n"), ("test_data.json", self.SKIPPING)):
                (Path(scratch) / "tests" / name).write_text(text, encoding="utf-8")
            local = local_suite.local_run_members(members, self.JUSTFILE, Path(scratch))
        self.assertEqual(["tests/test_skip.py", "tests/test_skip_b.py", "tests/test_pair.py"], local)

    def test_it_refuses_a_justfile_without_the_recipe(self):
        with self.assertRaises(ValueError):
            local_suite.local_run_members([], "build:\n  true\n", REPO_ROOT)


class PlatformSkipTest(unittest.TestCase):
    DARWIN_CLASS = (
        "import platform\nimport unittest\n\n\n"
        "@unittest.skipUnless(platform.system() == \"Darwin\", \"needs darwin\")\n"
        "class DarwinTest(unittest.TestCase):\n    def test_it(self):\n        pass\n"
    )

    def platform_skipped(self, files):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "tests").mkdir()
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            return local_suite.platform_skipped(root, [n for n in sorted(files) if n.startswith("tests/test_")])

    def test_a_member_with_a_darwin_only_class_is_found_and_a_plain_one_is_not(self):
        files = {"tests/test_darwin.py": self.DARWIN_CLASS, "tests/test_local.py": "import unittest\n"}
        self.assertEqual(["tests/test_darwin.py"], self.platform_skipped(files))

    def test_a_platform_condition_is_found_in_a_call_a_sys_platform_read_and_an_imported_decorator(self):
        helper = ("import sys\nimport unittest\n\n"
                  "ON_LINUX = unittest.skipIf(sys.platform != \"linux\", \"linux only\")\n"
                  "ANY_HOST = unittest.skipUnless(True, \"always\")\n")
        files = {
            "tests/helper.py": helper,
            "tests/test_call.py": "import platform\nimport unittest\n\n\nclass T(unittest.TestCase):\n"
                                  "    def test_it(self):\n        if platform.system() == 'x':\n"
                                  "            unittest.skipIf(platform.system() == 'x', 'r')(lambda: None)\n",
            "tests/test_sys.py": "import sys\nfrom unittest import skipUnless\n\n\n"
                                 "class T:\n    @skipUnless(sys.platform == 'darwin', 'r')\n    def test_it(self):\n        pass\n",
            "tests/test_imported.py": "from .helper import ON_LINUX\n\n\nclass T:\n    @ON_LINUX\n    def test_it(self):\n        pass\n",
            "tests/test_other.py": "from .helper import ANY_HOST\n\n\nclass T:\n    @ANY_HOST\n    def test_it(self):\n        pass\n",
            "tests/test_plain.py": "import unittest\n\n\n@unittest.skipIf(False, 'never')\nclass T:\n    pass\n",
        }
        self.assertEqual(["tests/test_call.py", "tests/test_imported.py", "tests/test_sys.py"],
                         self.platform_skipped(files))

    def test_a_platform_condition_bound_to_a_constant_or_skipped_in_the_body_is_found(self):
        helper = ("import sys\nimport unittest\n\n"
                  "IS_MAC = sys.platform == 'darwin'\n"
                  "ON_LINUX = unittest.skipIf(sys.platform != 'linux', 'linux only')\n")
        body = "class T(unittest.TestCase):\n    def test_it(self):\n"
        files = {
            "tests/helper.py": helper,
            "tests/test_const.py": "import platform\nimport unittest\n\nDARWIN = platform.system() == 'Darwin'\n\n\n"
                                   "@unittest.skipUnless(DARWIN, 'needs darwin')\nclass T:\n    pass\n",
            "tests/test_chain.py": "import sys\nfrom unittest import skipIf\n\nBASE = sys.platform\n"
                                   "OTHER = BASE.startswith('linux')\n\n\n@skipIf(OTHER, 'r')\nclass T:\n    pass\n",
            "tests/test_imported_const.py": "import unittest\nfrom .helper import IS_MAC\n\n\n"
                                            "@unittest.skipUnless(IS_MAC, 'r')\nclass T:\n    pass\n",
            "tests/test_skip_test.py": "import sys\nimport unittest\n\n\n" + body +
                                       "        if sys.platform != 'darwin':\n            self.skipTest('needs darwin')\n",
            "tests/test_raise.py": "import platform\nimport unittest\n\nDARWIN = platform.system() == 'Darwin'\n\n\n" + body +
                                   "        if not DARWIN:\n            raise unittest.SkipTest('needs darwin')\n",
            "tests/test_module.py": "from . import helper\n\n\nclass T:\n    @helper.ON_LINUX\n"
                                    "    def test_it(self):\n        pass\n",
            "tests/test_dotted.py": "import tests.helper\n\n\nclass T:\n    @tests.helper.ON_LINUX\n"
                                    "    def test_it(self):\n        pass\n",
            "tests/test_plain_constant.py": "import unittest\n\nFAST = True\n\n\n@unittest.skipUnless(FAST, 'r')\nclass T:\n    pass\n",
            "tests/test_other_condition.py": "import os\nimport unittest\n\n\n" + body +
                                             "        if os.environ.get('X'):\n            self.skipTest('r')\n",
            "tests/test_platform_branch.py": "import sys\nimport unittest\n\n\n" + body +
                                             "        if sys.platform == 'darwin':\n            return\n",
        }
        self.assertEqual(["tests/test_chain.py", "tests/test_const.py", "tests/test_dotted.py",
                          "tests/test_imported_const.py", "tests/test_module.py", "tests/test_raise.py",
                          "tests/test_skip_test.py"],
                         self.platform_skipped(files))


if __name__ == "__main__":
    unittest.main()
