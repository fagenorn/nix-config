"""The approve service tests' shared waits and fixtures (#1615).

A console that notices a shutdown at once, a reconcile repository built once per process and copied
per test, and waits that wake on the console's own publish.
"""

from __future__ import annotations

import errno
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from agent_tools.console import event_log

from .test_console_register_service import PID_B, git, reconcile_repository

_RECONCILE_TEMPLATES: dict[str, Path] = {}


def forget_reconcile_templates(root: Path) -> None:
    "Remove the template directory with the cache entries that name it, so a second run in this process rebuilds."
    shutil.rmtree(root, True)
    if _RECONCILE_TEMPLATES.get("root") == root:
        _RECONCILE_TEMPLATES.clear()


def without_git_transients(root: Path, *, is_git_dir: bool = False):
    """A `copytree` ignore that skips git's transient files inside a `.git` directory (or anywhere when
    `root` is one): `*.lock` anywhere, and `tmp_*` only directly under the repository's
    `objects/`, where git writes its temporary packs and objects.

    A lock or a temporary pack or object is never repository content, and one that goes mid-copy would
    fail it. A working-tree `*.lock` (a tracked `flake.lock`) is content and is kept, and so is a ref
    named `tmp_*` (`refs/heads/tmp_release`, `refs/heads/objects/tmp_release`).
    """
    def ignore(source: str, names: list[str]) -> list[str]:
        parts = Path(source).relative_to(root).parts
        if not is_git_dir:
            if ".git" not in parts:
                return []
            parts = parts[parts.index(".git") + 1:]
        skipped = [name for name in names if name.endswith(".lock")]
        if parts[:1] == ("objects",):
            skipped += [name for name in names if name.startswith("tmp_")]
        return skipped

    return ignore


def copy_unless_gone(source: str, destination: str):
    """`shutil.copy2`, except that a source that no longer exists is skipped, and nothing of it is left at
    `destination`: git rewrites some files (`objects/info/packs`, a pack index) while a template is copied.

    The skip rests on the error itself (it names the source), not on a later look at the path, which git may
    have written again by then. Any other failure still fails the copy.
    """
    try:
        return shutil.copy2(source, destination)
    except FileNotFoundError as gone:
        if gone.filename is None or os.fspath(gone.filename) != os.fspath(source):
            raise
        Path(destination).unlink(missing_ok=True)  # copy2 may have written the contents before the metadata step failed
        return destination


def copy_template(source: Path, destination: Path, ignore) -> None:
    """`shutil.copytree` of a template, symlinks kept, except that an entry that no longer exists is skipped.

    `copytree` reads a symlink's target itself, so `copy_unless_gone` never sees a link that goes after the
    directory was listed. `copytree` finishes the copy and reports each failed entry, so the entries whose
    error is "the source named in it does not exist" are dropped (with anything written for them) and any
    other failure still fails the copy.
    """
    try:
        shutil.copytree(source, destination, symlinks=True, copy_function=copy_unless_gone, ignore=ignore)
    except shutil.Error as failed:
        remaining = []
        for from_path, to_path, why in failed.args[0]:
            if why == str(FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), from_path)):
                if os.path.lexists(to_path) and not os.path.isdir(to_path):
                    Path(to_path).unlink()
            else:
                remaining.append((from_path, to_path, why))
        if remaining:
            raise shutil.Error(remaining) from None


def reconciled(parent: Path, *, contract: bool = False) -> Path:
    """`reconcile_repository(parent, contract=contract)`, copied from one build per flag per process.

    The repository's only absolute path is its origin URL, so a copy re-points it at its own bare origin;
    the index is refreshed because the copy's files are new inodes and product code reads that index.
    """
    if "root" not in _RECONCILE_TEMPLATES:
        root = Path(tempfile.mkdtemp(prefix="approve-reconcile-"))
        unittest.addModuleCleanup(forget_reconcile_templates, root)
        _RECONCILE_TEMPLATES["root"] = root
    flag = "contract" if contract else "plain"
    template = _RECONCILE_TEMPLATES["root"] / flag
    if flag not in _RECONCILE_TEMPLATES:
        reconcile_repository(template, contract=contract)
        _RECONCILE_TEMPLATES[flag] = template
    parent.mkdir(parents=True, exist_ok=True)
    copy = parent / "reconcile"
    copy_template(template / "reconcile", copy, without_git_transients(template / "reconcile"))
    copy_template(template / "origin.git", parent / "origin.git",
                  without_git_transients(template / "origin.git", is_git_dir=True))
    git(copy, "remote", "set-url", "origin", str(parent / "origin.git"))
    git(copy, "update-index", "-q", "--refresh")
    return copy.resolve()


PENDING = object()


def awaited(svc, probe, bound: float, recheck: float):
    """`probe()`'s first answer that is not `PENDING`, waiting on the console's publish between probes.

    Any other answer, falsey ones included, ends the wait; `PENDING` comes back past `bound`.

    The version is read before each probe, so a publish between the two wakes the next wait at once.
    A closing console answers `wait_for_change` at once, so it is slept out instead of spun on.
    """
    end = time.monotonic() + bound
    while time.monotonic() < end:
        seen = svc.version
        found = probe()
        if found is not PENDING:
            return found
        wait = min(recheck, end - time.monotonic())
        if wait > 0:
            if svc.closing:
                time.sleep(wait)
            else:
                svc.wait_for_change(seen, wait)
    return PENDING


class PublishWaits:
    "The approve case's wait helpers woken by the service's publish."

    def wait_done(self, root, bound=120):
        def probe():
            found = self.view()["registration"]
            if found is not None and found["root"] == str(root) and found["status"] == "done":
                return found
            return PENDING

        found = awaited(self.svc, probe, bound, 0.1)
        if found is PENDING:
            self.fail("no registration result")
        return found

    def wait_for(self, predicate, bound=120):
        def probe():
            found = self.view()["registration"]
            return found if found is not None and predicate(found) else PENDING

        found = awaited(self.svc, probe, bound, 0.1)
        if found is PENDING:
            self.fail("the registration never reached the expected state")
        return found

    def settled_row(self, root, bound=120):
        """The stored payload of the root's last ended registration, once the run has finished.

        It observes completion through the log and the service's run mark, not through the view,
        which a card or a registered project reduces or drops (ADR-console-035).
        """
        def probe():
            with self.svc._ingest:
                found = [payload for _, payload in self.rows(event_log.REGISTRATION_ENDED)
                         if payload.get("root") == str(root)]
                running = self.svc._registering
            return found[-1] if running is None and found else PENDING

        found = awaited(self.svc, probe, bound, 0.05)
        if found is PENDING:
            self.fail("no registration result")
        return found
