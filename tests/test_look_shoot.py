"""Tests for `agent_tools.delivery.look_shoot` (issue 2169): the shoot of a look's pictures.

The project's screenshot command runs at the integration branch tip and at the head, each in a
throwaway detached checkout under the run directory, against a real git repository. The resolver
is the seam: its snapshot is stood in for, since adopting a whole project proves nothing about
the shoot.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import look_shoot

TIER = "integration"

STUB = (
    "from pathlib import Path\n"
    "mark = Path('marker.txt').read_text()\n"
    "out = Path('shots')\n"
    "out.mkdir(exist_ok=True)\n"
    "for name in ('a.png', 'b.png'):\n"
    "    (out / name).write_bytes(b'\\x89PNG\\r\\n\\x1a\\n' + (mark + name).encode())\n"
)
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
           "GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_ENV)
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          timeout=60, check=True, env=env).stdout.strip()


def snapshot(root, screenshot):
    commands = {"shoot": {"argv": [sys.executable, "stub.py"], "cwd": str(root), "env": []}}
    return {"project": {"root": str(root), "id": "example/fixture"},
            "bindings": {"commands": commands,
                         "workflow": {"screenshot": screenshot} if screenshot else {}}}


class LookShootTest(unittest.TestCase):
    def shoot(self, root, run_dir, tip, head, resolved):
        out = io.StringIO()
        with mock.patch.object(look_shoot.resolve_project, "resolve", return_value=resolved), \
                contextlib.redirect_stdout(out):
            code = look_shoot.main(["shoot", "--repo-root", str(root), "--integration-branch", tip,
                                    "--head", head, "--run-dir", str(run_dir)])
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def test_a_shoot_pairs_the_first_file_of_each_run_and_reads_only_what_this_run_wrote(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "project"
            root.mkdir()
            run_dir = Path(tmp).resolve() / "run"
            git(root, "init", "-q", "-b", "main")
            (root / "stub.py").write_text(STUB, encoding="utf-8")
            (root / "marker.txt").write_text("before", encoding="utf-8")
            git(root, "add", "stub.py", "marker.txt")
            git(root, "commit", "-q", "-m", "tip")
            tip = git(root, "rev-parse", "HEAD")
            git(root, "checkout", "-q", "-b", "issue")
            (root / "marker.txt").write_text("after", encoding="utf-8")
            git(root, "commit", "-q", "-am", "head")
            head = git(root, "rev-parse", "HEAD")

            # What a killed run left: a registered checkout holding an older picture, and an
            # older copy of the head's pictures.
            look = run_dir / "look"
            for sha in (tip, head):
                git(root, "worktree", "add", "-q", "--detach", str(look / f"checkout-{sha}"), sha)
                (look / f"checkout-{sha}" / "shots").mkdir()
                (look / f"checkout-{sha}" / "shots" / "old.png").write_bytes(b"old")
            (look / head / "before").mkdir(parents=True)
            (look / head / "before" / "old.png").write_bytes(b"old")

            declared = {"command": "shoot", "output": "shots"}
            result = self.shoot(root, run_dir, "main", head, snapshot(root, declared))

            shot = look / head
            self.assertEqual(result["verdict"], "shot")
            self.assertEqual(result["look"], {"head": head, "pictures": [
                {"kind": "before", "path": str(shot / "before" / "a.png")},
                {"kind": "after", "path": str(shot / "after" / "a.png")},
                {"kind": "picture", "path": str(shot / "before" / "b.png")},
                {"kind": "picture", "path": str(shot / "after" / "b.png")}]})
            png = b"\x89PNG\r\n\x1a\n"
            self.assertEqual((shot / "before" / "a.png").read_bytes(), png + b"beforea.png")
            self.assertEqual((shot / "after" / "b.png").read_bytes(), png + b"afterb.png")
            self.assertEqual(sorted(p.name for p in (shot / "before").iterdir()), ["a.png", "b.png"])
            self.assertEqual(sorted(p.name for p in (shot / "after").iterdir()), ["a.png", "b.png"])
            self.assertEqual([p.name for p in look.iterdir()], [head])
            self.assertEqual(git(root, "worktree", "list", "--porcelain").count("worktree "), 1)

            # With no screenshot binding, nothing is shot.
            self.assertEqual(self.shoot(root, run_dir, "main", head, snapshot(root, None))["verdict"],
                             "none")


if __name__ == "__main__":
    unittest.main()
