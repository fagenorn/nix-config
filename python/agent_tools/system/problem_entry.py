"""`problem_entry`: the one check of a reported problem, shared by the console and the step engine (#2489).

A problem is `{kind, what, evidence}`: `kind` one of `KINDS`; `what` one non-blank line of at most `MAX_WHAT` characters
(its whitespace collapsed to single spaces); `evidence` a non-blank string of at most `MAX_EVIDENCE` characters
(stripped). Neither holds an unpaired surrogate (SQLite cannot store it), and `what`, which every manager's inbox prints,
holds no control character (an ESC would rewrite the terminal). `checked` returns the entry as stored, or raises a `ValueError` carrying the reason. It lives in the shared
`system` package because both `console.problems` (the store) and `delivery.step_problems` (a step's reply) apply it, and
an area may not import another area (ADR-console-139).
"""

import unicodedata

KINDS = ("environment", "tool", "task", "credential")
MAX_WHAT = 200
MAX_EVIDENCE = 2000


def checked(problem: object) -> dict:
    """The problem as stored, `{kind, what, evidence}`; `ValueError` with the reason for one that is not valid."""
    if not isinstance(problem, dict) or set(problem) != {"kind", "what", "evidence"}:
        raise ValueError("a problem is an object of kind, what and evidence")
    kind, what, evidence = problem["kind"], problem["what"], problem["evidence"]
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if any(isinstance(text, str) and _unpaired(text) for text in (what, evidence)):
        raise ValueError("what and evidence must hold no unpaired surrogate")
    if not isinstance(what, str) or not what.strip() or len(what.strip().splitlines()) != 1:
        raise ValueError("what must be one non-blank line")
    what = " ".join(what.split())
    if any(unicodedata.category(c) == "Cc" for c in what):
        raise ValueError("what must hold no control character")
    if len(what) > MAX_WHAT:
        raise ValueError(f"what is at most {MAX_WHAT} characters")
    if not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("evidence must be a non-blank string")
    evidence = evidence.strip()
    if len(evidence) > MAX_EVIDENCE:
        raise ValueError(f"evidence is at most {MAX_EVIDENCE} characters")
    return {"kind": kind, "what": what, "evidence": evidence}


def _unpaired(text: str) -> bool:
    """Whether `text` holds a lone surrogate, a character UTF-8 cannot encode."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False
