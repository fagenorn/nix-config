"""The planner, design-review and implementer replies the stubbed `deliver --plan outline` scenarios script."""

from __future__ import annotations

import copy

PLAN_FIELDS = {"decided_in": "the fixture module", "extends": "none", "expensive_reason": ""}
SLICE_ONE = {"n": 1, "change": "Add greet() to the fixture module", "files": ["fixture/greet.py"],
             "test": "checks/check_greet.py", "assertion": "greet() returns the greeting",
             "carries": "", **PLAN_FIELDS}
SLICE_TWO = {"n": 2, "change": "SECOND SLICE CHANGE", "files": ["fixture/farewell.py"],
             "test": "checks/check_greet.py", "assertion": "farewell() returns the farewell",
             "carries": "", **PLAN_FIELDS}
SLICE_THREE = {"n": 3, "change": "THIRD SLICE CHANGE", "files": ["fixture/greet.py"],
               "test": "checks/check_greet.py", "assertion": "greet() returns the greeting twice", "carries": "", **PLAN_FIELDS}
CRITERION = {"id": "AC1", "text": "greet() returns the greeting", "kind": "code", "slice": 1}
OUTLINE = {"status": "planned", "approach": "Add greet() to the fixture module.",
           "rejected": "Rewrite the module around a class.", "slices": [SLICE_ONE], "criteria": [CRITERION],
           "risks": [], "questions": []}
TWO_SLICES = dict(OUTLINE, slices=[SLICE_ONE, SLICE_TWO])
SHARING_A_FILE = dict(OUTLINE, slices=[SLICE_ONE, dict(SLICE_TWO, files=["fixture/greet.py"])])
NAMING_A_DEPENDENCY = dict(OUTLINE, slices=[SLICE_ONE, dict(SLICE_TWO, depends=[1])])
TWO_LANES = dict(OUTLINE, slices=[SLICE_ONE, SLICE_TWO, SLICE_THREE])  # slice 3 shares slice 1's file: lanes {1, 3} and {2}
UNMAPPED = dict(OUTLINE, criteria=[dict(CRITERION, slice=9)])
UNPROVEN = dict(OUTLINE, slices=[dict(SLICE_ONE, test="")])
STATEFUL_CHANGE = "Cache the last greeting in fixture/cache.json between runs"
UNSTATED = dict(OUTLINE, slices=[dict(SLICE_ONE, change=STATEFUL_CHANGE, carries="")])
CARRIES = "fixture/cache.json keeps the last greeting between runs; deleted when the greeting text changes"
STATED = dict(OUTLINE, slices=[dict(SLICE_ONE, change=STATEFUL_CHANGE, carries=CARRIES)])
UNTESTED = dict(OUTLINE, slices=[{key: value for key, value in SLICE_ONE.items() if key != "extends"}])
NO_CARRIES = dict(OUTLINE, slices=[{key: value for key, value in SLICE_ONE.items() if key != "carries"}])

FINDING = {"severity": "important", "file": "slice 1", "failing_input": "the proving test passes without the change",
           "summary": "slice 1's test cannot fail", "kind": "weak-test"}
DESIGN_PASS = {"verdict": "pass", "findings": []}
DESIGN_FINDINGS = {"verdict": "findings", "findings": [FINDING]}
CARRIES_FINDING = {"severity": "important", "file": "slice 1",
                   "failing_input": "the slice's change persists a cache between runs and its carries is empty",
                   "summary": "slice 1 carries state but states none", "kind": "missing-test"}
CARRIES_FINDINGS = {"verdict": "findings", "findings": [CARRIES_FINDING]}

READS = ["<worktree>/fixture/greet.py", "<worktree>/README.md"]
TWO_CRITERIA_BODY = ("Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n\n"
                     "## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n"
                     "- [ ] [code] farewell() returns the farewell\n")

HOLDS = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


def holding(entry: dict, holds: str = HOLDS) -> dict:
    """`entry` (a reply, or a stub `{"reply": ...}` entry) with the `holds` a slice build's reply requires."""
    shaped = copy.deepcopy(entry) if "reply" in entry else {"reply": copy.deepcopy(entry)}
    shaped["reply"]["holds"] = holds
    return shaped


def lane_building(reply: dict, path: str, text: str, sleep: float = 0) -> dict:
    """An implementer entry that commits `text` to `path` in the worktree its session runs in, and reports the commit
    it made as the one that holds its change; `sleep` keeps the session open that many seconds first."""
    entry = {"reply": {**reply, "holds": "@commit"}, "commit": {"path": path, "text": text, "worktree": "cwd"}}
    return {**entry, "sleep": sleep} if sleep else entry


def with_reads(entry: dict, worktree) -> dict:
    """`entry` (a reply, or a stub `{"reply": ...}` entry) with the planner reads of `READS` in `worktree`."""
    shaped = copy.deepcopy(entry) if "reply" in entry else {"reply": copy.deepcopy(entry)}
    shaped["reads"] = [path.replace("<worktree>", str(worktree)) for path in READS]
    return shaped
