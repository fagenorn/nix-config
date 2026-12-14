"""The touched-test selector and the `test-touched` recipe (ADR-delivery-012).

`agent_tools.delivery.touched_tests` selects the agent workflow suite's members a branch
touches, builds the host first when a build input changed, and runs the selection through
the suite runner. `SelectTest` and `BuildTriggerTest` run the pure functions on fixtures,
`SelectionTableTest` pins the selection each kind of diff gets, `TouchedTestsTest` runs `main` against a real temporary git repository with a recording stub for
every command it would start, and `RecipeTest` reads the repository's justfile.
"""

import contextlib
import fnmatch
import importlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import comment_lint
from agent_tools.delivery import touched_tests as touched_tests_module
from agent_tools.delivery.local_suite import load_online_only, local_members
from agent_tools.delivery.never_rise import Snapshot
from agent_tools.delivery.suite_runner import REPORT_ENV, TIMINGS_FILE, load_timings, suite_members
from agent_tools.delivery.touched_tests import (
    BASE_ENV, MEMBERS_ENV, SELECTION_ENV, build_trigger, default_capture, default_execute, main,
    budgeted_selection, budgeted_split, online_only_budget, parse_assignments, compare, select, selection, unmatched_globs)
from agent_tools.delivery.dotnet_format_lint import Refusal, child_env
from agent_tools.delivery.dotnet_solution import SOLUTION_ROOT
from agent_tools.delivery import member_reads
from agent_tools.delivery.member_reads import changed_names, listing_readers
from agent_tools.delivery.recipe_changes import parse_recipes, recipe_change, row_change
from agent_tools.delivery.touched_tests import (
    DotnetSelection, dotnet_relevant, dotnet_selection, exact_changed_paths, tree_files)

TIER = "integration"  # TouchedTestsTest builds a git repository

REPO_ROOT = Path(__file__).resolve().parents[1]
# Real module paths are assembled from this prefix, never spelled out whole: the selector
# selects any member whose text contains a changed path, so a literal real path here would
# make every diff touching that module run this file as well as the engine tier.
DELIVERY = "python/agent_tools/delivery"
RUNNER = [sys.executable, "-m", "agent_tools.delivery.suite_runner"]


def reader(texts):
    def read(path):
        return texts.get(path, "")
    return read


def hermetic_env(environ):
    env = {k: v for k, v in environ.items()
           if not k.startswith("GIT_") and k != SELECTION_ENV}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return env


class SelectTest(unittest.TestCase):
    def test_a_changed_module_selects_its_test_files_and_its_importers(self):
        members = ["tests/test_alpha.py", "tests/test_alpha_cli.py",
                   "tests/test_beta.py", "tests/test_gamma.py"]
        read = reader({"tests/test_beta.py": "from pkg.alpha import run\n",
                       "tests/test_gamma.py": "import pkg.alphabet\n# pkg.alpha\n"})
        self.assertEqual(
            select(["python/pkg/alpha.py"], members, read, source_roots=["python"]),
            ["tests/test_alpha.py", "tests/test_alpha_cli.py", "tests/test_beta.py"])

    def test_each_import_form_selects_the_importer(self):
        for text, selected in [
            ("import pkg.alpha\n", True),
            ("import pkg.alpha as a\n", True),
            ("from pkg import alpha\n", True),
            ("from pkg.alpha import x\n", True),
            ("from pkg import alphabet\n", False),
            ('x = "pkg.alpha"\n', False),
        ]:
            with self.subTest(text=text):
                result = select(["python/pkg/alpha.py"], ["tests/test_user.py"],
                                reader({"tests/test_user.py": text}), source_roots=["python"])
                self.assertEqual(result, ["tests/test_user.py"] if selected else [])

    def test_a_changed_or_added_test_file_selects_itself(self):
        members = ["tests/test_beta.py", "tests/test_gamma.py"]
        self.assertEqual(select(["tests/test_gamma.py"], members, reader({})),
                         ["tests/test_gamma.py"])

    def test_a_path_reference_selects_a_path_loaded_test(self):
        members = ["tests/test_prog_program.py"]
        read = reader({"tests/test_prog_program.py": 'PROGRAM = "home/x/prog.js"\n'})
        self.assertEqual(select(["home/x/prog.js"], members, read),
                         ["tests/test_prog_program.py"])
        members = ["home/t/test_h.py", "tests/test_other.py"]
        text = 'with_name("harness.mjs")\n'
        read = reader({"home/t/test_h.py": text, "tests/test_other.py": text})
        self.assertEqual(select(["home/t/harness.mjs"], members, read), ["home/t/test_h.py"])

    def test_a_guard_change_adds_its_paired_table_even_outside_the_suite(self):
        pairs = {"g/guard.py": ["tests/test_guard_table.py"]}
        members = ["tests/test_other.py"]
        self.assertIn("tests/test_guard_table.py",
                      select(["g/guard.py"], members, reader({}), pairs=pairs))
        self.assertNotIn("tests/test_guard_table.py",
                         select(["g/other.py"], members, reader({}), pairs=pairs))

    def test_a_nightly_or_unregistered_test_is_never_selected(self):
        self.assertEqual(select(["tests/test_slow.py"], ["tests/test_fast.py"], reader({})), [])

    def test_the_selection_keeps_member_order_without_duplicates(self):
        members = ["tests/test_zed.py", "tests/test_alpha.py"]
        read = reader({"tests/test_alpha.py":
                       'import pkg.alpha\nPATH = "tests/test_alpha.py"\n'})
        result = select(["tests/test_alpha.py", "python/pkg/alpha.py", "tests/test_zed.py"],
                        members, read, source_roots=["python"])
        self.assertEqual(result, ["tests/test_zed.py", "tests/test_alpha.py"])


class SelectionTableTest(unittest.TestCase):
    MEMBERS = ["tests/test_engine_alpha.py", "tests/test_engine_beta.py",
               "tests/test_engine_gamma.py", "tests/test_touched_tests.py",
               "tests/test_unrelated.py"]
    TEXTS = {
        "tests/test_engine_beta.py": "from agent_tools.delivery import engine_beta\n",
        "tests/test_engine_gamma.py": "from tests.engine_gamma_world import GammaRun\n",
        "tests/test_touched_tests.py": "from agent_tools.delivery.touched_tests import main\n",
        "tests/test_unrelated.py": "import json\n",
    }
    COVERS = {"python/agent_tools/delivery/engine*.py": ["tests/test_engine_*.py"],
              "python/agent_tools/delivery/procedure_zeta.py": ["tests/test_engine_*.py"]}
    PAIRS = {"home/common/claude-code/lifecycle_guard.py": ["tests/test_claude_permission_guard.py"]}
    ENGINE_TIER = ["tests/test_engine_alpha.py", "tests/test_engine_beta.py",
                   "tests/test_engine_gamma.py"]

    def test_each_diff_selects_its_row(self):
        everything = self.MEMBERS
        rows = {
            "engine module and its test": (
                ["python/agent_tools/delivery/engine_alpha.py", "tests/test_engine_alpha.py"],
                False, [], self.ENGINE_TIER),
            "a file CI cannot test": (["hosts/m.nix"], True, ["hosts/m.nix"], everything),
            "a file CI cannot test beside an engine module": (
                ["hosts/m.nix", "python/agent_tools/delivery/engine_beta.py"],
                True, ["hosts/m.nix"], everything),
            "a file CI cannot test beside the guard": (
                ["hosts/m.nix", "home/common/claude-code/lifecycle_guard.py"],
                True, ["hosts/m.nix"], everything + ["tests/test_claude_permission_guard.py"]),
            "nothing a member covers": (["docs/notes.md"], False, [], []),
            "a module outside the engine": (
                ["python/agent_tools/delivery/touched_tests.py"],
                False, [], ["tests/test_touched_tests.py"]),
            "an engine module outside engine*.py and its test": (
                ["python/agent_tools/delivery/procedure_zeta.py", "tests/test_engine_alpha.py"],
                False, [], self.ENGINE_TIER),
        }
        for name, (changed, full, because, selected) in rows.items():
            with self.subTest(row=name):
                self.assertEqual(
                    selection(changed, self.MEMBERS, reader(self.TEXTS),
                              source_roots=["python"], pairs=self.PAIRS, covers=self.COVERS,
                              build_globs=["*.nix"]),
                    {"changed": changed, "full": full, "full_because": because, "near": [],
                     "selected": selected})


class CoverTableTest(unittest.TestCase):
    TABLE = {"steps": {"land": {"sources": ["procs/land*", "src/landing.py"],
                                "members": ["tests/test_land_*.py"]},
                       "look": {"sources": ["procs/look*", "src/landing.py"],
                                "members": ["tests/test_look_*.py"]}},
             "catch_all": {"sources": ["src/motor*.py"], "members": ["tests/test_motor_*.py"]}}
    MEMBERS = ["tests/test_motor_core.py", "tests/test_motor_misc.py",
               "tests/test_land_attempt.py", "tests/test_look_scene.py",
               "tests/test_unrelated.py"]

    def selected(self, *changed):
        return select(list(changed), self.MEMBERS, reader({}), cover_table=self.TABLE)

    def test_a_step_source_selects_only_its_step_and_an_unnamed_engine_file_selects_every_engine_test(self):
        self.assertEqual(self.selected("procs/land-attempt.json"), ["tests/test_land_attempt.py"])
        self.assertEqual(self.selected("src/motor_brand_new.py"),
                         ["tests/test_motor_core.py", "tests/test_motor_misc.py"])
        self.assertEqual(self.selected("src/other.json"), [])

    def test_a_path_matching_several_steps_selects_the_union_of_their_members(self):
        self.assertEqual(self.selected("src/landing.py"),
                         ["tests/test_land_attempt.py", "tests/test_look_scene.py"])

    def test_a_step_source_is_not_also_caught_by_the_catch_all(self):
        table = {**self.TABLE, "catch_all": {"sources": ["procs/*"], "members": ["tests/test_motor_*.py"]}}
        self.assertEqual(select(["procs/land-x.json"], self.MEMBERS, reader({}), cover_table=table),
                         ["tests/test_land_attempt.py"])
        self.assertEqual(select(["procs/other.json"], self.MEMBERS, reader({}), cover_table=table),
                         ["tests/test_motor_core.py", "tests/test_motor_misc.py"])

    def test_each_path_is_resolved_on_its_own(self):
        self.assertEqual(self.selected("procs/land-x.json", "src/motor_core.py"),
                         ["tests/test_motor_core.py", "tests/test_motor_misc.py",
                          "tests/test_land_attempt.py"])

    def test_the_table_never_selects_a_non_member_and_the_selection_takes_it(self):
        chosen = selection(["procs/land-x.json"], self.MEMBERS, reader({}), cover_table=self.TABLE)
        self.assertEqual(chosen["selected"], ["tests/test_land_attempt.py"])
        self.assertEqual(select(["procs/land-x.json"], ["tests/test_other.py"], reader({}),
                                cover_table=self.TABLE), [])

    def test_no_table_selects_as_before(self):
        self.assertEqual(select(["procs/land-x.json"], self.MEMBERS, reader({})), [])


JUST_BASE = r"""set shell := ["bash", "-c"]
tools := "x"

# build it
build:
  echo build

[macos]
switch:
  echo mac

[linux]
switch:
  echo linux

lint:
  echo lint

agent-workflow-tests *args:
  runner {{args}} \
    tests/test_alpha.py \
    tests/test_beta.py
"""
JUST_CALLS = r"""inner := quote(just_executable()) + ' target'
outer := 'cd x; ' + inner

target:
  echo one

by-dependency: target
  echo two

by-body:
  just \
    target

by-variable:
  {{outer}}

above-caller: by-body
  echo three

unrelated:
  echo four
"""
UNFOLLOWED_SIBLINGS = r"""runner := quote(just_executable())

loud:
  echo one

quiet:
  echo two

caller:
  {{runner}} loud
  echo no call
"""
NIX_BASE = """{ pkgs, revision }:
let
  # shared comment
  python = pkgs.python3;
  commands = {
    "adr-number" = "delivery.adr_number";
    "engine" = "delivery.engine";
  };
  other = 1;
in
package
"""


def edited(text, old, new):
    assert old in text, old
    return text.replace(old, new, 1)


class TableScopeTest(unittest.TestCase):
    """What a diff of the justfile or the command table changes, and the selection it gets."""
    MEMBERS = ["tests/test_alpha.py", "tests/test_beta.py", "tests/test_gamma.py",
               "tests/test_lint_rules.py", "tests/test_zeta.py"]
    TEXTS = {
        "tests/test_alpha.py": 'RECIPE = "just build"\n',
        "tests/test_beta.py": 'PATH = "justfile"\n',
        "tests/test_gamma.py": 'ROWS = "lib/agent-tools.nix"\nuses = "adr-number"\n',
        "tests/test_zeta.py": "import json\n",
    }

    def chosen(self, changed, *tables):
        return selection(changed, self.MEMBERS, reader(self.TEXTS), build_globs=["*.nix"],
                         tables=list(tables))

    def test_a_changed_recipe_body_is_the_one_recipe_matched(self):
        head = edited(JUST_BASE, "echo build", "echo build again")
        change = recipe_change("justfile", JUST_BASE, head)
        self.assertEqual((change.names, change.structural, change.whole),
                         (("build",), False, ()))
        result = self.chosen(["justfile"], change)
        self.assertEqual(result["selected"], ["tests/test_alpha.py"])
        self.assertEqual((result["full"], result["full_because"]), (False, []))
        self.assertEqual(result["matched"], ["justfile: build"])
        self.assertNotIn("whole_because", result)

    def test_a_changed_recipe_selects_the_members_of_its_callers_through_a_dependency_a_body_call_and_a_variable(self):
        change = recipe_change("justfile", JUST_CALLS, edited(JUST_CALLS, "echo one", "echo one again"))
        self.assertEqual(change.names, ("target",))
        members = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py",
                   "tests/test_e.py", "tests/test_f.py"]
        texts = {"tests/test_a.py": "x = 'target'\n", "tests/test_b.py": "x = 'by-dependency'\n",
                 "tests/test_c.py": "x = 'by-body'\n", "tests/test_d.py": "x = 'by-variable'\n",
                 "tests/test_e.py": "x = 'above-caller'\n", "tests/test_f.py": "x = 'unrelated'\n"}
        result = selection(["justfile"], members, reader(texts), tables=[change])
        self.assertEqual(result["selected"], members[:5])
        self.assertEqual(result["matched"], [
            "justfile: target",
            "justfile: by-dependency (calls target)",
            "justfile: by-body (calls target)",
            "justfile: by-variable (calls target)",
            "justfile: above-caller (calls target)"])
        self.assertEqual((result["full"], result.get("whole_because")), (False, None))

    def test_a_recipe_defined_per_platform_is_one_recipe(self):
        head = edited(JUST_BASE, "echo linux", "echo linux two")
        self.assertEqual(recipe_change("justfile", JUST_BASE, head).names, ("switch",))

    def test_an_added_recipe_selects_its_users_and_the_members_that_read_the_table(self):
        head = JUST_BASE.replace("\nlint:", "\nnew-thing:\n  echo new\n\nlint:")
        change = recipe_change("justfile", JUST_BASE, head)
        self.assertEqual((change.names, change.structural), (("new-thing",), True))
        texts = {**self.TEXTS, "tests/test_zeta.py": "ran = 'new-thing'\n"}
        result = selection(["justfile"], self.MEMBERS, reader(texts), tables=[change])
        self.assertEqual(result["selected"], ["tests/test_beta.py", "tests/test_zeta.py"])
        self.assertFalse(result["full"])

    def test_a_removed_recipe_selects_the_members_that_still_name_it(self):
        head = JUST_BASE.replace("# build it\nbuild:\n  echo build\n\n", "")
        change = recipe_change("justfile", JUST_BASE, head)
        self.assertEqual((change.names, change.structural), (("build",), True))

    def test_a_renamed_recipe_and_a_call_after_a_blank_body_line_still_select_their_callers(self):
        members = ["tests/test_caller.py", "tests/test_above.py", "tests/test_other.py"]
        texts = {"tests/test_caller.py": "x = 'caller'\n", "tests/test_above.py": "x = 'above'\n",
                 "tests/test_other.py": "x = 'other'\n"}
        renamed = "old:\n  echo one\n\ncaller:\n  just old\n\nabove: caller\n  echo two\n\nother:\n  echo x\n"
        change = recipe_change("justfile", renamed, renamed.replace("old:", "new:", 1))
        self.assertEqual(sorted(change.names), ["new", "old"])
        result = selection(["justfile"], members, reader(texts), tables=[change])
        self.assertEqual(result["selected"], ["tests/test_caller.py", "tests/test_above.py"])
        self.assertEqual(result["matched"][2:], ["justfile: caller (calls old)",
                                                  "justfile: above (calls old)"])
        self.assertNotIn("whole_because", result)
        gapped = "target:\n  echo one\n\ncaller:\n  echo before\n\n  just target\n\nother:\n  echo x\n"
        change = recipe_change("justfile", gapped, gapped.replace("echo one", "echo two"))
        self.assertEqual((change.names, change.whole), (("target",), ()))
        result = selection(["justfile"], members, reader(texts), tables=[change])
        self.assertEqual(result["selected"], ["tests/test_caller.py"])
        self.assertIn("justfile: caller (calls target)", result["matched"])
        self.assertNotIn("whole_because", result)

    def test_a_changed_shared_part_of_the_justfile_selects_the_whole_tier(self):
        for old, new in [('tools := "x"', 'tools := "y"'), ('set shell := ["bash", "-c"]', "")]:
            with self.subTest(old=old):
                change = recipe_change("justfile", JUST_BASE, edited(JUST_BASE, old, new))
                result = self.chosen(["justfile"], change)
                self.assertEqual(result["selected"], self.MEMBERS)
                self.assertEqual(result["whole_because"],
                                 ["justfile: a shared part changed (a variable, an import or a setting)"])
                self.assertEqual((result["full"], result["full_because"]), (True, []))
                self.assertNotIn("matched", result)

    def test_a_comment_or_blank_line_outside_a_recipe_changes_nothing(self):
        head = "# a new header\n\n" + JUST_BASE
        self.assertEqual(recipe_change("justfile", JUST_BASE, head),
                         recipe_change("justfile", JUST_BASE, JUST_BASE))

    def test_the_suite_list_changes_only_by_addition_select_the_added_members(self):
        head = edited(JUST_BASE, "tests/test_beta.py", "tests/test_beta.py \\\n    tests/test_new.py")
        change = recipe_change("justfile", JUST_BASE, head)
        self.assertEqual((change.whole, change.added_members), ((), ("tests/test_new.py",)))
        members = [*self.MEMBERS, "tests/test_new.py"]
        result = selection(["justfile"], members, reader(self.TEXTS), tables=[change])
        self.assertEqual(result["selected"], ["tests/test_new.py"])
        self.assertEqual(result["matched"],
                         ["justfile: agent-workflow-tests (adds tests/test_new.py)"])

    def test_quoted_glob_and_exception_entries_compare_as_the_members_they_name(self):
        quoted = JUST_BASE.replace("    tests/test_alpha.py \\\n    tests/test_beta.py\n",
                                   "    'tests/test_*.py' \\\n    '!tests/test_beta.py'\n")
        tree = ["tests/test_alpha.py", "tests/test_beta.py", "tests/test_new.py", "other/test_x.py"]
        members = ["tests/test_alpha.py", "tests/test_new.py"]
        for name, entry, added, whole in (
            ("quoted glob", "    'other/test_*.py' \\\n", ("other/test_x.py",), False),
            ("quoted path", "    'docs/extra_test.py' \\\n", ("docs/extra_test.py",), False),
            ("exception", "    '!tests/test_new.py' \\\n", (), True),
        ):
            with self.subTest(change=name):
                head = edited(quoted, "    '!tests/test_beta.py'",
                              f"{entry}    '!tests/test_beta.py'")
                change = recipe_change("justfile", quoted, head, [*tree, "docs/extra_test.py"])
                self.assertEqual((bool(change.whole), change.added_members), (whole, added))
        head = edited(quoted, "    'tests/test_*.py' \\\n",
                      "    'tests/test_*.py' \\\n    'other/test_*.py' \\\n")
        change = recipe_change("justfile", quoted, head, tree)
        result = selection(["justfile"], [*members, "other/test_x.py"], reader({}), tables=[change])
        self.assertEqual(result["selected"], ["other/test_x.py"])

    def test_a_removed_or_reordered_suite_member_or_runner_change_selects_the_whole_tier(self):
        for name, head in {
            "removed": edited(JUST_BASE, " \\\n    tests/test_beta.py", ""),
            "reordered": edited(edited(JUST_BASE, "tests/test_alpha.py", "tests/test_beta.py"),
                                "\n    tests/test_beta.py\n", "\n    tests/test_alpha.py\n"),
            "runner": edited(JUST_BASE, "runner {{args}}", "runner --jobs 1 {{args}}"),
        }.items():
            with self.subTest(change=name):
                change = recipe_change("justfile", JUST_BASE, head)
                self.assertEqual(len(change.whole), 1)
                self.assertIn("suite", change.whole[0])
                self.assertEqual(self.chosen(["justfile"], change)["selected"], self.MEMBERS)

    def test_a_changed_command_row_is_the_one_row_matched_and_triggers_no_build(self):
        head = edited(NIX_BASE, '"delivery.engine"', '"delivery.engine_two"')
        change = row_change("lib/agent-tools.nix", NIX_BASE, head)
        self.assertEqual((change.names, change.structural, change.whole), (("engine",), True, ()))
        texts = {**self.TEXTS, "tests/test_zeta.py": 'run("engine")\n'}
        members = [*self.MEMBERS, "tests/test_engine_x.py"]
        result = selection(["lib/agent-tools.nix"], members, reader(texts), build_globs=["*.nix"],
                           tables=[change])
        self.assertEqual(result["selected"],
                         ["tests/test_gamma.py", "tests/test_zeta.py", "tests/test_engine_x.py"])
        self.assertEqual((result["full"], result["full_because"]), (False, []))
        self.assertEqual(result["matched"], ["lib/agent-tools.nix: engine"])

    def test_a_changed_row_value_selects_every_member_that_reads_the_command_table(self):
        base = edited(NIX_BASE, '    "engine"', '    "zz-probe" = "delivery.probe";\n    "engine"')
        head = edited(base, '"delivery.probe"', '"delivery.probe_two"')
        change = row_change("lib/agent-tools.nix", base, head)
        self.assertEqual((change.names, change.structural, change.whole), (("zz-probe",), True, ()))
        reader_member = "tests/test_" + "engine_commands.py"  # not spelled whole: this file would then name that path
        members = [reader_member, "tests/test_named.py", "tests/test_unrelated.py"]
        real = (REPO_ROOT / reader_member).read_text(encoding="utf-8")
        self.assertIn("lib/agent-tools.nix", real)
        self.assertNotIn("zz-probe", real)
        texts = {reader_member: real, "tests/test_named.py": "run('zz-probe')\n",
                 "tests/test_unrelated.py": "import json\n"}
        result = selection(["lib/agent-tools.nix"], members, reader(texts), build_globs=["*.nix"],
                           tables=[change])
        self.assertEqual(result["selected"], [reader_member, "tests/test_named.py"])
        self.assertEqual((result["full"], result["full_because"]), (False, []))
        self.assertNotIn("whole_because", result)

    def test_an_added_row_selects_the_members_that_read_the_table(self):
        head = edited(NIX_BASE, '    "engine"', '    "closing" = "delivery.closing";\n    "engine"')
        change = row_change("lib/agent-tools.nix", NIX_BASE, head)
        self.assertEqual((change.names, change.structural), (("closing",), True))
        result = self.chosen(["lib/agent-tools.nix"], change)
        self.assertEqual(result["selected"], ["tests/test_gamma.py"])
        self.assertEqual((result["full"], result["full_because"]), (False, []))

    def test_a_changed_shared_part_of_the_nix_file_builds_and_selects_the_whole_tier(self):
        for old, new in [("python3", "python313"), ("other = 1", "other = 2")]:
            with self.subTest(old=old):
                change = row_change("lib/agent-tools.nix", NIX_BASE, edited(NIX_BASE, old, new))
                result = self.chosen(["lib/agent-tools.nix"], change)
                self.assertEqual(result["selected"], self.MEMBERS)
                self.assertEqual(result["full_because"], ["lib/agent-tools.nix"])
                self.assertEqual(result["whole_because"],
                                 ["lib/agent-tools.nix: a part outside the commands table changed"])

    def test_a_row_edit_beside_a_shared_edit_still_selects_the_whole_tier(self):
        head = edited(edited(NIX_BASE, "python3", "python313"), '"delivery.engine"', '"delivery.x"')
        change = row_change("lib/agent-tools.nix", NIX_BASE, head)
        self.assertEqual(self.chosen(["lib/agent-tools.nix"], change)["selected"], self.MEMBERS)

    def test_a_nix_comment_only_change_keeps_the_ordinary_rules(self):
        head = edited(NIX_BASE, "# shared comment", "# another comment")
        change = row_change("lib/agent-tools.nix", NIX_BASE, head)
        result = self.chosen(["lib/agent-tools.nix"], change)
        self.assertEqual((result["full"], result["full_because"]),
                         (True, ["lib/agent-tools.nix"]))
        self.assertNotIn("whole_because", result)

    def test_a_nix_file_with_no_commands_table_selects_the_whole_tier(self):
        change = row_change("lib/agent-tools.nix", NIX_BASE, "{ }\n")
        self.assertEqual(change.whole,
                         ("lib/agent-tools.nix: no commands table to compare",))

    def test_a_table_file_added_or_deleted_selects_the_whole_tier(self):
        self.assertEqual(recipe_change("justfile", None, JUST_BASE).whole,
                         ("justfile: the file was added or deleted",))
        self.assertEqual(row_change("lib/agent-tools.nix", NIX_BASE, None).whole,
                         ("lib/agent-tools.nix: the file was added or deleted",))

    def test_a_table_beside_another_changed_path_keeps_that_paths_selection(self):
        head = edited(JUST_BASE, "echo build", "echo build again")
        change = recipe_change("justfile", JUST_BASE, head)
        result = self.chosen(["justfile", "tests/test_zeta.py"], change)
        self.assertEqual(result["selected"], ["tests/test_alpha.py", "tests/test_zeta.py"])

    OWN_LINE = "target:\n  echo one\n\ncaller:\n  cd dir && just\n  target\n"
    HEADER_DEFAULT = "target:\n  echo one\n\ncaller what=\"target\":\n  just {{what}}\n"
    SHELL_VARIABLE = ("target:\n  echo one\n\nlint:\n  echo lint\n\ncaller:\n  #!/usr/bin/env bash\n"
                      "  r=target\n  echo $(just lint) $(just $r)\n")

    UNFOLLOWED = {
        "a call through a recipe alias": (
            "alias t := target\n\ntarget:\n  echo one\n\ncaller:\n  just t\n", ("alias", "t", "target")),
        "a variable whose value is only just_executable()": (
            "runner := quote(just_executable())\n\ntarget:\n  echo one\n\n"
            "caller:\n  {{runner}} target\n", ("caller", "calls through runner, a variable whose value only runs just")),
        "a recipe name on a different line from the just that runs it": (
            OWN_LINE, ("caller", "another line")),
        "a parameter default that names a variable that runs just": (
            "runner := quote(just_executable()) + ' target'\n\ntarget:\n  echo one\n\n"
            "caller arg=runner:\n  {{arg}}\n",
            ("caller", "has a parameter default that names runner, a variable that runs just")),
        "a variable that adds a runner variable to a recipe name held in another variable": (
            "runner := quote(just_executable())\nwhich := 'target'\ncall := runner + ' ' + which\n\n"
            "target:\n  echo one\n\ncaller:\n  {{call}}\n", ("caller", "calls through call, a variable that runs just whose recipe name cannot be resolved")),
        "a variable that adds a runner variable to a value read at run time": (
            "runner := quote(just_executable())\ncall := runner + ' ' + env_var('RECIPE')\n\n"
            "target:\n  echo one\n\ncaller:\n  {{call}}\n", ("caller", "calls through call, a variable that runs just whose recipe name cannot be resolved")),
        "a parameter default naming a variable that adds a runner variable to an unresolved value": (
            "runner := quote(just_executable())\ncall := runner + ' ' + env_var('RECIPE')\n\n"
            "target:\n  echo one\n\ncaller arg=call:\n  {{arg}}\n", ("caller", "has a parameter default that names call, a variable that runs just")),
        "a later just on a line whose first just names a recipe": (
            "target:\n  echo one\n\nlint:\n  echo lint\n\ncaller:\n  #!/usr/bin/env bash\n"
            "  r=target\n  just lint && just \"$r\"\n", ("caller", "another line")),
        "a later just after a single & on a line whose first just names a recipe": (
            "target:\n  echo one\n\nlint:\n  echo lint\n\ncaller:\n  #!/usr/bin/env bash\n"
            "  r=target\n  just lint & just \"$r\"\n", ("caller", "another line")),
        "a later just in a command substitution beside one that names a recipe": (
            SHELL_VARIABLE, ("caller", "another line")),
        "a parameter default that names the recipe a just runs": (
            HEADER_DEFAULT, ("caller", "parameter default")),
    }

    def test_a_change_reaching_a_call_the_selector_cannot_follow_selects_the_whole_tier_and_says_why(self):
        members = ["tests/test_a.py", "tests/test_other.py"]
        texts = {"tests/test_a.py": "x = 'target'\n", "tests/test_other.py": "import json\n"}
        for name, (justfile, reasons) in self.UNFOLLOWED.items():
            with self.subTest(pattern=name):
                change = recipe_change("justfile", justfile, edited(justfile, "echo one", "echo two"))
                self.assertEqual(change.names, ("target",))
                self.assertEqual(len(change.whole), 1)
                self.assertTrue(change.whole[0].startswith("justfile: "), change.whole)
                for reason in reasons:
                    self.assertIn(reason, change.whole[0])
                result = selection(["justfile"], members, reader(texts), tables=[change])
                self.assertEqual(result["selected"], members)
                self.assertEqual(result["whole_because"], list(change.whole))

    REASONS = {
        "a recipe named on a line of its own": (
            OWN_LINE, "a recipe named on another line is not followed"),
        "a recipe named in a header parameter default": (
            HEADER_DEFAULT, "a recipe named in a parameter default is not followed"),
        "a recipe named in a header parameter default and a command substitution": (
            "target:\n  echo one\n\nlint:\n  echo lint\n\ncaller what=\"target\":\n"
            "  echo $(just lint) $(just {{what}})\n",
            "a recipe named in a parameter default is not followed"),
        "a recipe held by a shell variable on another line and run by $(just $r)": (
            SHELL_VARIABLE, "a recipe named on another line is not followed"),
        "a recipe named in a header parameter default between escaped double quotes": (
            "target:\n  echo one\n\ncaller what=\"\\\"target\\\"\":\n  just {{what}}\n",
            "a recipe named in a parameter default is not followed"),
        "a recipe named after a concatenation sign in a parenthesized header parameter default": (
            "target:\n  echo one\n\ncaller what=('' +target):\n  just {{what}}\n",
            "a recipe named in a parameter default is not followed"),
        "a reached recipe named in a default, beside an unchanged one named on another line": (
            "target:\n  echo one\n\nother:\n  echo two\n\ncaller what=\"target\":\n  just {{what}}\n  other\n",
            "a recipe named in a parameter default is not followed"),
        "a recipe named in a header parameter default beside a colon inside an earlier quoted default": (
            "target:\n  echo one\n\ncaller url=\"https://example\" what=\"target\":\n  just {{what}}\n",
            "a recipe named in a parameter default is not followed"),
        "a required parameter named like the reached recipe, and the recipe held by a variable on another line": (
            "target:\n  echo one\n\nlint:\n  echo lint\n\ncaller target other=\"x\":\n"
            "  #!/usr/bin/env bash\n  r=target\n  just lint && just \"$r\"\n",
            "a recipe named on another line is not followed"),
    }

    def test_the_reason_for_a_just_with_no_recipe_after_it_says_where_the_recipe_it_misses_is_named(self):
        for name, (justfile, said) in self.REASONS.items():
            with self.subTest(pattern=name):
                change = recipe_change("justfile", justfile, edited(justfile, "echo one", "echo two"))
                self.assertEqual(change.names, ("target",))
                self.assertEqual(len(change.whole), 1)
                self.assertIn(f"caller runs just where no recipe name follows it, and {said}", change.whole[0])

    def test_the_reason_names_both_places_when_the_recipes_a_change_reaches_are_named_in_both(self):
        justfile = ("target:\n  echo one\n\nother:\n  echo one\n\n"
                    "caller what=\"target\":\n  just {{what}}\n  other\n")
        head = justfile.replace("echo one", "echo two")
        change = recipe_change("justfile", justfile, head)
        self.assertEqual(sorted(change.names), ["other", "target"])
        self.assertEqual(len(change.whole), 1)
        self.assertIn("caller runs just where no recipe name follows it, and a recipe named "
                      "in a parameter default (target) and on another line (other) is not followed", change.whole[0])

    def test_the_reason_ends_with_the_recipe_a_change_reaches_not_the_caller_and_names_one_reached_through_a_call(self):
        direct = "target:\n  echo one\n\ncaller what=\"target\":\n  just {{what}}\n"
        through = "target:\n  echo one\n\nmiddle: target\n  echo two\n\ncaller what=\"middle\":\n  just {{what}}\n"
        start = "caller runs just where no recipe name follows it, and a recipe named in a parameter default is not followed"
        for justfile, reached in ((direct, "target"), (through, "middle")):
            with self.subTest(reached=reached):
                change = recipe_change("justfile", justfile, edited(justfile, "echo one", "echo changed"))
                self.assertEqual(change.whole, (f"justfile: {start}, and {reached} changed or is reached by a change",))

    def test_a_runner_variable_that_reads_a_recipe_name_at_run_time_selects_the_whole_tier_and_one_that_only_copies_a_runner_stays_narrow(self):
        resolved = {
            "a runner variable that names a recipe held in the environment": (
                "call := quote(just_executable()) + ' ' + env_var('RECIPE')\n\n"
                "target:\n  echo one\n\ncaller:\n  {{call}}\n"),
        }
        narrow = {
            "a copy of a runner variable": (
                "runner := quote(just_executable())\nj := runner\n\n"
                "target:\n  echo one\n\nother:\n  echo two\n\ncaller:\n  {{j}} target\n"),
            "a runner variable with flags added": (
                "runner := quote(just_executable())\nj := runner + ' --justfile ' + quote(justfile())\n\n"
                "target:\n  echo one\n\nother:\n  echo two\n\ncaller:\n  {{j}} target\n"),
        }
        for name, justfile in resolved.items():
            with self.subTest(pattern=name):
                change = recipe_change("justfile", justfile, edited(justfile, "echo one", "echo two"))
                self.assertEqual(len(change.whole), 1)
                for word in ("caller", "calls through call, a variable that runs just whose recipe name cannot be resolved"):
                    self.assertIn(word, change.whole[0])
        for name, justfile in narrow.items():
            with self.subTest(pattern=name):
                change = recipe_change("justfile", justfile, edited(justfile, "echo two", "echo three"))
                self.assertEqual((change.names, change.whole, change.callers), (("other",), (), ()))

    def test_a_variable_that_names_a_runner_variable_and_a_recipe_is_followed_to_that_recipe(self):
        justfile = ("runner := quote(just_executable())\ncall := runner + ' target'\n\n"
                    "target:\n  echo one\n\ncaller:\n  {{call}}\n")
        change = recipe_change("justfile", justfile, edited(justfile, "echo one", "echo two"))
        self.assertEqual((change.names, change.whole, change.callers), (("target",), (), (("caller", "target"),)))
        members = ["tests/test_caller.py", "tests/test_other.py"]
        texts = {"tests/test_caller.py": "x = 'caller'\n", "tests/test_other.py": "import json\n"}
        result = selection(["justfile"], members, reader(texts), tables=[change])
        self.assertEqual((result["selected"], result["full"]), (["tests/test_caller.py"], False))

    def test_a_changed_alias_selects_the_whole_tier_and_says_it_is_an_alias(self):
        justfile = "alias t := target\n\ntarget:\n  echo one\n\nother:\n  echo two\n"
        for old, new in (("alias t := target", "alias t := other"), ("alias t := target", "")):
            with self.subTest(new=new):
                change = recipe_change("justfile", justfile, edited(justfile, old, new))
                self.assertEqual(len(change.whole), 1)
                self.assertIn("alias", change.whole[0])
        added = recipe_change("justfile", justfile, justfile + "alias o := other\n")
        self.assertEqual(len(added.whole), 1)
        self.assertIn("alias", added.whole[0])

    def test_a_change_to_a_recipe_no_unfollowable_call_reaches_keeps_its_narrow_selection(self):
        justfile = UNFOLLOWED_SIBLINGS
        change = recipe_change("justfile", justfile, edited(justfile, "echo two", "echo three"))
        self.assertEqual((change.names, change.whole, change.callers), (("quiet",), (), ()))
        self.assertTrue(change.narrow)

    def test_no_recipe_of_the_real_justfile_but_the_suite_runner_selects_the_whole_tier_by_a_body_edit(self):
        justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        recipes, _ = parse_recipes(justfile)
        for name in recipes:
            if name == "agent-workflow-tests":
                continue
            with self.subTest(recipe=name):
                lines = justfile.split("\n")
                at = next(i for i, line in enumerate(lines)
                          if re.match(rf"@?{re.escape(name)}(?![\w-])", line))
                head = "\n".join([*lines[:at + 1], "  @true", *lines[at + 1:]])
                self.assertEqual(recipe_change("justfile", justfile, head, tree_files(REPO_ROOT)).whole, ())

    DOTNET_PATH_JUSTFILE = r"""dotnet_lookup := quote(just_executable()) + ' --justfile ' + quote(justfile()) + ' agent-tools-dotnet-path'
dotnet_env := 'AGENT_TOOLS_DOTNET="$(' + dotnet_lookup + ')"'

test-files +files:
  {{quote(just_executable())}} --justfile {{quote(justfile())}} _test-files {{files}}

_test-files +files:
  {{dotnet_env}}; run {{files}}

agent-workflow-tests *args:
  {{dotnet_env}}; run {{args}}

agent-workflow-tests-on-dotnet *args:
  {{dotnet_env}}; run {{args}}

agent-tools-dotnet-path:
  @echo path

lint:
  echo lint
"""
    DOTNET_PATH_TEXTS = {
        "tests/test_names_the_changed_recipe.py": "x = 'agent-tools-dotnet-path'\n",
        "tests/test_names_test_files.py": "x = 'test-files'\n",
        "tests/test_names_the_private_body.py": "x = '_test-files'\n",
        "tests/test_names_the_suite_recipe.py": "x = 'agent-workflow-tests'\n",
        "tests/test_names_the_dotnet_recipe.py": "x = 'agent-workflow-tests-on-dotnet'\n",
        "tests/test_test_files_recipe.py": "import json\n",
        "tests/test_names_lint.py": "x = 'lint'\n",
        "tests/test_names_a_longer_word.py": "x = 'agent-tools-dotnet-path-x'\n",
        "tests/test_names_nothing.py": "import json\n",
    }

    def test_a_change_to_a_recipe_agent_workflow_tests_reaches_keeps_exactly_the_members_naming_a_recipe_that_reaches_it(self):
        # agent-tools-dotnet-path is reached by test-files (through its private body _test-files), agent-workflow-tests
        # and agent-workflow-tests-on-dotnet (through dotnet_env), as in the repository's justfile. Every suite member
        # runs under agent-workflow-tests with the variable that recipe prints, and no member's text says whether it
        # reads it, so the selection cannot be narrowed without picking too few: it keeps the members naming one of
        # those recipes, here the five whose text names one and the one named for test-files.
        justfile = self.DOTNET_PATH_JUSTFILE
        head = edited(justfile, "  @echo path\n", "  @true\n")
        change = recipe_change("justfile", justfile, head)
        self.assertEqual((change.names, change.whole), (("agent-tools-dotnet-path",), ()))
        members = list(self.DOTNET_PATH_TEXTS)
        result = selection(["justfile"], members, reader(self.DOTNET_PATH_TEXTS), tables=[change])
        self.assertEqual(result["selected"], [
            "tests/test_names_the_changed_recipe.py", "tests/test_names_test_files.py",
            "tests/test_names_the_private_body.py", "tests/test_names_the_suite_recipe.py",
            "tests/test_names_the_dotnet_recipe.py", "tests/test_test_files_recipe.py"])
        self.assertEqual(sorted(change.callers), [
            ("_test-files", "agent-tools-dotnet-path"), ("agent-workflow-tests", "agent-tools-dotnet-path"),
            ("agent-workflow-tests-on-dotnet", "agent-tools-dotnet-path"),
            ("test-files", "agent-tools-dotnet-path")])
        self.assertIn("justfile: test-files (calls agent-tools-dotnet-path)", result["matched"])
        self.assertNotIn("whole_because", result)

    def test_the_real_files_parse_to_their_known_recipes_and_rows(self):
        justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        bumped = justfile.replace("\nlint:\n", "\nlint:\n  @true\n", 1)
        self.assertEqual(recipe_change("justfile", justfile, bumped).names, ("lint",))
        nix = (REPO_ROOT / "lib/agent-tools.nix").read_text(encoding="utf-8")
        bumped = nix.replace('"closing" = "delivery.closing";', '"closing" = "delivery.closing_x";')
        self.assertEqual(row_change("lib/agent-tools.nix", nix, bumped).names, ("closing",))


class BuildTriggerTest(unittest.TestCase):
    def test_a_build_glob_matches_nested_paths(self):
        self.assertEqual(build_trigger(["hosts/darwin/m/default.nix"], ["*.nix"]),
                         "hosts/darwin/m/default.nix")
        self.assertEqual(build_trigger(["data/zshrc/common/50-x"], ["data/*"]),
                         "data/zshrc/common/50-x")
        self.assertIsNone(build_trigger(["docs/a.md"], ["*.nix", "data/*"]))


class FixtureRepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = hermetic_env(os.environ)
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.git("init", "-q", "-b", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_alpha.py \\\n    tests/test_beta.py\n")
        self.write("tests/test_alpha.py", "from pkg import alpha\n")
        self.write("tests/test_beta.py", "import json\n")
        self.write("python/pkg/alpha.py", "VALUE = 1\n")
        self.write("hosts/m.nix", "{ }\n")
        self.commit("first")
        self.write("python/pkg/alpha.py", "VALUE = 2\n")
        self.write("hosts/m.nix", "{ a = 1; }\n")
        self.commit("second")
        self.calls = []
        self.environments = []

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True,
                       capture_output=True, text=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", message)

    def stub(self, codes=None):
        codes = codes or {}

        def execute(argv, cwd, env=None):
            self.calls.append((argv, cwd))
            self.environments.append(env)
            return codes.get(argv[0], codes.get("runner", 0))
        return execute

    def capturing(self, output="", code=0):
        def capture(argv, cwd):
            self.calls.append((argv, cwd))
            self.environments.append(None)
            return code, output
        return capture

    def run_main(self, *args, execute=None, capture=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--root", str(self.root), *args], execute=execute or self.stub(),
                        capture=capture or self.capturing())
        return code, out.getvalue(), err.getvalue()


class OnlineOnlyBudgetTest(unittest.TestCase):
    def test_selected_online_only_files_fill_the_budget_fastest_first_after_the_edited_ones(self):
        edited = "tests/test_edited.py"
        members = [edited, "tests/test_b30.py", "tests/test_a30.py", "tests/test_c40.py",
                   "tests/test_plain.py", "tests/test_unlisted.py"]
        timings = {edited: 550.0, "tests/test_b30.py": 30.0, "tests/test_a30.py": 30.0,
                   "tests/test_c40.py": 40.0, "tests/test_plain.py": 0.0}
        selected = [*members, "tests/test_pair_target.py"]
        run, left_out = online_only_budget(
            selected, members, ["tests/test_[abce]*.py"], [edited], timings, budget=600)
        self.assertEqual(run, [edited, "tests/test_a30.py", "tests/test_plain.py",
                               "tests/test_unlisted.py", "tests/test_pair_target.py"])
        self.assertEqual(left_out, [("tests/test_b30.py", 30.0), ("tests/test_c40.py", 40.0)])


    def test_near_readers_come_after_edited_members_within_the_budget_and_not_in_a_full_selection(self):
        edited, near, far, other = ("tests/test_edited.py", "tests/test_near.py", "tests/test_far.py",
                                    "tests/test_other.py")
        members = [edited, near, far, other]
        timings = {edited: 300.0, near: 200.0, far: 250.0, other: 10.0}
        online = ["tests/test_*.py"]
        chosen = {"selected": members, "full": False, "near": [near, far]}
        run, left_out = budgeted_split(chosen, members, online, {edited}, timings)
        self.assertEqual(run, [edited, near, other])
        self.assertEqual(left_out, [(far, 250.0)])
        full = selection(["hosts/m.nix"], members, reader({}), build_globs=["*.nix"])
        self.assertEqual(full["near"], [])
        run, _ = budgeted_split(full, members, online, {edited}, timings)
        self.assertEqual(run, [edited])


class ListingReadersCostTest(unittest.TestCase):
    def test_a_helper_and_a_member_text_are_parsed_once_however_many_members_and_paths_ask(self):
        helper = "PROCEDURES = 'python/pkg/procedures'  # parsed-once marker\n"
        member = "from tests.helper_listing import PROCEDURES\nPROCEDURES.glob('*.json')  # parsed-once marker\n"
        texts = {"tests/helper_listing.py": helper}
        members = [f"tests/test_listing_{n}.py" for n in range(5)]
        texts.update({m: member for m in members})
        changed = [*(f"python/pkg/procedures/p{n}.txt" for n in range(3)), "python/pkg/procedures/p.json"]
        parsed = []
        real = member_reads.ast.parse

        def counting(text, *rest, **named):
            parsed.append(text)
            return real(text, *rest, **named)

        with mock.patch.object(member_reads.ast, "parse", counting):
            self.assertEqual(listing_readers(changed, members, reader(texts)), members)
        self.assertEqual((parsed.count(helper), parsed.count(member)), (1, 1))
        walked = []
        real_walk = member_reads.ast.walk
        with mock.patch.object(member_reads.ast, "walk", lambda node: walked.append(node) or real_walk(node)):
            self.assertEqual(listing_readers([*changed, "python/pkg/procedures/q.json"], members, reader(texts)), members)
        self.assertEqual(walked, [])  # a later selection over the same texts walks no tree again


class ListingReadersExactPathTest(unittest.TestCase):
    def test_a_non_ascii_changed_file_is_listed_by_its_exact_name_though_git_quotes_it(self):
        member = "tests/test_listing.py"
        texts = {member: "PROCEDURES = 'python/pkg/procedures'\nPROCEDURES.glob('*.json')\n"}
        quoted, exact = '"python/pkg/procedures/caf\\303\\251.json"', "python/pkg/procedures/caf\u00e9.json"
        chosen = selection([quoted], [member], reader(texts), exact=[exact])
        self.assertEqual((chosen["selected"], chosen["near"]), ([member], [member]))
        self.assertEqual(select([quoted], [member], reader(texts), exact=[exact]), [member])


class RepositoryReadersTest(unittest.TestCase):
    DELIVERED = f"{DELIVERY}/procedures/deliver.json"
    # spelled in two parts: a text that names a member whole is selected by a change to that member
    LISTING_READERS = ("tests/test_procedure_" + "answer_readers.py", "tests/test_engine_" + "answer_stops_on_dotnet.py")

    def test_a_change_to_the_shipped_deliver_procedure_runs_the_procedure_listing_tests(self):
        recipe = RecipeTest("test_the_recipe_runs_the_dotnet_tests_a_change_touches")
        recipe.setUp()
        chosen, members = recipe.chosen_by_the_recipe([self.DELIVERED])
        online, timings = recipe.recipe_online_only(), load_timings(TIMINGS_FILE)
        for member in self.LISTING_READERS:
            self.assertIn(member, chosen["near"])
        run, _ = budgeted_split(chosen, members, online, set(), timings)
        for member in self.LISTING_READERS:
            self.assertIn(member, run)
        kept = [m for m in run if m in members and any(fnmatch.fnmatchcase(m, g) for g in online)]
        self.assertLessEqual(sum(timings.get(m, 0.0) for m in kept), 600)
        before, left_out = budgeted_split({**chosen, "near": []}, members, online, set(), timings)
        self.assertNotIn(self.LISTING_READERS[1], before)
        self.assertIn(self.LISTING_READERS[1], [name for name, _ in left_out])

    def test_a_change_to_the_deliver_arguments_runs_the_deliver_contract_test(self):
        engine_path, reader = f"{DELIVERY}/engine.py", "tests/test_engine_" + "deliver_on_dotnet.py"
        head = (REPO_ROOT / engine_path).read_text(encoding="utf-8")
        argument = '    deliver_parser.add_argument("--answer", type=Path)\n'
        self.assertEqual(head.count(argument), 1)
        names = changed_names(head.replace(argument, ""), head)
        self.assertEqual(names, {"build_parser"})
        recipe = RecipeTest("test_the_recipe_runs_the_dotnet_tests_a_change_touches")
        recipe.setUp()
        chosen, members = recipe.chosen_by_the_recipe([engine_path], {engine_path: names})
        online, timings = recipe.recipe_online_only(), load_timings(TIMINGS_FILE)
        self.assertIn(reader, chosen["near"])
        run, _ = budgeted_split(chosen, members, online, set(), timings)
        self.assertIn(reader, run)
        kept = [m for m in run if m in members and any(fnmatch.fnmatchcase(m, g) for g in online)]
        self.assertLessEqual(sum(timings.get(m, 0.0) for m in kept), 600)
        without, _ = recipe.chosen_by_the_recipe([engine_path])
        before, left_out = budgeted_split(without, members, online, set(), timings)
        self.assertNotIn(reader, before)
        self.assertIn(reader, [name for name, _ in left_out])


class OnlineOnlyTest(FixtureRepoCase):
    def test_an_online_only_member_a_full_run_selects_is_left_out_unless_edited_but_not_of_the_suite(self):
        members = ["tests/test_alpha.py", "tests/test_beta.py"]
        read = reader({})
        for changed, build, expected in ((["tests/test_beta.py"], [], ["tests/test_beta.py"]),
                                         (["hosts/m.nix"], ["*.nix"], ["tests/test_alpha.py"]),
                                         (["hosts/m.nix", "tests/test_beta.py"], ["*.nix"],
                                          ["tests/test_alpha.py", "tests/test_beta.py"])):
            with self.subTest(changed=changed):
                chosen = selection(changed, members, read, build_globs=build)
                self.assertEqual(budgeted_selection(chosen, members, ["tests/test_b*.py"], set(changed) & set(members), {}),
                                 expected)
                self.assertEqual(chosen["selected"], members if build else ["tests/test_beta.py"])

    def test_an_online_only_glob_leaves_a_pair_target_outside_the_suite_selected(self):
        members = ["tests/test_alpha.py"]
        chosen = selection(["guard.py"], members, reader({}), pairs={"guard.py": ["tests/test_guard.py"]})
        self.assertEqual(budgeted_selection(chosen, members, ["tests/test_*.py"], set(), {}),
                         ["tests/test_guard.py"])
        full = selection(["hosts/m.nix"], members, reader({}), build_globs=["*.nix"],
                         pairs={"hosts/m.nix": ["tests/test_guard.py"]})
        self.assertEqual(budgeted_selection(full, members, ["tests/test_*.py"], set(), {}),
                         ["tests/test_guard.py"])

    def test_main_runs_an_online_only_member_that_imports_a_changed_module_and_no_unselected_one(self):
        listed = ["--online-only", "tests/test_alpha.py", "--online-only", "tests/test_beta.py"]
        code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python", *listed)
        self.assertEqual((code, [argv for argv, _ in self.calls]), (0, [[*RUNNER, "tests/test_alpha.py"]]))
        self.calls.clear()
        code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python", "--build-command", "just build",
                                   "--build-when", "*.nix", *listed)
        self.assertEqual((code, [argv for argv, _ in self.calls]), (0, [["just", "build"]]))
        members = ["tests/test_alpha.py", "tests/test_beta.py"]
        self.assertEqual(local_members(members, ["tests/test_alpha.py", "tests/test_beta.py"]), [])

    def test_main_names_each_online_only_file_the_budget_leaves_out_in_its_output_and_results(self):
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n    tests/test_alpha.py \\\n"
                               "    tests/test_beta.py \\\n    tests/test_gamma.py \\\n    tests/test_delta.py\n")
        self.write("tests/test_gamma.py", "from pkg import alpha\n")
        self.write("tests/test_delta.py", "from pkg import alpha\n")
        self.commit("more members")
        self.write("python/pkg/alpha.py", "VALUE = 3\n")
        self.write("tests/test_beta.py", "import json\n# edited\n")
        self.commit("edit a module and an online-only member")
        self.write("timings.json", json.dumps({"tests/test_beta.py": 580, "tests/test_gamma.py": 15,
                                               "tests/test_alpha.py": 30, "tests/test_delta.py": 40}))
        code, _, err = self.run_main(
            "--base", "HEAD~1", "--source-root", "python", "--timings", "timings.json", "--results", "out/results.json",
            "--online-only", "tests/test_*.py", execute=self.stub({"runner": 3}))
        self.assertEqual((code, [argv for argv, _ in self.calls]),
                         (3, [[*RUNNER, "--results", mock.ANY, "tests/test_beta.py", "tests/test_gamma.py"]]))
        self.assertIn("test-touched: left out 2 online-only over the 600 s budget: "
                      "tests/test_alpha.py (30 s, runs online only), tests/test_delta.py (40 s, runs online only)", err)
        written = json.loads((self.root / "out/results.json").read_text(encoding="utf-8"))
        self.assertEqual(written["left_out"], [
            {"name": "tests/test_alpha.py", "seconds": 30, "reason": "runs online only"},
            {"name": "tests/test_delta.py", "seconds": 40, "reason": "runs online only"}])
        self.assertEqual(written["tests"], [])

    def test_main_runs_the_online_only_member_that_reads_a_changed_function_before_a_faster_importer(self):
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n    tests/test_alpha.py \\\n"
                               "    tests/test_beta.py \\\n    tests/test_gamma.py \\\n    tests/test_delta.py\n")
        self.write("python/pkg/alpha.py", "def edited():\n    return 1\n\n\ndef other():\n    return 1\n")
        self.write("tests/test_gamma.py", "from pkg import alpha\nalpha.edited()\n")
        self.write("tests/test_delta.py", "from pkg import alpha\nalpha.other()\n")
        self.commit("two functions and two readers")
        self.write("python/pkg/alpha.py", "def edited():\n    return 2\n\n\ndef other():\n    return 1\n")
        self.commit("edit one function")
        self.write("timings.json", json.dumps({"tests/test_gamma.py": 400, "tests/test_delta.py": 300}))
        code, _, _ = self.run_main(
            "--base", "HEAD~1", "--source-root", "python", "--timings", "timings.json", "--results", "out/results.json",
            "--online-only", "tests/test_*.py")
        self.assertEqual((code, [argv for argv, _ in self.calls]),
                         (0, [[*RUNNER, "--results", mock.ANY, "tests/test_alpha.py", "tests/test_gamma.py"]]))
        written = json.loads((self.root / "out/results.json").read_text(encoding="utf-8"))
        self.assertEqual(written["left_out"], [
            {"name": "tests/test_delta.py", "seconds": 300, "reason": "runs online only"}])

    def test_a_retry_carrying_an_online_only_member_reruns_it(self):
        out = self.root / "selection.json"
        retry = ["tests/test_alpha.py", "tests/test_beta.py"]
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out), MEMBERS_ENV: json.dumps(retry)}):
            code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python",
                                       "--online-only", "tests/test_beta.py")
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.calls], [[*RUNNER, "tests/test_alpha.py", "tests/test_beta.py"]])
        self.assertEqual(json.loads(out.read_text())["selected"], ["tests/test_alpha.py", "tests/test_beta.py"])

    def test_main_budgets_the_selection_once_after_every_merge(self):
        out = self.root / "selection.json"
        retry = ["tests/test_alpha.py", "tests/test_beta.py"]
        budgeted = []
        real = touched_tests_module.online_only_budget

        def counting(selected, *rest, **named):
            budgeted.append(list(selected))
            return real(selected, *rest, **named)

        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out), MEMBERS_ENV: json.dumps(retry)}), \
                mock.patch.object(touched_tests_module, "online_only_budget", counting):
            self.run_main("--base", "HEAD~1", "--source-root", "python", "--online-only", "tests/test_beta.py")
        self.assertEqual([["tests/test_alpha.py", "tests/test_beta.py"]], budgeted)

    def test_an_unreadable_timings_file_is_a_usage_error(self):
        self.write("list.json", "[]")
        self.write("broken.json", "{")
        for name in ("absent.json", "list.json", "broken.json"):
            with self.subTest(file=name), contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised:
                main(["--base", "HEAD~1", "--root", str(self.root), "--timings", name])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("--timings", err.getvalue())
            self.assertIn(name, err.getvalue())


class TouchedTestsTest(FixtureRepoCase):
    def test_the_cli_runs_the_selected_members_through_the_suite_runner(self):
        code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python",
                                   execute=self.stub({"runner": 3}))
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertEqual(code, 3)

    def test_a_build_input_change_builds_and_runs_every_member(self):
        code, _, err = self.run_main("--base", "HEAD~1", "--source-root", "python",
                                     "--build-command", "just build", "--build-when", "*.nix")
        self.assertEqual([argv for argv, _ in self.calls],
                         [["just", "build"], [*RUNNER, "tests/test_alpha.py", "tests/test_beta.py"]])
        self.assertIn("hosts/m.nix", err)
        self.assertEqual(code, 0)

    def test_main_runs_no_member_an_online_only_file_lists(self):
        self.write("online.json", json.dumps(["tests/test_alpha.py"]))
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python",
                                       "--build-command", "just build", "--build-when", "*.nix",
                                       "--online-only-file", "online.json")
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.calls],
                         [["just", "build"], [*RUNNER, "tests/test_beta.py"]])
        self.assertEqual(json.loads(out.read_text())["selected"], ["tests/test_beta.py"])

    def test_a_missing_or_malformed_online_only_file_is_a_usage_error(self):
        self.write("list.json", "{")
        self.write("object.json", "{}")
        for name in ("absent.json", "list.json", "object.json"):
            with self.subTest(file=name), contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised:
                main(["--base", "HEAD~1", "--root", str(self.root), "--online-only-file", name])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("--online-only-file", err.getvalue())
            self.assertIn(name, err.getvalue())

    def test_a_changed_source_that_declares_a_latin_1_encoding_is_read_and_its_changed_name_marks_the_reader_near(self):
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_alpha.py \\\n    tests/test_gamma.py\n")
        self.write("tests/test_gamma.py", "from pkg import alpha\nalpha.edited()\n")
        source = "# -*- coding: latin-1 -*-\ndef edited():\n    return '\u00e9%d'\n"
        (self.root / "python/pkg/alpha.py").write_bytes((source % 1).encode("latin-1"))
        self.commit("a latin-1 source")
        (self.root / "python/pkg/alpha.py").write_bytes((source % 2).encode("latin-1"))
        self.commit("edit it")
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python")
        written = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((code, written["selected"], written["near"]),
                         (0, ["tests/test_alpha.py", "tests/test_gamma.py"], ["tests/test_gamma.py"]))

    def test_main_writes_the_selection_to_the_file_the_variable_names(self):
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            self.run_main("--base", "HEAD~1", "--source-root", "python")
        self.assertEqual(json.loads(out.read_text()),
                         {"base": "HEAD~1", "changed": ["hosts/m.nix", "python/pkg/alpha.py"],
                          "full": False, "full_because": [], "near": [], "selected": ["tests/test_alpha.py"],
                          "rules": {"build_when": [], "covers": {}, "dotnet_inputs": {},
                                    "dotnet_tests": False, "pairs": {}, "source_roots": ["python"],
                                    "suite_file": "justfile"}, "unmatched": []})

    def test_the_selection_file_carries_the_rules_exactly_as_the_flags_gave_them(self):
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            self.run_main("--base", "HEAD~1", "--source-root", "python", "--source-root", "lib",
                          "--pair", "a.py=tests/test_a.py", "--pair", "a.py=tests/test_b.py",
                          "--cover", "src/*=tests/test_*.py", "--build-when", "*.nix",
                          "--build-command", "just build", "--suite-file", "justfile",
                          "--dotnet-tests", "--dotnet-input", "fx/*.json=dotnet/A.Tests/A.Tests.csproj")
        self.assertEqual(json.loads(out.read_text())["rules"],
                         {"build_when": ["*.nix"], "covers": {"src/*": ["tests/test_*.py"]},
                          "dotnet_inputs": {"fx/*.json": ["dotnet/A.Tests/A.Tests.csproj"]},
                          "dotnet_tests": True,
                          "pairs": {"a.py": ["tests/test_a.py", "tests/test_b.py"]},
                          "source_roots": ["python", "lib"], "suite_file": "justfile"})

    def table_world(self, justfile, nix):
        """A base commit holding the fixture tables and a head commit holding `justfile` and `nix`."""
        suite = ("agent-workflow-tests *args:\n  runner {{args}} \\\n"
                 "    tests/test_alpha.py \\\n    tests/test_beta.py\n")
        self.write("justfile", "tools := 1\n\nbuild:\n  echo b\n\nlint:\n  echo l\n\n" + suite)
        self.write("lib/agent-tools.nix", NIX_BASE)
        self.write("tests/test_alpha.py", "RECIPE = 'build'\n")
        self.write("tests/test_beta.py", "import json\n")
        self.commit("tables")
        self.write("justfile", justfile + "\n" + suite)
        self.write("lib/agent-tools.nix", nix)
        self.commit("edit")
        self.calls.clear()

    def table_flags(self):
        return ("--base", "HEAD~1", "--recipes", "justfile", "--rows", "lib/agent-tools.nix",
                "--build-command", "just build", "--build-when", "*.nix")

    def test_a_recipe_and_row_change_runs_the_matched_members_without_a_build(self):
        self.table_world("tools := 1\n\nbuild:\n  echo b2\n\nlint:\n  echo l\n",
                         edited(NIX_BASE, '"delivery.engine"', '"delivery.engine2"'))
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            code, _, err = self.run_main(*self.table_flags())
        self.assertEqual([argv for argv, _ in self.calls], [[*RUNNER, "tests/test_alpha.py"]])
        self.assertIn("test-touched: matched justfile: build; lib/agent-tools.nix: engine", err)
        self.assertNotIn("building with", err)
        selected = json.loads(out.read_text())
        self.assertEqual((selected["matched"], selected["full"], selected["selected"]),
                         (["justfile: build", "lib/agent-tools.nix: engine"], False,
                          ["tests/test_alpha.py"]))
        self.assertEqual(code, 0)

    def test_a_shared_change_runs_the_whole_tier_and_says_why(self):
        self.table_world("tools := 2\n\nbuild:\n  echo b\n\nlint:\n  echo l\n", NIX_BASE)
        code, _, err = self.run_main(*self.table_flags())
        self.assertEqual([argv for argv, _ in self.calls],
                         [[*RUNNER, "tests/test_alpha.py", "tests/test_beta.py"]])
        self.assertIn("test-touched: running the whole tier: justfile: a shared part changed "
                      "(a variable, an import or a setting)", err)
        self.assertEqual(code, 0)

    def test_a_shared_nix_change_builds_before_the_whole_tier(self):
        self.table_world("tools := 1\n\nbuild:\n  echo b\n\nlint:\n  echo l\n",
                         edited(NIX_BASE, "other = 1", "other = 2"))
        self.run_main(*self.table_flags())
        self.assertEqual([argv for argv, _ in self.calls],
                         [["just", "build"], [*RUNNER, "tests/test_alpha.py", "tests/test_beta.py"]])

    def test_a_table_flag_without_a_changed_table_changes_nothing(self):
        code, _, err = self.run_main("--base", "HEAD~1", "--source-root", "python",
                                     "--recipes", "justfile", "--rows", "lib/agent-tools.nix")
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertNotIn("matched", err)

    def test_the_suite_file_flag_reads_the_members_from_that_file(self):
        self.write("suite.just", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                                 "    tests/test_gamma.py\n")
        self.write("tests/test_gamma.py", "from pkg import alpha\n")
        self.run_main("--base", "HEAD~1", "--source-root", "python",
                      "--suite-file", "suite.just")
        self.assertEqual([argv for argv, _ in self.calls], [[*RUNNER, "tests/test_gamma.py"]])

    def test_an_empty_selection_is_still_written(self):
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            code, _, _ = self.run_main("--base", "HEAD", "--source-root", "python")
        document = json.loads(out.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [])
        self.assertEqual((document["selected"], document["changed"]), ([], []))

    def test_a_selection_that_cannot_be_written_changes_no_exit(self):
        out = self.root / "missing" / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            code, _, err = self.run_main("--base", "HEAD~1", "--source-root", "python")
        self.assertEqual(code, 0)
        self.assertIn("test-touched: cannot write the selection to", err)

    def test_a_cover_without_an_equals_sign_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["--base", "HEAD", "--root", str(self.root), "--cover", "a.py"])
        self.assertEqual(raised.exception.code, 2)

    TABLE = {"steps": {"land": {"sources": ["python/pkg/alpha.py"], "members": ["tests/test_beta.py"]}},
             "catch_all": {"sources": ["hosts/*"], "members": ["tests/test_alpha.py"]}}

    def table_file(self, text=None):
        path = self.root / "table.json"
        path.write_text(json.dumps(self.TABLE) if text is None else text, encoding="utf-8")
        return str(path)

    def test_the_cover_table_flag_selects_by_the_table_and_is_recorded_in_the_selection(self):
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            code, _, _ = self.run_main("--base", "HEAD~1", "--cover-table", self.table_file())
        document = json.loads(out.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(document["selected"], ["tests/test_alpha.py", "tests/test_beta.py"])
        self.assertEqual(document["rules"]["cover_table"], self.TABLE)

    def test_a_cover_table_glob_that_matches_no_file_is_reported_unmatched_and_the_selection_succeeds(self):
        table = {"steps": {"land": {"sources": ["python/pkg/alpha.py", "python/pkg/gone_*.py"],
                                    "members": ["tests/test_beta.py", "tests/test_gone_*.py"]}},
                 "catch_all": {"sources": ["hosts/*"], "members": ["tests/test_alpha.py"]}}
        out = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out)}):
            code, _, err = self.run_main("--base", "HEAD~1", "--cover-table",
                                         self.table_file(json.dumps(table)))
        document = json.loads(out.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(document["unmatched"], ["python/pkg/gone_*.py", "tests/test_gone_*.py"])
        self.assertEqual(document["selected"], ["tests/test_alpha.py", "tests/test_beta.py"])
        self.assertIn("python/pkg/gone_*.py", err)

    def test_a_missing_bad_or_malformed_cover_table_is_a_usage_error(self):
        malformed = [json.dumps({"steps": {}}),
                     json.dumps({**self.TABLE, "steps": {"land": {"sources": ["a"]}}}),
                     json.dumps({**self.TABLE, "catch_all": {"sources": [], "members": ["t"]}}),
                     json.dumps({**self.TABLE, "steps": {"land": {"sources": "a", "members": ["t"]}}}),
                     json.dumps([])]
        texts = {"missing": None, "bad json": "{",
                 **{f"malformed {i}": text for i, text in enumerate(malformed)}}
        for name, text in texts.items():
            with self.subTest(table=name), contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised:
                argument = str(self.root / "absent.json") if text is None else self.table_file(text)
                main(["--base", "HEAD", "--root", str(self.root), "--cover-table", argument])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("--cover-table", err.getvalue())

    def test_a_non_ascii_changed_path_is_selected_by_the_table_through_its_exact_name(self):
        self.write("python/pkg/café.py", "VALUE = 1\n")
        self.commit("fixture")
        table = {"steps": {}, "catch_all": {"sources": ["python/pkg/caf*.py"],
                                            "members": ["tests/test_beta.py"]}}
        self.write("python/pkg/café.py", "VALUE = 2\n")
        self.commit("change")
        code, _, _ = self.run_main("--base", "HEAD~1", "--cover-table", self.table_file(json.dumps(table)))
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_beta.py"], self.root)])

    def test_the_commands_main_starts_do_not_see_the_selection_variable(self):
        probe = "import os, sys; sys.exit(3 if 'VERIFIED_TREE_SELECTION' in os.environ else 0)"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(self.root / "selection.json")}):
            code = default_execute([sys.executable, "-c", probe], self.root)
        self.assertEqual(code, 0)

    def later_suite(self):
        """A third commit that registers a third member, then a fourth that edits `tests/test_beta.py`."""
        self.write("suite.just", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                                 "    tests/test_alpha.py \\\n    tests/test_beta.py \\\n    tests/test_gamma.py\n")
        self.write("tests/test_gamma.py", "import json\n")
        self.commit("third")
        self.write("tests/test_beta.py", "import json\nimport os\n")
        self.commit("fourth")

    def test_the_base_override_selects_only_what_changed_since_it_and_adds_the_named_members(self):
        self.later_suite()
        out = self.root / "selection.json"
        flags = ("--base", "HEAD~3", "--source-root", "python", "--suite-file", "suite.just")
        self.run_main(*flags)
        self.assertEqual(self.calls[-1][0], [*RUNNER, "tests/test_alpha.py", "tests/test_beta.py", "tests/test_gamma.py"])
        self.calls.clear()
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(out), BASE_ENV: "HEAD~1",
                                          MEMBERS_ENV: json.dumps(["tests/test_gamma.py", "tests/gone.py"])}):
            code, _, _ = self.run_main(*flags)
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.calls], [[*RUNNER, "tests/test_beta.py", "tests/test_gamma.py"]])
        document = json.loads(out.read_text())
        self.assertEqual((document["base"], document["members"], document["selected"]),
                         ("HEAD~1", ["tests/test_gamma.py", "tests/gone.py"],
                          ["tests/test_beta.py", "tests/test_gamma.py"]))
        self.assertEqual(document["changed"], ["tests/test_beta.py"])

    def test_a_members_override_adds_a_pair_target_outside_the_suite_but_not_an_unknown_name(self):
        self.later_suite()
        guard = "tests/guard_outside_suite.py"
        flags = ("--base", "HEAD~1", "--source-root", "python", "--suite-file", "suite.just",
                 "--pair", f"python/pkg/other.py={guard}")
        with mock.patch.dict(os.environ, {MEMBERS_ENV: json.dumps([guard, "tests/gone.py"])}):
            code, _, _ = self.run_main(*flags)
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.calls], [[*RUNNER, "tests/test_beta.py", guard]])

    def test_an_empty_base_override_leaves_the_flag_in_force_and_names_it_when_nothing_is_touched(self):
        with mock.patch.dict(os.environ, {BASE_ENV: ""}):
            self.run_main("--base", "HEAD~1", "--source-root", "python")
        self.assertEqual([argv for argv, _ in self.calls], [[*RUNNER, "tests/test_alpha.py"]])
        with mock.patch.dict(os.environ, {BASE_ENV: "HEAD"}):
            code, out, _ = self.run_main("--base", "HEAD~1", "--source-root", "python")
        self.assertEqual((code, out), (0, "test-touched: no suite member is touched by HEAD...HEAD\n"))

    def test_a_members_override_that_is_not_a_json_list_of_strings_is_a_failure(self):
        for text in ("not json", '{"a": 1}', "[1]"):
            with self.subTest(text=text), mock.patch.dict(os.environ, {MEMBERS_ENV: text}):
                code, _, err = self.run_main("--base", "HEAD~1", "--source-root", "python")
                self.assertEqual(code, 2)
                self.assertIn(MEMBERS_ENV, err)
        self.assertEqual(self.calls, [])

    def test_the_commands_main_starts_do_not_see_the_override_variables(self):
        probe = ("import os, sys; "
                 "sys.exit(3 if 'VERIFIED_TREE_BASE' in os.environ or 'VERIFIED_TREE_MEMBERS' in os.environ else 0)")
        with mock.patch.dict(os.environ, {BASE_ENV: "HEAD", MEMBERS_ENV: "[]"}):
            self.assertEqual(default_execute([sys.executable, "-c", probe], self.root), 0)
            self.assertEqual(default_capture([sys.executable, "-c", probe], self.root)[0], 0)

    def test_the_hermetic_environment_drops_the_selection_variable(self):
        env = hermetic_env({"VERIFIED_TREE_SELECTION": "x", "GIT_DIR": "y", "HOME": "h"})
        self.assertNotIn("VERIFIED_TREE_SELECTION", env)
        self.assertNotIn("GIT_DIR", env)
        self.assertEqual(env["HOME"], "h")

    def test_a_failed_build_stops_before_the_suite(self):
        code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python",
                                   "--build-command", "just build", "--build-when", "*.nix",
                                   execute=self.stub({"just": 1}))
        self.assertEqual(code, 1)
        self.assertEqual([argv for argv, _ in self.calls], [["just", "build"]])

    def test_no_build_input_changed_runs_no_build(self):
        self.run_main("--base", "HEAD~1", "--source-root", "python",
                      "--build-command", "just build", "--build-when", "flake.lock")
        self.assertNotIn(["just", "build"], [argv for argv, _ in self.calls])

    def test_no_touched_member_runs_nothing_and_passes(self):
        code, out, _ = self.run_main("--base", "HEAD", "--source-root", "python")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [])
        self.assertIn("test-touched: no suite member is touched by HEAD...HEAD", out)

    def test_an_unknown_base_is_a_usage_error(self):
        code, _, _ = self.run_main("--base", "nope")
        self.assertEqual(code, 2)

    def test_a_pair_without_an_equals_sign_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["--base", "HEAD", "--root", str(self.root), "--pair", "a.py"])
        self.assertEqual(raised.exception.code, 2)

    def test_a_build_glob_without_a_build_command_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["--base", "HEAD", "--root", str(self.root), "--build-when", "*.nix"])
        self.assertEqual(raised.exception.code, 2)


    ENV_FLAGS = ("--source-root", "python", "--build-command", "just build",
                 "--env-from", "tests/test_alpha.py=just env")
    ENV_OUTPUT = "FIRST_PATH=/store/first\nSECOND_PATH=/store/second\n"

    def test_a_selected_env_member_builds_then_runs_with_the_variables_the_command_prints(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS,
                                   capture=self.capturing(self.ENV_OUTPUT))
        self.assertEqual(self.calls, [(["just", "build"], self.root),
                                      (["just", "env"], self.root),
                                      ([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertEqual(self.environments[2],
                         {"FIRST_PATH": "/store/first", "SECOND_PATH": "/store/second"})
        self.assertEqual(code, 0)

    def test_no_env_member_selected_runs_no_build_and_no_env_command(self):
        self.run_main("--base", "HEAD~1", "--source-root", "python", "--build-command",
                      "just build", "--env-from", "tests/test_beta.py=just env")
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertEqual(self.environments, [None])

    def test_a_full_selection_builds_once_and_only_the_env_member_gets_the_variables(self):
        self.run_main("--base", "HEAD~1", *self.ENV_FLAGS, "--build-when", "*.nix",
                      capture=self.capturing(self.ENV_OUTPUT))
        self.assertEqual([argv for argv, _ in self.calls],
                         [["just", "build"], ["just", "env"],
                          [*RUNNER, "tests/test_beta.py"], [*RUNNER, "tests/test_alpha.py"]])
        self.assertIsNone(self.environments[2])
        self.assertEqual(self.environments[3]["FIRST_PATH"], "/store/first")

    def test_a_failed_build_stops_before_the_env_command(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS,
                                   execute=self.stub({"just": 4}))
        self.assertEqual(code, 4)
        self.assertEqual([argv for argv, _ in self.calls], [["just", "build"]])

    def test_a_failed_env_command_stops_before_the_suite(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS,
                                   capture=self.capturing("", 5))
        self.assertEqual(code, 5)
        self.assertEqual([argv for argv, _ in self.calls], [["just", "build"], ["just", "env"]])

    def test_an_env_command_line_that_is_no_assignment_stops_before_the_suite(self):
        code, _, err = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS,
                                     capture=self.capturing("not an assignment\n"))
        self.assertEqual(code, 2)
        self.assertIn("not an assignment", err)
        self.assertNotIn([*RUNNER, "tests/test_alpha.py"], [argv for argv, _ in self.calls])

    def test_a_failing_plain_member_does_not_skip_the_env_member(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS, "--build-when", "*.nix",
                                   execute=self.stub({"just": 0, "runner": 3}),
                                   capture=self.capturing(self.ENV_OUTPUT))
        self.assertEqual(code, 3)
        self.assertEqual(len([a for a, _ in self.calls if a[:3] == RUNNER]), 2)

    AFTER_BUILD = ("--env-after-build", "TOOL=just tool")

    def looking_up(self, tool="/built/tool\n", code=0):
        def capture(argv, cwd):
            self.calls.append((argv, cwd))
            self.environments.append(None)
            if argv == ["just", "tool"]:
                return code, tool
            return 0, self.ENV_OUTPUT
        return capture

    def test_a_variable_after_the_build_is_looked_up_once_the_build_is_done_and_reaches_every_run(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS, "--build-when", "*.nix", *self.AFTER_BUILD,
                                   capture=self.looking_up())
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.calls],
                         [["just", "build"], ["just", "env"], ["just", "tool"],
                          [*RUNNER, "tests/test_beta.py"], [*RUNNER, "tests/test_alpha.py"]])
        self.assertEqual(self.environments[3], {"TOOL": "/built/tool"})
        self.assertEqual(self.environments[4], {"TOOL": "/built/tool", "FIRST_PATH": "/store/first",
                                                "SECOND_PATH": "/store/second"})

    def test_a_variable_after_the_build_is_looked_up_even_when_nothing_is_built(self):
        self.run_main("--base", "HEAD~1", "--source-root", "python", *self.AFTER_BUILD, capture=self.looking_up())
        self.assertEqual(self.calls, [(["just", "tool"], self.root), ([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertEqual(self.environments[1], {"TOOL": "/built/tool"})

    def test_a_variable_the_environment_already_has_is_kept_and_not_looked_up(self):
        with mock.patch.dict(os.environ, {"TOOL": "/given/tool"}):
            self.run_main("--base", "HEAD~1", "--source-root", "python", *self.AFTER_BUILD, capture=self.looking_up())
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertEqual(self.environments, [None])

    def test_a_lookup_that_prints_nothing_sets_no_variable(self):
        self.run_main("--base", "HEAD~1", "--source-root", "python", *self.AFTER_BUILD, capture=self.looking_up(" \n"))
        self.assertEqual(self.environments[1:], [None])

    def test_a_failed_lookup_stops_before_the_suite(self):
        code, _, _ = self.run_main("--base", "HEAD~1", "--source-root", "python", *self.AFTER_BUILD,
                                   capture=self.looking_up("/built/tool\n", 6))
        self.assertEqual(code, 6)
        self.assertEqual([argv for argv, _ in self.calls], [["just", "tool"]])

    @staticmethod
    def report(member, seconds, passed):
        return {"version": 1, "members": 1, "passed": int(passed), "failed": int(not passed),
                "jobs": 1, "wall_seconds": seconds, "member_seconds": seconds,
                "cpu_seconds": seconds,
                "timings": [{"member": member, "seconds": seconds, "cpu_seconds": seconds,
                             "passed": passed}]}

    def reporting(self, failing):
        def execute(argv, cwd, env=None):
            self.calls.append((argv, cwd))
            if argv[:3] != RUNNER:
                return 0
            member = argv[-1]
            if env and REPORT_ENV in env:
                Path(env[REPORT_ENV]).write_text(
                    json.dumps(self.report(member, 2.0 if member == failing else 1.0,
                                           member != failing)), encoding="utf-8")
            return 3 if member == failing else 0
        return execute

    def test_a_mixed_selection_leaves_one_report_covering_both_runs(self):
        with mock.patch.dict(os.environ, {REPORT_ENV: "out/report.json"}):
            code, _, _ = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS,
                                       "--build-when", "*.nix",
                                       execute=self.reporting("tests/test_beta.py"),
                                       capture=self.capturing(self.ENV_OUTPUT))
        merged = json.loads((self.root / "out/report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 3)
        self.assertEqual((merged["members"], merged["passed"], merged["failed"]), (2, 1, 1))
        self.assertEqual([(row["member"], row["passed"]) for row in merged["timings"]],
                         [("tests/test_beta.py", False), ("tests/test_alpha.py", True)])
        self.assertEqual((merged["member_seconds"], merged["wall_seconds"]), (3.0, 3.0))

    def test_a_single_run_keeps_the_report_path_it_was_given(self):
        with mock.patch.dict(os.environ, {REPORT_ENV: "out/report.json"}):
            self.run_main("--base", "HEAD~1", "--source-root", "python")
        self.assertEqual(self.environments, [None])

    def test_an_env_member_without_a_build_command_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["--base", "HEAD", "--root", str(self.root),
                  "--env-from", "tests/test_alpha.py=just env"])
        self.assertEqual(raised.exception.code, 2)

    def test_the_default_runner_adds_the_environment_to_the_inherited_one(self):
        probe = "import os, sys; sys.exit(0 if os.environ.get('ADDED') == 'yes' else 3)"
        code = default_execute([sys.executable, "-c", probe], self.root, {"ADDED": "yes"})
        self.assertEqual(code, 0)

    def test_the_default_capture_returns_the_exit_code_and_stdout(self):
        code, out = default_capture([sys.executable, "-c", "print('A=1')"], self.root)
        self.assertEqual((code, out), (0, "A=1\n"))


class MemberEnvTest(FixtureRepoCase):
    FLAGS_FULL = ("--build-command", "just build", "--build-when", "*.nix")
    ENTRY = ("--member-env", "tests/test_a*.py=TOOL=just tool")

    def making(self, code=0, output=""):
        def capture(argv, cwd):
            self.calls.append((argv, cwd))
            self.environments.append(None)
            return (code, output) if argv == ["just", "tool"] else (0, "")
        return capture

    def runs(self):
        return [(argv, env) for (argv, _), env in zip(self.calls, self.environments) if argv[:3] == RUNNER]

    def test_a_member_variable_reaches_only_the_members_its_glob_matches(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.FLAGS_FULL, *self.ENTRY,
                                   capture=self.making(0, "/built/tool\n"))
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.calls].count(["just", "tool"]), 1)
        self.assertEqual(self.runs(), [([*RUNNER, "tests/test_alpha.py"], {"TOOL": "/built/tool"}),
                                       ([*RUNNER, "tests/test_beta.py"], None)])

    def test_a_failing_command_skips_its_members_and_the_rest_decide(self):
        code, _, err = self.run_main("--base", "HEAD~1", *self.FLAGS_FULL, *self.ENTRY,
                                     capture=self.making(4, ""))
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.runs()], [[*RUNNER, "tests/test_beta.py"]])
        self.assertIn("test-touched: skipped 1: TOOL is unavailable (just tool exited 4): tests/test_alpha.py\n", err)
        self.assertIn("test-touched: running 1: tests/test_beta.py\n", err)

    def test_a_skip_does_not_hide_another_members_failure(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.FLAGS_FULL, *self.ENTRY,
                                   execute=self.stub({"just": 0, "runner": 3}), capture=self.making(4, ""))
        self.assertEqual(code, 3)

    def test_a_command_that_prints_nothing_skips_its_members(self):
        code, _, err = self.run_main("--base", "HEAD~1", *self.FLAGS_FULL, *self.ENTRY,
                                     capture=self.making(0, " \n"))
        self.assertEqual(code, 0)
        self.assertIn("test-touched: skipped 1: TOOL is unavailable (just tool printed nothing): tests/test_alpha.py\n",
                      err)
        self.assertFalse(any("tests/test_alpha.py" in argv for argv, _ in self.runs()))

    def test_a_variable_the_environment_has_is_kept_and_not_made(self):
        with mock.patch.dict(os.environ, {"TOOL": "/given"}):
            code, _, err = self.run_main("--base", "HEAD~1", *self.FLAGS_FULL, *self.ENTRY,
                                         capture=self.making(4, ""))
        self.assertEqual(code, 0)
        self.assertNotIn(["just", "tool"], [argv for argv, _ in self.calls])
        self.assertEqual(self.runs(), [([*RUNNER, "tests/test_alpha.py", "tests/test_beta.py"], None)])
        self.assertNotIn("skipped", err)

    def test_an_empty_variable_counts_as_none_and_is_made(self):
        with mock.patch.dict(os.environ, {"TOOL": ""}):
            code, _, _ = self.run_main("--base", "HEAD~1", *self.FLAGS_FULL, *self.ENTRY,
                                       capture=self.making(0, "/built/tool\n"))
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.calls].count(["just", "tool"]), 1)
        self.assertEqual(self.runs(), [([*RUNNER, "tests/test_alpha.py"], {"TOOL": "/built/tool"}),
                                       ([*RUNNER, "tests/test_beta.py"], None)])

    def test_a_command_that_cannot_start_skips_its_members_and_the_rest_run(self):
        def capture(argv, cwd):
            self.calls.append((argv, cwd))
            self.environments.append(None)
            if argv == ["just", "tool"]:
                raise FileNotFoundError(2, "No such file or directory", "just")
            return 0, ""
        code, _, err = self.run_main("--base", "HEAD~1", *self.FLAGS_FULL, *self.ENTRY, capture=capture)
        self.assertEqual(code, 0)
        self.assertEqual([argv for argv, _ in self.runs()], [[*RUNNER, "tests/test_beta.py"]])
        self.assertIn("test-touched: skipped 1: TOOL is unavailable (just tool could not start: ", err)
        self.assertIn("tests/test_alpha.py\n", err)

    def test_no_matching_member_runs_no_command(self):
        self.run_main("--base", "HEAD~1", "--source-root", "python",
                      "--member-env", "tests/test_b*.py=TOOL=just tool", capture=self.making(0, "/built/tool\n"))
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])

    def test_skipping_every_selected_member_passes_with_empty_results(self):
        code, out, _ = self.run_main("--base", "HEAD~1", "--source-root", "python", *self.ENTRY,
                                     "--results", "out/results.json", capture=self.making(1, ""))
        self.assertEqual(code, 0)
        self.assertEqual(self.runs(), [])
        self.assertEqual(json.loads((self.root / "out/results.json").read_text(encoding="utf-8")),
                         {"tests": [], "left_out": []})
        self.assertNotIn("no suite member is touched", out)

    def test_a_malformed_member_env_is_a_usage_error(self):
        cases = [["tests/x.py"], ["tests/x.py=TOOL"], ["tests/x.py=TOOL="], ["=TOOL=cmd"],
                 ["tests/x.py=not a name=cmd"], ["a=TOOL=x", "b=TOOL=y"]]
        for values in cases:
            flags = [word for value in values for word in ("--member-env", value)]
            with self.subTest(values=values), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as raised:
                main(["--base", "HEAD", "--root", str(self.root), *flags])
            self.assertEqual(raised.exception.code, 2)


class ResultsTest(FixtureRepoCase):
    ENV_FLAGS =("--source-root", "python", "--build-command", "just build",
                 "--env-from", "tests/test_alpha.py=just env", "--build-when", "*.nix")

    def writing(self, failing):
        def execute(argv, cwd, env=None):
            self.calls.append((argv, cwd))
            if argv[:3] != RUNNER:
                return 0
            members = [word for word in argv[3:] if word.endswith(".py")]
            path = Path(argv[argv.index("--results") + 1])
            path.write_text(json.dumps({"tests": [
                {"name": member, "passed": member != failing, "seconds": 2.5 if member == failing else 1.25}
                for member in members]}), encoding="utf-8")
            return 3 if failing in members else 0
        return execute

    def test_the_results_of_every_run_of_a_selection_are_merged_into_one_common_form(self):
        code, _, _ = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS, "--results", "out/results.json",
                                   execute=self.writing("tests/test_beta.py"),
                                   capture=self.capturing("TOOL=/store/tool\n"))
        merged = json.loads((self.root / "out/results.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 3)
        self.assertEqual(len([argv for argv, _ in self.calls if argv[:3] == RUNNER]), 2)
        self.assertEqual(sorted(merged["tests"], key=lambda row: row["name"]),
                         [{"name": "tests/test_alpha.py", "passed": True, "seconds": 1.25},
                          {"name": "tests/test_beta.py", "passed": False, "seconds": 2.5}])
        self.assertEqual(list(merged), ["tests", "left_out"])

    def test_a_selection_that_runs_nothing_writes_an_empty_results_form(self):
        self.run_main("--base", "HEAD", "--source-root", "python", "--results", "out/results.json")
        self.assertEqual(json.loads((self.root / "out/results.json").read_text(encoding="utf-8")),
                         {"tests": [], "left_out": []})

    def test_a_results_file_that_cannot_be_written_is_named_and_leaves_the_exit_status_alone(self):
        (self.root / "out").write_text("a file, so out/results.json cannot be made", encoding="utf-8")
        code, _, err = self.run_main("--base", "HEAD~1", *self.ENV_FLAGS, "--results", "out/results.json",
                                     execute=self.writing(None), capture=self.capturing("TOOL=/store/tool\n"))
        self.assertEqual(code, 0)
        self.assertIn("test-touched: cannot write the results", err)
        code, _, err = self.run_main("--base", "HEAD", "--source-root", "python", "--results", "out/results.json")
        self.assertEqual(code, 0)
        self.assertIn("test-touched: cannot write the results", err)


class DotnetSelectionTest(unittest.TestCase):
    def test_each_dotnet_diff_selects_its_row(self):
        s = SOLUTION_ROOT
        planted_tests = f"{s}/Planted.Tests/Planted.Tests.csproj"
        other_tests = f"{s}/Other.Tests/Other.Tests.csproj"
        projects = [f"{s}/Planted/Planted.csproj", planted_tests, f"{s}/Other/Other.csproj",
                    other_tests, f"{s}/Lonely/Lonely.csproj"]
        rows = [
            ([f"{s}/Planted/Widget.cs"], ((), (planted_tests,))),
            ([f"{s}/Planted/Deep/Er/Gadget.cs"], ((), (planted_tests,))),
            ([f"{s}/Planted/Planted.csproj"], ((), (planted_tests,))),
            ([f"{s}/Planted.Tests/WidgetTests.cs"], ((), (planted_tests,))),
            ([f"{s}/Other/A.cs", f"{s}/Planted/B.cs", f"{s}/Planted/C.cs"],
             ((), (other_tests, planted_tests))),
            ([f"{s}/Lonely/L.cs"], ((f"{s}/Lonely/L.cs",), ())),
            ([f"{s}/Orphan.cs"], ((f"{s}/Orphan.cs",), ())),
            ([f"{s}/Directory.Build.props"], ((f"{s}/Directory.Build.props",), ())),
            ([f"{s}/Planted/packages.lock.json", f"{s}/Planted/Widget.cs"],
             ((f"{s}/Planted/packages.lock.json",), ())),
            (["Directory.Build.props", "src/X.cs", "python/pkg/alpha.py", f"{s}/README.md"],
             ((), ())),
        ]
        for changed, (whole, tests) in rows:
            with self.subTest(changed=changed):
                self.assertEqual(
                    dotnet_selection(changed, projects),
                    DotnetSelection(whole_because=whole, test_projects=tests))

    def test_a_declared_input_selects_its_test_project(self):
        s = SOLUTION_ROOT
        claims_tests = f"{s}/Claims.Tests/Claims.Tests.csproj"
        projects = [f"{s}/Claims/Claims.csproj", claims_tests, f"{s}/Other/Other.csproj"]
        inputs = {"tests/fixtures/forge-*.json": [claims_tests], "docs/missing.md": [f"{s}/Gone.Tests/Gone.Tests.csproj"]}
        rows = [
            (["tests/fixtures/forge-issue-dependencies.json"], ((), (claims_tests,))),
            (["tests/fixtures/forge-issue-dependencies.json", f"{s}/Claims/A.cs"], ((), (claims_tests,))),
            (["tests/fixtures/other.json"], ((), ())),
            (["docs/missing.md"], (("docs/missing.md",), ())),
        ]
        for changed, (whole, tests) in rows:
            with self.subTest(changed=changed):
                self.assertEqual(
                    dotnet_selection(changed, projects, inputs),
                    DotnetSelection(whole_because=whole, test_projects=tests))
        self.assertTrue(dotnet_relevant("tests/fixtures/forge-issue-dependencies.json", inputs))
        self.assertFalse(dotnet_relevant("tests/fixtures/forge-issue-dependencies.json"))

    def test_an_ambiguous_project_or_test_project_selects_the_whole_set(self):
        s = SOLUTION_ROOT
        rows = [
            ([f"{s}/Twin/A.csproj", f"{s}/Twin/B.csproj", f"{s}/A.Tests/A.Tests.csproj",
              f"{s}/B.Tests/B.Tests.csproj"], [f"{s}/Twin/Widget.cs"]),
            ([f"{s}/Dup/Dup.csproj", f"{s}/One/Dup.Tests/Dup.Tests.csproj",
              f"{s}/Two/Dup.Tests/Dup.Tests.csproj"], [f"{s}/Dup/Widget.cs"]),
        ]
        for projects, changed in rows:
            with self.subTest(projects=projects):
                self.assertEqual(
                    dotnet_selection(changed, projects),
                    DotnetSelection(whole_because=tuple(changed), test_projects=()))


class DotnetMainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = hermetic_env(os.environ)
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        s = SOLUTION_ROOT
        self.git("init", "-q", "-b", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_alpha.py\n")
        self.write("tests/test_alpha.py", "from pkg import alpha\n")
        self.write("python/pkg/alpha.py", "VALUE = 1\n")
        for name in ("Planted/Planted.csproj", "Planted/Widget.cs",
                     "Planted.Tests/Planted.Tests.csproj", "Planted.Tests/WidgetTests.cs",
                     "Other/Other.csproj", "Other.Tests/Other.Tests.csproj"):
            self.write(f"{s}/{name}", "x\n")
        self.write_solution("Planted/Planted.csproj", "Planted.Tests/Planted.Tests.csproj",
                            "Other/Other.csproj", "Other.Tests/Other.Tests.csproj")
        self.commit("base")
        self.calls = []
        self.environments = []
        self.tools_asked = []

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True,
                       capture_output=True, text=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", message)

    def write_solution(self, *projects):
        listing = "".join(f'  <Project Path="{p}" />\n' for p in projects)
        self.write(f"{SOLUTION_ROOT}/Planted.slnx", f"<Solution>\n{listing}</Solution>\n")

    def change(self, *names):
        for name in names:
            self.write(name, "changed\n")
        self.commit("change")

    def stub(self, codes=None):
        codes = codes or {}

        def execute(argv, cwd, env=None):
            self.calls.append((argv, cwd))
            self.environments.append(env)
            return codes.get(argv[0], codes.get("runner", 0))
        return execute

    def tools(self, root):
        self.tools_asked.append(root)
        return "/tools/bin"

    def run_main(self, *flags, codes=None, dotnet_tools=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--root", str(self.root), "--base", "HEAD~1", "--source-root", "python",
                         *flags], execute=self.stub(codes), capture=lambda argv, cwd: (0, ""),
                        dotnet_tools=dotnet_tools or self.tools)
        return code, out.getvalue(), err.getvalue()

    def test_a_changed_source_runs_its_projects_test_project_and_no_suite_member(self):
        s = SOLUTION_ROOT
        self.change(f"{s}/Planted/Widget.cs")
        code, _, _ = self.run_main("--dotnet-tests")
        self.assertEqual(self.calls, [(["/tools/bin/dotnet", "test",
                                        f"{s}/Planted.Tests/Planted.Tests.csproj"], self.root)])
        self.assertEqual(self.environments, [child_env("/tools/bin")])
        self.assertEqual(code, 0)

    def test_dotnet_test_gets_exactly_the_tools_environment_not_the_callers(self):
        probe = ("import os, sys; "
                 "sys.exit(3 if 'NUGET_PACKAGES' in os.environ or 'DOTNET_ROOT' in os.environ "
                 "else 0)")
        ambient = {"NUGET_PACKAGES": "/elsewhere", "DOTNET_ROOT": "/usr/local/share/dotnet"}
        with mock.patch.dict(os.environ, ambient):
            self.assertEqual(default_execute([sys.executable, "-c", probe], self.root), 3)
            self.change(f"{SOLUTION_ROOT}/Planted/Widget.cs")
            self.run_main("--dotnet-tests")
            exact = self.environments[0]
            self.assertEqual(default_execute([sys.executable, "-c", probe], self.root, exact), 0)

    def test_a_non_ascii_changed_path_still_selects_its_test_project(self):
        s = SOLUTION_ROOT
        self.change(f"{s}/Planted/Café.cs")
        code, _, _ = self.run_main("--dotnet-tests")
        self.assertEqual(self.calls, [(["/tools/bin/dotnet", "test",
                                        f"{s}/Planted.Tests/Planted.Tests.csproj"], self.root)])
        self.assertEqual(code, 0)

    def test_a_changed_fixture_declared_as_an_input_runs_its_test_project(self):
        s = SOLUTION_ROOT
        self.write("tests/fixtures/planted.json", "{}\n")
        self.commit("fixture")
        self.change("tests/fixtures/planted.json")
        flag = f"tests/fixtures/planted.json={s}/Planted.Tests/Planted.Tests.csproj"

        code, out, _ = self.run_main("--dotnet-tests")
        self.assertEqual((code, self.calls), (0, []))
        self.assertIn("no suite member is touched", out)

        code, _, _ = self.run_main("--dotnet-tests", "--dotnet-input", flag)
        self.assertEqual(self.calls, [(["/tools/bin/dotnet", "test", f"{s}/Planted.Tests/Planted.Tests.csproj"], self.root)])
        self.assertEqual(code, 0)

    def test_a_dotnet_input_without_a_target_is_a_usage_error(self):
        for value in ("tests/fixtures/planted.json", "=x", "x="):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    self.run_main("--dotnet-tests", "--dotnet-input", value)
                self.assertEqual(raised.exception.code, 2)

    def test_a_python_only_diff_never_lists_the_dotnet_projects(self):
        self.change("python/pkg/alpha.py")
        with mock.patch("agent_tools.delivery.touched_tests.sources",
                        side_effect=PermissionError(13, "Permission denied")):
            code, _, err = self.run_main("--dotnet-tests")
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertNotIn("cannot list the .NET projects", err)
        self.assertEqual(code, 0)

    def test_a_dotnet_file_no_rule_reads_never_lists_the_dotnet_projects(self):
        self.change(f"{SOLUTION_ROOT}/tools/check.py", f"{SOLUTION_ROOT}/README.md")
        with mock.patch("agent_tools.delivery.touched_tests.sources",
                        side_effect=PermissionError(13, "Permission denied")):
            code, out, err = self.run_main("--dotnet-tests")
        self.assertEqual(self.calls, [])
        self.assertNotIn("cannot list the .NET projects", err)
        self.assertIn("no suite member is touched", out)
        self.assertEqual(code, 0)

    def test_a_solution_that_omits_a_test_project_runs_every_test_project(self):
        s = SOLUTION_ROOT
        self.write_solution("Planted/Planted.csproj", "Planted.Tests/Planted.Tests.csproj")
        self.commit("solution omits Other.Tests")
        self.change(f"{s}/Directory.Build.props")
        self.run_main("--dotnet-tests")
        self.assertEqual([argv for argv, _ in self.calls],
                         [["/tools/bin/dotnet", "test", f"{s}/Other.Tests/Other.Tests.csproj"],
                          ["/tools/bin/dotnet", "test", f"{s}/Planted.Tests/Planted.Tests.csproj"]])

    def test_git_names_keep_their_bytes_so_distinct_directories_stay_distinct(self):
        raw = b"dotnet/A\xff/Widget.cs\0dotnet/A\xef\xbf\xbd/Widget.cs\0"
        done = subprocess.CompletedProcess([], 0, stdout=raw, stderr=b"")
        with mock.patch("agent_tools.delivery.touched_tests.subprocess.run", return_value=done):
            paths = exact_changed_paths(self.root, "HEAD~1")
        self.assertEqual(paths, [os.fsdecode(b"dotnet/A\xff/Widget.cs"),
                                 "dotnet/A�/Widget.cs"])
        self.assertEqual(len(set(paths)), 2)

    def test_a_dotnet_diff_with_unreadable_projects_still_exits_2(self):
        self.change(f"{SOLUTION_ROOT}/Planted/Widget.cs")
        with mock.patch("agent_tools.delivery.touched_tests.sources",
                        side_effect=PermissionError(13, "Permission denied")):
            code, _, err = self.run_main("--dotnet-tests")
        self.assertEqual(code, 2)
        self.assertIn("test-touched: cannot list the .NET projects:", err)
        self.assertEqual(self.calls, [])

    def test_a_shared_build_file_runs_the_whole_dotnet_test_set(self):
        s = SOLUTION_ROOT
        for name in ("Directory.Build.props", "Directory.Packages.props",
                     "Planted/packages.lock.json", "deps.json", "BannedSymbols.txt",
                     ".editorconfig"):
            with self.subTest(name=name):
                self.calls.clear()
                self.change(f"{s}/{name}")
                self.run_main("--dotnet-tests")
                self.assertEqual([argv for argv, _ in self.calls],
                                 [["/tools/bin/dotnet", "test", f"{s}/Planted.slnx"]])

    def test_a_python_only_diff_is_unchanged_by_the_dotnet_flag(self):
        self.change("python/pkg/alpha.py")
        documents = []
        for flags in ((), ("--dotnet-tests",)):
            self.calls.clear()
            target = self.root / f"selection{len(flags)}.json"
            with mock.patch.dict(os.environ, {SELECTION_ENV: str(target)}):
                self.run_main(*flags)
            self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])
            documents.append(json.loads(target.read_text()))
        self.assertEqual(documents[0]["rules"]["dotnet_tests"], False)
        self.assertEqual(documents[1]["rules"]["dotnet_tests"], True)
        for document in documents:
            del document["rules"]
        self.assertEqual(documents[0], documents[1])
        self.assertNotIn("dotnet", documents[1])
        self.assertEqual(self.tools_asked, [])

    def test_a_non_ascii_python_path_selects_what_the_base_selected(self):
        self.write("tests/test_alpha.py", "from pkg import café\n")
        self.write("python/pkg/café.py", "VALUE = 1\n")
        self.commit("fixture")
        self.change("python/pkg/café.py")
        quoted = subprocess.run(
            ["git", "-C", str(self.root), "diff", "--no-renames", "--name-only", "HEAD~1...HEAD"],
            capture_output=True, text=True, check=True).stdout.splitlines()
        for flags in ((), ("--dotnet-tests",)):
            with self.subTest(flags=flags):
                self.calls.clear()
                target = self.root / f"selection{len(flags)}.json"
                with mock.patch.dict(os.environ, {SELECTION_ENV: str(target)}):
                    code, out, _ = self.run_main(*flags)
                document = json.loads(target.read_text(encoding="utf-8"))
                self.assertEqual(self.calls, [])
                self.assertIn("test-touched: no suite member is touched by HEAD~1...HEAD", out)
                self.assertEqual(code, 0)
                self.assertEqual(document["selected"], [])
                self.assertEqual(document["changed"], quoted)
        self.assertEqual(self.tools_asked, [])

    def test_without_the_flag_a_changed_source_runs_no_dotnet(self):
        self.change(f"{SOLUTION_ROOT}/Planted/Widget.cs")
        code, out, _ = self.run_main()
        self.assertEqual(self.calls, [])
        self.assertIn("test-touched: no suite member is touched by HEAD~1...HEAD", out)
        self.assertEqual(code, 0)

    def test_suite_members_run_first_and_the_first_failure_is_the_result(self):
        self.change("python/pkg/alpha.py", f"{SOLUTION_ROOT}/Planted/Widget.cs")
        for codes, expected in (({"runner": 0, "/tools/bin/dotnet": 1}, 1),
                                ({"runner": 3, "/tools/bin/dotnet": 1}, 3)):
            with self.subTest(codes=codes):
                self.calls.clear()
                code, _, _ = self.run_main("--dotnet-tests", codes=codes)
                self.assertEqual([argv[0] for argv, _ in self.calls],
                                 [sys.executable, "/tools/bin/dotnet"])
                self.assertEqual(self.calls[0][0], [*RUNNER, "tests/test_alpha.py"])
                self.assertEqual(code, expected)

    def test_unavailable_dotnet_tools_exit_2_after_the_suite(self):
        self.change("python/pkg/alpha.py", f"{SOLUTION_ROOT}/Planted/Widget.cs")

        def refuse(root):
            raise Refusal("tools_unavailable")
        code, _, err = self.run_main("--dotnet-tests", dotnet_tools=refuse)
        self.assertEqual(self.calls, [([*RUNNER, "tests/test_alpha.py"], self.root)])
        self.assertIn("test-touched: .NET tools unavailable (tools_unavailable)", err)
        self.assertEqual(code, 2)

    def test_the_selection_file_names_the_dotnet_targets(self):
        s = SOLUTION_ROOT
        self.change(f"{s}/Planted/Widget.cs")
        target = self.root / "selection.json"
        with mock.patch.dict(os.environ, {SELECTION_ENV: str(target)}):
            self.run_main("--dotnet-tests")
        document = json.loads(target.read_text())
        self.assertEqual(document["dotnet"], [f"{s}/Planted.Tests/Planted.Tests.csproj"])
        self.assertEqual(document["selected"], [])

    def test_a_whole_set_without_one_solution_fails_before_anything_runs(self):
        s = SOLUTION_ROOT
        (self.root / s / "Planted.slnx").unlink()
        self.change(f"{s}/Directory.Build.props")
        code, _, err = self.run_main("--dotnet-tests")
        self.assertEqual(code, 1)
        self.assertIn("test-touched: no_solution", err)
        self.assertEqual(self.calls, [])

    def test_a_source_with_no_dotnet_project_in_the_tree_runs_no_dotnet(self):
        s = SOLUTION_ROOT
        self.git("rm", "-q", f"{s}/Planted/Planted.csproj",
                 f"{s}/Planted.Tests/Planted.Tests.csproj", f"{s}/Other/Other.csproj",
                 f"{s}/Other.Tests/Other.Tests.csproj")
        self.change(f"{s}/Planted/Widget.cs")
        code, out, _ = self.run_main("--dotnet-tests")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.tools_asked, [])
        self.assertIn("test-touched: no suite member is touched by HEAD~1...HEAD", out)
        self.assertEqual(code, 0)


class CompareTest(unittest.TestCase):
    RULES = {"build_when": [], "covers": {}, "dotnet_tests": False, "pairs": {},
             "source_roots": ["python"], "suite_file": "justfile"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, hermetic_env(os.environ), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.git("init", "-q", "-b", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_alpha.py \\\n    tests/test_beta.py\n")
        self.write("tests/test_alpha.py", "from pkg import alpha\n")
        self.write("tests/test_beta.py", "import json\n")
        self.write("python/pkg/alpha.py", "VALUE = 1\n")
        self.write("notes.txt", "one\n")
        self.commit("base")
        self.git("checkout", "-q", "-b", "branch")
        self.write("python/pkg/alpha.py", "VALUE = 2\n")
        self.commit("branch change")
        self.git("checkout", "-q", "main")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True,
                       capture_output=True, text=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", message)

    def main_moves(self, name, text):
        self.write(name, text)
        self.commit(f"main moves {name}")
        self.git("checkout", "-q", "branch")

    def test_main_moving_only_an_unrelated_file_has_no_overlap_and_moving_a_selected_test_overlaps(self):
        self.main_moves("notes.txt", "two\n")
        unrelated = compare(self.root, "main", self.RULES)
        self.assertEqual(unrelated["overlap"], [])
        self.assertFalse(unrelated["full"])
        self.assertEqual(unrelated["branch"]["selected"], ["tests/test_alpha.py"])
        self.assertEqual(unrelated["moved"]["changed"], ["notes.txt"])
        self.git("checkout", "-q", "main")
        self.main_moves("tests/test_alpha.py", "from pkg import alpha\nimport json\n")
        selected = compare(self.root, "main", self.RULES)
        self.assertEqual(selected["moved"]["changed"], ["notes.txt", "tests/test_alpha.py"])
        self.assertEqual(selected["overlap"], ["tests/test_alpha.py"])

    def test_an_online_only_member_both_sides_pick_still_overlaps_because_landing_runs_it_in_ci(self):
        self.main_moves("tests/test_beta.py", "import json\nPATH = 'notes.txt'\n")
        self.write("notes.txt", "branch\n")
        self.commit("branch changes the file the member reads")
        self.assertEqual(compare(self.root, "main", self.RULES)["overlap"], ["tests/test_beta.py"])
        rules = {**self.RULES, "online_only": ["tests/test_beta.py"]}
        self.assertEqual(compare(self.root, "main", rules)["overlap"], ["tests/test_beta.py"])

    def test_compare_replays_the_cover_table_the_rules_carry_and_an_older_record_without_one_selects_as_before(self):
        self.main_moves("notes.txt", "two\n")
        table = {"steps": {}, "catch_all": {"sources": ["notes.txt"], "members": ["tests/test_beta.py"]}}
        replayed = compare(self.root, "main", {**self.RULES, "cover_table": table})
        self.assertEqual(replayed["moved"]["selected"], ["tests/test_beta.py"])
        older = compare(self.root, "main", self.RULES)
        self.assertEqual(older["moved"]["selected"], [])

    def test_a_full_side_counts_as_overlap(self):
        self.main_moves("flake.nix", "{ }\n")
        rules = {**self.RULES, "build_when": ["*.nix"]}
        result = compare(self.root, "main", rules)
        self.assertTrue(result["full"])
        self.assertEqual(result["overlap"], ["tests/test_alpha.py", "flake.nix"])

    def test_a_non_ascii_nix_path_main_moved_still_makes_that_side_full(self):
        rules = {**self.RULES, "build_when": ["*.nix"]}
        self.main_moves("hôtes/café.nix", "{ }\n")
        result = compare(self.root, "main", rules)
        self.assertTrue(result["full"])
        self.assertIn("hôtes/café.nix", result["overlap"])

    def test_a_test_main_added_that_imports_a_module_the_branch_changed_overlaps(self):
        self.main_moves("tests/test_alpha_new.py", "from pkg import alpha\n")
        self.git("checkout", "-q", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_alpha.py \\\n    tests/test_alpha_new.py \\\n"
                               "    tests/test_beta.py\n")
        self.commit("register the new test")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertIn("tests/test_alpha_new.py", result["overlap"])

    def test_a_test_main_rewrote_to_import_a_module_the_branch_changed_overlaps(self):
        self.main_moves("tests/test_beta.py", "from pkg import alpha\n")
        result = compare(self.root, "main", self.RULES)
        self.assertIn("tests/test_beta.py", result["overlap"])

    def test_a_branch_changed_caller_and_a_main_changed_helper_it_imports_overlap_though_their_tests_differ(self):
        self.git("checkout", "-q", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_caller.py \\\n    tests/test_helper.py\n")
        self.write("python/pkg/helper.py", "HELP = 1\n")
        self.write("python/pkg/caller.py", "from pkg import helper\n")
        self.write("tests/test_caller.py", "from pkg import caller\n")
        self.write("tests/test_helper.py", "from pkg import helper\n")
        self.commit("caller and helper")
        self.git("checkout", "-q", "-B", "branch")
        self.write("python/pkg/caller.py", "from pkg import helper\nCALL = 2\n")
        self.commit("branch changes the caller")
        self.git("checkout", "-q", "main")
        self.write("python/pkg/helper.py", "HELP = 2\n")
        self.commit("main changes the helper")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["selected"], ["tests/test_caller.py"])
        self.assertEqual(result["moved"]["selected"], ["tests/test_helper.py"])
        self.assertIn("tests/test_caller.py", result["overlap"])
        self.assertIn("python/pkg/caller.py", result["overlap"])

    def register(self, *members):
        """Make `members` the suite on `main`, then branch off it again as `branch` with no change yet."""
        self.git("checkout", "-q", "main")
        listing = " \\\n".join(f"    {m}" for m in members)
        self.write("justfile", f"agent-workflow-tests *args:\n  runner {{{{args}}}} \\\n{listing}\n")

    def test_a_branch_changed_test_and_a_moved_helper_outside_the_source_roots_it_imports_overlap(self):
        self.register("tests/test_foo.py")
        self.write("tests/test_foo.py", "from tests.helper_world import X\nassert X == 1\n")
        self.write("tests/helper_world.py", "X = 1\n")
        self.commit("a test and its helper")
        self.git("checkout", "-q", "-B", "branch")
        self.write("tests/test_foo.py", "from tests.helper_world import X\nassert X == 1, 'one'\n")
        self.commit("branch changes the test")
        self.git("checkout", "-q", "main")
        self.write("tests/helper_world.py", "X = 2\n")
        self.commit("main moves the helper")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["moved"]["dependents"], ["tests/test_foo.py"])
        self.assertIn("tests/test_foo.py", result["overlap"])

    def test_a_branch_changed_caller_and_a_helper_main_deleted_overlap(self):
        self.register("tests/test_caller.py", "tests/test_helper.py")
        self.write("python/pkg/helper.py", "HELP = 1\n")
        self.write("python/pkg/caller.py", "from pkg import helper\n")
        self.write("tests/test_caller.py", "from pkg import caller\n")
        self.write("tests/test_helper.py", "import json\n")
        self.commit("caller and helper")
        self.git("checkout", "-q", "-B", "branch")
        self.write("python/pkg/caller.py", "from pkg import helper\nCALL = 2\n")
        self.commit("branch changes the caller")
        self.git("checkout", "-q", "main")
        self.git("rm", "-q", "python/pkg/helper.py")
        self.commit("main deletes the helper")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertIn("tests/test_caller.py", result["overlap"])

    def test_a_test_the_branch_selects_that_main_rewrote_to_drop_the_import_that_selected_it_overlaps(self):
        self.git("checkout", "-q", "main")
        self.write("tests/test_beta.py", "from pkg import alpha\n")
        self.commit("beta imports alpha")
        self.git("checkout", "-q", "-B", "branch")
        self.write("python/pkg/alpha.py", "VALUE = 3\n")
        self.commit("branch changes alpha")
        self.git("checkout", "-q", "main")
        self.write("tests/test_beta.py", "import json\n")
        self.commit("main drops the import")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["selected"], ["tests/test_alpha.py", "tests/test_beta.py"])
        self.assertIn("tests/test_beta.py", result["overlap"])

    def test_a_branch_changed_test_that_relatively_imports_a_module_main_changed_overlaps(self):
        self.register("tests/test_foo.py", "tests/test_helper.py")
        self.write("tests/test_foo.py", "from .test_helper import Maker\n")
        self.write("tests/test_helper.py", "class Maker:\n    pass\n")
        self.commit("a test and the test module it relatively imports")
        self.git("checkout", "-q", "-B", "branch")
        self.write("tests/test_foo.py", "from .test_helper import Maker\nassert Maker\n")
        self.commit("branch changes the importing test")
        self.git("checkout", "-q", "main")
        self.write("tests/test_helper.py", "class Maker:\n    value = 2\n")
        self.commit("main changes the imported class")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["selected"], ["tests/test_foo.py"])
        self.assertEqual(result["moved"]["selected"], ["tests/test_helper.py"])
        self.assertEqual(result["moved"]["dependents"], ["tests/test_foo.py"])
        self.assertIn("tests/test_foo.py", result["overlap"])

    def test_a_test_main_deleted_and_unregistered_that_the_branch_selected_overlaps(self):
        self.git("checkout", "-q", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n    tests/test_beta.py\n")
        self.git("rm", "-q", "tests/test_alpha.py")
        self.commit("main deletes and unregisters the alpha test")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["selected"], ["tests/test_alpha.py"])
        self.assertIn("tests/test_alpha.py", result["overlap"])


    def test_a_listing_member_whose_helper_main_dropped_still_overlaps_through_the_branch_tip(self):
        self.git("checkout", "-q", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_alpha.py \\\n    tests/test_beta.py \\\n    tests/test_listing.py\n")
        self.write("tests/helper_listing.py", "PROCEDURES = 'python/pkg/procedures'\n")
        listing = "from tests.helper_listing import PROCEDURES\nPROCEDURES.glob('*.json')\n"
        self.write("tests/test_listing.py", listing)
        self.write("python/pkg/procedures/p.json", "{}\n")
        self.commit("a listing member and its helper")
        self.git("checkout", "-q", "-B", "branch")
        self.write("python/pkg/procedures/p.json", '{"a": 1}\n')
        self.commit("branch edits the listed file")
        self.git("checkout", "-q", "main")
        self.write("tests/test_listing.py", "import json\n")
        self.commit("main drops the helper import")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["selected"], ["tests/test_listing.py"])
        self.assertEqual(result["overlap"], ["tests/test_listing.py"])


class CompareDotnetTest(unittest.TestCase):
    RULES = {"build_when": [], "covers": {}, "dotnet_tests": True, "pairs": {},
             "source_roots": ["python"], "suite_file": "justfile"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, hermetic_env(os.environ), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        s = SOLUTION_ROOT
        self.git("init", "-q", "-b", "main")
        self.write("justfile", "agent-workflow-tests *args:\n  runner {{args}} \\\n"
                               "    tests/test_beta.py\n")
        self.write("tests/test_beta.py", "import json\n")
        for name in ("Hosts/Hosts.csproj", "Hosts/Program.cs", "Hosts.Tests/Hosts.Tests.csproj"):
            self.write(f"{s}/{name}", "x\n")
        listing = "".join(f'  <Project Path="{p}" />\n'
                          for p in ("Hosts/Hosts.csproj", "Hosts.Tests/Hosts.Tests.csproj"))
        self.write(f"{s}/AgentTools.slnx", f"<Solution>\n{listing}</Solution>\n")
        self.commit("base")
        self.git("checkout", "-q", "-b", "branch")
        self.write(f"{s}/Hosts/Program.cs", "changed\n")
        self.commit("branch change")
        self.git("checkout", "-q", "main")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True,
                       capture_output=True, text=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", message)

    def test_a_solution_and_a_test_project_it_lists_overlap(self):
        self.write(f"{SOLUTION_ROOT}/Directory.Build.props", "<Project />\n")
        self.commit("main changes the shared build props")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["dotnet"], [f"{SOLUTION_ROOT}/Hosts.Tests/Hosts.Tests.csproj"])
        self.assertEqual(result["moved"]["dotnet"], [f"{SOLUTION_ROOT}/AgentTools.slnx"])
        self.assertEqual(result["overlap"], [f"{SOLUTION_ROOT}/Hosts.Tests/Hosts.Tests.csproj"])

    def test_a_solution_the_branch_selected_and_main_edited_overlap(self):
        s = SOLUTION_ROOT
        self.git("checkout", "-q", "branch")
        self.write(f"{s}/Directory.Build.props", "<Project />\n")
        self.commit("branch changes the shared build props")
        self.git("checkout", "-q", "main")
        self.write(f"{s}/AgentTools.slnx", "<Solution />\n")
        self.commit("main edits the solution")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["dotnet"], [f"{s}/AgentTools.slnx"])
        self.assertIn(f"{s}/AgentTools.slnx", result["overlap"])

    def test_a_change_to_a_project_that_a_changed_project_references_overlaps_though_their_test_projects_differ(self):
        s = SOLUTION_ROOT
        reference = '<Project><ItemGroup><ProjectReference Include="..\\{}\\{}.csproj" /></ItemGroup></Project>\n'
        self.write(f"{s}/Core/Core.csproj", "<Project />\n")
        self.write(f"{s}/Core.Tests/Core.Tests.csproj", reference.format("Core", "Core"))
        self.write(f"{s}/App/App.csproj", reference.format("Core", "Core"))
        self.write(f"{s}/App.Tests/App.Tests.csproj", reference.format("App", "App"))
        self.commit("an app that references a core, each with its test project")
        self.git("checkout", "-q", "-B", "branch")
        self.write(f"{s}/App/App.csproj", reference.format("Core", "Core") + "<!-- branch -->\n")
        self.commit("branch changes the app project")
        self.git("checkout", "-q", "main")
        self.write(f"{s}/Core/Core.csproj", "<Project><!-- main --></Project>\n")
        self.commit("main changes the core project")
        self.git("checkout", "-q", "branch")
        result = compare(self.root, "main", self.RULES)
        self.assertEqual(result["branch"]["dotnet"], [f"{s}/App.Tests/App.Tests.csproj"])
        self.assertEqual(result["moved"]["dotnet"], [f"{s}/Core.Tests/Core.Tests.csproj"])
        self.assertIn(f"{s}/Core/Core.csproj", result["overlap"])

    def test_a_fixture_one_side_changes_and_code_the_other_changes_overlap_through_the_recorded_inputs(self):
        s = SOLUTION_ROOT
        fixture = "tests/fixtures/greeting.json"
        tests = f"{s}/Hosts.Tests/Hosts.Tests.csproj"
        rules = {**self.RULES, "dotnet_inputs": {fixture: [tests]}}
        self.write(fixture, "{}\n")
        self.commit("main adds the fixture")
        self.git("checkout", "-q", "-B", "branch")
        self.write(f"{s}/Hosts/Program.cs", "changed\n")
        self.commit("branch changes the hosts code")
        self.git("checkout", "-q", "main")
        self.write(fixture, '{"a": 1}\n')
        self.commit("main changes the fixture")
        self.git("checkout", "-q", "branch")
        bare = compare(self.root, "main", self.RULES)
        self.assertNotIn("dotnet", bare["moved"])
        result = compare(self.root, "main", rules)
        self.assertEqual(result["moved"]["dotnet"], [tests])
        self.assertEqual(result["branch"]["dotnet"], [tests])
        self.assertEqual(result["overlap"], [tests])


class RecipeTest(unittest.TestCase):
    # spelled in two parts: a text that names a member whole is selected by a change to that member
    SHARED_STEP_MEMBER = "tests/test_engine_" + "step_problems.py"
    # the one test file that walks both the verify round and the landing route: the table names it under both steps
    VERIFY_AND_LAND_MEMBER = "tests/test_engine_" + "mechanical_fix.py"

    def setUp(self):
        self.justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        start = self.justfile.index("\ntest-touched:\n")
        end = self.justfile.find("\n\n", start + 1)
        self.recipe = self.justfile[start:end]

    def test_the_recipe_runs_the_dotnet_tests_a_change_touches(self):
        self.assertIn("--dotnet-tests", shlex.split(self.recipe.splitlines()[-1]))

    def test_the_testing_standard_names_the_online_only_list_file_the_recipe_passes(self):
        words = shlex.split(self.recipe.splitlines()[-1])
        files = [words[i + 1] for i, word in enumerate(words) if word == "--online-only-file"]
        self.assertTrue(files, "the recipe passes no --online-only-file")
        self.assertTrue([g for f in files for g in load_online_only(REPO_ROOT / f)], "the recipe's online-only list is empty")
        standard = (REPO_ROOT / "docs" / "standards" / "testing.md").read_text(encoding="utf-8")
        sections = [part for part in standard.split("\n### ") if part.lstrip("# ").startswith("P15.")]
        self.assertEqual(len(sections), 1, "the testing standard has no single P15 section")
        section = sections[0]
        self.assertIn("--online-only-file", section)
        self.assertIn("Agent Workflow Tests", section)
        for file in files:
            self.assertIn(file, section)

    def test_the_recipe_selects_the_claims_tests_for_their_fixture(self):
        fixture = "tests/fixtures/forge-issue-dependencies.json"
        project = "dotnet/Claims.Tests/Claims.Tests.csproj"
        words = shlex.split(self.recipe.splitlines()[-1])
        self.assertEqual(words[words.index("--dotnet-input") + 1], f"{fixture}={project}")
        self.assertTrue((REPO_ROOT / fixture).is_file())
        self.assertTrue((REPO_ROOT / project).is_file())

    def test_the_recipe_pairs_the_lifecycle_guard_with_its_adversarial_table(self):
        guard = "home/common/claude-code/lifecycle_guard.py"
        table = "tests/test_claude_permission_guard.py"
        self.assertIn("python3 -m agent_tools.delivery.touched_tests", self.recipe)
        self.assertIn(f"--pair {guard}={table}", self.recipe)
        self.assertIn("--source-root python", self.recipe)
        self.assertTrue((REPO_ROOT / guard).is_file())
        self.assertTrue((REPO_ROOT / table).is_file())

    def test_the_recipe_scopes_a_justfile_or_command_row_change_to_what_it_uses(self):
        words = shlex.split(self.recipe.splitlines()[-1])
        self.assertIn("justfile", [words[i + 1] for i, w in enumerate(words) if w == "--recipes"])
        self.assertIn("lib/agent-tools.nix",
                      [words[i + 1] for i, w in enumerate(words) if w == "--rows"])

    def test_the_recipe_builds_the_host_when_a_build_input_changes(self):
        self.assertIn("--build-command 'just build'", self.recipe)
        self.assertIn("--build-when '*.nix'", self.recipe)
        self.assertIn("--build-when flake.lock", self.recipe)
        self.assertIn("build target_host=hostname", self.justfile)

    def test_the_recipe_gives_a_fresh_dotnet_build_to_the_on_dotnet_members(self):
        words = shlex.split(self.recipe.splitlines()[-1])
        self.assertEqual(words[words.index("--member-env") + 1],
                         "tests/test_*_on_dotnet.py=AGENT_TOOLS_DOTNET={{dotnet_build}}")
        self.assertNotIn("--env-after-build", words)
        self.assertRegex(self.justfile, r"\ndotnet_build := .* ' agent-tools-dotnet-build'\n")
        self.assertNotIn("{{dotnet_env}}", self.recipe)

    def test_the_recipe_runs_the_guard_test_with_the_variables_a_fresh_build_gives(self):
        guard_test = "tests/test_claude_permission_guard.py"
        self.assertIn(f"--env-from '{guard_test}=just claude-guard-test-env'", self.recipe)
        start = self.justfile.index("\nclaude-guard-test-env:\n")
        helper = self.justfile[start:self.justfile.find("\n\n", start + 1)]
        for variable in ("CLAUDE_SETTINGS_PATH", "CLAUDE_GUARD_BASE_POLICY_PATH"):
            self.assertIn(variable, helper)
            self.assertIn(variable, (REPO_ROOT / guard_test).read_text(encoding="utf-8"))

    def test_the_helper_comment_stays_within_the_comment_length_rule(self):
        data = self.justfile.encode("utf-8")
        snapshot = Snapshot("HEAD", {}, contents={"justfile": data})
        length = next(e for e in comment_lint.enforcers(None) if e.rule == comment_lint.LENGTH_RULE)
        recipe_line = self.justfile[:self.justfile.index("\nclaude-guard-test-env:\n")].count("\n") + 1
        self.assertNotIn(recipe_line, [v.line for v in length.find(snapshot)])

    def test_the_helper_prints_the_settings_and_the_base_policy_under_their_own_names(self):
        store = "/nix/store/h1-"
        listing = [f"{store}other", f"{store}claude-code-settings.json",
                   f"{store}claude-bash-lifecycle-guard-base-policy.json"]
        with tempfile.TemporaryDirectory() as scratch:
            bin_dir = Path(scratch) / "bin"
            bin_dir.mkdir()
            fake = bin_dir / "nix-store"
            fake.write_text("#!/bin/sh\ncat <<'EOF'\n" + "\n".join(listing) + "\nEOF\n",
                            encoding="utf-8")
            fake.chmod(0o755)
            path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
            with mock.patch.dict(os.environ, {"PATH": path}):
                code, out = default_capture(
                    ["just", "--justfile", str(REPO_ROOT / "justfile"),
                     "--working-directory", scratch, "claude-guard-test-env"], Path(scratch))
        self.assertEqual(code, 0)
        self.assertEqual(parse_assignments(out),
                         {"CLAUDE_SETTINGS_PATH": listing[1],
                          "CLAUDE_GUARD_BASE_POLICY_PATH": listing[2]})

    def recipe_words(self) -> list[str]:
        return shlex.split(self.recipe.splitlines()[-1])

    def recipe_values(self, flag: str) -> list[str]:
        words = self.recipe_words()
        return [words[i + 1] for i, w in enumerate(words) if w == flag]

    def recipe_table_path(self) -> Path:
        return REPO_ROOT / DELIVERY / "step_covers.json"

    def chosen_by_the_recipe(self, changed: list[str], changed_names: dict | None = None) -> tuple[dict, list[str]]:
        """The `selection` result the recipe's rules give `changed` (with the names each changed path edits), and the suite's members."""
        pairs, covers = {}, {}
        for flag, table in (("--pair", pairs), ("--cover", covers)):
            for value in self.recipe_values(flag):
                source, member = value.split("=", 1)
                table.setdefault(source, []).append(member)
        paths = self.recipe_values("--cover-table")
        cover_table = json.loads((REPO_ROOT / paths[0]).read_text(encoding="utf-8")) if paths else None
        members = suite_members(self.justfile, REPO_ROOT)
        chosen = selection(
            changed, members,
            lambda path: (REPO_ROOT / path).read_text(encoding="utf-8"),
            source_roots=self.recipe_values("--source-root"), pairs=pairs, covers=covers,
            cover_table=cover_table, build_globs=self.recipe_values("--build-when"),
            changed_names=changed_names or {})
        return chosen, members

    def selected_by_the_recipe(self, changed: list[str], online_only: bool = False) -> list[str]:
        """The members the recipe's rules pick for `changed`; `online_only` keeps the ones the local run leaves out."""
        chosen, members = self.chosen_by_the_recipe(changed)
        if online_only:
            return chosen["selected"]
        return budgeted_selection(chosen, members, self.recipe_online_only(), set(changed) & set(members),
                                  load_timings(TIMINGS_FILE))

    def recipe_online_only(self) -> list[str]:
        return [*self.recipe_values("--online-only"),
                *(g for f in self.recipe_values("--online-only-file")
                  for g in load_online_only(REPO_ROOT / f))]

    def engine_tests(self) -> set[str]:
        """The engine test members the recipe runs: the ones its online-only list does not leave out."""
        members = suite_members(self.justfile, REPO_ROOT)
        return {m for m in local_members(members, self.recipe_online_only())
                if fnmatch.fnmatchcase(m, "tests/test_engine_*.py")}

    def step_members(self, *steps: str) -> set[str]:
        table = json.loads(self.recipe_table_path().read_text(encoding="utf-8"))
        return {m for m in self.engine_tests() for step in steps
                if any(fnmatch.fnmatchcase(m, g) for g in table["steps"][step]["members"])}

    def test_a_land_procedure_selects_the_land_tests_and_not_the_verify_look_or_outline_ones(self):
        changed = [f"{DELIVERY}/procedures/land-attempt.json"]
        selected = set(self.selected_by_the_recipe(changed))
        # a member that lists the procedures directory reads the changed file whatever its step: it is near, not routed
        by_step = selected - set(self.chosen_by_the_recipe(changed)[0]["near"])
        land = self.step_members("land")
        self.assertGreater(len(land), 3)
        self.assertEqual(land - selected, set())
        self.assertEqual(by_step & self.step_members("verify", "outline")
                         - {self.SHARED_STEP_MEMBER, self.VERIFY_AND_LAND_MEMBER}, set())
        self.assertIn(self.VERIFY_AND_LAND_MEMBER, self.step_members("verify"))
        self.assertEqual((by_step & self.step_members("look")) - land, set())
        self.assertLess(selected & self.engine_tests(), self.engine_tests())

    def test_a_land_procedure_selects_the_land_members_of_a_table_whatever_the_files_are_called(self):
        """The routing the shipped table relies on, over a fixture: a test file renamed in the repository changes the
        table's globs, not this requirement (issue 1999, AC10)."""
        table = {"steps": {"land": {"sources": [f"{DELIVERY}/procedures/land-attempt.json"],
                                    "members": ["tests/test_engine_land_*.py", "tests/test_engine_look_land*.py"]},
                           "verify": {"sources": [f"{DELIVERY}/procedures/verify.json"],
                                      "members": ["tests/test_engine_verify_*.py"]}},
                 "catch_all": {"sources": ["hosts/*"], "members": ["tests/test_engine_everything.py"]}}
        members = ["tests/test_engine_land_a.py", "tests/test_engine_look_land_b.py", "tests/test_engine_look_c.py",
                   "tests/test_engine_verify_d.py", "tests/test_engine_everything.py"]

        chosen = selection([f"{DELIVERY}/procedures/land-attempt.json"], members, lambda path: "",
                           cover_table=table)["selected"]

        self.assertEqual(sorted(chosen), ["tests/test_engine_land_a.py", "tests/test_engine_look_land_b.py"])

    def test_the_engine_core_and_a_new_engine_file_select_every_engine_test(self):
        engine_tests = self.engine_tests()
        self.assertGreater(len(engine_tests), 50)
        for changed in (f"{DELIVERY}/engine_core.py", f"{DELIVERY}/engine_brand_new.py"):
            with self.subTest(changed=changed):
                self.assertEqual(engine_tests - set(self.selected_by_the_recipe([changed])), set())

    def test_a_setup_procedure_selects_the_stubbed_run_that_walks_the_setup_transitions(self):
        selected = self.selected_by_the_recipe([f"{DELIVERY}/procedures/setup.json"], online_only=True)
        self.assertIn("tests/test_engine_" + "stubbed_run_on_dotnet.py", selected)

    def test_a_change_to_any_shipped_reply_schema_selects_the_test_that_checks_every_schema_for_problems(self):
        # a named step match bypasses the catch-all, so each step that owns a reply schema names the test itself
        schemas = sorted((REPO_ROOT / DELIVERY / "procedures").glob("*.reply.json"))
        self.assertGreater(len(schemas), 20)
        for schema in schemas:
            with self.subTest(schema=schema.name):
                self.assertIn(self.SHARED_STEP_MEMBER,
                              self.selected_by_the_recipe([schema.relative_to(REPO_ROOT).as_posix()], online_only=True))

    def test_every_engine_module_is_named_by_a_step_or_the_catch_all_of_the_table(self):
        table = json.loads(self.recipe_table_path().read_text(encoding="utf-8"))
        caps = importlib.import_module("agent_tools.delivery.size_caps")
        modules = [p.relative_to(REPO_ROOT).as_posix()
                   for p in caps.engine_modules(REPO_ROOT / DELIVERY)]
        self.assertIn(f"{DELIVERY}/procedure_terms.py", modules)
        groups = [*table["steps"].values(), table["catch_all"]]
        for module in modules:
            with self.subTest(module=module):
                self.assertTrue(any(fnmatch.fnmatchcase(module, source)
                                    for group in groups for source in group["sources"]))

    def test_a_change_to_the_step_table_selects_the_tests_of_the_selector(self):
        self.assertIn("tests/test_touched_tests.py",
                      self.selected_by_the_recipe([f"{DELIVERY}/step_covers.json"], online_only=True))

    def test_the_step_rules_live_in_a_table_next_to_the_suite_patterns_not_in_the_recipe(self):
        covered = [v for v in self.recipe_values("--cover")
                   if fnmatch.fnmatchcase(v.split("=", 1)[1], "tests/test_engine_*.py")
                   or fnmatch.fnmatchcase("tests/test_engine_*.py", v.split("=", 1)[1])]
        self.assertEqual(covered, [])
        paths = self.recipe_values("--cover-table")
        self.assertEqual(len(paths), 1)
        self.assertTrue((REPO_ROOT / paths[0]).is_file())
        self.assertEqual((REPO_ROOT / paths[0]).parent, REPO_ROOT / DELIVERY)
        self.assertTrue((REPO_ROOT / DELIVERY / "suite_patterns.py").is_file())

    def test_a_step_table_glob_that_matches_no_file_is_reported_not_failed(self):
        table = json.loads(self.recipe_table_path().read_text(encoding="utf-8"))
        tests = [p.relative_to(REPO_ROOT).as_posix() for p in (REPO_ROOT / "tests").rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts]
        tracked = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True,
                                 text=True, check=True).stdout.splitlines()
        existing = sorted(set(tracked) | set(tests))
        groups = [*table["steps"].values(), table["catch_all"]]
        globs = dict.fromkeys(g for group in groups for kind in ("sources", "members") for g in group[kind])
        found = {g for g in globs if any(fnmatch.fnmatchcase(p, g) for p in existing)}
        reported = unmatched_globs(table, existing)
        self.assertEqual(reported, [g for g in globs if g not in found])

    def test_a_diff_to_any_engine_tier_member_does_not_select_this_file(self):
        for member in sorted(self.engine_tests()):
            with self.subTest(member=member):
                self.assertNotIn("tests/test_touched_tests.py", self.selected_by_the_recipe([member]))

    def test_a_change_to_a_step_coverage_member_or_a_procedure_selects_the_check_that_every_step_is_judged(self):
        judged = "tests/test_step_coverage_judged.py"
        for changed in ("tests/test_engine_" + "land_conflict_review.py", "tests/engine_step_coverage.py",
                        f"{DELIVERY}/procedures/land-attempt.json"):
            with self.subTest(changed=changed):
                self.assertIn(judged, self.selected_by_the_recipe([changed]))

    def test_a_change_to_the_shared_scenario_selects_the_test_of_the_run_helper_guard(self):
        self.assertIn("tests/test_stubbed_run_guard.py",
                      self.selected_by_the_recipe(["tests/engine_stubbed_scenario.py"]))

    def test_a_change_under_the_dotnet_solution_runs_the_online_only_tools_path_test_within_the_budget_and_a_build_input_leaves_it_out(self):
        member = "tests/test_dotnet_tools_path.py"
        changed = [f"{SOLUTION_ROOT}/AgentTools.slnx"]
        members = suite_members(self.justfile, REPO_ROOT)
        def read(path):
            return (REPO_ROOT / path).read_text(encoding="utf-8")
        self.assertIn(member, members)
        self.assertIn(member, selection(changed, members, read, source_roots=["python"])["selected"])
        self.assertIn(member, self.selected_by_the_recipe(changed))
        self.assertNotIn(member, self.selected_by_the_recipe(["flake.lock"]))

    def test_a_change_to_the_solution_copy_helper_selects_the_fast_copy_tests(self):
        helper = "tests/dotnet_solution_copy.py"
        copy_tests = "tests/test_dotnet_solution_copy.py"
        self.assertIn(copy_tests, suite_members(self.justfile, REPO_ROOT))
        self.assertIn(copy_tests, self.selected_by_the_recipe([helper]))
        self.assertNotIn("tests/test_dotnet_tools_path.py", self.selected_by_the_recipe([helper]))

    def test_this_test_is_a_suite_member(self):
        self.assertIn("tests/test_touched_tests.py", suite_members(self.justfile, REPO_ROOT))


if __name__ == "__main__":
    unittest.main()
