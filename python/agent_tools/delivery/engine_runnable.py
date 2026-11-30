"""What the engine cannot run in a procedure set: `refuse_unrunnable` raises `Refused` for it (#1512).

It reads the procedure and every child procedure a `call` step names, so it holds the engine's step kinds
(`RUNNABLE_KINDS`) and the rules the shell's own header lists: no step of another kind, a `mutates: true` step only as a
`command` or `agent` step, no agent step whose role file does not read, no input the engine does not supply, no `call`
member of a group and no procedure that calls itself. This module does not import the shell."""

from __future__ import annotations

import os
from pathlib import Path

from agent_tools.delivery import engine_rounds, engine_session
from agent_tools.delivery.engine_runs import Refused, load as _load

RUNNABLE_KINDS = ("command", "agent", "decide", "group", "call")


def refuse_unrunnable(procedure: dict, directory: Path, supplied: tuple[str, ...] | frozenset[str],
                      name: str, calling: tuple[str, ...] = (),
                      validated: set[tuple[str, frozenset[str]]] | None = None) -> None:
    """Refuse what the engine cannot run in `procedure` and in every child it calls.

    A child already validated with the same supplied inputs is not validated again, so a procedure
    reached by many call paths is read once; the cycle check runs before that skip."""
    validated = set() if validated is None else validated
    for item in procedure["steps"]:
        if item["kind"] not in RUNNABLE_KINDS:
            raise Refused(f"step {item['id']} is a {item['kind']} step, "
                          "which the engine does not run yet")
    for item in procedure["steps"]:
        if item.get("mutates") is True and item["kind"] not in ("command", "agent"):
            raise Refused(f"step {item['id']} is a {item['kind']} step marked mutates, and the "
                          "engine renews the claim only before a command or agent step")
    for item in procedure["steps"]:
        if item["kind"] == "agent":
            try:
                engine_session.read_role(engine_session.roles_dir(os.environ), item["role"])
            except engine_session.RoleError as error:
                raise Refused(str(error)) from error
    for input_name in procedure["inputs"]:
        if input_name not in supplied:
            raise Refused(f"input {input_name} is not supplied by the engine")
    kinds = {item["id"]: item["kind"] for item in procedure["steps"]}
    for item in procedure["steps"]:
        if item["kind"] == "group":
            for member in item["members"]:
                if kinds.get(member["step"]) == "call":
                    raise Refused(f"group {item['id']} has the call step {member['step']} as a "
                                  "member, which the engine does not run")
    for item in procedure["steps"]:
        if item["kind"] != "call":
            continue
        child = item["procedure"]
        if child in (*calling, name):
            raise Refused(f"procedure {child} calls itself through step {item['id']}, "
                          "which the engine does not run")
        given = (frozenset((*procedure["inputs"], *engine_rounds.LEDGER_INPUTS))
                 | ({"item"} if "each" in item else frozenset()))
        if (child, given) in validated:
            continue
        try:
            document = _load(directory / f"{child}.json")
        except (ValueError, OSError) as error:
            raise Refused(str(error)) from error
        refuse_unrunnable(document, directory, given, child, (*calling, name), validated)
        validated.add((child, given))
