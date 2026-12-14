"""The pass ledger of `verified-tree run`: the commands that passed at a tree, read back and matched.

`verified_tree` writes the ledger and decides what a run skips; this module holds the parts that stand
alone: the identity of a run's changed paths, the strict reading of a stored pass, the lookup of a pass
for the same input and the lock a writer holds. The ledger's format is `verified_tree`'s module docstring.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal

PASSES_SCHEMA = "verified-tree-passes/v1"
PASSES_NAME = "verified-tree-passes.json"
PASSES_LOCK_NAME = "verified-tree-passes.lock"
MAX_PASSES = 64
TREE_PATTERN = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
UNKNOWN_CHANGED = hashlib.sha256(b"null").hexdigest()  # the `changed` of a run whose changed paths are unknown


def changed_digest(changed: Sequence[str] | None, base: str | None = None) -> str:
    """SHA-256 of the canonical JSON of the merge base's tree and the paths the tree changes against it.

    `UNKNOWN_CHANGED` (the digest of JSON null) when either is unknown. A command that selects its work from that diff gives a different answer when
    the diff differs, and when the base moves a modified path can become an added one with the same names."""
    if changed is None or base is None:  # no merge base, so the changed paths are unknown, whatever else is read
        return UNKNOWN_CHANGED
    document = {"base": base, "paths": list(changed)}
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def is_pass(entry: object) -> bool:
    """True for a stored pass that has the documented members and types.

    `flaky_members` is optional: when present it is a non-empty list of strings (the pass kept after a retry)."""
    if (not isinstance(entry, dict)
            or set(entry) - {"flaky_members"} != {"changed", "command", "contract", "head", "id", "tree"}):
        return False
    members = entry.get("flaky_members")
    if "flaky_members" in entry and (not isinstance(members, list) or not members
                                     or not all(isinstance(name, str) for name in members)):
        return False
    command = entry["command"]
    return (isinstance(command, dict) and set(command) == {"argv", "cwd"}
            and isinstance(entry["changed"], str)
            and isinstance(command["argv"], list) and all(isinstance(a, str) for a in command["argv"])
            and isinstance(command["cwd"], str) and isinstance(entry["contract"], str)
            and isinstance(entry["id"], str) and isinstance(entry["head"], str)
            and re.fullmatch(TREE_PATTERN, entry["head"]) is not None
            and isinstance(entry["tree"], str) and re.fullmatch(TREE_PATTERN, entry["tree"]) is not None)


def read_passes(path: Path) -> list[dict]:
    """The stored passes; empty when the file is absent or unreadable, a malformed entry dropped."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"),
                              object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (OSError, ValueError, RecursionError):  # a ledger nested too deeply to parse is unreadable
        return []
    if (not isinstance(document, dict) or set(document) != {"passes", "schema"}
            or document["schema"] != PASSES_SCHEMA or not isinstance(document["passes"], list)):
        return []
    return [entry for entry in document["passes"] if is_pass(entry)]


def same_tree_pass(passes: Sequence[Mapping], verification_id: str, tree: str,
                   command: Mapping, contract: str, changed: str) -> Mapping | None:
    """The newest stored pass of this id, tree, command, contract and changed-path digest, else None.

    None whenever `changed` is `UNKNOWN_CHANGED`: a run whose changed paths are unknown never matches one."""
    if changed == UNKNOWN_CHANGED:
        return None
    for entry in reversed(passes):
        if (entry["id"] == verification_id and entry["tree"] == tree
                and entry["command"] == command and entry["contract"] == contract
                and entry["changed"] == changed):
            return entry
    return None


@contextmanager
def passes_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock beside the ledger `path` while the body reads, merges and replaces it."""
    descriptor = os.open(path.with_name(PASSES_LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)  # closing the descriptor releases the lock


def relative(root: Path, cwd: str) -> str:
    """`cwd` relative to `root` when it lies under it, else as given."""
    try:
        return Path(cwd).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(cwd)


def command_key(root: Path, command: Mapping) -> dict:
    """The command's argv and its cwd relative to the root: what makes one run the same as another."""
    return {"argv": list(command["argv"]), "cwd": relative(root, command["cwd"])}


def contract_digest(root: Path, snapshot: Mapping) -> str:
    """SHA-256 of the snapshot's commands, cwds relative to the root, workflow, and the current value (null
    when unset) of every environment variable a command declares: a command receives them as they are now."""
    bindings = snapshot["bindings"]
    commands = {name: {**command, "cwd": relative(root, command["cwd"])}
                for name, command in bindings["commands"].items()}
    declared = sorted({name for command in commands.values() for name in command.get("env", [])})
    document = {"commands": commands, "environment": {name: os.environ.get(name) for name in declared},
                "workflow": bindings["workflow"]}
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
