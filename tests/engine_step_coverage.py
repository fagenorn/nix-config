"""Step coverage of a test module, collected from the runs its own tests made.

A step is a pair of a procedure name and a step id: two procedures may each declare a step of one id.
A `StepCoverage` learns which tests the runner selected (`select`, called as a test is about to run:
a test the runner built but filtered out is never selected) and which steps the module's runs visited
(`record`, a union across calls). `check` compares the visited steps with the steps the shipped
procedures declare, but only when the runner selected every test of the module: a run of part of the
module checks nothing. `finish` is the module teardown: it counts the tests of a class whose
`setUpClass` skipped or failed as selected (the class was entered, its tests never ran), checks, and
resets the selection and the visits, so the next suite in the same interpreter starts clean.
A check judges only the procedures it names: a visited step of another procedure is ignored.
A coverage built with `only` (step ids, or `procedure.step` where two procedures share an id) judges as unvisited
just those steps of the procedures it names, so a procedure whose runs are spread over several modules is judged in
pieces; a visited step it does not declare is still refused against the procedure's whole file. `check_judged` holds
the pieces to one rule: every step of every procedure a coverage names is judged by at least one coverage.
Inside a part of the module's own member (the three suite runner variables name the part, the directory
its parts share and the member), a partial selection is written to that directory as the part's own file,
and a part that then finds every part's file checks their union, failing on a module test no part selected;
a selection that covers the module checks alone and writes nothing. A part takes no lock and waits for no
other part: the part that writes last sees every file. A part that ran only classes the module imports never
runs the module teardown, so the module's `part_finished` calls `finish_part`, which writes that part's file
and joins when no teardown did.
`test_ids` names the module's tests with a fresh loader, so a `-k` filter on the shared default loader
cannot narrow it, and leaves out each test a decorator skips: a decorator skip is part of the module's
shape, so the check then fails if the skip lost a step. It names only the tests of `base`.
Across modules, `check_scopes` holds the coverage modules to one rule: every procedure `deliver` reaches,
through `call` steps (or `default` and `outline`, the entries of no `--plan` and of `--plan outline`: the `ENTRIES`), is in the scope of at least one
module of `COVERAGE_MODULES`, every judged procedure is reachable from an entry, and every procedure file is
reachable or named in `UNREACHABLE`. A new coverage module is registered in `COVERAGE_MODULES` and in `modules`.
`toy` and `toy-child` are exempt because the engine refuses to run `toy` and nothing calls either; the exemption
fails once an entry reaches either or its file is gone.
"""

from __future__ import annotations

import importlib
import json
import os
import types
import unittest
from collections.abc import Iterable, Mapping
from pathlib import Path

from agent_tools.delivery.suite_runner import PART_DIR_ENV, PART_ENV, PART_MEMBER_ENV

Step = tuple[str, str]
PROCEDURE_NAMES = ("setup", "deliver", "direct", "verify", "land", "close-out")
UNREACHABLE = ("toy", "toy-child")
ENTRIES = ("deliver", "default", "outline")
COVERAGE_MODULES = (
    "tests.test_engine_stubbed_run_on_dotnet", "tests.test_engine_stubbed_planned_on_dotnet", "tests.test_engine_stubbed_planned_stops",
    "tests.test_engine_stubbed_review", "tests.test_engine_stubbed_review_fixes_on_dotnet",
    "tests.test_engine_stubbed_review_stops", "tests.test_engine_stubbed_review_early_on_dotnet", "tests.test_engine_verify",
    "tests.test_engine_verify_selection", "tests.test_engine_verify_continue", "tests.test_engine_verify_checks_continue",
    "tests.test_engine_stubbed_landing_on_dotnet", "tests.test_engine_stubbed_landing_stops_on_dotnet",
    "tests.test_engine_stubbed_close_out_on_dotnet", "tests.test_engine_stubbed_close_out_checks",
    "tests.test_engine_stubbed_close_out_continue_on_dotnet", "tests.test_engine_close_out_main_red_on_dotnet", "tests.test_engine_land_recovery_on_dotnet", "tests.test_engine_land_sweep_on_dotnet",
    "tests.test_engine_land_conflict_on_dotnet", "tests.test_engine_land_conflict_review", "tests.test_engine_land_red_check_on_dotnet",
    "tests.test_engine_land_red_check_stops", "tests.test_engine_land_unrelated_rerun", "tests.test_engine_land_lock_on_dotnet", "tests.test_engine_land_lock_wait_on_dotnet",
    "tests.test_engine_land_sync_verified_on_dotnet", "tests.test_engine_look_on_dotnet", "tests.test_engine_look_stops",
    "tests.test_engine_look_closed",
    "tests.test_engine_look_sync", "tests.test_engine_look_land_on_dotnet",
    "tests.test_engine_look_answer", "tests.test_engine_look_answer_on_dotnet", "tests.test_engine_land_answer",
    "tests.test_engine_look_moves", "tests.test_engine_look_shoot_on_dotnet", "tests.test_engine_verify_rounds",
    "tests.test_engine_verify_rounds_stops_on_dotnet",
    "tests.test_engine_verify_retest_on_dotnet", "tests.test_engine_verify_fix_review", "tests.test_engine_verify_fix_answer_on_dotnet",
    "tests.test_engine_outline_on_dotnet",
    "tests.test_engine_outline_build", "tests.test_engine_one_builder_on_dotnet", "tests.test_engine_outline_parallel_on_dotnet", "tests.test_engine_outline_route_steps", "tests.test_engine_plan_review_gate",
    "tests.test_engine_outline_refusal_on_dotnet",
    "tests.test_engine_default_entry_on_dotnet", "tests.test_engine_default_entry_continue", "tests.test_engine_slice_split_on_dotnet",
    "tests.test_engine_fail_proof_on_dotnet", "tests.test_engine_fail_proof_stop_on_dotnet", "tests.test_engine_prove_error_answer_on_dotnet",
    "tests.test_engine_prove_resolve_on_dotnet", "tests.test_engine_build_answer",
    "tests.test_engine_stubbed_stack_on_dotnet", "tests.test_engine_continue_sync",
    "tests.test_engine_setup_no_session", "tests.test_engine_mechanical_fix")


BaseTypes = type[unittest.TestCase] | tuple[type[unittest.TestCase], ...]


class StepCoverage:
    def __init__(self, procedures: Path, names: tuple[str, ...] = PROCEDURE_NAMES,
                 only: Iterable[str] | None = None) -> None:
        self._procedures = procedures
        self._names = names
        self._only = None if only is None else frozenset(only)
        self._selected: set[str] = set()
        self._recorded: set[Step] = set()
        self._finished = False

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def declared(self) -> set[Step]:
        """The steps this coverage judges: those of the procedures it names, narrowed to `only` when it was given."""
        return {(name, step) for name, step in self._file_steps()
                if self._only is None or step in self._only or f"{name}.{step}" in self._only}

    def _file_steps(self) -> set[Step]:
        return {(name, step["id"]) for name in self._names
                for step in json.loads((self._procedures / f"{name}.json").read_text("utf-8"))["steps"]}

    def select(self, test_id: str) -> None:
        self._selected.add(test_id)

    def reset(self) -> None:
        self._selected = set()
        self._recorded = set()

    def selected_ids(self) -> frozenset[str]:
        return frozenset(self._selected)

    def record(self, steps: Iterable[Step]) -> None:
        self._recorded.update(steps)

    def recorded(self) -> frozenset[Step]:
        return frozenset(self._recorded)

    def check(self, module_tests: Iterable[str]) -> None:
        if not set(module_tests) <= self._selected:
            return
        self._compare(self._recorded)

    def _compare(self, recorded: set[Step]) -> None:
        unvisited = sorted(f"{procedure}.{step}" for procedure, step in self.declared() - recorded)
        undeclared = sorted(f"{procedure}.{step}" for procedure, step in recorded - self._file_steps()
                             if procedure in self._names)
        if unvisited or undeclared:
            raise AssertionError(f"steps no run visited: {unvisited}; steps no procedure declares: {undeclared}")

    def _join(self, module_tests: set[str], part: tuple[int, int, Path]) -> None:
        number, parts, directory = part
        record = {"selected": sorted(self._selected), "recorded": sorted([p, s] for p, s in self._recorded)}
        directory.mkdir(parents=True, exist_ok=True)
        scratch = directory / f"{number}.tmp"
        scratch.write_text(json.dumps(record), "utf-8")
        os.replace(scratch, directory / f"{number}.json")
        if sorted(path.name for path in directory.glob("*.json")) != sorted(f"{n}.json" for n in range(1, parts + 1)):
            return
        records = [json.loads((directory / f"{n}.json").read_text("utf-8")) for n in range(1, parts + 1)]
        selected = {test_id for entry in records for test_id in entry["selected"]}
        if missing := sorted(module_tests - selected):
            raise AssertionError(f"tests no part selected: {missing}")
        self._compare({(procedure, step) for entry in records for procedure, step in entry["recorded"]})

    def finish_part(self, module: types.ModuleType, base: BaseTypes = unittest.TestCase) -> None:
        """The member's `part_finished`: `finish` for a part whose module teardown never ran."""
        if not self._finished and _part_of(module) is not None:
            self.finish(module, base)

    def finish(self, module: types.ModuleType, base: BaseTypes = unittest.TestCase) -> None:
        self._finished = True
        entered = [test for test in _flattened(unittest.TestLoader().loadTestsFromModule(module))
                   if vars(type(test)).get("_classSetupFailed")]
        try:
            self._selected.update(test.id() for test in entered)
            module_tests = test_ids(module, base)
            part = _part_of(module)
            if part is None or module_tests <= self._selected:
                self.check(module_tests)
            else:
                self._join(module_tests, part)
        finally:
            for test in entered:
                type(test)._classSetupFailed = False
            self.reset()


def _part_of(module: types.ModuleType) -> tuple[int, int, Path] | None:
    """The part number, the part count and the shared directory when this process is a part of the module's member."""
    part, directory, member = (os.environ.get(name, "") for name in (PART_ENV, PART_DIR_ENV, PART_MEMBER_ENV))
    path = getattr(module, "__file__", None)
    if not (part and directory and member and path) or Path(path).resolve() != Path(member).resolve():
        return None
    number, _, parts = part.partition("/")
    if not (number.isdigit() and parts.isdigit()):
        return None
    return int(number), int(parts), Path(directory)


def reachable(procedures: Path, entry: str = "deliver") -> tuple[str, ...]:
    seen = {entry}
    queue = [entry]
    while queue:
        name = queue.pop(0)
        path = procedures / f"{name}.json"
        if not path.is_file():
            raise AssertionError(f"procedure {name} has no file")
        for step in json.loads(path.read_text("utf-8"))["steps"]:
            if step.get("kind") == "call" and step["procedure"] not in seen:
                seen.add(step["procedure"])
                queue.append(step["procedure"])
    return tuple(sorted(seen))


def modules() -> tuple[types.ModuleType, ...]:
    # Imported here: each coverage module imports this one, so a top-level import would be circular.
    return tuple(importlib.import_module(name) for name in COVERAGE_MODULES)


def coverages() -> dict[str, StepCoverage]:
    return {module.__name__: module.STEPS for module in modules()}


def scopes() -> dict[str, tuple[str, ...]]:
    return {name: coverage.names for name, coverage in coverages().items()}


def check_judged(procedures: Path, judging: Iterable[StepCoverage]) -> None:
    """Every step of every procedure a coverage names is judged by at least one of `judging`."""
    judging = list(judging)
    judged = set().union(*(coverage.declared() for coverage in judging)) if judging else set()
    named = {name for coverage in judging for name in coverage.names}
    every = {(name, step["id"]) for name in named
             for step in json.loads((procedures / f"{name}.json").read_text("utf-8"))["steps"]}
    if unjudged := sorted(f"{procedure}.{step}" for procedure, step in every - judged):
        raise AssertionError(f"steps no coverage module judges: {unjudged}")


def check_scopes(procedures: Path, scopes: Mapping[str, tuple[str, ...]],
                 exempt: tuple[str, ...] = UNREACHABLE) -> None:
    files = {path.stem for path in procedures.glob("*.json")
             if path.is_file() and not path.name.endswith(".reply.json")}
    reach = {name for entry in ENTRIES for name in reachable(procedures, entry)}
    judged = {name for scope in scopes.values() for name in scope}
    groups = (
        ("procedures no stubbed-run module judges", reach - judged),
        ("procedures judged but not reachable from an entry", judged - reach),
        ("procedure files neither reachable from an entry nor exempt", files - reach - set(exempt)),
        ("exempt procedures an entry reaches or that are gone",
         {name for name in exempt if name in reach or name not in files}),
    )
    found = [f"{label}: {sorted(names)}" for label, names in groups if names]
    if found:
        raise AssertionError("; ".join(found))


def _flattened(suite: unittest.TestSuite) -> Iterable[unittest.TestCase]:
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _flattened(test)
        else:
            yield test


def test_ids(module: types.ModuleType, base: BaseTypes = unittest.TestCase) -> set[str]:
    ids = set()
    for test in _flattened(unittest.TestLoader().loadTestsFromModule(module)):
        method = getattr(test, test._testMethodName, None)
        skipped = getattr(test, "__unittest_skip__", False) or getattr(method, "__unittest_skip__", False)
        if isinstance(test, base) and not skipped:
            ids.add(test.id())
    return ids
