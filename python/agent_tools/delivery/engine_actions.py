"""The actions the engine core returns and the records of a replay: plain data, defined apart so the core stays
within its size cap. `engine_core` re-exports every name here."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RunCommand:
    step: str
    visit: int
    command: str
    subcommand: str | None
    args: tuple[tuple[str, object], ...]
    recheck: bool = False
    model: frozenset[str] = frozenset()


@dataclass(frozen=True)
class StartSession:
    step: str
    visit: int
    role: str
    prompt: str
    reply: str
    args: tuple[tuple[str, object], ...]


@dataclass(frozen=True)
class RunGroup:
    step: str
    visit: int
    members: tuple[RunCommand | StartSession, ...]


@dataclass(frozen=True)
class RunCall:
    step: str
    visit: int
    procedure: str
    items: tuple[object, ...] | None
    parallel: int
    args: tuple[tuple[str, object], ...]
    recheck: bool = False


@dataclass(frozen=True)
class Stop:
    name: str
    need: str
    reenter: str


@dataclass(frozen=True)
class Done:
    pass


Action = RunCommand | StartSession | RunGroup | RunCall | Stop | Done


@dataclass(frozen=True)
class Transition:
    step: str
    outcome: str
    target: str
    visit: int = field(default=0, compare=False)  # the step's visit number the transition left
    dropped: tuple[dict, ...] = field(default=(), compare=False)  # findings the step's grader dropped
    named: tuple[dict, ...] = field(default=(), compare=False)  # findings the step's grader names


@dataclass(frozen=True)
class Graded:
    step: str
    visit: int
    outcome: str
    target: str


@dataclass(frozen=True)
class Replay:
    action: Action
    transitions: tuple[Transition, ...]
    graded: tuple[Graded, ...] = ()
