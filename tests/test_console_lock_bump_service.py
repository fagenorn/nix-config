"""The console process runs the lock bump pass beside the service: flags, loop and one line per step.

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import approve
from agent_tools.console import console as console_module
from agent_tools.delivery import proof_watch
from agent_tools.project_contract import agent_platform, lock_bump
from agent_tools.project_contract.lock_bump_tree import BumpRefused, GitBuilder
from agent_tools.system import forge_api
from tests.test_console_lock_bump import ENTRIES, REV_B, FakeBuilder, FakeForge, FakeTracker
from tests.accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # a case builds a sandbox git repository and runs git

FLAGS = ["--lock-bump-project", "fagenorn/engine-fixture", "--lock-bump-branch", "main",
         "--platform-repo", "fagenorn/nix-config"]


def bump_threads():
    return [thread for thread in threading.enumerate() if thread.name == lock_bump.LOCK_BUMP_THREAD]


def watch_threads():
    return [thread for thread in threading.enumerate() if thread.name == proof_watch.WATCH_THREAD]


class StubService:
    """A console service that is asked to stop as soon as it starts."""

    built = []
    closed = []
    handlers = []

    def __init__(self, *args, **kwargs):
        StubService.built.append(self)
        self.address = ("127.0.0.1", 1)

    def start(self):
        for handler in StubService.handlers:
            handler()

    def close(self):
        StubService.closed.append(self)


class RecordingBumper:
    constructed = []
    called = threading.Event()
    cancels = []

    def __init__(self, *args, **kwargs):
        RecordingBumper.constructed.append((args, kwargs))

    def __call__(self, cancel):
        RecordingBumper.cancels.append(cancel)
        RecordingBumper.called.set()
        return []


class RecordingWatcher:
    constructed = []
    called = threading.Event()
    cancels = []

    def __init__(self, *args, **kwargs):
        RecordingWatcher.constructed.append((args, kwargs))

    def __call__(self, cancel):
        RecordingWatcher.cancels.append(cancel)
        RecordingWatcher.called.set()
        cancel.wait(5)
        time.sleep(0.3)  # a pass that ends after the stop: only a join sees the thread gone
        return []


class ConsoleMainTest(unittest.TestCase):
    def setUp(self):
        for holder in (StubService.built, StubService.closed, StubService.handlers,
                       RecordingBumper.constructed, RecordingBumper.cancels,
                       RecordingWatcher.constructed, RecordingWatcher.cancels):
            holder.clear()
        RecordingBumper.called.clear()
        RecordingWatcher.called.clear()
        self.starts = []
        self.watch_starts = []

        def start(bumper, stop, seconds=lock_bump.LOCK_BUMP_SECONDS):
            self.starts.append(bumper)
            return real_start(bumper, stop, seconds)

        def watch_start(watcher, stop, seconds=proof_watch.WATCH_SECONDS):
            self.watch_starts.append(watcher)
            return real_watch_start(watcher, stop, seconds)

        real_start = lock_bump.start
        real_watch_start = proof_watch.start
        for patch in (mock.patch.object(console_module.service, "ConsoleService", StubService),
                      mock.patch.object(console_module.lock_bump, "Bumper", RecordingBumper),
                      mock.patch.object(console_module.lock_bump, "start", start),
                      mock.patch.object(console_module.proof_watch, "Watcher", RecordingWatcher),
                      mock.patch.object(console_module.proof_watch, "start", watch_start),
                      mock.patch.object(console_module.signal, "signal",
                                        side_effect=lambda number, handler: StubService.handlers.append(
                                            lambda: handler(number, None)))):
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, argv):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return console_module.main(argv)

    def test_the_lock_bump_flags_run_the_bumper_beside_the_service_until_stopped(self):
        self.assertEqual(self.main(["--port", "0", *FLAGS]), 0)
        self.assertEqual(RecordingBumper.constructed,
                         [(("fagenorn/engine-fixture", "main", "fagenorn/nix-config"), {})])
        self.assertTrue(RecordingBumper.called.wait(5))
        self.assertTrue(RecordingBumper.cancels[0].is_set())
        self.assertEqual(bump_threads(), [])
        self.assertEqual(len(StubService.closed), 1)

    def test_the_lock_bump_flags_also_run_the_proof_watch_until_stopped(self):
        self.assertEqual(self.main(["--port", "0", *FLAGS]), 0)
        self.assertEqual(RecordingWatcher.constructed,
                         [(("fagenorn/engine-fixture", "fagenorn/nix-config"), {})])
        self.assertTrue(RecordingWatcher.called.wait(5))
        self.assertTrue(RecordingWatcher.cancels[0].is_set())
        self.assertEqual(watch_threads(), [])

    def test_without_the_flags_no_bumper_is_built(self):
        self.assertEqual(self.main(["--port", "0"]), 0)
        self.assertEqual((RecordingBumper.constructed, self.starts), ([], []))
        self.assertEqual((RecordingWatcher.constructed, self.watch_starts), ([], []))

    def test_a_partial_flag_set_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as raised:
            self.main(FLAGS[:2])
        self.assertEqual((raised.exception.code, StubService.built), (2, []))

    def test_a_project_that_is_not_a_slug_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as raised:
            self.main(["--lock-bump-project", "fixture", *FLAGS[2:]])
        self.assertEqual((raised.exception.code, StubService.built), (2, []))


class LoopTest(unittest.TestCase):
    def test_the_loop_passes_at_once_and_stops_with_its_event(self):
        stop, called, seen = threading.Event(), threading.Event(), []

        def bumper(cancel):
            seen.append(cancel)
            called.set()

        thread = lock_bump.start(bumper, stop, seconds=3600)
        self.assertTrue(called.wait(5))
        self.assertEqual(seen, [stop])
        stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_a_failing_pass_is_one_line_and_the_loop_goes_on(self):
        stop, second, calls = threading.Event(), threading.Event(), []

        def bumper(cancel):
            calls.append(cancel)
            if len(calls) == 1:
                raise RuntimeError("boom")
            second.set()

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            thread = lock_bump.start(bumper, stop, seconds=0.01)
            self.assertTrue(second.wait(5))
            stop.set()
            thread.join(5)
        self.assertIn("console: lock_bump_loop_failed RuntimeError: boom", err.getvalue())


class BumperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = io.StringIO()
        self.builder = FakeBuilder()

    def bumper(self, registry=lambda: ENTRIES):
        return lock_bump.Bumper(
            "octo/fixture", "main", "octo/platform", forge=FakeForge(), tracker=FakeTracker(),
            builder=self.builder, registry=registry, latest=lambda: REV_B,
            state_path=self.tmp / "lock-bumps.json", cards_path=self.tmp / "lock-bump-cards.json", out=self.out)

    def test_each_step_is_one_line(self):
        self.bumper()(threading.Event())
        self.assertEqual(self.out.getvalue(), f"console: lock_bump octo/fixture opened {REV_B[:12]} 7 -\n")

    def test_a_refused_pass_is_one_failed_line_and_no_steps(self):
        reason = "the remote origin of /srv/fixture is not octo/fixture"
        self.builder.pin = mock.Mock(side_effect=lock_bump.BumpRefused(reason))
        self.assertEqual(self.bumper()(threading.Event()), [])
        self.assertEqual(self.out.getvalue().splitlines()[0],
                         f"console: lock_bump_failed octo/fixture BumpRefused: {reason}")

    def test_an_unreadable_registry_is_one_failed_line(self):
        def unreadable():
            raise agent_platform.PlatformManifestError("registry", [{"pointer": "", "message": "x"}])

        self.assertEqual(self.bumper(unreadable)(threading.Event()), [])
        self.assertTrue(self.out.getvalue().startswith("console: lock_bump_failed octo/fixture PlatformManifestError: "))
        self.assertEqual(len(self.out.getvalue().splitlines()), 1)

    def test_a_cancelled_pass_prints_nothing(self):
        self.builder.pin = mock.Mock(side_effect=approve.Cancelled())
        self.assertEqual(self.bumper()(threading.Event()), [])
        self.assertEqual(self.out.getvalue(), "")


def run_git(*args, cwd=None):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise AssertionError(f"git {args}: {done.stdout}{done.stderr}")
    return done.stdout.strip()


class RefusalCardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        isolation = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        isolation.start()
        self.addCleanup(isolation.stop)
        self.origin = self.tmp / "origin.git"
        self.seed = self.tmp / "seed"
        self.root = self.tmp / "root"
        run_git("init", "--bare", "-q", "-b", "main", str(self.origin))
        run_git("init", "-q", "-b", "main", str(self.seed))
        for key, value in (("user.name", "Test"), ("user.email", "t@example.com")):
            run_git("config", key, value, cwd=self.seed)
        run_git("remote", "add", "origin", str(self.origin), cwd=self.seed)
        self.publish("README.md", "one\n")
        run_git("clone", "-q", str(self.origin), str(self.root))
        self.forge = FakeForge()
        self.tracker = FakeTracker()
        self.out = io.StringIO()
        self.cards_path = self.tmp / "lock-bump-cards.json"

    def publish(self, name, text):
        (self.seed / name).write_text(text)
        run_git("add", name, cwd=self.seed)
        run_git("commit", "-q", "-m", f"add {name}", cwd=self.seed)
        run_git("push", "-q", "origin", "main", cwd=self.seed)

    def bumper(self, builder=None):
        return lock_bump.Bumper(
            "octo/fixture", "main", "octo/platform", forge=self.forge, tracker=self.tracker,
            builder=builder or GitBuilder("octo/platform", origin_check=lambda root, slug: None, timeout=30),
            registry=lambda: [{"project_id": "octo/fixture", "root": str(self.root)}], latest=lambda: REV_B,
            state_path=self.tmp / "lock-bumps.json", cards_path=self.cards_path, out=self.out)

    def lines(self, prefix):
        return [line for line in self.out.getvalue().splitlines() if line.startswith(prefix)]

    def test_a_tree_without_a_lock_raises_one_card_over_two_passes(self):
        self.bumper()(threading.Event())
        self.publish("second.txt", "two\n")
        self.bumper()(threading.Event())
        self.assertEqual(len(self.tracker.cards), 1)
        card = self.tracker.cards[0]
        self.assertEqual(card.title, "The lock bump of octo/fixture is refused: the lock read failed")
        self.assertIn("devenv.lock", card.question)
        self.assertIn("octo/fixture", card.question)
        self.assertEqual(len(self.lines("console: lock_bump_failed octo/fixture BumpRefused: the lock read failed")), 2)
        self.assertEqual(self.lines("console: lock_bump_card "), [f"console: lock_bump_card octo/fixture {card.key}"])

    def test_a_new_cause_raises_its_own_card(self):
        self.bumper()(threading.Event())

        def refuse(root, slug):
            raise BumpRefused(f"the remote origin of {root} is not {slug}")

        self.bumper(GitBuilder("octo/platform", origin_check=refuse, timeout=30))(threading.Event())
        self.assertEqual(len(self.tracker.cards), 2)
        first, second = self.tracker.cards
        self.assertNotEqual(first.key, second.key)
        self.assertTrue(second.title.startswith("The lock bump of octo/fixture is refused: the remote origin of "))
        self.assertTrue(second.title.endswith(" is not octo/fixture"))

    def test_a_card_that_was_not_raised_is_raised_on_the_next_pass(self):
        self.tracker.card_answer = False
        self.bumper()(threading.Event())
        self.assertEqual(self.lines("console: lock_bump_card "), [])
        self.tracker.card_answer = True
        self.bumper()(threading.Event())
        self.assertEqual(len(self.tracker.cards), 2)
        self.assertEqual(len(self.lines("console: lock_bump_card ")), 1)
        self.assertEqual(lock_bump.read_cards(self.cards_path), {"octo/fixture": [self.tracker.cards[0].key]})

    def test_a_pass_that_is_not_refused_clears_the_cause(self):
        self.bumper()(threading.Event())
        self.bumper(FakeBuilder(pin_answer=REV_B))(threading.Event())
        self.assertEqual(lock_bump.read_cards(self.cards_path), {})
        self.bumper()(threading.Event())
        self.assertEqual(len(self.tracker.cards), 2)
        self.assertEqual(self.tracker.cards[0].key, self.tracker.cards[1].key)

    def test_a_forge_error_raises_no_card(self):
        builder = FakeBuilder()
        builder.pin = mock.Mock(side_effect=forge_api.ForgeError("gh_failed", "boom"))
        self.bumper(builder)(threading.Event())
        self.assertEqual(self.tracker.cards, [])
        self.assertEqual(len(self.lines("console: lock_bump_failed octo/fixture ForgeError: ")), 1)

    def test_the_cause_ignores_commit_names(self):
        self.assertEqual(
            lock_bump.refusal_cause("the lock read failed: fatal: path 'devenv.lock' does not exist in "
                                    "'d2984acfe4130e7a0a9793a285e9611e47162abf'"), "the lock read failed")
        self.assertEqual(lock_bump.refusal_cause("the bump branch is at 0123456789ab, not at ba9876543210"),
                         "the bump branch is at <commit>, not at <commit>")
        message = "the lock read failed: fatal: x"
        card = lock_bump.refusal_card("a/b", message)
        self.assertNotEqual(card.key, lock_bump.refusal_card("c/d", message).key)
        self.assertEqual(card.body.splitlines()[0], lock_bump.CARD_MARKER.format(project="a/b", key=card.key))
        self.assertEqual(card.marker, lock_bump.CARD_MARKER.format(project="a/b", key=card.key))
        self.assertEqual(card.question, f"The lock bump of a/b is refused on every pass: {message}")

    def test_a_damaged_card_record_reads_as_empty(self):
        self.cards_path.write_bytes(b"{not json")
        self.assertEqual(lock_bump.read_cards(self.cards_path), {})
        self.cards_path.write_text(json.dumps({"format": 1, "raised": {"a/b": [3]}}))
        self.assertEqual(lock_bump.read_cards(self.cards_path), {})

    def test_the_platform_tracker_raises_the_card_on_a_marked_issue(self):
        card = lock_bump.refusal_card("octo/fixture", "the lock read failed: fatal: x")
        marked, post = mock.Mock(return_value=41), mock.Mock(return_value=True)
        tracker = lock_bump.PlatformTracker("octo/platform", marked=marked, post=post)
        cancel = threading.Event()
        self.assertTrue(tracker.raise_card(card, cancel))
        marked.assert_called_once_with("octo/platform", marker=card.marker, title=card.title, body=card.body)
        post.assert_called_once_with("octo/platform", 41, holder="console/lock-bump", question=card.question,
                                     options=card.options, prog="lock-bump", cancel=cancel)
        marked = mock.Mock(side_effect=forge_api.ForgeError("gh_failed", "x"))
        post = mock.Mock(return_value=True)
        tracker = lock_bump.PlatformTracker("octo/platform", marked=marked, post=post)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(tracker.raise_card(card, cancel))
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
