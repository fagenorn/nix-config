"""The acceptance criteria of an issue body: a pure parser, so the engine's graders and the console read one text alike.

`acceptance_criteria(body)` is the checkbox lines of the first `Acceptance criteria` heading section of `body`
(a heading of any level, an optional trailing `:` or closing `#` marks, any case), outside fences (a fence closes
only on a line of its own delimiter character, at least as long as the one that opened it, with nothing after it
but spaces; an unclosed fence runs to the end; a fence opens and closes with up to three spaces of indent beyond
the content column of the list item enclosing it, so a fenced example nested under a checkbox is no criterion, a
fence may open right after a list marker (`- ~~~`) and then belongs to that item, and an open fence also ends at
the first non-blank line indented less than that column, as its list item does). A heading inside a list item
(indented to its content column) is part of that item and ends nothing; only a heading outside every list item
ends the section.

A criterion is `Criterion(index, ticked, kind, text, line)`, `kind` being a leading `[code]`, `[evidence]`,
`[human]` or `[note]` tag or None, and a checkbox line's bullet (`-`, `*` or `+`) may be followed by any run of
spaces or tabs. `ac_id` is the id a verify block's `ac` uses for a criterion: `AC` and its 1-based index.

`plain_ids(body)` is the ids of the plain criterion lines (`AC<n>` opening a list item or a line, no checkbox) of every
`Acceptance criteria` section of `body`, outside fences, in order: a pure reader of what `acceptance_criteria` does not
read, so a caller can tell an issue whose criteria are written without the checkbox form.

`first_acceptance_heading(body)` is the 1-based line number of the heading `acceptance_criteria` reads from (the first
`Acceptance criteria` heading outside fences), or None when the body has none.

`measure_clause(text)` is what follows the first `measured:` or `measure:` (any case) in a criterion's text, or None;
`command_clause(text)` is the `command:` part of a criterion's measure clause with its shape (issue 2183): an
`id` (a backticked or bare token of an id's characters, `just <id>` read as `<id>`) or `prose` (anything else, a
backticked shell line included), or None when the clause has no such part. The part ends where the next field of the
clause (`, threshold:`, `, expiry:`, `, trigger:`, a semicolon in place of the comma too) begins. Its rows are the shared table
`tests/fixtures/command_clause_cases.json`, which the Workflow program's port reads as well.
`posted_measures(criteria)` is the criteria whose measure clause asks to post a result: it holds the word `post`,
`posted` or `posting` (not as part of a hyphenated word, as in `post-deploy`), so
`measured: post the before and after numbers` is one and `measured: a stubbed engine run` is not.

The module imports nothing but `re` and `dataclasses` (and `__future__` for its annotations): the engine core's purity test pins that."""

from __future__ import annotations

import re
from dataclasses import dataclass

_FENCE_OPEN = re.compile(r"^([ \t]*)(`{3,}|~{3,})")
_LIST_ITEM = re.compile(r"^([ \t]*)(?:[-*+]|\d{1,9}[.)])([ \t]+)")
_FENCE_RUN = re.compile(r"(`{3,}|~{3,})")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s")
_AC_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+Acceptance criteria\s*:?\s*#*\s*$", re.IGNORECASE)
_CRITERION = re.compile(r"^\s*[-*+][ \t]+\[( |x|X)\][ \t]+(.*)$")
_KIND = re.compile(r"\[(code|evidence|human|note)\]\s*(.*)$")
_MEASURE = re.compile(r"\bmeasured?\s*:\s*(.*)$", re.IGNORECASE)
_PLAIN = re.compile(r"^\s*(?:[-*+][ \t]+)?(?:\*\*|__)?(AC\d+)\b(?!\s*\])", re.IGNORECASE)
_COMMAND = re.compile(r"\bcommand\s*:\s*(.*)$", re.IGNORECASE)
_NEXT_FIELD = re.compile(r"\s*[,;]\s*(?:threshold|expiry|expires|trigger)\s*:.*$", re.IGNORECASE)
_COMMAND_ID = re.compile(r"(?:just\s+)?([A-Za-z0-9][\w.-]*)")
_POST = re.compile(r"(?<![\w-])post(?:ed|ing)?(?![\w-])", re.IGNORECASE)


def _list_prefixes(line: str) -> tuple[list[int], str]:
    """The content column of each list marker that opens `line` (`- - x` has two), and the text after them."""
    columns: list[int] = []
    position = 0
    while True:
        item = _LIST_ITEM.match(line[position:])
        if not item:
            return columns, line[position:]
        position += item.end()
        columns.append(len(line[:position].expandtabs(4)))


def _fence(run: str, column: int) -> tuple[re.Pattern, int, int]:
    """A fence opened by `run` inside a container whose content column is `column`: its closer, the widest indent
    that closer may have and the column below which a line ends the fence."""
    return (re.compile(r"^([ \t]*)" + re.escape(run[0]) + "{" + str(len(run)) + r",}[ \t]*$"), column + 3, column)


@dataclass(frozen=True)
class Criterion:
    index: int
    ticked: bool
    kind: str | None
    text: str
    line: int


@dataclass(frozen=True)
class BodyLine:
    """A line of an issue body as the parser reads it: its 0-based `number`, its `text` without a trailing `\\r`,
    whether it is `fenced` (an opener, a closer or content of a fenced block) and whether it lies `in_item`
    (inside a list item's content column)."""
    number: int
    text: str
    fenced: bool
    in_item: bool


def body_lines(body: str) -> list[BodyLine]:
    """Every line of `body` read with the fence and list-item rules in the module docstring: the one reading
    `acceptance_criteria` and a criterion's nested parts share, so they never disagree on what is fenced."""
    found: list[BodyLine] = []
    fence: tuple[re.Pattern, int, int] | None = None
    containers: list[int] = []
    for number, raw in enumerate(body.split("\n")):
        line = raw.removesuffix("\r")
        indent = len(re.match(r"[ \t]*", line).group().expandtabs(4))
        if fence is not None:
            closer, limit, column = fence
            closing = closer.match(line)
            if line.strip() and indent < column:
                fence = None
            else:
                if closing and len(closing.group(1).expandtabs(4)) <= limit:
                    fence = None
                found.append(BodyLine(number, line, True, bool(containers)))
                continue
        if line.strip():
            while containers and indent < containers[-1]:
                containers.pop()
        base = containers[-1] if containers else 0
        opened = _FENCE_OPEN.match(line)
        if opened and indent - base <= 3:
            fence = _fence(opened.group(2), base)
            found.append(BodyLine(number, line, True, bool(containers)))
            continue
        columns, rest = _list_prefixes(line)
        containers.extend(columns)
        sheltered = _FENCE_RUN.match(rest) if columns else None
        if sheltered:
            fence = _fence(sheltered.group(1), columns[-1])
        found.append(BodyLine(number, line, sheltered is not None, bool(containers)))
    return found


def acceptance_criteria(body: str) -> list[Criterion]:
    """The checkbox lines of the first `Acceptance criteria` section of an issue body, outside fences."""
    criteria: list[Criterion] = []
    inside = False
    for read in body_lines(body):
        if read.fenced:
            continue
        line, number = read.text, read.number
        if not inside:
            inside = bool(_AC_HEADING.match(line))
            continue
        if _HEADING.match(line) and not read.in_item:
            break
        box = _CRITERION.match(line)
        if not box:
            continue
        rest = box.group(2)
        tagged = _KIND.match(rest)
        kind, rest = (tagged.group(1), tagged.group(2)) if tagged else (None, rest)
        criteria.append(Criterion(len(criteria) + 1, box.group(1) != " ", kind, " ".join(rest.split()), number))
    return criteria


def first_acceptance_heading(body: str) -> int | None:
    """The 1-based line number of the first `Acceptance criteria` heading of `body`, outside fences, or None: the
    section `acceptance_criteria` reads."""
    for read in body_lines(body):
        if not read.fenced and _AC_HEADING.match(read.text):
            return read.number + 1
    return None


def plain_ids(body: str) -> list[str]:
    """The ids (`AC<n>`, upper case) of the plain `AC<n>` lines of every `Acceptance criteria` section of `body`, outside
    fences: a line, or a list item, that opens with the id and is no checkbox line."""
    found: list[str] = []
    inside = False
    for read in body_lines(body):
        if read.fenced:
            continue
        if _AC_HEADING.match(read.text):
            inside = True
        elif _HEADING.match(read.text) and not read.in_item:
            inside = False
        elif inside and not _CRITERION.match(read.text) and (plain := _PLAIN.match(read.text)):
            found.append(plain.group(1).upper())
    return found


def ac_id(criterion: Criterion) -> str:
    """The id a verify block's `ac` uses for the criterion: `AC` and its 1-based index."""
    return f"AC{criterion.index}"


_ISSUE_ID = re.compile(r"AC\d+", re.IGNORECASE)


def is_issue_id(identifier: str) -> bool:
    """Whether `identifier` has the `AC<n>` shape of an id `ac_id` gives (any case), as opposed to a plan's own."""
    return _ISSUE_ID.fullmatch(identifier) is not None


def measure_clause(text: str) -> str | None:
    """The text after the first `measured:` or `measure:` of a criterion's text, stripped, or None when it has none."""
    found = _MEASURE.search(text)
    return found.group(1).strip() if found else None


def posted_measures(criteria: list[Criterion]) -> list[Criterion]:
    """The criteria whose measure clause asks to post a result (the verb post, posted or posting)."""
    return [c for c in criteria if (clause := measure_clause(c.text)) is not None and _POST.search(clause)]


@dataclass(frozen=True)
class CommandClause:
    """The command a criterion's measure clause names and its `shape`: `id` or `prose`."""
    command: str
    shape: str


def command_clause(text: str) -> CommandClause | None:
    """The `command:` part of the measure clause of a criterion's text, or None when it has no measure clause or no such part.

    Backticks around the whole command are stripped, a trailing period is dropped and `just <id>` is read as
    `<id>`. The shape is `id` when what is left is one id token, else `prose`: `just test` is the id `test`, and a
    backticked multi-word shell line is prose."""
    clause = measure_clause(text)
    found = _COMMAND.search(clause) if clause is not None else None
    if found is None:
        return None
    command = _NEXT_FIELD.sub("", found.group(1)).strip().rstrip(".").strip()
    if len(command) > 1 and command.startswith("`") and command.endswith("`"):
        command = command[1:-1].strip()
    command = " ".join(command.split())
    if not command:
        return None
    token = _COMMAND_ID.fullmatch(command)
    return CommandClause(token.group(1), "id") if token else CommandClause(command, "prose")
