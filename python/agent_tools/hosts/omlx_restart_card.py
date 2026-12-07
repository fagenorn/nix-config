"""The card of a reactive oMLX restart that kept deferring for a day (issue 2280).

`raise_card(repo, text)` raises one card on the forge and returns whether it was raised. The route is
`agent_tools.delivery.decision_card`'s: the open issue by a trusted author with `MARKER` as a whole line (filed when
there is none), one `forge-claim owner-action post --reason decision` child whose question is `text`, which names the
deferral and its reasons, and whose two options are `OPTIONS`, and one stderr line with a False return when the card
could not be raised, so the caller keeps the card and tries again. Nothing acts on the answer.
"""

from collections.abc import Callable

from agent_tools.delivery import decision_card

PROG = "omlx-restart-card"
MARKER = "<!-- agent:omlx-restart-deferred v1 -->"
HOLDER = "omlx-memory-watch/restart-card"
# The .NET post retries after 20 s and 40 s; past this the watcher's 60 s sample must not stay blocked on a hung child.
POST_TIMEOUT_SECONDS = 120
TITLE = "The reactive oMLX restart keeps deferring"
OPTIONS = ["I will restart oMLX myself.", "Leave the restart deferred."]
BODY = (
    f"{MARKER}\n"
    "The memory watch's reactive restart of oMLX has deferred for a day. The question below names the deferral "
    "and its reasons. Nothing acts on the answer: closing this issue, or answering the question, lets the next "
    "day of deferral raise a new card.\n")


def is_marked(body: str) -> bool:
    return decision_card.is_marked(body, MARKER)


def raise_card(repo: str, text: str) -> bool:
    """Raise the card `text` on `repo`'s forge; False (one stderr line) when it could not be raised."""
    return decision_card.raise_decision(
        repo, marker=MARKER, title=TITLE, body=BODY, holder=HOLDER, question=text, options=OPTIONS, prog=PROG,
        timeout=POST_TIMEOUT_SECONDS)


def card_raiser(repo: str | None) -> Callable[[str], bool] | None:
    """`raise_card` for `repo`, None without one (no card is raised)."""
    return None if repo is None else lambda text: raise_card(repo, text)
