"""The owner-action marker format (issue 636, decision prompts issue 670): the format half.

The commands that write these markers, `forge-claim owner-action post`, `end` and `status`, are the .NET
`forge-claim` tool, the one writer (issue 2204); this module keeps only what the in-process callers
(`console.answer`, `console.inbox`, `claims.owner_actions`, the `verify_*` modules) read and tick.

1. A marker's first line is `<!-- agent:owner-action v1 issue=<n> reason=<reason> holder=<holder> -->`
   (a decision prompt adds `round=<k>`, `opts=<digest of its question and option text, never of
   the ticks>`, optionally `rec=<n1>.<n2>...` and optionally `clears=<label>`), line 2 is the sentence of its
   reason. A `conflict` or `needs-label` marker follows with one line `- <item>` per item. A `decision`
   prompt is a box prompt: per question an empty line, `**Q<i>.** <question>` and one line `- [ ] <option>`
   per option (one option is the approve box of a yes or no); the owner ticks exactly one box under each
   question (D11). `reason` is one of `REASONS`. `rec` names the recommended option of every question, its
   1-based number or `0` for none; it lies outside the `opts` digest, and the page preselects the
   recommended option (ADR-console-010).
2. A decision prompt is `answered` when every one of its questions has exactly one ticked box (`- [x]` or
   `- [X]`), read from the box lines alone, never from a comment (D1, D15), and only while the question and
   option text still matches its `opts` digest (`verified_questions`); a legacy decision prompt (no `**Q`
   header) is never answered. Only trusted markers (`TRUSTED`, authors `OWNER`, `MEMBER` or
   `COLLABORATOR`) are read for a decision prompt.
3. `apply_labels` is the single writer of the `owner-action` and `owner-answered` labels (color `0E8A16`),
   which are filters; the markers decide. `reconcile` is one pass of it over the open issues carrying
   either label.
"""
import hashlib
import json
import re
from collections.abc import Collection, Sequence
from typing import Any

from agent_tools.claims import forge_markers as fm
from agent_tools.system import forge_api

KIND = "owner-action"
LABEL = ("owner-action", "D93F0B")
REASONS = ("decision", "conflict", "needs-label")
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
MAX_ITEMS = 20
ANSWERED_LABEL = ("owner-answered", "0E8A16")
REC_FIELD = "rec"
QUESTION_LINE = re.compile(r"\*\*Q(\d+)\.\*\* (.+)")
BOX_LINE = re.compile(r"\s*[-*] \[( |x|X)\] (.+?)\s*")









def render_questions(questions: list[dict]) -> str:
    """The prompt text after the sentence line: per question an empty line, its header and its boxes."""
    lines: list[str] = []
    for index, q in enumerate(questions, 1):
        lines += ["", f"**Q{index}.** {q['question']}"]
        lines += [f"- [ ] {option}" for option in q["options"]]
    return "\n".join(lines)


def options_digest(questions: list[dict]) -> str:
    """A short digest of the question and option text of a prompt, never of its ticks: the `opts`
    field of the marker, which `verified_questions` checks against the body as it now reads."""
    text = json.dumps([[q["question"], list(q["options"])] for q in questions], separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read_questions(body: str) -> list[dict]:
    """The questions of a decision prompt, read from its header and box lines only."""
    questions: list[dict] = []
    ticked: list[list[str]] = []
    for line in body.splitlines()[2:]:
        header = QUESTION_LINE.fullmatch(line)
        if header:
            questions.append({"question": header[2], "options": [], "chosen": None})
            ticked.append([])
            continue
        box = BOX_LINE.fullmatch(line)
        if box and questions:
            questions[-1]["options"].append(box[2])
            if box[1] != " ":
                ticked[-1].append(box[2])
    for question, ticks in zip(questions, ticked):
        question["chosen"] = ticks[0] if len(ticks) == 1 else None
    return questions


def tick_body(body: str, choices: Sequence[int]) -> str:
    """`body` with exactly the box of option `choices[i]` ticked under question `i` and every other
    box of a question empty; only the bracket character of those lines changes (line endings kept).
    ValueError, and no result, when `choices` does not fit the questions."""
    lines = body.splitlines(keepends=True)
    counts: list[int] = []
    for index, raw in enumerate(lines):
        text = raw.rstrip("\r\n")
        if index < 2:
            continue
        if QUESTION_LINE.fullmatch(text):
            counts.append(0)
        elif BOX_LINE.fullmatch(text) and counts:
            counts[-1] += 1
    if len(choices) != len(counts):
        raise ValueError(f"{len(choices)} choices for {len(counts)} questions")
    for choice, count in zip(choices, counts):
        if isinstance(choice, bool) or not isinstance(choice, int) or not 0 <= choice < count:
            raise ValueError(f"choice {choice!r} is not one of {count} options")
    out: list[str] = []
    question = -1
    option = 0
    for index, raw in enumerate(lines):
        text = raw.rstrip("\r\n")
        if index >= 2 and QUESTION_LINE.fullmatch(text):
            question, option = question + 1, 0
        elif index >= 2 and question >= 0 and BOX_LINE.fullmatch(text):
            at = raw.index("[") + 1
            raw = raw[:at] + ("x" if option == choices[question] else " ") + raw[at + 1:]
            option += 1
        out.append(raw)
    return "".join(out)


def recommended(marker: fm.Marker) -> list[str | None]:
    """One entry per verified question: the option the `rec` field names for it, else None."""
    questions = verified_questions(marker)
    parts = marker.fields.get(REC_FIELD, "").split(".")
    numbers = ([int(p) for p in parts] if len(parts) == len(questions)
               and all(p.isascii() and p.isdecimal() for p in parts) else [])
    return [q["options"][n - 1] if 1 <= n <= len(q["options"]) else None
            for q, n in zip(questions, numbers or [0] * len(questions))]


def verified_questions(marker: fm.Marker) -> list[dict]:
    """The questions of a decision prompt, or none when the text of its questions and options is no
    longer what was posted (D1): a word the owner added beside a box, or a box line the owner wrote,
    is never read as an answer or shown. A prompt that carries no `opts` digest cannot be verified.
    Restore the text, or end the prompt."""
    questions = read_questions(marker.body)
    return questions if marker.fields.get("opts") == options_digest(questions) else []


def answered(marker: fm.Marker) -> bool:
    if marker.kind != KIND or marker.fields.get("reason") != "decision":
        return False
    questions = verified_questions(marker)
    return bool(questions) and all(q["chosen"] is not None for q in questions)


def marker_sentence(marker: fm.Marker) -> str:
    """Line 2 of the marker body (the sentence `fm.render` writes) with whitespace collapsed, or `""`."""
    lines = marker.body.splitlines()
    return " ".join(lines[1].split()) if len(lines) > 1 else ""


def marker_items(marker: fm.Marker) -> list[str]:
    """The bullet lines after the sentence: the items of a `conflict` or `needs-label` marker."""
    return [line[2:] for line in marker.body.splitlines()[2:] if line.startswith("- ")]


def wanted_labels(markers: list[fm.Marker]) -> tuple[bool, bool, set[str]]:
    """`(owner_action, owner_answered, clears)` the live owner-action markers of a trusted listing want.

    `D` is the live decision prompts, `O` every other live owner-action marker: `owner_answered`
    when `D` is non-empty and all answered, `owner_action` when `O` is non-empty or `D` is not
    all answered, and `clears` the labels the answered prompts name."""
    live = [m for m in markers if m.kind == KIND and fm.is_live(m, markers)]
    decisions = [m for m in live if m.fields.get("reason") == "decision"]
    others = [m for m in live if m.fields.get("reason") != "decision"]
    done = bool(decisions) and all(answered(m) for m in decisions)
    clears = {m.fields["clears"] for m in decisions if "clears" in m.fields} if done else set()
    return bool(others) or (bool(decisions) and not done), done, clears


def apply_labels(slug: str, issue: int, markers: list[fm.Marker], labels: Collection[str], *,
                 drop_bare: bool) -> str:
    """The single writer of `owner-answered` and `owner-action`: write only what differs from the
    markers (a trusted listing) and the issue's current label names, and return `answered`, `open`
    or `none`. A bare `owner-action` (no live marker) goes only with `drop_bare` or a live decision."""
    action, done, clears = wanted_labels(markers)
    has_decision = any(m.kind == KIND and m.fields.get("reason") == "decision" and fm.is_live(m, markers)
                       for m in markers)
    if done and ANSWERED_LABEL[0] not in labels:
        forge_api.ensure_label(slug, *ANSWERED_LABEL)
        forge_api.add_label(slug, issue, ANSWERED_LABEL[0])
    if action and LABEL[0] not in labels:
        forge_api.ensure_label(slug, *LABEL)
        forge_api.add_label(slug, issue, LABEL[0])
    if not action and LABEL[0] in labels and (has_decision or drop_bare):
        forge_api.remove_label(slug, issue, LABEL[0])
    for name in sorted(clears):
        if name in labels:
            forge_api.remove_label(slug, issue, name)
    if not done and ANSWERED_LABEL[0] in labels:
        forge_api.remove_label(slug, issue, ANSWERED_LABEL[0])
    return "open" if action else "answered" if done else "none"


def reconcile(slug: str, issue: int | None = None) -> list[dict]:
    """One pass over the open issues carrying `owner-action` or `owner-answered` (only `issue` when
    given): one report line each. A forge error on one issue skips it; a listing failure raises."""
    names: dict[int, set[str]] = {}
    for label in (LABEL[0], ANSWERED_LABEL[0]):
        for item in forge_api.open_issues(slug, label):
            number = item.get("number")
            if isinstance(number, int) and not isinstance(number, bool):
                found = item.get("labels")
                held = names.setdefault(number, set())
                if isinstance(found, list):
                    held.update(n["name"] for n in found if isinstance(n, dict) and isinstance(n.get("name"), str))
    reasons = {"answered": "owner_answered", "open": "owner_waiting", "none": "owner_none"}
    lines: list[dict] = []
    for number in sorted(names):
        if issue is not None and number != issue:
            continue
        line: dict[str, Any] = {"repo": slug, "issue": number, "check": None, "ac": None}
        try:
            state = apply_labels(slug, number, fm.list_markers(slug, number, TRUSTED), names[number],
                                 drop_bare=False)
            lines.append({**line, "state": state, "reason": reasons[state]})
        except forge_api.ForgeError:
            lines.append({**line, "state": "skipped", "reason": "forge_error"})
    return lines












