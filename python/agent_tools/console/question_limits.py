"""The rate limits on a person's project questions (#2625, ADR-console-136).

Why. A question starts a Claude session that costs money, so one person may have one question running, at most
`HOUR_QUESTIONS` questions and `HOUR_DEEP` deeper ones (Dig deeper) in the trailing hour. The limits are
recomputed from the folded asked rows on each ask, so a restart cannot reset them.

`rate_refusal(questions, running, by, now, deep, zone=None)` is pure. `questions` is every project's folded
`AskedQuestion`s, `running` the ids whose session still runs, `by` the asker's login (None for the owner),
`now` an aware datetime, `deep` whether the new question is a deeper one and `zone` the zone the times are told in (the budget's `question_zone`; None: this computer's). It returns the refusal text, or
None when the question may start. A person is the owner (`by` None) or one guest login. The checks run in
this order: a person's running question, their `HOUR_QUESTIONS`-th question in the trailing hour already
asked, their `HOUR_DEEP` deeper ones already asked (only for a deeper question). Each text names, in `zone` (this
computer's time by default), when the next question is allowed: for a running question the latest time its session ends
(its asked time plus the session's own time limit), for an hourly limit an hour after the oldest question
counted. A row whose `asked_at` is not a timestamp with an offset is not counted.

The money ceiling (#2625, ADR-console-136). `budget_refusal(questions, spend_view, by, now, zone)` takes every
asked row whose `asked_at` falls on `now`'s date in `zone` (None: this computer's own zone, so the day starts at
its local midnight, not the UTC key's) and counts the dollars of the row's `session_id` summed over every day of
the spend view's `session` dimension: a question has one session (ADR-console-062) that ends within its time
limit, so the view's UTC day keys never cut the day. The sums, rounded to cents, are per asker (`by`, None for
the owner) and over every asker, a deeper question included. It returns `OVER_PERSON_TEXT` when the asker's sum
is at or past `BUDGET_PERSON` dollars, else `OVER_ALL_TEXT` when the all-askers sum is at or past `BUDGET_ALL` (a guest's refusal is `OVER_ALL_GUEST_TEXT`: the limit and the reset, never the owner-only sum),
else None (also None without a spend view, or for a row without a session; `unjudged_refusal` covers the view's absence: a view that does not exist yet holds no dollars of a session begun before this process started, so such a question today is `UNREAD_TEXT` until the first read lands). The refusal holds until local
midnight. The service refuses with `UNREAD_TEXT` while a question session has ended since the read behind the view began
(an end asks for a new read, and one that finds a read running is owed one: that read runs once more as it finishes), so a view older than the last question's end never judges the ceiling; with no view at all, the same holds from the first session that ended in this process until a first read lands (`_question_spend_unread`). `budget_figures` is the same two sums for the owner against both limits, the spend wire's
`questions_budget` member: `{"mine", "mine_limit", "all", "all_limit"}`. Nothing is stored: the figures come
from the spend view the console already polls and the asked rows already kept.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping
from datetime import datetime, time, timedelta, tzinfo

from agent_tools.console import account_remove, project_question

HOUR = timedelta(hours=1)
HOUR_QUESTIONS = 20
HOUR_DEEP = 3
BUDGET_PERSON = 3
BUDGET_ALL = 10

RUNNING_TEXT = "a question of yours is still running; the next may be asked by {when}"
HOUR_TEXT = "at most {limit} questions an hour; the next is allowed at {when}"
OVER_PERSON_TEXT = ("your questions cost ${spent:.2f} today, at the ${limit} a day; "
                    "the next is allowed after midnight, this computer's time")
OVER_ALL_TEXT = ("all questions cost ${spent:.2f} today, at the ${limit} a day for everyone; "
                 "the next is allowed after midnight, this computer's time")
OVER_ALL_GUEST_TEXT = ("questions are at the ${limit} a day for everyone; "
                       "the next is allowed after midnight, this computer's time")
UNREAD_TEXT = "the cost of the last question could not be counted just now; try again in a minute"
DEEP_TEXT = "at most {limit} Dig deeper an hour; the next is allowed at {when}"


def _asked(question: project_question.AskedQuestion) -> datetime | None:
    try:
        moment = datetime.fromisoformat(question.asked_at)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _clock(moment: datetime, zone: tzinfo | None) -> str:
    return moment.astimezone(zone).strftime("%H:%M")


def rate_refusal(questions: Iterable[project_question.AskedQuestion], running: Iterable[str],
                 by: str | None, now: datetime, deep: bool, zone: tzinfo | None = None) -> str | None:
    """The refusal text of a new question by `by` at `now`, or None; see the module docstring."""
    held = set(running)
    mine = [(moment, question) for question in questions
            if question.by == by and (moment := _asked(question)) is not None]
    live = [moment + timedelta(seconds=(project_question.DEEP_TIMEOUT_SECONDS if question.deep
                                         else project_question.TIMEOUT_SECONDS))
            for moment, question in mine if question.question_id in held]
    if live:
        return RUNNING_TEXT.format(when=_clock(max(live), zone))
    recent = sorted(((moment, question) for moment, question in mine if now - HOUR < moment <= now),
                    key=lambda found: found[0])
    if len(recent) >= HOUR_QUESTIONS:
        return HOUR_TEXT.format(limit=HOUR_QUESTIONS, when=_clock(recent[-HOUR_QUESTIONS][0] + HOUR, zone))
    deeper = [moment for moment, question in recent if question.deep]
    if deep and len(deeper) >= HOUR_DEEP:
        return DEEP_TEXT.format(limit=HOUR_DEEP, when=_clock(deeper[-HOUR_DEEP] + HOUR, zone))
    return None


def _session_dollars(spend_view: Mapping | None) -> dict[str, float]:
    """The dollars of each session summed over every day of the spend view's `session` dimension."""
    found: dict[str, float] = {}
    for day in (spend_view or {}).get("days", ()):
        for session, tokens in day.get("session", {}).items():
            found[session] = found.get(session, 0.0) + tokens.get("dollars", 0.0)
    return found


def _spent_today(questions: Iterable[project_question.AskedQuestion], spend_view: Mapping | None,
                 now: datetime, zone: tzinfo | None) -> tuple[dict[str | None, float], float]:
    """The dollars of today's questions (their local date) per asker, and over every asker."""
    dollars = _session_dollars(spend_view)
    today = now.astimezone(zone).date()
    per: dict[str | None, float] = {}
    for question in questions:
        moment = _asked(question)
        if moment is None or moment.astimezone(zone).date() != today or question.session_id is None:
            continue
        per[question.by] = per.get(question.by, 0.0) + dollars.get(question.session_id, 0.0)
    return per, round(sum(per.values()), 2)


def budget_refusal(questions: Iterable[project_question.AskedQuestion], spend_view: Mapping | None,
                   by: str | None, now: datetime, zone: tzinfo | None) -> str | None:
    """The over-budget refusal of a new question by `by` at `now`, or None; see the module docstring."""
    if spend_view is None:
        return None
    per, everyone = _spent_today(questions, spend_view, now, zone)
    mine = round(per.get(by, 0.0), 2)
    if mine >= BUDGET_PERSON:
        return OVER_PERSON_TEXT.format(spent=mine, limit=BUDGET_PERSON)
    if everyone >= BUDGET_ALL:
        if by is not None:  # what everyone spent is the owner's to read (ADR-console-086): a guest is told the limit and the reset
            return OVER_ALL_GUEST_TEXT.format(limit=BUDGET_ALL)
        return OVER_ALL_TEXT.format(spent=everyone, limit=BUDGET_ALL)
    return None


def _never_started(question: project_question.AskedQuestion) -> bool:
    """Whether the console failed the question before any session started, so it has no dollars to wait for."""
    reason = question.reason or ""
    return question.state == project_question.FAILED and (
        reason == project_question.CHECKOUT_MOVED
        or reason.startswith(project_question.CONTRACT_UNREADABLE.partition("{")[0])
        or reason.startswith(project_question.RECORDS_FAILED.partition("{")[0])
        or (reason.startswith("the account ") and reason.endswith(" was removed before the session started"))
        or reason.endswith(account_remove.removing("")))


def unjudged_refusal(questions: Iterable[project_question.AskedQuestion], spend_view: Mapping | None,
                     now: datetime, zone: tzinfo | None, born_at: datetime) -> str | None:
    """`UNREAD_TEXT` when no spend view exists and a session of today's questions began before this process did, else None.

    Such a session's dollars are unknown until a first read lands, so a person already over budget could start another
    session in that window; with no earlier question today there is nothing to be over. A question the console failed
    before it started a session (`_never_started`) cost nothing and holds no one.
    """
    if spend_view is not None:
        return None
    today = now.astimezone(zone).date()
    for question in questions:
        moment = _asked(question)
        if (moment is not None and question.session_id is not None
                and moment < born_at and moment.astimezone(zone).date() == today
                and not _never_started(question)):
            return UNREAD_TEXT
    return None


def budget_figures(questions: Iterable[project_question.AskedQuestion], spend_view: Mapping,
                   now: datetime, zone: tzinfo | None) -> dict:
    """Today's question dollars for the owner and for every asker, against both limits."""
    per, everyone = _spent_today(questions, spend_view, now, zone)
    return {"mine": round(per.get(None, 0.0), 2), "mine_limit": BUDGET_PERSON,
            "all": everyone, "all_limit": BUDGET_ALL}


def next_midnight(now: datetime, zone: tzinfo | None) -> datetime:
    """The next midnight in `zone` (None: this computer's) after `now`: the instant `budget_figures`' day ends."""
    following = datetime.combine(now.astimezone(zone).date() + timedelta(days=1), time.min)
    return following.astimezone() if zone is None else following.replace(tzinfo=zone)
