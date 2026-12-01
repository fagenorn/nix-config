"""`ClassScope`: the `test_case` a world holds when it lives for a whole test class."""

from __future__ import annotations

import unittest


class ClassScope(unittest.TestCase):
    """The `test` of a world one class holds for its whole run: its cleanups are the class's, run once
    after the class's last test, and nothing of it is reused by another run."""

    def __init__(self, owner: type[unittest.TestCase]) -> None:
        super().__init__("run")
        self.owner = owner

    def addCleanup(self, function, /, *args, **kwargs) -> None:
        self.owner.addClassCleanup(function, *args, **kwargs)
