"""`calibration_body`: the findings the independent review held, as one sentence of the pull request body (issue 2484).

`sentence` reads the delivery's ledger and stored results and writes the sentence for a delivery whose root run recorded the
`review-calibration` switch on and whose stored independent review result says the switch reached its review
(`calibrated`; an outline-build review is given none). It follows the independent-review fallback sentence in the body.
The second-model reviewer sets each finding's class at its end, under the diff review contract; a finding with no class,
or an unknown class, is a fault and blocks; with the switch on a critical or important finding that is not a fault is held,
so it never reaches the tally, the fix brief or the re-review, and it stays in the step's stored result. The sentence
names `the independent review held no finding` or, as `<severity> <class>[ <rule>]: <summary>` joined by `; `, every
distinct held finding of the delivery's stored independent results (`land_tally.review_held`), cut at the byte limit and then
ending `and <K> more; the run's stored independent results list every one`. It is recomputed on every `prepare` and stores
nothing; with the switch off or not recorded, no review it reached, or a ledger that cannot be read, it is empty.

A held finding quotes the reviewer's text, which may cite an issue under a closing phrase (`Fixes #123`). The look gate
reads the whole body for such phrases, so every citation is written inert (`#` and `issues/` followed by a space before
the number). The sentence holds at most `limit` bytes: a finding that does not fit ends the list in a notice of how many
follow, and a first finding too long for the limit is cut."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from agent_tools.delivery import engine_ledger, engine_trials, land_tally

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


def sentence(holder: str | None, limit: int, safe: Callable[[str], str]) -> str:
    """The body sentence naming the `review-calibration` switch and the findings the independent review held.

    Empty with no holder, with the switch recorded off or not recorded, when no independent review of the delivery was
    given the switch (`land_tally.review_calibrated`), or when the ledger cannot be read."""
    if not holder:
        return ""
    try:
        root = land_tally.delivery_runs(holder)[0]
        if not engine_trials.recorded(engine_ledger.replay(root / "events.jsonl")).get("review-calibration"):
            return ""
        if not land_tally.review_calibrated(holder):
            return ""
        found = land_tally.review_held(holder)
    except (land_tally.TallyError, engine_ledger.LedgerError):
        return ""
    if not found:
        return "Review calibration: on; the independent review held no finding."
    return held_sentence(found, limit, safe)
