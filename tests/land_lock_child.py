"""Stand-ins for the adapter's `subprocess` in tests of what runs the land lock through `land_lock_adapter`.

`ScriptedChild` records each `forge-claim land ...` argv and answers with the one JSON line the test scripts: the
adapter's whole contract is that line, so a test that grades what the callers do with an answer needs no lock behind
it and no .NET tool. It records the argv of every child it was asked for.
"""
import json
import os
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from unittest import TestCase, mock

from agent_tools.claims import land_lock_adapter

Answer = Mapping | str | Callable | list  # a JSON answer, a raw stdout, a function of the argv, or a queue of them


class ScriptedChild:
    """Answers each `land <action>` child with what `answers` holds for the action: a dict (printed as the one JSON
    line), a string (printed as it is), a function of the whole argv returning either, or a list of these, taken one
    child at a time with the last repeating. An action no answer is scripted for fails the test."""

    TOOL = "/scripted/agent-tools"  # what `AGENT_TOOLS_DOTNET` names while this child is installed: it is never started

    def __init__(self, answers: Mapping[str, Answer] | None = None) -> None:
        self.answers: dict[str, Answer] = {action: list(answer) if isinstance(answer, list) else answer
                                           for action, answer in (answers or {}).items()}
        self.argvs: list[list[str]] = []

    def script(self, action: str, answer: Answer) -> None:
        self.answers[action] = list(answer) if isinstance(answer, list) else answer

    def actions(self) -> list[str]:
        """The `land` action of each child asked for so far."""
        return [argv[argv.index("land") + 1] for argv in self.argvs]

    def run(self, argv, **kwargs):
        self.argvs.append(list(argv))
        action = argv[argv.index("land") + 1]
        answer = self.answers.get(action)
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(list(argv))
        if answer is None:
            raise AssertionError(f"no answer is scripted for `land {action}`")
        stdout = answer if isinstance(answer, str) else json.dumps(answer) + "\n"
        return SimpleNamespace(stdout=stdout, returncode=0)


def install(test: TestCase, child) -> None:
    """Make `child` the adapter's `subprocess` until the test's cleanup; a `ScriptedChild` also has the `dotnet` row
    name a tool (`AGENT_TOOLS_DOTNET`), so the argv is built as it is on an installed host."""
    patch = mock.patch.object(land_lock_adapter, "subprocess", child)
    patch.start()
    test.addCleanup(patch.stop)
    if isinstance(child, ScriptedChild):
        env = mock.patch.dict(os.environ, {"AGENT_TOOLS_DOTNET": child.TOOL})
        env.start()
        test.addCleanup(env.stop)
