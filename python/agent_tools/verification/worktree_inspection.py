"""What a clean `git status` can leave out of a worktree whose tests a command reads from disk.

`verified_tree` keys a pass on the tree, which holds no untracked or ignored file, and no submodule's own
files. `hidden_from_status` names the reason a worktree that reads clean may still hold such a file a test run
reads, or None when it holds none: `git status` is read with the untracked files and the submodules the
repository's configuration may hide switched on, and an ignored file counts when it lies under a path the
contract's `tests.paths` names, in a submodule (nested ones too) as well as in the superproject. A git failure
is a reason too. Every git call reads its pathspecs literally, so a directory named like a pathspec magic is
scanned as spelled.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
import re
import subprocess

from agent_tools.project_contract import resolve_project

GITLINK_MODE = b"160000"


class InspectionError(Exception):
    """A git call that failed or timed out while the worktree was read."""


def _git(args: Sequence[str], root: Path) -> bytes:
    try:
        done = subprocess.run(["git", "--literal-pathspecs", *args], cwd=root, capture_output=True, check=False)
    except OSError as error:
        raise InspectionError(f"git {args[0]}: {error}") from error
    if done.returncode != 0:
        lines = os.fsdecode(done.stderr).strip().splitlines()
        raise InspectionError(f"git {args[0]}: {lines[-1] if lines else f'exit {done.returncode}'}")
    return done.stdout


def _gitlinks(root: Path) -> list[str]:
    """The paths the index holds as submodules."""
    entries = _git(["ls-files", "-z", "--stage"], root).split(b"\0")
    return [os.fsdecode(path) for meta, _, path in (entry.partition(b"\t") for entry in entries)
            if meta.split()[:1] == [GITLINK_MODE]]


def _within(link: str, directory: str) -> str | None:
    """The directory as the submodule at `link` reads it, or None when it lies outside the submodule."""
    if directory in (".", link) or link.startswith(f"{directory}/"):
        return "."
    return directory[len(link) + 1:] if directory.startswith(f"{link}/") else None


def _ignored(root: Path, directories: Sequence[str], prefix: str = "") -> list[str]:
    """The ignored files under `directories` of the repository at `root`, and of its submodules, named from the top."""
    links = _gitlinks(root)
    outside = sorted({directory for directory in directories
                      if not any(directory.startswith(f"{link}/") for link in links)})
    names = []
    if outside:
        listed = _git(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *outside], root)
        names = [prefix + os.fsdecode(name) for name in listed.split(b"\0") if name]
    for link in links:
        inside = sorted({found for found in (_within(link, directory) for directory in directories) if found})
        if inside and (root / link / ".git").exists():  # an uninitialized submodule holds no file of its own
            names += _ignored(root / link, inside, f"{prefix}{link}/")
    return names


def hidden_from_status(root: Path, tests: Mapping | None) -> str | None:
    """Why a clean worktree may still hold files a test run reads that the tree lacks, or None when it holds none."""
    try:
        if _git(["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], root).strip():
            return "the worktree holds an untracked file or a dirty submodule that its configuration hides"
        globs = [] if tests is None else tests["paths"]
        if not globs:
            return None
        directories = sorted({re.split(r"[*?\[]", glob)[0].rpartition("/")[0] or "." for glob in globs})
        names = _ignored(root, directories)
    except (InspectionError, KeyError, TypeError) as error:
        return f"the worktree could not be read: {error}"
    if any(resolve_project.any_path_matches([name], globs) for name in names):
        return "the worktree holds an ignored file under a path the tests are read from"
    return None
