"""The reason a criterion is held after merge (issue 2272, R10 of `acceptance-planning.md`).

`refusals(body)` is, for each refusal of an acceptance criterion of the issue body (read by
`claims.issue_body.acceptance_criteria`) that is not a `before merge:` look marker, one `Refusal(line, text, reason,
detail)` in body order, `line` the 1-based line of the criterion. A criterion can carry both refusals, one entry each:

- `no_hold_reason`: a `[human]` or `[evidence]` criterion whose text names none of the two allowed reasons; `detail`
  names both of them;
- `no_gathering_command`: an `[evidence]` criterion whose measure clause has no `command:` part
  (`issue_body.command_clause` is None); `detail` says an agent must gather the proof by a named command. A command
  id and a prose command both satisfy it: what `verify-pending` does with a prose command is unchanged.

The two allowed reasons are an effect on production, money or a customer that only the live system shows, and a
number with a threshold that only a deploy, an activation or elapsed time shows. The check is a keyword match over
the criterion text, any case, and lives in this one place so the lists can be tuned:

- a production term: `production`, `prod`, `live`, `outage`, `incident`, `uptime`;
- a money term: `money`, `cost`, `bill`, `billing`, `payment`, `price`, `spend`, `invoice`, `revenue`, `refund` or
  a currency amount (a currency sign `$`, `€`, `£`, `¥` followed by a digit, so `$HOME` is not money);
- a customer term: `customer`, `client`, `subscriber`;
- a threshold: a comparator (`under`, `below`, `over`, `above`, `at most`, `at least`, `no more than`,
  `no fewer than`, `less than`, `more than`, `fewer than`, `within`, `<`, `<=`, `>`, `>=`, `≤`, `≥`) followed by
  a number, a currency sign allowed between them and `the next`, `the last` or `the first` too, so R10's
  "over the next N changes" is a threshold.

A `[code]` or `[note]` criterion, a criterion with no kind and a look marker are never refused. The module imports
nothing but `re`, `dataclasses` and `agent_tools.claims.issue_body`."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent_tools.claims import issue_body

NO_HOLD_REASON = "no_hold_reason"
DETAIL = (
    "an after-merge check needs one of two reasons: an effect on production, money or a customer that only the "
    "live system shows, or a number with a threshold that only a deploy, an activation or elapsed time shows; "
    "this criterion names neither"
)
NO_GATHERING_COMMAND = "no_gathering_command"
COMMAND_DETAIL = (
    "an agent must gather the proof of an evidence criterion by a named command: "
    "add `command: <id>` to its measure clause"
)

_TERMS = re.compile(
    r"\b(?:production|prod|live|outages?|incidents?|uptime"
    r"|money|costs?|bills?|billing|payments?|prices?|spend(?:ing)?|invoices?|revenue|refunds?"
    r"|customers?|clients?|subscribers?)\b|[$€£¥]\s*\d",
    re.IGNORECASE,
)
_COMPARATOR = (
    r"(?:\b(?:under|below|over|above|at\s+most|at\s+least|no\s+more\s+than|no\s+fewer\s+than"
    r"|less\s+than|more\s+than|fewer\s+than|within)\b|<=|>=|<|>|≤|≥)"
)
_THRESHOLD = re.compile(_COMPARATOR + r"\s*(?:the\s+(?:next|last|first)\s+)?[$€£¥]?\s*\d", re.IGNORECASE)
_LOOK = re.compile(r"before\s+merge\s*:", re.IGNORECASE)


@dataclass(frozen=True)
class Refusal:
    line: int
    text: str
    reason: str
    detail: str


def refusals(body: str) -> list[Refusal]:
    """The criteria of `body` held after merge for no allowed reason, in body order."""
    found: list[Refusal] = []
    for item in issue_body.acceptance_criteria(body):
        if item.kind not in ("human", "evidence") or _LOOK.match(item.text):
            continue
        if not (_TERMS.search(item.text) or _THRESHOLD.search(item.text)):
            found.append(Refusal(item.line + 1, item.text, NO_HOLD_REASON, DETAIL))
        if item.kind == "evidence" and issue_body.command_clause(item.text) is None:
            found.append(Refusal(item.line + 1, item.text, NO_GATHERING_COMMAND, COMMAND_DETAIL))
    return found
