"""The save of a cut session reports edits it cannot commit instead of calling the tree clean (issue 2154).

Each case builds a repository with a submodule in a temporary directory and calls `cut_save.save` on it.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import cut_save

TIER = "integration"  # the case builds repositories and runs git in them

IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
            "-c", "protocol.file.allow=always")


def git(tree: Path, *args: str) -> str:
    done = subprocess.run(["git", *IDENTITY, "-C", str(tree), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class CutSaveResidueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        library, self.tree = root / "library", root / "tree"
        for path in (library, self.tree):
            path.mkdir()
            git(path, "init", "-q", "-b", "main")
        (library / "lib.txt").write_text("one\n", encoding="utf-8")
        git(library, "add", "lib.txt")
        git(library, "commit", "-q", "-m", "library")
        git(self.tree, "submodule", "add", "-q", str(library), "vendor")
        git(self.tree, "commit", "-q", "-m", "add the submodule")

    def save(self) -> str | None:
        return cut_save.save(str(self.tree), step="build", visit=1, bound="spend", run="run-1")

    def test_an_edit_inside_a_submodule_is_a_failed_save_that_leaves_the_edit_and_makes_no_commit(self):
        head = git(self.tree, "rev-parse", "HEAD")
        (self.tree / "vendor" / "lib.txt").write_text("two\n", encoding="utf-8")

        with self.assertRaises(cut_save.SaveFailed) as raised:
            self.save()

        self.assertIn(str(self.tree), str(raised.exception))
        self.assertIn("vendor", str(raised.exception))
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), head)
        self.assertEqual((self.tree / "vendor" / "lib.txt").read_text("utf-8"), "two\n")

    def test_a_tree_with_nothing_loose_saves_nothing(self):
        self.assertIsNone(self.save())


if __name__ == "__main__":
    unittest.main()
