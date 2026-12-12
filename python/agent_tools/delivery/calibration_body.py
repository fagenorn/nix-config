"""`calibration_body`: the findings the independent review held, as one sentence of the pull request body (issue 2484).

A held finding quotes the reviewer's text, which may cite an issue under a closing phrase (`Fixes #123`). The look gate
reads the whole body for such phrases, so every citation is written inert (`#` and `issues/` followed by a space before
the number). The sentence holds at most `limit` bytes: a finding that does not fit ends the list in a notice of how many
follow, and a first finding too long for the limit is cut."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

CITATION = re.compile(r"#(?=[0-9])|\bissues/(?=[0-9])", re.I)
PARTIAL_ESCAPE = re.compile(r"%[0-9A-F]?$")
CUT = "..."


def inert(text: str) -> str:
    """`text` with a space between every `#` or `issues/` and the number after it, so no closing phrase reaches it."""
    return CITATION.sub(lambda found: found.group() + " ", text)


def held_sentence(found: Sequence[dict], limit: int, safe: Callable[[str], str]) -> str:
    """The sentence naming `found`, a non-empty list of held findings, within `limit` bytes; `safe` makes a text
    guard-safe."""
    head = (f"Review calibration: on; the independent review held {len(found)} findings as not a fault, "
            "which started no fix round and stay stored with the run: ")

    def size(parts: list[str]) -> int:
        return len((head + "; ".join(parts)).encode("utf-8"))

    def notice(count: int) -> str:
        return f"and {count} more; the run's stored independent results list every one"

    texts = [safe(inert(f"{each['severity']} {each['class']}{' ' + each['rule'] if each['rule'] else ''}: "
                        f"{each['summary']}")) for each in found]
    shown: list[str] = []
    for number, text in enumerate(texts):
        more = len(texts) - number - 1
        tail = [notice(more)] if more else []
        if size([*shown, text, *tail]) <= limit:
            shown.append(text)
        elif shown:
            return head + "; ".join([*shown, notice(len(texts) - number)])
        else:
            room = max(limit - size(["", *tail]) - len(CUT), 0)
            cut = PARTIAL_ESCAPE.sub("", text.encode("utf-8")[:room].decode("utf-8", "ignore")) + CUT
            return head + "; ".join([cut, *tail])
    return head + "; ".join(shown)
