"""The failure card's wire format (issue 2290): its answer section, its words and its evidence, as text.

A failure card is an `owner-action` marker of reason `verify-failure` that the runner posts for a failed or
expired held check. The bytes are the contract between the runner's post, the console's write and both
readers:

    <!-- agent:owner-action v1 reason=verify-failure block=10.abc check=0 checks=0 round=1 -->
    <one sentence>
    <evidence: the result, a link, the command and the fenced output>

    Reason given when accepting:        (only once the owner accepted)
    > the owner's words

    - [ ] File a fix
    - [ ] Run it again
    - [ ] Accept as it is

The evidence is the lines from index 2 up to the answer section; it is the runner's own output, so it may
imitate anything, a box line or a reason block included. Only the answer section is read or written: it is the
trailing run of blank lines and box lines of `BOXES`, plus, directly above its first box line (one blank line
allowed between), a `REASON_HEAD` line followed only by lines that start with `>`. A quoted words line
starts with `>`, so no words can tick or untick a box and none can start a section of its own.

The module is pure: it calls no forge, runs no process and reads no clock.
"""
import re

from agent_tools.verification import verify_owner
from agent_tools.verification.verify_owner import ACCEPT_AS_IS, FIX, RERUN

BOXES = (FIX, RERUN, ACCEPT_AS_IS)
REASON_HEAD = "Reason given when accepting:"
MAX_WORDS = 600
OPEN_STATES = ("fail", "expired")

_LABELS = "|".join(re.escape(label) for label in BOXES)
_BOX = re.compile(rf"\s*[-*] \[[ xX]\] (?P<label>{_LABELS})\s*")


def _blank(line: str) -> bool:
    return not line.strip()


def answer_start(body: str) -> int | None:
    """The index in `body.split("\\n")` where the answer section starts, or None when it holds no box line.

    It is never 0 or 1: the marker line and the sentence are not part of it."""
    lines = body.split("\n")
    first = None
    for index in range(len(lines) - 1, 1, -1):
        if _BOX.fullmatch(lines[index]):
            first = index
        elif not _blank(lines[index]):
            break
    if first is None:
        return None
    above = first - 1
    if above >= 2 and _blank(lines[above]):
        above -= 1
    head = above
    while head >= 2 and lines[head].startswith(">"):
        head -= 1
    if head >= 2 and lines[head].rstrip() == REASON_HEAD and not _blank(lines[head]):
        return head
    return first


def _section(body: str) -> list[str]:
    start = answer_start(body)
    return [] if start is None else body.split("\n")[start:]


def box_labels(body: str) -> tuple[str, ...]:
    """The labels of the box lines of the answer section, in order."""
    found = (_BOX.fullmatch(line) for line in _section(body))
    return tuple(m["label"] for m in found if m)


def ticked(body: str, label: str) -> bool:
    """Whether the answer section holds the box `label`, ticked."""
    pattern = re.compile(rf"\s*[-*] \[[xX]\] {re.escape(label)}\s*")
    return any(pattern.fullmatch(line) for line in _section(body))


def tick(body: str, label: str) -> str | None:
    """`body` with the first unticked box `label` of the answer section ticked, or None when there is none.

    Every other character is left as it was."""
    start = answer_start(body)
    if start is None:
        return None
    pattern = re.compile(rf"\s*[-*] \[ \] {re.escape(label)}\s*")
    lines = body.split("\n")
    for index in range(start, len(lines)):
        if pattern.fullmatch(lines[index]):
            lines[index] = lines[index].replace("[ ]", "[x]", 1)
            return "\n".join(lines)
    return None


def words_of(text: str) -> str:
    """`text` with its line ends made `\\n` and its edges stripped."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def quoted(words: str) -> str:
    """The reason block for `words`: the head, then every line of the words quoted with `>`."""
    return "\n".join([REASON_HEAD, *(f"> {line}" if line else ">" for line in words_of(words).split("\n"))])


def reason_words(body: str) -> str | None:
    """The words of the answer section's reason block, without the quotes, or None when absent or blank."""
    start = answer_start(body)
    if start is None:
        return None
    lines = body.split("\n")
    if lines[start].rstrip() != REASON_HEAD:
        return None
    words = []
    for line in lines[start + 1:]:
        if not line.startswith(">"):
            break
        words.append(line[2:] if line.startswith("> ") else line[1:])
    return "\n".join(words).strip() or None


def with_reason(body: str, words: str) -> str | None:
    """`body` with `quoted(words)` and one empty line above the answer section's first box line.

    None when there is no answer section or it already holds a reason block."""
    start = answer_start(body)
    lines = body.split("\n")
    if start is None or lines[start].rstrip() == REASON_HEAD:
        return None
    return "\n".join([*lines[:start], *quoted(words).split("\n"), "", *lines[start:]])


def evidence(body: str) -> str:
    """The lines from index 2 up to the answer section, blank edges stripped."""
    lines = [line.removesuffix("\r") for line in body.split("\n")]
    start = answer_start(body)
    kept = lines[2:] if start is None else lines[2:start]
    while kept and _blank(kept[-1]):
        kept.pop()
    while kept and _blank(kept[0]):
        kept.pop(0)
    return "\n".join(kept)


def boxes(labels: tuple[str, ...] = BOXES, ticked: tuple[str, ...] = ()) -> str:
    """One box line per label, ticked for those in `ticked`."""
    return "\n".join(verify_owner.box(label, label in ticked) for label in labels)
