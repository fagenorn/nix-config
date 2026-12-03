"""github_remote (issue 2187): which GitHub repository a checkout belongs to, read without a process."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.system import github_remote
from .forge_world import ForgeWorld

TIER = "fast"

SLUG = "octo/widgets"


def checkout(root: Path, slug: str | None, *, remote: str = "origin", url: str | None = None) -> Path:
    """A plain checkout at `root`: a `.git/config` whose `remote` names `slug` on github.com."""
    (root / ".git").mkdir(parents=True)
    lines = ["[core]", "\tbare = false"]
    if slug is not None or url is not None:
        lines += [f'[remote "{remote}"]', f"\turl = {url or f'git@github.com:{slug}.git'}",
                  "\tfetch = +refs/heads/*:refs/remotes/origin/*"]
    (root / ".git" / "config").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


class CheckoutIdentityTest(unittest.TestCase):
    """A fake gh/git world, and a temporary directory for the checkouts."""

    def setUp(self):
        self.world = ForgeWorld(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_plain_checkout_from_a_subdirectory(self):
        repo = checkout(self.root / "widgets", SLUG)
        (repo / "a" / "b").mkdir(parents=True)
        self.assertEqual(github_remote.checkout_slug(repo / "a" / "b"), SLUG)
        self.assertEqual(github_remote.checkout_slug(repo), SLUG)

    def test_https_and_ssh_spellings(self):
        https = checkout(self.root / "h", None, url="https://github.com/octo/widgets.git")
        ssh = checkout(self.root / "s", None, url="ssh://git@github.com/octo/widgets")
        self.assertEqual(github_remote.checkout_slug(https), SLUG)
        self.assertEqual(github_remote.checkout_slug(ssh), SLUG)

    def test_linked_worktree_reads_the_common_config(self):
        main = checkout(self.root / "main", SLUG)
        gitdir = main / ".git" / "worktrees" / "wt"
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        wt = self.root / "wt"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        self.assertEqual(github_remote.checkout_slug(wt), SLUG)

    def test_relative_gitdir_file(self):
        main = checkout(self.root / "main", SLUG)
        gitdir = main / ".git" / "worktrees" / "rel"
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        wt = self.root / "rel"
        wt.mkdir()
        (wt / ".git").write_text("gitdir: ../main/.git/worktrees/rel\n", encoding="utf-8")
        self.assertEqual(github_remote.checkout_slug(wt), SLUG)

    def test_none_without_a_github_origin(self):
        self.assertIsNone(github_remote.checkout_slug(checkout(self.root / "u", SLUG, remote="upstream")))
        self.assertIsNone(github_remote.checkout_slug(checkout(self.root / "n", None)))
        gitlab = checkout(self.root / "g", None, url="git@gitlab.com:octo/widgets.git")
        lookalike = checkout(self.root / "l", None, url="git@github.com.evil:octo/widgets.git")
        self.assertIsNone(github_remote.checkout_slug(gitlab))
        self.assertIsNone(github_remote.checkout_slug(lookalike))
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(github_remote.checkout_slug(plain))
        broken = self.root / "broken"
        broken.mkdir()
        (broken / ".git").write_text("not a gitdir line\n", encoding="utf-8")
        self.assertIsNone(github_remote.checkout_slug(broken))

    def test_origin_after_another_remote(self):
        repo = self.root / "both"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "config").write_text(
            '[remote "upstream"]\n\turl = git@github.com:octo/upstream.git\n'
            '# a comment\n[remote "origin"]\n  url=git@github.com:octo/widgets.git\n', encoding="utf-8")
        self.assertEqual(github_remote.checkout_slug(repo), SLUG)

    def raw(self, name: str, text: str) -> Path:
        repo = self.root / name
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "config").write_text(text, encoding="utf-8")
        return repo

    def test_git_config_syntax_forms(self):
        forms = {
            "inline-hash": '[remote "origin"]\n\turl = https://github.com/octo/widgets.git # origin\n',
            "inline-semicolon": '[remote "origin"]\n\turl = git@github.com:octo/widgets.git ; note\n',
            "quoted": '[remote "origin"]\n\turl = "https://github.com/octo/widgets.git"\n',
            "quoted-hash": '[remote "origin"]\n\turl = "git@github.com:octo/widgets.git" # "x"\n',
            "case": '[Remote "origin"]\n\tURL = git@github.com:octo/widgets.git\n',
            "same-line": '[remote "origin"] url = git@github.com:octo/widgets.git\n',
            "legacy": '[remote.origin]\n\turl = git@github.com:octo/widgets.git\n',
            "continued": '[remote "origin"]\n\turl = https://github.com/octo/\\\nwidgets.git\n',
            "spaced-header": '[ remote  "origin" ]\n\turl=git@github.com:octo/widgets.git\n',
        }
        for name, text in forms.items():
            self.assertEqual(github_remote.checkout_slug(self.raw(name, text)), SLUG, name)

    def test_other_subsections_and_malformed_configs_are_none(self):
        forms = {
            "subsection-case": '[remote "Origin"]\n\turl = git@github.com:octo/widgets.git\n',
            "valueless": '[remote "origin"]\n\turl\n',
            "open-quote": '[remote "origin"]\n\turl = "git@github.com:octo/widgets.git\n',
            "bad-escape": '[remote "origin"]\n\turl = git@github.com:octo/\\qwidgets.git\n',
            "open-header": '[remote "origin"\n\turl = git@github.com:octo/widgets.git\n',
            "commented-out": '[remote "origin"]\n#\turl = git@github.com:octo/widgets.git\n',
        }
        for name, text in forms.items():
            self.assertIsNone(github_remote.checkout_slug(self.raw(name, text)), name)

    def test_dot_names_and_dot_owners_are_not_slugs(self):
        for bad in ("octo/.", "octo/..", ".octo/widgets", "octo/", "/widgets"):
            self.assertIsNone(github_remote.SLUG_PATTERN.fullmatch(bad), bad)

    def test_checkout_slug_starts_no_process(self):
        repo = checkout(self.root / "w", SLUG)
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("run")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("Popen")):
            self.assertEqual(github_remote.checkout_slug(repo), SLUG)
            self.assertEqual(github_remote.git_common_dir(repo), repo / ".git")
        self.assertEqual(self.world.calls(), [])

    def test_git_common_dir_names_the_main_git_dir_of_a_linked_worktree(self):
        main = checkout(self.root / "main", SLUG)
        gitdir = main / ".git" / "worktrees" / "wt"
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        wt = self.root / "wt"
        (wt / "sub").mkdir(parents=True)
        (wt / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        self.assertEqual(github_remote.git_common_dir(wt / "sub").resolve(), main / ".git")

    def test_git_common_dir_is_none_outside_a_checkout(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(github_remote.git_common_dir(plain))
