"""Tests for `agent_tools.delivery.look_shoot` (issue 2169): the shoot of a look's pictures.

The project's screenshot command runs at the integration branch tip and at the head, each in a
throwaway detached checkout under the run directory, against a real git repository. The resolver
is the seam: its snapshot is stood in for, since adopting a whole project proves nothing about
the shoot.
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import pictures, sprints
from agent_tools.delivery import look_marker, look_shoot
from tests.engine_fixture import PNG_SOURCE, SCREENSHOTS

TIER = "integration"

REPO_ROOT = Path(__file__).resolve().parent.parent

STUB = PNG_SOURCE + (
    "from pathlib import Path\n"
    "mark = Path('marker.txt').read_text()\n"
    "out = Path('shots')\n"
    "out.mkdir(exist_ok=True)\n"
    "for name in ('a.png', 'b.png'):\n"
    "    (out / name).write_bytes(png((mark + name).encode()))\n"
)


def identified(items):
    """`items` with the `id` the shoot records for each: the sha256 of the file's bytes now on disk (issue 2707)."""
    return [{**item, "id": hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest()} for item in items]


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
    def shoot(self, root, run_dir, tip, head, resolved, states="desk-rows"):
        out = io.StringIO()
        with mock.patch.object(look_shoot.resolve_project, "resolve", return_value=resolved), \
                contextlib.redirect_stdout(out):
            code = look_shoot.main(["shoot", "--repo-root", str(root), "--integration-branch", tip,
                                    "--head", head, "--run-dir", str(run_dir), "--states", states])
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
            self.assertEqual(result["look"], {"head": head, "pictures": identified([
                {"kind": "before", "path": str(shot / "before" / "a.png")},
                {"kind": "after", "path": str(shot / "after" / "a.png")},
                {"kind": "picture", "path": str(shot / "before" / "b.png")},
                {"kind": "picture", "path": str(shot / "after" / "b.png")}])})
            for name, note in ((shot / "before" / "a.png", b"beforea.png"), (shot / "after" / "b.png", b"afterb.png")):
                data = name.read_bytes()
                pictures.checked_png(data)
                self.assertIn(b"note\0" + note, data)
            self.assertEqual(sorted(p.name for p in (shot / "before").iterdir()), ["a.png", "b.png"])
            self.assertEqual(sorted(p.name for p in (shot / "after").iterdir()), ["a.png", "b.png"])
            self.assertEqual([p.name for p in look.iterdir()], [head])
            self.assertEqual(git(root, "worktree", "list", "--porcelain").count("worktree "), 1)

            # With no screenshot binding, nothing is shot.
            self.assertEqual(self.shoot(root, run_dir, "main", head, snapshot(root, None))["verdict"],
                             "none")

    def failure(self, stub, tracked=None):
        """Shoot a fixture whose stub is `stub`; the result, with `look/<head>/` and the run's look folder."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "project"
            root.mkdir()
            run_dir = Path(tmp).resolve() / "run"
            git(root, "init", "-q", "-b", "main")
            (root / "stub.py").write_text(stub, encoding="utf-8")
            git(root, "add", "stub.py")
            if tracked:
                (root / "shots").mkdir()
                (root / "shots" / tracked).write_bytes(b"tracked")
                git(root, "add", "-f", f"shots/{tracked}")
            git(root, "commit", "-q", "-m", "tip")
            head = git(root, "rev-parse", "HEAD")
            result = self.shoot(root, run_dir, "main", head,
                                snapshot(root, {"command": "shoot", "output": "shots"}))
            look = run_dir / "look"
            self.assertFalse((look / head).exists())
            self.assertEqual(sorted(p.name for p in look.iterdir()) if look.exists() else [], [])
            self.assertEqual(git(root, "worktree", "list", "--porcelain").count("worktree "), 1)
            return head, result

    def test_a_failing_command_or_a_card_limit_is_a_failure_with_its_reason_and_no_pictures(self):
        self.assertEqual((look_shoot.MAX_PICTURES, look_shoot.MAX_BYTES),
                         (sprints.MAX_PICTURES, pictures.MAX_BYTES))
        write = PNG_SOURCE + ("from pathlib import Path\n"
                              "out = Path('shots')\nout.mkdir(exist_ok=True)\n")
        png = "png(b'x')"
        cases = {
            "exit": ("import sys\nsys.stderr.write('warming\\nboom\\n')\nsys.exit(3)\n",
                     "the before run exited 3: boom"),
            "nothing": ("pass\n", "the before run wrote no PNG"),
            "eleven": (write + f"for n in range(11):\n    (out / f'p{{n:02}}.png').write_bytes({png})\n",
                       "wrote 11 pictures, a look card holds at most 8"),
            "big": (write + f"(out / 'a.png').write_bytes({png})\n"
                    f"(out / 'b.png').write_bytes({png} + bytes({2 * 1024 * 1024}))\n",
                    "the before run's b.png is over 2 MiB"),
            "not png": (write + "(out / 'a.png').write_bytes(b'GIF89a')\n",
                        "the before run's a.png is not a picture the console takes: "
                        + pictures.SIGNATURE_WRONG),
            "signature only": (write + "(out / 'a.png').write_bytes(b'\\x89PNG\\r\\n\\x1a\\n' + bytes(40))\n",
                               "the before run's a.png is not a picture the console takes: "
                               + pictures.HEADER_UNREADABLE),
            "output removed": (write + "import shutil\nshutil.rmtree(out)\n",
                               "the before run's output shots could not be read: No such file or directory"),
            "output replaced by a link": (
                write + "import os, shutil, tempfile\nshutil.rmtree(out)\n"
                "os.symlink(tempfile.mkdtemp(), out)\n",
                "the before run's output shots goes through a symbolic link"),
        }
        for label, (stub, reason) in cases.items():
            with self.subTest(label):
                head, result = self.failure(stub)
                self.assertEqual(result, {"verdict": "failed", "look": {"head": head, "reason": reason}})
        with self.subTest("non-UTF-8 diagnostics"):
            head, result = self.failure("import sys\nsys.stderr.buffer.write(b'bad \\xff\\xfe\\n')\nsys.exit(4)\n")
            self.assertEqual(result, {"verdict": "failed", "look": {
                "head": head, "reason": "the before run exited 4: bad \ufffd\ufffd"}})
        with self.subTest("tracked output"):
            head, result = self.failure(STUB, tracked="old.png")
            self.assertEqual(result["verdict"], "failed")
            self.assertNotIn("pictures", result["look"])
            self.assertIn("holds tracked files", result["look"]["reason"])

    def repository(self, tmp, files, links=()):
        """A repository at `tmp/project` with `files` and the symbolic `links` (name, target) committed; its head."""
        root = Path(tmp).resolve() / "project"
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        for name, text in files.items():
            (root / name).write_text(text, encoding="utf-8")
            git(root, "add", name)
        for name, target in links:
            (root / name).symlink_to(target)
            git(root, "add", name)
        git(root, "commit", "-q", "-m", "tip")
        return root, git(root, "rev-parse", "HEAD")

    def test_an_output_behind_a_symbolic_link_fails_the_shoot_and_deletes_nothing_outside_the_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve() / "outside"
            (outside / "shots").mkdir(parents=True)
            (outside / "shots" / "keep.png").write_bytes(b"keep")
            root, head = self.repository(tmp, {"stub.py": STUB, "marker.txt": "m"}, [("link", str(outside))])
            result = self.shoot(root, Path(tmp).resolve() / "run", "main", head,
                                snapshot(root, {"command": "shoot", "output": "link/shots"}))
            self.assertEqual(result, {"verdict": "failed", "look": {
                "head": head, "reason": "the before run's output link/shots goes through a symbolic link"}})
            self.assertEqual((outside / "shots" / "keep.png").read_bytes(), b"keep")

    def test_a_shoot_prunes_no_worktree_registration_but_its_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, head = self.repository(tmp, {"stub.py": STUB, "marker.txt": "m"})
            run_dir = Path(tmp).resolve() / "run"
            other = Path(tmp).resolve() / "other-volume" / "checkout"
            git(root, "worktree", "add", "-q", "--detach", str(other), head)
            shutil.rmtree(other)  # a worktree on a volume that is not mounted
            leftover = run_dir / "look" / f"checkout-{head}"
            git(root, "worktree", "add", "-q", "--detach", str(leftover), head)
            shutil.rmtree(leftover)  # a killed run's checkout, registered and gone
            result = self.shoot(root, run_dir, "main", head,
                                snapshot(root, {"command": "shoot", "output": "shots"}))
            self.assertEqual(result["verdict"], "shot")
            registered = git(root, "worktree", "list", "--porcelain")
            self.assertIn(str(other), registered)
            self.assertNotIn(str(leftover), registered)

    def test_both_runs_receive_the_look_states_their_entry_does_not_declare(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, head = self.repository(tmp, {"stub.py": SCREENSHOTS["states"]})
            run_dir = Path(tmp).resolve() / "run"
            resolved = snapshot(root, {"command": "shoot", "output": "shots"})
            self.assertEqual(resolved["bindings"]["commands"]["shoot"]["env"], [])
            result = self.shoot(root, run_dir, "main", head, resolved, "stopped-runs,desk-rows")
            self.assertEqual(result["verdict"], "shot")
            shot = run_dir / "look" / head
            for run in ("before", "after"):
                self.assertEqual(sorted(p.name for p in (shot / run).iterdir()),
                                 ["desk-rows-w.png", "stopped-runs-w.png"])
                for path in (shot / run).iterdir():
                    self.assertIn(b"note\0stopped-runs,desk-rows", path.read_bytes())
            shutil.rmtree(run_dir)
            for states in ("", "Desk", "a,b,c", "a,,b"):
                with self.subTest(states=states):
                    if states:
                        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                            self.shoot(root, run_dir, "main", head, resolved, states)
                        self.assertEqual(raised.exception.code, 2)
                    else:
                        self.assertEqual(self.shoot(root, run_dir, "main", head, resolved, states),
                                         {"verdict": "none"})
                    self.assertFalse((run_dir / "look").exists())


    def test_a_state_new_at_the_head_gives_an_after_only_look(self):
        stub = PNG_SOURCE + (
            "from pathlib import Path\n"
            "out = Path('shots')\n"
            "out.mkdir(exist_ok=True)\n"
            "if Path('new-state.txt').exists():\n"
            "    (out / 'new-w.png').write_bytes(png(b'new'))\n"
            "    (out / 'new-x.png').write_bytes(png(b'new'))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root, tip = self.repository(tmp, {"stub.py": stub})
            git(root, "checkout", "-q", "-b", "issue")
            (root / "new-state.txt").write_text("x", encoding="utf-8")
            git(root, "add", "new-state.txt")
            git(root, "commit", "-q", "-m", "head")
            head = git(root, "rev-parse", "HEAD")
            run_dir = Path(tmp).resolve() / "run"
            resolved = snapshot(root, {"command": "shoot", "output": "shots"})
            result = self.shoot(root, run_dir, "main", head, resolved)
            shot = run_dir / "look" / head
            expected = identified([{"kind": "after", "path": str(shot / "after" / "new-w.png")},
                                   {"kind": "picture", "path": str(shot / "after" / "new-x.png")}])
            self.assertEqual(result, {"verdict": "shot", "look": {"head": head, "pictures": expected}})
            self.assertEqual(list((shot / "before").iterdir()), [])
            self.assertEqual(look_shoot.shot_pictures(str(run_dir), head), expected)
            self.assertEqual(look_shoot.before_ran(expected), {"before_ran": []})  # no picture at main: it cannot be told
            (shot / "after" / "new-x.png").write_bytes(b"swapped after the shoot")  # issue 2707: the ids stay the shoot's
            with self.assertRaises(look_shoot.Replaced):
                look_shoot.shot_pictures(str(run_dir), head)
        head, result = self.failure("pass\n")
        self.assertEqual(result, {"verdict": "failed", "look": {"head": head, "reason": "the before run wrote no PNG"}})

    def test_an_after_run_that_wrote_no_picture_while_the_before_run_did_fails_the_shoot(self):
        stub = PNG_SOURCE + (
            "from pathlib import Path\n"
            "out = Path('shots')\n"
            "out.mkdir(exist_ok=True)\n"
            "if not Path('new-state.txt').exists():\n"
            "    (out / 'old-w.png').write_bytes(png(b'old'))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root, tip = self.repository(tmp, {"stub.py": stub})
            git(root, "checkout", "-q", "-b", "issue")
            (root / "new-state.txt").write_text("x", encoding="utf-8")
            git(root, "add", "new-state.txt")
            git(root, "commit", "-q", "-m", "head")
            head = git(root, "rev-parse", "HEAD")
            result = self.shoot(root, Path(tmp).resolve() / "run", "main", head,
                                snapshot(root, {"command": "shoot", "output": "shots"}))
        self.assertEqual(result, {"verdict": "failed", "look": {"head": head, "reason": "the after run wrote no PNG"}})

    def test_runs_that_wrote_pictures_under_no_common_name_fail_the_shoot_with_the_names(self):
        """No picture would have its before: a card could not carry them, so the shoot says so instead of stopping on them."""
        stub = PNG_SOURCE + (
            "from pathlib import Path\n"
            "out = Path('shots')\n"
            "out.mkdir(exist_ok=True)\n"
            "name = 'new-w.png' if Path('new-state.txt').exists() else 'old-w.png'\n"
            "(out / name).write_bytes(png(name.encode()))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root, tip = self.repository(tmp, {"stub.py": stub})
            git(root, "checkout", "-q", "-b", "issue")
            (root / "new-state.txt").write_text("x", encoding="utf-8")
            git(root, "add", "new-state.txt")
            git(root, "commit", "-q", "-m", "head")
            head = git(root, "rev-parse", "HEAD")
            run_dir = Path(tmp).resolve() / "run"
            result = self.shoot(root, run_dir, "main", head, snapshot(root, {"command": "shoot", "output": "shots"}))
            self.assertFalse((run_dir / "look" / head).exists())
        self.assertEqual(result, {"verdict": "failed", "look": {"head": head, "reason": (
            "the before run wrote old-w.png and the after run new-w.png: no picture name is in both runs, so no picture has its before "
            "(a recipe names a picture <state>-<width>.png and writes only the states in LOOK_STATES)")}})

    def test_the_shoot_and_the_lint_accept_the_same_state_lists(self):
        """Issue 2707: one grammar and one limit, so a list the lint passes is a list the shoot takes."""
        for text in ("a", "a,b", "2up,b-2", "a,b,c", "a,,b", "a,a", "", "Desk", "-a", "a b", "a,b-", "a,\u00e9"):
            with self.subTest(text=text):
                line = f"- [ ] [human] before merge: the page — measured: the owner\n  look states: {text}\n"
                linted = bool(text) and not look_marker.states_refusals(line)
                parser = look_shoot.build_parser()
                with contextlib.redirect_stderr(io.StringIO()):
                    try:
                        look_shoot.states_of(text, parser)
                        shot = True
                    except SystemExit:
                        shot = False
                self.assertEqual(shot, linted or not text)

    def test_a_new_state_is_never_paired_with_another_states_before_picture(self):
        """Issue 2707: the pair is the first file name both runs wrote; a state only the head wrote stays unpaired."""
        stub = PNG_SOURCE + (
            "from pathlib import Path\n"
            "out = Path('shots')\n"
            "out.mkdir(exist_ok=True)\n"
            "names = ['settings-390.png']\n"
            "if Path('new-state.txt').exists():\n"
            "    names.append('dashboard-390.png')\n"
            "for name in names:\n"
            "    (out / name).write_bytes(png(name.encode()))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root, _tip = self.repository(tmp, {"stub.py": stub})
            git(root, "checkout", "-q", "-b", "issue")
            (root / "new-state.txt").write_text("x", encoding="utf-8")
            git(root, "add", "new-state.txt")
            git(root, "commit", "-q", "-m", "head")
            head = git(root, "rev-parse", "HEAD")
            run_dir = Path(tmp).resolve() / "run"
            resolved = snapshot(root, {"command": "shoot", "output": "shots"})
            result = self.shoot(root, run_dir, "main", head, resolved)
            shot = run_dir / "look" / head
            expected = identified([{"kind": "before", "path": str(shot / "before" / "settings-390.png")},
                                   {"kind": "after", "path": str(shot / "after" / "settings-390.png")},
                                   {"kind": "picture", "path": str(shot / "after" / "dashboard-390.png")}])
            self.assertEqual(result["look"]["pictures"], expected)
            self.assertEqual(look_shoot.shot_pictures(str(run_dir), head), expected)
            # The stop says the before run ran `settings` (it took a picture) and names no other state.
            self.assertEqual(look_shoot.before_ran(expected), {"before_ran": ["settings"]})

    def test_a_listing_with_every_state_pictured_at_main_adds_no_before_ran(self):
        items = [{"kind": "before", "path": "/r/look/h/before/desk-rows-390.png"},
                 {"kind": "after", "path": "/r/look/h/after/desk-rows-390.png"}]
        self.assertEqual(look_shoot.before_ran(items), {})


    def test_ready_says_whether_a_look_has_anything_to_shoot_before_any_slot_is_held(self):
        declared = snapshot(Path("/p"), {"command": "shoot", "output": "shots"})

        def ready(resolved, states):
            out = io.StringIO()
            with mock.patch.object(look_shoot.resolve_project, "resolve", return_value=resolved), \
                    mock.patch.object(look_shoot, "run_in_checkout", side_effect=AssertionError("ready shoots nothing")), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(look_shoot.main(["ready", "--repo-root", "/p", "--states", states]), 0)
            return json.loads(out.getvalue())

        self.assertEqual(ready(declared, "desk-rows,stopped-runs"), {"verdict": "ready"})
        self.assertEqual(ready(declared, ""), {"verdict": "none"})  # a look with no states line
        self.assertEqual(ready(snapshot(Path("/p"), None), "desk-rows"), {"verdict": "none"})  # a project with no screenshot binding

    def test_this_repositorys_contract_binds_the_look_screenshots_recipe(self):
        # The platform manifest is the checkout's own: a hosted run activates no installed platform.
        with mock.patch.dict(os.environ, {"AGENT_PLATFORM_ROOT": str(REPO_ROOT / "home/common/agent-skills")}):
            resolved = look_shoot.resolve_project.resolve(str(REPO_ROOT))
            verdict = look_shoot.ready(str(REPO_ROOT), "desk-rows")
        screenshot = resolved["bindings"]["workflow"].get("screenshot")
        self.assertEqual(screenshot, {"command": "look-screenshots", "output": ".look-screenshots"})
        argv = resolved["bindings"]["commands"][screenshot["command"]]["argv"]
        self.assertEqual(argv, ["just", "look-screenshots", ".look-screenshots"])
        self.assertEqual(argv[-1], screenshot["output"])
        self.assertEqual(verdict, {"verdict": "ready"})

    def test_a_file_name_that_is_no_state_name_is_no_reported_page_state(self):
        items = [{"kind": "before", "path": "/r/look/h/before/Settings Page-390.png"},
                 {"kind": "before", "path": "/r/look/h/before/-390.png"},
                 {"kind": "before", "path": "/r/look/h/before/desk-rows-390.png"},
                 {"kind": "after", "path": "/r/look/h/after/desk-rows-390.png"},
                 {"kind": "after", "path": "/r/look/h/after/new-state-390.png"}]
        self.assertEqual(look_shoot.before_ran(items), {"before_ran": ["desk-rows"]})


if __name__ == "__main__":
    unittest.main()
