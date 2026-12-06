"""The shared base of the verify branch modules (`tests/test_engine_verify*.py`): the
shipped `verify` procedure replayed in this process, and the `Verification` case that reports each step of a verify run both
to the engine ledger the real `verify-rounds` command reads and to the events the replay walks.

`engine_core.replay` walks the shipped `verify` procedure over prepared `entered` and `outcome` events (`replayed`): the core
grades each decide step (`fixed`, `narrowing`, `narrowing-again`) with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads. A `("continued", step)` triple is the `run_continued` event the
shell records at a `verify-round` or `verify-recheck` stop, with the visit `engine_core.result_visits` holds for the step,
as `engine_rounds.next_round` writes it."""

from __future__ import annotations

import json
import unittest
from typing import Any

from agent_tools.delivery import engine_core, engine_session
from agent_tools.delivery.engine_core import StartSession, Stop
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_look_support import edges_of, sessions_along
from tests.test_verify_rounds import FAILED, FINDING, MINOR, LedgerCase

VERIFY = json.loads((PROCEDURES / "verify.json").read_text("utf-8"))
INPUTS = {"holder": "h", "issue": "1", "repo": "o/r", "repo_root": "/r", "answered": None, "rounds": []}
DECIDED = frozenset(step["id"] for step in VERIFY["steps"] if step["kind"] == "decide")

WORKTREE = "/w"
START = "3" * 40  # the head the failed verification read: `FAILED`'s head
FIRST, SECOND, THIRD = "4" * 40, "5" * 40, "6" * 40  # the commits of the first, second and third fix
PREFLIGHT = {"worktree_path": WORKTREE, "branch": "b", "integration_branch": "main"}
NO_UNRELATED = {"test": "", "evidence": ""}
PASS_ROWS = [{"id": "lint", "status": "pass"}, {"id": "test", "status": "pass"}]
FAIL_ROWS = [{"id": "lint", "status": "pass"}, {"id": "test", "status": "fail", "summary": "s"}]
ATTESTED = {"whitespace_insignificant": True, "whitespace_evidence": "indentation only"}
UNNAMED = dict(FINDING, file="", failing_input="")
PASSED_REVIEW = {"verdict": "pass", "findings": [], **ATTESTED}
FOUND = {"verdict": "findings", "findings": [FINDING], **ATTESTED}
VERIFY_ROUND = Stop("verify-round", "nothing", "round")  # the stop after a rerun or a review with findings
UNUSABLE = {"verdict": "findings", "findings": [UNNAMED], **ATTESTED}


def checked_early(steps: tuple) -> list[tuple]:
    """`steps` with the `early` answer `none` between a clear preflight and the plain checks that follow it: the verify
    procedure asks `early` first, and a delivery whose ledger holds no early checks answers `none`."""
    stepped: list[tuple] = []
    for at, triple in enumerate(steps):
        if triple[0] == "checks" and at and steps[at - 1][:2] == ("preflight", "clear"):
            stepped.append(("early", "none", {"verdict": "none"}))
        stepped.append(triple)
    return stepped


def events_of(steps: tuple) -> list[dict]:
    """`(step, outcome[, result])` triples as the replay's events, each an entered and an outcome event, and a
    `("continued", step)` triple as the `run_continued` event of the step's held result."""
    events: list[dict] = []
    for step, *rest in checked_early(steps):
        if step == "continued":
            events.append({"type": "continued", "step": rest[0],
                           "visit": engine_core.result_visits(VERIFY, INPUTS, events)[rest[0]]})
            continue
        outcome, *result = rest
        events += [{"type": "entered", "step": step},
                   {"type": "outcome", "step": step, "outcome": outcome, **({"result": result[0]} if result else {})}]
    return events


def replayed(*steps: tuple) -> engine_core.Replay:
    """The shipped verify procedure replayed over `steps`, with no delivery: the action the core takes next and the
    transitions it took. A decide step is no triple, the core grades it itself."""
    return engine_core.replay(VERIFY, INPUTS, events_of(steps))


def prompt_of(action: StartSession) -> str:
    """The text a session of `action` is given: the shipped prompt file with the action's arguments filled in."""
    return engine_session.render_prompt((PROCEDURES / action.prompt).read_text("utf-8"), action.args)


def session(action: StartSession) -> tuple[str, int]:
    return action.step, action.visit


def fix_reply(start: str, commit: str, **members: Any) -> dict:
    """A verify fix reply that committed `commit` on top of `start`, naming no file outside the diff and no unrelated test."""
    return {"status": "done", "notes": "n", "tests": ["checks/check_format.py"], "outside_diff": [],
            "unrelated": NO_UNRELATED, "start_head": start, "commit": commit, **members}


def fix_range(start: str, commit: str, **members: Any) -> dict:
    """What `verify-rounds fix-range` answers for a fix of `start`..`commit`."""
    return {"verdict": "read", "start_head": start, "commit": commit, "whitespace_only": False,
            "changed_paths": ["fixture/greeting.json"], "notes": "n", "outside_diff": [], **members}


def round_of(verdict: str, *, head: str = START, results: list | None = None, problems: list | None = None,
             clean: bool = True, start_head: str = "") -> dict:
    """What `verify-rounds round-reviewed` answers, in the members the later steps of the procedure read."""
    return {"verdict": verdict, "head": head, "clean": clean, "start_head": start_head, "digest": "d",
            "results": FAIL_ROWS if results is None else results, "guards": [],
            "problems": [] if problems is None else problems, "named": []}


def replayed_case(steps: StepCoverage) -> type[unittest.TestCase]:
    """The case of a module whose coverage is `steps`: it selects each test it runs on the coverage, and `replay` records the
    steps a replay reached, so the module's coverage judges the steps its tests walked."""

    class Replayed(unittest.TestCase):
        def run(self, result=None):
            steps.select(self.id())  # the runner runs only the tests it selected: select on the coverage of this module
            return super().run(result)

        def replay(self, *given: tuple) -> engine_core.Replay:
            result = replayed(*given)
            reached = {step for step, _ in edges_of(result)}
            self.addCleanup(lambda: steps.record({("verify", step) for step in reached}))
            return result

        def sessions(self, *given: tuple) -> list[tuple[str, int]]:
            return sessions_along(replayed, *given)

    return Replayed


class Verification(LedgerCase):
    """A verify run whose steps the test reports once: to the ledger the real `verify-rounds` command reads, and to `walked`,
    the triples `replayed` walks (a decide step is only in the ledger; the core grades it itself)."""

    def setUp(self):
        super().setUp()
        self.verify = self.verify_run()
        self.walked: list[tuple] = []
        self.counts: dict[str, int] = {}

    def report(self, step: str, outcome: str, result: dict | None = None) -> dict:
        self.counts[step] = self.counts.get(step, 0) + 1
        result = {} if result is None else result
        self.visit(self.verify, step, self.counts[step], outcome, result)
        if step not in DECIDED:
            self.walked.append((step, outcome, result))
        return result

    def continued(self, step: str) -> None:
        self.walked.append(("continued", step))

    def again(self) -> None:
        """A continue that starts a new verify run of the same delivery: the steps reported next are its own."""
        self.verify = self.verify_run()
        self.walked, self.counts = [], {}

    def halts(self) -> list:
        """The action the core takes at each point the walked steps were continued from: the stop each round ended at."""
        replay = getattr(self, "replay", replayed)
        return [replay(*self.walked[:at]).action for at, triple in enumerate(self.walked) if triple[0] == "continued"]

    def history(self) -> list[tuple[str, str]]:
        """Every edge the walked steps took, across the rewinds each `verify-round` and `verify-recheck` stop makes; the
        replays are the case's own (`Replayed.replay`), so the steps they reach count for the module's coverage."""
        replay = getattr(self, "replay", replayed)
        marks = [at for at, triple in enumerate(self.walked) if triple[0] == "continued"]
        edges: list[tuple[str, str]] = []
        for number, end in enumerate([*marks, len(self.walked)]):
            taken = edges_of(replay(*self.walked[:end]))
            if number:  # the rewind kept the edges before the re-entered step's own
                step = self.walked[marks[number - 1]][1]
                taken = taken[next(at for at, (name, _) in enumerate(taken) if name == step):]
                edges += taken
            else:
                edges = taken
        return edges

    def failed_verification(self) -> None:
        """The first steps of a verify run: a clear preflight and a failed read of the checks."""
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "failed", FAILED)

    def read_round(self) -> dict:
        """The round the real `verify-rounds round-reviewed` answers over the ledger so far, reported as the round step's."""
        answer = self.round()
        self.report("round", answer["verdict"], answer)
        return answer

    def fixed(self, commit: str, review: dict, narrowing: str = "findings", start: str = START, **members) -> dict:
        """A fix of the round just read, committed at `commit` on top of `start`, its range, its review of `review` and the
        narrowing graded `narrowing`: the steps from `fix` to the narrowing."""
        self.report("fix", "done", fix_reply(start, commit, **members))
        self.report("fixed", "done")
        self.report("ws-check", "read", fix_range(start, commit))
        self.report("fix-review", review["verdict"], review)
        self.report("narrowing", narrowing)
        return review
