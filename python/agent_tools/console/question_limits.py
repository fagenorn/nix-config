"""The rate limits on a person's project questions (#2625, ADR-console-130).

Why. A question starts a Claude session that costs money, so one person may have one question running, at most
`HOUR_QUESTIONS` questions and `HOUR_DEEP` deeper ones (Dig deeper) in the trailing hour. The limits are
recomputed from the folded asked rows on each ask, so a restart cannot reset them.

`rate_refusal(questions, running, by, now, deep)` is pure. `questions` is every project's folded
`AskedQuestion`s, `running` the ids whose session still runs, `by` the asker's login (None for the owner),
`now` an aware datetime and `deep` whether the new question is a deeper one. It returns the refusal text, or
None when the question may start. A person is the owner (`by` None) or one guest login. The checks run in
this order: a person's running question, their `HOUR_QUESTIONS`-th question in the trailing hour already
asked, their `HOUR_DEEP` deeper ones already asked (only for a deeper question). Each text names, in this
computer's time, when the next question is allowed: for a running question the latest time its session ends
(its asked time plus the session's own time limit), for an hourly limit an hour after the oldest question
counted. A row whose `asked_at` is not a timestamp with an offset is not counted.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

from agent_tools.console import project_question

HOUR = timedelta(hours=1)
HOUR_QUESTIONS = 20
HOUR_DEEP = 3

RUNNING_TEXT = "a question of yours is still running; the next may be asked by {when}"
HOUR_TEXT = "at most {limit} questions an hour; the next is allowed at {when}"
DEEP_TEXT = "at most {limit} Dig deeper an hour; the next is allowed at {when}"


def _asked(question: project_question.AskedQuestion) -> datetime | None:
    try:
        moment = datetime.fromisoformat(question.asked_at)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _clock(moment: datetime) -> str:
    return moment.astimezone().strftime("%H:%M")


def rate_refusal(questions: Iterable[project_question.AskedQuestion], running: Iterable[str],
                 by: str | None, now: datetime, deep: bool) -> str | None:
    """The refusal text of a new question by `by` at `now`, or None; see the module docstring."""
    held = set(running)
    mine = [(moment, question) for question in questions
            if question.by == by and (moment := _asked(question)) is not None]
    live = [moment + timedelta(seconds=(project_question.DEEP_TIMEOUT_SECONDS if question.deep
                                         else project_question.TIMEOUT_SECONDS))
            for moment, question in mine if question.question_id in held]
    if live:
        return RUNNING_TEXT.format(when=_clock(max(live)))
    recent = sorted((moment, question) for moment, question in mine
                    if now - HOUR < moment <= now)
    if len(recent) >= HOUR_QUESTIONS:
        return HOUR_TEXT.format(limit=HOUR_QUESTIONS, when=_clock(recent[-HOUR_QUESTIONS][0] + HOUR))
    deeper = [moment for moment, question in recent if question.deep]
    if deep and len(deeper) >= HOUR_DEEP:
        return DEEP_TEXT.format(limit=HOUR_DEEP, when=_clock(deeper[-HOUR_DEEP] + HOUR))
    return None
