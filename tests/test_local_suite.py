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


class OnlineOnlyNeedTest(unittest.TestCase):
    PLANTED = "tests/test_planted_fast.py"

    # Synthetic list, members and timings: the planted cases must not move with the committed times, whose
    # headroom under the 3,000 s total is only a few seconds and shrinks with every passed checks run.
    LOCAL = ["tests/test_local_a.py", "tests/test_local_b.py"]
    TIMINGS = {"tests/test_local_a.py": 1500.0, "tests/test_local_b.py": 1400.0}

    def judged(self, entries, members, timings, local=None):
        return local_suite.needless_online_only(timings, members, entries, self.LOCAL if local is None else local)

    def assert_none_needless(self, entries, members, timings, local=None):
        needless = self.judged(entries, members, timings, local)
        self.assertEqual([], needless, "online-only entries neither over 60 s nor needed for the total: "
                         f"{needless}: speed it up or remove it from the list")

    def test_a_fast_file_added_to_a_copy_of_the_list_is_named_as_neither_over_60_seconds_nor_needed_for_the_total(self):
        members = self.LOCAL + [self.PLANTED, "tests/test_slow.py"]
        timings = {**self.TIMINGS, self.PLANTED: 5.0, "tests/test_slow.py": 61.0}
        self.assertEqual([], self.judged(["tests/test_slow.py"], members, timings), "over 60 s is not needless")
        planted = [self.PLANTED, "tests/test_slow.py"]
        self.assertEqual([(self.PLANTED, 5.0)], self.judged(planted, members, timings))
        with self.assertRaises(AssertionError) as raised:
            self.assert_none_needless(planted, members, timings)
        self.assertIn(self.PLANTED, str(raised.exception))
        self.assertEqual([("tests/test_nothing.py", 0.0)], self.judged(["tests/test_nothing.py"], members, timings))
        crowded = {**timings, "tests/test_local_b.py": 1496.0}
        self.assertEqual([], self.judged(planted, members, crowded), "an entry the total cannot hold is needed")

    def test_no_online_only_entry_is_needless_on_the_committed_list_and_timings(self):
        members = suite_runner.suite_members(justfile_text(), REPO_ROOT)
        entries = local_suite.online_only_entries(justfile_text(), REPO_ROOT)
        self.assert_none_needless(entries, members, suite_runner.load_timings(), local_members())


class PlatformSkipTest(unittest.TestCase):
    DARWIN_CLASS = (
        "import platform\nimport unittest\n\n\n"
        "@unittest.skipUnless(platform.system() == \"Darwin\", \"needs darwin\")\n"
        "class DarwinTest(unittest.TestCase):\n    def test_it(self):\n        pass\n"
    )

    def platform_skipped(self, files, entries):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "tests").mkdir()
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            return local_suite.platform_skipped(root, entries, sorted(files))

    def test_an_online_only_file_with_a_darwin_only_class_is_refused_by_name(self):
        files = {"tests/test_online.py": self.DARWIN_CLASS, "tests/test_local.py": self.DARWIN_CLASS}
        self.assertEqual(["tests/test_online.py"], self.platform_skipped(files, ["tests/test_online.py"]))
        members = suite_runner.suite_members(justfile_text(), REPO_ROOT)
        entries = local_suite.online_only_entries(justfile_text(), REPO_ROOT)
        self.assertEqual([], local_suite.platform_skipped(REPO_ROOT, entries, members),
                         "an online-only file holds a test skipped for its platform, which runs nowhere: move it to a local-suite file")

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
                         self.platform_skipped(files, ["tests/test_*.py"]))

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
                         self.platform_skipped(files, ["tests/test_*.py"]))


if __name__ == "__main__":
    unittest.main()
