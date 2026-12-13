"""The builder procedures tell a session to run its test files through the project's declared
`test-files` command (issue 2087): one call, the identical call again on exit 75, never unittest
over several files in one process. The contract declares that command and the justfile defines it."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.project_contract import resolve_project

TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parents[1]
PROCEDURES = REPO_ROOT / "python/agent_tools/delivery/procedures"
BUILDER_PROCEDURES = ("direct-implement", "outline-slice", "direct-fix-lite", "direct-fix-full",
                      "direct-fix-escalated", "verify-fix", "outline-together")


def read(name: str) -> str:
    return (PROCEDURES / f"{name}.md").read_text(encoding="utf-8")


class ProcedureTestCommand(unittest.TestCase):
    def test_verify_fix_keeps_one_rule_for_a_failing_file_and_one_for_touched_cases(self):
        text = read("verify-fix")
        self.assertRegex(text, r"(?is)the test files and members the paragraph above names run as it says, a test file in full\. Besides them, run the cases your change touches")

    def test_each_builder_procedure_names_the_test_files_command_and_forbids_serial_unittest(self):
        naming_test_files = {path.stem for path in PROCEDURES.glob("*.md") if "test-files" in path.read_text(encoding="utf-8")}
        self.assertEqual(set(BUILDER_PROCEDURES), naming_test_files, "BUILDER_PROCEDURES is not the procedures that name test-files")
        for name in BUILDER_PROCEDURES:
            text = read(name)
            with self.subTest(procedure=name):
                self.assertIn("`test-files`", text, "does not name the test-files command")
                self.assertRegex(text, r"(?is)run the cases your change touches, named as file::Class or file::Class\.method, with the project's declared `test-files` command.{0,200}all of them in one call with a Bash timeout of at least 15 minutes, and the whole file only when your change is to that file's own fixtures \(module or class setup, shared helpers\)",
                                 "does not tell the session to run the cases its change touches in one test-files call, a whole file only for its own fixtures")
                self.assertNotRegex(text, r"(?i)run your \.py and \.sh test files", "the unqualified whole-file clause survives")
                self.assertRegex(text, r"(?i)any other test file.{0,80}with its own project's runner.{0,80}`test-files` accepts only \.py and \.sh files",
                                 "does not send other test kinds to their own runner")
                self.assertNotRegex(text, r"(?i)never (use|run) [^.]*`test-files`", "forbids the test-files command")
                self.assertRegex(text, r"(?s)exit 75.{0,200}no-slot line.{0,300}identical call",
                                 "does not say to rerun the identical call on exit 75 with the no-slot line")
                self.assertRegex(text, r"(?i)never run several test files in one process with python3 -m unittest",
                                 "does not forbid unittest over several files in one process")

    def test_the_contract_declares_test_files(self):
        manifest_dir = REPO_ROOT / "home/common/agent-skills"
        with mock.patch.dict(os.environ, {"AGENT_PLATFORM_ROOT": str(manifest_dir)}):
            commands = resolve_project.resolve(str(REPO_ROOT))["bindings"]["commands"]
        self.assertIn("test-files", commands)
        self.assertEqual(commands["test-files"]["argv"], ["just", "test-files"])
        justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"^test-files \+files:$", justfile, re.M), "the justfile has no test-files recipe")


OWN_TEST_BRIEFS = ("direct-implement", "outline-slice", "direct-fix-lite", "direct-fix-full", "direct-fix-escalated",
                   "outline-together")
FAILED_MEMBER_BRIEFS = {"verify-fix": "the problems", "land-ci-fix": "the failed jobs' logs"}


class BuilderRunsOnlyItsOwnTests(unittest.TestCase):
    """Issues 2120 and 2131: a builder runs the test cases it wrote or changed, once; the touched set is the checks step's."""

    def test_builder_briefs_run_their_changed_cases_with_changed_since_and_record_whole_file_reasons(self):
        for name in OWN_TEST_BRIEFS:
            text = read(name)
            with self.subTest(procedure=name):
                self.assertRegex(text, r"(?i)run only the test cases you wrote or changed in this session, once for each piece, after that piece's last edit and before its commit, with `test-files --changed-since <start_head>`",
                                 "does not name the session's own test cases as the only ones to run, once for each piece, with --changed-since")
                self.assertRegex(text, r"(?i)start_head[^.]{0,40}HEAD you read before your first edit",
                                 "does not say that start_head is the HEAD read before the first edit")
                self.assertRegex(text, r"(?i)named as file::Class or file::Class\.method",
                                 "does not allow cases named as file::Class or file::Class.method")
                self.assertRegex(text, r"(?i)`suite-runner: whole` line, copy (that|its) file and (its )?reason into (your result's|the result's) notes",
                                 "does not put the whole-file reason in the result")
                self.assertRegex(text, r"(?i)the wider touched set and the whole touched files are the checks step's job.{0,60}never run them",
                                 "does not leave the touched set and the whole touched files to the checks step")
                self.assertNotRegex(text, r"(?i)run only the test files you wrote", "the file-grain wording survives")

    def test_red_and_removal_runs_stay_exceptions_to_the_run_once_rule(self):
        for name in ("direct-implement", "outline-slice", "outline-together"):
            text = read(name)
            with self.subTest(procedure=name):
                self.assertRegex(text, r"(?i)apart from the red run and the removal runs above( \(builder only\))?, run only the test cases you wrote",
                                 "the run-once rule does not except the red run and the removal runs")
                self.assertNotRegex(text, r"(?i)run the targeted tests", "a second 'run once' rule survives beside the own-test-files rule")

    def test_outline_slice_run_once_rule_excepts_the_proving_test_run_of_an_existing_change(self):
        for name in ("outline-slice", "outline-together"):
            text = read(name)
            with self.subTest(procedure=name):
                self.assertRegex(text, r"(?i)when (the|a) slice's change already exists on the branch, run its proving test",
                                 "the already-exists bullet that requires the proving-test run is gone")
                rule = next(line for line in text.splitlines() if re.search(r"(?i)apart from the red run", line))
                self.assertRegex(rule, r"(?i)proving test[^.]*already exists",
                                 "the run-once rule does not except the proving-test run of a change that already exists")

    def test_failed_member_briefs_name_the_failed_members_of_their_input_as_the_only_ones_to_run(self):
        for name, source in FAILED_MEMBER_BRIEFS.items():
            with self.subTest(procedure=name):
                self.assertRegex(read(name), r"(?i)run only the failed members " + re.escape(source) + r" names?, once each",
                                 "does not name the failed members of its input as the only ones to run, once")

    def test_no_procedure_prompt_tells_a_session_to_run_the_tests_covering_its_changed_files(self):
        for path in sorted(PROCEDURES.glob("*.md")):
            for sentence in re.split(r"(?<=[.:])\s+", path.read_text(encoding="utf-8")):
                if re.search(r"(?i)tests? covering the files (you|it) changed", sentence):
                    with self.subTest(procedure=path.stem, sentence=sentence[:80]):
                        self.assertRegex(sentence, r"(?i)\b(never|do not)\b[^;]*\b(run|runs|running)\b[^;]*tests? covering the files (you|it) changed",
                                         "tells the session to run the tests covering the files it changed")


class CiFixRerunBrief(unittest.TestCase):
    """Issue 2166: the CI fix brief is reached after a refused or spent rerun as well as straight from a red read, so it
    tells the session to read the runs' attempts and never says the program already reran."""

    def test_the_brief_reads_the_attempts_of_the_runs_instead_of_claiming_a_rerun(self):
        text = read("land-ci-fix")
        self.assertNotRegex(text, r"(?i)has already rerun, once", "claims the program already reran the failure")
        self.assertRegex(text, r"--json databaseId,workflowName,conclusion,attempt",
                         "does not list the attempt of each run of the head")
        self.assertRegex(text, r"(?i)attempt is above 1 was rerun already", "does not say what an attempt above 1 means")


if __name__ == "__main__":
    unittest.main()
