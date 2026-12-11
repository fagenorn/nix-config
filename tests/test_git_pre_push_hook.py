import importlib.util
import os
import subprocess
import unittest
from pathlib import Path

from .guard_policy_world import GuardPolicyWorld
from .pre_push_world import GUARD_SOURCE, PrePushWorld

AGENT = {"CLAUDECODE": "1"}
OWN = "fagenorn/fixture"
OTHER = "fagenorn/other"
NODO = "elevenyellow/nodocom"
NODO_ROW = {"default_branch": "main", "integration_branch": "dev",
            "required_checks": [], "evidence": {}}
KEY_FILE_ROW = {"default_branch": "main", "integration_branch": "main", "required_checks": [],
                "evidence": {}, "production": {"changes": [], "read_only": [],
                                               "release_profile": "release",
                                               "key_files": ["deploy/*"]}}


def key_file_row(glob, integration="main"):
    return {**KEY_FILE_ROW, "integration_branch": integration,
            "production": {**KEY_FILE_ROW["production"], "key_files": [glob]}}


HOOK = "lifecycle guard pre-push: unsafe push: "


def load_guard():
    spec = importlib.util.spec_from_file_location("lifecycle_guard_source", GUARD_SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Refusals:
    def refused(self, result, problem):
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn(HOOK + problem, result.stderr)

    def refused_naming(self, result, tail):
        """A refusal whose problem carries a URL the test does not spell out."""
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn(HOOK + "push URL ", result.stderr)
        self.assertIn(tail, result.stderr)


class SharedPolicyTest(unittest.TestCase):
    def test_the_hook_reads_facts_only_as_the_text_mode_push_forms(self):
        guard = load_guard()
        self.assertEqual(set(guard.PRE_PUSH_FORMS),
                         {form[0] for form in guard.FORM_TABLE["push"]["forms"]})


class PushFixtureTest(unittest.TestCase):
    def test_a_url_rewrite_in_the_callers_global_config_never_applies(self):
        world = PrePushWorld(self)
        Path(world.env["GIT_CONFIG_GLOBAL"]).write_text(
            '[url "https://example.invalid/"]\n\tinsteadOf = git@github.com:\n'
            '\tpushInsteadOf = git@github.com:\n', encoding="utf-8")
        repo = world.fixture(OWN)
        repo.git("switch", "-q", "-c", "issue-1-topic")
        head = repo.commit("topic")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(repo.remote_ref(OWN, "refs/heads/issue-1-topic"), head)


class PrePushJudgementTest(Refusals, unittest.TestCase):
    def setUp(self):
        self.world = PrePushWorld(self, rows={NODO: NODO_ROW})
        self.repo = self.world.fixture(OWN)
        self.repo.git("switch", "-q", "-c", "issue-1-topic")
        self.repo.commit("topic")

    def test_an_agent_feature_branch_push_to_its_own_repository_is_admitted(self):
        head = self.repo.git("rev-parse", "HEAD").stdout.strip()
        result = self.repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.repo.remote_ref(OWN, "refs/heads/issue-1-topic"), head)

    def test_an_agent_push_of_the_default_branch_is_refused(self):
        before = self.repo.remote_ref(OWN, "refs/heads/main")
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        self.refused(self.repo.git("push", "origin", "main", extra_env=AGENT),
                     "refusing to push the default branch main")
        self.assertEqual(self.repo.remote_ref(OWN, "refs/heads/main"), before)

    def test_an_agent_push_of_the_default_branch_of_a_registered_project_is_refused(self):
        repo = self.world.fixture(NODO)
        repo.commit("onto main")
        self.refused(repo.git("push", "origin", "HEAD:refs/heads/main", extra_env=AGENT),
                     "refusing to push the default branch main")

    def test_a_pushurl_naming_another_repository_is_refused(self):
        self.repo.add_remote(OTHER)
        self.repo.git("config", "remote.origin.pushurl", f"git@github.com:{OTHER}.git")
        self.refused(self.repo.git("push", "origin", "issue-1-topic", extra_env=AGENT),
                     f"push URL git@github.com:{OTHER}.git does not name {OWN}")
        self.assertIsNone(self.repo.remote_ref(OTHER, "refs/heads/issue-1-topic"))

    def test_a_push_insteadof_naming_another_repository_is_refused(self):
        self.repo.add_remote(OTHER)
        self.repo.git("config", f"url.git@github.com:{OTHER}.git.pushInsteadOf",
                      f"git@github.com:{OWN}.git")
        self.refused_naming(self.repo.git("push", "origin", "issue-1-topic", extra_env=AGENT),
                            f"does not name {OWN}")

    def test_a_direct_url_push_to_another_repository_is_refused(self):
        self.repo.add_remote(OTHER)
        self.refused_naming(self.repo.git("push", f"git@github.com:{OTHER}.git", "issue-1-topic",
                                          extra_env=AGENT), f"does not name {OWN}")

    def test_an_alias_for_push_is_refused_through_the_hook(self):
        self.repo.git("config", "alias.p", "push")
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        self.refused(self.repo.git("p", "origin", "main", extra_env=AGENT),
                     "refusing to push the default branch main")

    def test_an_xargs_fed_push_is_refused_through_the_hook(self):
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        result = subprocess.run(
            ["sh", "-c", f"printf '%s\\n' push origin main | xargs {self.world.git_bin}"],
            cwd=self.repo.work, env={**self.repo.env, **AGENT},
            capture_output=True, text=True, check=False)
        self.refused(result, "refusing to push the default branch main")

    def test_a_push_to_an_unregistered_repository_is_refused(self):
        repo = self.world.fixture("stranger/repo")
        repo.git("switch", "-q", "-c", "issue-1-topic")
        self.refused(repo.git("push", "origin", "issue-1-topic", extra_env=AGENT),
                     "repository stranger/repo is outside standing authorization")

    def test_deleting_the_default_branch_is_refused(self):
        self.refused(self.repo.git("push", "origin", ":refs/heads/main", extra_env=AGENT),
                     "refusing to delete the permanent branch main")

    def test_deleting_a_feature_branch_is_admitted(self):
        self.assertEqual(self.repo.git("push", "origin", "issue-1-topic").returncode, 0)
        result = self.repo.git("push", "origin", "--delete", "refs/heads/issue-1-topic",
                               extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_forced_non_fast_forward_update_is_refused(self):
        self.assertEqual(self.repo.git("push", "origin", "issue-1-topic").returncode, 0)
        self.repo.git("reset", "-q", "--hard", "HEAD~1")
        self.repo.commit("rewritten")
        self.refused(self.repo.git("push", "--force", "origin", "issue-1-topic",
                                   extra_env=AGENT),
                     "update of issue-1-topic is not a fast-forward")

    def test_an_annotated_release_tag_is_admitted_and_a_lightweight_one_refused(self):
        self.repo.git("tag", "-a", "-m", "v1", "v1.0.0")
        self.assertEqual(self.repo.git("push", "origin", "refs/tags/v1.0.0",
                                       extra_env=AGENT).returncode, 0)
        self.repo.git("tag", "v1.0.1")
        self.refused(self.repo.git("push", "origin", "refs/tags/v1.0.1", extra_env=AGENT),
                     "v1.0.1 is not an existing annotated tag")

    def test_a_ref_outside_branches_and_tags_is_refused(self):
        self.refused(self.repo.git("push", "origin", "HEAD:refs/notes/x", extra_env=AGENT),
                     "remote ref refs/notes/x is neither a branch nor a release tag")

    def test_a_human_push_outside_an_agent_session_is_not_judged(self):
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        result = self.repo.git("push", "origin", "main", extra_env={"CLAUDECODE": ""})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_push_naming_its_repository_from_a_work_tree_without_a_dot_git_is_judged(self):
        """COR-003: the repository git was told to push from is the one judged."""
        tree = self.world.tmp / "tree-without-dot-git"
        tree.mkdir()
        naming = (f"--git-dir={self.repo.work / '.git'}", f"--work-tree={tree}")
        head = self.repo.git("rev-parse", "HEAD").stdout.strip()
        result = self.repo.git(*naming, "push", "origin", "issue-1-topic",
                               extra_env=AGENT, cwd=tree)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.repo.remote_ref(OWN, "refs/heads/issue-1-topic"), head)
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        self.refused(self.repo.git(*naming, "push", "origin", "main",
                                   extra_env=AGENT, cwd=tree),
                     "refusing to push the default branch main")

    def test_a_push_naming_its_repository_from_another_checkout_is_judged_in_the_named_one(self):
        other = self.world.fixture(OTHER)
        naming = (f"--git-dir={self.repo.work / '.git'}", f"--work-tree={self.repo.work}")
        head = self.repo.git("rev-parse", "HEAD").stdout.strip()
        result = self.repo.git(*naming, "push", "origin", "issue-1-topic",
                               extra_env=AGENT, cwd=other.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.repo.remote_ref(OWN, "refs/heads/issue-1-topic"), head)
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        self.refused(self.repo.git(*naming, "push", "origin", "main",
                                   extra_env=AGENT, cwd=other.work),
                     "refusing to push the default branch main")

    def test_a_bad_base_policy_refuses_every_push(self):
        self.world.base_policy.write_text("{}", encoding="utf-8")
        result = self.repo.git("push", "origin", "issue-1-topic", extra_env={"CLAUDECODE": ""})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lifecycle guard pre-push: invalid policy", result.stderr)


class RegisteredProjectDerivationTest(Refusals, unittest.TestCase):
    """D10: the real row check over a registry of two projects, from a linked worktree
    and with GIT_DIR exported, derives the pushing repository's row from its own root."""

    def setUp(self):
        fleet = GuardPolicyWorld(self)
        fleet.project("nodocom", NODO, integration_branch="dev", publication_free=True,
                      override=True)
        fleet.project("fixture/single", "fagenorn/single")
        code, report, stderr = fleet.compile()
        self.assertEqual((code, report["derived"]), (0, sorted([NODO, "fagenorn/single"])),
                         stderr)
        self.world = PrePushWorld(self, policy=fleet.output, derive_bin=fleet.row_check(),
                                  derive_timeout=25)
        self.repo = self.world.fixture(NODO)
        self.linked = self.world.tmp / "linked"
        self.repo.git("worktree", "add", "-q", "-b", "issue-2-topic", str(self.linked))

    def test_a_feature_push_from_a_linked_worktree_is_admitted_by_the_real_row_check(self):
        result = self.repo.git("push", "origin", "issue-2-topic", extra_env=AGENT,
                               cwd=self.linked)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_default_branch_push_from_a_linked_worktree_is_refused(self):
        self.repo.commit("onto main")
        self.refused(self.repo.git("push", "origin", "main:refs/heads/main",
                                   extra_env=AGENT, cwd=self.linked),
                     "refusing to push the default branch main")

    def test_an_exported_git_dir_does_not_reach_the_row_check(self):
        gitdir = self.repo.git("rev-parse", "--absolute-git-dir", cwd=self.linked).stdout.strip()
        exported = {**AGENT, "GIT_DIR": gitdir, "GIT_WORK_TREE": str(self.linked)}
        result = self.repo.git("push", "origin", "issue-2-topic", extra_env=exported,
                               cwd=self.linked)
        self.assertEqual(result.returncode, 0, result.stderr)


RECORDER = """#!/bin/sh
printf '%s\\n' "$@" > "{out}.args"
cat > "{out}.stdin"
exit {status}
"""


class ChainingTest(unittest.TestCase):
    def setUp(self):
        self.world = PrePushWorld(self)
        self.repo = self.world.fixture(OWN)
        self.repo.git("switch", "-q", "-c", "issue-1-topic")
        self.repo.commit("topic")
        self.common_hooks = self.repo.work / ".git" / "hooks"
        self.common_hooks.mkdir(exist_ok=True)
        self.out = self.world.tmp / "repo-hook"

    def repo_hook(self, name, status=0):
        hook = self.common_hooks / name
        hook.write_text(RECORDER.format(out=self.out, status=status), encoding="utf-8")
        hook.chmod(0o755)

    def test_the_repository_pre_push_hook_runs_with_the_same_arguments_and_refs(self):
        self.repo_hook("pre-push")
        head = self.repo.git("rev-parse", "HEAD").stdout.strip()
        result = self.repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(f"{self.out}.args").read_text().splitlines(),
                         ["origin", f"git@github.com:{OWN}.git"])
        self.assertEqual(Path(f"{self.out}.stdin").read_text(),
                         f"refs/heads/issue-1-topic {head} refs/heads/issue-1-topic "
                         f"{'0' * 40}\n")

    def test_a_failing_repository_pre_push_hook_refuses_an_admitted_push(self):
        self.repo_hook("pre-push", status=1)
        for env in (AGENT, {"CLAUDECODE": ""}):
            result = self.repo.git("push", "origin", "issue-1-topic", extra_env=env)
            self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(self.repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_a_refused_agent_push_never_runs_the_repository_hook(self):
        self.repo_hook("pre-push")
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        self.assertNotEqual(self.repo.git("push", "origin", "main", extra_env=AGENT).returncode, 0)
        self.assertFalse(Path(f"{self.out}.args").exists())

    def test_a_repository_hook_without_a_shebang_runs_as_a_shell_script(self):
        """COR-002: git retries an executable text file through sh on ENOEXEC."""
        hook = self.common_hooks / "pre-push"
        hook.write_text(f'cat > "{self.out}.stdin"\n', encoding="utf-8")
        hook.chmod(0o755)
        result = self.repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("refs/heads/issue-1-topic", Path(f"{self.out}.stdin").read_text())

    def test_a_failing_repository_hook_without_a_shebang_refuses_the_push(self):
        hook = self.common_hooks / "pre-push"
        hook.write_text("exit 3\n", encoding="utf-8")
        hook.chmod(0o755)
        self.assertNotEqual(self.repo.git("push", "origin", "issue-1-topic",
                                          extra_env=AGENT).returncode, 0)
        self.assertIsNone(self.repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_a_linked_worktree_push_runs_the_common_repository_hook(self):
        self.repo_hook("pre-push")
        linked = self.world.tmp / "linked"
        self.repo.git("worktree", "add", "-q", "-b", "issue-2-topic", str(linked))
        result = self.repo.git("push", "origin", "issue-2-topic", extra_env=AGENT, cwd=linked)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(Path(f"{self.out}.args").exists())

    def test_the_repository_hook_sees_the_environment_git_gave_the_managed_hook(self):
        hook = self.common_hooks / "pre-push"
        hook.write_text(f'#!/bin/sh\nprintf %s "$GIT_DIR" > "{self.out}.gitdir"\n',
                        encoding="utf-8")
        hook.chmod(0o755)
        gitdir = str(self.repo.work / ".git")
        result = self.repo.git("push", "origin", "issue-1-topic",
                               extra_env={**AGENT, "GIT_DIR": gitdir,
                                          "GIT_WORK_TREE": str(self.repo.work)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(f"{self.out}.gitdir").read_text(), gitdir)

    def test_a_repository_hook_linking_to_the_managed_hook_does_not_recurse(self):
        (self.common_hooks / "pre-push").symlink_to(self.world.hooks / "pre-push")
        result = subprocess.run(
            [self.world.git_bin, "push", "origin", "issue-1-topic"], cwd=self.repo.work,
            env={**self.repo.env, **AGENT}, capture_output=True, text=True, timeout=30,
            check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_push_naming_its_repository_from_a_work_tree_without_a_dot_git_still_chains(self):
        self.repo_hook("pre-push")
        bare_tree = self.world.tmp / "tree-without-dot-git"
        bare_tree.mkdir()
        gitdir = str(self.repo.work / ".git")
        result = self.repo.git(f"--git-dir={gitdir}", f"--work-tree={bare_tree}",
                               "push", "origin", "issue-1-topic", cwd=bare_tree)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("cannot locate", result.stderr)
        self.assertTrue(Path(f"{self.out}.args").exists())

    def test_a_push_naming_another_repository_chains_that_repositorys_hook(self):
        self.repo_hook("pre-push")
        other = self.world.fixture("fagenorn/other")
        other.git("switch", "-q", "-c", "issue-3-topic")
        other.commit("other topic")
        other_out = self.world.tmp / "other-hook"
        hook = other.work / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(RECORDER.format(out=other_out, status=0), encoding="utf-8")
        hook.chmod(0o755)
        result = other.git(f"--git-dir={other.work / '.git'}", "push", "origin",
                           "issue-3-topic", cwd=self.repo.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(Path(f"{other_out}.args").exists())
        self.assertFalse(Path(f"{self.out}.args").exists())

    def test_other_repository_hooks_still_run_through_the_chain_shim(self):
        self.world.install_chain_shims(["pre-commit"])
        self.repo_hook("pre-commit", status=1)
        self.assertNotEqual(self.repo.git("commit", "-q", "--allow-empty", "-m", "x").returncode, 0)
        (self.common_hooks / "pre-commit").unlink()
        self.assertEqual(self.repo.git("commit", "-q", "--allow-empty", "-m", "x").returncode, 0)


class LfsFallbackTest(unittest.TestCase):
    """D5: git-lfs cannot install into the store hooks directory, so the managed
    hooks run git-lfs for an LFS repository that has no hook of its own."""

    def setUp(self):
        self.world = PrePushWorld(self)
        self.lfs = self.world.lfs_recorder()
        self.world.install_chain_shims(["post-commit"], lfs_bin=str(self.lfs))
        self.repo = self.world.fixture(OWN)
        self.repo.git("switch", "-q", "-c", "issue-1-topic")
        self.repo.commit("topic")
        self.calls = self.world.tmp / "lfs.calls"

    def lfs_repository(self):
        (self.repo.work / ".git" / "lfs").mkdir()

    def test_an_lfs_repository_runs_git_lfs_pre_push_with_the_refs(self):
        self.lfs_repository()
        head = self.repo.git("rev-parse", "HEAD").stdout.strip()
        result = self.repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls.read_text().splitlines(),
                         [f"pre-push origin git@github.com:{OWN}.git"])
        self.assertEqual((self.world.tmp / "lfs.stdin").read_text(),
                         f"refs/heads/issue-1-topic {head} refs/heads/issue-1-topic "
                         f"{'0' * 40}\n")

    def test_an_lfs_repository_runs_git_lfs_post_commit_through_the_shim(self):
        self.lfs_repository()
        self.assertEqual(self.repo.git("commit", "-q", "--allow-empty", "-m", "x").returncode, 0)
        self.assertEqual(self.calls.read_text().splitlines(), ["post-commit"])

    def test_an_lfs_repository_with_storage_elsewhere_runs_git_lfs_pre_push(self):
        """COR-001: lfs.storage moves the objects out of <common>/lfs."""
        self.repo.git("config", "lfs.storage", str(self.world.tmp / "elsewhere"))
        result = self.repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls.read_text().splitlines(),
                         [f"pre-push origin git@github.com:{OWN}.git"])

    def test_an_lfs_repository_with_storage_elsewhere_runs_git_lfs_post_commit(self):
        self.repo.git("config", "lfs.storage", str(self.world.tmp / "elsewhere"))
        self.assertEqual(self.repo.git("commit", "-q", "--allow-empty", "-m", "x").returncode, 0)
        self.assertEqual(self.calls.read_text().splitlines(), ["post-commit"])

    def test_a_repository_without_lfs_runs_no_git_lfs(self):
        self.assertEqual(self.repo.git("push", "origin", "issue-1-topic",
                                       extra_env=AGENT).returncode, 0)
        self.repo.git("commit", "-q", "--allow-empty", "-m", "x")
        self.assertFalse(self.calls.exists())

    def test_the_repository_hook_takes_precedence_over_git_lfs(self):
        self.lfs_repository()
        hook = self.repo.work / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        self.assertEqual(self.repo.git("push", "origin", "issue-1-topic",
                                       extra_env=AGENT).returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_a_refused_agent_push_never_runs_git_lfs(self):
        self.repo.git("switch", "-q", "main")
        self.repo.commit("onto main")
        self.lfs_repository()  # after the commit, which would itself run post-commit
        self.assertNotEqual(self.repo.git("push", "origin", "main", extra_env=AGENT).returncode, 0)
        self.assertFalse(self.calls.exists())


class KeyFilePushTest(Refusals, unittest.TestCase):
    def test_a_compiled_policy_that_does_not_load_refuses_the_push(self):
        world = PrePushWorld(self)
        world.policy.write_text("[]", encoding="utf-8")
        repo = world.fixture(OWN)
        repo.git("switch", "-q", "-c", "issue-1-topic")
        repo.commit("topic")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "the compiled policy does not load: ")
        self.assertIn(f"{world.policy}: expected an object with exactly the keys", result.stderr)
        self.assertIn("repair: run claude-guard-policy", result.stderr)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_key_files_that_differ_from_the_contract_refuse_the_push_with_both_lists(self):
        contract = {**KEY_FILE_ROW, "production": {
            **KEY_FILE_ROW["production"], "key_files": ["deploy/*", "secrets.yaml"]}}
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW}, derived_rows={OWN: contract})
        repo = world.fixture(OWN)
        repo.git("switch", "-q", "-c", "issue-1-topic")
        repo.commit("topic")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, f"repository {OWN}: the compiled key files")
        self.assertIn('["deploy/*"]', result.stderr)
        self.assertIn('["deploy/*","secrets.yaml"]', result.stderr)
        self.assertIn("repair: run claude-guard-policy", result.stderr)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def switch_topic(self, repo, name="issue-1-topic"):
        repo.git("switch", "-q", "-c", name)

    def test_a_new_branch_whose_commits_change_a_key_file_is_refused(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        repo.commit_file("docs/notes.md", "notes")
        changing = repo.commit_file("deploy/app.yaml", "deploy")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "`deploy/app.yaml` is a key file of " + OWN)
        self.assertIn("(key file glob deploy/*)", result.stderr)
        self.assertIn(changing, result.stderr)
        self.assertIn("release transaction preview", result.stderr)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_an_update_whose_new_commits_change_a_key_file_is_refused(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        first = repo.commit_file("docs/notes.md", "notes")
        self.assertEqual(repo.git("push", "origin", "issue-1-topic", extra_env=AGENT).returncode, 0)
        changing = repo.commit_file("deploy/app.yaml", "deploy")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "`deploy/app.yaml` is a key file of " + OWN)
        self.assertIn(changing, result.stderr)
        self.assertEqual(repo.remote_ref(OWN, "refs/heads/issue-1-topic"), first)

    def test_a_branch_that_merges_a_key_file_commit_of_the_integration_branch_is_admitted(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        repo.commit_file("docs/notes.md", "notes")
        repo.git("switch", "-q", "main")
        repo.commit_file("deploy/app.yaml", "owner deploy")
        owner = repo.git("push", "origin", "main", extra_env={"CLAUDECODE": ""})
        self.assertEqual(owner.returncode, 0, owner.stderr)
        repo.git("switch", "-q", "issue-1-topic")
        merged = repo.git("merge", "-q", "--no-edit", "origin/main")
        self.assertEqual(merged.returncode, 0, merged.stderr)
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_each_project_is_judged_by_its_own_key_file_globs(self):
        world = PrePushWorld(self, rows={OWN: key_file_row("deploy/*"),
                                         OTHER: key_file_row("infra/*")})
        for slug, own, foreign in ((OWN, "deploy/app.yaml", "infra/main.tf"),
                                   (OTHER, "infra/main.tf", "deploy/app.yaml")):
            repo = world.fixture(slug)
            self.switch_topic(repo, "issue-1-foreign")
            repo.commit_file(foreign, "foreign")
            admitted = repo.git("push", "origin", "issue-1-foreign", extra_env=AGENT)
            self.assertEqual(admitted.returncode, 0, admitted.stderr)
            repo.git("switch", "-q", "main")
            self.switch_topic(repo, "issue-2-own")
            repo.commit_file(own, "own")
            result = repo.git("push", "origin", "issue-2-own", extra_env=AGENT)
            self.refused(result, f"`{own}` is a key file of {slug}")
            self.assertIsNone(repo.remote_ref(slug, "refs/heads/issue-2-own"))

    def test_a_repository_with_no_production_row_is_admitted(self):
        row = {key: value for key, value in KEY_FILE_ROW.items() if key != "production"}
        world = PrePushWorld(self, rows={OWN: row})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        repo.commit_file("deploy/app.yaml", "deploy")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_integration_branch_the_remote_does_not_have_refuses_as_a_failed_lookup(self):
        world = PrePushWorld(self, rows={OWN: key_file_row("deploy/*", integration="dev")})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        repo.commit_file("docs/notes.md", "notes")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "the key file check cannot find the tip of refs/heads/dev on the remote")
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_a_remote_tip_the_clone_has_not_fetched_refuses_with_a_fetch_repair(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        other = world.tmp / "other-clone"
        bare = repo.root / "remotes" / f"{OWN}.git"
        self.assertEqual(repo.git("clone", "-q", str(bare), str(other), cwd=world.tmp).returncode, 0)
        repo.git("config", "user.email", "o@example.com", cwd=other)
        repo.git("config", "user.name", "owner", cwd=other)
        repo.git("config", "commit.gpgsign", "false", cwd=other)
        (other / "owner.txt").write_text("owner\n", encoding="utf-8")
        repo.git("add", "owner.txt", cwd=other)
        repo.git("commit", "-q", "-m", "owner", cwd=other)
        self.assertEqual(repo.git("push", "-q", "origin", "main", cwd=other,
                                  extra_env={"CLAUDECODE": ""}).returncode, 0)
        self.switch_topic(repo)
        repo.commit_file("docs/notes.md", "notes")
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "the key file check cannot find the merge base with the remote tip ")
        self.assertIn("repair: run git fetch", result.stderr)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_moving_the_remote_tracking_ref_does_not_hide_a_key_file_commit(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        repo.commit_file("deploy/app.yaml", "deploy")
        self.assertEqual(repo.git("update-ref", "refs/remotes/origin/main", "HEAD").returncode, 0)
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "`deploy/app.yaml` is a key file of " + OWN)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_a_replace_ref_does_not_hide_a_key_file_commit(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        harmless = repo.commit_file("docs/notes.md", "notes")
        changing = repo.commit_file("deploy/app.yaml", "deploy")
        self.assertEqual(repo.git("replace", "-f", changing, harmless).returncode, 0)
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "`deploy/app.yaml` is a key file of " + OWN)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_a_merge_commit_that_edits_a_key_file_is_refused(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        self.switch_topic(repo)
        repo.commit_file("docs/notes.md", "notes")
        repo.git("switch", "-q", "main")
        repo.commit_file("docs/main.md", "owner docs")
        repo.git("switch", "-q", "issue-1-topic")
        self.assertEqual(repo.git("merge", "-q", "--no-commit", "--no-ff", "main").returncode, 0)
        (repo.work / "deploy").mkdir()
        (repo.work / "deploy" / "app.yaml").write_text("evil\n", encoding="utf-8")
        repo.git("add", "deploy/app.yaml")
        self.assertEqual(repo.git("commit", "-q", "-m", "evil merge").returncode, 0)
        merge = repo.git("rev-parse", "HEAD").stdout.strip()
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "`deploy/app.yaml` is a key file of " + OWN)
        self.assertIn(merge, result.stderr)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_a_merge_that_undoes_a_key_file_change_of_the_integration_branch_is_refused(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        repo.commit_file("deploy/app.yaml", "v1")
        self.assertEqual(repo.git("push", "origin", "main", extra_env={"CLAUDECODE": ""}).returncode, 0)
        self.switch_topic(repo)
        repo.commit_file("docs/notes.md", "notes")
        repo.git("switch", "-q", "main")
        repo.commit_file("deploy/app.yaml", "v2")
        self.assertEqual(repo.git("push", "origin", "main", extra_env={"CLAUDECODE": ""}).returncode, 0)
        repo.git("switch", "-q", "issue-1-topic")
        merged = repo.git("merge", "-q", "-s", "ours", "--no-edit", "origin/main")
        self.assertEqual(merged.returncode, 0, merged.stderr)
        result = repo.git("push", "origin", "issue-1-topic", extra_env=AGENT)
        self.refused(result, "`deploy/app.yaml` is a key file of " + OWN)
        self.assertIsNone(repo.remote_ref(OWN, "refs/heads/issue-1-topic"))

    def test_an_owner_push_of_a_key_file_commit_is_not_judged(self):
        world = PrePushWorld(self, rows={OWN: KEY_FILE_ROW})
        repo = world.fixture(OWN)
        repo.commit_file("deploy/app.yaml", "owner deploy")
        result = repo.git("push", "origin", "main", extra_env={"CLAUDECODE": ""})
        self.assertEqual(result.returncode, 0, result.stderr)
