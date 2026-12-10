"""The system's `ps`, `lsof` and `pgrep`, each by absolute path, fixed when this module is imported.

The claude-code package puts a procps `ps` first on PATH, built without setuid, and on darwin that build drops the first
letter of the state column: a lone `T` or `S` prints blank, and `Zs` or `Ss` prints `s`. A process table read through a bare
`ps` then loses a stopped process and lists a zombie as live. A reader of the process table runs these constants instead
and never looks the tool up on PATH.

On darwin they are `/bin/ps`, `/usr/sbin/lsof` and `/usr/bin/pgrep`. On Linux each is the first existing path among
`/run/current-system/sw/bin/<tool>` (NixOS), `/usr/bin/<tool>` and `/bin/<tool>` (CI runners), else the last candidate, so
a read through a missing program fails and its caller reads the table as unread.
"""

from __future__ import annotations

import os
import sys

_DARWIN = {"ps": "/bin/ps", "lsof": "/usr/sbin/lsof", "pgrep": "/usr/bin/pgrep"}
_LINUX_DIRECTORIES = ("/run/current-system/sw/bin", "/usr/bin", "/bin")


def _locate(tool: str) -> str:
    if sys.platform == "darwin":
        return _DARWIN[tool]
    candidates = [f"{directory}/{tool}" for directory in _LINUX_DIRECTORIES]
    return next((path for path in candidates if os.path.exists(path)), candidates[-1])


PS = _locate("ps")
LSOF = _locate("lsof")
PGREP = _locate("pgrep")
