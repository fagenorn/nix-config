"""Every answerable stop of the shipped procedures: what reads its answer, and what can end the run first (issue 2331).

An owner's answer to a stop is read only by a step the continued run reaches. `inventory` walks, for each answerable stop,
the route the run takes when it continues, by AC1's literal rule, and lists the readers that route reaches first and each
exit: a hop whose target ends the run before a reader. A route with an exit, or with no reader, is unread. The walk reads
the procedure files as JSON and asks the registered graders alone what a gate that reads `run.answered` decides for
the stop's own answer, so a table edit and the rule it breaks meet here and not in a run. `ALLOWED` lists today's unread stops; it may only shrink.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from agent_tools.delivery.engine_graders import GRADERS
from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"

# An outcome the engine reports because a step could not run or give a result is not a route the procedure takes.
FAULTS = frozenset({"error", "refused", "out-of-bounds", "exhausted", "no-reply"})
# What `direct`'s preflight reports when its issue is no longer to be delivered: a closed or parked issue, one a merged
# pull request covers or one an open pull request on another branch holds. The preflight is the eligibility read that
# precedes the answer's placement and session (issue 2362), so no edit may follow and an answer an ineligible issue never
# applies is no unread route. No other step's outcome is exempt: the other eligibility reads exit before their readers.
INELIGIBLE = frozenset({"closed", "parked", "duplicate", "open-pr"})
ELIGIBILITY_READS = frozenset({("direct", "preflight")})

F = "fixture-unread"


@dataclass(frozen=True)
class Route:
    readers: frozenset[tuple[str, str]]
    exits: frozenset[tuple[str, str, str, str]]

    @property
    def unread(self) -> bool:
        return bool(self.exits) or not self.readers


def _load(procedures_dir: Path) -> dict[str, dict]:
    documents = {}
    for path in sorted(procedures_dir.glob("*.json")):
        if path.name.endswith(".reply.json"):
            continue
        document = json.loads(path.read_text("utf-8"))
        if isinstance(document, dict) and "steps" in document:
            documents[path.stem] = document
    return documents


def _answerable(spec: dict) -> bool:
    return spec["need"] == "owner-decision" and spec.get("answerable") is not False


def _reads(document: dict, step: dict) -> bool:
    """An agent step, or a step (or a group member) listing `run.answers`, reads the answer. A call step never does: its
    child's steps are walked, and a child that ignores the answer leaves it unread however the call lists its inputs."""
    if step["kind"] == "call":
        return False
    steps = {each["id"]: each for each in document["steps"]}
    members = [steps[member["step"]] for member in step.get("members", ())]
    return any(each["kind"] == "agent" or "run.answers" in each.get("in", ()) for each in [step, *members])


def _shipped_graders() -> dict[str, Callable[[dict], str]]:
    """The grade function of each registered grader: what a run's decide step decides."""
    return {name: grader.grade for name, grader in GRADERS.items()}


def _given(step: dict, stop_name: str) -> dict:
    """What the core hands the grader of the decide `step` when the owner answered the stop `stop_name` and the run was
    continued from it: one value per path the step declares in `in`, as `engine_core` reads them. A `run` input is the
    stop's own, a stored `.read` (the answer placement of a build, which no step has read yet) is false, and a member
    of an earlier step's result is absent (None)."""
    run = {"run.answered": stop_name, "run.stopped": stop_name, "run.rounds": []}
    return {path: run.get(path, False if path.endswith(".read") else None) for path in step.get("in", ())}


def _route(documents: dict[str, dict], name: str, stop_name: str, graders: Mapping[str, Callable[[dict], str]]) -> Route:
    spec = documents[name]["stops"][stop_name]
    readers: set[tuple[str, str]] = set()
    exits: set[tuple[str, str, str, str]] = set()
    seen: set = set()
    start = (name, stop_name, "reenter")
    # A continue re-enters the latest arrival of a step the stop declares `again`, else its `reenter` step: a run may
    # have either, so both are walked.
    first = [*spec.get("again", ()), spec["reenter"]]
    pending = [((), name, step, start) for step in dict.fromkeys(first)]
    while pending:
        stack, current, target, hop = pending.pop()
        document = documents[current]
        steps = {each["id"]: each for each in document["steps"]}
        if target not in steps:
            # The run leaves this procedure: a round stop goes on, a child's end maps through its caller, else it ends.
            ended = document["stops"].get(target)
            if ended and ended.get("round"):
                pending.append((stack, current, ended["reenter"], hop))
            elif stack:
                (caller, call_step), rest = stack[-1], stack[:-1]
                mapped = next(each for each in documents[caller]["steps"] if each["id"] == call_step)["on"].get(target)
                if mapped is None:
                    exits.add((*hop, target))
                else:
                    pending.append((rest, caller, mapped, (caller, call_step, target)))
            else:
                exits.add((*hop, target))
            continue
        if (stack, current, target) in seen:
            continue
        seen.add((stack, current, target))
        step = steps[target]
        if _reads(document, step):
            readers.add((current, target))
        elif step["kind"] == "decide" and "run.answered" in step.get("in", ()) and "answer" in step["on"]:
            # The gate takes the branch its grader gives for this stop's standing answer, which may be `stop`.
            outcome = graders[step["grader"]](_given(step, stop_name))
            pending.append((stack, current, step["on"][outcome], (current, target, outcome)))
        elif step["kind"] == "call":
            child = step["procedure"]
            if child in {caller for caller, _ in stack} or child == current:
                continue
            entries = [documents[child]["steps"][0]["id"]]
            entries += [again for each in documents[child]["stops"].values() for again in each.get("again", ())]
            for entry in entries:
                pending.append((stack + ((current, target),), child, entry, (current, target, "call")))
            if "each" in step and "done" in step["on"]:
                pending.append((stack, current, step["on"]["done"], (current, target, "done")))
        else:
            for outcome, next_step in step.get("on", {}).items():
                if outcome not in FAULTS | (INELIGIBLE if (current, target) in ELIGIBILITY_READS else frozenset()):
                    pending.append((stack, current, next_step, (current, target, outcome)))
    return Route(frozenset(readers), frozenset(exits))


def inventory(procedures_dir: Path, graders: Mapping[str, Callable[[dict], str]] | None = None) -> dict[tuple[str, str], Route]:
    """One route per answerable stop `(procedure, stop)` of the procedure files in `procedures_dir`; `graders` stands in
    for the registered graders (a fixture's own)."""
    documents = _load(procedures_dir)
    graders = _shipped_graders() if graders is None else graders
    return {
        (name, stop_name): _route(documents, name, stop_name, graders)
        for name, document in documents.items()
        for stop_name, spec in document["stops"].items()
        if _answerable(spec)
    }


def stop(reenter: str, need: str = "owner-decision", **more) -> dict:
    return {"need": need, "reenter": reenter, **more}


def command(step: str, on: dict, **more) -> dict:
    return {"id": step, "stage": "verifying", "kind": "command", "command": "c", "holds": "run", "in": [], "on": on, **more}


def agent(step: str, on: dict) -> dict:
    return {"id": step, "stage": "building", "kind": "agent", "holds": "run", "in": [], "on": on}


def procedure(stops: dict, steps: list) -> dict:
    return {"format": 1, "inputs": [], "stops": stops, "steps": steps}


class FixtureCase(unittest.TestCase):
    def tree(self, files: dict) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for name, document in files.items():
            (root / f"{name}.json").write_text(json.dumps(document), "utf-8")
        return root

    def route(self, files: dict, name: str, stop_name: str) -> Route:
        return inventory(self.tree(files))[(name, stop_name)]

    def single(self, stops: dict, steps: list, stop_name: str = "decide") -> Route:
        return self.route({F: procedure(stops, steps)}, F, stop_name)


class RouteRuleTest(FixtureCase):
    def test_a_fixture_stop_whose_route_reaches_an_answerable_stop_before_any_reader_is_listed_unread(self):
        tmp = self.tree({F: procedure(
            {"decide": {"need": "owner-decision", "reenter": "check"}},
            [command("check", {"passed": "done", "failed": "decide"})],
        )})
        result = inventory(tmp)
        route = result[(F, "decide")]
        self.assertEqual(route.exits, {(F, "check", "passed", "done"), (F, "check", "failed", "decide")})
        self.assertEqual(route.readers, frozenset())
        self.assertIs(route.unread, True)

    def test_a_stop_whose_reenter_step_is_an_agent_lists_that_agent_as_its_reader(self):
        route = self.single({"decide": stop("fix")}, [agent("fix", {"done": "done", "blocked": "decide"})])
        self.assertEqual(route.readers, {(F, "fix")})
        self.assertEqual(route.exits, frozenset())
        self.assertIs(route.unread, False)

    def test_a_step_listing_run_answers_is_a_reader(self):
        route = self.single(
            {"decide": stop("check")},
            [command("check", {"passed": "done", "failed": "decide"}, **{"in": ["run.answers"]})],
        )
        self.assertEqual(route.readers, {(F, "check")})
        self.assertEqual(route.exits, frozenset())
        member = command("member", {}, **{"in": ["run.answers"]})
        group = {"id": "check", "stage": "final review", "kind": "group", "holds": "run",
                 "members": [{"step": "member", "pass": ["passed"]}], "on": {"pass": "done", "blocked": "decide"}}
        route = self.single({"decide": stop("check")}, [group, member])
        self.assertEqual(route.readers, {(F, "check")})
        self.assertEqual(route.exits, frozenset())

    def test_a_retry_stop_is_an_exit(self):
        route = self.single(
            {"decide": stop("check"), "later": stop("check", "retry")},
            [command("check", {"failed": "later", "passed": "fix"}), agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.exits, {(F, "check", "failed", "later")})
        self.assertEqual(route.readers, {(F, "fix")})

    def test_a_stop_declared_not_answerable_is_left_out_and_reaching_it_is_an_exit(self):
        result = inventory(self.tree({F: procedure(
            {"decide": stop("check"), "dirty": stop("check", answerable=False)},
            [command("check", {"failed": "dirty", "passed": "fix"}), agent("fix", {"done": "done"})],
        )}))
        self.assertNotIn((F, "dirty"), result)
        self.assertEqual(result[(F, "decide")].exits, {(F, "check", "failed", "dirty")})

    def test_a_fault_outcome_is_not_followed(self):
        route = self.single(
            {"decide": stop("check")},
            [command("check", {"error": "decide", "passed": "fix"}), agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.exits, frozenset())
        self.assertEqual(route.readers, {(F, "fix")})

    def test_an_answer_gate_follows_the_outcome_its_grader_gives_for_the_stops_answer(self):
        gate = {"id": "gate", "stage": "verifying", "kind": "decide", "grader": "g", "holds": "run",
                "in": ["run.answered"], "on": {"stop": "decide", "answer": "fix"}}
        steps = [command("check", {"failed": "gate"}), gate, agent("fix", {"done": "done"})]
        files = {F: procedure({"decide": stop("check")}, steps)}
        route = inventory(self.tree(files), {"g": lambda results: "answer"})[(F, "decide")]
        self.assertEqual(route.readers, {(F, "fix")})
        self.assertEqual(route.exits, frozenset())
        route = inventory(self.tree(files), {"g": lambda results: "stop"})[(F, "decide")]
        self.assertEqual(route.exits, {(F, "gate", "stop", "decide")})
        self.assertEqual(route.readers, frozenset())

    def test_a_gate_is_graded_on_the_inputs_it_declares_with_an_unread_placement_and_a_regressed_grading_is_unread(self):
        gate = {"id": "gate", "stage": "building", "kind": "decide", "grader": "g", "holds": "run",
                "in": ["run.answered", "placed.read"], "on": {"stop": "decide", "answer": "fix"}}
        steps = [command("placed", {"placed": "gate"}), gate, agent("fix", {"done": "done"})]
        files = {F: procedure({"decide": stop("placed")}, steps)}
        given: list[dict] = []

        def regresses(results: dict) -> str:
            given.append(results)
            return "answer" if results.get("placed.read") is False else "stop"

        route = inventory(self.tree(files), {"g": regresses})[(F, "decide")]
        self.assertEqual(given, [{"run.answered": "decide", "placed.read": False}])  # declared inputs only, unread
        self.assertEqual(route.readers, {(F, "fix")})
        route = inventory(self.tree(files), {"g": lambda results: "stop"})[(F, "decide")]
        self.assertEqual(route.exits, {(F, "gate", "stop", "decide")})
        self.assertEqual(route.readers, frozenset())

    def test_a_new_stop_re_entering_the_verify_gate_is_read_by_the_shipped_grader_and_not_by_the_walk_alone(self):
        gate = {"id": "gate", "stage": "verifying", "kind": "decide", "grader": "verify-answered", "holds": "run",
                "in": ["run.answered", "run.rounds"], "on": {"stop": "verify-manual", "answer": "fix"}}
        steps = [gate, agent("fix", {"done": "done"})]
        for stop_name, unread in (("verify", False), ("verify-manual", True)):
            with self.subTest(stop=stop_name):
                route = self.route({F: procedure({stop_name: stop("gate")}, steps)}, F, stop_name)
                self.assertIs(route.unread, unread)
                self.assertEqual(bool(route.exits), unread)

    def test_again_steps_start_the_route(self):
        route = self.single(
            {"decide": stop("check", again=["fix"])},
            [command("check", {"failed": "fix", "passed": "fix"}), agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.readers, {(F, "fix")})
        self.assertEqual(route.exits, frozenset())

    def test_a_stop_with_again_is_also_walked_from_its_reenter_step(self):
        route = self.single(
            {"decide": stop("check", again=["fix"])},
            [command("check", {"failed": "decide", "passed": "done"}), agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.readers, {(F, "fix")})
        self.assertEqual(route.exits, {(F, "check", "failed", "decide"), (F, "check", "passed", "done")})
        self.assertIs(route.unread, True)

    def test_a_call_listing_run_answers_is_not_a_reader_and_its_child_is_walked(self):
        def files(child_step: dict) -> dict:
            return {
                "parent": procedure(
                    {"ps": stop("go")},
                    [{"id": "go", "stage": "verifying", "kind": "call", "procedure": "child", "holds": "run",
                      "in": ["run.answers"], "on": {"done": "done"}}],
                ),
                "child": procedure({}, [child_step]),
            }

        route = self.route(files(command("probe", {"passed": "done"})), "parent", "ps")
        self.assertEqual(route.readers, frozenset())
        self.assertEqual(route.exits, {("parent", "go", "done", "done")})
        route = self.route(files(command("probe", {"passed": "done"}, **{"in": ["run.answers"]})), "parent", "ps")
        self.assertEqual(route.readers, {("child", "probe")})

    def test_two_hops_to_one_stop_are_both_exits(self):
        route = self.single(
            {"decide": stop("check")},
            [command("check", {"failed": "decide", "dirty": "decide", "passed": "fix"}), agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.exits, {(F, "check", "failed", "decide"), (F, "check", "dirty", "decide")})

    def test_a_call_enters_the_child_and_a_child_stop_maps_through_the_caller(self):
        files = {
            "parent": procedure(
                {"parent-stop": stop("run-child")},
                [{"id": "run-child", "stage": "verifying", "kind": "call", "procedure": "child", "holds": "run",
                  "on": {"done": "after", "child-stop": "parent-stop"}},
                 agent("after", {"done": "done"})],
            ),
            "child": procedure(
                {"child-stop": stop("probe"), "lost": stop("probe", "retry")},
                [command("probe", {"failed": "child-stop", "gone": "lost", "passed": "work"}), agent("work", {"done": "done"})],
            ),
        }
        route = self.route(files, "parent", "parent-stop")
        self.assertEqual(route.readers, {("child", "work")})
        self.assertEqual(
            route.exits,
            {("parent", "run-child", "child-stop", "parent-stop"), ("child", "probe", "gone", "lost")},
        )

    def test_a_call_over_no_item_takes_its_done_target(self):
        files = {
            "parent": procedure(
                {"ps": stop("run-each")},
                [{"id": "run-each", "stage": "building", "kind": "call", "procedure": "items", "each": "run.items",
                  "holds": "run", "on": {"done": "ps"}}],
            ),
            "items": procedure({}, [agent("work", {"done": "done"})]),
        }
        route = self.route(files, "parent", "ps")
        self.assertEqual(route.readers, {("items", "work")})
        self.assertEqual(route.exits, {("parent", "run-each", "done", "ps")})

    def test_a_six_level_call_chain_is_walked_to_its_end(self):
        def call(target: str, on: dict) -> dict:
            return {"id": "down", "stage": "verifying", "kind": "call", "procedure": target, "holds": "run", "on": on}

        files = {
            "chain-1": procedure(
                {"deep": stop("down")}, [call("chain-2", {"done": "read", "deep": "deep"}), agent("read", {"done": "done"})]
            ),
            "chain-6": procedure({"deep": stop("probe")}, [command("probe", {"failed": "deep", "passed": "done"})]),
        }
        for level in range(2, 6):
            files[f"chain-{level}"] = procedure(
                {"deep": stop("down")}, [call(f"chain-{level + 1}", {"done": "done", "deep": "deep"})]
            )
        route = self.route(files, "chain-1", "deep")
        self.assertEqual(route.readers, {("chain-1", "read")})
        self.assertEqual(route.exits, {("chain-1", "down", "deep", "deep")})

    def test_a_call_back_to_a_procedure_on_the_stack_is_not_entered(self):
        files = {
            "loop-a": procedure(
                {"s": stop("go")},
                [{"id": "go", "stage": "verifying", "kind": "call", "procedure": "loop-b", "holds": "run",
                  "on": {"done": "fix"}},
                 agent("fix", {"done": "done"})],
            ),
            "loop-b": procedure(
                {},
                [{"id": "back", "stage": "verifying", "kind": "call", "procedure": "loop-a", "holds": "run",
                  "on": {"done": "done"}}],
            ),
        }
        route = self.route(files, "loop-a", "s")
        self.assertEqual(route.readers, frozenset())
        self.assertIs(route.unread, True)

    def test_a_round_stop_goes_on_at_its_reenter_step(self):
        route = self.single(
            {"decide": stop("check"), "again-round": {"need": "nothing", "reenter": "fix", "round": "check.problems"}},
            [command("check", {"failed": "again-round"}), agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.readers, {(F, "fix")})
        self.assertEqual(route.exits, frozenset())


# The stops whose route is unread today (47 of the 131 that take an answer; issue 2363 cleared the look family: the look
# procedure's stops are read by its `answer-fix` and the composites' look stops re-enter the look call; issue 2362's
# build children place and apply a build-route answer first, `answer-apply`, so the planning and composite verify stops
# left are issue 2390's). It may only shrink (a stop
# that gains a reader leaves it, a new stop never joins it): `ALLOWED_CEILING` pins its size, so a stop added to it needs
# the ceiling raised in the same edit, which a reviewer sees; one follow-up issue per route family clears it. Issue 2362
# declared the restack and relay stops and re-entered outline-slice's stops at its builder.
ALLOWED_CEILING = 47

ALLOWED: frozenset[tuple[str, str]] = frozenset({
        ("default", "checks"),
        ("default", "checks-fix"),
        ("default", "checks-fix-review"),
        ("default", "plan-blocked"),
        ("default", "split-slice"),
        ("default", "sync"),
        ("default", "sync-fix"),
        ("default", "sync-review"),
        ("default", "verify"),
        ("default", "verify-fix"),
        ("default", "verify-fix-review"),
        ("default", "verify-unrelated"),
        ("deliver", "checks"),
        ("deliver", "checks-fix"),
        ("deliver", "checks-fix-review"),
        ("deliver", "plan-blocked"),
        ("deliver", "sync"),
        ("deliver", "sync-fix"),
        ("deliver", "sync-review"),
        ("deliver", "verify"),
        ("deliver", "verify-fix"),
        ("deliver", "verify-fix-review"),
        ("deliver", "verify-unrelated"),
        ("land", "checks"),
        ("land", "checks-fix"),
        ("land", "checks-fix-review"),
        ("land", "sync"),
        ("land", "sync-fix"),
        ("land", "sync-review"),
        ("land-attempt", "checks"),
        ("land-attempt", "checks-fix"),
        ("land-attempt", "checks-fix-review"),
        ("land-attempt", "sync"),
        ("land-attempt", "sync-fix"),
        ("land-attempt", "sync-review"),
        ("outline", "checks"),
        ("outline", "checks-fix"),
        ("outline", "checks-fix-review"),
        ("outline", "plan-blocked"),
        ("outline", "split-slice"),
        ("outline", "sync"),
        ("outline", "sync-fix"),
        ("outline", "sync-review"),
        ("outline", "verify"),
        ("outline", "verify-fix"),
        ("outline", "verify-fix-review"),
        ("outline", "verify-unrelated"),
})


STATE_STOPS = ("setup", "claim-lost", "claimed", "review-blocked", "dirty", "ineligible", "blocker-dropped",
               "out-of-date", "land", "head-moved", "merge", "unreleased-lock", "slice-conflict")
# The close-out route family's stops, declared not answerable because a plain continue re-reads every fact from the forge (issue 2365).
CLOSE_OUT_STOPS = ("close-out", "hold", "code-unmet", "main-red", "close-main-red")
# The restack stops, declared not answerable because a plain continue re-reads the stack from the forge (issue 2362).
RESTACK_STOPS = ("restack", "restack-build", "restack-land", "restack-plan", "restack-route", "restack-verify")
# The relays' stops, declared not answerable because the composite's own stop of that name takes the answer (issue 2362).
RELAY_STOPS = frozenset({
    ("verify", "verify"), ("verify", "verify-unrelated"), ("verify", "verify-fix"), ("verify", "verify-fix-review"),
    ("outline-lane", "task"), ("outline-lane", "split-slice"),
})
# The landing fix round's stops (issue 2573), declared not answerable because only `--grant lead|owner` starts or continues a round:
# the `land-answer` stop of the three procedures that walk it, and the three stops of the `land-answer` child that are not state stops.
LAND_ANSWER_STOPS = frozenset({
    ("default", "land-answer"), ("deliver", "land-answer"), ("outline", "land-answer"),
    ("land-answer", "pull-stopped"), ("land-answer", "fix-stopped"), ("land-answer", "review-stopped"),
})


class AnswerReadersTest(unittest.TestCase):
    def test_the_state_close_out_restack_and_relay_stops_are_declared_not_answerable_and_no_other_stop_is(self):
        declared = 0
        for name, document in _load(PROCEDURES).items():
            for stop_name, spec in document["stops"].items():
                with self.subTest(procedure=name, stop=stop_name):
                    self.assertIs(spec.get("answerable") is False,
                                  (stop_name in STATE_STOPS + CLOSE_OUT_STOPS + RESTACK_STOPS or (name, stop_name) in RELAY_STOPS
                                   or (name, stop_name) in LAND_ANSWER_STOPS)
                                  and spec["need"] == "owner-decision")
                declared += spec.get("answerable") is False
        self.assertEqual(declared, 117)  # 107, the eight landing-round stops (issue 2573): LAND_ANSWER_STOPS and the child's claim-lost and unreleased-lock, and outline-together's setup and claim-lost (issue 2483)

    def test_an_answer_at_a_composite_verify_stop_is_read_by_the_spent_round(self):
        steps = {each["id"]: each for each in _load(PROCEDURES)["verify"]["steps"]}
        self.assertEqual(steps["round"]["on"]["spent"], "spent-gate")
        self.assertEqual(steps["spent-gate"]["on"]["answer"], "fix")
        result = inventory(PROCEDURES)
        for stop_name in ("verify", "verify-unrelated", "verify-fix", "verify-fix-review"):
            with self.subTest(stop=stop_name):
                self.assertNotIn(("verify", stop_name), result)
                self.assertEqual(GRADERS["verify-answered"].grade({"run.answered": stop_name, "run.rounds": [], "round.named": None}), "answer")
                self.assertIn(("default", stop_name), result)

    def test_no_step_of_verify_but_an_agent_lists_run_answers(self):
        for step in _load(PROCEDURES)["verify"]["steps"]:
            with self.subTest(step=step["id"]):
                if "run.answers" in step.get("in", ()):
                    self.assertEqual(step["kind"], "agent")

    def test_every_answerable_stop_of_the_shipped_procedures_has_a_reader_or_is_allowed(self):
        routes = inventory(PROCEDURES)
        new = sorted(key for key, route in routes.items() if route.unread and key not in ALLOWED)
        lines = [f"{key}: exits {sorted(routes[key].exits)}, readers {sorted(routes[key].readers)}" for key in new]
        self.assertEqual(new, [], "a stop whose answer can go unread before a reader:\n" + "\n".join(lines))

    def test_the_stop_after_each_no_longer_applies_note_is_answerable_read_and_without_an_exit(self):
        routes = inventory(PROCEDURES)
        for name, document in _load(PROCEDURES).items():
            for step in document["steps"]:
                if step["id"] != "gone-note":
                    continue
                with self.subTest(procedure=name):
                    target = step["on"]["posted"]
                    self.assertTrue(_answerable(document["stops"][target]))
                    self.assertNotEqual(routes[name, target].readers, frozenset())
                    self.assertEqual(routes[name, target].exits, frozenset())

    def test_the_allowlist_only_shrinks(self):
        routes = inventory(PROCEDURES)
        stale = sorted(key for key in ALLOWED if key not in routes or not routes[key].unread)
        self.assertEqual(stale, [], "remove each key that gained a reader or left the inventory from ALLOWED")

    def test_the_allowlist_never_grows_past_its_ceiling(self):
        self.assertLessEqual(len(ALLOWED), ALLOWED_CEILING)
        self.assertEqual(len(ALLOWED), ALLOWED_CEILING, "lower ALLOWED_CEILING to len(ALLOWED) when a stop leaves ALLOWED")

    def test_the_inventory_lists_every_answerable_stop(self):
        expected = set()
        for path in PROCEDURES.glob("*.json"):
            document = json.loads(path.read_text("utf-8"))
            if path.name.endswith(".reply.json") or not isinstance(document, dict) or "steps" not in document:
                continue
            for name, spec in document["stops"].items():
                if spec["need"] == "owner-decision" and spec.get("answerable") is not False:
                    expected.add((path.stem, name))
        self.assertEqual(set(inventory(PROCEDURES)), expected)


if __name__ == "__main__":
    unittest.main()
