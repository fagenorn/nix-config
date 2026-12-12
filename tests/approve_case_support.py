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
COPY_BOUND = 30.0  # seconds a template that keeps losing entries is copied again before the copy fails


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


def copy_by_name(source, destination):
    "`shutil.copy2` of a path, never of the directory entry `copytree` passes to `copy2` itself."
    return shutil.copy2(os.fspath(source), destination)


def copy_template(source: Path, destination: Path, ignore, *, last: tuple[str, ...] = ()) -> None:
    """`shutil.copytree` of a template, symlinks kept, except that an entry that no longer exists is not a failure.

    Git rewrites some files while a template is copied (`objects/info/packs`, a pack and its index on a repack),
    and a symlink that goes mid-copy is read by `copytree` itself. `copytree` finishes the copy and reports each
    failed entry; when every one of them is "the source named in it does not exist", the copy is discarded and
    made again from nothing, because an entry that went may have been replaced by one the first listing did not
    name (a repack writes a new pack and index, then deletes the old ones). A pass that reports no such entry is
    the copy; a template that keeps changing past `COPY_BOUND` seconds fails it, and so does any other failure.

    The top-level entries named in `last` are copied after every other one, in the same pass: a bare origin's
    refs are then copied before its objects, so a push and repack between the two leave the copy with the
    objects of the refs it holds and more, never fewer.
    """
    deadline = time.monotonic() + COPY_BOUND
    top = Path(source)

    def deferring(directory: str, names: list[str]) -> list[str]:
        skipped = list(ignore(directory, names))
        return skipped + [name for name in names if name in last and Path(directory) == top]

    while True:
        try:
            shutil.copytree(source, destination, symlinks=True, copy_function=copy_by_name, ignore=deferring)
            for name in last:
                shutil.copytree(top / name, destination / name, symlinks=True, copy_function=copy_by_name, ignore=ignore)
            return
        except shutil.Error as failed:
            gone = [(from_path, to_path, why) for from_path, to_path, why in failed.args[0]
                    if why == str(FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), from_path))]
            if len(gone) != len(failed.args[0]):
                raise
            shutil.rmtree(destination)
            if time.monotonic() >= deadline:
                raise RuntimeError(f"the template {source} kept changing through {COPY_BOUND} seconds of copies") from failed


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
                  without_git_transients(template / "origin.git", is_git_dir=True), last=("objects",))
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
