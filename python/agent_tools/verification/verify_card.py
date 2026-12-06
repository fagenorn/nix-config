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

A card whose Run it again box is absent ends its sentence with `NO_RERUN_TAIL`; when the box is absent because a
check measures a period already over, one reason line (`no_rerun_line`) is the last paragraph of the evidence,
just above the boxes.

The evidence is the lines from index 2 up to the answer section; it is the runner's own output, so it may
imitate anything, a box line or a reason block included. Only the answer section is read or written: it is the
trailing run of blank lines and box lines of `BOXES`, plus, directly above its first box line (one blank line
allowed between), a `REASON_HEAD` line followed only by lines that start with `>`. A quoted words line
starts with `>`, so no words can tick or untick a box and none can start a section of its own.

The module is pure: it calls no forge, runs no process and reads no clock.
"""
import re
from collections.abc import Mapping, Sequence
from typing import NamedTuple

from agent_tools.claims import forge_markers
from agent_tools.verification import verify_owner
from agent_tools.verification.verify_owner import ACCEPT_AS_IS, FIX, RERUN

OPEN_STATES = verify_owner.OPEN_STATES
BOXES = (FIX, RERUN, ACCEPT_AS_IS)
REASON_HEAD = "Reason given when accepting:"
MAX_WORDS = 600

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


def untick(body: str, label: str) -> str:
    """`body` with the first ticked box `label` of the answer section unticked; `body` itself when there is none."""
    start = answer_start(body)
    if start is None:
        return body
    pattern = re.compile(rf"\s*[-*] \[[xX]\] {re.escape(label)}\s*")
    lines = body.split("\n")
    for index in range(start, len(lines)):
        if pattern.fullmatch(lines[index]):
            lines[index] = re.sub(r"\[[xX]\]", "[ ]", lines[index], count=1)
            return "\n".join(lines)
    return body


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


# --- the runner's evidence text (issue 2290) ----------------------------------------------------------------

# What the forge takes of one comment is 65,536 characters; the runner's text keeps `REASON_ROOM` of it free for the
# console's one write, the owner's reason block (at most `MAX_WORDS` characters, each at most three on the card).
MAX_CARD = 60000
REASON_ROOM = len(REASON_HEAD) + 3 * MAX_WORDS + 4
CUT = "[earlier output left out]"
COMMAND_LINE = "Command: "
COMMAND_CUT = " [command cut]"
MIN_COMMAND = 8  # the fewest characters of a command worth a line of its own
DEFAULT_EXPIRY_DAYS = 21
_TAIL = ": file a fix, run it again, or accept it as it is with a reason."
NO_RERUN_TAIL = ": file a fix, or accept it as it is with a reason."


def no_rerun_line(fixed: int, covered: int) -> str:
    """The one line that says why a card of `covered` checks, `fixed` of which measure a period already over, has
    no Run it again box, in plain words."""
    head = "Run it again is not offered: "
    if fixed == covered:
        if covered == 1:
            return head + "this check measures a period that is already over, so a new run would measure the same one."
        return head + "these checks measure periods that are already over, so a new run would measure the same ones."
    if fixed == 1:
        return head + "1 of these checks measures a period that is already over, so a new run would measure the same one."
    return head + f"{fixed} of these checks measure periods that are already over, so a new run would measure the same ones."


class Part(NamedTuple):
    """One carded check: what the card says of it."""
    ac: str
    state: str
    host: str
    url: str
    command: str
    output: str
    days: int
    due: str | None


def fence(text: str) -> str:
    """`text` inside a fence of backticks one longer than its longest backtick run (at least three)."""
    longest = max((len(found) for found in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}\n{text}\n{ticks}"


def unfenced(body: str) -> tuple[str, str]:
    """The `Command: ` text and the output between the first fence line and its matching closing fence of a result body.

    Either is empty when the body has none; an unclosed fence has no output."""
    lines = [line.removesuffix("\r") for line in body.split("\n")][2:]
    command = next((line.removeprefix("Command: ") for line in lines if line.startswith("Command: ")), "")
    for index, line in enumerate(lines):
        if re.fullmatch(r"`{3,}", line):
            for end in range(index + 1, len(lines)):
                if lines[end] == line:
                    return command, "\n".join(lines[index + 1:end])
            return command, ""
    return command, ""


def card_sentence(states: Sequence[str], rerun: bool = True) -> str:
    """The card's one sentence for the states of the checks it covers, in plain words; it offers Run it again only
    when `rerun` (the card carries that box)."""
    count = len(states)
    if all(state == "expired" for state in states):
        head = "A check ran out of time" if count == 1 else f"{count} checks ran out of time"
    elif all(state == "fail" for state in states):
        head = "A check failed" if count == 1 else f"{count} checks failed"
    else:
        head = f"{count} checks failed or ran out of time"
    return head + (_TAIL if rerun else NO_RERUN_TAIL)


def fix_title(issue: int, title: str, states: Sequence[str]) -> str:
    """The title of the fix filed for the held issue `issue` (titled `title`) whose carded checks are in `states`,
    in plain words."""
    count = len(states)
    if all(state == "fail" for state in states):
        phrase = "a failed check" if count == 1 else f"{count} failed checks"
    elif all(state == "expired" for state in states):
        phrase = "a check that ran out of time" if count == 1 else f"{count} checks that ran out of time"
    else:
        phrase = f"{count} checks that failed or ran out of time"
    return f"Fix {phrase} of #{issue}: {title}"


def fix_line(number: int, title: str) -> str:
    """The card's line naming the fix issue `number` filed under `title`."""
    return f"Fix filed as #{number}: {title}."


def _part_text(part: Part, excerpt: str | None, command: str | None) -> str:
    """The lines of one carded check; `excerpt` is the output to show and `command` the command to name, None for none."""
    if part.state == "fail":
        lines = [f"{part.ac} failed on {part.host}."]
    else:
        lines = [f"{part.ac} ran out of time: no result in {part.days} days."]
        if part.due:
            lines.append(part.due)
    lines.append(f"Full result: {part.url}")
    if part.command:  # an expired check shows it only when its result recorded one (a count of runs, #2277)
        if command is not None:
            lines.append(f"Command: {command}")
        if excerpt is not None:
            lines += ["", fence(excerpt)]
    return "\n".join(lines)


def _clip_command(command: str, share: int) -> str | None:
    """The command, or its first characters and `COMMAND_CUT`, whose `Command: ` line and line end take at most
    `share` characters; None when not even a few characters of it fit."""
    room = share - len(COMMAND_LINE) - 1
    if len(command) <= room:
        return command
    return command[:room - len(COMMAND_CUT)] + COMMAND_CUT if room - len(COMMAND_CUT) >= MIN_COMMAND else None


def _excerpt(output: str, share: int) -> str | None:
    """The output, or its last lines after `CUT`, whose fence and the lines around it take at most `share`
    characters; None when not even `CUT` and one line fit."""
    if 2 + len(fence(output)) <= share:
        return output
    lines = output.split("\n")
    best = None
    low, high = 1, len(lines)
    while low <= high:
        middle = (low + high) // 2
        candidate = "\n".join([CUT, *lines[-middle:]])
        if 2 + len(fence(candidate)) <= share:
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    return best


def card_text(fields: Mapping[str, str], parts: Sequence[Part], labels: tuple[str, ...] = BOXES,
              ticked: tuple[str, ...] = (), limit: int = MAX_CARD, note: str | None = None) -> tuple[str, str]:
    """The sentence and the extra text of a card for `parts`, within `limit` once `REASON_ROOM` is added.

    `note` is a paragraph of its own after the last part and before the boxes (the reason a box is absent). The
    sentence offers Run it again only when `labels` carries that box.

    A part's head and `Full result` line are always kept. Of what is left, half is shared equally by the command
    lines, each kept whole or cut at its end, and the outputs share the rest equally, each keeping its last
    lines that fit; one whose share holds no line loses its fence, its command line staying when it fits."""
    sentence = card_sentence([part.state for part in parts], RERUN in labels)
    tail = ("" if note is None else "\n\n" + note) + "\n\n" + boxes(labels, ticked)

    def build(excerpts: Sequence[str | None], commands: Sequence[str | None]) -> str:
        return "\n\n".join(_part_text(part, shown, named)
                           for part, shown, named in zip(parts, excerpts, commands)) + tail

    def size(extra: str) -> int:
        return len(forge_markers.render(verify_owner.KIND, fields, sentence, extra))

    showing = [index for index, part in enumerate(parts) if part.command]
    excerpts: list[str | None] = [None] * len(parts)
    commands: list[str | None] = [None] * len(parts)
    if showing:
        room = max(0, limit - REASON_ROOM - size(build(excerpts, commands)))
        for index in showing:
            commands[index] = _clip_command(parts[index].command, room // (2 * len(showing)))
        share = max(0, limit - REASON_ROOM - size(build(excerpts, commands))) // len(showing)
        for index in showing:
            excerpts[index] = _excerpt(parts[index].output, share)
    return sentence, build(excerpts, commands)
