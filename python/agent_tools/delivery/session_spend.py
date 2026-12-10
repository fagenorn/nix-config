"""The tokens and spend a session's Claude Code transcript holds (issue 2154).

A launch killed at the wall bound prints no result document, so its use is read from the transcript instead. The
transcript is the first `<projects root>/*/<session>.jsonl` that exists, the roots being `projects_roots`.
An assistant line (`type` `assistant`) carries `message.id`, `message.model` and `message.usage`. A streamed message repeats
its id with a growing usage, so each id counts once, with its largest usage (the one with the most tokens). The counts of
those usages sum into `TOKEN_COUNTS` and each is priced by `hosts.model_pricing.usage_cost` for its own model. A line of any
other shape (invalid UTF-8 or JSON included, a usage with no count of a known field too) is skipped. `read` is None when no transcript is found or it holds no assistant usage.

A `--resume` launch reuses the session id and appends to the same file, so the transcript already records every launch of
the session. Its total therefore stands for the whole visit and is never added to an earlier reading.

A session cut at its bound also stores `doing`, the last tool call its transcript records (`last_tool_call`): the call's
name and the first of `DOING_KEYS` its input holds, whitespace collapsed and cut to `DOING_CHARS` characters.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery.engine_ledger import TOKEN_COUNTS
from agent_tools.delivery.engine_session import Reading
from agent_tools.hosts import model_pricing

# TOKEN_COUNTS key -> the field of a usage object (the keys of `engine_session._USAGE_KEYS`)
USAGE_FIELDS = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
                "cache_read": "cache_read_input_tokens", "output": "output_tokens"}


DOING_CHARS = 300
DOING_KEYS = ("command", "file_path", "pattern", "path", "url", "description")


class Spent(NamedTuple):
    tokens: dict[str, int]
    spend_usd: float


def _recognized(usage: Mapping) -> bool:
    """Whether the usage holds at least one count of a field `USAGE_FIELDS` names (a non-negative int)."""
    return any(isinstance(usage.get(field), int) and not isinstance(usage.get(field), bool) and usage[field] >= 0
               for field in USAGE_FIELDS.values())


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _clean(usage: Mapping) -> dict:
    """The usage with every count a non-negative int, so pricing it cannot meet a stray value."""
    clean: dict = {field: _count(usage.get(field)) for field in USAGE_FIELDS.values()}
    split = usage.get("cache_creation")
    if isinstance(split, dict):
        clean["cache_creation"] = {key: _count(split.get(key))
                                   for key in ("ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens")}
    return clean


def _size(usage: Mapping) -> int:
    return sum(usage[field] for field in USAGE_FIELDS.values())


def _transcript(session: str, roots: Sequence[Path]) -> Path | None:
    for root in roots:
        try:
            found = sorted(Path(root).glob(f"*/{session}.jsonl"))
        except OSError:
            continue
        for path in found:
            if path.is_file():
                return path
    return None


def _lines(session: str, roots: Sequence[Path]) -> list[bytes] | None:
    """The records of the session's transcript (one ends at a newline only); None when it is absent or unreadable."""
    path = _transcript(session, roots)
    try:
        return None if path is None else path.read_bytes().split(b"\n")
    except OSError:
        return None


def read(session: str, roots: Sequence[Path]) -> Spent | None:
    """The deduplicated tokens and price of the session's transcript; None when it is absent or holds no usage."""
    lines = _lines(session, roots)
    if lines is None:
        return None
    largest: dict[str, tuple[object, Mapping]] = {}
    for line in lines:  # each line decodes on its own, so a kill inside a character spoils only that line
        try:
            record = json.loads(line.decode("utf-8"))
            message = record["message"]
            usage, identity = message["usage"], message["id"]
        except (ValueError, KeyError, TypeError):
            continue
        if (not isinstance(record, dict) or record.get("type") != "assistant" or not isinstance(identity, str)
                or not isinstance(usage, dict) or not _recognized(usage)):
            continue
        usage = _clean(usage)
        earlier = largest.get(identity)
        if earlier is None or _size(usage) >= _size(earlier[1]):
            largest[identity] = (message.get("model"), usage)
    if not largest:
        return None
    tokens = {key: sum(usage[USAGE_FIELDS[key]] for _, usage in largest.values()) for key in TOKEN_COUNTS}
    spend = sum(model_pricing.usage_cost(model if isinstance(model, str) else None, usage)[0]
                for model, usage in largest.values())
    return Spent(tokens, spend)


def last_tool_call(session: str, roots: Sequence[Path]) -> str | None:
    """The last tool call of the session's transcript as `<name>: <detail>` (`<name>` when its input holds none of
    `DOING_KEYS` as a non-empty string), whitespace collapsed and cut to `DOING_CHARS`; None when there is none."""
    lines = _lines(session, roots)
    if lines is None:
        return None
    last: tuple[str, dict] | None = None
    for line in lines:
        try:
            record = json.loads(line.decode("utf-8"))
            content = record["message"]["content"]
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(record, dict) or record.get("type") != "assistant" or not isinstance(content, list):
            continue
        for block in content:
            if (isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("name"), str)
                    and isinstance(block.get("input"), dict)):
                last = (block["name"], block["input"])
    if last is None:
        return None
    name, given = last
    detail = next((given[key] for key in DOING_KEYS if isinstance(given.get(key), str) and given[key]), None)
    text = name if detail is None else f"{name}: {detail}"
    return " ".join(text.split())[:DOING_CHARS]


def projects_roots(environ: Mapping[str, str], home: Path) -> tuple[Path, ...]:
    candidates = []
    if environ.get("CLAUDE_CONFIG_DIR"):
        candidates.append(Path(environ["CLAUDE_CONFIG_DIR"]) / "projects")
    candidates.append(Path(home) / ".claude" / "projects")
    roots: list[Path] = []
    for candidate in candidates:
        if all(candidate.resolve() != root.resolve() for root in roots):
            roots.append(candidate)
    return tuple(roots)


def doing(session: str) -> dict[str, str]:
    """`{"doing": <last tool call>}` of the session's transcript, `{}` when it records none."""
    call = last_tool_call(session, projects_roots(os.environ, Path.home()))
    return {} if call is None else {"doing": call}


def applied(session: str, reading: Reading) -> Reading:
    """The reading of a launch that printed no result document (a session killed at the wall bound) with the tokens and
    spend its transcript holds in place of the visit's summed ones: the transcript of the shared session id already
    records every launch, so its total replaces them and is never added to them. A transcript that is absent or holds
    no usage leaves the reading as it is."""
    if reading.is_result:
        return reading
    spent = read(session, projects_roots(os.environ, Path.home()))
    return reading if spent is None else replace(reading, tokens=spent.tokens, spend_usd=spent.spend_usd)
