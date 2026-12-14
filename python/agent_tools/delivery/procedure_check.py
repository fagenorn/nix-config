"""The delivery procedure format and its check (#1508).

A procedure directory holds procedure files `<name>.json` (every `*.json` not ending `.reply.json`), prompt files `*.md` and
reply schema files `*.reply.json`. A procedure's name is its file stem and matches `^[a-z][a-z0-9-]*$`. Every file is strict
JSON: a duplicate key or a non-finite literal makes it unreadable.

Header. A procedure is an object with these members: `format` (the integer 1, the only version number), `inputs` (distinct
names matching `^[a-z][a-z0-9_]*$`), `stops` (stop name -> object with `need`, one of `NEEDS`, and `reenter`, a step
id, optional `pinned`, a bool: a continue re-enters a pinned stop's `reenter` step without rewinding to an earlier
stale result, optional `again`, a non-empty list of distinct step ids: a continue re-enters the latest arrival of
one of them when the run has one (`engine_core.again`), else the `reenter` step, optional `answerable`, only `false`, only on an
`owner-decision` stop: the stop takes no `--answer` (a continue only), and optional `round`, a `<step>.<member>` path naming a step of the procedure: a round stop never ends
a run, the engine continues it itself (`engine_rounds`), so a parent call's outcomes leave it out) and `steps` (a non-empty list), all required, and `keep_alive`,
optional (a procedure with none runs no keep-alive): an object with `command`, a command id, optional `subcommand`, and `in`, a list of distinct `run.<input>` paths, the
one keep-alive command and where its arguments come from. A procedure naming a `keep_alive` declares a stop `claim-lost`, whose need is `nothing` and which takes no `round` (a lost claim ends the run and asks no one; any other need, or a round, is an `invalid_field`). `grant`, optional, an object of exactly `step`, `stage` and `stops` (issue 2573): `step` names a `call` step
of the procedure whose stage is `stage`, one of `STAGES`, and `stops` is a non-empty list of distinct declared stops, none of them `pinned`: the stops at which a granted continue
(`engine deliver --answer --grant`) enters that step with no visit, so `flow_graph` goes from each of those stops to it, never from `START`, and a step only a granted continue enters is not `unreachable_step`
(a `grant` step absent or a stop undeclared is `unknown_target`; a step that is no `call` step or of another stage, or a pinned stop, is `invalid_field`; a stage outside `STAGES` is `unknown_stage`). A stop is never named `done`, `exhausted`,
`out-of-bounds`, `quota-wait`, `tool-denied`, `procedure-moved`, `engine-updated`, `unread-answer`, `superseded` or like a step. `exhausted` and `out-of-bounds` are reserved: no stop, declared verdict or
reply enum value carries either. `quota-wait` is the engine's own stop, taken when every account is out of usage (`engine_shell`); `tool-denied` is the engine's own stop,
taken when a session was denied a tool call (`engine_shell`); `procedure-moved` is the engine's own stop, taken when a continued run's copy is refused and the active
procedures do not continue its ledger (`engine_migrate`); `engine-updated` is the engine's own stop, taken when an installed file the process depends on changed under it (`engine_shell`); `unread-answer` is the engine's own stop, taken when an
answered continue's route reads no answer (`engine_rounds.route_reads`, `engine_shell`); `superseded` is the engine's own stop for a continued run whose procedure copy is in a format the engine does
not read (`engine_shell`).

Step. Common members: `id` (never `run` or `done`), `stage` (one of `STAGES`),
`kind` (one of `KINDS`), `holds` (one of `HOLDS`, required: how long the step's
stored result holds when a stopped run continues: `run` for the rest of the run, `live` never, and `holds: head` was retired, so it is an `invalid_field`; `read` is `live` for a command that changes nothing, which a
continue that would resume an interrupted session runs again first, and the session is resumed when it answers as before), `in` (distinct paths,
`<step id>.<member>` or `run.<input>`), `on` (outcome -> target; required on every step except a group
member, forbidden on one), `max_visits` (integer >= 1; its presence makes the
step bounded) and `mutates` (bool). A command step also has `heavy` (bool): the engine holds a build slot around its processes and no other time; a step that runs a `HEAVY_COMMANDS` command carries `heavy: true`, and no other kind carries `heavy`. Kind members: `command`: `command`,
optional `subcommand`, optional `wait` (one of `WAITS`), its arguments being its `in` paths, and optional `check`
(an object with `command` and optional `subcommand`: the command that reads
whether the step's effect already happened; a command step with `mutates` true
requires one and no other step carries one); `agent`: `role`,
`prompt` (a bare `*.md` name), `reply` (a bare `*.reply.json` name),
`outcome_from`, optional `worktree` (an object of exactly `path` and `branch`, each one of the step's
`in` paths, only on a step whose `role` is in `WHOLE_SHELL_ROLES`) and optional `nonblank` (a non-empty object of
outcome -> non-empty list of distinct reply member names: such an outcome with a blank, empty or whitespace only, member
is no usable reply, asked once more on the same session, then `no-reply`; `engine_session.reading_problem`) and optional
`refuse` (a non-empty object of outcome -> non-empty list of distinct paths, each one of the step's `in` paths: such an
outcome is no usable reply while any listed value of the step's resolved arguments is set, not null and not "": it is
handled as a blank `nonblank` member, asked once more on the same session, then `no-reply`, the problem
`reply.<outcome_from> '<outcome>' is refused: <path> is set` kept in the launch record) and optional `grounded` (a non-empty
object of outcome -> an object of exactly `member`, `worktree` and `branch`: such an outcome is no usable reply unless the text of
its reply `member` names a commit that is an ancestor of `origin/<branch>` or a file at its tip, read with git in `worktree`
(the `grounded-facts` command; a git failure names nothing); `worktree` and `branch` are paths among the step's `in`, `member` a
required string property of its reply; it is checked after `nonblank` and handled like it, the problem
`reply.<member> names neither a commit of origin/<branch> nor a file at its tip` kept in the launch record); `decide`: `grader`; `group`: `members`, a non-empty list of
objects with exactly `step` and `pass` (distinct strings); `call`: `procedure`,
optional `each` (one of the step's `in` paths), `parallel` (an integer >= 1,
only with `each`), `sequential` (`true`, only with `each` and never with `parallel`: the call runs its items one at a time, in
list order, and admits no item after a child whose end is not `done`, so its `items` list the children that ran and its
outcome is that of the child that stopped) and `returns` (only without `each`: a non-empty list of distinct `<step>.<member>` paths of the child
procedure, never `run.<input>`, no two with the same member name and none named `items`; each member is published under its
bare name on the call's result when the call ends `done`). A member a level does not define is `undefined_field`.

Groups. A group member is a step of the same list, listed by exactly one group, not a group, not the first step and never an
`on` target or a stop's `reenter`. The first step is the entry. Command ids and verdicts are declared in
`command_verdicts.json`: an object keyed by command-table id whose value is `null` (not declared yet), `{"verdicts": [...]}`
or `{"subcommands": {<subcommand>: [...]}}`.

Phases. One defect yields one refusal, ordered by procedure name, phase, then step position, and naming the step id, or `None`
for a header, `keep_alive` or stop defect. Phase A (structure, per file): `unreadable_procedure`, `undefined_field`,
`invalid_field`, `unknown_stage`, `duplicate_step`. A file with a phase A refusal gets no other phase.

Phase B (references, only on a file with no phase A refusal; the header, `keep_alive` and stops first, then the steps in
order): `invalid_field` (also a stop `round` whose step is no step), `unknown_target` (an `on` target that is no step, stop or `done`, a stop `reenter` or a group member `step` that is
no step), `missing_claim_lost` (a `keep_alive` and no stop `claim-lost`), `unknown_command` and `undeclared_verdicts` (a
`command` step, its `check` or `keep_alive` against `command_verdicts.json`: an id that is no key, or a `subcommand` on a `verdicts`-form
declaration, is the first; a `null` declaration, or a `subcommands`-form declaration that lacks the named subcommand, is the
second), `unknown_role` (not in `ROLES`), `missing_prompt`, `missing_reply` (no such file in the procedure directory, a file
that resolves outside it, or for `missing_prompt` a prompt that is not UTF-8 text), `invalid_reply` (a step's `nonblank`, `refuse` or `grounded` names an outcome outside the
enum of its reply, a `refuse` path or a `grounded` worktree or branch outside the step's `in`, or a `nonblank` or `grounded` member that is not a required string property of it; or the reply schema is not
a strict-JSON object with a `properties` object, a `required` list of strings that contains `outcome_from`, and an `enum` of
distinct non-empty strings under `properties[outcome_from]` that names neither `exhausted` nor `no-reply`, both reserved), `unsupported_reply` (a reply schema that passes
`invalid_reply` but uses a construct outside the subset `engine_reply` defines, named in the detail), `unknown_grader`
(not in `GRADERS`) and `missing_procedure` (a `call` child file is absent; a child that exists but fails phase A gives the parent no refusal).

`Resolved` records what each step's references resolved to: a `StepResolved` per step id (a member is `None` when its
reference failed or does not apply; `child_stops` is set only when the child loaded with no phase A refusal) and `keep_alive`,
the keep-alive command's outcomes or `None`.

Phase C, graph (only on a file with no phase A refusal and no `unknown_target`; the steps in order, `unreachable_done`
first): `unreachable_step` (a step the walk of `flow_graph` from the first step does not reach, `flow_graph` carrying the
renewal failure as an edge to `claim-lost` into a `mutates` step; a group member is reached when its group is),
`unreachable_done` (no reachable step has an `on` entry to `done` that is an edge of `flow_graph`), `unmapped_outcome` and
`unknown_outcome` (a step's `on` keys against `outcomes_of`; an `agent` step also produces `no-reply`, the shell's outcome when
no valid reply came back, so a non-member agent step whose `on` lacks it is `unmapped_outcome`; an agent step outside a group also
produces `out-of-bounds`, which its `on` must map, and a command step may map it; a command step also produces
`refused`, because the engine calls the lifecycle guard before every command (issue 1515), so its `on` maps it; a step in
`exhaustible` also produces `exhausted`, any step may map it, and a group member's `pass` entries are checked at the
group, where neither `no-reply` nor `refused` passes) and `unbounded_cycle` (a cycle among steps
with no `max_visits`, or a step on a cycle whose `exhausted` target re-enters the loop, or a loop through the `exhausted`
entries of steps on a cycle, alone or mixed with ordinary entries, which never ends once every bound is spent; refused at its
first step). An outcome check whose reference failed phase B is skipped for that step.

Phase C, data flow (after the graph checks; in step order, the header's `keep_alive` first): `unproduced_input` (an `in` path
`run.<n>` whose `n` is not a header input, or `<X>.<m>` where `X` is not produced on every route to the step: `X` is a
non-member step, or a member of a group, among the `dominators` of the step without itself; a group member is dominated
through its group; a step never reads its own result; a step the walk does not reach, and a member of a group it does not
reach, skip this route check and keep the `run.<n>` and member checks; a step's `no-reply` result is `{}`, so the edge
it maps `no-reply` to produces none of its members, and a reader reached through it is refused), `unknown_member` (`X` is an agent step whose reply
schema resolved and `m` is not in its `properties` or its `required` list, since a value the reply may leave out cannot be
consumed; a step ended by a bound (`out-of-bounds`) produces none of its members, so a read of `<X>.<m>` is refused on a
route where `X` ended by the bound, unless the route reenters `X` and passes a normal outcome before the reader (the `exhausted` entry of a step on a cycle follows an earlier visit and keeps that visit's reply, unless the bound route leads back to the step); `X` is a decide step and `m` is not `verdict`, the only member its result publishes; the result of any other kind
declares no schema and is not member-checked; a call step publishes `items` and the members its `returns` names, and a read of
any other member is `unknown_member`), `unknown_placeholder` (a `{{<path>}}` of the step's prompt that is none of
its `in` paths; skipped when the prompt is missing) and `each_not_a_list` (a `call` step's `each` path that resolved with
no refusal above and reads a value that is not a list: a run input, a decide step's `verdict`, an agent reply member
whose property schema has no `"type": "array"`, or a member of a platform command's output that
`PLATFORM_LISTS` does not name (or, for a subcommand `SUBCOMMAND_LISTS` names, that its own list does not name); a path that did not resolve keeps its own refusal alone, and a producer of any other
kind, a project command, or an agent whose reply did not resolve, declares no schema and is not list-checked).

Phase C, returns (after the data-flow checks of a file whose graph checks ran, and after every file resolved, so a child
later in name order is known): each path `X.m` of a call's `returns`, against the child. `unproduced_input` at the call: `X`
is no step of the child, or its result is not stored on every route from the child's start to its `done` (the route graph
is `result_flow_graph` of the child with `done` made a step, so the no-reply, bound and exhaustion rules of data flow hold; a
child whose `done` is unreachable is skipped, it carries its own `unreachable_done`). `unknown_member` at the call: `X` is
no agent or command step outside a group (a decide verdict and a group grade are never stored), or `X` is an agent step whose
reply resolved and `m` is not both in its `properties` and its `required` list. A parent step that reads `C.m` of a call `C`
with `returns` needs `C(returned)`, the call ended `done`, among its dominators: a route through a stop of `C` carries
no returned member. The `exhausted` entry of a bounded call whose `done` runs it again keeps the previous `done` visit's
returned members, so its target is reached through `C(returned)` unless another outcome of `C` loops back to `C`. A
returned member of a command step that is not `reason` or `verdict`, the only members a refusal stores, is also
`unproduced_input` at the call when the step's `refused` target leads to the child's `done` without entering the step again.

Command. `python -m agent_tools.delivery.procedure_check --procedures=<dir> [--project-command=<id>]... [--without-caps]`
checks a procedure directory and prints one line of compact sorted-key JSON. `--procedures` is required;
`--project-command` repeats and names a project command id, declared with the default verdicts and overriding a platform
declaration of the same id (`declarations`); `--without-caps` measures nothing, so `breaches` is empty. The engine passes
each value as `--option=<value>`, so a value that starts with `-` is never read as an option. Nothing else is an option.
The line is the one `engine check` prints:

- exit 0: `{"breaches": [...], "procedures": [<names>], "verdict": "ok"}`, `breaches` always present, the breaches of
  `size_caps.breaches` (a breach is reported, never refused: a set over a cap passes);
- exit 1: `{"breaches": [...], "refusals": [...], "verdict": "refused"}`, both lists always present, `refusals` not
  empty, the breaches beside them and the refusals of `check_directory` in their order;
- exit 2, stdout empty and one stderr line `procedure-check: <reason>`: a usage error, `--procedures` not a directory, a
  directory with no procedure file, an invalid `command_verdicts.json`, or a file the measure cannot read.

The check is a process of its own: the engine runs it, it starts no process, opens no socket and reads no environment
variable."""

from __future__ import annotations

import argparse
import copy
import importlib.resources
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from agent_tools.delivery import engine_graders, size_caps
from agent_tools.delivery.engine_graders import GRADERS
from agent_tools.delivery.engine_reply import schema_problem
from agent_tools.delivery.procedure_terms import (
    CLAIM_LOST, ENGINE_FAULT, ENGINE_UPDATED, EXHAUSTED, FORMAT, HEAVY_COMMANDS, INPUT_RE, NAME_RE, NEEDS, NO_REPLY, OUT_OF_BOUNDS, PLACEHOLDER_RE, PROCEDURE_MOVED,
    QUOTA_WAIT, REFUSAL_MEMBERS, ROLES, STAGES, SUPERSEDED, TOOL_DENIED, UNREAD_ANSWER, WAITS, WHOLE_SHELL_ROLES, CommandDeclaration, DeclarationError, _inside, _strict_load, load_commands,
    readable_format)

ENGINE_DIR = Path(importlib.resources.files("agent_tools.delivery"))
PROJECT_DECLARATION = CommandDeclaration((), {})

KINDS = ("command", "agent", "decide", "group", "call")
DEFECTS = ("unreadable_procedure", "undefined_field", "invalid_field",
           "unknown_stage", "duplicate_step", "unknown_target", "unknown_command",
           "undeclared_verdicts", "missing_claim_lost", "unknown_role", "missing_prompt", "missing_reply",
           "invalid_reply", "unsupported_reply", "unknown_grader", "missing_procedure",
           "unreachable_step", "unreachable_done", "unmapped_outcome",
           "unknown_outcome", "unbounded_cycle", "unproduced_input",
           "unknown_member", "unknown_placeholder", "each_not_a_list")
REFUSED = "refused"
GROUNDED_MEMBERS = {"member", "worktree", "branch"}
START = "(start)"

PATH_RE = re.compile(r"^([a-z][a-z0-9-]*)\.([a-z][a-z0-9_]*)$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

# The members of each platform command's JSON output that are lists; every other member is not one.
PLATFORM_LISTS: Mapping[str, frozenset[str]] = {
    "closing": frozenset(),
    "diff-scope": frozenset({"files"}),
    "forge-claim": frozenset(),
    "independent-review": frozenset({"findings"}),
    "issue-setup": frozenset(),
    "landing": frozenset(),
    "look-approval": frozenset({"acs", "covers"}),
    "mechanical-fix": frozenset({"findings"}),
    "resolve-project": frozenset(),
    "verified-tree": frozenset({"results"}),
    "verify-rounds": frozenset({"changed_paths", "guards", "outside_diff", "problems", "results"}),
}
# A command whose subcommands publish different lists: the member must be one the step's own subcommand lists.
SUBCOMMAND_LISTS: Mapping[tuple[str, str], frozenset[str]] = {
    ("verify-rounds", "round"): frozenset({"guards", "problems", "results"}),
    ("verify-rounds", "round-reviewed"): frozenset({"guards", "problems", "results"}),
    ("verify-rounds", "fix-range"): frozenset({"changed_paths", "outside_diff"}),
    ("verify-rounds", "retested"): frozenset(),
    ("verify-rounds", "early"): frozenset({"results"}),
    ("issue-setup", "outline-preflight"): frozenset({"slices"}),
    ("issue-setup", "outline-lanes"): frozenset({"lanes"}),
    ("issue-setup", "outline-lane"): frozenset({"slices"}),
}

HOLDS = ("run", "live", "read")
COMMON_REQUIRED = ("id", "stage", "kind", "holds")
COMMON_OPTIONAL = ("in", "on", "max_visits", "mutates", "heavy")
KIND_MEMBERS = {
    "command": (("command",), ("subcommand", "check", "wait")),
    "agent": (("role", "prompt", "reply", "outcome_from"), ("worktree", "nonblank", "refuse", "grounded")),
    "decide": (("grader",), ()),
    "group": (("members",), ()),
    "call": (("procedure",), ("each", "parallel", "sequential", "returns")),
}


@dataclass(frozen=True)
class Refusal:
    procedure: str
    step: str | None
    defect: str
    detail: str

    def as_json(self) -> dict:
        return {"defect": self.defect, "detail": self.detail,
                "procedure": self.procedure, "step": self.step}


@dataclass(frozen=True)
class StepResolved:
    """What one step's references resolved to; `None` is unresolved or n/a."""

    outcomes: tuple[str, ...] | None = None
    reply_properties: frozenset[str] | None = None
    reply_required: frozenset[str] | None = None
    reply_lists: frozenset[str] | None = None
    child_stops: tuple[str, ...] | None = None
    prompt: str | None = None


@dataclass(frozen=True)
class Resolved:
    """The resolved references of one procedure (phase B), by step id."""

    steps: Mapping[str, StepResolved]
    keep_alive: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CheckResult:
    procedures: tuple[str, ...]
    refusals: tuple[Refusal, ...]
    resolved: Mapping[str, Resolved]


class _Findings:
    def __init__(self, procedure: str) -> None:
        self.procedure = procedure
        self.refusals: list[Refusal] = []

    def add(self, defect: str, detail: str, step: str | None = None) -> None:
        self.refusals.append(Refusal(self.procedure, step, defect, detail))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _members(obj: dict, required: tuple, optional: tuple, found: _Findings,
             step: str | None, where: str) -> None:
    for member in obj:
        if member not in required and member not in optional:
            found.add("undefined_field", f"{where} defines no member {member!r}.", step)
    for member in required:
        if member not in obj:
            found.add("invalid_field", f"{where} requires the member {member!r}.", step)


def _distinct_strings(value: object) -> bool:
    return (isinstance(value, list) and all(isinstance(item, str) for item in value)
            and len(set(value)) == len(value))


def _paths(value: object, only_run: bool, found: _Findings, step: str | None,
           where: str) -> None:
    if not _distinct_strings(value):
        found.add("invalid_field", f"{where} is a list of distinct paths.", step)
        return
    for path in value:
        match = PATH_RE.fullmatch(path)
        if match is None:
            found.add("invalid_field", f"{where} path {path!r} is not <step>.<member> or run.<input>.", step)
        elif only_run and match.group(1) != "run":
            found.add("invalid_field", f"{where} path {path!r} must be a run.<input> path.", step)


def _header(doc: dict, found: _Findings) -> None:
    _members(doc, ("format", "inputs", "stops", "steps"), ("keep_alive", "grant"), found, None, "a procedure")
    if "format" in doc and not readable_format(doc["format"]):
        found.add("invalid_field", f"format must be the integer {FORMAT}.")
    if "grant" in doc:
        grant = doc["grant"]
        if not isinstance(grant, dict):
            found.add("invalid_field", "grant must be an object.")
        else:
            _members(grant, ("step", "stage", "stops"), (), found, None, "grant")
            if "step" in grant and not _is_text(grant["step"]):
                found.add("invalid_field", "grant step must be a step id.")
            if "stage" in grant and not (isinstance(grant["stage"], str) and grant["stage"] in STAGES):
                found.add("unknown_stage", f"grant stage must be one of {', '.join(STAGES)}.")
            if "stops" in grant and not (_distinct_strings(grant["stops"]) and grant["stops"]
                                         and all(_is_text(item) for item in grant["stops"])):
                found.add("invalid_field", "grant stops must be a non-empty list of distinct stop names.")
    if "keep_alive" in doc:
        keep_alive = doc["keep_alive"]
        if not isinstance(keep_alive, dict):
            found.add("invalid_field", "keep_alive must be an object.")
        else:
            _members(keep_alive, ("command", "in"), ("subcommand",), found, None, "keep_alive")
            for member in ("command", "subcommand"):
                if member in keep_alive and not (
                        isinstance(keep_alive[member], str) and NAME_RE.fullmatch(keep_alive[member])):
                    found.add("invalid_field", f"keep_alive {member} must match {NAME_RE.pattern}.")
            if "in" in keep_alive:
                _paths(keep_alive["in"], True, found, None, "keep_alive in")
    if "inputs" in doc:
        inputs = doc["inputs"]
        if not _distinct_strings(inputs) or not all(INPUT_RE.fullmatch(name) for name in inputs):
            found.add("invalid_field", f"inputs is a list of distinct names matching {INPUT_RE.pattern}.")


def _stops(doc: dict, ids: set[str], found: _Findings) -> None:
    stops = doc.get("stops")
    if "stops" not in doc:
        return
    if not isinstance(stops, dict):
        found.add("invalid_field", "stops must be an object.")
        return
    for name, stop in stops.items():
        if not NAME_RE.fullmatch(name):
            found.add("invalid_field", f"stop name {name!r} must match {NAME_RE.pattern}.")
        elif name in ("done", EXHAUSTED, OUT_OF_BOUNDS, QUOTA_WAIT, TOOL_DENIED, PROCEDURE_MOVED, ENGINE_UPDATED, ENGINE_FAULT, UNREAD_ANSWER, SUPERSEDED) or name in ids:
            found.add("invalid_field",
                      f"stop name {name!r} is `done`, `{EXHAUSTED}`, `{OUT_OF_BOUNDS}`, `{QUOTA_WAIT}`, `{TOOL_DENIED}`, "
                      f"`{PROCEDURE_MOVED}`, `{ENGINE_UPDATED}`, `{ENGINE_FAULT}`, `{UNREAD_ANSWER}`, `{SUPERSEDED}` or a step id.")
        if not isinstance(stop, dict):
            found.add("invalid_field", f"stop {name!r} must be an object.")
            continue
        _members(stop, ("need", "reenter"), ("pinned", "round", "again", "answerable"), found, None, f"stop {name!r}")
        if "pinned" in stop and not isinstance(stop["pinned"], bool):
            found.add("invalid_field", f"stop {name!r} pinned must be a bool.")
        if "answerable" in stop and stop["answerable"] is not False:
            found.add("invalid_field", f"stop {name!r} answerable must be false: an answerable stop declares nothing.")
        elif "answerable" in stop and stop.get("need") != "owner-decision":
            found.add("invalid_field", f"stop {name!r} answerable is declared only on an owner-decision stop.")
        if "again" in stop and not (_distinct_strings(stop["again"]) and stop["again"]
                                    and all(_is_text(item) for item in stop["again"])):
            found.add("invalid_field", f"stop {name!r} again must be a non-empty list of distinct step ids.")
        if "round" in stop and not (isinstance(stop["round"], str) and PATH_RE.fullmatch(stop["round"])):
            found.add("invalid_field", f"stop {name!r} round must be a <step>.<member> path.")
        if "need" in stop and stop["need"] not in NEEDS:
            found.add("invalid_field", f"stop {name!r} need must be one of {', '.join(NEEDS)}.")
        if "reenter" in stop and not _is_text(stop["reenter"]):
            found.add("invalid_field", f"stop {name!r} reenter must be a step id.")
        if name == CLAIM_LOST and ("round" in stop or ("need" in stop and stop["need"] != "nothing")):
            found.add("invalid_field", f"stop {name!r} need must be `nothing` and takes no round: a lost claim ends the run and asks no one.")


@dataclass(frozen=True)
class _Layout:
    """What the step checks need to know about the whole list of steps."""

    listing: Mapping[str, int]
    targets: frozenset[str]


def _layout(doc: dict, steps: list) -> _Layout:
    listing: dict[str, int] = {}
    targets: set[str] = set()
    for item in steps:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "group" and isinstance(item.get("members"), list):
            for member in item["members"]:
                if isinstance(member, dict) and isinstance(member.get("step"), str):
                    listing[member["step"]] = listing.get(member["step"], 0) + 1
        if isinstance(item.get("on"), dict):
            targets.update(v for v in item["on"].values() if isinstance(v, str))
    if isinstance(doc.get("stops"), dict):
        for stop in doc["stops"].values():
            if isinstance(stop, dict) and isinstance(stop.get("reenter"), str):
                targets.add(stop["reenter"])
            if isinstance(stop, dict) and isinstance(stop.get("again"), list):
                targets.update(v for v in stop["again"] if isinstance(v, str))
    return _Layout(listing, frozenset(targets))


def _file_name(value: object, suffix: str) -> bool:
    return (isinstance(value, str) and FILE_RE.fullmatch(value) is not None
            and value.endswith(suffix) and value != suffix)


def _worktree(item: dict, label: str | None, found: _Findings) -> None:
    """An agent step's `worktree`: an object of `path` and `branch`, each one of the step's `in` paths."""
    worktree = item["worktree"]
    if item.get("role") not in WHOLE_SHELL_ROLES:
        found.add("invalid_field", f"worktree belongs only to a step whose role is one of "
                  f"{', '.join(WHOLE_SHELL_ROLES)}.", label)
    if not isinstance(worktree, dict):
        found.add("invalid_field", "worktree must be an object.", label)
        return
    _members(worktree, ("path", "branch"), (), found, label, "worktree")
    for member in ("path", "branch"):
        if member in worktree and not (isinstance(worktree[member], str)
                                       and worktree[member] in _listed(item)):
            found.add("invalid_field", f"worktree {member} must be one of the step's in paths.", label)


def _kind_members(item: dict, kind: str, label: str | None, found: _Findings) -> None:
    def invalid(detail: str) -> None:
        found.add("invalid_field", detail, label)

    if kind == "command":
        if "command" in item and not (isinstance(item["command"], str) and NAME_RE.fullmatch(item["command"])):
            invalid("command must be a command id.")
        if "subcommand" in item and not (isinstance(item["subcommand"], str) and NAME_RE.fullmatch(item["subcommand"])):
            invalid(f"subcommand must match {NAME_RE.pattern}.")
        if "wait" in item and item["wait"] not in WAITS:
            invalid(f"wait must be one of {', '.join(WAITS)}.")
        _check_member(item, label, found)
    elif kind == "agent":
        if "role" in item and not _is_text(item["role"]):
            invalid("role must be a non-empty string.")
        if "prompt" in item and not _file_name(item["prompt"], ".md"):
            invalid("prompt must be a bare *.md file name.")
        if "reply" in item and not _file_name(item["reply"], ".reply.json"):
            invalid("reply must be a bare *.reply.json file name.")
        if "outcome_from" in item and not _is_text(item["outcome_from"]):
            invalid("outcome_from must be a non-empty string.")
        if "worktree" in item:
            _worktree(item, label, found)
        if "nonblank" in item:
            _nonblank_shape(item["nonblank"], label, found)
        if "refuse" in item:
            _refuse_shape(item["refuse"], label, found)
        if "grounded" in item:
            _grounded_shape(item["grounded"], label, found)
    elif kind == "decide":
        if "grader" in item and not _is_text(item["grader"]):
            invalid("grader must be a non-empty string.")
    elif kind == "group":
        _group_members(item, label, found)
    elif kind == "call":
        if "procedure" in item and not (isinstance(item["procedure"], str) and NAME_RE.fullmatch(item["procedure"])):
            invalid("procedure must be a procedure name.")
        if "each" in item and not (isinstance(item["each"], str) and item["each"] in _listed(item)):
            invalid("each must be one of the step's in paths.")
        if "parallel" in item and not (_is_int(item["parallel"]) and item["parallel"] >= 1 and "each" in item):
            invalid("parallel must be an integer >= 1 and needs each.")
        if "sequential" in item:
            if item["sequential"] is not True:
                invalid("sequential must be true.")
            if "each" not in item:
                invalid("sequential needs each.")
            if "parallel" in item:
                invalid("sequential does not go with parallel.")
        if "returns" in item:
            _returns_shape(item, invalid)


def _returns_shape(item: dict, invalid: Callable[[str], None]) -> None:
    """A call step's `returns`: distinct child-step member paths whose bare names are distinct and not `items`."""
    paths = item["returns"]
    if not (_distinct_strings(paths) and paths):
        invalid("returns must be a non-empty list of distinct paths.")
        return
    if "each" in item:
        invalid("returns does not go with each.")
    names: list[str] = []
    for path in paths:
        match = PATH_RE.fullmatch(path)
        if match is None or match.group(1) == "run":
            invalid(f"returns path {path!r} must be a <step>.<member> path of the child procedure.")
        elif match.group(2) == "items":
            invalid("returns cannot name 'items', which a call already publishes.")
        else:
            names.append(match.group(2))
    if len(set(names)) != len(names):
        invalid("returns names one member twice.")


def _check_member(item: dict, label: str | None, found: _Findings) -> None:
    """A command step's `check` pairs with `mutates`: a mutating step has one, no other does."""
    mutating = item.get("mutates") is True
    if "check" not in item:
        if mutating:
            found.add("invalid_field", "a command step that mutates needs a check.", label)
        return
    check = item["check"]
    if not mutating:
        found.add("invalid_field", "check belongs only to a command step whose mutates is true.", label)
    if not isinstance(check, dict):
        found.add("invalid_field", "check must be an object.", label)
        return
    _members(check, ("command",), ("subcommand",), found, label, "check")
    for member in ("command", "subcommand"):
        if member in check and not (isinstance(check[member], str) and NAME_RE.fullmatch(check[member])):
            found.add("invalid_field", f"check {member} must match {NAME_RE.pattern}.", label)


def _listed(item: dict) -> list:
    return item["in"] if isinstance(item.get("in"), list) else []


def _group_members(item: dict, label: str | None, found: _Findings) -> None:
    members = item.get("members")
    if "members" not in item:
        return
    if not isinstance(members, list) or not members:
        found.add("invalid_field", "members must be a non-empty list.", label)
        return
    for member in members:
        if not isinstance(member, dict):
            found.add("invalid_field", "a group member must be an object.", label)
            continue
        _members(member, ("step", "pass"), (), found, label, "a group member")
        if "step" in member and not (isinstance(member["step"], str) and NAME_RE.fullmatch(member["step"])):
            found.add("invalid_field", "a group member step must be a step id.", label)
        passing = member.get("pass")
        if "pass" in member and not (_distinct_strings(passing) and passing):
            found.add("invalid_field", "a group member pass is a non-empty list of distinct strings.", label)


def _nonblank_shape(rule: object, label: str | None, found: _Findings) -> None:
    """`nonblank` is an object of outcome -> non-empty list of distinct reply member names."""
    if not (isinstance(rule, dict) and rule and all(_is_text(o) and _distinct_strings(m) and m and all(map(_is_text, m))
                                                    for o, m in rule.items())):
        found.add("invalid_field", "nonblank must be a non-empty object of outcome -> non-empty list of distinct "
                  "reply member names.", label)


def _refuse_shape(rule: object, label: str | None, found: _Findings) -> None:
    """`refuse` is an object of outcome -> non-empty list of distinct `in` paths."""
    if not (isinstance(rule, dict) and rule and all(_is_text(o) and _distinct_strings(m) and m and all(map(_is_text, m))
                                                    for o, m in rule.items())):
        found.add("invalid_field", "refuse must be a non-empty object of outcome -> non-empty list of distinct "
                  "paths.", label)


def _grounded_shape(rule: object, label: str | None, found: _Findings) -> None:
    """`grounded` is an object of outcome -> an object of exactly `member`, `worktree` and `branch`, each a non-empty string."""
    if not (isinstance(rule, dict) and rule and all(
            _is_text(o) and isinstance(r, dict) and set(r) == GROUNDED_MEMBERS and all(map(_is_text, r.values()))
            for o, r in rule.items())):
        found.add("invalid_field", "grounded must be a non-empty object of outcome -> an object of exactly "
                  "member, worktree and branch, each a non-empty string.", label)


def _grounded_reply(rule: object, reply: "_Reply", item: dict, label: str, found: _Findings) -> None:
    """Each outcome of the rule is in the reply's outcome enum, its member a required string property and its worktree and
    branch among the step's own `in`."""
    ins = item.get("in") if isinstance(item.get("in"), list) else []
    for outcome, parts in rule.items() if isinstance(rule, dict) else ():
        if outcome not in reply.outcomes:
            found.add("invalid_reply", f"grounded names the outcome {outcome!r}, outside the enum of {item['reply']}.", label)
        if not isinstance(parts, dict):
            continue
        if parts.get("member") not in reply.strings:
            found.add("invalid_reply", f"grounded names {parts.get('member')!r}, not a required string property of {item['reply']}.", label)
        for key in ("worktree", "branch"):
            if parts.get(key) not in ins:
                found.add("invalid_reply", f"grounded names the {key} {parts.get(key)!r}, which is not one of the step's in.", label)


def _refuse_reply(rule: object, reply: "_Reply", item: dict, label: str, found: _Findings) -> None:
    """Each outcome of the rule is in the reply's outcome enum and each path one of the step's own `in`."""
    ins = item.get("in") if isinstance(item.get("in"), list) else []
    for outcome, paths in rule.items() if isinstance(rule, dict) else ():
        if outcome not in reply.outcomes:
            found.add("invalid_reply", f"refuse names the outcome {outcome!r}, outside the enum of {item['reply']}.", label)
        for path in paths if isinstance(paths, list) else ():
            if path not in ins:
                found.add("invalid_reply", f"refuse names {path!r}, which is not one of the step's in.", label)


def _nonblank_reply(rule: object, reply: "_Reply", name: str, label: str, found: _Findings) -> None:
    """Each outcome of the rule is in the reply's outcome enum and each member a required string property."""
    for outcome, members in rule.items() if isinstance(rule, dict) else ():
        if outcome not in reply.outcomes:
            found.add("invalid_reply", f"nonblank names the outcome {outcome!r}, outside the enum of {name}.", label)
        for member in members if isinstance(members, list) else ():
            if member not in reply.strings:
                found.add("invalid_reply", f"nonblank names {member!r}, not a required string property of {name}.", label)


def _step(item: dict, index: int, layout: _Layout, found: _Findings) -> None:
    label = item["id"] if isinstance(item.get("id"), str) else None
    kind = item.get("kind")
    every_kind = tuple(m for req, opt in KIND_MEMBERS.values() for m in req + opt)
    if isinstance(kind, str) and kind in KIND_MEMBERS:
        required, optional = KIND_MEMBERS[kind]
        _members(item, COMMON_REQUIRED + required, COMMON_OPTIONAL + optional,
                 found, label, "a step")
    else:
        _members(item, COMMON_REQUIRED, COMMON_REQUIRED + COMMON_OPTIONAL + every_kind,
                 found, label, "a step")
        if "kind" in item:
            found.add("invalid_field", f"kind must be one of {', '.join(KINDS)}.", label)
    if "id" in item and not (isinstance(item["id"], str) and NAME_RE.fullmatch(item["id"])
                             and item["id"] not in ("run", "done")):
        found.add("invalid_field", f"id must match {NAME_RE.pattern} and not be run or done.", label)
    if "stage" in item:
        if not isinstance(item["stage"], str):
            found.add("invalid_field", "stage must be a string.", label)
        elif item["stage"] not in STAGES:
            found.add("unknown_stage", f"stage {item['stage']!r} is not one of the ten stages.", label)
    if "in" in item:
        _paths(item["in"], False, found, label, "in")
    if "max_visits" in item and not (_is_int(item["max_visits"]) and item["max_visits"] >= 1):
        found.add("invalid_field", "max_visits must be an integer >= 1.", label)
    if "holds" in item and item["holds"] not in HOLDS:
        found.add("invalid_field", f"holds must be one of {', '.join(HOLDS)}.", label)
    if "mutates" in item and not isinstance(item["mutates"], bool):
        found.add("invalid_field", "mutates must be a boolean.", label)
    if "heavy" in item and (kind != "command" or not isinstance(item["heavy"], bool)) or (item.get("command"), item.get("subcommand")) in HEAVY_COMMANDS and item.get("heavy") is not True:
        found.add("invalid_field", "heavy is a boolean of a command step only, and true on a step that runs a HEAVY_COMMANDS command.", label)
    if item.get("holds") == "read" and (kind != "command" or item.get("mutates") is True or "wait" in item):
        found.add("invalid_field", "holds read is for a command step that neither mutates nor waits.", label)
    if "on" in item:
        on = item["on"]
        if not (isinstance(on, dict) and all(_is_text(k) and _is_text(v) for k, v in on.items())):
            found.add("invalid_field", "on maps outcome names to target names.", label)
    if isinstance(kind, str):
        _kind_members(item, kind, label, found)
    _group_member_rules(item, index, layout, found, label)


def _group_member_rules(item: dict, index: int, layout: _Layout, found: _Findings,
                        label: str | None) -> None:
    if label is not None and label in layout.listing:
        if layout.listing[label] > 1:
            found.add("invalid_field", "a group member is listed by exactly one group.", label)
        if item.get("kind") == "group":
            found.add("invalid_field", "a group member is not itself a group.", label)
        if index == 0:
            found.add("invalid_field", "a group member is not the first step.", label)
        if label in layout.targets:
            found.add("invalid_field", "a group member is never an on target or a stop reenter.", label)
        if "on" in item:
            found.add("invalid_field", "a group member has no on.", label)
    elif "on" not in item:
        found.add("invalid_field", "a step that is no group member requires on.", label)


def check_structure(name: str, doc: object) -> list[Refusal]:
    """Phase A: the shape of one decoded procedure, F2-F5."""
    found = _Findings(name)
    if not isinstance(doc, dict):
        found.add("unreadable_procedure", "the procedure is not a JSON object.")
        return found.refusals
    steps = doc.get("steps")
    listed = steps if isinstance(steps, list) else []
    ids = {item["id"] for item in listed if isinstance(item, dict) and isinstance(item.get("id"), str)}
    _header(doc, found)
    _stops(doc, ids, found)
    if "steps" in doc and (not isinstance(steps, list) or not steps):
        found.add("invalid_field", "steps must be a non-empty list.")
    layout = _layout(doc, listed)
    seen: set[str] = set()
    repeated: set[str] = set()
    for index, item in enumerate(listed):
        if not isinstance(item, dict):
            found.add("invalid_field", "a step must be an object.")
            continue
        label = item.get("id")
        if isinstance(label, str):
            if label in seen and label not in repeated:
                repeated.add(label)
                found.add("duplicate_step", f"the step id {label!r} is used more than once.", label)
            seen.add(label)
        _step(item, index, layout, found)
    return found.refusals


@dataclass(frozen=True)
class _Reply:
    properties: frozenset[str]
    required: frozenset[str]
    outcomes: tuple[str, ...]
    lists: frozenset[str]
    strings: frozenset[str] = frozenset()


def _reply_schema(path: Path, outcome_from: str, name: str) -> _Reply | tuple[str, str]:
    """The reply schema's facts, or the defect and its detail."""
    try:
        schema = _strict_load(path)
    except (OSError, ValueError) as error:
        return "invalid_reply", " ".join(f"the reply schema cannot be read as strict JSON: {error}".split())
    if not isinstance(schema, dict):
        return "invalid_reply", "the reply schema is not a JSON object."
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return "invalid_reply", "the reply schema has no properties object."
    required = schema.get("required")
    if not isinstance(required, list) or not all(isinstance(n, str) for n in required):
        return "invalid_reply", "the reply schema has no required list of strings."
    if outcome_from not in required:
        return "invalid_reply", f"the reply schema does not require {outcome_from!r}."
    outcome = properties.get(outcome_from)
    enum = outcome.get("enum") if isinstance(outcome, dict) else None
    if (not isinstance(enum, list) or not enum or not all(_is_text(v) for v in enum)
            or len(set(enum)) != len(enum)):
        return "invalid_reply", f"properties.{outcome_from} has no enum of distinct non-empty strings."
    for reserved in (EXHAUSTED, OUT_OF_BOUNDS, NO_REPLY):
        if reserved in enum:
            return "invalid_reply", f"properties.{outcome_from} enum names {reserved!r}, which is reserved."
    problem = schema_problem(schema)
    if problem:
        return "unsupported_reply", f"{name} uses {problem}, outside the reply schema subset."
    lists = frozenset(name for name, schema in properties.items()
                      if isinstance(schema, dict) and schema.get("type") == "array")
    strings = frozenset(name for name in required if isinstance(properties.get(name), dict)
                        and properties[name].get("type") == "string")
    return _Reply(frozenset(properties), frozenset(required), tuple(enum), lists, strings)


def _command_outcomes(reference: dict, commands: Mapping[str, CommandDeclaration | None],
                      found: _Findings, step: str | None) -> tuple[str, ...] | None:
    command, subcommand = reference["command"], reference.get("subcommand")
    if command not in commands:
        found.add("unknown_command", f"{command!r} is not a command-table id.", step)
        return None
    declaration = commands[command]
    if declaration is None:
        found.add("undeclared_verdicts", f"{command!r} declares no verdicts yet.", step)
        return None
    if declaration.verdicts is not None and subcommand is not None:
        found.add("unknown_command", f"{command!r} has no subcommands.", step)
        return None
    outcomes = declaration.outcomes(subcommand)
    if outcomes is None:
        found.add("undeclared_verdicts",
                  f"{command!r} declares no verdicts for subcommand {subcommand!r}.", step)
    return outcomes


def _agent_references(item: dict, directory: Path, replies: dict[str, _Reply | tuple[str, str]],
                      found: _Findings, label: str) -> StepResolved:
    if item["role"] not in ROLES:
        found.add("unknown_role", f"{item['role']!r} is not one of {', '.join(ROLES)}.", label)
    prompt = None
    prompt_path = _inside(directory, item["prompt"])
    if prompt_path is None:
        found.add("missing_prompt", f"{item['prompt']!r} is not a file in the procedure directory.", label)
    else:
        try:
            prompt = prompt_path.read_text(encoding="utf-8")
        except (OSError, ValueError) as error:
            found.add("missing_prompt",
                      " ".join(f"{item['prompt']!r} cannot be read as UTF-8 text: {error}".split()), label)
    reply_path = _inside(directory, item["reply"])
    if reply_path is None:
        found.add("missing_reply", f"{item['reply']!r} is not a file in the procedure directory.", label)
        return StepResolved(prompt=prompt)
    key = f"{item['reply']}\0{item['outcome_from']}"
    if key not in replies:
        replies[key] = _reply_schema(reply_path, item["outcome_from"], item["reply"])
    reply = replies[key]
    if isinstance(reply, tuple):
        found.add(reply[0], reply[1], label)
        return StepResolved(prompt=prompt)
    if "nonblank" in item:
        _nonblank_reply(item["nonblank"], reply, item["reply"], label, found)
    if "refuse" in item:
        _refuse_reply(item["refuse"], reply, item, label, found)
    if "grounded" in item:
        _grounded_reply(item["grounded"], reply, item, label, found)
    return StepResolved(reply.outcomes, reply.properties, reply.required,
                        reply.lists, prompt=prompt)


def _grant_references(doc: dict, ids: set[str], found: _Findings) -> None:
    """Phase B, `grant`: its step is a `call` step of its stage, its stops are declared and none is pinned."""
    grant = doc["grant"]
    by_id = {item["id"]: item for item in doc["steps"]}
    if grant["step"] not in ids:
        found.add("unknown_target", f"grant step {grant['step']!r} is no step.")
    elif by_id[grant["step"]]["kind"] != "call":
        found.add("invalid_field", f"grant step {grant['step']!r} must be a call step.")
    elif by_id[grant["step"]]["stage"] != grant["stage"]:
        found.add("invalid_field", f"grant step {grant['step']!r} is not a step of the stage {grant['stage']!r}.")
    for stop_name in grant["stops"]:
        if stop_name not in doc["stops"]:
            found.add("unknown_target", f"grant names stop {stop_name!r}, which no stop declares.")
        elif doc["stops"][stop_name].get("pinned"):
            found.add("invalid_field", f"grant names stop {stop_name!r}, which is pinned.")


def check_references(name: str, doc: dict, directory: Path,
                     commands: Mapping[str, CommandDeclaration | None],
                     child_stops: Mapping[str, tuple[str, ...]]) -> tuple[list[Refusal], Resolved]:
    """Phase B: what a structurally valid procedure refers to must exist, F9-F11."""
    found = _Findings(name)
    ids = {item["id"] for item in doc["steps"]}
    stops = set(doc["stops"])
    keep_alive = None
    if "keep_alive" in doc:
        keep_alive = _command_outcomes(doc["keep_alive"], commands, found, None)
        if CLAIM_LOST not in stops:
            found.add("missing_claim_lost",
                      f"keep_alive {doc['keep_alive']['command']!r} needs a stop {CLAIM_LOST!r}.")
    if "grant" in doc:
        _grant_references(doc, ids, found)
    for stop_name, stop in doc["stops"].items():
        if stop["reenter"] not in ids:
            found.add("unknown_target", f"stop {stop_name!r} re-enters {stop['reenter']!r}, which is no step.")
        for target in stop.get("again", ()) if isinstance(stop.get("again"), list) else ():
            if not isinstance(target, str) or target not in ids:
                found.add("unknown_target", f"stop {stop_name!r} again names {target!r}, which is no step.")
        if "round" in stop and stop["round"].split(".")[0] not in ids:
            found.add("invalid_field", f"stop {stop_name!r} round {stop['round']!r} names no step.")
    resolved: dict[str, StepResolved] = {}
    replies: dict[str, _Reply | tuple[str, str]] = {}
    for item in doc["steps"]:
        label, kind = item["id"], item["kind"]
        for outcome, target in item.get("on", {}).items():
            if target not in ids and target not in stops and target != "done":
                found.add("unknown_target",
                          f"on {outcome!r} goes to {target!r}, which is no step, stop or done.", label)
        step = StepResolved()
        if kind == "command":
            step = StepResolved(_command_outcomes(item, commands, found, label))
            if "check" in item:
                _command_outcomes(item["check"], commands, found, label)
        elif kind == "agent":
            step = _agent_references(item, directory, replies, found, label)
        elif kind == "decide":
            if item["grader"] in GRADERS:
                step = StepResolved(GRADERS[item["grader"]].outcomes)
            else:
                found.add("unknown_grader", f"{item['grader']!r} is not a grader.", label)
        elif kind == "group":
            for member in item["members"]:
                if member["step"] not in ids:
                    found.add("unknown_target", f"group member {member['step']!r} is no step.", label)
        elif kind == "call":
            if not (directory / f"{item['procedure']}.json").is_file():
                found.add("missing_procedure", f"{item['procedure']!r} is not in the procedure directory.", label)
            else:
                step = StepResolved(child_stops=child_stops.get(item["procedure"]))
        resolved[label] = step
    return found.refusals, Resolved(resolved, keep_alive)


def _load_procedure(path: Path) -> tuple[object | None, list[Refusal]]:
    """Read one file and run phase A on it."""
    name = path.stem
    if not NAME_RE.fullmatch(name):
        return None, [Refusal(name, None, "invalid_field",
                              f"the procedure name must match {NAME_RE.pattern}.")]
    if _inside(path.parent, path.name) is None:
        return None, [Refusal(name, None, "unreadable_procedure",
                              "the file does not resolve inside the procedure directory.")]
    try:
        doc = _strict_load(path)
    except (OSError, ValueError) as error:
        return None, [Refusal(name, None, "unreadable_procedure",
                              " ".join(f"the file cannot be read as strict JSON: {error}".split()))]
    return doc, check_structure(name, doc)


def check_directory(directory: Path,
                    commands: Mapping[str, CommandDeclaration | None]) -> CheckResult:
    files = sorted((p for p in directory.glob("*.json")
                    if p.is_file() and not p.name.endswith(".reply.json")),
                   key=lambda p: p.stem)
    if not files:
        raise ValueError(f"{directory} holds no procedure file")
    loaded = {path.stem: _load_procedure(path) for path in files}
    child_stops = {name: tuple(stop for stop, one in doc["stops"].items() if "round" not in one)
                   for name, (doc, found) in loaded.items() if not found}
    refusals: list[Refusal] = []
    resolved: dict[str, Resolved] = {}
    referenced: dict[str, list[Refusal]] = {}
    for name, (doc, found) in loaded.items():
        if not found:
            referenced[name], resolved[name] = check_references(name, doc, directory, commands, child_stops)
    # A call's returns read its child's graph, so every file resolves before any file's graph checks run.
    walkable = {name: loaded[name][0] for name, found in referenced.items()
                if not any(r.defect == "unknown_target" for r in found)}
    for name, (doc, found) in loaded.items():
        if found:
            refusals.extend(found)
            continue
        refusals.extend(referenced[name])
        if name in walkable:
            refusals.extend(check_graph(name, doc, resolved[name]))
            refusals.extend(check_returns(name, doc, walkable, resolved))
    return CheckResult(tuple(p.stem for p in files), tuple(refusals), resolved)


def _done_graph(child: dict) -> dict[str, tuple[str, ...]]:
    """`result_flow_graph` of the child with every `done` target replaced by the step `(done)`, a sink."""
    ended = copy.deepcopy(child)
    for item in ended["steps"]:
        if "on" in item:
            item["on"] = {outcome: "(done)" if target == "done" else target
                          for outcome, target in item["on"].items()}
    ended["steps"].append({"id": "(done)", "kind": "decide", "on": {}})
    return result_flow_graph(ended)


def _refusal_reaches_done(graph: Mapping[str, tuple[str, ...]], producer: str, target: str | None) -> bool:
    """Whether a route from the `refused` target of `producer` reaches `(done)` without entering `producer` again.

    A later entry of `producer` replaces what its refusal stored, so only a route that skips it keeps the refusal's
    result as the one a returned member is read from. `graph` is `_done_graph`'s, whose nodes for the producer are
    its own and its `(result)`."""
    if target is None:
        return False
    target = "(done)" if target == "done" else target
    barred = {producer, f"{producer}(result)"}
    seen: set[str] = set()
    pending = [target]
    while pending:
        node = pending.pop()
        if node == "(done)":
            return True
        if node not in seen and node not in barred:
            seen.add(node)
            pending.extend(graph.get(node, ()))
    return False


def check_returns(name: str, doc: dict, walkable: Mapping[str, dict],
                  resolved: Mapping[str, Resolved]) -> list[Refusal]:
    """Phase C, returns: each path of a call's `returns` is a result its child stores on every route to `done`."""
    found = _Findings(name)
    for item in doc["steps"]:
        child = walkable.get(item["procedure"]) if item["kind"] == "call" and "returns" in item else None
        if child is None:
            continue
        by_id = {step["id"]: step for step in child["steps"]}
        members = _members_of(child)
        graph = _done_graph(child)
        dom = dominators(graph, START)
        for path in item["returns"]:
            producer, member = path.split(".", 1)
            if producer not in by_id:
                found.add("unproduced_input", f"{path!r}: the child {item['procedure']!r} has no step {producer!r}.",
                          item["id"])
                continue
            if by_id[producer]["kind"] not in ("agent", "command") or producer in members:
                found.add("unknown_member",
                          f"{path!r}: the result of {producer!r} is not stored, only an agent or command step outside "
                          "a group stores one.", item["id"])
                continue
            node = f"{producer}(result)" if f"{producer}(result)" in graph else producer
            if "(done)" in dom and node not in dom["(done)"]:
                found.add("unproduced_input",
                          f"{path!r} is not stored on every route to the done of {item['procedure']!r}.", item["id"])
            elif (by_id[producer]["kind"] == "command" and member not in REFUSAL_MEMBERS
                  and _refusal_reaches_done(graph, producer, by_id[producer]["on"].get(REFUSED))):
                found.add("unproduced_input",
                          f"{path!r}: a refusal of {producer!r} stores only {', '.join(REFUSAL_MEMBERS)} and a route "
                          f"from it reaches the done of {item['procedure']!r}.", item["id"])
            known = resolved[item["procedure"]].steps[producer]
            if (by_id[producer]["kind"] == "agent" and known.reply_properties is not None
                    and known.reply_required is not None
                    and (member not in known.reply_properties or member not in known.reply_required)):
                found.add("unknown_member",
                          f"{path!r} is not a member the reply of {producer!r} always carries.", item["id"])
    return found.refusals


def outcomes_of(step: dict, resolved: Resolved) -> tuple[str, ...] | None:
    """The outcomes a step can produce but `exhausted`; `None` when unresolved. An agent step also produces `no-reply`."""
    kind = step["kind"]
    if kind == "group":
        return ("pass", "blocked")
    known = resolved.steps[step["id"]]
    if kind == "call":
        return None if known.child_stops is None else ("done",) + tuple(known.child_stops)
    if kind == "agent" and known.outcomes is not None:
        return known.outcomes + (NO_REPLY,)
    if kind == "command" and known.outcomes is not None:
        return known.outcomes + (REFUSED,)
    return known.outcomes


def _members_of(procedure: dict) -> set[str]:
    return {member["step"] for item in procedure["steps"] if item["kind"] == "group"
            for member in item["members"]}


def step_graph(procedure: dict) -> dict[str, tuple[str, ...]]:
    """Non-member step -> the step targets of its `on` entries but `exhausted`."""
    members = _members_of(procedure)
    ids = {item["id"] for item in procedure["steps"]} - members
    return {item["id"]: tuple(target for outcome, target in item["on"].items()
                              if outcome != EXHAUSTED and target in ids)
            for item in procedure["steps"] if item["id"] not in members}


def _reach(graph: Mapping[str, tuple[str, ...]], start: str) -> set[str]:
    """The nodes reachable from `start` by one or more edges."""
    seen: set[str] = set()
    pending = list(graph.get(start, ()))
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(graph.get(node, ()))
    return seen


def on_cycle(graph: Mapping[str, tuple[str, ...]]) -> frozenset[str]:
    """The steps in a strongly connected set of two or more, or with a self-edge."""
    return frozenset(node for node in graph if node in _reach(graph, node))


def stop_closed_graph(procedure: dict) -> dict[str, tuple[str, ...]]:
    """`step_graph` plus, for each step with an `on` entry to a stop, an edge to the stop's
    re-entry step when that step does not dominate it. Such a step may never have been
    reached, so continuing enters it fresh and keeps every visit already spent; that step
    then leads to it (an over-approximation: the re-entry step itself may never run past
    its bound)."""
    graph = step_graph(procedure)
    members = _members_of(procedure)
    group_of = {member["step"]: item["id"] for item in procedure["steps"]
                if item["kind"] == "group" for member in item["members"]}
    stops = procedure["stops"]
    routes = {item["id"]: tuple(t for t in item["on"].values() if t != "done")
              for item in procedure["steps"] if item["id"] not in members}
    routes.update({name: (stop["reenter"],) for name, stop in stops.items()})
    dom = dominators(routes, procedure["steps"][0]["id"])
    closed = {node: set(targets) for node, targets in graph.items()}
    for item in procedure["steps"]:
        for outcome, stop in item.get("on", {}).items():
            if item["id"] not in dom or outcome == EXHAUSTED or stop not in stops:
                continue
            reenter = stops[stop]["reenter"]
            fresh = group_of.get(reenter, reenter)
            if fresh in graph and reenter not in dom[item["id"]]:
                closed[item["id"]].add(fresh)
    return {node: tuple(targets) for node, targets in closed.items()}


def exhaustible(procedure: dict) -> frozenset[str]:
    """The steps that can be entered past their bound: on a cycle of `stop_closed_graph`."""
    return on_cycle(stop_closed_graph(procedure))


def _changing_steps(procedure: dict) -> set[str]:
    """The ids of the `mutates` steps and of the groups with a `mutates` member."""
    changing = {item["id"] for item in procedure["steps"] if item.get("mutates")}
    changing |= {item["id"] for item in procedure["steps"]
                 if changing.intersection(m["step"] for m in item.get("members", ()))}
    return changing


def flow_graph(procedure: dict) -> dict[str, tuple[str, ...]]:
    """Steps and stops -> where control can go (`START` to the first step), `done` and dead `exhausted` left out.

    A stop a `grant` names also goes to the grant's step, since a granted continue enters it from that stop, so the
    step's dominators are what every route to those stops produced and no route reaches it from `START` alone.
    A node entering a `mutates` step of a procedure with a `keep_alive` and a `claim-lost` stop also goes to that stop.
    """
    members = _members_of(procedure)
    cyclic = exhaustible(procedure)
    renews = "keep_alive" in procedure and CLAIM_LOST in procedure["stops"]
    changing = _changing_steps(procedure)
    graph: dict[str, tuple[str, ...]] = {START: (procedure["steps"][0]["id"],)}
    for item in procedure["steps"]:
        if item["id"] in members:
            continue
        graph[item["id"]] = tuple(
            target for outcome, target in item["on"].items()
            if target != "done" and (outcome != EXHAUSTED or item["id"] in cyclic))
    granted = procedure.get("grant", {})
    for name, stop in procedure["stops"].items():
        graph[name] = tuple(dict.fromkeys((stop["reenter"], *((granted["step"],) if name in granted.get("stops", ()) else ()))))
    for node, targets in graph.items():
        if renews and changing.intersection(targets):
            graph[node] = targets + (CLAIM_LOST,)
    return graph


def result_flow_graph(procedure: dict) -> dict[str, tuple[str, ...]]:
    """`flow_graph` with a `(result)` node after each step whose `on` maps `out-of-bounds` or, for an agent step, `no-reply`.

    The step's node keeps its `out-of-bounds` and `no-reply` edges (unless their target is `done`) and goes to
    `<id>(result)`, which stands for the step having ended by a normal outcome and carries the step's other outcome
    edges. A route through the step's own node alone is one on which the step ended by a bound or with no reply and
    stored no member of this visit (a bound stores `{"bound": ...}`, no reply stores `{}`).

    The `exhausted` edge of a step on a cycle is taken on an entry after a visit ended, and a visit's result is
    kept until the next one replaces it, so it hangs on `<id>(result)`: the previous visit ended by a normal outcome.
    It hangs on the step's own node too only when its `out-of-bounds` or `no-reply` target leads back to the step
    through steps, the one way the previous visit can have ended with no member stored.

    A call step with `returns` goes to `<id>(returned)` for its `done` target, so only the `done` outcome carries the
    returned members; the node keeps the call's other outcome edges. Its `exhausted` edge hangs on `<id>(returned)`
    (the previous visit ended `done` and the engine kept its result), and on the node itself only when another
    outcome's target leads back to the call, the one way the previous visit can have ended with no member returned.
    """
    members = _members_of(procedure)
    cyclic = exhaustible(procedure)
    renews = "keep_alive" in procedure and CLAIM_LOST in procedure["stops"]
    changing = _changing_steps(procedure)
    graph = flow_graph(procedure)
    steps_only = step_graph(procedure)

    def renewing(targets: tuple[str, ...]) -> tuple[str, ...]:
        return targets + (CLAIM_LOST,) if renews and changing.intersection(targets) else targets

    for item in procedure["steps"]:
        if item["id"] in members or item["kind"] not in ("agent", "command"):
            continue
        bare = {OUT_OF_BOUNDS} | ({NO_REPLY} if item["kind"] == "agent" else set())
        if not bare.intersection(item["on"]):
            continue
        name = item["id"]
        result_node = f"{name}(result)"
        bare_targets = tuple(dict.fromkeys(
            target for outcome, target in item["on"].items() if outcome in bare and target != "done"))
        bare_returns = any(target == name or name in _reach(steps_only, target) for target in bare_targets)
        exhausted = tuple(target for outcome, target in item["on"].items()
                          if outcome == EXHAUSTED and target != "done" and name in cyclic)
        graph[name] = renewing(bare_targets + (exhausted if bare_returns else ()) + (result_node,))
        graph[result_node] = renewing(tuple(
            target for outcome, target in item["on"].items()
            if outcome not in bare | {EXHAUSTED} and target != "done") + exhausted)
    for item in procedure["steps"]:
        if item["id"] in members or item["kind"] != "call" or "returns" not in item:
            continue
        name = item["id"]
        returned = f"{name}(returned)"
        others = tuple(target for outcome, target in item["on"].items()
                       if outcome not in ("done", EXHAUSTED) and target != "done")
        exhausted = tuple(target for outcome, target in item["on"].items()
                          if outcome == EXHAUSTED and target != "done" and name in cyclic)
        other_returns = any(target == name or name in _reach(steps_only, target) for target in others)
        done = item["on"].get("done", "done")
        graph[name] = renewing(others + (exhausted if other_returns else ())) + (returned,)
        graph[returned] = renewing(((done,) if done != "done" else ()) + exhausted)
    return graph


def dominators(graph: Mapping[str, tuple[str, ...]], entry: str) -> dict[str, frozenset[str]]:
    """Node -> the nodes on every route from `entry` to it, itself included."""
    nodes = {entry} | _reach(graph, entry)
    predecessors: dict[str, list[str]] = {node: [] for node in nodes}
    for node in nodes:
        for target in graph.get(node, ()):
            predecessors[target].append(node)
    dom = {node: frozenset(nodes) for node in nodes}
    dom[entry] = frozenset({entry})
    changed = True
    while changed:
        changed = False
        for node in nodes - {entry}:
            common = frozenset.intersection(*(dom[p] for p in predecessors[node]))
            updated = common | {node}
            if updated != dom[node]:
                dom[node] = updated
                changed = True
    return dom


def _check_data_flow(procedure: dict, resolved: Resolved, found: _Findings) -> None:
    graph = result_flow_graph(procedure)
    by_id = {item["id"]: item for item in procedure["steps"]}
    group_of = {member["step"]: item["id"] for item in procedure["steps"]
                if item["kind"] == "group" for member in item["members"]}
    dom = dominators(graph, START)
    inputs = set(procedure["inputs"])
    returned = {item["id"]: tuple(PATH_RE.fullmatch(path).group(2) for path in item["returns"])
                for item in procedure["steps"] if item["kind"] == "call" and "returns" in item}

    def check_path(path: str, step: dict | None) -> bool:
        """Report a path that does not resolve; true when it resolved."""
        refused = len(found.refusals)
        label = None if step is None else step["id"]
        producer, member = path.split(".", 1)
        if producer == "run":
            if member not in inputs:
                found.add("unproduced_input", f"{path!r} is not an input of the procedure.", label)
            return len(found.refusals) == refused
        if step is not None:
            owner = group_of.get(label, label)
            if owner in dom:
                before = dom[owner] - {owner}
                node = group_of.get(producer, producer)
                if f"{node}(result)" in graph:
                    node = f"{node}(result)"
                elif f"{producer}(returned)" in graph and member in returned.get(producer, ()):
                    node = f"{producer}(returned)"
                if producer not in by_id or node not in before:
                    found.add("unproduced_input",
                              f"{path!r} is not produced on every route to the step.", label)
        known = resolved.steps.get(producer)
        if (producer in by_id and by_id[producer]["kind"] == "agent"
                and known is not None and known.reply_properties is not None
                and known.reply_required is not None
                and (member not in known.reply_properties or member not in known.reply_required)):
            found.add("unknown_member",
                      f"{path!r} is not a member the reply of {producer!r} always carries.", label)
        elif (producer in by_id and by_id[producer]["kind"] == "call" and member != "items"
              and member not in returned.get(producer, ())):
            found.add("unknown_member",
                      f"{path!r} is not a member the result of {producer!r} carries; "
                      "a call publishes 'items' and the members its returns names.", label)
        elif producer in by_id and by_id[producer]["kind"] == "decide" and member != "verdict":
            found.add("unknown_member",
                      f"{path!r} is not a member the result of {producer!r} carries; a decide step publishes only 'verdict'.",
                      label)
        return len(found.refusals) == refused

    def is_list(path: str) -> bool:
        """Whether a resolved path reads a list; a producer with no schema is taken as one."""
        producer, member = path.split(".", 1)
        if producer == "run":
            return False
        kind = by_id[producer]["kind"] if producer in by_id else None
        if kind == "decide":
            return False
        own = (by_id[producer].get("command"), by_id[producer].get("subcommand"))
        if kind == "command" and own in SUBCOMMAND_LISTS:
            return member in SUBCOMMAND_LISTS[own]
        if kind == "command" and by_id[producer]["command"] in PLATFORM_LISTS:
            return member in PLATFORM_LISTS[by_id[producer]["command"]]
        known = resolved.steps.get(producer)
        if kind == "agent" and known is not None and known.reply_lists is not None:
            return member in known.reply_lists
        return True

    for path in procedure.get("keep_alive", {}).get("in", ()):
        check_path(path, None)
    for item in procedure["steps"]:
        reads = item.get("in", [])
        resolved_reads = {path: check_path(path, item) for path in reads}
        each = item.get("each") if item["kind"] == "call" else None
        if resolved_reads.get(each) and not is_list(each):
            found.add("each_not_a_list", f"{each!r} is not a list the producer publishes.", item["id"])
        prompt = resolved.steps[item["id"]].prompt
        if item["kind"] == "agent" and prompt is not None:
            for name in dict.fromkeys(PLACEHOLDER_RE.findall(prompt)):
                if name not in reads:
                    found.add("unknown_placeholder",
                              f"the prompt names {{{{{name}}}}}, which is not an in path.", item["id"])


def _check_reachability(procedure: dict, found: _Findings) -> None:
    members = _members_of(procedure)
    graph = flow_graph(procedure)
    cyclic = exhaustible(procedure)
    reached = {START} | _reach(graph, START)
    group_of = {member["step"]: item["id"] for item in procedure["steps"]
                if item["kind"] == "group" for member in item["members"]}
    reaches_done = any(
        item["id"] in reached and item["id"] not in members
        and any(target == "done" and (outcome != EXHAUSTED or item["id"] in cyclic)
                for outcome, target in item["on"].items())
        for item in procedure["steps"])
    if not reaches_done:
        found.add("unreachable_done", "no reachable step has an on entry to done.")
    for item in procedure["steps"]:
        owner = group_of.get(item["id"], item["id"])
        if owner not in reached:
            found.add("unreachable_step",
                      f"no path from the first step reaches {item['id']!r}.", item["id"])


def _check_outcomes(procedure: dict, resolved: Resolved, found: _Findings) -> None:
    cyclic = exhaustible(procedure)
    by_id = {item["id"]: item for item in procedure["steps"]}
    members = _members_of(procedure)
    for item in procedure["steps"]:
        label = item["id"]
        produced = outcomes_of(item, resolved)
        if produced is None:
            continue
        if item["kind"] == "group":
            for member in item["members"]:
                member_outcomes = outcomes_of(by_id[member["step"]], resolved)
                if member_outcomes is None:
                    continue
                if REFUSED in member["pass"]:
                    found.add("unknown_outcome",
                              f"member {member['step']!r} passes on 'refused', which never passes a group.",
                              label)
                stray = [o for o in member["pass"]
                         if o == NO_REPLY or (o not in member_outcomes and o != REFUSED)]
                if stray:
                    found.add("unknown_outcome",
                              f"member {member['step']!r} cannot produce {', '.join(map(repr, stray))}.",
                              label)
        if label in members:
            continue
        producible = (set(produced) | ({EXHAUSTED} if label in cyclic else set())
                      | ({OUT_OF_BOUNDS} if item["kind"] == "agent" else set()))
        unmapped = [o for o in sorted(producible, key=(*produced, OUT_OF_BOUNDS, EXHAUSTED).index)
                    if o not in item["on"]]
        if unmapped:
            found.add("unmapped_outcome",
                      f"on does not map {', '.join(map(repr, unmapped))}.", label)
        unknown = [o for o in item["on"] if o not in producible and o != EXHAUSTED
                   and not (o == OUT_OF_BOUNDS and item["kind"] in ("agent", "command"))]
        if unknown:
            found.add("unknown_outcome",
                      f"on maps {', '.join(map(repr, unknown))}, which the step cannot produce.", label)


def _loop_heads(graph: Mapping[str, tuple[str, ...]], order: list[str]) -> list[str]:
    """The first step, in `order`, of each loop of `graph`."""
    looping = on_cycle(graph)
    heads = []
    for node in order:
        loop = {other for other in looping if other == node
                or (other in _reach(graph, node) and node in _reach(graph, other))}
        if node in looping and node == next(other for other in order if other in loop):
            heads.append(node)
    return heads


def _check_cycles(procedure: dict, found: _Findings) -> None:
    graph = stop_closed_graph(procedure)
    bounded = {item["id"] for item in procedure["steps"] if "max_visits" in item}
    unbounded = {node: tuple(t for t in targets if t not in bounded)
                 for node, targets in step_graph(procedure).items() if node not in bounded}
    refused: dict[str, str] = {}
    order = [item["id"] for item in procedure["steps"]]
    by_id = {item["id"]: item for item in procedure["steps"]}
    for node in _loop_heads(unbounded, order):
        refused[node] = "it is on a cycle in which no step declares max_visits."
    for item in procedure["steps"]:
        label = item["id"]
        target = item["on"].get(EXHAUSTED) if "on" in item else None
        if (label in on_cycle(graph) and label not in refused and target in graph
                and (target == label or label in _reach(graph, target))):
            refused[label] = f"its exhausted target {target!r} re-enters the loop it ends."
    live = on_cycle(graph)
    spent = {node: targets + ((by_id[node]["on"][EXHAUSTED],)
                              if node in live and by_id[node]["on"].get(EXHAUSTED) in graph else ())
             for node, targets in graph.items()}
    for node in order:
        target = by_id[node]["on"].get(EXHAUSTED) if node in live else None
        if target not in graph or node not in _reach(spent, target) | {target}:
            continue
        loop = {other for other in spent if other == node
                or (other in _reach(spent, node) and node in _reach(spent, other))}
        if not loop & refused.keys():
            refused[node] = "its exhausted outcomes hand control around a loop that never ends."
    for item in procedure["steps"]:
        if item["id"] in refused:
            found.add("unbounded_cycle", refused[item["id"]], item["id"])


def check_graph(name: str, doc: dict, resolved: Resolved) -> list[Refusal]:
    """Phase C, graph part: reachability, outcomes and cycles, F7 and F11."""
    found = _Findings(name)
    _check_reachability(doc, found)
    _check_outcomes(doc, resolved, found)
    _check_cycles(doc, found)
    _check_data_flow(doc, resolved, found)
    position = {item["id"]: index for index, item in enumerate(doc["steps"])}
    return sorted(found.refusals,
                  key=lambda r: (-1 if r.step is None else position[r.step]))


def declarations(project_commands: Sequence[str]) -> dict[str, CommandDeclaration | None]:
    """The platform's declarations, with each project command declared with the default verdicts in their place."""
    declared = dict(load_commands())
    for command in project_commands:
        declared[command] = PROJECT_DECLARATION
    return declared


def verdict(directory: Path, project_commands: Sequence[str],
            *, caps: bool = True) -> tuple[CheckResult, tuple[size_caps.Breach, ...]]:
    """The verdict the command prints, the one every judge of a procedure set in this process calls.

    A set is refused when the check has a refusal; with `caps`, its breaches of a size cap are returned beside the
    result and never refuse it.
    """
    result = check_directory(directory, declarations(project_commands))
    breaches = size_caps.breaches(ENGINE_DIR, directory, engine_graders.GRADERS) if caps else ()
    return result, breaches


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise _Usage(message)


class _Usage(Exception):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="procedure-check", description=__doc__)
    parser.add_argument("--procedures", type=Path, required=True)
    parser.add_argument("--project-command", action="append", dest="project_command")
    parser.add_argument("--without-caps", action="store_true", dest="without_caps")
    return parser


def _usage(reason: str) -> int:
    sys.stderr.write(f"procedure-check: {' '.join(reason.split())}\n")
    return 2


def _line(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except _Usage as error:
        return _usage(str(error))
    if not args.procedures.is_dir():
        return _usage(f"--procedures is not a directory: {args.procedures}")
    try:
        result, breaches = verdict(args.procedures, args.project_command or (), caps=not args.without_caps)
    except (DeclarationError, ValueError, OSError) as error:
        return _usage(str(error))
    listed = [b.as_json() for b in breaches]
    if result.refusals:
        sys.stdout.write(_line({"breaches": listed,
                                "refusals": [r.as_json() for r in result.refusals],
                                "verdict": "refused"}))
        return 1
    sys.stdout.write(_line({"breaches": listed, "procedures": list(result.procedures), "verdict": "ok"}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
