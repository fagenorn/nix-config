"""verified-tree run: a command that passed at a tree is not run again at that tree.

Each test drives `python -m agent_tools.verification.verified_tree run` in a throwaway git
repository, in a project with no `verification_before_pull_request` binding, through the
fixture `tests.test_verified_tree.RunCase` builds.
Run: just agent-workflow-tests
"""
import copy
import json
import os
from pathlib import Path
import threading
import unittest
from unittest import mock

from tests import test_verified_tree as base

TIER = "integration"


class SameTreeSkipTest(base.RunCase):
    def ledger_path(self):
        git_dir = self.git("rev-parse", "--absolute-git-dir", cwd=self.worktree)
        return Path(git_dir) / "verified-tree-passes.json"

    def run_stubbed(self, mutate=None, environ=None, during=None):
        """`verified_tree.run` over the worktree with every command stubbed to pass.

        `mutate(snapshot)` changes the resolved contract before it is read, as another command or
        contract would, while the tree and the stored ledger stay as they are. Returns the answer
        and the (id, argv) of each command the stub was asked to run; `environ` is set around the run
        and `during()` is called as each command runs."""
        real = base.verified_tree._resolved
        calls = []

        def resolved(root):
            snapshot = copy.deepcopy(real(root))
            if mutate is not None:
                mutate(snapshot)
            return snapshot

        def passes(verification_id, command, changed, root):
            calls.append((verification_id, list(command["argv"])))
            if during is not None:
                during()
            return {"id": verification_id, "status": "pass", "exit": 0, "summary": "passed"}

        with mock.patch.dict(os.environ, {**self.env, **(environ or {})}, clear=True), \
                mock.patch.object(base.verified_tree, "_resolved", resolved), \
                mock.patch.object(base.verified_tree, "_run_command", passes):
            code, answer = base.verified_tree.run(self.worktree)
        self.assertEqual(code, 0, answer)
        return answer, calls

    def passed_once(self, **declare):
        self.declare({"lint": "", "test": ""}, **declare)
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["pass", "pass"])
        return first

    def test_a_second_run_at_the_same_tree_runs_nothing_and_names_the_earlier_run(self):
        first = self.passed_once()
        logged = self.logged()
        second = self.answer(self.run_verified())
        self.assertEqual(second["verdict"], "passed")
        self.assertEqual([(r["id"], r["status"]) for r in second["results"]],
                         [("lint", "skipped"), ("test", "skipped")])
        for result in second["results"]:
            self.assertIn(first["head"], result["reason"])
            self.assertEqual(result["summary"], result["reason"])
        self.assertEqual(self.logged(), logged)
        record = json.loads(base.verified_tree.record_path(self.worktree).read_text())
        self.assertEqual((record["tree"], record["verification"]), (first["tree"], ["lint", "test"]))

    def test_a_new_commit_with_the_same_tree_is_skipped_and_names_the_head_that_passed(self):
        first = self.passed_once()
        self.git("commit", "-q", "--allow-empty", "-m", "same tree", cwd=self.worktree)
        second = self.answer(self.run_verified())
        self.assertNotEqual(second["head"], first["head"])
        self.assertEqual(second["tree"], first["tree"])
        self.assertEqual([r["status"] for r in second["results"]], ["skipped", "skipped"])
        self.assertIn(first["head"], second["results"][0]["reason"])
        self.assertEqual(len(self.logged()), 2)

    def test_a_different_tree_runs_every_command(self):
        first = self.passed_once()
        (self.worktree / "more.txt").write_text("more\n")
        self.git("add", "-A", cwd=self.worktree)
        self.git("commit", "-q", "-m", "another tree", cwd=self.worktree)
        second = self.answer(self.run_verified())
        self.assertNotEqual(second["tree"], first["tree"])
        self.assertEqual([r["status"] for r in second["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), 4)

    def test_the_same_resolved_inputs_are_skipped_in_process_too(self):
        self.declare({"lint": "", "test": ""})
        self.run_stubbed()
        answer, calls = self.run_stubbed()
        self.assertEqual(calls, [])
        self.assertEqual([r["status"] for r in answer["results"]], ["skipped", "skipped"])

    def test_a_pass_is_not_stored_while_a_test_selection_variable_is_set(self):
        self.declare({"lint": "", "test": ""})
        for name, value in (("SUITE_RUNNER_SHARD", "1/4"), ("SUITE_RUNNER_PART", "1/2"),
                            ("PYTEST_ADDOPTS", "-k one"),
                            ("SUITE_RUNNER_MEMBER_ENV", "*=MISSING_TOOL=false")):
            with self.subTest(name):
                self.ledger_path().unlink(missing_ok=True)
                answer, calls = self.run_stubbed(environ={name: value})
                self.assertEqual([call[0] for call in calls], ["lint", "test"])
                self.assertEqual(answer["verdict"], "passed")
                self.assertIn(name, answer["pass_not_stored"])
                self.assertEqual(base.verified_tree._read_passes(self.ledger_path()), [])
                answer, calls = self.run_stubbed()
                self.assertEqual([call[0] for call in calls], ["lint", "test"])
                self.assertNotIn("pass_not_stored", answer)

    def test_a_stored_pass_does_not_skip_a_run_that_sets_a_test_selection_variable(self):
        self.declare({"lint": "", "test": ""})
        self.run_stubbed()
        answer, calls = self.run_stubbed(environ={"PYTEST_ADDOPTS": "--strict-markers"})
        self.assertEqual([call[0] for call in calls], ["lint", "test"])
        self.assertEqual([r["status"] for r in answer["results"]], ["pass", "pass"])

    def test_a_selection_run_records_no_pass_for_the_before_pull_request_skips(self):
        self.declare({"lint": "", "test": ""}, before=["lint", "test"])
        self.env["SUITE_RUNNER_SHARD"] = "1/4"
        first = self.answer(self.run_verified())
        self.assertEqual(first["verdict"], "passed")
        self.assertIn("SUITE_RUNNER_SHARD", first["pass_not_stored"])
        self.assertFalse(base.verified_tree.record_path(self.worktree).exists())
        self.assertFalse(base.verified_tree.run_record_path(self.worktree).exists())
        (self.repo / "main.txt").write_text("main\n")
        self.commit_all("main change")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("merge", "-q", "--no-edit", "origin/main", cwd=self.worktree)
        del self.env["SUITE_RUNNER_SHARD"]
        logged = len(self.logged())
        second = self.answer(self.run_verified())
        self.assertNotIn("synced_since", second)
        self.assertEqual([r["status"] for r in second["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), logged + 2)

    def test_a_variable_that_selects_no_tests_does_not_withhold_the_pass(self):
        self.declare({"lint": "", "test": ""})
        answer, _ = self.run_stubbed(environ={"SUITE_RUNNER_JOBS": "2", "SUITE_RUNNER_SHARD": ""})
        self.assertNotIn("pass_not_stored", answer)
        _, calls = self.run_stubbed()
        self.assertEqual(calls, [])

    def reading(self, *globs):
        """The contract change of a project whose commands read their tests from the files `globs` match."""
        def mutate(snapshot):
            snapshot["bindings"]["workflow"]["tests"] = {"paths": list(globs), "run": "test",
                                                         "results": {"file": ".test-proof/results.json"}}
        return mutate

    def reads_tests(self, snapshot):
        self.reading("tests/test_*.py")(snapshot)

    def ignore(self, pattern):
        (self.worktree / ".gitignore").write_text(f"{pattern}\n")
        self.git("add", ".gitignore", cwd=self.worktree)
        self.git("commit", "-q", "-m", "ignore", cwd=self.worktree)

    def add_submodule(self, path):
        """A submodule at `path` of the worktree whose own `.gitignore` ignores `test_local.py`."""
        library = self.scratch / "library"
        library.mkdir()
        self.git("init", "-q", "-b", "main", cwd=library)
        self.git("config", "commit.gpgsign", "false", cwd=library)
        (library / "one.txt").write_text("one\n")
        (library / ".gitignore").write_text("test_local.py\n")
        self.git("add", "-A", cwd=library)
        self.git("commit", "-q", "-m", "library", cwd=library)
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), path,
                 cwd=self.worktree)
        self.git("commit", "-q", "-m", "add the submodule", cwd=self.worktree)

    def assert_run_twice_and_stored_nothing(self, mutate=None):
        for _ in range(2):
            answer, calls = self.run_stubbed(mutate or self.reads_tests)
            self.assertEqual([call[0] for call in calls], ["lint", "test"])
            self.assertEqual(answer["verdict"], "passed")
        self.assertEqual(base.verified_tree._read_passes(self.ledger_path()), [])

    def test_a_pass_is_not_stored_while_an_ignored_file_sits_under_a_test_path(self):
        self.declare({"lint": "", "test": ""})
        self.ignore("tests/test_hidden.py")
        (self.worktree / "tests").mkdir(exist_ok=True)
        (self.worktree / "tests" / "test_hidden.py").write_text("\n")
        self.assert_run_twice_and_stored_nothing()
        (self.worktree / "tests" / "test_hidden.py").unlink()
        self.run_stubbed(self.reads_tests)
        _, calls = self.run_stubbed(self.reads_tests)
        self.assertEqual(calls, [])

    def test_an_ignored_file_outside_every_test_path_does_not_withhold_the_pass(self):
        self.declare({"lint": "", "test": ""})
        self.ignore("scratch.out")
        (self.worktree / "scratch.out").write_text("x\n")
        self.run_stubbed(self.reads_tests)
        _, calls = self.run_stubbed(self.reads_tests)
        self.assertEqual(calls, [])

    def test_a_pass_is_not_stored_when_the_configuration_hides_an_untracked_test(self):
        self.declare({"lint": "", "test": ""})
        self.git("config", "status.showUntrackedFiles", "no", cwd=self.worktree)
        (self.worktree / "tests").mkdir(exist_ok=True)
        (self.worktree / "tests" / "test_new.py").write_text("\n")
        self.assertEqual(self.git("status", "--porcelain", cwd=self.worktree), "")
        self.assert_run_twice_and_stored_nothing()

    def test_a_pass_is_not_stored_while_a_submodule_is_dirty(self):
        self.declare({"lint": "", "test": ""})
        self.add_submodule("vendor")
        self.git("config", "diff.ignoreSubmodules", "all", cwd=self.worktree)
        (self.worktree / "vendor" / "one.txt").write_text("edited\n")
        self.assertEqual(self.git("status", "--porcelain", cwd=self.worktree), "")
        self.assert_run_twice_and_stored_nothing()

    def test_a_pass_is_not_stored_while_an_ignored_test_sits_inside_a_submodule(self):
        self.declare({"lint": "", "test": ""})
        self.add_submodule("tests/vendor")
        (self.worktree / "tests" / "vendor" / "test_local.py").write_text("\n")
        self.assertEqual(self.git("status", "--porcelain", cwd=self.worktree), "")
        self.assert_run_twice_and_stored_nothing(self.reading("tests/*/test_*.py"))

    def test_a_directory_named_like_a_pathspec_is_scanned_as_spelled(self):
        self.declare({"lint": "", "test": ""})
        self.ignore("test_hidden.py")
        (self.worktree / ":(literal)spec").mkdir()
        (self.worktree / ":(literal)spec" / "test_hidden.py").write_text("\n")
        self.assert_run_twice_and_stored_nothing(self.reading(":(literal)spec/test_*.py"))

    def test_a_pass_stored_before_an_ignored_test_appeared_is_not_reused(self):
        self.declare({"lint": "", "test": ""})
        self.ignore("tests/test_hidden.py")
        self.run_stubbed(self.reads_tests)
        (self.worktree / "tests").mkdir(exist_ok=True)
        (self.worktree / "tests" / "test_hidden.py").write_text("\n")
        _, calls = self.run_stubbed(self.reads_tests)
        self.assertEqual([call[0] for call in calls], ["lint", "test"])

    def test_a_pass_is_not_stored_when_a_command_removes_the_ignored_test_it_ran_with(self):
        self.declare({"lint": "", "test": ""})
        self.ignore("tests/test_hidden.py")
        hidden = self.worktree / "tests" / "test_hidden.py"
        hidden.parent.mkdir(exist_ok=True)
        hidden.write_text("\n")
        self.run_stubbed(self.reads_tests, during=lambda: hidden.unlink(missing_ok=True))
        _, calls = self.run_stubbed(self.reads_tests)
        self.assertEqual([call[0] for call in calls], ["lint", "test"])

    def test_the_pre_pull_request_record_is_not_written_while_an_ignored_test_exists(self):
        self.declare({"lint": "", "test": ""}, before=["lint", "test"])
        self.ignore("tests/test_hidden.py")
        (self.worktree / "tests").mkdir(exist_ok=True)
        (self.worktree / "tests" / "test_hidden.py").write_text("\n")
        for _ in range(2):
            answer, calls = self.run_stubbed(self.reads_tests)
            self.assertEqual([call[0] for call in calls], ["lint", "test"])
            self.assertNotIn("synced_since", answer)
        self.assertIsNone(self.recorded())
        self.assertFalse(base.verified_tree.run_record_path(self.worktree).exists())

    def flaking(self, name, failed):
        """A `_run_command` stub: `name` fails once outside the diff, naming `failed`, then passes."""
        ran = []

        def stub(verification_id, command, changed, root):
            ran.append(verification_id)
            if (verification_id, ran.count(verification_id)) == (name, 1):
                return {"id": name, "status": "fail", "exit": 1, "summary": "flaked", "named": [],
                        "outside_diff": True, "failed": list(failed)}
            return {"id": verification_id, "status": "pass", "exit": 0, "summary": "passed"}

        return ran, stub

    def run_flaking(self, stub):
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(base.verified_tree, "_run_command", stub):
            code, answer = base.verified_tree.run(self.worktree)
        self.assertEqual((code, answer["verdict"]), (0, "passed"))
        return answer

    def last_results(self):
        document = json.loads(base.verified_tree.last_path(self.worktree).read_text())
        return {entry["id"]: entry for entry in document["results"]}

    def test_a_flaky_command_that_names_no_member_writes_the_pre_pull_request_record_naming_its_id(self):
        self.declare({"lint": "", "test": ""}, before=["lint", "test"])
        ran, flaky = self.flaking("lint", [])
        answer = self.run_flaking(flaky)
        self.assertEqual(ran, ["lint", "test", "lint"])
        self.assertEqual(json.loads(self.recorded()),
                         {"schema": "verified-tree/v1", "tree": answer["tree"], "verification": ["lint", "test"]})
        self.assertTrue(base.verified_tree.run_record_path(self.worktree).exists())
        self.assertEqual(self.last_results()["lint"]["flaky_members"], ["lint"])
        passes = {entry["id"]: entry for entry in base.verified_tree._read_passes(self.ledger_path())}
        self.assertEqual(sorted(passes), ["lint", "test"])
        self.assertEqual(passes["lint"]["flaky_members"], ["lint"])
        self.assertNotIn("flaky_members", passes["test"])

    def test_a_test_that_passes_only_on_its_retry_leaves_one_covering_record_with_its_flaky_name(self):
        script = "deploy/ci/throwaway-postgres-interrupt.test.sh"
        self.declare({"lint": "", "test": ""}, before=["lint", "test"])
        ran, flaky = self.flaking("test", [script])
        answer = self.run_flaking(flaky)
        self.assertEqual(ran, ["lint", "test", "test"])
        self.assertEqual(self.last_results()["test"]["flaky_members"], [script])
        self.assertNotIn("flaky_members", self.last_results()["lint"])
        passes = {entry["id"]: entry for entry in base.verified_tree._read_passes(self.ledger_path())}
        self.assertEqual(sorted(passes), ["lint", "test"])
        self.assertEqual(passes["test"]["flaky_members"], [script])
        self.assertEqual(self.last_results()["test"]["status"], "pass")
        self.assertEqual(json.loads(self.recorded()),
                         {"schema": "verified-tree/v1", "tree": answer["tree"], "verification": ["lint", "test"]})
        run_record = base.verified_tree.run_record_path(self.worktree)
        self.assertTrue(run_record.exists())
        run_record.unlink()  # the run record's sync skip would answer first; this reads the ledger's pass
        second, calls = self.run_stubbed()
        self.assertEqual(calls, [])
        self.assertEqual([(r["id"], r["status"]) for r in second["results"]],
                         [("lint", "skipped"), ("test", "skipped")])
        self.assertNotIn("synced_since", second)
        self.assertEqual(second["results"][1]["flaky_members"], [script])
        self.assertNotIn("flaky_members", second["results"][0])

    def test_a_flaky_pass_whose_covering_record_is_gone_is_covered_again_by_the_next_run_and_stays_named(self):
        script = "deploy/ci/throwaway-postgres-interrupt.test.sh"
        self.declare({"lint": "", "test": ""}, before=["lint", "test"])
        _, flaky = self.flaking("test", [script])
        answer = self.run_flaking(flaky)
        record = base.verified_tree.record_path(self.worktree)
        record.unlink()
        self.assertFalse(base.verified_tree.covers(self.worktree))
        second, _ = self.run_stubbed()
        self.assertEqual(second["verdict"], "passed")
        self.assertTrue(base.verified_tree.covers(self.worktree))
        self.assertEqual(json.loads(record.read_text())["tree"], answer["tree"])
        self.assertEqual(self.last_results()["test"]["flaky_members"], [script])
        record.unlink()  # with the run record gone too, the ledger's pass stands in and last.json keeps the name
        base.verified_tree.run_record_path(self.worktree).unlink()
        third, calls = self.run_stubbed()
        self.assertEqual((calls, third["results"][1]["status"]), ([], "skipped"))
        self.assertTrue(base.verified_tree.covers(self.worktree))
        self.assertEqual(self.last_results()["test"]["flaky_members"], [script])
        self.assertEqual(self.last_results()["test"]["status"], "skipped")

    def test_a_different_command_runs_again_at_the_same_tree(self):
        self.declare({"lint": "", "test": ""})
        self.run_stubbed()

        def another_argument(snapshot):
            snapshot["bindings"]["commands"]["lint"]["argv"].append("--another")

        answer, calls = self.run_stubbed(another_argument)
        self.assertEqual([call[0] for call in calls], ["lint", "test"])
        self.assertEqual([r["status"] for r in answer["results"]], ["pass", "pass"])

    def test_the_same_command_in_another_directory_runs_again_at_the_same_tree(self):
        self.declare({"lint": "", "test": ""})
        self.run_stubbed()

        def another_directory(snapshot):
            command = snapshot["bindings"]["commands"]["test"]
            command["cwd"] = str(Path(command["cwd"]) / "elsewhere")

        _, calls = self.run_stubbed(another_directory)
        self.assertEqual([call[0] for call in calls], ["lint", "test"])

    def test_the_command_key_follows_the_argv_and_the_directory_under_the_root(self):
        tool = base.verified_tree
        root = self.worktree
        command = {"argv": ["just", "lint"], "cwd": str(root)}
        key = tool._command_key(root, command)
        self.assertEqual(key, {"argv": ["just", "lint"], "cwd": "."})
        self.assertNotEqual(key, tool._command_key(root, {**command, "argv": ["just", "test"]}))
        self.assertNotEqual(key, tool._command_key(root, {**command, "cwd": str(root / "sub")}))
        self.assertEqual(tool._command_key(root, {**command, "cwd": str(root / "sub")})["cwd"], "sub")

    def test_the_contract_digest_follows_the_commands_and_the_workflow(self):
        tool = base.verified_tree
        self.declare({"lint": "", "test": ""})
        with mock.patch.dict(os.environ, self.env):
            snapshot = tool._resolved(self.worktree)
        digest = tool._contract_digest(self.worktree, snapshot)
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(digest, tool._contract_digest(self.worktree, copy.deepcopy(snapshot)))
        another_command = copy.deepcopy(snapshot)
        another_command["bindings"]["commands"]["lint"]["argv"].append("--x")
        another_workflow = copy.deepcopy(snapshot)
        another_workflow["bindings"]["workflow"]["unrelated"] = "x"
        self.assertNotEqual(digest, tool._contract_digest(self.worktree, another_command))
        self.assertNotEqual(digest, tool._contract_digest(self.worktree, another_workflow))

    def test_a_different_contract_runs_again_at_the_same_tree(self):
        self.declare({"lint": "", "test": ""})
        self.run_stubbed()

        def another_command_declared(snapshot):
            snapshot["bindings"]["commands"]["other"] = {"argv": ["true"], "cwd": ".", "env": []}

        _, calls = self.run_stubbed(another_command_declared)
        self.assertEqual([call[0] for call in calls], ["lint", "test"])

        def another_workflow_member(snapshot):
            snapshot["bindings"]["workflow"]["unrelated"] = "x"

        _, calls = self.run_stubbed(another_workflow_member)
        self.assertEqual([call[0] for call in calls], ["lint", "test"])

    def test_a_declared_environment_variable_with_another_value_runs_again_at_the_same_tree(self):
        self.declare({"lint": "", "test": ""})

        def declares_target(snapshot):
            snapshot["bindings"]["commands"]["lint"]["env"] = ["TARGET"]

        _, calls = self.run_stubbed(declares_target, {"TARGET": "linux"})
        self.assertEqual([call[0] for call in calls], ["lint", "test"])
        _, calls = self.run_stubbed(declares_target, {"TARGET": "linux"})
        self.assertEqual(calls, [])
        _, calls = self.run_stubbed(declares_target, {"TARGET": "darwin"})
        self.assertIn("lint", [call[0] for call in calls])
        _, calls = self.run_stubbed(declares_target)
        self.assertIn("lint", [call[0] for call in calls])

    def test_more_passing_ids_than_the_ledger_cap_are_all_skipped_next_time(self):
        ids = {f"check{number:03d}": "" for number in range(base.verified_tree.MAX_PASSES + 1)}
        self.declare(ids)
        _, first = self.run_stubbed()
        self.assertEqual(len(first), len(ids))
        answer, again = self.run_stubbed()
        self.assertEqual(again, [])
        self.assertEqual({r["status"] for r in answer["results"]}, {"skipped"})

    def test_a_diff_dependent_pass_is_not_reused_when_the_merge_base_moved_and_the_tree_did_not(self):
        self.declare({"lint": "", "test": ""})
        (self.worktree / "notes.txt").write_text("docs only\n")
        self.git("add", "-A", cwd=self.worktree)
        self.git("commit", "-q", "-m", "docs only", cwd=self.worktree)
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["pass", "pass"])
        logged = self.logged()
        self.git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.worktree)
        second = self.answer(self.run_verified())
        self.assertEqual(second["tree"], first["tree"])
        self.assertEqual([r["status"] for r in second["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), len(logged) + 2)
        third = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in third["results"]], ["skipped", "skipped"])

    def test_a_pass_is_not_stored_when_the_merge_base_moves_while_the_commands_run(self):
        self.declare({"lint": "", "test": ""})
        (self.worktree / "notes.txt").write_text("docs only\n")
        self.git("add", "-A", cwd=self.worktree)
        self.git("commit", "-q", "-m", "docs only", cwd=self.worktree)
        before = self.git("rev-parse", "refs/remotes/origin/main", cwd=self.worktree)
        _, calls = self.run_stubbed(
            during=lambda: self.git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.worktree))
        self.assertEqual([call[0] for call in calls], ["lint", "test"])
        self.git("update-ref", "refs/remotes/origin/main", before, cwd=self.worktree)
        _, calls = self.run_stubbed()
        self.assertEqual([call[0] for call in calls], ["lint", "test"])

    def test_a_skipped_pass_is_run_again_when_the_merge_base_moves_while_another_command_runs(self):
        self.declare({"lint": "", "test": ""})
        (self.worktree / "notes.txt").write_text("docs only\n")
        self.git("add", "-A", cwd=self.worktree)
        self.git("commit", "-q", "-m", "docs only", cwd=self.worktree)
        before = self.git("rev-parse", "refs/remotes/origin/main", cwd=self.worktree)
        self.run_stubbed()
        ledger = self.ledger_path()
        document = json.loads(ledger.read_text())
        document["passes"] = [entry for entry in document["passes"] if entry["id"] != "lint"]
        ledger.write_text(json.dumps(document))
        answer, calls = self.run_stubbed(
            during=lambda: self.git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.worktree))
        self.assertEqual([call[0] for call in calls], ["lint", "test"])
        self.assertEqual([r["status"] for r in answer["results"]], ["pass", "pass"])
        self.git("update-ref", "refs/remotes/origin/main", before, cwd=self.worktree)

    def test_a_failure_outside_the_diff_whose_retry_gets_no_slot_still_drops_the_pass_it_refutes(self):
        self.passed_once()
        results = iter([{"id": "lint", "status": "fail", "exit": 1, "summary": "broke", "named": [],
                         "outside_diff": True, "failed": []},
                        {"id": "lint", "status": "fail", "exit": 75, "no_slot": True, "summary": "no slot"}])
        ran = []

        def forced(verification_id, command, changed, root):
            ran.append(verification_id)
            return next(results) if verification_id == "lint" else {
                "id": verification_id, "status": "pass", "exit": 0, "summary": "passed"}

        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(base.verified_tree, "_same_tree_pass",
                                  lambda passes, verification_id, *rest: None if verification_id == "lint"
                                  else passes[0]), \
                mock.patch.object(base.verified_tree, "_run_command", forced):
            code, answer = base.verified_tree.run(self.worktree)
        self.assertEqual((code, answer["verdict"]), (0, "failed"))
        self.assertEqual(ran, ["lint", "lint"])
        self.assertEqual([r.get("no_slot") for r in answer["results"]], [True, None])
        self.assertEqual([entry["id"] for entry in base.verified_tree._read_passes(self.ledger_path())], ["test"])

    def test_a_ledger_nested_too_deep_to_parse_is_an_unreadable_ledger_and_every_command_runs(self):
        self.declare({"lint": "", "test": ""})
        self.ledger_path().write_text("[" * 200_000)
        self.assertEqual(base.verified_tree._read_passes(self.ledger_path()), [])
        answer, calls = self.run_stubbed()
        self.assertEqual([call[0] for call in calls], ["lint", "test"])
        self.assertEqual(answer["verdict"], "passed")

    def test_a_missing_integration_ref_runs_a_changed_tree_instead_of_erroring(self):
        self.passed_once(before=["lint", "test"])
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        (self.worktree / "more.txt").write_text("more\n")
        self.git("add", "-A", cwd=self.worktree)
        self.git("commit", "-q", "-m", "another tree", cwd=self.worktree)
        answer = self.answer(self.run_verified())
        self.assertEqual(answer["verdict"], "passed")
        self.assertNotIn("synced_since", answer)
        self.assertEqual(len(self.logged()), 4)

    def test_runs_with_no_integration_ref_never_skip_one_another(self):
        self.declare({"lint": "", "test": ""})
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        for _ in range(3):
            answer = self.answer(self.run_verified())
            self.assertEqual([r["status"] for r in answer["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), 6)

    def test_a_modified_file_that_becomes_an_added_one_with_the_same_changed_paths_is_not_reused(self):
        self.declare({"lint": "", "test": ""})
        declared = self.git("rev-parse", "HEAD", cwd=self.worktree)
        for text in ("one\n", "two\n"):
            (self.worktree / "tested.txt").write_text(text)
            self.git("add", "-A", cwd=self.worktree)
            self.git("commit", "-q", "-m", f"tested {text.strip()}", cwd=self.worktree)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD~1", cwd=self.worktree)
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["pass", "pass"])
        self.git("update-ref", "refs/remotes/origin/main", declared, cwd=self.worktree)
        second = self.answer(self.run_verified())
        self.assertEqual(second["tree"], first["tree"])
        self.assertEqual([r["status"] for r in second["results"]], ["pass", "pass"])

    def stored(self, tool, **changes):
        """Store a pass of `lint` at the tree `tool` reads; the arguments of `_record_passes` after the root."""
        root = self.worktree
        arguments = {"head": "a" * 40, "tree": "1" * 40, "contract": "c" * 64, "changed": "d" * 64,
                     "commands": {"lint": {"argv": ["lint"], "cwd": str(root)}},
                     "results": [{"id": "lint", "status": "pass"}], **changes}
        tool._record_passes(root, arguments["head"], arguments["tree"], arguments["contract"],
                            arguments["changed"], arguments["commands"], arguments["results"],
                            **({"store": arguments["store"]} if "store" in arguments else {}))

    def test_a_check_that_ran_and_failed_drops_the_pass_stored_for_the_same_input(self):
        tool = base.verified_tree
        self.declare({"lint": "", "test": ""})
        ledger = self.ledger_path()
        self.stored(tool)
        self.stored(tool, tree="2" * 40)
        self.stored(tool, commands={"test": {"argv": ["test"], "cwd": str(self.worktree)}},
                    results=[{"id": "test", "status": "pass"}])
        self.assertEqual(len(tool._read_passes(ledger)), 3)
        self.stored(tool, results=[{"id": "lint", "status": "fail", "narrowed": True}], store=False)
        self.assertEqual(sorted((entry["id"], entry["tree"]) for entry in tool._read_passes(ledger)),
                         [("lint", "2" * 40), ("test", "1" * 40)])

    def test_a_carried_failure_drops_nothing(self):
        tool = base.verified_tree
        self.declare({"lint": "", "test": ""})
        self.stored(tool)
        self.stored(tool, results=[{"id": "lint", "status": "fail", "carried_from": "b" * 40}], store=False)
        self.assertEqual(len(tool._read_passes(self.ledger_path())), 1)

    def test_a_writer_waits_for_the_lock_so_a_concurrent_writers_pass_is_not_discarded(self):
        tool = base.verified_tree
        self.declare({"lint": "", "test": ""})
        ledger = self.ledger_path()
        writer = threading.Thread(target=self.stored, args=(tool,),
                                  kwargs={"commands": {"test": {"argv": ["test"], "cwd": str(self.worktree)}},
                                          "results": [{"id": "test", "status": "pass"}]})
        with tool._passes_lock(ledger):
            writer.start()
            writer.join(0.5)
            self.assertTrue(writer.is_alive(), "the writer did not wait for the lock")
            tool._write_atomically(ledger, {"passes": [{
                "changed": "d" * 64, "command": {"argv": ["lint"], "cwd": "."}, "contract": "c" * 64,
                "head": "a" * 40, "id": "lint", "tree": "1" * 40}], "schema": tool.PASSES_SCHEMA})
        writer.join(10)
        self.assertEqual(sorted(entry["id"] for entry in tool._read_passes(ledger)), ["lint", "test"])

    def test_only_the_command_that_passed_is_skipped_when_another_failed(self):
        self.declare({"lint": "sys.exit(3)", "test": ""})
        self.assertEqual(self.answer(self.run_verified())["verdict"], "failed")
        where = str(self.worktree.resolve())
        before = self.logged()
        second = self.answer(self.run_verified())
        lint, test = second["results"]
        self.assertEqual((lint["status"], test["status"]), ("fail", "skipped"))
        self.assertEqual(self.logged()[len(before):], [f"{where} lint", f"{where} lint"])


if __name__ == "__main__":
    unittest.main()
