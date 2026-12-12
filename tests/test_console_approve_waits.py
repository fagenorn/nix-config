"""The approve case's quick shutdown, publish-woken waits, copied reconcile repository (#1615) and a saved contract's signing failure (#1095).

Run: just agent-workflow-tests
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socketserver
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import approve, service

from . import approve_case_support as case_support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1052)
from .approve_case_support import PENDING, awaited, reconciled
from . import test_console_approve_service as approve_service
from . import test_console_register_service as register_service
from .test_console_approve_service import ApproveCase
from .test_console_register_service import READY, Case, Fake, git, reconcile_repository

TIER = "integration"  # every case runs the approve service against git repositories and a served socket


class QuickShutdownTest(ApproveCase):
    def watch_polls(self):
        seen = []
        changed = threading.Condition()

        class Recording(socketserver._ServerSelector):
            def select(self, timeout=None):
                with changed:
                    seen.append((next(iter(self.get_map().values())).fileobj, timeout))
                    changed.notify_all()
                return super().select(timeout)

        patcher = mock.patch.object(socketserver, "_ServerSelector", Recording)
        patcher.start()
        self.addCleanup(patcher.stop)

        def served(server):
            with changed:
                changed.wait_for(lambda: any(obj is server for obj, _ in seen), 5)
                return [timeout for obj, timeout in seen if obj is server]
        return served

    def test_the_console_serves_with_the_quick_shutdown_poll(self):
        served = self.watch_polls()
        self.start(Fake(plan=READY))
        server = self.svc._server
        timeouts = served(server)
        self.svc.close()
        self.assertTrue(timeouts)
        self.assertEqual(set(timeouts), {service.SERVE_POLL_SECONDS})
        self.assertLess(service.SERVE_POLL_SECONDS, 0.5)

    def test_a_restarted_console_serves_with_the_quick_shutdown_poll(self):
        served = self.watch_polls()
        self.start(Fake(plan=READY))
        self.restart()
        server = self.svc._server
        timeouts = served(server)
        self.svc.close()
        self.assertTrue(timeouts)
        self.assertEqual(set(timeouts), {service.SERVE_POLL_SECONDS})


class PublishWaitTest(ApproveCase):
    def clock(self, sleeps, on_sleep=None):
        """A stand-in `time` for both test modules' helpers: it records every sleep, then really sleeps."""
        real_sleep = time.sleep

        def sleep(seconds):
            sleeps.append(seconds)
            if on_sleep is not None:
                on_sleep()
            real_sleep(seconds)
        stand_in = types.SimpleNamespace(monotonic=time.monotonic, sleep=sleep)
        for module in (sys.modules[__name__], case_support, sys.modules[Case.__module__]):
            patcher = mock.patch.object(module, "time", stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        return stand_in

    def controlled(self, now):
        """A stand-in `time` on a controlled clock, and a stand-in console whose waits advance it."""
        def sleep(seconds):
            raise AssertionError("slept")
        waits = []

        def wait(seen, timeout):
            waits.append((seen, timeout))
            now[0] += timeout
            return None
        patcher = mock.patch.object(
            case_support, "time", types.SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
        patcher.start()
        self.addCleanup(patcher.stop)
        return types.SimpleNamespace(version=7, closing=False, wait_for_change=wait), waits

    def test_registered_returns_on_the_publish_without_sleeping(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.start(Fake(plan=READY, block=gate))
        repo = reconciled(self.parent, contract=True)
        sleeps = []
        self.clock(sleeps, on_sleep=gate.set)
        real = self.svc.wait_for_change
        with mock.patch.object(self.svc, "wait_for_change",
                               side_effect=lambda seen, timeout: (gate.set(), real(seen, timeout))[1]) as spy:
            shown = self.registered(repo)
        self.assertEqual((shown["root"], shown["status"]), (str(repo), "done"))
        self.assertEqual(sleeps, [])
        self.assertTrue(spy.called)

    def test_a_wait_on_a_closed_console_waits_out_its_recheck(self):
        self.start(Fake(plan=READY))
        self.svc.close()
        sleeps = []
        self.clock(sleeps)
        found = awaited(self.svc, lambda: PENDING, bound=0.12, recheck=0.05)
        self.assertIs(found, PENDING)
        self.assertTrue(sleeps)
        self.assertLessEqual(len(sleeps), 4)
        self.assertTrue(all(s <= 0.05 for s in sleeps), sleeps)

    def test_awaited_does_not_probe_once_its_deadline_has_passed(self):
        now = [0.0]
        svc, waits = self.controlled(now)
        probes = []
        found = awaited(svc, lambda: (probes.append(now[0]), "late" if now[0] >= 1.0 else PENDING)[1],
                        bound=1.0, recheck=0.5)
        self.assertIs(found, PENDING)
        self.assertEqual(probes, [0.0, 0.5])
        self.assertEqual(waits, [(7, 0.5), (7, 0.5)])

    def test_awaited_returns_an_event_within_its_bound(self):
        now = [0.0]
        svc, waits = self.controlled(now)
        probes = []
        found = awaited(svc, lambda: (probes.append(now[0]), "on time" if now[0] >= 0.5 else PENDING)[1],
                        bound=1.0, recheck=0.5)
        self.assertEqual(found, "on time")
        self.assertEqual(probes, [0.0, 0.5])
        self.assertEqual(waits, [(7, 0.5)])

    def test_awaited_returns_a_falsey_answer_at_once(self):
        now = [0.0]
        svc, waits = self.controlled(now)
        for answer in (None, [], 0, ""):
            with self.subTest(answer=answer):
                self.assertIs(awaited(svc, lambda: answer, bound=1.0, recheck=0.5), answer)
        self.assertEqual(waits, [])

    def test_settled_of_nothing_returns_at_once_on_an_idle_service(self):
        self.start(Fake(plan=READY))
        started = time.monotonic()
        self.assertEqual(self.settled(0, bound=5), [])
        self.assertLess(time.monotonic() - started, 5)

    def test_until_returns_a_completed_step_whose_registration_view_is_none(self):
        self.start(Fake(plan=READY))
        with mock.patch.object(self.svc, "_approving", False), \
                mock.patch.object(self, "steps", return_value=["opened"]), \
                mock.patch.object(self, "view", return_value={"registration": None}):
            started = time.monotonic()
            self.assertIsNone(self.until("opened", bound=5))
            self.assertLess(time.monotonic() - started, 5)

    def test_settled_row_never_returns_the_previous_registrations_row(self):
        self.start(Fake(plan=READY))
        old, new = {"root": "r", "result": "registered"}, {"root": "r", "result": "failed"}
        current = [old]
        self.svc._registering = "r"
        self.addCleanup(setattr, self.svc, "_registering", None)
        finish = threading.Thread(target=lambda: self.finish(current, new))
        started = []

        def rows(kind):
            found = [(1, payload) for payload in current]
            if not started:
                started.append(True)
                finish.start()
                finish.join(0.3)
            return found

        with mock.patch.object(self, "rows", side_effect=rows):
            self.assertEqual(self.settled_row("r", bound=10), new)
        finish.join(10)

    def finish(self, current, new):
        "What a registration's worker does under the lock: record the result, then clear the run mark."
        with self.svc._ingest:
            current.append(new)
            self.svc._registering = None

    def test_the_reconcile_templates_are_forgotten_with_their_directory(self):
        with mock.patch.dict(case_support._RECONCILE_TEMPLATES, clear=True):
            first = reconciled(self.parent / "one")
            self.assertTrue(first.is_dir())
            root = case_support._RECONCILE_TEMPLATES["root"]
            case_support.forget_reconcile_templates(root)
            self.assertFalse(root.exists())
            self.assertEqual(case_support._RECONCILE_TEMPLATES, {})
            second = reconciled(self.parent / "two")
            self.assertTrue(second.is_dir())
            self.assertNotEqual(case_support._RECONCILE_TEMPLATES["root"], root)
            case_support.forget_reconcile_templates(case_support._RECONCILE_TEMPLATES["root"])

    def test_wait_done_fails_in_its_words_once_its_bound_passes(self):
        self.start(Fake(plan=READY))
        started = time.monotonic()
        with self.assertRaises(AssertionError) as raised:
            self.wait_done(self.parent / "never", bound=0.2)
        self.assertIn("no registration result", str(raised.exception))
        self.assertGreaterEqual(time.monotonic() - started, 0.2)

    def test_until_reads_steps_under_the_ingest_lock_and_the_view_once_they_are_drawn(self):
        """Catches `until` returning a view older than the steps it found.

        The pass that draws them is held until the view read waits for it (ADR-console-125).
        """
        self.opened()
        held, passes, waits = [], [], []

        class Waiting(threading.Condition):
            def wait_for(self, predicate, timeout=None):
                waits.append(predicate())  # False: the read waits for a pass that has not run
                while passes:
                    passes.pop()()  # the held pass runs only now, so a read that does not wait sees the stale view
                return super().wait_for(predicate, timeout)

        # the seam the test controls: a pass is queued, never run by the call that asks for it
        with mock.patch.object(self.svc, "_rebuild_dispatch", passes.append), \
                mock.patch.object(self.svc, "_published", Waiting()):
            with self.svc._ingest:
                self.svc._publish()
            marked = self.svc._marked
            self.assertGreater(marked, self.svc._drawn)
            self.assertEqual(passes, [])  # no reader: the write queues no pass; the view read asks
            real_steps, real_view = self.steps, self.view
            covered = []

            def steps():
                held.append(self.svc._ingest.locked())
                return real_steps()

            def view():
                shown = real_view()
                covered.append(self.svc._drawn >= marked)
                return shown

            with mock.patch.object(self, "steps", side_effect=steps), \
                    mock.patch.object(self, "view", side_effect=view):
                shown = self.until("opened")
            self.assertEqual(waits, [False])
            self.assertEqual(passes, [])
            self.assertEqual(shown, real_view()["registration"])
        self.assertTrue(held)
        self.assertTrue(all(held), held)
        self.assertEqual(covered, [True])


BRANCHES_LIKE_GIT_TEMPORARIES = ("tmp_release", "objects/tmp_release")


class ReconciledCopyTest(ApproveCase):
    def test_a_reconciled_copy_is_the_reconcile_build_with_its_own_origin(self):
        with mock.patch.object(case_support, "reconcile_repository", wraps=reconcile_repository) as spy:
            first = reconciled(self.parent / "a", contract=True)
            second = reconciled(self.parent / "b", contract=True)
        git(first, "diff-index", "--quiet", "HEAD", "--")
        self.assertLessEqual(spy.call_count, 1)
        self.assertEqual(first, (self.parent / "a" / "reconcile").resolve())
        self.assertEqual(git(first, "config", "--get", "remote.origin.url").strip(),
                         str(self.parent / "a" / "origin.git"))
        self.assertEqual(git(first, "log", "--format=%s"), "legacy\none\n")
        self.assertEqual(git(first, "branch", "--show-current").strip(), "main")
        self.assertTrue((first / ".agents/project.json").is_file())
        self.assertEqual((first / ".out-of-scope/a.md").read_text(), "# rejected a\n")
        self.assertEqual(git(first, "status", "--porcelain"), "")
        git(first, "commit", "-q", "--allow-empty", "-m", "x")
        git(first, "push", "-q", "origin", "main")
        self.assertNotEqual(git(self.parent / "a" / "origin.git", "rev-parse", "main"),
                            git(self.parent / "b" / "origin.git", "rev-parse", "main"))
        self.assertEqual(second, (self.parent / "b" / "reconcile").resolve())

    def test_a_reconcile_template_runs_no_automatic_maintenance(self):
        with mock.patch.dict(case_support._RECONCILE_TEMPLATES, clear=True):
            root = reconciled(self.parent / "fresh", contract=True)
        for repository in (root, self.parent / "fresh" / "origin.git"):
            # --local: the suite runner exports maintenance.auto=false in GIT_CONFIG_PARAMETERS, which a plain
            # `--get` would answer from, so only the repository's own configuration shows what the template holds
            self.assertEqual(git(repository, "config", "--local", "--get", "maintenance.auto").strip(), "false")

    def test_the_bare_origin_runs_no_automatic_maintenance_at_its_first_push(self):
        pushed = []
        original = register_service.git

        def spying(path, *arguments):
            if arguments[:1] == ("push",):
                bare = original(path, "remote", "get-url", "origin").strip()
                pushed.append(original(bare, "config", "--local", "--get", "maintenance.auto").strip())
            return original(path, *arguments)

        with mock.patch.object(register_service, "git", spying):
            reconcile_repository(self.parent / "pushing")
        self.assertEqual(pushed, ["false"])

    def test_a_template_copy_drops_git_lock_files_of_the_working_copy_and_keeps_a_tracked_lockfile(self):
        def build(parent, *, contract=False):
            root = reconcile_repository(parent, contract=contract)
            (root / "flake.lock").write_text("{}\n")
            git(root, "add", "flake.lock")
            git(root, "commit", "-q", "-m", "lockfile")
            (root / ".git" / "index.lock").write_text("")
            return root

        with mock.patch.dict(case_support._RECONCILE_TEMPLATES, clear=True), \
                mock.patch.object(case_support, "reconcile_repository", build):
            root = reconciled(self.parent / "locked")
        self.assertFalse((root / ".git" / "index.lock").exists())
        self.assertEqual((root / "flake.lock").read_text(), "{}\n")
        git(root, "diff-index", "--quiet", "HEAD", "--")

    def test_a_git_file_that_goes_while_the_template_is_copied_neither_fails_the_copy_nor_reaches_it(self):
        reconciled(self.parent / "warm", contract=True)
        objects = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects"
        listed = os.scandir
        copystat = shutil.copystat
        # a lock, a temporary pack, and an ordinary name (git rewrites objects/info/packs on a repack)
        # (the filter skips a lock and a temporary pack before any copy, so only the ordinary name can go later)
        for number, (name, when) in enumerate([("maintenance.lock", "before the copy"),
                                               ("tmp_pack_x1y2z3", "before the copy"),
                                               ("info/packs", "before the copy"),
                                               ("info/packs", "after its contents were written")]):
            with self.subTest(name=name, when=when):
                going = objects / name
                going.write_text("")
                self.addCleanup(lambda going=going: going.unlink(missing_ok=True))

                def scandir_then_remove(path=".", going=going, when=when):
                    found = listed(path)
                    if isinstance(path, int) or Path(path) != going.parent:
                        return found
                    with found as entries:
                        names = list(entries)
                    if when == "before the copy":
                        going.unlink(missing_ok=True)  # gone after the directory was listed, before anything is copied
                    return contextlib.nullcontext(names)

                def copystat_after_removal(source, destination, going=going, when=when, **options):
                    if when != "before the copy" and Path(source) == going:
                        going.unlink(missing_ok=True)  # gone once its contents were copied, before its metadata
                    return copystat(source, destination, **options)

                with mock.patch.object(os, "scandir", scandir_then_remove), \
                        mock.patch.object(shutil, "copystat", copystat_after_removal):
                    root = reconciled(self.parent / f"racing-{number}", contract=True)
                self.assertFalse(going.exists())
                copied = self.parent / f"racing-{number}" / "origin.git"
                self.assertEqual(sorted(p.name for p in copied.rglob("*") if p.name == going.name), [])
                git(root, "diff-index", "--quiet", "HEAD", "--")

    def test_a_template_file_that_goes_and_is_written_again_still_does_not_fail_the_copy(self):
        reconciled(self.parent / "warm", contract=True)
        packs = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects" / "info" / "packs"
        listed = os.scandir
        copy2 = shutil.copy2

        listings = []

        def scandir_then_remove(path=".", *arguments):
            found = listed(path, *arguments)
            if listings or isinstance(path, int) or Path(path) != packs.parent:
                return found
            with found as entries:
                names = list(entries)
            listings.append(path)  # git removes the file once, after the first listing
            packs.unlink(missing_ok=True)  # gone after the directory was listed
            return contextlib.nullcontext(names)

        def copy_then_rewritten(source, destination, **options):
            try:
                return copy2(source, destination, **options)
            finally:
                if Path(source) == packs:
                    packs.write_text("")  # git writes the file again before the failure is looked at

        packs.write_text("")
        self.addCleanup(lambda: packs.unlink(missing_ok=True))
        with mock.patch.object(os, "scandir", scandir_then_remove), mock.patch.object(shutil, "copy2", copy_then_rewritten):
            root = reconciled(self.parent / "rewritten", contract=True)
        git(root, "diff-index", "--quiet", "HEAD", "--")

    def test_a_template_symlink_that_goes_while_the_template_is_copied_does_not_fail_the_copy(self):
        reconciled(self.parent / "warm", contract=True)
        info = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects" / "info"
        going, neighbor = info / "going-link", info / "neighbor"
        going.symlink_to("alternates")
        neighbor.write_text("kept")
        self.addCleanup(lambda: going.unlink(missing_ok=True))
        self.addCleanup(neighbor.unlink)
        listed = os.scandir

        def scandir_then_remove(path=".", *arguments):
            found = listed(path, *arguments)
            if isinstance(path, int) or Path(path) != info:
                return found
            with found as entries:
                names = list(entries)
            going.unlink(missing_ok=True)  # gone after the directory was listed, before its target is read
            return contextlib.nullcontext(names)

        with mock.patch.object(os, "scandir", scandir_then_remove):
            root = reconciled(self.parent / "linked", contract=True)
        copied = self.parent / "linked" / "origin.git" / "objects" / "info"
        self.assertFalse(os.path.lexists(copied / "going-link"))
        self.assertEqual((copied / "neighbor").read_text(), "kept")
        git(root, "diff-index", "--quiet", "HEAD", "--")

    def test_a_template_symlink_to_a_directory_that_goes_while_its_metadata_is_copied_leaves_nothing(self):
        reconciled(self.parent / "warm", contract=True)
        info = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects" / "info"
        going = info / "going-dir-link"
        going.symlink_to("..")  # a link to a directory: the copy's link resolves to one too
        self.addCleanup(lambda: going.unlink(missing_ok=True))
        copystat = shutil.copystat

        def copystat_after_removal(source, destination, **options):
            if Path(source) == going:
                going.unlink(missing_ok=True)  # gone once its copy was made, before its metadata
            return copystat(source, destination, **options)

        with mock.patch.object(shutil, "copystat", copystat_after_removal):
            root = reconciled(self.parent / "dirlinked", contract=True)
        copied = self.parent / "dirlinked" / "origin.git" / "objects" / "info"
        self.assertFalse(os.path.lexists(copied / "going-dir-link"))
        git(root, "diff-index", "--quiet", "HEAD", "--")

    def test_a_pack_that_a_repack_replaces_while_the_template_is_copied_still_reaches_the_copy(self):
        def build(parent, *, contract=False):
            root = reconcile_repository(parent, contract=contract)
            git(parent / "origin.git", "repack", "-adq")  # one pack holds main
            return root

        listed = os.scandir
        repacked = []

        def scandir_then_repack(path=".", *arguments):
            found = listed(path, *arguments)
            if repacked or isinstance(path, int) or Path(path) != packs:
                return found
            with found as entries:
                names = list(entries)
            repacked.append(path)  # the repack replaces the listed pack and index with new ones
            git(template_root, "commit", "-q", "--allow-empty", "-m", "newer")
            git(template_root, "push", "-q", "origin", "main")
            git(packs.parent.parent, "repack", "-adq")
            return contextlib.nullcontext(names)

        with mock.patch.dict(case_support._RECONCILE_TEMPLATES, clear=True), \
                mock.patch.object(case_support, "reconcile_repository", build):
            reconciled(self.parent / "warm")  # the template, built before the race
            flag = case_support._RECONCILE_TEMPLATES["root"] / "plain"
            template_root = flag / "reconcile"
            packs = flag / "origin.git" / "objects" / "pack"
            with mock.patch.object(os, "scandir", scandir_then_repack):
                reconciled(self.parent / "raced")
        self.assertEqual(len(repacked), 1)
        copied = self.parent / "raced" / "origin.git"
        self.assertEqual(git(copied, "rev-parse", "main^{commit}").strip(),
                         git(flag / "origin.git", "rev-parse", "main").strip())
        git(copied, "fsck", "--connectivity-only")

    def test_a_push_and_repack_after_the_packs_were_copied_leaves_a_copy_whose_main_resolves(self):
        def build(parent, *, contract=False):
            root = reconcile_repository(parent, contract=contract)
            git(parent / "origin.git", "repack", "-adq")  # one pack holds main
            return root

        listed = os.scandir
        copystat = shutil.copystat
        repacked = []

        def objects_listed_first(path=".", *arguments):
            found = listed(path, *arguments)
            if isinstance(path, int) or Path(path) != origin:
                return found
            with found as entries:
                names = sorted(entries, key=lambda entry: entry.name != "objects")
            return contextlib.nullcontext(names)  # the worst listing order for a copy: objects before refs

        def repack_once_the_packs_are_copied(source, destination, **options):
            if Path(source) == packs and not repacked:
                repacked.append(source)  # every listed pack was copied; a push and repack replace them now
                git(template_root, "commit", "-q", "--allow-empty", "-m", "newer")
                git(template_root, "push", "-q", "origin", "main")
                git(origin, "repack", "-adq")
            return copystat(source, destination, **options)

        with mock.patch.dict(case_support._RECONCILE_TEMPLATES, clear=True), \
                mock.patch.object(case_support, "reconcile_repository", build):
            reconciled(self.parent / "warm")  # the template, built before the race
            flag = case_support._RECONCILE_TEMPLATES["root"] / "plain"
            template_root, origin = flag / "reconcile", flag / "origin.git"
            packs = origin / "objects" / "pack"
            with mock.patch.object(os, "scandir", objects_listed_first), \
                    mock.patch.object(shutil, "copystat", repack_once_the_packs_are_copied):
                reconciled(self.parent / "raced")
        self.assertEqual(len(repacked), 1)
        copied = self.parent / "raced" / "origin.git"
        git(copied, "rev-parse", "--verify", "main^{commit}")
        git(copied, "fsck", "--connectivity-only")

    def test_a_template_that_loses_one_file_on_each_of_four_copies_still_reaches_the_copy(self):
        reconciled(self.parent / "warm", contract=True)
        info = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects" / "info"
        going = [info / f"going-{number}" for number in range(4)]
        for path in going:
            path.write_text("")
            self.addCleanup(lambda path=path: path.unlink(missing_ok=True))
        listed = os.scandir
        listings = []

        def scandir_then_remove_the_next(path=".", *arguments):
            found = listed(path, *arguments)
            if isinstance(path, int) or Path(path) != info or len(listings) >= len(going):
                return found
            with found as entries:
                names = list(entries)
            going[len(listings)].unlink()  # a different entry is gone after each listing
            listings.append(path)
            return contextlib.nullcontext(names)

        with mock.patch.object(os, "scandir", scandir_then_remove_the_next):
            root = reconciled(self.parent / "four", contract=True)
        self.assertEqual(len(listings), 4)
        copied = self.parent / "four" / "origin.git" / "objects" / "info"
        self.assertEqual(sorted(p.name for p in copied.glob("going-*")), [])
        git(root, "diff-index", "--quiet", "HEAD", "--")

    def test_a_template_that_keeps_losing_files_past_the_copy_bound_fails_the_copy(self):
        reconciled(self.parent / "warm", contract=True)
        info = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects" / "info"
        listed = os.scandir
        numbers = iter(range(1_000_000))

        def scandir_then_lose_a_new_file(path=".", *arguments):
            if isinstance(path, int) or Path(path) != info:
                return listed(path, *arguments)
            going = info / f"going-{next(numbers)}"
            going.write_text("")
            with listed(path, *arguments) as entries:
                names = list(entries)
            going.unlink()  # listed, and gone before it is copied
            return contextlib.nullcontext(names)

        with mock.patch.object(case_support, "COPY_BOUND", 0.0), \
                mock.patch.object(os, "scandir", scandir_then_lose_a_new_file), \
                self.assertRaises(RuntimeError):
            reconciled(self.parent / "endless", contract=True)
        self.assertEqual(list(info.glob("going-*")), [])

    def test_a_template_symlink_that_stays_is_copied_as_a_symlink(self):
        reconciled(self.parent / "warm", contract=True)
        info = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects" / "info"
        staying = info / "staying-link"
        staying.symlink_to("alternates")
        self.addCleanup(staying.unlink)
        reconciled(self.parent / "linked", contract=True)
        copied = self.parent / "linked" / "origin.git" / "objects" / "info" / "staying-link"
        self.assertTrue(copied.is_symlink())
        self.assertEqual(os.readlink(copied), "alternates")

    def test_a_missing_destination_path_still_fails_the_copy(self):
        reconciled(self.parent / "warm", contract=True)
        copy2 = shutil.copy2

        def destination_missing(source, destination, **options):
            if Path(source).name == "HEAD":
                raise FileNotFoundError(2, "No such file or directory", str(destination))
            return copy2(source, destination, **options)

        with mock.patch.object(shutil, "copy2", destination_missing), self.assertRaises(shutil.Error):
            reconciled(self.parent / "unwritable", contract=True)

    def test_a_template_file_that_exists_but_cannot_be_copied_still_fails_the_copy(self):
        reconciled(self.parent / "warm", contract=True)
        copy2 = shutil.copy2

        def refusing(source, destination, **options):
            if Path(source).name == "HEAD":
                raise PermissionError(13, "denied", str(source))
            return copy2(source, destination, **options)

        with mock.patch.object(shutil, "copy2", refusing), self.assertRaises(shutil.Error):
            reconciled(self.parent / "refused", contract=True)

    def test_a_template_copy_keeps_a_ref_whose_name_starts_like_a_git_temporary_file(self):
        def build(parent, *, contract=False):
            root = reconcile_repository(parent, contract=contract)
            for branch in BRANCHES_LIKE_GIT_TEMPORARIES:
                git(root, "branch", branch)
                git(root, "push", "-q", "origin", branch)
            return root

        with mock.patch.dict(case_support._RECONCILE_TEMPLATES, clear=True), \
                mock.patch.object(case_support, "reconcile_repository", build):
            root = reconciled(self.parent / "branched")
        for repository in (root, self.parent / "branched" / "origin.git"):
            git_dir = repository / ".git" if (repository / ".git").is_dir() else repository
            for branch in BRANCHES_LIKE_GIT_TEMPORARIES:
                self.assertTrue((git_dir / "refs" / "heads" / branch).is_file(), (git_dir, branch))
                git(repository, "rev-parse", "--verify", "refs/heads/" + branch)

    def test_a_template_copy_leaves_a_temporary_pack_that_stays_in_the_template_only(self):
        reconciled(self.parent / "warm", contract=True)
        objects = case_support._RECONCILE_TEMPLATES["root"] / "contract" / "origin.git" / "objects"
        staying = objects / "tmp_pack_stays"
        staying.write_text("")
        self.addCleanup(lambda: staying.unlink(missing_ok=True))
        reconciled(self.parent / "tmpcopy", contract=True)
        self.assertTrue(staying.exists())
        self.assertFalse((self.parent / "tmpcopy" / "origin.git" / "objects" / "tmp_pack_stays").exists())

    def test_a_reconciled_copy_without_a_contract_has_no_contract_file(self):
        root = reconciled(self.parent / "c")
        self.assertFalse((root / ".agents").exists())
        self.assertEqual(git(root, "log", "--format=%s"), "legacy\none\n")


class ApplyGateTest(ApproveCase):
    """A guard on `Fake.apply`'s gate, a line that landed on main with #2761, not with this change.

    These pass without this change by construction. Their evidence is the by-hand red run: with `Fake.apply`
    ignoring the wait's result, both tests fail.
    """

    def test_an_apply_gate_that_times_out_fails_the_apply_instead_of_releasing_it(self):
        gate = mock.Mock()
        gate.wait.return_value = False  # the bound passed with the gate still closed
        with self.assertRaises(AssertionError):
            Fake(plan=READY, apply_result={"applied": True}, apply_block=gate).apply("p")

    def test_the_console_ends_an_apply_whose_gate_timed_out_as_failed_and_pushes_nothing(self):
        gate = mock.Mock()
        gate.wait.return_value = False
        self.ready(apply_result=approve_service.APPLIED, apply_block=gate)
        self.run_approval("apply_failed")
        self.assertTrue(self.card_words()["headline"].endswith(": it stopped unexpectedly."))
        self.assertEqual((self.pusher.calls, self.forge.calls), ([], []))


class RestartedRegistrationTest(ApproveCase):
    merged = approve_service.MergedRegistrationTest.merged
    results = approve_service.MergedRegistrationTest.results

    def waiting_then_restarted(self, gate=None):
        """A merged plan whose only row is `waiting`, then a restart; `gate` holds the register call.

        With a gate, the call sets `gate["written"]` once the registry is written, then waits
        (bounded) on `gate["release"]`, so the listing and the row are published separately.
        """
        fake = self.merged(approve_service.NOT_INTEGRATED)
        self.poll("merged")
        self.assertEqual(self.results(), ["waiting"])  # a persisted waiting row, not a fresh plan
        fake.report = approve_service.GREEN
        if gate is not None:
            written = fake.register
            self.addCleanup(gate["release"].set)

            def register_then_hold(*arguments, **operands):
                report = written(*arguments, **operands)
                gate["written"].set()
                gate["release"].wait(10)
                return report

            fake.register = register_then_hold
        self.restart()

    def listed_and_registered(self):
        done = awaited(
            self.svc,
            lambda: True if (self.listed("o/r") and self.results() == ["waiting", "registered"])
            else PENDING,
            10, 0.05)
        self.assertIsNot(done, PENDING, "the project was never listed with a registered row")
        self.assertEqual(self.results(), ["waiting", "registered"])

    def test_a_waiting_registration_survives_a_restart_and_registers_on_the_first_look(self):
        self.waiting_then_restarted()
        self.listed_and_registered()

    def test_the_restart_wait_holds_while_the_registry_is_listed_before_the_row_lands(self):
        gate = {"written": threading.Event(), "release": threading.Event()}
        self.waiting_then_restarted(gate)
        self.assertTrue(gate["written"].wait(10), "the restarted service never registered")
        # The registry is written and the row is held back: the listing appears while the last
        # row is still `waiting`, so a wait on the listing alone would return here.
        listed = awaited(
            self.svc, lambda: True if self.listed("o/r") else PENDING, 10, 0.05)
        self.assertIsNot(listed, PENDING, "the registry was never listed")
        self.assertEqual(self.results(), ["waiting"])
        gate["release"].set()
        self.listed_and_registered()


POINTED = {"error": {**approve_service.SIGNING["error"], "violations": [
    {"pointer": approve.SIGNING_POINTER, "message": "the contract asks for a signed commit"}]}}


class Retaining(Fake):
    """A `Fake` whose apply keeps the adoption's branch in the checkout, as a failed real apply does."""

    repo = None

    def apply(self, plan_id, *args, **kwargs):
        result = super().apply(plan_id, *args, **kwargs)
        git(self.repo, "branch", f"adopt-{plan_id.split(':', 1)[1][:12]}")
        return result


class CommittedSigningTest(ApproveCase):
    def signed_checkout(self, result):
        """A registered checkout whose saved contract (schema 2) asks for signing, and an apply that fails on it."""
        adopter = Retaining(plan=READY, apply_result=result)
        self.start(adopter)
        self.repo = adopter.repo = reconciled(self.parent, contract=True)
        (self.repo / "scratch.ignored").write_text("untracked\n")
        (self.repo / ".git/info/exclude").write_text("scratch.ignored\n")
        contract = self.repo / ".agents/project.json"
        contract.write_text(json.dumps(
            {"schema_version": 2, "bindings": {"vcs": {"commit": {"signed": True}}}}) + "\n")
        git(self.repo, "commit", "-q", "-am", "signed")
        git(self.repo, "push", "-q", "origin", "main")
        self.registered(self.repo)
        self.settled_row(self.repo)

    def snapshot(self):
        """Every ref but the adoption's own retained branch, the checked-out revision, the status with ignored
        files, and every file outside .git."""
        files = {str(path.relative_to(self.repo)): path.read_bytes() for path in sorted(self.repo.rglob("*"))
                 if path.is_file() and ".git" not in path.relative_to(self.repo).parts}
        refs = [line for line in git(self.repo, "for-each-ref").splitlines()
                if not line.split()[-1].startswith("refs/heads/adopt-")]
        return (refs, git(self.repo, "rev-parse", "HEAD"),
                git(self.repo, "status", "--porcelain", "--ignored"), files)

    def test_a_signing_failure_from_a_committed_schema_two_contract_names_its_settings_and_edits_nothing(self):
        self.signed_checkout(POINTED)
        git(self.repo, "branch", "other")
        before = self.snapshot()
        self.run_approval("apply_failed")
        (card,) = self.apply_cards()
        self.assertEqual(card["why"], approve.COMMITTED_SIGNING_NOTE)
        self.assertEqual(card["questions"][0]["options"], ["Apply it again", "Not now"])
        self.assertEqual(card["values"], ["apply", "not_now"])
        self.assertIn("signed changes", card["headline"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(git(self.repo, "for-each-ref", "refs/heads/adopt-*").splitlines()), 1)

    def test_the_note_follows_the_apply_error_and_not_the_checkout(self):
        self.signed_checkout(approve_service.SIGNING)
        self.run_approval("apply_failed")
        (card,) = self.apply_cards()
        self.assertEqual(card["why"], approve.SIGNING_NOTE)
