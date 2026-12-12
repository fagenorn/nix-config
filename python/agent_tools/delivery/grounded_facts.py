"""`grounded-facts`: whether the facts of a `no-longer-applies` answer name something real (issue 2524).

`grounded-facts --worktree <path> --branch <branch> --facts <text>` prints one JSON line, `{"verdict": "grounded"}` and exit 0
when the facts name a commit that is an ancestor of `origin/<branch>` or a file at the tip of `origin/<branch>`, else
`{"verdict": "ungrounded"}` and exit 1. A usage error is exit 2 with a message on stderr. The facts are model text, so the engine
passes them with `--stdin-args` (`stdin_args`). Git is read in `worktree` on every call (nothing is cached). A commit is a token
of 7 to 40 hex digits, checked with `git merge-base --is-ancestor <token>^{commit} origin/<branch>`. A file is a path-shaped
token (word characters, `.` and `-` in `/`-separated parts, with a `/` or an extension), with surrounding backticks, quotes and
brackets, trailing punctuation and a `:line[:column]` suffix removed, checked with `git cat-file -e origin/<branch>:<path>`. A git
failure of any kind (no such ref, no git, a timeout) counts as naming nothing, so the answer is unusable: it fails closed.

The delivery engine asks this command through its command table (`engine_commands.run`) and imports none of it, so the engine
package, whose size `size_caps` caps, holds no git reading.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess

from agent_tools.delivery import stdin_args

COMMAND = "grounded-facts"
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=COMMAND)
    parser.add_argument("--worktree", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--facts", required=True)
    args = parser.parse_args(stdin_args.expand(argv, parser))
    grounded = names_real(args.facts, args.worktree, args.branch)
    print(json.dumps({"verdict": "grounded" if grounded else "ungrounded"}))
    return 0 if grounded else 1


if __name__ == "__main__":
    raise SystemExit(main())
