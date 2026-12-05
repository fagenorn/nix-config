"""The judges of a new test file (issue 2159).

`python/agent_tools/delivery/new_test_judges.json` lists the meta-tests that judge a branch's new test file.
`touched_tests --new-test-judges PATH` selects the listed judges that are suite members when the branch adds a
test file, so a new file with no tier line or no timing row fails `test-touched`.
`VerificationJudgesTest` runs `main` in process on a fixture git branch with stand-in judges, and
`ShippedListTest` pins the list the repository ships.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import new_test_judges
from agent_tools.delivery.suite_runner import suite_members
from agent_tools.delivery.touched_cases import cases
from agent_tools.delivery.touched_tests import SELECTION_ENV, compare, main
from tests.test_suite_tiers import candidates

TIER = "integration"  # VerificationJudgesTest builds a git repository

REPO_ROOT = Path(__file__).resolve().parents[1]
JUDGES = ["tests/test_judge_tier.py", "tests/test_judge_timing.py"]
TIER_JUDGE = (
    "import pathlib, sys\n"
    "bare = [p.name for p in pathlib.Path('tests').glob('test_new_*.py')\n"
    "        if not any(l.startswith('TIER = ') for l in p.read_text().splitlines())]\n"
    "sys.exit(1 if bare else 0)\n"
)
TIMING_JUDGE = (
    "import json, pathlib, sys\n"
    "rows = json.loads(pathlib.Path('suite_timings.json').read_text())\n"
    "missing = [p.name for p in pathlib.Path('tests').glob('test_new_*.py') if p.name not in rows]\n"
    "sys.exit(1 if missing else 0)\n"
)


NIGHTLY_RECIPES = "".join(f"\n{name}:\n  ./tools/{name}.sh\n" for name in (
    "evals", "console-screenshots", "engine-cut-sweep", "agent-installed-skill-tests", "agent-activated-skill-tests"))


class FixtureBranch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != SELECTION_ENV}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.git("init", "-q", "-b", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    'tests/test_*.py'\n" + NIGHTLY_RECIPES)
        self.write("tests/test_judge_tier.py", TIER_JUDGE)
        self.write("tests/test_judge_timing.py", TIMING_JUDGE)
        self.write("tests/test_alpha.py", "TIER = 'fast'\n")
        self.write("suite_timings.json", "{}\n")
        self.write("judges.json", json.dumps(JUDGES))
        self.commit("base")
        self.git("checkout", "-q", "-b", "feature")
        self.list_path = str(self.root / "judges.json")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True,
                       capture_output=True, text=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", message)

    def execute(self, argv, cwd, env=None):
        """Run each member the suite runner is handed as a script from the root; the first failure is the result."""
        self.ran.extend(member for member in argv if member.startswith("tests/"))
        codes = [subprocess.run([sys.executable, member], cwd=cwd).returncode
                 for member in argv if member.startswith("tests/")]
        return next((code for code in codes if code), 0)

    def run_main(self, *args):
        self.ran = []
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(["--root", str(self.root), "--base", "main", *args], execute=self.execute)


def recipe_flag(recipe: str, flag: str) -> str:
    """The word after `flag` in the shipped justfile's recipe, read the way a shell reads the line."""
    lines = (REPO_ROOT / "justfile").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{recipe}:"))
    words = shlex.split(lines[start + 1])
    return words[words.index(flag) + 1]


class VerificationJudgesTest(FixtureBranch):
    def test_a_branch_adding_a_test_file_with_no_tier_line_or_timing_row_fails_test_touched(self):
        shipped = recipe_flag("test-touched", "--new-test-judges")  # the flag the publishing recipe passes
        self.assertEqual(shipped, new_test_judges.NEW_TEST_JUDGES)
        self.write(shipped, json.dumps(JUDGES))
        flag = ("--new-test-judges", str(self.root / shipped))
        tier, row = "import unittest\nTIER = 'fast'\n", json.dumps({"test_new_thing.py": 1.0})
        self.write("tests/test_new_thing.py", "import unittest\n")
        self.commit("add a test file with neither")
        self.assertEqual(self.run_main(), 0)
        self.assertNotIn("tests/test_judge_tier.py", self.ran)
        self.assertNotIn("tests/test_judge_timing.py", self.ran)
        for label, text, rows in (("neither", "import unittest\n", "{}"), ("no row", tier, "{}"),
                                  ("no tier line", "import unittest\n", row)):
            with self.subTest(label):
                self.write("tests/test_new_thing.py", text)
                self.write("suite_timings.json", rows)
                self.commit(label)
                self.assertNotEqual(self.run_main(*flag), 0)
                self.assertIn("tests/test_judge_tier.py", self.ran)
                self.assertIn("tests/test_judge_timing.py", self.ran)
        self.write("tests/test_new_thing.py", tier)
        self.write("suite_timings.json", row)
        self.commit("add the tier line and the row")
        self.assertEqual(self.run_main(*flag), 0)
        self.assertIn("tests/test_judge_tier.py", self.ran)
        self.assertIn("tests/test_judge_timing.py", self.ran)

    def test_a_new_test_file_of_any_kind_the_tier_gate_knows_selects_the_judges(self):
        for name, text in (("tests/test-example.sh", "echo hi\n"), ("tests/example_test.py", "x = 1\n"),
                           ("tools/engine-cut-sweep.sh", "echo sweep\n")):
            with self.subTest(name):
                self.git("checkout", "-q", "-B", "feature", "main")
                self.write(new_test_judges.NEW_TEST_JUDGES, json.dumps(JUDGES))
                self.write(name, text)
                self.commit(f"add {name}")
                self.run_main("--new-test-judges", self.list_path)
                self.assertIn("tests/test_judge_tier.py", self.ran)
                wholes = {e["target"]: e["reason"] for e in cases(self.root, "main") if isinstance(e, dict)}
                self.assertIn(name, wholes["tests/test_judge_tier.py"])

    def test_a_fixture_or_a_plain_file_adds_no_judge(self):
        self.write("tests/fixtures/test_data.py", "x = 1\n")
        self.write("tools/helper.sh", "echo hi\n")
        self.commit("add a fixture and a helper")
        self.assertEqual(self.run_main("--new-test-judges", self.list_path), 0)
        self.assertEqual(self.ran, [])
        self.assertFalse({e["target"] for e in cases(self.root, "main") if isinstance(e, dict)} & set(JUDGES))

    def test_the_selector_agrees_with_the_tier_gate_about_what_a_test_file_is(self):
        justfile = (self.root / "justfile").read_text(encoding="utf-8")
        paths = ["tests/test-example.sh", "tests/example_test.py", "tests/test_x.py", "tests/fixtures/test_y.py",
                 "tools/engine-cut-sweep.sh", "tools/other.sh", "src/mod.py", "tests/test_alpha.py",
                 "home/common/agent-skills/evals/fixture-repo/test_z.py", "tests/example_test.sh"]
        members = suite_members(justfile, paths)
        nightly = new_test_judges.nightly_files(justfile)
        gate = set(candidates(paths, justfile))
        for path in paths:
            with self.subTest(path):
                self.assertEqual(new_test_judges.adds_test_file([path], members, nightly), path in gate)

    def test_a_follow_up_commit_that_drops_the_tier_line_fails_a_retry_measured_from_the_first_head(self):
        self.write("tests/test_new_thing.py", "import unittest\nTIER = 'fast'\n")
        self.write("suite_timings.json", json.dumps({"test_new_thing.py": 1.0}))
        self.commit("add a test file")
        first = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], check=True,
                               capture_output=True, text=True).stdout.strip()
        self.assertEqual(self.run_main("--new-test-judges", self.list_path), 0)
        self.write("tests/test_new_thing.py", "import unittest\n")
        self.commit("drop the tier line")
        with mock.patch.dict(os.environ, {"VERIFIED_TREE_BASE": first}):
            self.assertNotEqual(self.run_main("--new-test-judges", self.list_path), 0)
        self.assertIn("tests/test_judge_tier.py", self.ran)

    def test_the_selection_records_the_list_and_compare_replays_it_and_an_older_record_replays_none(self):
        self.write("tests/test_new_thing.py", "import unittest\n")
        self.commit("add a test file")
        record = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(record)}):
            self.run_main("--new-test-judges", self.list_path)
        rules = json.loads(record.read_text())["rules"]
        self.assertEqual(rules["new_test_judges"], JUDGES)
        replayed = compare(self.root, "main", rules)
        self.assertEqual(replayed["branch"]["selected"], ["tests/test_judge_tier.py",
                                                          "tests/test_judge_timing.py",
                                                          "tests/test_new_thing.py"])
        older = {key: value for key, value in rules.items() if key != "new_test_judges"}
        self.assertEqual(compare(self.root, "main", older)["branch"]["selected"], ["tests/test_new_thing.py"])

    def test_a_branch_that_edits_a_test_file_without_adding_one_selects_no_judge(self):
        self.write("tests/test_alpha.py", "TIER = 'fast'\nVALUE = 2\n")
        self.commit("edit a test file")
        self.assertEqual(self.run_main("--new-test-judges", self.list_path), 0)
        self.assertEqual(self.ran, ["tests/test_alpha.py"])

    def test_a_malformed_list_is_a_usage_error(self):
        for text in ("not json", "{}", "[]", '["tests/a.py", 3]'):
            with self.subTest(text=text):
                self.write(str(self.root / "bad.json"), text)
                with self.assertRaises(SystemExit) as stop:
                    self.run_main("--new-test-judges", str(self.root / "bad.json"))
                self.assertEqual(stop.exception.code, 2)


class OneListTest(FixtureBranch):
    def test_an_entry_added_to_the_list_reaches_the_verification_selection_and_the_builders_changed_since_run(self):
        extra = "tests/test_alpha.py"
        self.write(new_test_judges.NEW_TEST_JUDGES, json.dumps([*JUDGES, extra]))
        self.write("tests/test_new_thing.py", "import unittest\nTIER = 'fast'\n")
        self.write("suite_timings.json", json.dumps({"test_new_thing.py": 1.0}))
        self.commit("add a test file and an extra judge")
        self.assertNotEqual(self.run_main("--new-test-judges", str(self.root / new_test_judges.NEW_TEST_JUDGES)), 2)
        self.assertIn(extra, self.ran)
        wholes = {entry["target"]: entry["reason"] for entry in cases(self.root, "main") if isinstance(entry, dict)}
        for judge in [*JUDGES, extra]:
            self.assertIn(judge, wholes)
            self.assertIn("tests/test_new_thing.py", wholes[judge])


class ShippedListTest(unittest.TestCase):
    def test_the_shipped_list_names_the_tier_gate_and_it_is_a_suite_member(self):
        listed = json.loads((REPO_ROOT / new_test_judges.NEW_TEST_JUDGES).read_text(encoding="utf-8"))
        self.assertLessEqual({"tests/test_suite_tiers.py"}, set(listed))
        self.assertNotIn("tests/test_suite_runner_split.py", listed)
        members = suite_members((REPO_ROOT / "justfile").read_text(encoding="utf-8"), REPO_ROOT)
        self.assertLessEqual(set(listed), set(members))
