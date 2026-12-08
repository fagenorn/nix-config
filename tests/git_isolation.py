"""Environment isolation for tests that run `git -C <dir>` against a repository they own."""

import os


def git_env() -> dict[str, str]:
    """The environment with every `GIT_*` variable removed, so no variable the caller
    exported (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, ...) selects the repository a
    `git -C <dir>` command acts on."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
