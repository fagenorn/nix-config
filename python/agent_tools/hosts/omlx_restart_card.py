"""The card of a reactive oMLX restart that kept deferring for a day (issue 2280).

`raise_card(repo, text)` raises one card on the forge with `gh` (which `agent_tools.system.forge_api` runs) and
returns whether it was raised. It finds an open issue by a trusted author (`cleanup_issue.trusted`) with `MARKER`
as a whole line, as `suite_upkeep` finds its issue, or files one. It then posts a `decision` owner-action marker on
it through `forge_owner_action`'s post path: the question is `text`, which names the deferral and its reasons, and
there are two options. That path re-adopts a live unanswered prompt of the same question, so a retry of the same
card raises no second one. The reason `decision` is reused, so `forge_owner_action.REASONS` is unchanged, and the
console inbox renders the prompt as it renders any decision. Nothing acts on the answer.

The open marked issue is the only forge-side state: closing it, or answering the prompt, lets the next deferral
raise a new card. A forge failure, an untrusted filer or a missing `gh` prints one stderr line and returns False,
so the caller keeps the card and tries again.
"""

import json
import sys
import tempfile
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path

from agent_tools.claims import forge_owner_action
from agent_tools.delivery import cleanup_issue
from agent_tools.system import forge_api

PROG = "omlx-restart-card"
MARKER = "<!-- agent:omlx-restart-deferred v1 -->"
HOLDER = "omlx-memory-watch/restart-card"
TITLE = "The reactive oMLX restart keeps deferring"
OPTIONS = ["I will restart oMLX myself.", "Leave the restart deferred."]
BODY = (
    f"{MARKER}\n"
    "The memory watch's reactive restart of oMLX has deferred for a day. The question below names the deferral "
    "and its reasons. Nothing acts on the answer: closing this issue, or answering the question, lets the next "
    "day of deferral raise a new card.\n")


def is_marked(body: str) -> bool:
    return any(line.rstrip(" \r\t") == MARKER for line in body.splitlines())


def _issue(repo: str) -> int:
    """The number of the open marked issue, filed when there is none."""
    github = cleanup_issue.GitHubTracker(repo)
    numbers = sorted(issue.number for issue in github.open_issues() if is_marked(issue.body))
    if numbers:
        return numbers[0]
    if not github.trusted_writer():
        raise cleanup_issue.Refusal("the filer is not a trusted author: its issue would be invisible to the next card")
    return github.create(TITLE, BODY)


def raise_card(repo: str, text: str) -> bool:
    """Raise the card `text` on `repo`'s forge; False (one stderr line) when it could not be raised."""
    try:
        number = _issue(repo)
        with tempfile.TemporaryDirectory() as directory:
            questions = Path(directory) / "questions.json"
            questions.write_text(json.dumps([{"question": text, "options": OPTIONS}]), encoding="utf-8")
            code, found = forge_owner_action.run(Namespace(
                action="post", repo=repo, issue=number, reason="decision", holder=HOLDER,
                questions_file=str(questions), items_file=None, clears=None))
    except (cleanup_issue.Refusal, forge_api.ForgeError, OSError) as error:
        print(f"{PROG}: the card was not raised ({error})", file=sys.stderr)
        return False
    if code != 0:
        print(f"{PROG}: the card was not raised ({found.get('detail')})", file=sys.stderr)
        return False
    return True


def card_raiser(repo: str | None) -> Callable[[str], bool] | None:
    """`raise_card` for `repo`, None without one (no card is raised)."""
    return None if repo is None else lambda text: raise_card(repo, text)
