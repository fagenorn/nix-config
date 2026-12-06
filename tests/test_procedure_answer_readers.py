"""Every answerable stop of the shipped procedures: what reads its answer, and what can end the run first (issue 2331).

An owner's answer to a stop is read only by a step the continued run reaches. `inventory` walks, for each answerable stop,
the route the run takes when it continues, by AC1's literal rule, and lists the readers that route reaches first and each
exit: a hop whose target ends the run before a reader. A route with an exit, or with no reader, is unread. The walk reads
the procedure files as JSON and imports nothing from the engine package, so a table edit and the rule it breaks meet here
and not in a run. `ALLOWED` lists today's unread stops; it may only shrink.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"

# An outcome the engine reports because a step could not run or give a result is not a route the procedure takes.
FAULTS = frozenset({"error", "refused", "out-of-bounds", "exhausted", "no-reply"})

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
    """An agent step, or a step (or a group member) listing `run.answers`, reads the answer."""
    steps = {each["id"]: each for each in document["steps"]}
    members = [steps[member["step"]] for member in step.get("members", ())]
    return any(each["kind"] == "agent" or "run.answers" in each.get("in", ()) for each in [step, *members])


def _route(documents: dict[str, dict], name: str, stop_name: str) -> Route:
    spec = documents[name]["stops"][stop_name]
    readers: set[tuple[str, str]] = set()
    exits: set[tuple[str, str, str, str]] = set()
    seen: set = set()
    start = (name, stop_name, "reenter")
    pending = [((), name, step, start) for step in (spec.get("again") or [spec["reenter"]])]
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
            pending.append((stack, current, step["on"]["answer"], (current, target, "answer")))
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
                if outcome not in FAULTS:
                    pending.append((stack, current, next_step, (current, target, outcome)))
    return Route(frozenset(readers), frozenset(exits))


def inventory(procedures_dir: Path) -> dict[tuple[str, str], Route]:
    """One route per answerable stop `(procedure, stop)` of the procedure files in `procedures_dir`."""
    documents = _load(procedures_dir)
    return {
        (name, stop_name): _route(documents, name, stop_name)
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
    def test_a_fixture_stop_whose_route_ends_the_run_before_any_reader_is_listed_unread(self):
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

    def test_an_answer_gate_follows_only_its_answer_outcome(self):
        gate = {"id": "gate", "stage": "verifying", "kind": "decide", "grader": "g", "holds": "run",
                "in": ["run.answered"], "on": {"stop": "decide", "answer": "fix"}}
        route = self.single(
            {"decide": stop("check")},
            [command("check", {"failed": "gate"}), gate, agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.readers, {(F, "fix")})
        self.assertEqual(route.exits, frozenset())

    def test_again_steps_start_the_route(self):
        route = self.single(
            {"decide": stop("check", again=["fix"])},
            [command("check", {"failed": "decide", "passed": "done"}), agent("fix", {"done": "done"})],
        )
        self.assertEqual(route.readers, {(F, "fix")})
        self.assertEqual(route.exits, frozenset())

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


# The stops whose route is unread today (212 of 221). It may only shrink (a stop that gains a reader leaves it, a new
# stop never joins it); one follow-up issue per route family clears it.
ALLOWED: frozenset[tuple[str, str]] = frozenset({
        ("close-out", "close-out"),
        ("close-out", "code-unmet"),
        ("close-out", "hold"),
        ("close-out", "main-red"),
        ("default", "blocker-dropped"),
        ("default", "checks"),
        ("default", "checks-fix"),
        ("default", "checks-fix-review"),
        ("default", "claim-lost"),
        ("default", "claimed"),
        ("default", "close-main-red"),
        ("default", "close-out"),
        ("default", "code-unmet"),
        ("default", "direct-fix"),
        ("default", "direct-review"),
        ("default", "dirty"),
        ("default", "head-moved"),
        ("default", "hold"),
        ("default", "ineligible"),
        ("default", "land"),
        ("default", "look"),
        ("default", "look-approve"),
        ("default", "look-checks"),
        ("default", "look-checks-fix"),
        ("default", "look-checks-fix-review"),
        ("default", "look-fix"),
        ("default", "look-fix-review"),
        ("default", "merge"),
        ("default", "out-of-date"),
        ("default", "plan-blocked"),
        ("default", "prove-unresolved"),
        ("default", "restack-land"),
        ("default", "restack-plan"),
        ("default", "restack-route"),
        ("default", "restack-verify"),
        ("default", "review-blocked"),
        ("default", "setup"),
        ("default", "slice-conflict"),
        ("default", "split-slice"),
        ("default", "sync"),
        ("default", "sync-fix"),
        ("default", "sync-review"),
        ("default", "task"),
        ("default", "test-passes"),
        ("default", "unreleased-lock"),
        ("default", "verify"),
        ("default", "verify-fix"),
        ("default", "verify-fix-review"),
        ("default", "verify-unrelated"),
        ("deliver", "blocker-dropped"),
        ("deliver", "checks"),
        ("deliver", "checks-fix"),
        ("deliver", "checks-fix-review"),
        ("deliver", "claim-lost"),
        ("deliver", "claimed"),
        ("deliver", "close-main-red"),
        ("deliver", "close-out"),
        ("deliver", "code-unmet"),
        ("deliver", "direct-fix"),
        ("deliver", "direct-review"),
        ("deliver", "dirty"),
        ("deliver", "head-moved"),
        ("deliver", "hold"),
        ("deliver", "ineligible"),
        ("deliver", "land"),
        ("deliver", "look"),
        ("deliver", "look-approve"),
        ("deliver", "look-checks"),
        ("deliver", "look-checks-fix"),
        ("deliver", "look-checks-fix-review"),
        ("deliver", "look-fix"),
        ("deliver", "look-fix-review"),
        ("deliver", "merge"),
        ("deliver", "out-of-date"),
        ("deliver", "plan-blocked"),
        ("deliver", "prove-unresolved"),
        ("deliver", "restack"),
        ("deliver", "restack-build"),
        ("deliver", "restack-land"),
        ("deliver", "review-blocked"),
        ("deliver", "setup"),
        ("deliver", "sync"),
        ("deliver", "sync-fix"),
        ("deliver", "sync-review"),
        ("deliver", "task"),
        ("deliver", "test-passes"),
        ("deliver", "unreleased-lock"),
        ("deliver", "verify"),
        ("deliver", "verify-fix"),
        ("deliver", "verify-fix-review"),
        ("deliver", "verify-unrelated"),
        ("direct", "claim-lost"),
        ("direct", "direct-review"),
        ("direct", "ineligible"),
        ("direct", "prove-unresolved"),
        ("direct", "setup"),
        ("land", "checks"),
        ("land", "checks-fix"),
        ("land", "checks-fix-review"),
        ("land", "claim-lost"),
        ("land", "head-moved"),
        ("land", "land"),
        ("land", "merge"),
        ("land", "sync"),
        ("land", "sync-fix"),
        ("land", "sync-review"),
        ("land", "unreleased-lock"),
        ("land-attempt", "checks"),
        ("land-attempt", "checks-fix"),
        ("land-attempt", "checks-fix-review"),
        ("land-attempt", "claim-lost"),
        ("land-attempt", "head-moved"),
        ("land-attempt", "land"),
        ("land-attempt", "merge"),
        ("land-attempt", "sync"),
        ("land-attempt", "sync-fix"),
        ("land-attempt", "sync-review"),
        ("land-attempt", "unreleased-lock"),
        ("look", "checks"),
        ("look", "checks-fix"),
        ("look", "checks-fix-review"),
        ("look", "claim-lost"),
        ("look", "head-moved"),
        ("look", "look"),
        ("look", "look-approve"),
        ("look", "look-fix"),
        ("look", "look-fix-review"),
        ("look", "setup"),
        ("look", "sync"),
        ("look", "sync-fix"),
        ("look", "sync-review"),
        ("look", "verify"),
        ("look", "verify-fix"),
        ("look", "verify-fix-review"),
        ("look", "verify-unrelated"),
        ("outline", "blocker-dropped"),
        ("outline", "checks"),
        ("outline", "checks-fix"),
        ("outline", "checks-fix-review"),
        ("outline", "claim-lost"),
        ("outline", "claimed"),
        ("outline", "close-main-red"),
        ("outline", "close-out"),
        ("outline", "code-unmet"),
        ("outline", "direct-fix"),
        ("outline", "direct-review"),
        ("outline", "dirty"),
        ("outline", "head-moved"),
        ("outline", "hold"),
        ("outline", "ineligible"),
        ("outline", "land"),
        ("outline", "look"),
        ("outline", "look-approve"),
        ("outline", "look-checks"),
        ("outline", "look-checks-fix"),
        ("outline", "look-checks-fix-review"),
        ("outline", "look-fix"),
        ("outline", "look-fix-review"),
        ("outline", "merge"),
        ("outline", "out-of-date"),
        ("outline", "plan-blocked"),
        ("outline", "prove-unresolved"),
        ("outline", "restack"),
        ("outline", "restack-build"),
        ("outline", "restack-land"),
        ("outline", "review-blocked"),
        ("outline", "setup"),
        ("outline", "slice-conflict"),
        ("outline", "split-slice"),
        ("outline", "sync"),
        ("outline", "sync-fix"),
        ("outline", "sync-review"),
        ("outline", "task"),
        ("outline", "test-passes"),
        ("outline", "unreleased-lock"),
        ("outline", "verify"),
        ("outline", "verify-fix"),
        ("outline", "verify-fix-review"),
        ("outline", "verify-unrelated"),
        ("outline-build", "claim-lost"),
        ("outline-build", "direct-review"),
        ("outline-build", "ineligible"),
        ("outline-build", "prove-unresolved"),
        ("outline-build", "setup"),
        ("outline-build", "slice-conflict"),
        ("outline-build", "split-slice"),
        ("outline-build", "task"),
        ("outline-lane", "claim-lost"),
        ("outline-lane", "setup"),
        ("outline-lane", "split-slice"),
        ("outline-lane", "task"),
        ("outline-slice", "claim-lost"),
        ("outline-slice", "setup"),
        ("outline-slice", "split-slice"),
        ("outline-slice", "task"),
        ("restack", "blocker-dropped"),
        ("restack", "claim-lost"),
        ("restack", "restack"),
        ("restack", "setup"),
        ("setup", "claim-lost"),
        ("setup", "claimed"),
        ("setup", "dirty"),
        ("setup", "review-blocked"),
        ("setup", "setup"),
        ("toy", "claim-lost"),
        ("toy-child", "claim-lost"),
        ("verify", "claim-lost"),
        ("verify", "setup"),
        ("verify", "verify"),
        ("verify", "verify-fix"),
        ("verify", "verify-fix-review"),
        ("verify", "verify-unrelated"),
})


class AnswerReadersTest(unittest.TestCase):
    def test_every_answerable_stop_of_the_shipped_procedures_has_a_reader_or_is_allowed(self):
        routes = inventory(PROCEDURES)
        new = sorted(key for key, route in routes.items() if route.unread and key not in ALLOWED)
        lines = [f"{key}: exits {sorted(routes[key].exits)}, readers {sorted(routes[key].readers)}" for key in new]
        self.assertEqual(new, [], "a stop whose answer can go unread before a reader:\n" + "\n".join(lines))

    def test_the_allowlist_only_shrinks(self):
        routes = inventory(PROCEDURES)
        stale = sorted(key for key in ALLOWED if key not in routes or not routes[key].unread)
        self.assertEqual(stale, [], "remove each key that gained a reader or left the inventory from ALLOWED")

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
