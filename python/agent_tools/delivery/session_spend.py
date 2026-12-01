"""The tokens and spend a session's Claude Code transcript holds (issue 2154).

A launch killed at the wall bound prints no result document, so its use is read from the transcript instead. The
transcript is the first `<projects root>/*/<session>.jsonl` that exists, the roots being `planner_reads.projects_roots`.
An assistant line (`type` `assistant`) carries `message.id`, `message.model` and `message.usage`. A streamed message repeats
its id with a growing usage, so each id counts once, with its largest usage (the one with the most tokens). The counts of
those usages sum into `TOKEN_COUNTS` and each is priced by `hosts.model_pricing.usage_cost` for its own model. A line of any
other shape is skipped. `read` is None when no transcript is found or it holds no assistant usage.

A `--resume` launch reuses the session id and appends to the same file, so the transcript already records every launch of
the session. Its total therefore stands for the whole visit and is never added to an earlier reading.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery.engine_ledger import TOKEN_COUNTS
from agent_tools.hosts import model_pricing

# TOKEN_COUNTS key -> the field of a usage object (the keys of `engine_session._USAGE_KEYS`)
USAGE_FIELDS = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
                "cache_read": "cache_read_input_tokens", "output": "output_tokens"}


class Spent(NamedTuple):
    tokens: dict[str, int]
    spend_usd: float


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


def read(session: str, roots: Sequence[Path]) -> Spent | None:
    """The deduplicated tokens and price of the session's transcript; None when it is absent or holds no usage."""
    path = _transcript(session, roots)
    if path is None:
        return None
    try:
        lines = path.read_text(encoding="utf-8").split("\n")  # a record ends at a newline only
    except (OSError, ValueError):
        return None
    largest: dict[str, tuple[object, Mapping]] = {}
    for line in lines:
        try:
            record = json.loads(line)
            message = record["message"]
            usage, identity = message["usage"], message["id"]
        except (ValueError, KeyError, TypeError):
            continue
        if (not isinstance(record, dict) or record.get("type") != "assistant" or not isinstance(identity, str)
                or not isinstance(usage, dict)):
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
