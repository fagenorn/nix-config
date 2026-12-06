"""The pure reading of the needs a person must meet before a batch's builds can finish (#2175).

`parse(body, issue)` returns the `Entry` of each bullet (its marker indented by at most three spaces, as Markdown
reads a list) under a `## Needs from a person` heading of an issue
body, up to the next heading, outside fenced code (the fence reading of `issue_body.body_lines`: a fence closes only on a run as long as its opener). A bullet's more indented lines after it continue its text, and so does a nested list item (a bullet or an ordered `1.`/`1)` item, at any indent at or past the column where the parent's text starts, a tab counting to the next multiple of four, as Markdown nests a list), whose text joins the parent's, so the parent's `credential:` tag covers it. A nested item may leave its marker line empty
and start its text on the next non-blank line, indented to the item's content column (the marker's indent plus its width plus one), where an optional checkbox is read as on the marker line; a marker that is itself empty after its parent's marker (`- -`) opens the same way;
a blank line, another item or a heading in between leaves the marker empty, and a line indented less continues the parent's text. A
leading `credential:` tag (any case), the bullet's own or a nested bullet's, sets `credential` and is stripped from the text; a bullet with no text left
is no entry. A body without the heading gives no entry. `issue` is the number the entries are for.

`read_needs_file(path, issues)` reads the manager's `--needs-file`: a JSON list of `{issue, text}` objects and
no other member. Each `issue` must be a member of `issues` (a whole number, not a bool) and each `text`
non-empty after the same tag rule; anything else, or a file that cannot be read, raises `Refused`.

`start_round(entries)` returns a `Start`: `round`, the one round of `sprint ask` (None for no entry) of at most
`sprints.MAX_ROUND_QUESTIONS` questions, one per entry in order and not marked as a blocker, and `overflow`,
the entries past that cap. Each question carries the need mark `{issue, credential?, start?: true}`, `start` unless
the entry is `late` (the issue ran in an earlier batch, so its need is one the start missed); its ask
names the issue (`#<n>`) and what is needed, cut to `sprints.MAX_ASK_CHARS`; the text read into the question has each
`.png` and screenshot word of `sprints.LOOK_WORDS` respelled, so the console never takes the card for a look at a
picture; its `steps` (within `sprints.MAX_STEPS_CHARS`) say what to do, so the console never warns of a start question without
steps: a credential question says to put the key in place as the context says and pick `IN_PLACE`, any other says to do
what is needed and pick `DONE`, or pick `ANSWER` and write it; its context holds the entry's text
(cut so the context fits `sprints.MAX_CONTEXT_CHARS`); its `blocks` says only the step of that issue that uses
the thing waits. A credential question offers only `IN_PLACE`, takes no `needs_words`, and its context says
where the key goes (sops or the service's settings) and never to type it in the console. Any other question
offers `DONE` and `ANSWER`, the latter in `needs_words`. The module does no I/O but reading the file."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from agent_tools.claims import issue_body
from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.console import sprints
from agent_tools.delivery.engine_runs import Refused

HEADING = re.compile(r"#{2}\s+needs from a person\s*#*\s*$", re.IGNORECASE)
ANY_HEADING = re.compile(r"#{1,6}(\s|$)")
BULLET = re.compile(r"( {0,3})[-*+](\s+)(?:\[[ xX]\]\s+)?(\S.*)$")
ITEM = re.compile(r"( *)(?:[-*+]|\d{1,9}[.)])(\s+)(?:\[[ xX]\]\s+)?(\S.*)$")
EMPTY_ITEM = re.compile(r"( *)([-*+]|\d{1,9}[.)])\s*$")
MARKER = re.compile(r"([-*+]|\d{1,9}[.)])\s*$")
CHECKBOX = re.compile(r"\[[ xX]\]\s+")
TAG = re.compile(r"credential:\s*", re.IGNORECASE)
PNG = re.compile(r"\.png\b", re.IGNORECASE)
SCREENSHOT = re.compile(r"\bscreen ?shot(s?)\b", re.IGNORECASE)

IN_PLACE = "It is in place"
DONE = "It is done"
ANSWER = "Here is the answer"
KEY_PLACE = ("Put the key in place yourself, in sops (secrets/secrets.yaml) or in the service's settings. "
             "Never type it in the console: this card only asks whether it is in place.")
KEY_STEPS = f'1. Put the key in place as the context says\n2. Pick "{IN_PLACE}"'
DONE_STEPS = (f'1. Do what the context says is needed\n2. Pick "{DONE}", or pick "{ANSWER}" and write the answer')
BLOCKS = "only the step of #{n} that uses it; no other step waits"


@dataclass(frozen=True)
class Entry:
    issue: int
    text: str
    credential: bool
    late: bool = False


@dataclass(frozen=True)
class Start:
    round: dict | None
    overflow: list[Entry]


def _entry(issue: int, text: str, credential: bool = False) -> Entry | None:
    text = " ".join(text.split())
    tag = TAG.match(text)
    if tag:
        text = text[tag.end():]
    return Entry(issue, text, credential or tag is not None) if text else None


def parse(body: str, issue: int = 0) -> list[Entry]:
    texts: list[str] = []
    tagged: set[int] = set()
    under = False
    content = 0
    opened = None
    for line in issue_body.body_lines(body):
        child_column, opened = opened, None
        if line.fenced:
            continue
        if ANY_HEADING.match(line.text):
            under = HEADING.match(line.text) is not None
            continue
        if not under:
            continue
        text = line.text.expandtabs(4)
        bullet = BULLET.match(text)
        nested = ITEM.match(text)
        empty = EMPTY_ITEM.match(text)
        if bullet and not (texts and len(bullet.group(1)) >= content):
            texts.append(bullet.group(3))
            content = len(bullet.group(1)) + 1 + len(bullet.group(2))
        elif texts and nested and len(nested.group(1)) >= content:
            child = nested.group(3)
            grandchild = MARKER.match(child)
            if grandchild:
                opened = nested.start(3) + len(grandchild.group(1)) + 1
                continue
            tag = TAG.match(child)
            if tag:
                tagged.add(len(texts) - 1)
                child = child[tag.end():]
            texts[-1] += " " + child
        elif texts and empty and len(empty.group(1)) >= content:
            opened = len(empty.group(1)) + len(empty.group(2)) + 1
        elif texts and text[:1] == " " and text.strip():
            child = text.strip()
            if child_column is not None and len(text) - len(text.lstrip(" ")) >= child_column:
                box = CHECKBOX.match(child)
                child = child[box.end():] if box else child
                tag = TAG.match(child)
                if tag:
                    tagged.add(len(texts) - 1)
                    child = child[tag.end():]
            texts[-1] += " " + child
    entries = (_entry(issue, text, n in tagged) for n, text in enumerate(texts))
    return [e for e in entries if e is not None]


def read_needs_file(path: Path, issues: set[int] | frozenset[int]) -> list[Entry]:
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"),
                              object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (OSError, ValueError) as error:
        raise Refused(f"the needs file {path} cannot be read: {error}") from error
    if not isinstance(document, list):
        raise Refused(f"the needs file {path} must be a list of {{issue, text}}")
    entries = []
    for n, row in enumerate(document, 1):
        if not isinstance(row, dict) or set(row) != {"issue", "text"}:
            raise Refused(f"needs file entry {n} must be an object of issue and text, and nothing else")
        issue, text = row["issue"], row["text"]
        if isinstance(issue, bool) or not isinstance(issue, int) or issue not in issues:
            raise Refused(f"needs file entry {n} names issue {issue!r}, which is not in the batch")
        entry = _entry(issue, text) if isinstance(text, str) else None
        if entry is None:
            raise Refused(f"needs file entry {n} for #{issue} has no text")
        entries.append(entry)
    return entries


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _plain(text: str) -> str:
    """`text` without the words the console takes for a question about a picture (`sprints.LOOK_WORDS`): a `.png` file
    name or a screenshot, which a need only names and no picture backs."""
    return SCREENSHOT.sub(r"screen capture\1", PNG.sub(" png", text))


def _question(entry: Entry) -> dict:
    n, text = entry.issue, _plain(entry.text)
    if entry.credential:
        ask = f"#{n} needs a key or account in place: {text}"
        context = _cut(text, sprints.MAX_CONTEXT_CHARS - len(KEY_PLACE) - 2) + "\n\n" + KEY_PLACE
        options, extra, steps = [IN_PLACE], {}, KEY_STEPS
    else:
        ask = f"#{n} needs from you: {text}"
        context = _cut(text, sprints.MAX_CONTEXT_CHARS)
        options, extra, steps = [DONE, ANSWER], {"needs_words": [ANSWER]}, DONE_STEPS
    need = {"issue": n, **({"credential": True} if entry.credential else {}),
            **({} if entry.late else {"start": True})}
    return {"question": _cut(ask, sprints.MAX_ASK_CHARS), "context": context,
            "blocks": BLOCKS.format(n=n), "steps": steps, "options": options, "recommended": options[0],
            **extra, "need": need}


def start_round(entries: list[Entry]) -> Start:
    asked = entries[:sprints.MAX_ROUND_QUESTIONS]
    overflow = list(entries[sprints.MAX_ROUND_QUESTIONS:])
    return Start({"questions": [_question(e) for e in asked]} if asked else None, overflow)
