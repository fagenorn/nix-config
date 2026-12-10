"""The shared base of the planned-route modules (`tests/test_engine_stubbed_planned*.py`): the `Planned` case, which holds
the standard-lane issue body their whole delivery runs, and the `PlannedWalk` case with the event builders of the
branches they replay in process."""

from __future__ import annotations

from agent_tools.delivery import engine_core, engine_session
from tests.engine_plan_fixtures import PLAN_FINDING, PLAN_TASK, PLAN_TEXT, PLANNED, REVISED_PLAN_TEXT
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import BRANCH, PREFLIGHT, DirectWalk, Replayed, preflighted, reported
from tests.engine_stubbed_scenario import Scenario


PLAN_INPUTS = {"holder": "h/41-20261130T000000Z-abcd", "issue": 41, "repo": "o/r", "repo_root": "/r", "root_dir": "/runs/r", "answers": []}


class Planned(Scenario):
    STANDARD = ("Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n\n"
                "## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n")

    # no repository rule ignores `.superpowers/` here: the planner's files stay untracked unless the engine's worktree
    # step makes git ignore them, and the close-out removes the worktree without force after the merge


class PlannedWalk(DirectWalk):
    """A case that replays the shipped `deliver` procedure in this process over the plan, review and revise events of a
    planned issue (`PLAN_INPUTS`), and the shipped `direct` procedure to the prompt its implementer is given."""

    def deliver(self, *events: list[dict]) -> engine_core.Replay:
        return self.replay("deliver", PLAN_INPUTS, *events)

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]

    def prompt_of(self, replay: engine_core.Replay, step: str) -> str:
        """The shipped prompt of the session the replay's next action starts, rendered with the action's arguments."""
        action = replay.action
        self.assertIsInstance(action, engine_core.StartSession)
        self.assertEqual(action.step, step)
        return engine_session.render_prompt((PROCEDURES / action.prompt).read_text("utf-8"), action.args)

    def implementer_brief(self, plan: str) -> str:
        """The prompt of the `direct` implementer of a run whose preflight names `plan` as its approved plan."""
        return self.prompt_of(self.direct(preflighted({**PREFLIGHT, "plan": plan})), "implement")


def planning_setup(marked: bool = False, body: str = "t", lane_paths: dict | None = None) -> list[dict]:
    """The events of a standard-lane issue's setup, up to the preflight the planner is started after; the issue reads
    `body` and the project's `lane_paths` (none by default)."""
    return (reported("start", "done", {"items": [{"end": "done"}], "details": "d", "merged_refs": [],
                                       "branch": BRANCH, "worktree_path": "/w"})
            + reported("issue", "read", {"body": body, "marked": marked, "lane_paths": lane_paths or {}})
            + reported("plan-preflight", "clear", {"issue_text": "t", "worktree_path": "/w", "branch": BRANCH,
                                                   "integration_branch": "main", "routed": [], "route_detail": ""}))


def read_plan(text: str = PLAN_TEXT, marked: bool = False, evidence: str = PLAN_TEXT) -> list[dict]:
    """The events of the planning up to the read of the plan files, which hold `text` (the planner returned `evidence`)."""
    return (planning_setup(marked) + reported("plan", "planned", dict(PLANNED, evidence=evidence, task_numbers=[1], tasks=[PLAN_TASK]))
            + reported("plan-read", "read", {"text": text, "digest": "d1"}))


def asked(review: dict, text: str = PLAN_TEXT, marked: bool = False, evidence: str = PLAN_TEXT) -> list[dict]:
    """The events of a standard-lane issue's planning from its setup to the plan review's reply `review`."""
    return read_plan(text, marked, evidence) + reported("plan-review", review["verdict"], review)


def revised(rereview: dict, findings: list[dict] = (PLAN_FINDING,), text: str = REVISED_PLAN_TEXT) -> list[dict]:
    """The events of the one revise a review with findings gets: the open findings, the revise, the reread of the revised
    plan and the re-review's reply `rereview`."""
    return (reported("open-findings", "read", {"findings": list(findings)})
            + reported("plan-revise", "planned", dict(PLANNED, evidence=text, task_numbers=[1], tasks=[PLAN_TASK], declines=[]))
            + reported("plan-reread", "read", {"text": text, "digest": "d2"})
            + reported("plan-rereview", rereview["verdict"], rereview))


def built_and_landed() -> list[dict]:
    """The calls of the direct lane, the verification, the landing and the closing, each ended done, with the sync
    before the direct lane and the verification and the gate before the landing of a run that is not stacked."""
    return [event for step in ("stack-sync-build", "review-arm", "direct-lane", "stack-sync-verify", "verification", "land-gate",
                               "landing", "closing")
            for event in (reported(step, "free", {"verdict": "free"})
                          if step in ("stack-sync-build", "stack-sync-verify", "land-gate")
                          else reported(step, "off", {"verdict": "off", "arm": None, "reason": "r"}) if step == "review-arm"
                          else reported(step, "done", Replayed.ended("done")))]
