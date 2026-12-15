"""A project's recent conversations, the reader's own only: the owner's, or a guest's own in his own `home` (issue 2865, ADR-console-149, issue 2894).

`recent(entries, sprints, project_questions, by)` (`by` the guest's login, None for the owner) gives `{project_id: [conversation, ...]}` for every project of `entries` (a project with none has
an empty list, so the page draws no heading), each list at most `LIMIT` long, newest first, each conversation one of:

- `{"kind": "thread", "subject", "at", "thread_id"}`: a question thread of the project's Ask box that the reader started (its first question's
  `by` is `by`: None for the owner, so no guest's), `at` its last question's `asked_at`, `thread_id` its first question's thread id (its own id when it has none);
- `{"kind": "message", "subject", "at", "sprint_id"}`: a kind-text message of one of the project's sprints that the reader typed in the page's
  Tell box (`Message.typed`) and sent as himself (`by` is `by`).

The lead's untyped posts, the console's own words (low allowance, an engine's stop, a held check), answers and another sender's message (a guest's in the owner's list, the owner's in a guest's) are none of
them. A message stored before the `typed` mark folds as untyped, so it is never listed (ADR-console-149). The subject is the first question
or message whole when it is at most `SUBJECT_LIMIT` characters, else its first sentence when that is at most as long, else the text cut at its last whole
word and an ellipsis, `SUBJECT_LIMIT` characters at most with it (ADR-console-150). A question asked more than once (the first line of its text, trimmed and casefolded, the same) is listed once, as its newest conversation with
that one's own `at` and thread_id or sprint_id, and the repeats are dropped before `LIMIT` is taken, so a repeat never takes another conversation's
slot (the Ask box's history keeps every thread). The console records no sender of a
message, so the mark the page's own Tell box sends is the only thing that tells the owner from the lead. Nothing here reads the clock.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone

from agent_tools.console import project_question, sprints as sprints_module
from agent_tools.console.inbox import SENTENCE_END

LIMIT = 5
SUBJECT_LIMIT = 100
THREAD, MESSAGE = "thread", "message"
ELLIPSIS = "\u2026"


def subject(text: str) -> str:
    """`text` whole when it is at most `SUBJECT_LIMIT` characters (its whitespace collapsed), else its first sentence when that is at most as
    long, else the text cut at its last whole word and an ellipsis, `SUBJECT_LIMIT` characters at most with it (a hard cut for a longer word). A
    line shown whole or as its first sentence gets no ellipsis."""
    text = " ".join(text.split())
    if len(text) <= SUBJECT_LIMIT:
        return text
    stop = SENTENCE_END.search(text)
    if stop is not None and stop.end() <= SUBJECT_LIMIT:
        return text[:stop.end()]
    room = SUBJECT_LIMIT - len(ELLIPSIS)
    head = text[:room + 1]
    cut = head.rfind(" ")
    return (head[:cut] if cut > 0 else text[:room]).rstrip() + ELLIPSIS


def _instant(text: object) -> datetime:
    try:
        when = datetime.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        when = None
    if when is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def _question_key(text: str) -> str:
    """The text trimmed, cut to its first line, trimmed again and casefolded: what makes two conversations the same question."""
    return sprints_module.first_line(text).casefold()


def _distinct(held: Sequence[tuple[datetime, dict]]) -> list[dict]:
    """`held` newest first, only the first (newest) conversation of each question kept, so a repeat frees its slot."""
    kept: dict[str, dict] = {}
    for _, one in sorted(held, key=lambda held_: (held_[0], held_[1]["subject"]), reverse=True):
        kept.setdefault(one["key"], one)
    return [{name: value for name, value in one.items() if name != "key"} for one in kept.values()]


def recent(entries: Iterable[Mapping], sprints: Mapping[str, sprints_module.SprintState] | None = None,
           project_questions: Mapping[str, Sequence[project_question.AskedQuestion]] | None = None,
           by: str | None = None) -> dict[str, list[dict]]:
    """The `LIMIT` newest conversations of each project of `entries` (the view's project entries, quiet ones too), newest first, each question once."""
    ids = [p["project_id"] for entry in entries for p in entry.get("projects", (entry,))]
    found: dict[str, list[tuple[datetime, dict]]] = {pid: [] for pid in ids}
    for pid in found:
        for group in project_question.threads((project_questions or {}).get(pid) or ()):
            if group[0].by == by and group[0].question.strip():
                at = group[-1].asked_at
                found[pid].append((_instant(at), {"kind": THREAD, "subject": subject(group[0].question), "at": at,
                                                  "key": _question_key(group[0].question),
                                                  "thread_id": group[0].thread_id or group[0].question_id}))
    for sprint in (sprints or {}).values():
        if sprint.project_id not in found:
            continue
        for message in sprint.messages:
            if message.kind == sprints_module.MESSAGE_TEXT and message.typed and message.by == by and (message.text or "").strip():
                found[sprint.project_id].append((_instant(message.at), {
                    "kind": MESSAGE, "subject": subject(message.text), "at": message.at, "sprint_id": sprint.sprint_id,
                    "key": _question_key(message.text)}))
    return {pid: _distinct(held)[:LIMIT] for pid, held in found.items()}
