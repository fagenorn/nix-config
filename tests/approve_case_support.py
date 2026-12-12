"""The approve service tests' shared waits and fixtures (#1615).

A console that notices a shutdown at once, a reconcile repository built once per process and copied
per test, and waits that wake on the console's own publish.
"""

from __future__ import annotations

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


def without_git_locks(root: Path, *, is_git_dir: bool = False):
    """A `copytree` ignore that skips git lock files: `*.lock` inside a `.git` directory, or anywhere when `root` is one.

    A lock is never repository content, and one that goes mid-copy would fail it. A working-tree
    `*.lock` (a tracked `flake.lock`) is content and is kept.
    """
    def ignore(source: str, names: list[str]) -> list[str]:
        if not is_git_dir and ".git" not in Path(source).relative_to(root).parts:
            return []
        return [name for name in names if name.endswith(".lock")]

    return ignore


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
        # the bare origin the copies start from runs no automatic maintenance: it would hold objects/maintenance.lock
        git(template / "origin.git", "config", "maintenance.auto", "false")
        _RECONCILE_TEMPLATES[flag] = template
    parent.mkdir(parents=True, exist_ok=True)
    copy = parent / "reconcile"
    shutil.copytree(template / "reconcile", copy, symlinks=True,
                    ignore=without_git_locks(template / "reconcile"))
    shutil.copytree(template / "origin.git", parent / "origin.git", symlinks=True,
                    ignore=without_git_locks(template / "origin.git", is_git_dir=True))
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
