"""Whether the facts of a `no-longer-applies` answer name something real (issue 2524).

`names_real(text, worktree, branch)` is True when `text` names a commit that is an ancestor of `origin/<branch>` or a file at
the tip of `origin/<branch>`, read with git in `worktree` on every call (nothing is cached). A commit is a token of 7 to 40
hex digits, checked with `git merge-base --is-ancestor <token>^{commit} origin/<branch>`. A file is a path-shaped token (word
characters, `.` and `-` in `/`-separated parts, with a `/` or an extension), with surrounding backticks, quotes and brackets,
trailing punctuation and a `:line[:column]` suffix removed, checked with `git cat-file -e origin/<branch>:<path>`. A git
failure of any kind (no such ref, no git, a timeout) counts as naming nothing, so the answer is unusable: it fails closed.
The engine passes this function to `engine_reply.reply_problem` for a step's `grounded` rule, which keeps the engine free of git.
"""

from __future__ import annotations

import os
import re
import subprocess

GIT_SECONDS = 30
MAX_TOKENS = 100  # candidates read from one text; a longer list is not read further
COMMIT = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{7,40}(?![0-9A-Za-z])")
PATH = re.compile(r"[\w.\-]+(?:/[\w.\-]+)*")
EXTENSION = re.compile(r"\.\w+$")
LINE_SUFFIX = re.compile(r":\d+(?::\d+)?$")
OPENING = "`'\"([{<"
CLOSING = "`'\")]}>.,;:!?"
REPOSITORY_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                  "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE",
                  "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")


def names_real(text: object, worktree: object, branch: object) -> bool:
    """True when `text` names a commit of `origin/<branch>` or a file at its tip, read in `worktree`."""
    if not (isinstance(text, str) and isinstance(worktree, str) and worktree and isinstance(branch, str) and branch
            and not branch.startswith("-")):
        return False
    tip = f"origin/{branch}"
    if not _git_ok(worktree, "rev-parse", "--verify", "--quiet", f"{tip}^{{commit}}"):
        return False
    commits = list(dict.fromkeys(COMMIT.findall(text)))[:MAX_TOKENS]
    if any(_git_ok(worktree, "merge-base", "--is-ancestor", f"{token}^{{commit}}", tip) for token in commits):
        return True
    return any(_git_ok(worktree, "cat-file", "-e", f"{tip}:{path}") for path in _paths(text))


def _paths(text: str) -> list[str]:
    found: dict[str, None] = {}
    for word in text.split():
        token = LINE_SUFFIX.sub("", word.lstrip(OPENING).rstrip(CLOSING))
        if (PATH.fullmatch(token) and ("/" in token or EXTENSION.search(token)) and not token.startswith("-")
                and ".." not in token.split("/")):
            found[token] = None
    return list(found)[:MAX_TOKENS]


def _git_ok(worktree: str, *words: str) -> bool:
    environ = {key: value for key, value in os.environ.items() if key not in REPOSITORY_ENV}
    try:
        done = subprocess.run(["git", "-C", worktree, *words], env=environ, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=GIT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return done.returncode == 0
