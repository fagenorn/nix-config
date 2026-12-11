"""`card_parts`: what a card says it is, why it is the owner's, the steps and what follows (#1798, ADR-console-113).

A pure module with no I/O. Every brief, question (a look card is a question with a `look`) and permission
entry carries `card_parts`, a list of `{"part", "text"}` in the fixed order `PARTS` (`what`, `why`, `steps`,
`after`), and `steps_missing`. Each `text` starts with the part's label (`LABELS`).

`question_parts(question, title)`, `brief_parts(sprint)` and `permission_parts(prompt, title)` return
`{"card_parts": [...], "steps_missing": bool}`. A part the manager wrote (a question's `what`, `why_you`,
`steps` and `after`) wins; otherwise the console fills what it knows itself, and a part nobody gave is left
out:

- a brief gets all four;
- a look card gets what, why you, steps and after (the change merges once the owner approves this version); a look
  that repeats an earlier ask (`look.repeat`, issue 2546) fills its what with `ASKED_AGAIN`, "Asked again: you approved
  head <the first seven characters of the approved head>; <why>", in place of the generic line;
- an action card gets its after (only the approve option with no words runs the one command);
- an `owner_only` question gets its why;
- any other question gets its after only (the answer goes to the sprint's manager);
- a permission card gets all four.

An account-out card (issue 2400, `account_out_parts`) gets all four, by the step it names: `move` or `signout` (a manager the console moves itself gets no card, #2418). Its why says
the step is optional, and its after says the sprint resumes by itself when the account resets.

A card with no steps gets the steps line `NO_STEPS` (its text under the label `Your steps: `) and
`steps_missing` true.

`lacking(row)` takes a checked question row (the dict `sprints.checked_round` returns) and returns the parts its card
lacks, as the names `steps`, `what`, `why_you` in that order (`after` is never lacking: the console always fills it). It
uses the same written-or-filled rule as `question_parts`, which shares it, so a look card never lacks steps, and
`service` names a question in its answer to a round (`no_steps`) only when `steps` is among them. The permission card's wait is `manager.PROMPT_HOLD_SECONDS`, never a number restated here.

`fitting(questions)` returns how many leading questions of a round one `sprint ask` request takes (#2343): the longest
prefix whose whole request, as `sprint ask` sends it (a 16-character sprint id and a 43-character secret around the
round: `ASK_ENVELOPE`), is within `MAX_ASK_BYTES`, and one at least when there is one, so a round adding `steps` to a
question never grows past what the console takes and a question that fits is never left out.

Imports. This module imports only `console.manager` and `console.sprints`.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Mapping

from agent_tools.console import manager
from agent_tools.console.sprints import Question, SprintState, sprint_title

PARTS = ("what", "why", "steps", "after")
LABELS = {"what": "What this is: ", "why": "Why you: ", "steps": "Your steps: ", "after": "After you answer: "}
NO_STEPS = "No steps given: ask the manager"
LACKING = (("steps", "steps"), ("what", "what"), ("why", "why_you"))  # a part and its name in `lacking`, in order
LACKS = tuple(["steps", *rest] for n in range(len(LACKING)) for rest in itertools.combinations(
    [name for _, name in LACKING[1:]], n))  # every `lacking` answer that names `steps`: what `sprint ask` takes
MAX_ASK_BYTES = 65536  # what `POST /api/ask` takes: `service.MAX_ASK_BYTES`
ASK_ENVELOPE = {"sprint_id": "0" * 16, "secret": "0" * 43}  # a sprint id (`token_hex(8)`) and a secret (`token_urlsafe(32)`)

BRIEF = {
    "what": "The plan for {title}",
    "why": "You approve a plan before the manager starts any work",
    "steps": "Read the brief, then approve it or ask for changes",
    "after": "Approve and the manager cuts the work into issues and starts it; ask for changes and it revises the brief first",
}
LOOK = {
    "what": "A change that has to be looked at before it merges",
    "why": "Only you can judge how it looks",
    "steps": "Compare the before and after, then approve this version, approve with one fix, or ask for changes",
    "after": "The change merges once you approve this version",
}
ASKED_AGAIN = "Asked again: you approved head {head}; {why}"
ACTION_AFTER = "Only the approve option with no words beside it lets the manager run the one command, once; any other answer does not"
OWNER_ONLY_WHY = "The manager marked this for you alone"
ANSWER_AFTER = "Your answer goes to the manager of the sprint"
PERMISSION = {
    "what": "The command the manager of {title} wants to run",
    "why": "The session runs it only with your yes",
    "steps": "Read the command and what it is for, then allow it once or refuse it",
    "after": "Allow runs the command once; refuse tells the manager no, and so does no answer within {minutes} minutes",
}

ACCOUNT_OUT = {
    "what": "The manager of {title} waits for its account's allowance to reset, and another account has room",
    "why": "Optional: you can leave it, and the step below only gets the sprint going sooner",
    "steps": {
        "move": "Press Move to another account: the manager goes on under an account that has room",
        "signout": ("Sign out {profile}, the account {owner} added: the manager then moves to an account that has room, "
                    "and {owner} has to sign in again to use it"),
    },
    "after": {
        True: "If you do nothing, the sprint resumes by itself when its account resets, at the time shown",
        False: "If you do nothing, the sprint resumes by itself when its account resets, which is not known yet",
    },
}


def _result(given: Mapping[str, str | None]) -> dict:
    """The entry members for the parts that have a text, in `PARTS` order, with the missing-steps line."""
    parts = {part: text for part, text in given.items() if text}
    missing = "steps" not in parts
    if missing:
        parts["steps"] = NO_STEPS
    return {"card_parts": [{"part": part, "text": LABELS[part] + parts[part]} for part in PARTS if part in parts],
            "steps_missing": missing}


def _question_texts(look: bool, action: bool, owner_only: bool, written: Mapping[str, str | None],
                    repeat: tuple[str, str] | None = None) -> dict[str, str]:
    """The texts a question card has, by part: the manager's own, else what the console fills itself.

    The one written-or-filled rule, shared by `question_parts` (a stored `Question`) and `lacking` (a checked row)."""
    if look:
        known = dict(LOOK)
        if repeat is not None:
            known["what"] = ASKED_AGAIN.format(head=repeat[0][:7], why=repeat[1])
    elif action:
        known = {"after": ACTION_AFTER}
    else:
        known = {"after": ANSWER_AFTER}
    if owner_only and "why" not in known:
        known["why"] = OWNER_ONLY_WHY
    return {part: text for part in PARTS if (text := written.get(part) or known.get(part))}


def question_parts(question: Question, title: str) -> dict:
    """The parts of a question card: the manager's own, else what the console knows (see the module docstring)."""
    written = {"what": question.what, "why": question.why_you, "steps": question.steps, "after": question.after}
    return _result(_question_texts(question.look is not None, question.action is not None,
                                   question.owner_only, written, None if question.look is None else question.look.repeat))


def start_steps(credential: bool, options: list[str]) -> str:
    """The steps of an engine start question (#2343): put the key in place and pick `options[0]` for a credential,
    else do what is needed and pick `options[0]`, or pick `options[1]` and write the answer."""
    if credential:
        return f'1. Put the key in place as the context says\n2. Pick "{options[0]}"'
    return (f'1. Do what the context says is needed\n2. Pick "{options[0]}", '
            f'or pick "{options[1]}" and write the answer')


def fitting(questions: list[dict]) -> int:
    """How many leading `questions` go in one `sprint ask` request: all whose whole request fits `MAX_ASK_BYTES`."""
    count = len(questions)
    while count > 1 and len(json.dumps({**ASK_ENVELOPE, "round": {"questions": questions[:count]}}).encode()) > MAX_ASK_BYTES:
        count -= 1
    return count


def lacking(row: Mapping) -> tuple[str, ...]:
    """The parts the card of a checked question row lacks (`steps`, `what`, `why_you`), empty when it lacks none."""
    repeat = row.get("look", {}).get("repeat")
    texts = _question_texts("look" in row, row.get("action") is not None, bool(row.get("owner_only")),
                            {"what": row.get("what"), "why": row.get("why_you"),
                             "steps": row.get("steps"), "after": row.get("after")},
                            None if repeat is None else (repeat["from"], repeat["why"]))
    return tuple(name for part, name in LACKING if part not in texts)


def no_steps(questions: Iterable[Mapping]) -> list[dict]:
    """The `no_steps` answer of a round (#2343): `{"index", "lacks"}` of each checked row whose card lacks steps.

    `index` is the row's 0-based place in the round and `lacks` its `lacking` names; empty when every card has steps."""
    return [{"index": n, "lacks": list(lacks)} for n, row in enumerate(questions)
            if "steps" in (lacks := lacking(row))]


def brief_parts(sprint: SprintState) -> dict:
    """The four parts of a brief card."""
    return _result({part: text.format(title=sprint_title(sprint)) for part, text in BRIEF.items()})


def permission_parts(prompt: object, title: str) -> dict:
    """The four parts of a permission card; `prompt` is the held prompt the card is for."""
    minutes = manager.PROMPT_HOLD_SECONDS // 60
    return _result({part: text.format(title=title, minutes=minutes) for part, text in PERMISSION.items()})


def account_out_parts(title: str, action: str, profile: str | None, owner: str | None, until: str | None) -> dict:
    """The four parts of an account-out card (issue 2400): `action` is the step it names (`move` or `signout`), `profile` the manager's account and `owner` the colleague who added it; `until` is the reset time, None
    when unknown."""
    return _result({"what": ACCOUNT_OUT["what"].format(title=title), "why": ACCOUNT_OUT["why"],
                    "steps": ACCOUNT_OUT["steps"][action].format(profile=profile, owner=owner),
                    "after": ACCOUNT_OUT["after"][until is not None]})
