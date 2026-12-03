"""Stand-ins for the adapter's `subprocess` in tests of what runs the land lock through `land_lock_adapter`.

`InProcessChild` runs `forge_claim.main` on the argv from `land` on, in this process: the argv is parsed for real, the
fake forge answers in process, and a test that moves the land lock's clock (`forge_land_lock.monotonic`, `sleep`,
`BOUND`) or patches `spawn_keeper` sees its patch, as it would not in a real child. `RecordingChild` starts the real
child process under an environment that reaches the fake forge. Each records the argv of every child it was asked for.
"""
import contextlib
import io
import subprocess
from collections.abc import Mapping
from types import SimpleNamespace
from unittest import TestCase, mock

from agent_tools.claims import forge_claim, land_lock_adapter


class InProcessChild:
    def __init__(self) -> None:
        self.argvs: list[list[str]] = []

    def run(self, argv, **kwargs):
        self.argvs.append(list(argv))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = forge_claim.main(argv[argv.index("land"):])
        return SimpleNamespace(stdout=out.getvalue(), returncode=code)


class RecordingChild:
    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = dict(env)
        self.argvs: list[list[str]] = []

    def run(self, argv, **kwargs):
        self.argvs.append(list(argv))
        return subprocess.run(argv, env=self.env, **kwargs)


def install(test: TestCase, child) -> None:
    """Make `child` the adapter's `subprocess` until the test's cleanup."""
    patch = mock.patch.object(land_lock_adapter, "subprocess", child)
    patch.start()
    test.addCleanup(patch.stop)
