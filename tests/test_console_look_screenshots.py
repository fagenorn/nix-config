"""The look recipe's picture module: the named states at 1440 and 390 px, one folder per run (#2708).

Run: just console-browser-tests
"""
import contextlib
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from . import console_look_screenshots as look, console_screenshots as shots
from .console_look_screenshots import known_moments
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .console_browser import chromium_or_skip

TIER = "integration"  # a real Chromium shoots a fixture console in a child process

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_module(out: Path, states: str | None) -> subprocess.CompletedProcess:
    env = {name: value for name, value in os.environ.items() if name != "LOOK_STATES"}
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT / "python"), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    if states is not None:
        env["LOOK_STATES"] = states
    return subprocess.run([sys.executable, "-m", "tests.console_look_screenshots", "--out", str(out)],
                          cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=600)


class LookScreenshotsTest(unittest.TestCase):
    def test_two_known_states_and_an_unknown_one_leave_the_same_four_pictures_on_each_of_two_runs(self) -> None:
        chromium_or_skip(self)
        names = ["desk-rows-1440.png", "desk-rows-390.png", "stopped-runs-1440.png", "stopped-runs-390.png"]
        digests = []
        with tempfile.TemporaryDirectory() as tmp:
            for run in ("first", "second"):
                out = Path(tmp) / run
                done = run_module(out, "desk-rows,stopped-runs,no-such-state")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(sorted(path.name for path in out.iterdir()), names)
                digests.append({name: hashlib.sha256((out / name).read_bytes()).hexdigest() for name in names})
        self.assertEqual(digests[0], digests[1])

    def test_a_desk_moment_name_hands_the_moment_shooter_that_number_at_both_widths_and_prints_its_pictures(self) -> None:
        # Replaces a Chromium-backed run of the module (it added a playwright skip the allowed-skips table does not
        # list); the fault it catches is the same: a `desk-moment-<n>` name never reaching the moment shooter, or a
        # made-up one reaching it. The shooter itself is judged by `console_screenshot_desk_moments`' own tests.
        out = Path("out-folder")
        pictures = [out / "desk-moment-10-1440.png", out / "desk-moment-10-390.png"]
        printed = io.StringIO()
        with mock.patch.object(look, "shoot_desk_moments", return_value=(pictures, [])) as shoot, \
                mock.patch.object(shots, "capture") as capture, \
                mock.patch.dict(os.environ, {"LOOK_STATES": "desk-moment-10,desk-moment-99"}), \
                contextlib.redirect_stdout(printed):
            code = look.main(["--out", str(out)])
        self.assertEqual(code, 0)
        shoot.assert_called_once_with(out, look.WIDTHS, False, [10])
        capture.assert_not_called()
        self.assertEqual(printed.getvalue().splitlines(), [str(path) for path in pictures])

    def test_the_moments_a_list_names_are_the_known_desk_moments_once_each(self) -> None:
        self.assertEqual(known_moments("desk-rows, desk-moment-10,desk-moment-9,desk-moment-10,desk-moment-99,desk-moment-x"), [10, 9])

    def test_an_unset_or_empty_list_exits_non_zero_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for states in (None, ""):
                out = Path(tmp) / f"out-{states!r}"
                done = run_module(out, states)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertEqual(len(done.stderr.strip().splitlines()), 1)
                self.assertFalse(out.exists())

    def test_the_recipe_hands_the_module_an_output_path_with_shell_characters_unchanged(self) -> None:
        just = shutil.which("just")
        self.assertIsNotNone(just, "just is not on PATH")
        path = 'out $HOME/"q" \'s'
        dry = subprocess.run([just, "--dry-run", "look-screenshots", path], cwd=REPO_ROOT, capture_output=True, text=True)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        line = next(line for line in dry.stderr.splitlines() if "tests.console_look_screenshots" in line)
        words = subprocess.run(["bash", "-c", "printf '%s\\n' " + line.split(" --out ", 1)[1]],
                               capture_output=True, text=True)
        self.assertEqual(words.stdout, path + "\n", words.stderr)

    def test_a_failed_chromium_launch_leaves_no_output_folder(self) -> None:
        class Fault(Exception):
            pass

        class Chromium:
            def launch(self, **_):
                raise Fault("no browser here")

        @contextlib.contextmanager
        def sync_playwright():
            yield types.SimpleNamespace(chromium=Chromium())

        fake = types.ModuleType("playwright.sync_api")
        fake.Error, fake.sync_playwright = Fault, sync_playwright
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"), "playwright.sync_api": fake}):
            out = Path(tmp) / "out"
            with self.assertRaises(shots.Unavailable):
                shots.capture(out, states=["desk-rows"], widths=(390,), home=Path(tmp) / "home")
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
