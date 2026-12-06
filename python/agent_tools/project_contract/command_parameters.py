"""The typed parameters a contract command may declare, and the rule that judges an argument.

A `bindings.commands` entry may carry `parameters`: a non-empty list of positional,
required parameters, each `{name, kind, ...}` with a unique `name`. There are three
kinds. `choice` takes `values`, distinct argument words. `integer` takes `min` and
`max`, integers (not booleans) with `0 <= min <= max`; a value is the decimal text `0`
or `[1-9][0-9]*` inside the bounds. `pattern` takes `pattern`, matched against the
whole argument.

Every argument, whatever its kind, must also be a plain word (`ARGUMENT`): this keeps
whitespace, shell metacharacters, `=` (a `just` variable override), a leading `-` (an
option) and the empty string out even under a pattern that would admit them, so an
argument can only ever be one inert argv member.

A pattern is written in a deliberately small grammar: 1 to 16 atoms, each a literal
character of `[A-Za-z0-9_-]` or a class `[...]`, optionally followed by `?`, `{n}` or
`{n,m}` with `0 <= n <= m <= 128`. A class holds single characters of `[A-Za-z0-9_.:]`,
ranges inside one of lower case, upper case or digits, and `-` only as its last
character. Nothing else (no `*`, `+`, groups, alternation, anchors, escapes or
wildcard) is admitted. The grammar is matched by `pattern_matches`, a walk over the
set of reachable positions, and never by `re`: a backtracking engine could be made to
stall on a near miss of an admitted pattern, while this walk does at most
16 x 129 x 129 steps whatever the pattern, so a match is bounded by its declaration.

The module imports only the standard library, so its two readers (the contract
resolver, which judges a declaration, and the verify block lint, which judges the
arguments a block passes) both import it without a cycle.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

ARGUMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}")
KINDS = ("choice", "pattern", "integer")
KIND_MEMBERS = {
    "choice": ("values",),
    "pattern": ("pattern",),
    "integer": ("min", "max"),
}
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")

MAX_ATOMS = 16
MAX_REPEAT = 128
MAX_BOUND_DIGITS = len(str(MAX_REPEAT))  # a longer bound is refused before it is converted
COMMAND_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")  # the id a verify block's `command` member may name
LITERALS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
CLASS_SINGLES = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:")
RANGE_ALPHABETS = (
    "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "0123456789")

Atom = tuple[frozenset[str], int, int]


def is_argument(value: object) -> bool:
    return isinstance(value, str) and ARGUMENT.fullmatch(value) is not None


def _read_class(pattern: str, start: int) -> tuple[frozenset[str], int] | None:
    """The characters of the class opened at `start` and the index after its `]`."""
    end = pattern.find("]", start + 1)
    if end == -1:
        return None
    body = pattern[start + 1:end]
    if not body:
        return None
    characters: set[str] = set()
    index = 0
    while index < len(body):
        char = body[index]
        if char == "-":
            # A dash is a literal only as the class's last character.
            if index != len(body) - 1:
                return None
            characters.add("-")
            index += 1
        elif index + 2 < len(body) and body[index + 1] == "-":
            high = body[index + 2]
            for alphabet in RANGE_ALPHABETS:
                if char in alphabet and high in alphabet:
                    low_at, high_at = alphabet.index(char), alphabet.index(high)
                    if low_at > high_at:
                        return None
                    characters.update(alphabet[low_at:high_at + 1])
                    break
            else:
                return None
            index += 3
        elif char in CLASS_SINGLES:
            characters.add(char)
            index += 1
        else:
            return None
    return frozenset(characters), end + 1


def _read_bound(text: str) -> int | None:
    if not text.isascii() or not text.isdigit():
        return None
    if len(text) > 1 and text[0] == "0" or len(text) > MAX_BOUND_DIGITS:
        return None
    value = int(text)
    return value if value <= MAX_REPEAT else None


def _read_quantifier(pattern: str, start: int) -> tuple[int, int, int] | None:
    """`(least, most, next index)` of the quantifier at `start`, or None when malformed."""
    if start >= len(pattern) or pattern[start] not in "?{":
        return 1, 1, start
    if pattern[start] == "?":
        return 0, 1, start + 1
    end = pattern.find("}", start)
    if end == -1:
        return None
    first, comma, second = pattern[start + 1:end].partition(",")
    least = _read_bound(first)
    most = _read_bound(second) if comma else least
    if least is None or most is None or least > most:
        return None
    return least, most, end + 1


def compile_pattern(pattern: object) -> tuple[Atom, ...] | None:
    """The atoms `(characters, least, most)` of `pattern`, or None outside the grammar."""
    if not isinstance(pattern, str) or not pattern:
        return None
    atoms: list[Atom] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "[":
            read = _read_class(pattern, index)
            if read is None:
                return None
            characters, index = read
        elif char in LITERALS:
            characters = frozenset(char)
            index += 1
        else:
            return None
        quantifier = _read_quantifier(pattern, index)
        if quantifier is None:
            return None
        least, most, index = quantifier
        atoms.append((characters, least, most))
        if len(atoms) > MAX_ATOMS:
            return None
    return tuple(atoms)


def pattern_matches(atoms: tuple[Atom, ...], value: str) -> bool:
    """Whether the atoms consume exactly all of `value`, by walking reachable positions."""
    positions = {0}
    for characters, least, most in atoms:
        reached: set[int] = set()
        for start in positions:
            count = 0
            while True:
                if count >= least:
                    reached.add(start + count)
                if count == most or start + count >= len(value):
                    break
                if value[start + count] not in characters:
                    break
                count += 1
        if not reached:
            return False
        positions = reached
    return len(value) in positions


def refusal(parameter: Mapping, value: str) -> str | None:
    """None when `value` is accepted, else why it is not; `parameter` is a valid declaration."""
    if not is_argument(value):
        return "is not a plain word (letters, digits and _ . : - only)"
    kind = parameter["kind"]
    if kind == "choice":
        if value in parameter["values"]:
            return None
        return "is not one of " + ", ".join(parameter["values"])
    if kind == "integer":
        low, high = parameter["min"], parameter["max"]
        decimal = (value.isascii() and value.isdigit()
                   and (value == "0" or value[0] != "0"))
        if decimal and low <= int(value) <= high:
            return None
        return f"is not a whole number from {low} to {high} written without leading zeros"
    if pattern_matches(compile_pattern(parameter["pattern"]), value):
        return None
    return f"does not match the pattern {parameter['pattern']}"


def _invalid(pointer: str, message: str) -> tuple[str, str, str]:
    return pointer, message, "contract.commands.parameter_invalid"


def _is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _item_violations(item: dict, pointer: str,
                     names: set[str]) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    kind = item.get("kind")
    if kind not in KINDS:
        return [_invalid(f"{pointer}/kind",
                         "must be one of " + ", ".join(KINDS))]
    expected = ("name", "kind", *KIND_MEMBERS[kind])
    for member in expected:
        if member not in item:
            found.append((f"{pointer}/{member}", "required member is absent",
                          "contract.commands.member_missing"))
    for member in sorted(item):
        if member not in expected:
            found.append((f"{pointer}/{member}",
                          "member is not part of this schema",
                          "contract.commands.member_unexpected"))
    if "name" in item:
        name = item["name"]
        if not isinstance(name, str) or NAME.fullmatch(name) is None:
            found.append(_invalid(
                f"{pointer}/name",
                "must be a lower case name of letters, digits and underscores"))
        elif name in names:
            found.append(_invalid(f"{pointer}/name", "repeats an earlier parameter"))
        else:
            names.add(name)
    if kind == "choice" and "values" in item:
        values = item["values"]
        if not isinstance(values, list):
            found.append((f"{pointer}/values", "must be a list",
                          "contract.commands.not_list"))
        elif not values:
            found.append(_invalid(f"{pointer}/values", "must name at least one value"))
        else:
            seen: set[str] = set()
            for index, value in enumerate(values):
                if not is_argument(value):
                    found.append(_invalid(
                        f"{pointer}/values/{index}", "must be a plain word"))
                elif value in seen:
                    found.append(_invalid(
                        f"{pointer}/values/{index}", "repeats an earlier value"))
                else:
                    seen.add(value)
    if kind == "pattern" and "pattern" in item:
        if compile_pattern(item["pattern"]) is None:
            found.append(_invalid(
                f"{pointer}/pattern",
                f"must be 1 to {MAX_ATOMS} atoms of literals and classes with "
                f"optional ?, {{n}} or {{n,m}} repeats up to {MAX_REPEAT}"))
    if kind == "integer":
        low, high = item.get("min"), item.get("max")
        if "min" in item and not (_is_integer(low) and low >= 0):
            found.append(_invalid(f"{pointer}/min", "must be an integer of 0 or more"))
        if "max" in item:
            if not _is_integer(high):
                found.append(_invalid(f"{pointer}/max", "must be an integer"))
            elif _is_integer(low) and high < low:
                found.append(_invalid(f"{pointer}/max", "must not be below min"))
    return found


def declaration_violations(value: object, pointer: str) -> list[tuple[str, str, str]]:
    """One `(pointer, message, repair_id)` per fault of a `parameters` value; `[]` when valid."""
    if not isinstance(value, list):
        return [(pointer, "must be a list", "contract.commands.not_list")]
    if not value:
        return [_invalid(pointer, "must name at least one parameter")]
    found: list[tuple[str, str, str]] = []
    names: set[str] = set()
    for index, item in enumerate(value):
        item_pointer = f"{pointer}/{index}"
        if not isinstance(item, dict):
            found.append((item_pointer, "must be an object",
                          "contract.commands.not_object"))
            continue
        found.extend(_item_violations(item, item_pointer, names))
    return found
