"""A shipped procedure replayed in this process over prepared outcomes (a helper module, not a test module).

The branch tests of the review and close-out steps (`tests/test_engine_stubbed_review*.py`,
`tests/test_engine_stubbed_close_out*.py`) walk the shipped `direct` and `close-out` procedures with
`engine_core.replay`: the core grades each decide step with the real `GRADERS` itself, and the action it takes next,
with the transitions it took, is what a test reads. `Replayed.replay` records the steps a walk reached on the `STEPS`
coverage of the test's own module: the steps whose transitions it took and the steps it was given an outcome of (a
group's members report outcomes the core folds into the group's own transition).

`DirectWalk` adds the `direct` replies and event builders the review modules share."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_core, holding
from tests.engine_look_support import edges_of, events_of  # noqa: F401 (the replay modules import edges_of from here)
from tests.engine_plan_fixtures import PLAN_TASK
from tests.engine_procedure_copies import PROCEDURES
from tests.test_engine_check import SHIPPED_INPUTS, load

SHA = "a" * 40
FIXED_SHA = "b" * 40
GRADING = [{"id": "AC1", "met": True, "evidence": "checks/check_greet.py:8"}]
CLOSE_OUT_INPUTS = {"holder": "h/41-20261130T000000Z-abcd", "issue": 41, "repo": "o/r", "repo_root": "/r", "root_dir": "/runs/r"}
ARM_OFF = {"verdict": "off", "arm": None, "reason": "r"}  # what `issue-setup review-arm` answers with the one-review switch off
PREFLIGHT = {"branch": "issue-41-add-a-greeting", "worktree_path": "/w", "integration_branch": "main",
             "issue_text": "t", "plan": "", "fail_proof": "builder", "base": "origin/main"}
IMPLEMENTED = {"status": "done", "start_head": SHA, "commit": SHA, "notes": "n", "tests": ["checks/check_greet.py"],
               "acceptance": [{"id": "AC1", "text": "greet() returns the greeting", "kind": "code", "result": "r"}],
               "sensitive": False, "ineligible": False}
FINDING = {"severity": "important", "file": "fixture/farewell.py:2", "failing_input": "farewell('')",
           "summary": "s", "kind": "other"}
LITE_CLEAN = {"verdict": "pass", "findings": [], "acceptance": GRADING, "escalate": False}
FULL_CLEAN = {"verdict": "pass", "findings": [], "acceptance": GRADING}
UNMEASURED = {"verdict": "unmeasured", "measured": False, "reason": "no tests declaration", "tests": [], "passing": []}
REREVIEW_CLEAN = {"verdict": "pass", "findings": []}
BRIEF_FILLED = {"verdict": "filled", "diff": f"git diff {SHA}..{FIXED_SHA}", "start_head": SHA, "commit": FIXED_SHA,
                "detail": "d"}
MARKED = {"verdict": "read", "began_from": SHA}
INDEPENDENT = {"verdict": "pass", "findings": []}
NO_INDEPENDENT = {"verdict": "none", "findings": []}


def reported(step: str, outcome: str, result: dict | None = None) -> list[dict]:
    """An `entered` event and the `outcome` event of `step`, the result stored when one is given."""
    return events_of(((step, outcome) if result is None else (step, outcome, result),))


# what `landing answer-place` reports when no answer stands: the build children's step after the preflight reads it as read
UNANSWERED = {"verdict": "placed", "worktree_path": "/w", "branch": "b", "integration_branch": "main", "head": SHA,
              "base": SHA, "read": True}


def placed(read: bool = True) -> list[dict]:
    """The placement every replay of `direct` or `outline-build` reaches right after its preflight: `answer-pending`
    grades `stop` for the default `read` and the walk goes on at the build."""
    return reported("answer-located", "placed", {**UNANSWERED, "read": read})


def preflighted(result: dict) -> list[dict]:
    """The preflight reporting `result` and the default placement that follows it."""
    return reported("preflight", "clear", result) + placed()


def fixed(commit: str = FIXED_SHA, **members) -> dict:
    """A fix reply that reports `commit` made on top of `SHA`."""
    return {"status": "done", "start_head": SHA, "commit": commit, "notes": "n", "tests": [], "declines": [],
            **members}


class Replayed(unittest.TestCase):
    """A case that selects itself on the coverage of its own module and records the steps its replays reach."""

    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of the test's own module
        sys.modules[type(self).__module__].STEPS.select(self.id())
        return super().run(result)

    def replay(self, procedure: str, inputs: dict, *events: list[dict], procedures=PROCEDURES) -> engine_core.Replay:
        flat = [event for part in events for event in part]
        replay = engine_core.replay(load(procedures, procedure), inputs, flat)
        reached = {taken.step for taken in replay.transitions} | {e["step"] for e in flat if e["type"] == "outcome"}
        coverage = sys.modules[type(self).__module__].STEPS
        self.addCleanup(lambda: coverage.record({(procedure, step) for step in reached}))
        return replay

    @staticmethod
    def ended(end: str, **returned) -> dict:
        """What a `call` step reports for one child that ended `end`."""
        return {"items": [{"end": end}], **returned}

    @classmethod
    def events_to_direct_lane(cls, synced: bool = True, arm: str | None = "off") -> list[dict]:
        """The events of the shipped `deliver` procedure from its start through the planning (and, with `synced`, the
        sync of a run that is not stacked) and the `review-arm` step, which answers `arm` (none: the walk stops before
        it, issue 2485), to the `direct-lane` call."""
        walked = [("start", "done", cls.ended("done", merged_refs=[], branch=BRANCH, worktree_path="/w")),
                  ("issue", "read", {"body": "t", "marked": False, "lane_paths": {}}),
                  ("plan-preflight", "clear", {"issue_text": "t", "worktree_path": "/w", "branch": BRANCH,
                                               "integration_branch": "main", "routed": [], "route_detail": ""}),
                  ("plan", "planned", {"task_numbers": [1], "tasks": [PLAN_TASK]}), ("plan-read", "read", {"text": "p", "digest": "d"}),
                  ("plan-review", "pass", {"verdict": "pass", "findings": []}), ("plan-note", "posted"),
                  *([("stack-sync-build", "free", {"verdict": "free"})] if synced else []),
                  *([("review-arm", arm, {**ARM_OFF, "verdict": arm})] if synced and arm else [])]
        return [event for step in walked for event in reported(*step)]

    def deliver_through_direct_lane(self, child: engine_core.Replay) -> engine_core.Replay:
        """The shipped `deliver` procedure replayed to its `direct-lane` call, over the stop the `child` replay of the
        `direct` procedure ended on as that call's end."""
        end = child.action.name
        return self.replay("deliver", CLOSE_OUT_INPUTS, self.events_to_direct_lane(),
                           reported("direct-lane", end, self.ended(end)))


class DirectWalk(Replayed):
    def direct(self, *events: list[dict], rounds=(), procedures=PROCEDURES) -> engine_core.Replay:
        """The shipped `direct` procedure replayed over `events`, with the earlier `rounds` of the run."""
        return self.replay("direct", {**SHIPPED_INPUTS, "rounds": list(rounds), "answers": []}, *events,
                           procedures=procedures)

    @staticmethod
    def built(**members) -> list[dict]:
        """The preflight and the default placement (no answer to apply), the implementer's reply (`members` overriding
        the reply's) and the proof of a project that declares no tests."""
        return (preflighted(PREFLIGHT) + reported("implement", "done", {**IMPLEMENTED, **members})
                + reported("prove", "unmeasured", UNMEASURED))

    @staticmethod
    def group(name: str, review: dict, independent: dict | None) -> list[dict]:
        """One visit of the review group `name` (`lite` or `full`): the review, the independent review and the early
        checks of the same change, after the publish call that precedes the group. A revisit after an unusable review
        asks the review alone (the publish and the checks do not run again), so it passes no `independent`."""
        events = [] if independent is None else DirectWalk.published(name)
        events += [{"type": "entered", "step": f"{name}-group"}] + reported(f"{name}-review", review["verdict"], review)
        if independent is not None:
            events += (reported(f"{name}-independent", independent["verdict"], independent)
                       + reported(f"{name}-checks", "passed", {"verdict": "passed"}))
        return events

    @staticmethod
    def published(name: str) -> list[dict]:
        """The `publish` call that pushes the branch and opens the draft pull request before the review group."""
        return reported(f"{name}-publish", "done", Replayed.ended("done"))

    @staticmethod
    def repushed(name: str) -> list[dict]:
        """The `publish` call that pushes the `name` route's fix to the draft pull request, the proof of the fixed head
        (a project that declares no tests) and the check of its re-review brief, before its re-review."""
        return (reported(f"{name}-repush", "done", Replayed.ended("done"))
                + reported(f"{name}-reprove", "unmeasured", UNMEASURED)
                + reported(f"{name}-brief", "filled", BRIEF_FILLED))

    @staticmethod
    def marked(name: str) -> list[dict]:
        """The head of the branch the `name` route records before its fix starts."""
        return reported(f"{name}-mark", "read", MARKED)

    @classmethod
    def lite_group(cls, review: dict, independent: dict | None = INDEPENDENT) -> list[dict]:
        return cls.group("lite", review, independent)

    @classmethod
    def full_group(cls, review: dict, independent: dict | None = INDEPENDENT) -> list[dict]:
        return cls.group("full", review, independent)

    @staticmethod
    def sessions(replay: engine_core.Replay) -> list[str]:
        """The steps of the sessions a replay's next action starts (a group's members included)."""
        action = replay.action
        members = action.members if isinstance(action, engine_core.RunGroup) else (action,)
        return [member.step for member in members if isinstance(member, engine_core.StartSession)]


HEAD = "c" * 40
BRANCH = "issue-41-add-a-greeting"
MERGE = "d" * 40
READ = {"verdict": "merged", "pr": 7, "merge_commit": MERGE, "worktree_path": "/w", "integration_branch": "main",
        "branch": BRANCH}
GREEN_PUSH_RUN = {"verdict": "green", "commit": MERGE}


class CloseOutWalk(Replayed):
    def close_out(self, *events: list[dict]) -> engine_core.Replay:
        """The shipped `close-out` procedure replayed over `events`."""
        return self.replay("close-out", CLOSE_OUT_INPUTS, *events)

    @staticmethod
    def facts(criteria: list[dict], posted=(), blocks=(), verification=("lint", "test")) -> dict:
        """What `closing hold-facts` answers `open` for an issue whose open criteria `posted` fences already hold."""
        return {"verdict": "open", "closes": False, "criteria": criteria,
                "open": [item for item in criteria if item["kind"] in holding.OPEN_KINDS],
                "verification": list(verification), "blocks": list(blocks), "pr_head": HEAD, "pr_branch": BRANCH,
                "workflows": ["Fixture"], "posted": list(posted)}

    @classmethod
    def to_the_draft(cls, criteria: list[dict], draft: dict, **facts) -> list[dict]:
        """A merged pull request with no posted result to measure, to the hold's drafted checks `draft`."""
        return (reported("read", "merged", READ) + reported("main-run", "green", GREEN_PUSH_RUN)
                + reported("measures", "none", {"verdict": "none", "asked": []})
                + reported("hold-facts", "open", cls.facts(criteria, **facts))
                + reported("hold-look", "clear", {"verdict": "clear", "answered": []})
                + reported("hold-draft", "drafted", draft))

    @classmethod
    def events_to_closing(cls) -> list[dict]:
        """The events of the shipped `deliver` procedure from its start through the direct lane, the verification and
        the landing, up to the `closing` call."""
        ended = cls.ended
        walked = [("direct-lane", "done", ended("done")), ("stack-sync-verify", "free", {"verdict": "free"}),
                  ("verification", "done", ended("done")),
                  ("land-gate", "free", {"verdict": "free"}), ("landing", "done", ended("done"))]
        return cls.events_to_direct_lane() + [event for step in walked for event in reported(*step)]

    def deliver_to_closing(self, *closing: list[dict]) -> engine_core.Replay:
        """The shipped `deliver` procedure replayed over `events_to_closing`, then over the events `closing` gives."""
        return self.replay("deliver", CLOSE_OUT_INPUTS, self.events_to_closing(), *closing)
