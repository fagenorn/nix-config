"""Finding constants the review-round tests share (a helper module, not a test module).

`F`, `G` and `H` are blocking findings with a file and a failing input; `ROUND_FINDING` and `ROUND_INPUTS` are
the one earlier round the shipped-procedure edge walk replays with.
"""

from __future__ import annotations

F = {"severity": "important", "file": "fixture/first.py:1", "failing_input": "first('')",
     "summary": "the first defect", "kind": "other"}
G = {"severity": "important", "file": "fixture/second.py:1", "failing_input": "second('')",
     "summary": "the second defect", "kind": "other"}
H = {"severity": "critical", "file": "fixture/third.py:1", "failing_input": "third('')",
     "summary": "the third defect", "kind": "other"}

ROUND_FINDING = G
ROUND_INPUTS = {"rounds": [{"round": 1, "findings": [ROUND_FINDING]}], "answers": []}
# The re-review alternatives of the edge walk: a new finding (the round stop) and one restating the round's
ROUND_REPLIES = ({"findings": [ROUND_FINDING]}, {"findings": [dict(ROUND_FINDING, restates="round-1:1")]})
