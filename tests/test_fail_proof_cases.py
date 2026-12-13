"""The fail proof over a fixture repository measures the tests a change adds, edits or reaches (issue 2232).

`fail_proof.main` runs with the resolver stood in, as `tests/test_fail_proof.py` does, over a git repository whose declared
run command is this repository's suite runner called with `--proof-base` and `--results`, as the `test-proof` recipe
does. The fixture writes the justfile recipe that `touched_cases.proof_cases` reads.
"""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, engine_rounds, fail_proof
from agent_tools.hosts import build_slot
from tests.test_engine_rounds import write_family

TIER = "integration"  # builds a git repository and runs the real suite runner over two checkouts

PYTHON = Path(__file__).resolve().parents[1] / "python"
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
           "GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
RECIPE = "agent-workflow-tests *args:\n  python3 -m agent_tools.delivery.suite_runner {{args}} \\\n    'tests/test_*.py'\n"
RUN = ('base="$1"; shift; python3 -m agent_tools.delivery.suite_runner --proof-base "$base" '
       '--results .test-proof/results.json -- "$@"')

FEATURE_BASE = "def old():\n    return 0\n"
FEATURE_WORK = FEATURE_BASE + "\n\ndef feature():\n    return 2\n"

A_BASE = '''import unittest

import feature


class A(unittest.TestCase):
    def test_one(self):
        self.assertEqual(feature.old(), 0)

    def test_two(self):
        self.assertEqual(feature.old(), 0)

    def test_three(self):
        self.assertEqual(feature.old(), 0)

    def test_edited(self):
        self.assertEqual(feature.old(), 0)
'''
A_WORK = A_BASE.replace("""    def test_edited(self):
        self.assertEqual(feature.old(), 0)
""", """    def test_edited(self):
        self.assertEqual(feature.feature(), 2)

    def test_added(self):
        self.assertEqual(feature.feature() + feature.old(), 2)
""")

B_BASE = '''import unittest

import feature


class Prepared(unittest.TestCase):
    def setUp(self):
        self.value = feature.old()

    def test_first(self):
        self.assertIsInstance(self.value, int)

    def test_second(self):
        self.assertIsNotNone(self.value)


class Other(unittest.TestCase):
    def test_third(self):
        self.assertEqual(feature.old(), 0)

    def test_fourth(self):
        self.assertEqual(feature.old(), 0)
'''
B_WORK = B_BASE.replace("self.value = feature.old()", "self.value = feature.feature()")

C_WORK = '''import unittest

from feature import feature


class Fresh(unittest.TestCase):
    def test_one(self):
        self.assertEqual(feature(), 2)

    def test_two(self):
        self.assertEqual(feature() * 2, 4)

    def test_three(self):
        self.assertEqual(feature() - 2, 0)
'''

D_BASE = '''import unittest

import feature
from feature import old


class Existing(unittest.TestCase):
    def test_untouched_one(self):
        self.assertEqual(old(), 0)

    def test_untouched_two(self):
        self.assertEqual(old(), 0)

    def test_untouched_three(self):
        self.assertEqual(old(), 0)
'''
D_WORK = D_BASE.replace("from feature import old\n", '''from feature import old, old as origin

EXPECTED = 2


class Probe:
    def seen(self):
        return feature.feature()
''') + '''
    def feature_value(self):
        return Probe().seen()

    def assert_total(self, value):
        self.assertEqual(value + origin(), EXPECTED)

    def test_added_alias_and_constant(self):
        self.assert_total(feature.feature())

    def test_added_helper_class_and_constant(self):
        self.assertEqual(self.feature_value(), EXPECTED)
'''

H_BASE = '''import unittest

import feature


def current():
    return feature.old()


class Helped(unittest.TestCase):
''' + "".join(f"    def test_{name}(self):\n        self.assertEqual(current() + {number}, {number})\n\n"
               for number, name in enumerate(("one", "two", "three", "four", "five"), 1)).rstrip() + "\n"
H_WORK = H_BASE.replace("return feature.old()", "return int(feature.old())")

P_BASE = '''import unittest

import feature


class Planted(unittest.TestCase):
    def test_kept(self):
        self.assertEqual(feature.old(), 0)

    def test_edited(self):
        self.assertEqual(feature.old(), 0)
'''
P_WORK = P_BASE.replace("""    def test_edited(self):
        self.assertEqual(feature.old(), 0)
""", """    def test_edited(self):
        self.assertEqual(feature.old() * 1, 0)

    def test_added(self):
        self.assertEqual(feature.old() + 0, 0)
""")

CHECKS_BASE = "class Checks:\n    pass\n"
CHECKS_WORK = "class Checks:\n    def test_feature(self):\n        self.assertEqual(1, 1)\n"
LONE = "import unittest\n\nfrom feature import Checks\n\n\nclass Lone(Checks, unittest.TestCase):\n    pass\n"

RECORDER = "class Recorder:\n    def record(self, value):\n        self.seen = value\n"

E_BASE = '''import unittest

import feature
from recorder import Recorder


class Walk(Recorder, unittest.TestCase):
    def setUp(self):
        self.record(feature.old())


class Alpha(Walk):
    def test_one(self):
        self.assertIsInstance(self.seen, int)

    def test_two(self):
        self.assertIsNotNone(self.seen)


class Beta(Walk):
    def test_three(self):
        self.assertIsInstance(self.seen, int)

    def test_four(self):
        self.assertIsNotNone(self.seen)
'''
E_WORK = E_BASE.replace("self.record(feature.old())", "self.record(feature.feature())")


KEPT = '''import unittest

import feature


class Kept(unittest.TestCase):
    def test_one(self):
        self.assertEqual(feature.old(), 0)

    def test_two(self):
        self.assertIsNotNone(feature.old())
'''
KEPT_NAMES = [f"tests/test_kept.py::Kept.test_{name}" for name in ("one", "two", "three")]


def git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_ENV)
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          timeout=60, check=True, env=env).stdout.strip()


def snapshot(root, argv=None):
    run = {"argv": argv or ["sh", "-c", RUN, "proof"], "cwd": str(root), "env": ["PYTHONPATH", "WORKFLOW_POLICY_SURFACE"]}
    declared = {"paths": ["tests/*"], "run": "prove", "results": {"file": ".test-proof/results.json"}}
    return {"project": {"root": str(root), "id": "example/fixture"},
            "bindings": {"commands": {"prove": run}, "workflow": {"tests": declared}}}


REPO_ROOT = Path(__file__).resolve().parents[1]
DOTNET_BASE = "import unittest\n\n\nclass Tool(unittest.TestCase):\n    def test_old(self):\n        self.assertTrue(True)\n"
DOTNET_WORK = DOTNET_BASE.replace("import unittest\n", "import os\nimport unittest\n\nimport feature\n") + (
    "\n    def test_tool_and_change(self):\n"
    "        with open(SEEN, \"a\", encoding=\"utf-8\") as seen:  # shows the tool reached the test in the run without the change too\n"
    "            seen.write(str(os.environ.get(\"AGENT_TOOLS_DOTNET\")) + \"\\n\")\n"
    "        self.assertEqual(os.environ.get(\"AGENT_TOOLS_DOTNET\"), \"fixture-tool\")\n"
    "        self.assertEqual(feature.feature(), 2)\n")
PLAIN_WORK = ("import os\nimport unittest\n\nimport feature\n\n\nclass Plain(unittest.TestCase):\n"
              "    def test_without_the_tool(self):\n"
              "        self.assertNotIn(\"AGENT_TOOLS_DOTNET\", os.environ)\n"
              "        self.assertEqual(feature.feature(), 2)\n")
DOTNET_NAME = "tests/test_thing_on_dotnet.py::Tool.test_tool_and_change"
PLAIN_NAME = "tests/test_plain.py::Plain.test_without_the_tool"


class FailProofCasesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "project"
        self.root.mkdir()
        self.run_dir = Path(tmp.name).resolve() / "run"
        # A fail proof holds one of the host's build slots: a directory of its own, so a direct run of this file
        # never takes one of the real `/tmp/agent-build-slots` (issue 2492).
        patched = mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(Path(tmp.name).resolve() / "build-slots")})
        patched.start()
        self.addCleanup(patched.stop)
        counted = mock.patch.object(build_slot, "pool", return_value=None)  # a count host, whatever this host declares: no start spacing between proofs
        counted.start()
        self.addCleanup(counted.stop)
        os.environ.pop(build_slot.ENV, None)
        git(self.root, "init", "-q", "-b", "main")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def prove(self, expect=0, documents=None, argv=None):
        out = io.StringIO()
        environment = {"PYTHONPATH": os.pathsep.join([str(PYTHON), "src"]), "WORKFLOW_POLICY_SURFACE": "source",
                       "BUILD_SLOT_DIR": str(self.run_dir.parent / "build-slots")}  # never the host's directory (#2447)
        extra = [] if documents is None else ["--documents", json.dumps(documents)]
        with mock.patch.object(fail_proof.resolve_project, "resolve", return_value=snapshot(self.root, argv)), \
                mock.patch.dict(os.environ, environment), contextlib.redirect_stdout(out):
            code = fail_proof.main(["prove", "--repo-root", str(self.root), "--integration-branch", "main",
                                    "--head", self.head, "--run-dir", str(self.run_dir), *extra])
        self.assertEqual(code, expect, out.getvalue())
        return json.loads(out.getvalue())

    def test_only_the_tests_a_change_adds_edits_or_reaches_are_measured_and_the_change_is_proved(self):
        self.write("justfile", RECIPE)
        self.write("src/feature.py", FEATURE_BASE)
        self.write("src/recorder.py", RECORDER)
        for name, base in (("a", A_BASE), ("b", B_BASE), ("d", D_BASE), ("e", E_BASE)):
            self.write(f"tests/test_{name}.py", base)
        self.commit("tip")
        git(self.root, "checkout", "-q", "-b", "issue")
        self.write("src/feature.py", FEATURE_WORK)
        for name, work in (("a", A_WORK), ("b", B_WORK), ("c", C_WORK), ("d", D_WORK), ("e", E_WORK)):
            self.write(f"tests/test_{name}.py", work)
        self.head = self.commit("change")

        result = self.prove()

        measured = sorted(row["name"] for row in result["tests"])
        self.assertEqual(measured, sorted([
            "tests/test_a.py::A.test_added", "tests/test_a.py::A.test_edited",
            "tests/test_b.py::Prepared.test_first", "tests/test_b.py::Prepared.test_second",
            "tests/test_c.py::Fresh.test_one", "tests/test_c.py::Fresh.test_two", "tests/test_c.py::Fresh.test_three",
            "tests/test_d.py::Existing.test_added_alias_and_constant",
            "tests/test_d.py::Existing.test_added_helper_class_and_constant",
            "tests/test_e.py::Alpha", "tests/test_e.py::Beta"]), result)
        self.assertEqual((result["verdict"], result["passing"]), ("proved", []), result)
        self.assertTrue(all(row["fails_without_change"] for row in result["tests"]), result)

    def test_only_a_test_the_change_adds_or_edits_stops_the_proof_and_an_untouched_one_is_a_warning(self):
        self.write("justfile", RECIPE)
        self.write("src/feature.py", FEATURE_BASE)
        self.write("tests/test_h.py", H_BASE)
        self.write("tests/test_p.py", P_BASE)
        self.commit("tip")
        git(self.root, "checkout", "-q", "-b", "issue")
        helped = sorted(f"tests/test_h.py::Helped.test_{name}" for name in ("one", "two", "three", "four", "five"))

        self.write("src/feature.py", FEATURE_WORK)
        self.write("tests/test_h.py", H_WORK)
        self.head = self.commit("helper")
        first = self.prove()

        self.assertEqual((first["verdict"], first["measured"], first["passing"]), ("proved", True, []), first)
        self.assertEqual(sorted(first["warnings"]), helped, first)
        self.assertEqual([row.get("untouched") for row in first["tests"]], [True] * 5, first)

        self.write("tests/test_p.py", P_WORK)
        self.head = self.commit("planted")
        second = self.prove()

        planted = ["tests/test_p.py::Planted.test_added", "tests/test_p.py::Planted.test_edited"]
        self.assertEqual(second["verdict"], "passing", second)
        self.assertEqual(sorted(second["passing"]), planted, second)
        self.assertEqual(sorted(named["finding"] for named in second["named"]), planted, second)
        self.assertEqual(sorted(second["warnings"]), helped, second)
        rows = {row["name"]: row for row in second["tests"]}
        self.assertEqual(sorted(rows), sorted([*helped, *planted]), second)
        self.assertTrue(all("untouched" not in rows[name] for name in planted), second)
        self.assertTrue(all(rows[name]["untouched"] is True for name in helped), second)

    def test_a_changed_test_file_whose_change_selects_no_test_case_is_not_measured_never_an_error(self):
        self.write("justfile", RECIPE)
        self.write("src/feature.py", FEATURE_BASE)
        self.write("tests/test_old.py", A_BASE)
        self.commit("tip")
        git(self.root, "checkout", "-q", "-b", "issue")
        self.write("src/feature.py", FEATURE_WORK)
        self.write("tests/test_old.py", A_BASE + "\n\n# a comment no test reads\n")
        self.head = self.commit("change")

        result = self.prove()

        self.assertEqual((result["verdict"], result["measured"], result["tests"], result["passing"]),
                         ("unmeasured", False, [], []), result)
        self.assertIn("tests/test_old.py", result["reason"])

    def test_a_target_that_runs_no_tests_without_the_change_is_unmeasured_naming_it(self):
        self.write("justfile", RECIPE)
        self.write("src/feature.py", CHECKS_BASE)
        self.write("README.md", "fixture\n")
        self.commit("tip")
        git(self.root, "checkout", "-q", "-b", "issue")
        self.write("src/feature.py", CHECKS_WORK)
        self.write("tests/test_lone.py", LONE)
        self.head = self.commit("change")

        result = self.prove(expect=0)

        self.assertEqual((result["verdict"], result["measured"], result["tests"], result["passing"]),
                         ("unmeasured", False, [], []), result)
        self.assertEqual(result["unmeasured"], ["tests/test_lone.py::Lone"])
        self.assertIn("tests/test_lone.py::Lone", result["reason"])

    def two_entries(self, second):
        """Entry 1 adds two passing cases and documents them; `second(work)` is entry 2. Returns entry 2's proof input."""
        self.write("justfile", RECIPE)
        self.write("src/feature.py", FEATURE_BASE)
        self.commit("tip")
        git(self.root, "checkout", "-q", "-b", "issue")
        self.write("src/feature.py", FEATURE_WORK)
        self.write("tests/test_kept.py", KEPT)
        self.head = self.commit("entry 1")
        first = self.prove()
        self.assertEqual((first["verdict"], sorted(first["passing"])), ("passing", sorted(KEPT_NAMES[:2])), first)
        runs = self.run_dir.parent / "runs"
        documents = [{"test": name, "behaviour": f"B{number}"} for number, name in enumerate(KEPT_NAMES[:2], 1)]
        children = write_family(runs, [[("prove", first), ("prove-answer", {
            "status": "done", "notes": "n", "tests": [], "documents": documents})], []])
        self.write("tests/test_kept.py", second(KEPT))
        self.head = self.commit("entry 2")
        with mock.patch.object(engine_ledger, "runs_root", return_value=runs):
            carried = engine_rounds.run_inputs(children[1], {"inputs": ["documents"]}, {})["documents"]
        return first, carried

    def test_an_entry_names_only_the_test_it_adds_after_an_earlier_entry_documented_two(self):
        first, documents = self.two_entries(lambda text: text + "\n    def test_three(self):\n"
                                            "        self.assertTrue(feature.old() == 0)\n")
        texts = {row["name"]: row["text"] for row in first["tests"]}

        self.assertEqual([(d["test"], d["text"]) for d in documents],
                         [(name, texts[name]) for name in KEPT_NAMES[:2]])
        result = self.prove(documents=documents)

        self.assertEqual(result["verdict"], "passing", result)
        self.assertEqual(result["passing"], [KEPT_NAMES[2]], result)
        self.assertEqual([named["finding"] for named in result["named"]], [KEPT_NAMES[2]], result)

    def test_a_documented_test_edited_in_the_next_entry_is_named_again(self):
        _, documents = self.two_entries(lambda text: text.replace("feature.old(), 0)\n\n    def test_two",
                                                                  "feature.old() + 0, 0)\n\n    def test_two"))
        result = self.prove(documents=documents)

        self.assertEqual(result["passing"], [KEPT_NAMES[0]], result)
        self.assertEqual([named["finding"] for named in result["named"]], [KEPT_NAMES[0]], result)
        rows = {row["name"]: row for row in result["tests"]}
        self.assertEqual(rows[KEPT_NAMES[1]]["documents"], "B2", result)

    def dotnet_change(self):
        """A change whose edited `_on_dotnet` test and ordinary test both need the change, in a repository holding this
        repository's own justfile, whose `test-proof` recipe is the proof's command (issue 2526)."""
        self.write("justfile", (REPO_ROOT / "justfile").read_text(encoding="utf-8"))
        self.write("src/feature.py", FEATURE_BASE)
        self.write("tests/test_thing_on_dotnet.py", DOTNET_BASE)
        self.commit("tip")
        git(self.root, "checkout", "-q", "-b", "issue")
        self.write("src/feature.py", FEATURE_WORK)
        self.write("tests/test_thing_on_dotnet.py", DOTNET_WORK.replace("SEEN", repr(str(self.root.parent / "tool-seen"))))
        self.write("tests/test_plain.py", PLAIN_WORK)
        self.head = self.commit("change")

    def stub_recipe(self, build):
        """The argv of the real `test-proof` recipe with only the command that builds the .NET tool a stub (`build`, a
        shell body that logs its call), set over the recipe's variable, so no Nix build runs."""
        script = self.root.parent / "build-tool.sh"
        script.write_text(f"#!/bin/sh\necho call >> {self.root.parent / 'build-calls'}\n{build}\n", encoding="utf-8")
        script.chmod(0o755)
        return ["just", "--set", "dotnet_build", str(script),
                "--set", "agent_tools_path", f"{PYTHON}{os.pathsep}src", "test-proof"]

    def test_a_changed_on_dotnet_test_is_measured_with_the_tool_in_both_checkouts_and_an_ordinary_one_without_it(self):
        self.dotnet_change()

        result = self.prove(argv=self.stub_recipe("echo fixture-tool"))

        self.assertEqual((result["verdict"], result["passing"]), ("proved", []), result)
        self.assertEqual(sorted(row["name"] for row in result["tests"]), sorted([DOTNET_NAME, PLAIN_NAME]), result)
        self.assertTrue(all(row["fails_without_change"] for row in result["tests"]), result)
        self.assertEqual((self.root.parent / "build-calls").read_text().split(), ["call", "call"])
        self.assertEqual((self.root.parent / "tool-seen").read_text().split(), ["fixture-tool", "fixture-tool"])

    def test_with_the_tool_unavailable_each_on_dotnet_test_is_not_measured_naming_the_tool_and_none_fails(self):
        self.dotnet_change()

        result = self.prove(argv=self.stub_recipe("exit 1"))

        self.assertEqual((result["verdict"], result["measured"], result["passing"]), ("proved", True, []), result)
        self.assertEqual([row["name"] for row in result["tests"]], [PLAIN_NAME], result)
        self.assertEqual(result["unmeasured"], [DOTNET_NAME], result)
        self.assertIn(DOTNET_NAME, result["reason"])
        self.assertIn("AGENT_TOOLS_DOTNET is unavailable", result["reason"])


if __name__ == "__main__":
    unittest.main()
