"""Contract tests for `engine check` (`agent_tools.delivery.engine`, #1508).

Runs the command as `python -m agent_tools.delivery.engine check` against the
shipped toy procedures and against one-mutation copies of them (agent-helpers
rule 5).
"""

from __future__ import annotations

import ast
import contextlib
import copy
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from unittest import mock

from agent_tools.delivery import engine, engine_core, engine_reply, engine_shell, procedure_check, procedure_terms
from agent_tools.delivery.engine_commands import LIFECYCLE_ARGV
from agent_tools.delivery.procedure_terms import CommandDeclaration, load_commands
from tests.engine_round_fixtures import ROUND_INPUTS, ROUND_REPLIES
from tests.engine_shipped_procedures import SHIPPED_PROCEDURES
from tests.engine_walks import exhaustive_edges, reply_schemas, step_outcomes, walk_edges
from tests.engine_stubbed_world import VALIDATOR_UNIMPORTABLE_ENGINE
from tests.guard_policy_world import install_platform_manifest_in_environ

setUpModule = install_platform_manifest_in_environ

REPO_ROOT = Path(__file__).resolve().parents[1]
PROCEDURES = REPO_ROOT / "python/agent_tools/delivery/procedures"
DELIVERY = REPO_ROOT / "python/agent_tools/delivery"


def compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"


class Verdict(dict):
    """A check verdict that equals any document with the same fields and a list of breaches.

    The breach list is the shipped tree's own measure, which a valid change may grow past a cap (a breach is reported,
    never refused), so a test over the shipped tree pins the verdict and the procedure names, and the list's presence.
    A test that pins breach contents builds its own fixture."""

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            try:
                other = json.loads(other)
            except ValueError:
                return False
        if not isinstance(other, dict) or not isinstance(other.get("breaches"), list):
            return False
        return {**self, "breaches": None} == {**other, "breaches": None}

    __hash__ = None


class VerdictText(str):
    """The wire form of a `Verdict`: equal to any check output the `Verdict` equals."""

    def __eq__(self, other: object) -> bool:
        return Verdict(json.loads(self)) == other


SHIPPED_DOCUMENT = Verdict({"breaches": [], "procedures": SHIPPED_PROCEDURES, "verdict": "ok"})
REPEAT_SCOPE_DOCUMENT = Verdict({"breaches": [], "refusals": [{"defect": "duplicate_step", "detail": "the step id 'scope' is used more than once.", "procedure": "toy", "step": "scope"}], "verdict": "refused"})
SHIPPED_OK = VerdictText(compact(SHIPPED_DOCUMENT))
REPEAT_SCOPE_REFUSED = VerdictText(compact(REPEAT_SCOPE_DOCUMENT))


def load(directory: Path, name: str) -> dict:
    return json.loads((Path(directory) / f"{name}.json").read_text(encoding="utf-8"))


def save(directory: Path, name: str, doc: dict) -> None:
    (Path(directory) / f"{name}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def step(doc: dict, step_id: str) -> dict:
    return next(item for item in doc["steps"] if item["id"] == step_id)


def broken_copy(mutate: Callable[[Path], None]) -> Path:
    directory = Path(tempfile.mkdtemp(prefix="engine-check-"))
    unittest.addModuleCleanup(shutil.rmtree, directory, ignore_errors=True)
    target = directory / "procedures"
    shutil.copytree(PROCEDURES, target)
    mutate(target)
    return target


def toy_closure() -> set[str]:
    """The file names of the toy procedures and everything they reference, found by following each step's `prompt`,
    `reply` and called `procedure` from `toy.json`. A verdict is judged across files only through a `call` step."""
    pending, files = ["toy"], set()
    while pending:
        name = pending.pop()
        if f"{name}.json" in files:
            continue
        files.add(f"{name}.json")
        for item in load(PROCEDURES, name)["steps"]:
            files.update(item[key] for key in ("prompt", "reply") if key in item)
            if "procedure" in item:
                pending.append(item["procedure"])
    return files


TOY_PROCEDURES = frozenset(name.removesuffix(".json") for name in toy_closure() if name.endswith(".json")
                           and not name.endswith(".reply.json"))


def toy_copy(mutate: Callable[[Path], None]) -> Path:
    """`broken_copy` of only the toy procedures and the prompts, replies and procedures they reference, in the same
    `<tmp>/procedures` layout. It is for a case whose refusals name only toy procedures: no shipped procedure outside
    the set is called by, or calls, the toy, so the verdict over the set is the verdict over the whole directory."""
    directory = Path(tempfile.mkdtemp(prefix="engine-check-"))
    unittest.addModuleCleanup(shutil.rmtree, directory, ignore_errors=True)
    target = directory / "procedures"
    target.mkdir()
    for name in sorted(toy_closure()):
        shutil.copy2(PROCEDURES / name, target / name)
    mutate(target)
    outside = {path.stem for path in PROCEDURES.glob("*.json")} - TOY_PROCEDURES
    shipped_outside = {name for path in target.glob("*.json")
                       for name in re.findall(r'"procedure"\s*:\s*"([^"]*)"', path.read_text(encoding="utf-8"))
                       if name in outside}
    assert not shipped_outside, f"the mutation calls shipped procedures {sorted(shipped_outside)}: use broken_copy"
    return target


def copy_for(case: "Case") -> Callable[[Callable[[Path], None]], Path]:
    """`toy_copy` when every procedure the case's refusals name is a toy procedure, else the full `broken_copy`."""
    return toy_copy if {procedure for procedure, _, _ in case.expected} <= TOY_PROCEDURES else broken_copy


def run_check(*args: str) -> tuple[int, str, str]:
    done = subprocess.run(
        [sys.executable, "-m", "agent_tools.delivery.engine", "check", *args],
        capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout, done.stderr


def check(directory: Path | None = None) -> tuple[int, str]:
    """`engine check`'s (exit code, stdout) without the child processes: `procedure_check.main` in this process, with
    the arguments `engine_check.verdict` passes it (the procedures directory, a `--project-command` per id of the
    project this test runs in, and the size caps on). `directory` None is the shipped procedures."""
    argv = [f"--procedures={PROCEDURES if directory is None else directory}",
            *(f"--project-command={name}" for name in engine_shell.check_project_commands())]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = procedure_check.main(argv)
    return code, out.getvalue()


def table_rows() -> list[str]:
    return re.findall(r'^\s+"([a-z0-9-]+)" = "[a-z_.]+";$',
                      (REPO_ROOT / "lib/agent-tools.nix").read_text(encoding="utf-8"), re.M)


def editing(name: str, change: Callable[[dict], None]) -> Callable[[Path], None]:
    def mutate(directory: Path) -> None:
        doc = load(directory, name)
        change(doc)
        save(directory, name, doc)
    return mutate


GROUNDED = {"member": "summary", "worktree": "run.issue", "branch": "run.issue"}


@dataclass(frozen=True)
class Case:
    name: str
    mutate: Callable[[Path], None]
    expected: list[tuple[str, str | None, str]]


def _set(target: Callable[[dict], dict], key: str, value: object) -> Callable[[dict], None]:
    def change(toy: dict) -> None:
        target(toy)[key] = value
    return change


def _repeat_scope(toy: dict) -> None:
    toy["steps"].append(copy.deepcopy(step(toy, "scope")))


def _add_version(toy: dict) -> None:
    toy["version"] = 1


def _unknown_need(toy: dict) -> None:
    toy["stops"]["needs-owner"]["need"] = "someday"


def _write_broken_child(directory: Path) -> None:
    (directory / "toy-child.json").write_text("{", encoding="utf-8")


def _reroute_tally(toy: dict) -> None:
    step(toy, "tally")["on"]["revise"] = "redraft"


def _reenter_nowhere(toy: dict) -> None:
    toy["stops"]["needs-owner"]["reenter"] = "nope"


def _stop_reenters_a_repair_step_that_returns_to_scope(toy: dict) -> None:
    toy["stops"]["needs-owner"]["reenter"] = "repair"
    toy["steps"].append({"id": "repair", "stage": "setup", "kind": "command",
                         "command": "diff-scope", "holds": "run", "in": ["run.range"],
                         "on": {"ok": "scope", "failed": "done"}})


def _exhausted_scope_hands_over_to_the_repair_a_stop_enters(toy: dict) -> None:
    toy["stops"]["needs-owner"]["reenter"] = "repair"
    toy["steps"].append({"id": "repair", "stage": "setup", "kind": "command",
                         "command": "diff-scope", "holds": "run", "in": ["run.range"],
                         "max_visits": 2,
                         "on": {"ok": "scope", "failed": "done", "refused": "done", "exhausted": "done"}})
    step(toy, "scope")["on"]["exhausted"] = "repair"
    step(toy, "children")["on"]["exhausted"] = "done"


def _undeclared_command(toy: dict) -> None:
    step(toy, "scope")["command"] = next(
        key for key, declaration in sorted(procedure_terms.load_commands().items())
        if declaration is None)


def _editing_draft_reply(change: Callable[[dict], None]) -> Callable[[Path], None]:
    def mutate(directory: Path) -> None:
        path = directory / "toy-draft.reply.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        change(schema)
        path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
    return mutate


def _drop_outcome_enum(schema: dict) -> None:
    del schema["properties"]["status"]["enum"]


def _outcome_not_required(schema: dict) -> None:
    schema["required"].remove("status")


def _add_orphan(toy: dict) -> None:
    toy["steps"].append({"id": "orphan", "stage": "building", "kind": "command",
                         "command": "diff-scope", "holds": "run",
                         "in": ["draft.summary"],
                         "on": {"ok": "done", "failed": "done", "refused": "done"}})


def _claim_reaches_done_only_through_exhausted(child: dict) -> None:
    claim = step(child, "claim")
    claim["on"] = {outcome: "child-stop" for outcome in claim["on"]}
    claim["on"]["exhausted"] = "done"


def _add_enum_outcome(schema: dict) -> None:
    schema["properties"]["status"]["enum"].append("abandoned")


def _without(target: Callable[[dict], dict], key: str) -> Callable[[dict], None]:
    def change(toy: dict) -> None:
        del target(toy)[key]
    return change


def _drop_on(step_id: str, outcome: str) -> Callable[[dict], None]:
    def change(toy: dict) -> None:
        step(toy, step_id)["on"].pop(outcome, None)
    return change


def _no_reply_reply_value(schema: dict) -> None:
    schema["properties"]["status"]["enum"].append("no-reply")


def _pass_set_with_no_reply(toy: dict) -> None:
    step(toy, "review")["members"][0]["pass"].append("no-reply")


def _unbound_the_loop(toy: dict) -> None:
    for step_id in ("draft", "review", "tally"):
        del step(toy, step_id)["max_visits"]


def _pass_set_with_maybe(toy: dict) -> None:
    step(toy, "review")["members"][0]["pass"] = ["approve", "maybe"]


def _append_in(step_id: str, path: str) -> Callable[[dict], None]:
    def change(toy: dict) -> None:
        step(toy, step_id)["in"].append(path)
    return change


def _drop_holder_input(toy: dict) -> None:
    toy["inputs"].remove("holder")


def _items_not_required(schema: dict) -> None:
    schema["required"].remove("items")


def _append_to_review_prompt(directory: Path) -> None:
    with (directory / "toy-review.md").open("a", encoding="utf-8") as prompt:
        prompt.write("\n{{draft.items}}\n")


def _link_outside(name: str) -> Callable[[Path], None]:
    """Replace one file of the procedure directory with a symlink to a copy outside it."""
    def mutate(directory: Path) -> None:
        outside = directory.parent / f"outside-{name}"
        outside.write_bytes((directory / name).read_bytes())
        (directory / name).unlink()
        (directory / name).symlink_to(outside)
    return mutate


def _write_bytes(name: str, data: bytes) -> Callable[[Path], None]:
    def mutate(directory: Path) -> None:
        (directory / name).write_bytes(data)
    return mutate


def _two_exhausted_steps_hand_over(child: dict) -> None:
    child["steps"] = [
        {"id": own, "stage": "building", "kind": "command", "command": "diff-scope",
         "holds": "run", "in": ["run.item"], "max_visits": 1,
         "on": {"ok": own, "failed": "done", "refused": "done", "exhausted": other}}
        for own, other in (("a", "b"), ("b", "a"))]
    for stop in child["stops"].values():
        stop["reenter"] = "a"


def _exhausted_and_ordinary_edges_loop(child: dict) -> None:
    def make(own: str, ok: str, exhausted: str | None, bound: bool) -> dict:
        on = {"ok": ok, "failed": "done", "refused": "done"}
        if exhausted is not None:
            on["exhausted"] = exhausted
        item = {"id": own, "stage": "building", "kind": "command", "command": "diff-scope",
                "holds": "run", "in": ["run.item"], "on": on}
        if bound:
            item["max_visits"] = 1
        return item
    child["steps"] = [make("a", "a", "b", True), make("b", "b", "c", True), make("c", "a", None, False)]
    for stop in child["stops"].values():
        stop["reenter"] = "a"


def _no_claim_lost_stop(toy: dict) -> None:
    del toy["stops"]["claim-lost"]
    step(toy, "children")["on"]["claim-lost"] = "needs-owner"


def _recovery(child: dict) -> None:
    child["steps"].append(
        {"id": "recover", "stage": "building", "kind": "command", "command": "diff-scope",
         "holds": "run", "in": ["run.item"],
         "on": {"ok": "done", "failed": "child-stop", "refused": "child-stop"}})
    child["stops"]["claim-lost"]["reenter"] = "recover"


def _recovery_without_a_mutating_step(child: dict) -> None:
    _recovery(child)
    del step(child, "claim")["mutates"]
    del step(child, "claim")["check"]


def _recovery_without_a_keep_alive(child: dict) -> None:
    _recovery(child)
    del child["keep_alive"]


def _recovery_reading(path: str) -> Callable[[dict], None]:
    """toy-child as a -> b (mutates) -> done, whose `claim-lost` re-enters `r`, a step reading `path`."""
    def edit(child: dict) -> None:
        def command(name: str, reads: str, on: dict, **more: object) -> dict:
            return {"id": name, "stage": "building", "kind": "command", "command": "diff-scope",
                    "holds": "run", "in": [reads], "on": on, **more}
        done = {"ok": "done", "failed": "child-stop", "refused": "child-stop"}
        child["steps"] = [command("a", "run.item", {"ok": "b", "failed": "child-stop", "refused": "child-stop"}),
                          command("b", "run.item", done, mutates=True,
                                                  check={"command": "diff-scope"}), command("r", path, done)]
        child["stops"]["child-stop"]["reenter"] = "a"
        child["stops"]["claim-lost"]["reenter"] = "r"
    return edit


def _first_step_recovery_reading(path: str) -> Callable[[dict], None]:
    def edit(child: dict) -> None:
        _recovery(child)
        step(child, "recover")["in"] = [path]
    return edit


def _no_reply_to_review(toy: dict) -> None:
    step(toy, "draft")["on"]["no-reply"] = "review"


def _exhausted_stop(toy: dict) -> None:
    toy["stops"]["exhausted"] = {"need": "retry", "reenter": "draft"}


def _quota_wait_stop(toy: dict) -> None:
    toy["stops"]["quota-wait"] = {"need": "retry", "reenter": "draft"}


def _tool_denied_stop(toy: dict) -> None:
    toy["stops"]["tool-denied"] = {"need": "retry", "reenter": "draft"}


def _worktree_on_a_reviewer(toy: dict) -> None:
    step(toy, "review-a")["in"].append("run.issue")
    step(toy, "review-a")["worktree"] = {"path": "run.issue", "branch": "run.issue"}


def _worktree_of(path: str, branch: str) -> Callable[[dict], None]:
    def change(toy: dict) -> None:
        step(toy, "draft")["worktree"] = {"path": path, "branch": branch}
    return change


def _superseded_stop(toy: dict) -> None:
    toy["stops"]["superseded"] = {"need": "retry", "reenter": "draft"}


def _engine_fault_stop(toy: dict) -> None:
    toy["stops"]["engine-fault"] = {"need": "retry", "reenter": "draft"}


def _unread_answer_stop(toy: dict) -> None:
    toy["stops"]["unread-answer"] = toy["stops"].pop("needs-owner")
    for item in toy["steps"]:
        if "on" in item:
            item["on"] = {outcome: "unread-answer" if target == "needs-owner" else target
                          for outcome, target in item["on"].items()}


def _entry_id_with_newline(toy: dict) -> None:
    step(toy, "scope")["id"] = "scope\n"


def _exhausted_reply_value(schema: dict) -> None:
    schema["properties"]["status"]["enum"].append("exhausted")


def _each_over(path: str) -> Callable[[dict], None]:
    def change(toy: dict) -> None:
        children = step(toy, "children")
        children["in"] = [path]
        children["each"] = path
    return change


def _scope_reads_a_round(path: str) -> Callable[[dict], None]:
    """The toy's `scope` step is a `verify-rounds round` read, and its `children` step runs over `path`."""
    def change(toy: dict) -> None:
        scope = step(toy, "scope")
        scope.update(command="verify-rounds", subcommand="round",
                     on={"passed": "draft", "retest": "draft", "fix": "draft", "spent": "needs-owner",
                         "verify": "needs-owner", "error": "needs-owner", "refused": "needs-owner"})
        _each_over(path)(toy)
    return change


def _drop_first_pass_set(toy: dict) -> None:
    del step(toy, "review")["members"][0]["pass"]


def _no_reply_reaches_the_reviewers(toy: dict) -> None:
    step(toy, "draft")["on"]["no-reply"] = "review"


def _summary_with_max_length(schema: dict) -> None:
    schema["properties"]["summary"] = {"type": "string", "maxLength": 1}


def _out_of_bounds_stop(toy: dict) -> None:
    toy["stops"]["out-of-bounds"] = {"need": "retry", "reenter": "draft"}


def _out_of_bounds_reply_value(schema: dict) -> None:
    schema["properties"]["status"]["enum"].append("out-of-bounds")


def _bound_route_to_review(toy: dict) -> None:
    step(toy, "draft")["on"]["out-of-bounds"] = "review"


def _exhausted_route_to_children(toy: dict) -> None:
    step(toy, "draft")["on"]["exhausted"] = "children"


def _bound_retries_and_exhausted_route_to_children(toy: dict) -> None:
    _exhausted_route_to_children(toy)
    step(toy, "draft")["on"]["out-of-bounds"] = "draft"


CASES = [
    Case("undefined_step_field",
         editing("toy", _set(lambda toy: step(toy, "draft"), "timeout", 5)),
         [("toy", "draft", "undefined_field")]),
    Case("version_member_in_header", editing("toy", _add_version),
         [("toy", None, "undefined_field")]),
    Case("stage_outside_the_list",
         editing("toy", _set(lambda toy: step(toy, "draft"), "stage", "testing")),
         [("toy", "draft", "unknown_stage")]),
    Case("repeated_step_id", editing("toy", _repeat_scope),
         [("toy", "scope", "duplicate_step")]),
    Case("zero_max_visits",
         editing("toy", _set(lambda toy: step(toy, "draft"), "max_visits", 0)),
         [("toy", "draft", "invalid_field")]),
    Case("unsupported_format", editing("toy", _set(lambda toy: toy, "format", 2)),
         [("toy", None, "invalid_field")]),
    Case("unknown_need", editing("toy", _unknown_need),
         [("toy", None, "invalid_field")]),
    Case("claim_lost_stop_that_waits_on_someone",
         editing("toy", lambda toy: toy["stops"]["claim-lost"].update(need="owner-decision")),
         [("toy", None, "invalid_field")]),
    Case("claim_lost_stop_that_is_a_round_stop",
         editing("toy", lambda toy: toy["stops"]["claim-lost"].update(round="draft.keys")),
         [("toy", None, "invalid_field")]),
    Case("group_member_with_on",
         editing("toy", _set(lambda toy: step(toy, "review-a"), "on", {"approve": "tally"})),
         [("toy", "review-a", "invalid_field")]),
    Case("unreadable_child", _write_broken_child,
         [("toy-child", None, "unreadable_procedure")]),
    Case("keep_alive_reads_a_step_result",
         editing("toy", _set(lambda toy: toy["keep_alive"], "in", ["draft.summary"])),
         [("toy", None, "invalid_field")]),
    Case("transition_to_a_missing_step", editing("toy", _reroute_tally),
         [("toy", "tally", "unknown_target")]),
    Case("stop_reenters_a_missing_step", editing("toy", _reenter_nowhere),
         [("toy", None, "unknown_target")]),
    Case("stop_pinned_with_a_non_bool",
         editing("toy", lambda toy: toy["stops"]["needs-owner"].update(pinned="yes")),
         [("toy", None, "invalid_field")]),
    Case("stop_answerable_true",
         editing("toy", lambda toy: toy["stops"]["needs-owner"].update(answerable=True)),
         [("toy", None, "invalid_field")]),
    Case("stop_answerable_on_a_retry_stop",
         editing("toy", lambda toy: toy["stops"]["step-failed"].update(answerable=False)),
         [("toy", None, "invalid_field")]),
    Case("stop_again_not_a_list",
         editing("toy", lambda toy: toy["stops"]["needs-owner"].update(again="draft")),
         [("toy", None, "invalid_field")]),
    Case("stop_again_empty",
         editing("toy", lambda toy: toy["stops"]["needs-owner"].update(again=[])),
         [("toy", None, "invalid_field")]),
    Case("stop_again_names_no_step",
         editing("toy", lambda toy: toy["stops"]["needs-owner"].update(again=["nowhere"])),
         [("toy", None, "unknown_target")]),
    Case("unknown_command_id",
         editing("toy", _set(lambda toy: step(toy, "scope"), "command", "nope")),
         [("toy", "scope", "unknown_command")]),
    Case("unknown_keep_alive",
         editing("toy", _set(lambda toy: toy["keep_alive"], "command", "nope")),
         [("toy", None, "unknown_command")]),
    Case("keep_alive_without_a_claim_lost_stop", editing("toy", _no_claim_lost_stop),
         [("toy", None, "missing_claim_lost")]),
    Case("claim_lost_recovery_without_a_mutating_step",
         editing("toy-child", _recovery_without_a_mutating_step),
         [("toy-child", "recover", "unreachable_step")]),
    Case("claim_lost_recovery_without_a_keep_alive",
         editing("toy-child", _recovery_without_a_keep_alive),
         [("toy-child", "recover", "unreachable_step")]),
    Case("claim_lost_recovery_reads_the_result_of_the_step_it_guards",
         editing("toy-child", _recovery_reading("b.anything")),
         [("toy-child", "r", "unproduced_input")]),
    Case("claim_lost_recovery_reads_the_result_of_the_first_step_it_guards",
         editing("toy-child", _first_step_recovery_reading("claim.verdict")),
         [("toy-child", "recover", "unproduced_input")]),
    Case("subcommand_on_a_plain_command",
         editing("toy", _set(lambda toy: step(toy, "scope"), "subcommand", "run")),
         [("toy", "scope", "unknown_command")]),
    Case("command_without_declared_verdicts", editing("toy", _undeclared_command),
         [("toy", "scope", "undeclared_verdicts")]),
    Case("subcommand_without_declared_verdicts",
         editing("toy-child", _set(lambda toy: step(toy, "claim"), "subcommand", "land")),
         [("toy-child", "claim", "undeclared_verdicts")]),
    Case("unknown_role",
         editing("toy", _set(lambda toy: step(toy, "review-b"), "role", "auditor")),
         [("toy", "review-b", "unknown_role")]),
    Case("missing_prompt_file",
         editing("toy", _set(lambda toy: step(toy, "draft"), "prompt", "toy-nope.md")),
         [("toy", "draft", "missing_prompt")]),
    Case("missing_reply_schema",
         editing("toy", _set(lambda toy: step(toy, "draft"), "reply", "toy-nope.reply.json")),
         [("toy", "draft", "missing_reply")]),
    Case("reply_without_outcome_enum", _editing_draft_reply(_drop_outcome_enum),
         [("toy", "draft", "invalid_reply")]),
    Case("reply_outcome_not_required", _editing_draft_reply(_outcome_not_required),
         [("toy", "draft", "invalid_reply")]),
    *(Case(f"nonblank_{name}", editing("toy", _set(lambda toy: step(toy, "draft"), "nonblank", rule)),
           [("toy", "draft", defect)]) for name, rule, defect in (
        ("outcome_outside_the_enum", {"nope": ["summary"]}, "invalid_reply"),
        ("member_not_a_required_string", {"drafted": ["items"]}, "invalid_reply"),
        ("member_not_in_the_schema", {"drafted": ["absent"]}, "invalid_reply"),
        ("empty_object", {}, "invalid_field"),
        ("empty_member_list", {"drafted": []}, "invalid_field"),
        ("not_an_object", ["summary"], "invalid_field"))),
    *(Case(f"refuse_{name}", editing("toy", _set(lambda toy: step(toy, "draft"), "refuse", rule)),
           [("toy", "draft", defect)]) for name, rule, defect in (
        ("outcome_outside_the_enum", {"nope": ["run.issue"]}, "invalid_reply"),
        ("path_not_in_the_steps_in", {"stuck": ["run.range"]}, "invalid_reply"),
        ("empty_object", {}, "invalid_field"),
        ("empty_path_list", {"stuck": []}, "invalid_field"),
        ("repeated_path", {"stuck": ["run.issue", "run.issue"]}, "invalid_field"),
        ("not_an_object", ["run.issue"], "invalid_field"))),
    *(Case(f"grounded_{name}", editing("toy", _set(lambda toy: step(toy, "draft"), "grounded", rule)),
           [("toy", "draft", defect)]) for name, rule, defect in (
        ("outcome_outside_the_enum", {"nope": GROUNDED}, "invalid_reply"),
        ("member_not_a_required_string", {"drafted": {**GROUNDED, "member": "items"}}, "invalid_reply"),
        ("member_not_in_the_schema", {"drafted": {**GROUNDED, "member": "absent"}}, "invalid_reply"),
        ("worktree_not_in_the_steps_in", {"drafted": {**GROUNDED, "worktree": "run.range"}}, "invalid_reply"),
        ("branch_not_in_the_steps_in", {"drafted": {**GROUNDED, "branch": "run.range"}}, "invalid_reply"),
        ("empty_object", {}, "invalid_field"),
        ("a_part_missing", {"drafted": {"member": "summary", "worktree": "run.issue"}}, "invalid_field"),
        ("an_extra_part", {"drafted": {**GROUNDED, "path": "run.issue"}}, "invalid_field"),
        ("outcome_not_an_object", {"drafted": ["summary"]}, "invalid_field"),
        ("not_an_object", ["summary"], "invalid_field"))),
    Case("unknown_grader",
         editing("toy", _set(lambda toy: step(toy, "tally"), "grader", "nope")),
         [("toy", "tally", "unknown_grader")]),
    Case("missing_child_procedure",
         editing("toy", _set(lambda toy: step(toy, "children"), "procedure", "toy-nope")),
         [("toy", "children", "missing_procedure")]),
    Case("unreachable_step", editing("toy", _add_orphan),
         [("toy", "orphan", "unreachable_step")]),
    Case("unreachable_done",
         editing("toy", _set(lambda toy: step(toy, "children")["on"], "done", "needs-owner")),
         [("toy", None, "unreachable_done")]),
    Case("done_only_through_an_impossible_exhausted",
         editing("toy-child", _claim_reaches_done_only_through_exhausted),
         [("toy-child", None, "unreachable_done")]),
    Case("reply_enum_outcome_unmapped", _editing_draft_reply(_add_enum_outcome),
         [("toy", "draft", "unmapped_outcome")]),
    Case("command_verdict_unmapped",
         editing("toy-child", _without(lambda toy: step(toy, "claim")["on"], "stale")),
         [("toy-child", "claim", "unmapped_outcome")]),
    Case("grader_outcome_unmapped",
         editing("toy", _without(lambda toy: step(toy, "tally")["on"], "revise")),
         [("toy", "tally", "unmapped_outcome")]),
    Case("exhausted_unmapped_on_a_cycle",
         editing("toy", _without(lambda toy: step(toy, "review")["on"], "exhausted")),
         [("toy", "review", "unmapped_outcome")]),
    Case("exhausted_unmapped_on_a_cycle_a_stop_closes",
         editing("toy", _stop_reenters_a_repair_step_that_returns_to_scope),
         [("toy", "scope", "unmapped_outcome"), ("toy", "repair", "unmapped_outcome"),
          ("toy", "children", "unmapped_outcome")]),
    Case("exhausted_target_reenters_a_loop_a_stop_closes",
         editing("toy", _exhausted_scope_hands_over_to_the_repair_a_stop_enters),
         [("toy", "scope", "unbounded_cycle")]),
    Case("group_blocked_unmapped",
         editing("toy", _without(lambda toy: step(toy, "review")["on"], "blocked")),
         [("toy", "review", "unmapped_outcome")]),
    Case("child_stop_unmapped",
         editing("toy", _without(lambda toy: step(toy, "children")["on"], "child-stop")),
         [("toy", "children", "unmapped_outcome")]),
    Case("cycle_without_a_bound", editing("toy", _unbound_the_loop),
         [("toy", "draft", "unbounded_cycle")]),
    Case("exhausted_reenters_its_loop",
         editing("toy", _set(lambda toy: step(toy, "draft")["on"], "exhausted", "review")),
         [("toy", "draft", "unbounded_cycle")]),
    Case("outcome_the_step_cannot_produce",
         editing("toy", _set(lambda toy: step(toy, "draft")["on"], "maybe", "review")),
         [("toy", "draft", "unknown_outcome")]),
    Case("pass_set_outcome_the_member_cannot_produce", editing("toy", _pass_set_with_maybe),
         [("toy", "review", "unknown_outcome")]),
    Case("input_not_produced_on_every_route",
         editing("toy", _set(lambda toy: step(toy, "scope")["on"], "failed", "children")),
         [("toy", "children", "unmapped_outcome"), ("toy", "children", "unproduced_input")]),
    Case("input_produced_only_later",
         editing("toy", _set(lambda toy: step(toy, "scope"), "in", ["run.range", "draft.summary"])),
         [("toy", "scope", "unproduced_input")]),
    Case("undeclared_run_input", editing("toy", _append_in("children", "run.ticket")),
         [("toy", "children", "unproduced_input")]),
    Case("keep_alive_reads_an_undeclared_input", editing("toy", _drop_holder_input),
         [("toy", None, "unproduced_input")]),
    Case("member_the_schema_lacks", editing("toy", _append_in("children", "draft.nope")),
         [("toy", "children", "unknown_member")]),
    Case("consumed_member_not_required", _editing_draft_reply(_items_not_required),
         [("toy", "children", "unknown_member")]),
    Case("placeholder_outside_in", _append_to_review_prompt,
         [("toy", "review-a", "unknown_placeholder")]),
    Case("prompt_symlinked_outside_the_directory", _link_outside("toy-draft.md"),
         [("toy", "draft", "missing_prompt")]),
    Case("reply_symlinked_outside_the_directory", _link_outside("toy-draft.reply.json"),
         [("toy", "draft", "missing_reply")]),
    Case("procedure_symlinked_outside_the_directory", _link_outside("toy-child.json"),
         [("toy-child", None, "unreadable_procedure")]),
    Case("prompt_that_is_not_utf8", _write_bytes("toy-draft.md", b"\xff\xfe"),
         [("toy", "draft", "missing_prompt")]),
    Case("procedure_nested_too_deeply", _write_bytes("toy-child.json", b"[" * 2000 + b"]" * 2000),
         [("toy-child", None, "unreadable_procedure")]),
    Case("exhausted_steps_hand_over_to_each_other",
         editing("toy-child", _two_exhausted_steps_hand_over),
         [("toy-child", "a", "unbounded_cycle")]),
    Case("exhausted_and_ordinary_edges_loop_for_ever",
         editing("toy-child", _exhausted_and_ordinary_edges_loop),
         [("toy-child", "a", "unbounded_cycle")]),
    Case("step_id_with_a_trailing_newline", editing("toy", _entry_id_with_newline),
         [("toy", "scope\n", "invalid_field")]),
    Case("stop_named_exhausted", editing("toy", _exhausted_stop),
         [("toy", None, "invalid_field")]),
    Case("stop_named_quota_wait", editing("toy", _quota_wait_stop),
         [("toy", None, "invalid_field")]),
    Case("stop_named_tool_denied", editing("toy", _tool_denied_stop),
         [("toy", None, "invalid_field")]),
    Case("worktree_on_a_reviewer_step", editing("toy", _worktree_on_a_reviewer),
         [("toy", "review-a", "invalid_field")]),
    Case("worktree_path_not_an_input", editing("toy", _worktree_of("draft.nowhere", "run.issue")),
         [("toy", "draft", "invalid_field")]),
    Case("worktree_branch_not_an_input", editing("toy", _worktree_of("run.issue", "draft.nowhere")),
         [("toy", "draft", "invalid_field")]),
    Case("worktree_not_an_object", editing("toy", _set(lambda toy: step(toy, "draft"), "worktree", "run.issue")),
         [("toy", "draft", "invalid_field")]),
    Case("stop_named_superseded",editing("toy", _superseded_stop),
         [("toy", None, "invalid_field")]),
    Case("stop_named_unread_answer", editing("toy", _unread_answer_stop),
         [("toy", None, "invalid_field")]),
    Case("stop_named_engine_fault", editing("toy", _engine_fault_stop),
         [("toy", None, "invalid_field")]),
    Case("no_reply_to_a_reader_of_the_reply", editing("toy", _no_reply_to_review),
         [("toy", "children", "unproduced_input"), ("toy", "review-a", "unproduced_input"),
          ("toy", "review-b", "unproduced_input")]),
    Case("reply_enum_value_named_exhausted", _editing_draft_reply(_exhausted_reply_value),
         [("toy", "draft", "invalid_reply")]),
    Case("each_over_a_string", editing("toy", _each_over("draft.summary")),
         [("toy", "children", "each_not_a_list")]),
    Case("each_over_a_run_input", editing("toy", _each_over("run.issue")),
         [("toy", "children", "each_not_a_list")]),
    Case("each_over_a_decide_verdict", editing("toy", _each_over("tally.verdict")),
         [("toy", "children", "each_not_a_list")]),
    Case("each_over_a_command_string", editing("toy", _each_over("scope.range")),
         [("toy", "children", "each_not_a_list")]),
    Case("each_over_a_list_of_another_subcommand", editing("toy", _scope_reads_a_round("scope.changed_paths")),
         [("toy", "children", "each_not_a_list")]),
    Case("each_over_a_missing_member", editing("toy", _each_over("draft.missing")),
         [("toy", "children", "unknown_member")]),
    Case("group_pass_unmapped",
         editing("toy", _without(lambda toy: step(toy, "review")["on"], "pass")),
         [("toy", "review", "unmapped_outcome")]),
    Case("call_done_unmapped",
         editing("toy", _set(lambda toy: step(toy, "children"), "on", {"child-stop": "done"})),
         [("toy", "children", "unmapped_outcome")]),
    Case("group_member_without_a_pass_set", editing("toy", _drop_first_pass_set),
         [("toy", "review", "invalid_field")]),
    Case("parallel_below_one",
         editing("toy", _set(lambda toy: step(toy, "children"), "parallel", 0)),
         [("toy", "children", "invalid_field")]),
    Case("step_without_holds",
         editing("toy", _without(lambda toy: step(toy, "scope"), "holds")),
         [("toy", "scope", "invalid_field")]),
    Case("holds_outside_the_four_values",
         editing("toy", _set(lambda toy: step(toy, "scope"), "holds", "forever")),
         [("toy", "scope", "invalid_field")]),
    Case("holds_head_is_retired",
         editing("toy", _set(lambda toy: step(toy, "scope"), "holds", "head")),
         [("toy", "scope", "invalid_field")]),
    Case("read_hold_on_an_agent_step",
         editing("toy", _set(lambda toy: step(toy, "draft"), "holds", "read")),
         [("toy", "draft", "invalid_field")]),
    Case("read_hold_on_a_mutating_command",
         editing("toy-child", _set(lambda toy: step(toy, "claim"), "holds", "read")),
         [("toy-child", "claim", "invalid_field")]),
    Case("group_member_without_holds",
         editing("toy", _without(lambda toy: step(toy, "review-a"), "holds")),
         [("toy", "review-a", "invalid_field")]),
    Case("mutating_command_without_check",
         editing("toy-child", _without(lambda toy: step(toy, "claim"), "check")),
         [("toy-child", "claim", "invalid_field")]),
    Case("check_on_a_step_that_does_not_mutate",
         editing("toy", _set(lambda toy: step(toy, "scope"), "check", {"command": "diff-scope"})),
         [("toy", "scope", "invalid_field")]),
    Case("check_that_is_not_an_object",
         editing("toy-child", _set(lambda toy: step(toy, "claim"), "check", "forge-claim")),
         [("toy-child", "claim", "invalid_field")]),
    Case("check_with_an_undefined_member",
         editing("toy-child", _set(lambda toy: step(toy, "claim")["check"], "timeout", 5)),
         [("toy-child", "claim", "undefined_field")]),
    Case("check_with_an_unknown_command",
         editing("toy-child", _set(lambda toy: step(toy, "claim")["check"], "command", "nope")),
         [("toy-child", "claim", "unknown_command")]),
    Case("agent_step_without_no_reply", editing("toy", _drop_on("draft", "no-reply")),
         [("toy", "draft", "unmapped_outcome")]),
    Case("reply_enum_value_named_no_reply", _editing_draft_reply(_no_reply_reply_value),
         [("toy", "draft", "invalid_reply")]),
    Case("pass_set_naming_no_reply", editing("toy", _pass_set_with_no_reply),
         [("toy", "review", "unknown_outcome")]),
    Case("no_reply_edge_to_steps_reading_the_empty_result",
         editing("toy", _no_reply_reaches_the_reviewers),
         [("toy", "review-a", "unproduced_input"), ("toy", "review-b", "unproduced_input"),
          ("toy", "children", "unproduced_input")]),
    Case("reply_schema_outside_the_subset",
         _editing_draft_reply(_summary_with_max_length),
         [("toy", "draft", "unsupported_reply")]),
    Case("agent_step_without_out_of_bounds",
         editing("toy", _without(lambda toy: step(toy, "draft")["on"], "out-of-bounds")),
         [("toy", "draft", "unmapped_outcome")]),
    Case("reply_enum_value_named_out_of_bounds", _editing_draft_reply(_out_of_bounds_reply_value),
         [("toy", "draft", "invalid_reply")]),
    Case("stop_named_out_of_bounds", editing("toy", _out_of_bounds_stop),
         [("toy", None, "invalid_field")]),
    Case("bound_route_reaches_a_reply_reader", editing("toy", _bound_route_to_review),
         [("toy", "review-a", "unproduced_input"), ("toy", "review-b", "unproduced_input"),
          ("toy", "children", "unproduced_input")]),
    Case("exhausted_route_after_a_retried_bound_reaches_a_reply_reader",
         editing("toy", _bound_retries_and_exhausted_route_to_children),
         [("toy", "children", "unproduced_input")]),
    Case("step_overrides_a_bound",
         editing("toy", _set(lambda toy: step(toy, "draft"), "max_turns", 5)),
         [("toy", "draft", "undefined_field")]),
]

SIDE_EFFECT_SCRIPT = r"""
import contextlib, io, json, os, socket, subprocess, sys
from unittest import mock

assert not any(m == "agent_tools" or m.startswith("agent_tools.") for m in sys.modules)
targets = {
    "Popen": (subprocess, "Popen"),
    "posix_spawn": (os, "posix_spawn"),
    "posix_spawnp": (os, "posix_spawnp"),
    "fork": (os, "fork"),
    "system": (os, "system"),
    "socket": (socket, "socket"),
}
mocks = {}
for name, (owner, attribute) in targets.items():
    mocks[name] = mock.patch.object(owner, attribute, side_effect=AssertionError("side effect")).start()

import agent_tools.delivery.procedure_check as procedure_check

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    first = procedure_check.main([f"--procedures={sys.argv[1]}"])
    second = procedure_check.main([f"--procedures={sys.argv[2]}"])
sys.__stdout__.write(json.dumps({"called": sorted(n for n, m in mocks.items() if m.called),
                                 "codes": [first, second]}) + "\n")
"""


def _refused_over_a_cap_and_running_a_project_command(directory: Path) -> None:
    """A copy the check refuses, whose prompt is over its cap and whose scope step runs `conformance`, a command only
    the project (not the platform) declares."""
    editing("toy", lambda toy: (_add_orphan(toy), step(toy, "scope").update(command="conformance")))(directory)
    (directory / "toy-review.md").write_text("x" * 9000, encoding="utf-8")


class InProcessCheckTest(unittest.TestCase):
    def test_the_in_process_check_answers_what_engine_check_answers(self):
        broken = broken_copy(_refused_over_a_cap_and_running_a_project_command)
        for name, directory, want in (("shipped", None, 0), ("broken", broken, 1)):
            with self.subTest(name):
                code, out, err = run_check(*(() if directory is None else ("--procedures", str(directory))))
                self.assertEqual((code, err), (want, ""))
                self.assertEqual(check(directory), (code, out))
        self.assertEqual(json.loads(out)["breaches"][0]["thing"], "prompt toy-review.md")


class ToyProcedureTest(unittest.TestCase):
    def test_engine_check_passes_the_shipped_procedures(self):
        code, out, err = run_check()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, SHIPPED_OK)

    def test_every_shipped_step_that_runs_a_heavy_command_is_marked_and_the_check_refuses_it_unmarked(self):
        heavy = {tuple(pair) for pair in procedure_terms.HEAVY_COMMANDS}
        marked: list[tuple[str, str]] = []
        for path in sorted(PROCEDURES.glob("*.json")):
            if path.name.endswith(".reply.json") or path.name == "command_verdicts.json":
                continue
            for item in load(PROCEDURES, path.stem)["steps"]:
                runs_heavy = item["kind"] == "command" and (item["command"], item.get("subcommand")) in heavy
                self.assertEqual(item.get("heavy") is True, runs_heavy, (path.stem, item["id"]))
                if runs_heavy:
                    marked.append((path.stem, item["id"]))
        self.assertIn(("verify", "checks"), marked)
        self.assertIn(("close-out", "once-run"), marked)  # `closing hold-run` runs `verify-pending run`: local verification commands

        def unmark(verify: dict) -> None:
            del step(verify, "checks")["heavy"]

        def mark_an_agent(verify: dict) -> None:
            agent = next(item for item in verify["steps"] if item["kind"] == "agent")
            agent["heavy"] = True
            self.agent_id = agent["id"]

        code, out = check(str(broken_copy(editing("verify", unmark))))
        self.assertEqual(code, 1)
        self.assertEqual([(r["procedure"], r["step"], r["defect"]) for r in json.loads(out)["refusals"]],
                         [("verify", "checks", "invalid_field")])
        code, out = check(str(broken_copy(editing("verify", mark_an_agent))))
        self.assertEqual(code, 1)
        self.assertEqual([(r["procedure"], r["step"], r["defect"]) for r in json.loads(out)["refusals"]],
                         [("verify", self.agent_id, "invalid_field")])

    def test_a_run_saved_before_the_review_spent_edge_still_validates(self):
        def saved_before_issue_1954(verify: dict) -> None:
            round_step = step(verify, "round")
            round_step["subcommand"] = "round"
            del round_step["on"]["review-spent"]
            for name in ("narrowing", "narrowing-again"):
                step(verify, name)["on"]["findings"] = "verify-fix-review"
        code, out = check(str(broken_copy(editing("verify", saved_before_issue_1954))))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_command_step_may_map_out_of_bounds(self):
        def map_bound(toy: dict) -> None:
            step(toy, "scope")["on"]["out-of-bounds"] = "needs-owner"
        code, out = check(str(broken_copy(editing("toy", map_bound))))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_an_exhausted_retry_loop_may_feed_a_reader_of_its_reply(self):
        code, out = check(str(broken_copy(editing("toy", _exhausted_route_to_children))))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_decide_step_cannot_map_out_of_bounds(self):
        def map_bound(toy: dict) -> None:
            step(toy, "tally")["on"]["out-of-bounds"] = "needs-owner"
        code, out = check(str(broken_copy(editing("toy", map_bound))))
        self.assertEqual(code, 1)
        self.assertEqual(
            [(r["procedure"], r["step"], r["defect"]) for r in json.loads(out)["refusals"]],
            [("toy", "tally", "unknown_outcome")])

    def test_a_procedure_with_no_keep_alive_passes_the_check(self):
        def drop_keep_alive(directory: Path) -> None:
            for name in ("toy", "toy-child"):
                doc = load(directory, name)
                del doc["keep_alive"]
                save(directory, name, doc)
        code, out = check(str(broken_copy(drop_keep_alive)))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_procedure_with_no_keep_alive_needs_no_claim_lost_stop(self):
        def drop_keep_alive_and_claim_lost(directory: Path) -> None:
            toy, child = load(directory, "toy"), load(directory, "toy-child")
            del toy["keep_alive"], child["keep_alive"], child["stops"]["claim-lost"]
            del step(toy, "children")["on"]["claim-lost"]
            save(directory, "toy", toy)
            save(directory, "toy-child", child)
        code, out = check(str(broken_copy(drop_keep_alive_and_claim_lost)))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_the_toy_has_all_five_kinds_a_stop_and_a_bounded_loop(self):
        toy = load(PROCEDURES, "toy")
        self.assertEqual({item["kind"] for item in toy["steps"]},
                         {"command", "agent", "decide", "group", "call"})
        self.assertTrue(toy["stops"])
        self.assertEqual(step(toy, "draft")["on"]["drafted"], "review")
        self.assertEqual(step(toy, "review")["on"]["pass"], "tally")
        self.assertEqual(step(toy, "tally")["on"]["revise"], "draft")
        for step_id in ("draft", "review", "tally"):
            item = step(toy, step_id)
            self.assertIs(type(item["max_visits"]), int)
            self.assertGreaterEqual(item["max_visits"], 1)
            self.assertIn(item["on"]["exhausted"], toy["stops"])

    def test_the_toy_maps_no_reply_to_the_retry_stop_step_failed(self):
        toy = load(PROCEDURES, "toy")
        self.assertEqual(step(toy, "draft")["on"]["no-reply"], "step-failed")
        self.assertEqual(toy["stops"]["step-failed"]["need"], "retry")

    def test_every_stage_is_accepted(self):
        stages = ("setup", "planning", "plan review", "building", "final review",
                  "verifying", "awaiting look", "landing", "closing out", "done")
        for stage in stages:
            with self.subTest(stage=stage):
                directory = broken_copy(
                    editing("toy", _set(lambda toy: step(toy, "draft"), "stage", stage)))
                code, out = check(str(directory))
                self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_each_holds_value_is_accepted(self):
        for value in ("run", "live"):
            with self.subTest(value=value):
                directory = broken_copy(
                    editing("toy", _set(lambda toy: step(toy, "scope"), "holds", value)))
                code, out = check(str(directory))
                self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_pinned_stop_is_accepted(self):
        directory = broken_copy(
            editing("toy", lambda toy: toy["stops"]["needs-owner"].update(pinned=True)))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_not_answerable_stop_is_accepted(self):
        directory = broken_copy(
            editing("toy", lambda toy: toy["stops"]["needs-owner"].update(answerable=False)))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_stop_again_list_is_accepted(self):
        directory = broken_copy(
            editing("toy", lambda toy: toy["stops"]["needs-owner"].update(again=["draft"])))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))


class ProcedureCheckTest(unittest.TestCase):
    @staticmethod
    def granting(**grant: object) -> Callable[[Path], None]:
        """The toy with a `call` step nothing reaches (`granted`) and a `grant` member, `grant` overriding its members."""
        def change(toy: dict) -> None:
            toy["steps"].append({"id": "granted", "stage": "landing", "kind": "call", "procedure": "toy-child",
                                 "holds": "live", "in": ["run.issue"], "mutates": True,
                                 "on": {"done": "done", "child-stop": "needs-owner", "claim-lost": "claim-lost"}})
            toy["grant"] = {"step": "granted", "stage": "landing", "stops": ["needs-owner"], **grant}
        return editing("toy", change)

    @classmethod
    def granting_before_a_reader(cls, stop: str) -> Callable[[Path], None]:
        """`granting` at `stop`, its step followed by `after`, which reads `draft.summary`; the new stop `late` is entered
        only by `children`, after the draft ran, and `needs-owner` is entered by `scope` before it."""
        def change(toy: dict) -> None:
            toy["stops"]["late"] = {"need": "owner-decision", "reenter": "draft"}
            step(toy, "children")["on"]["child-stop"] = "late"
            step(toy, "granted")["on"]["done"] = "after"
            toy["steps"].append({"id": "after", "stage": "landing", "kind": "command", "command": "diff-scope",
                                 "holds": "run", "in": ["draft.summary"],
                                 "on": {"ok": "done", "failed": "needs-owner", "refused": "needs-owner"}})
        return lambda directory: (cls.granting(stops=[stop])(directory), editing("toy", change)(directory))

    def refusals(self, mutate: Callable[[Path], None]) -> list[tuple[str, str | None, str]]:
        code, out = check(str(broken_copy(mutate)))
        document = json.loads(out)
        self.assertEqual(code, 0 if document["verdict"] == "ok" else 1)
        return [(r["procedure"], r["step"], r["defect"]) for r in document.get("refusals", ())]

    def test_a_declared_grant_step_is_an_entry_and_must_name_a_call_step_of_its_stage(self):
        self.assertEqual(self.refusals(self.granting()), [])
        # Without the grant member the same step is the orphan nothing reaches.
        self.assertEqual(self.refusals(lambda directory: (self.granting()(directory),
                                                          editing("toy", lambda toy: toy.pop("grant"))(directory))),
                         [("toy", "granted", "unreachable_step")])
        for name, grant, want in (
                ("an absent step", {"step": "nope"}, "unknown_target"),
                ("a non-call step", {"step": "scope", "stage": "setup"}, ["invalid_field", "unreachable_step"]),
                ("a step of another stage", {"stage": "setup"}, "invalid_field"),
                ("a stage outside STAGES", {"stage": "testing"}, "unknown_stage"),
                ("an undeclared stop", {"stops": ["nope"]}, "unknown_target"),
                ("no stops", {"stops": []}, "invalid_field"),
                ("a repeated stop", {"stops": ["needs-owner", "needs-owner"]}, "invalid_field"),
                ("a member it does not define", {"extra": 1}, "undefined_field"),
        ):
            with self.subTest(name):
                refused = self.refusals(self.granting(**grant))
                self.assertEqual(sorted(defect for _, _, defect in refused), [want] if isinstance(want, str) else want)
        pinned = self.refusals(lambda directory: (
            self.granting()(directory), editing("toy", lambda toy: toy["stops"]["needs-owner"].update(pinned=True))(directory)))
        self.assertEqual([defect for _, _, defect in pinned], ["invalid_field"])
        self.assertEqual(self.refusals(lambda directory: (
            self.granting()(directory), editing("toy", lambda toy: toy.update(grant="x"))(directory))),
            [("toy", None, "invalid_field")])

    def test_a_grant_step_dominates_only_what_runs_before_its_granting_stops(self):
        # `late` is entered only after `draft` produced `summary`; `needs-owner` is also entered by `scope`, before it.
        self.assertEqual(self.refusals(self.granting_before_a_reader("late")), [])
        self.assertEqual(self.refusals(self.granting_before_a_reader("needs-owner")),
                         [("toy", "after", "unproduced_input")])


class NoReplyOutcomeTest(unittest.TestCase):
    def test_an_agent_step_may_map_no_reply_and_a_command_step_may_not(self):
        with self.subTest("agent step"):
            directory = broken_copy(editing(
                "toy", _set(lambda toy: step(toy, "draft")["on"], "no-reply", "needs-owner")))
            code, out = check(str(directory))
            self.assertEqual((code, out), (0, SHIPPED_OK))
        with self.subTest("command step"):
            directory = broken_copy(editing(
                "toy", _set(lambda toy: step(toy, "scope")["on"], "no-reply", "needs-owner")))
            code, out = check(str(directory))
            document = json.loads(out)
            self.assertEqual(code, 1)
            self.assertEqual([(r["procedure"], r["step"], r["defect"])
                              for r in document["refusals"]],
                             [("toy", "scope", "unknown_outcome")])


class RefusedOutcomeTest(unittest.TestCase):
    def test_a_command_step_that_does_not_map_refused_is_refused_and_one_that_maps_it_is_accepted(self):
        missing = broken_copy(editing("toy", lambda doc: step(doc, "scope")["on"].pop("refused", None)))
        restored = broken_copy(editing(
            "toy", lambda doc: step(doc, "scope")["on"].update(refused="needs-owner")))
        code, out = check(str(missing))
        code2, out2 = check(str(restored))
        self.assertEqual(code, 1, out)
        refusals = json.loads(out)["refusals"]
        self.assertEqual(len(refusals), 1, out)
        self.assertEqual((refusals[0]["defect"], refusals[0]["procedure"], refusals[0]["step"]),
                         ("unmapped_outcome", "toy", "scope"))
        self.assertIn("'refused'", refusals[0]["detail"])
        self.assertEqual(code2, 0, out2)
        self.assertNotIn("unknown_outcome", out2)

    def test_a_group_member_that_passes_on_refused_is_refused(self):
        def with_probe(passes: list[str]) -> Path:
            def change(doc: dict) -> None:
                probe = {key: value for key, value in step(doc, "scope").items() if key != "on"}
                probe["id"] = "probe"
                group = next(item for item in doc["steps"] if item["kind"] == "group")
                doc["steps"].insert(doc["steps"].index(group), probe)
                group["members"].append({"step": "probe", "pass": passes})
            return broken_copy(editing("toy", change))

        code, out = check(str(with_probe(["ok", "refused"])))
        self.assertEqual(code, 1, out)
        refusals = json.loads(out)["refusals"]
        self.assertEqual(len(refusals), 1, out)
        self.assertEqual((refusals[0]["defect"], refusals[0]["procedure"], refusals[0]["step"]),
                         ("unknown_outcome", "toy", "review"))
        self.assertIn("'refused'", refusals[0]["detail"])
        self.assertIn("'probe'", refusals[0]["detail"])
        code2, out2 = check(str(with_probe(["ok"])))
        self.assertEqual(code2, 0, out2)


def _releasing_claim(mapped: dict) -> Callable[[dict], None]:
    def change(toy: dict) -> None:
        claim = step(toy, "claim")
        for member in ("mutates", "check"):
            claim.pop(member)
        claim.update(subcommand="release", on=mapped)
    return change


class ClaimReleaseTest(unittest.TestCase):
    OUTCOMES = {"released": "done", "not_held": "done", "error": "child-stop", "refused": "child-stop"}

    def test_forge_claim_release_is_a_declared_step_with_three_verdicts(self):
        code, out = check(str(broken_copy(
            editing("toy-child", _releasing_claim(self.OUTCOMES)))))
        self.assertEqual(code, 0, out)
        short = {key: value for key, value in self.OUTCOMES.items() if key != "not_held"}
        code, out = check(str(broken_copy(
            editing("toy-child", _releasing_claim(short)))))
        self.assertEqual(code, 1, out)
        self.assertEqual([(r["procedure"], r["step"], r["defect"]) for r in json.loads(out)["refusals"]],
                         [("toy-child", "claim", "unmapped_outcome")])


class WaitMemberTest(unittest.TestCase):
    def refusals(self, change: Callable[[dict], None]) -> list[tuple[str, str]]:
        code, out = check(str(broken_copy(editing("toy", change))))
        if code == 0:
            return []
        return [(r["defect"], r["step"]) for r in json.loads(out)["refusals"]]

    def test_a_command_step_may_declare_a_wait_of_the_closed_set(self):
        for wait in procedure_check.WAITS:
            with self.subTest(wait):
                self.assertEqual(self.refusals(
                    lambda toy: step(toy, "scope").update(wait=wait)), [])

    def test_a_wait_outside_the_closed_set_is_an_invalid_field(self):
        self.assertEqual(self.refusals(lambda toy: step(toy, "scope").update(wait="forever")),
                         [("invalid_field", "scope")])

    def test_an_agent_step_that_declares_a_wait_is_an_undefined_field(self):
        self.assertEqual(self.refusals(lambda toy: step(toy, "draft").update(wait="lock")),
                         [("undefined_field", "draft")])


class RefusalTableTest(unittest.TestCase):
    def test_each_case_is_refused_by_step_and_defect(self):
        for case in CASES:
            with self.subTest(case.name):
                code, out = check(str(copy_for(case)(case.mutate)))
                document = json.loads(out)
                self.assertEqual(code, 1)
                self.assertEqual(document["verdict"], "refused")
                for refusal in document["refusals"]:
                    self.assertEqual(sorted(refusal), ["defect", "detail", "procedure", "step"])
                    self.assertIsInstance(refusal["detail"], str)
                    self.assertTrue(refusal["detail"])
                self.assertEqual(
                    sorted((r["procedure"], r["step"] or "", r["defect"])
                           for r in document["refusals"]),
                    sorted((p, s or "", d) for p, s, d in case.expected))

    def test_each_over_a_list_of_its_own_subcommand_is_accepted(self):
        for member in ("guards", "problems", "results"):
            with self.subTest(member):
                code, out = check(str(toy_copy(
                    editing("toy", _scope_reads_a_round(f"scope.{member}")))))
                self.assertEqual((code, json.loads(out)["verdict"]), (0, "ok"))

    def test_the_toy_copy_holds_the_toy_procedures_and_all_they_reference(self):
        toy_set = {"toy.json", "toy-child.json", "toy-draft.md", "toy-draft.reply.json", "toy-review.md",
                   "toy-review-lite.md", "toy-review.reply.json"}
        directory = toy_copy(lambda target: None)
        self.assertEqual(directory.name, "procedures")
        self.assertEqual({path.name for path in directory.iterdir()}, toy_set)
        for path in sorted(PROCEDURES.glob("*.json")):
            if path.name in toy_set or path.name.endswith(".reply.json"):
                continue
            with self.subTest(path.name):
                called = {item["procedure"] for item in json.loads(path.read_text(encoding="utf-8"))["steps"]
                          if "procedure" in item}
                self.assertEqual(called & {"toy", "toy-child"}, set())
        code, out = check(directory)
        document = json.loads(out)
        self.assertEqual((code, document["verdict"], document["procedures"]), (0, "ok", ["toy", "toy-child"]))

    def test_the_toy_copy_refuses_a_mutation_that_calls_a_shipped_procedure(self):
        def call_land(toy: dict) -> None:
            toy["steps"].append({"id": "granted", "stage": "landing", "kind": "call", "procedure": "land"})
        with self.assertRaisesRegex(AssertionError, r"calls shipped procedures \['land'\]"):
            toy_copy(editing("toy", call_land))

    def test_every_defect_has_a_table_case(self):
        self.assertEqual({d for c in CASES for _, _, d in c.expected},
                         set(procedure_check.DEFECTS))


class RefusalDetailTest(unittest.TestCase):
    def test_a_schema_outside_the_subset_names_the_schema_and_the_construct(self):
        directory = broken_copy(_editing_draft_reply(_summary_with_max_length))
        code, out = check(str(directory))
        refusals = json.loads(out)["refusals"]
        self.assertEqual(code, 1)
        self.assertEqual(len(refusals), 1)
        self.assertIn("toy-draft.reply.json", refusals[0]["detail"])
        self.assertIn("maxLength", refusals[0]["detail"])


def _object(**properties: object) -> dict:
    return {"type": "object", "properties": properties, "additionalProperties": False}


class ReplySubsetTest(unittest.TestCase):
    def test_the_subset_schemas_pass(self):
        for path in sorted(PROCEDURES.glob("*.reply.json")):
            with self.subTest(path.name):
                self.assertIsNone(engine_reply.schema_problem(
                    json.loads(path.read_text(encoding="utf-8"))))
        schema = {"type": "object",
                  "properties": {"n": {"type": "integer"}, "ok": {"type": "boolean"},
                                 "tags": {"type": "array",
                                          "items": {"enum": ["a", "b"], "type": "string"}},
                                 "inner": {"type": "object", "properties": {},
                                           "additionalProperties": False}},
                  "required": ["n"], "additionalProperties": False}
        self.assertIsNone(engine_reply.schema_problem(schema))

    def test_each_construct_outside_the_subset_is_named(self):
        rows = [
            ({"type": "number"}, "number"),
            ({"type": ["string", "null"]}, "type"),
            ({"const": "x"}, "const"),
            ({"oneOf": [{"type": "string"}]}, "oneOf"),
            ({"$ref": "#/x"}, "$ref"),
            ({"type": "string", "description": "d"}, "description"),
            ({"type": "string", "pattern": "a"}, "pattern"),
            ({"type": "string", "minLength": 0}, "minLength"),
            ({"type": "string", "minLength": 2}, "minLength"),
            ({"type": "integer", "minLength": 1}, "minLength"),
            ({"enum": [1, 2]}, "enum"),
            ({"enum": []}, "enum"),
            ({"enum": ["a", "a"]}, "enum"),
            ({"type": "array"}, "items"),
            ({"type": "object", "properties": {}}, "additionalProperties"),
        ]
        for node, word in rows:
            with self.subTest(node=node):
                problem = engine_reply.schema_problem(_object(p=node))
                self.assertIsNotNone(problem)
                self.assertIn(word, problem)
        self.assertIsNone(engine_reply.schema_problem(_object(p={"type": "string", "minLength": 1})))
        open_root = {"type": "object", "properties": {}, "additionalProperties": True}
        self.assertIn("additionalProperties", engine_reply.schema_problem(open_root))
        absent = {"type": "object", "properties": {}, "required": ["absent"],
                  "additionalProperties": False}
        self.assertIn("absent", engine_reply.schema_problem(absent))
        self.assertIn("not an object", engine_reply.schema_problem([]))

    def test_a_phrase_names_where_the_construct_is(self):
        self.assertEqual(
            engine_reply.schema_problem(_object(summary={"type": "string", "maxLength": 1})),
            "the keyword 'maxLength' at reply.properties.summary")
        self.assertEqual(
            engine_reply.schema_problem(_object(n={"type": "number"})),
            "the type 'number' at reply.properties.n")
        self.assertEqual(
            engine_reply.schema_problem({"type": "object", "properties": {}}),
            "an object with no additionalProperties false at reply")
        self.assertEqual(
            engine_reply.schema_problem(_object(a={"type": "array", "items": {"type": "number"}})),
            "the type 'number' at reply.properties.a.items")

    def test_the_root_must_be_an_object_node(self):
        for node in ({"type": "string"}, {"enum": ["a"]},
                     {"type": "array", "items": {"type": "string"}}):
            with self.subTest(node=node):
                problem = engine_reply.schema_problem(node)
                self.assertIsNotNone(problem)
                self.assertIn("root", problem)
                self.assertIsNone(engine_reply.schema_problem(_object(p=node)))


class ReplyValidatorTest(unittest.TestCase):
    def test_a_reply_is_checked_against_exactly_the_subset(self):
        draft = json.loads((PROCEDURES / "toy-draft.reply.json").read_text(encoding="utf-8"))
        good = {"status": "drafted", "summary": "s", "items": ["a"]}
        self.assertIsNone(engine_reply.reply_problem(draft, good))
        bad = {
            "extra member": {"status": "drafted", "summary": "s", "items": [], "extra": 1},
            "outside the enum": {**good, "status": "maybe"},
            "wrong type": {**good, "summary": 3},
            "wrong item type": {**good, "items": [1]},
            "missing member": {"summary": "s", "items": []},
        }
        for name, reply in bad.items():
            with self.subTest(name):
                self.assertIsNotNone(engine_reply.reply_problem(draft, reply))
        integer = _object(n={"type": "integer"})
        self.assertIsNotNone(engine_reply.reply_problem(integer, {"n": True}))
        self.assertIsNone(engine_reply.reply_problem(integer, {"n": 2}))
        self.assertIsNone(engine_reply.reply_problem(integer, {"n": 2.0}))
        self.assertIsNotNone(engine_reply.reply_problem(integer, {"n": 2.5}))
        self.assertIsNotNone(engine_reply.reply_problem(integer, {"n": float("inf")}))
        self.assertIsNotNone(engine_reply.reply_problem(integer, {"n": False}))
        self.assertIsNotNone(engine_reply.reply_problem({"type": "number"}, 1))
        self.assertIsNotNone(engine_reply.reply_problem({"type": "string"}, "x"))
        self.assertIsNone(engine_reply.reply_problem(_object(s={"type": "string"}), {"s": "x"}))


class GraphTest(unittest.TestCase):
    def test_a_no_reply_edge_that_runs_the_producer_again_leaves_its_readers_unflagged(self):
        directory = broken_copy(editing("toy", _set(
            lambda toy: step(toy, "draft")["on"], "no-reply", "needs-owner")))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_step_reached_only_through_claim_lost_is_reachable(self):
        directory = broken_copy(editing("toy-child", _recovery))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_claim_lost_recovery_may_read_what_ran_before_the_guarded_step(self):
        directory = broken_copy(editing("toy-child", _recovery_reading("a.anything")))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_exhausted_may_be_mapped_off_a_cycle(self):
        directory = broken_copy(editing(
            "toy-child", _set(lambda child: step(child, "claim")["on"], "exhausted", "child-stop")))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))


class DataFlowTest(unittest.TestCase):
    def test_a_member_reads_what_precedes_its_group(self):
        directory = broken_copy(editing(
            "toy", _set(lambda toy: step(toy, "review-a"), "in", ["draft.summary", "run.issue"])))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_an_each_over_the_list_a_platform_command_publishes_is_accepted(self):
        directory = broken_copy(editing("toy", _each_over("scope.files")))
        code, out = check(str(directory))
        self.assertEqual((code, out), (0, SHIPPED_OK))

    def test_a_no_reply_route_bypasses_its_step_whatever_order_the_steps_are_listed_in(self):
        def agent(step_id: str, on: dict, reads: tuple[str, ...] = ()) -> dict:
            return {"id": step_id, "kind": "agent", "on": on, "in": list(reads)}

        steps = {
            "a": agent("a", {"ok": "s1"}),
            "s1": agent("s1", {"ok": "s2", "no-reply": "s2"}),
            "s2": agent("s2", {"ok": "done", "no-reply": "r"}),
            "r": agent("r", {"ok": "done"}, ("s1.x",)),
        }
        for order in (("a", "s1", "s2", "r"), ("a", "s2", "s1", "r")):
            with self.subTest(order=order):
                procedure = {"steps": [steps[name] for name in order], "stops": {}, "inputs": []}
                graph = procedure_check.result_flow_graph(procedure)
                dominating = procedure_check.dominators(graph, procedure_check.START)["r"]
                self.assertNotIn("s1(result)", dominating)

    @staticmethod
    def _dominating(procedure: dict, reader: str) -> frozenset[str]:
        graph = procedure_check.result_flow_graph(procedure)
        return procedure_check.dominators(graph, procedure_check.START)[reader]

    def test_a_no_reply_route_into_a_mutating_step_can_still_lose_its_claim(self):
        def agent(step_id: str, on: dict, reads: tuple[str, ...] = ()) -> dict:
            return {"id": step_id, "kind": "agent", "on": on, "in": list(reads)}

        procedure = {
            "inputs": [], "keep_alive": {"command": "k", "in": []},
            "stops": {"claim-lost": {"need": "retry", "reenter": "r"}},
            "steps": [agent("s", {"ok": "m", "no-reply": "m"}),
                      {"id": "m", "kind": "command", "mutates": True, "on": {"ok": "done"}, "in": []},
                      agent("r", {"ok": "done"}, ("s.x",))]}
        graph = procedure_check.result_flow_graph(procedure)
        self.assertIn(procedure_check.CLAIM_LOST, graph["s"])
        self.assertNotIn("s(result)", self._dominating(procedure, "r"))

    def test_a_step_that_reaches_no_mutating_step_has_no_claim_lost_edge(self):
        def agent(step_id: str, on: dict, reads: tuple[str, ...] = ()) -> dict:
            return {"id": step_id, "kind": "agent", "on": on, "in": list(reads)}

        procedure = {
            "inputs": [], "keep_alive": {"command": "k", "in": []},
            "stops": {"claim-lost": {"need": "retry", "reenter": "r"}},
            "steps": [agent("s", {"ok": "done", "no-reply": "m"}),
                      {"id": "m", "kind": "command", "mutates": True, "on": {"ok": "done"}, "in": []},
                      agent("r", {"ok": "done"}, ("s.x",))]}
        graph = procedure_check.result_flow_graph(procedure)
        self.assertNotIn(procedure_check.CLAIM_LOST, graph["s(result)"])
        self.assertIn(procedure_check.CLAIM_LOST, graph["s"])

    def test_an_exhausted_entry_after_a_no_reply_does_not_credit_the_reply(self):
        def agent(step_id: str, on: dict, reads: tuple[str, ...] = (), **more) -> dict:
            return {"id": step_id, "kind": "agent", "on": on, "in": list(reads), **more}

        procedure = {
            "inputs": [], "stops": {},
            "steps": [agent("a", {"ok": "done", "no-reply": "a", "exhausted": "reader"}, max_visits=1),
                      agent("reader", {"ok": "done"}, ("a.x",))]}
        self.assertNotIn("a(result)", self._dominating(procedure, "reader"))

    def test_an_exhausted_target_that_is_itself_a_no_reply_step_is_split_too(self):
        def agent(step_id: str, on: dict, reads: tuple[str, ...] = (), **more) -> dict:
            return {"id": step_id, "kind": "agent", "on": on, "in": list(reads), **more}

        procedure = {
            "inputs": [], "stops": {},
            "steps": [agent("a", {"ok": "p", "no-reply": "a", "exhausted": "s2"}, max_visits=1),
                      agent("p", {"ok": "s2"}),
                      agent("s2", {"ok": "done", "no-reply": "t"}),
                      agent("t", {"ok": "done"}, ("p.x",))]}
        self.assertNotIn("p", self._dominating(procedure, "t"))


class RoleTest(unittest.TestCase):
    def test_each_role_has_its_agent_file(self):
        for name in procedure_check.ROLES:
            with self.subTest(name=name):
                self.assertTrue(
                    (REPO_ROOT / "home/common/claude-code/agents" / f"{name}.md").is_file())


class NoSideEffectTest(unittest.TestCase):
    def test_the_check_process_starts_no_process_and_opens_no_socket(self):
        broken = broken_copy(editing("toy", _repeat_scope))
        done = subprocess.run([sys.executable, "-c", SIDE_EFFECT_SCRIPT, str(PROCEDURES), str(broken)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"called": [], "codes": [0, 1]})

    def test_the_check_modules_import_no_process_or_socket_module(self):
        for name in ("engine.py", "procedure_check.py", "procedure_terms.py", "engine_graders.py",
                     "size_caps.py", "engine_reply.py"):
            tree = ast.parse((DELIVERY / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    imported = [node.module or ""]
                else:
                    continue
                for module in imported:
                    self.assertNotIn(module.split(".")[0], ("subprocess", "socket"), name)


class ProcessSeamTest(unittest.TestCase):
    def test_engine_check_runs_with_the_validator_unimportable_in_its_process(self):
        broken = broken_copy(editing("toy", _repeat_scope))
        empty = tempfile.mkdtemp(prefix="engine-check-")
        unittest.addModuleCleanup(shutil.rmtree, empty, ignore_errors=True)

        def blocked(*args: str) -> tuple[int, str, str]:
            done = subprocess.run([sys.executable, "-c", VALIDATOR_UNIMPORTABLE_ENGINE, "check", *args],
                                  capture_output=True, text=True, timeout=60)
            return done.returncode, done.stdout, done.stderr

        self.assertEqual(blocked(), (0, SHIPPED_OK, ""))
        self.assertEqual(blocked("--procedures", str(broken)), (1, REPEAT_SCOPE_REFUSED, ""))
        self.assertEqual(blocked("--procedures", empty), (2, "", f"engine: {empty} holds no procedure file\n"))


class UsageTest(unittest.TestCase):
    def test_a_missing_directory_is_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_check("--procedures", f"{tmp}/absent")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(len(err.splitlines()), 1)

    def test_a_directory_without_procedures_is_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_check("--procedures", tmp)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, f"engine: {tmp} holds no procedure file\n")

    def test_a_bad_argument_returns_2_with_one_stderr_line(self):
        for argv in (["check", "--bogus"], [], ["check", "--procedures"]):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = engine.main(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(len(err.getvalue().splitlines()), 1)

    def test_an_invalid_declarations_file_is_usage(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(procedure_terms, "load_commands",
                               side_effect=procedure_terms.DeclarationError("bad")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = engine.main(["check"])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(len(err.getvalue().splitlines()), 1)


PLAN_TASK = {"n": 1, "title": "t", "file": "task-1.md", "decided_in": "d", "extends": "none", "expensive_reason": ""}
SHIPPED_INPUTS = {"holder": "h/41-20261122T000000Z-abcd", "issue": 41, "repo": "o/r", "repo_root": "/r", "root_dir": "/runs/r",
                 "documents": [], "accepted": [], "stopped": None, "answered": None, "trials": {"review-calibration": False},
                 **ROUND_INPUTS}

CLEAN ={"findings": [], "acceptance": [{"id": "x", "met": True, "evidence": "e"}]}
UNNAMED = {"findings": [{"severity": "critical", "file": "", "failing_input": "", "summary": "s", "kind": "other"}]}
SHIPPED_MEMBERS = {
    "answer-located": ({"verdict": "placed", "worktree_path": "/w", "branch": "b", "integration_branch": "main",
                        "head": "h", "base": "h", "read": False},
                       {"verdict": "placed", "worktree_path": "/w", "branch": "b", "integration_branch": "main",
                        "head": "h", "base": "h", "read": True}),
    "contract": ({"capabilities": {"review.code": {"state": "available"}, "review.plan": {"state": "available"}}},
                 {"capabilities": {"review.code": {"state": "blocked"}, "review.plan": {"state": "available"}}}),
    **{pre: ({"branch": "b", "worktree_path": "/w", "integration_branch": "main", "issue_text": "t", "plan": "p", "routed": None, "route_detail": "", **extra},)
       for pre, extra in (("preflight", {"fail_proof": "builder", "base": "origin/main", "published": None}), ("plan-preflight", {}))},
    "plan": ({"evidence": "p", "task_numbers": [1], "tasks": [PLAN_TASK]},
             {"evidence": "p", "task_numbers": [1], "tasks": [{"n": 1, "title": "t", "file": "task-1.md"}]}),
    **{read: ({"text": "p", "digest": "d"},) for read in ("plan-read", "plan-reread")},
    "plan-revise": ({"evidence": "p", "declines": [], "task_numbers": [1], "tasks": [PLAN_TASK]},
                    {"evidence": "p", "declines": [], "task_numbers": [1],
                     "tasks": [{"n": 1, "title": "t", "file": "task-1.md"}]}),
    "open-findings": ({"findings": []},),
    **{review: ({}, {"findings": []}, UNNAMED) for review in ("plan-review", "plan-rereview")},
    "issue": ({"text": "t", "body": "x\n\n## Acceptance criteria\n\n- [ ] a\n", "marked": False,
               "lane_paths": {"secrets": ["secrets/"]}},
              {"text": "t", "body": "", "marked": True, "lane_paths": None}),
    "implement": ({}, {"ineligible": True}, {"sensitive": True}, {"acceptance": []}),
    **{proof: ({"tests": [], "measured": True, "reason": "", "passing": [], "named": []},)
       for proof in ("prove", "lite-reprove", "escalated-reprove", "full-reprove")},
    "lite-review": ({}, {"escalate": True}, CLEAN, UNNAMED),
    "full-review": ({}, CLEAN, UNNAMED),
    "escalated": ({}, CLEAN, UNNAMED),
    "early": ({"head": "h", "commit": "c", "digest": "d"},),
    **{f"{route}-brief": ({"diff": "git diff s..c"},) for route in ("lite", "escalated", "full")},
    **{f"{route}-mark": ({"began_from": "s"},) for route in ("lite", "escalated", "full")},
    "lite-independent": ({"findings": []},),
    "full-independent": ({"findings": []},),
    **{f"{route}-rereview": ({}, {"findings": []}, UNNAMED, *ROUND_REPLIES) for route in ("lite", "escalated", "full")},
    "round": ({"head": "h", "clean": True, "problems": [], "start_head": "s", "guards": [], "digest": "d", "named": [],
               "results": [{"id": "lint", "status": "pass"},
                           {"id": "test", "status": "fail", "named": ["a.json"]}]},
              {"head": "h", "clean": False, "problems": [], "start_head": "s", "guards": [], "digest": "d", "named": [],
               "results": [{"id": "lint", "status": "pass"},
                           {"id": "test", "status": "fail", "named": ["a.json"]}]}),
    "ws-check": ({"start_head": "s", "commit": "c", "whitespace_only": True, "changed_paths": ["a.json"],
                  "notes": "n", "outside_diff": []},),
    "fix": ({}, {"unrelated": {"test": "", "evidence": ""}}),
    "fix-lint": ({"findings": []},
                 {"findings": [{"severity": "important", "file": "t.py", "failing_input": "B23", "summary": "s"}]},
                 {"findings": [{"severity": "important", "file": "", "failing_input": "", "summary": "s"}]}),
    **{review: ({}, {"findings": []}, UNNAMED,
                {"findings": [], "whitespace_insignificant": True, "whitespace_evidence": "e"})
       for review in ("fix-review", "fix-review-again")},
}


# The checker makes a step on a loop map `exhausted`, but a decide step entered once per visit of the group or the
# re-review it follows never outlasts that step's equal bound, so its `exhausted` edge is no walk's. A `publish` or
# `repush` call step, entered once per visit of its group or re-review, is bounded the same way.
#
# A walk starts at the first step, so a step only a continue re-enters (`reverified`, which a checks stop
# names as its `reenter`, and `continue-sync`, which a verification stop names) is on no walk, and `verification`, entered
# once per walk, never outlasts its bound of 4 (the landing gate's `merged` answer sends a walk back to it, and so back to
# `look-gate`, which is why that one is walked); `tests/test_engine_verify_checks_continue.py` replays the continue through
# the first step and `tests/test_engine_continue_sync.py` through the second.
CONTINUE_ENTERED = (*(("reverified", outcome)
                      for outcome in ("current", "moved", "none", "error", "refused", "out-of-bounds", "exhausted")),
                    *(("continue-sync", outcome)
                      for outcome in ("stacked", "current", "merged", "answered", "behind", "error", "refused",
                                    "exhausted")))
# `answer-round` is entered only by a granted continue (`grant`, issue 2573) from a landing stop, which no walk from the start
# is; `tests/test_engine_land_answer.py` replays it from a granted continue to each of its outcomes but `exhausted`, which only
# the cycle through `sync-answer-round` (issue 2759) gives it and no continue spends, each continue rewinding the visit counts.
GRANT_ENTERED = tuple(("answer-round", outcome) for outcome in (
    "done", "claim-lost", "pull-stopped", "unreleased-lock", "fix-stopped", "review-stopped", "exhausted"))
# The re-entry sync's `answered` (issue 2759) goes through `stack-sync-answer` to the round of its own, `sync-answer-round`;
# `continue-sync` is no walk from the start, so neither is: `tests/test_engine_continue_sync.py` replays them.
ANSWER_ENTERED = (*(("stack-sync-answer", outcome) for outcome in (
    "free", "current", "merged", "conflict", "dropped", "error", "refused", "exhausted")),
                  *(("sync-answer-round", outcome) for outcome in (
    "done", "claim-lost", "pull-stopped", "unreleased-lock", "fix-stopped", "review-stopped", "exhausted")))
# The fail proof's answer route (issue 2139) is entered only by a run continued from the stop `test-passes` or
# `prove-unresolved` (`run.stopped`), which no walk from the start is; `tests/test_engine_fail_proof_stop_on_dotnet.py` replays it
# in both `direct` and `outline-build`. `prove` and `prove-gate` never outlast their bound of 2 before `prove-answer` does.
PROVE_ANSWER_ROUTE = (("prove", "exhausted"), ("prove-gate", "answer"), ("prove-gate", "exhausted"),
                      *(("prove-answer", outcome) for outcome in ("done", "blocked", "no-reply", "out-of-bounds", "exhausted")))
# `SHIPPED_INPUTS` holds no answer, so `prove-failed` never answers and `prove-fix` is never entered (ADR-delivery-050); the
# replays of tests/test_engine_direct_procedures.py walk the acceptance route.
PROVE_FIX_ROUTE = (("prove-failed", "answer"), ("prove-failed", "resolve"), ("prove-failed", "exhausted"),
                   *(("prove-fix", outcome) for outcome in ("done", "accepted", "blocked", "no-reply", "out-of-bounds", "exhausted")),
                   ("prove-accepted", "accepted"), ("prove-accepted", "refused"))
# A re-prove that still passes reaches its route's gate (issue 2745), which `prove-answer` and `prove` lead back to `implemented`
# and the review: the steps on that cycle carry an `exhausted` edge no walk reaches, and each gate answers only a continued run
# (`run.stopped` holds no stop in `SHIPPED_INPUTS`) and reads no `prove.verdict`.
REPROVE_CYCLE = (("implemented", "exhausted"), ("prove-accepted", "exhausted"),
                 *((f"{route}-{kind}", "exhausted") for route in ("lite", "escalated", "full") for kind in ("mark", "fix", "fixed")),
                 *((f"{route}-reprove-gate", outcome) for route in ("lite", "escalated", "full")
                   for outcome in ("answer", "resolve", "exhausted")))
UNREACHABLE_EXHAUSTED = {
    "deliver": (("verification", "exhausted"), *CONTINUE_ENTERED, *GRANT_ENTERED, *ANSWER_ENTERED, ("stack-sync-verify", "exhausted"),
                ("stack-sync-build", "exhausted"), ("resync-verify", "exhausted")),  # on the cycle `continue-sync` closes
    # `direct`'s `prove-gate` reads no `prove.verdict`, so the grader never answers `resolve` there (issue 2339).
    # `implement-blocked` is entered only by a blocked build reply, which `direct-implemented` never grades `lite` or `full`.
    "direct": PROVE_ANSWER_ROUTE + PROVE_FIX_ROUTE + (("prove-gate", "resolve"), ("answer-apply", "exhausted"),
                                                      ("implement-blocked", "lite"), ("implement-blocked", "full")) + tuple((f"{route}-{kind}", "exhausted") for kind, routes in (
        ("publish", ("lite", "full")), ("tally", ("lite", "escalated", "full")),
        ("repush", ("lite", "escalated", "full")), ("reprove", ("lite", "escalated", "full")),
        ("settled", ("lite", "escalated", "full"))) for route in routes) + REPROVE_CYCLE,
    "verify": tuple((name, "exhausted") for name in (
        "early", "narrowed", "checks", "round", "fix", "fixed", "ws-check", "fix-lint", "lint-narrowing", "fix-review", "narrowing", "fix-review-again",
        "narrowing-again", "rerun", "retested")) + (("spent-gate", "answer"), ("spent-gate", "exhausted")),  # `SHIPPED_INPUTS` holds no answer
}


def shipped_coverage(name: str):
    return walk_edges(load(PROCEDURES, name), SHIPPED_INPUTS,
                      step_outcomes(PROCEDURES, name), reply_schemas(PROCEDURES, name), SHIPPED_MEMBERS)


# `verify` read through `SHIPPED_MEMBERS` makes the exhaustive walk replay 119,812 prefixes (about 9.5 s); this narrower
# set, the first alternative of each step, both `round` answers and only `fix-review`'s empty findings, makes it replay
# 17,332 (about 1 s) and still turns the comparison red when the merge key drops the read results or `round.clean`.
WALK_MERGE_MEMBERS = {
    step_id: (
        alternatives if step_id == "round"
        else ({"findings": []},) if step_id == "fix-review"
        else alternatives[:1]
    )
    for step_id, alternatives in SHIPPED_MEMBERS.items()
    if step_id in {item["id"] for item in load(PROCEDURES, "verify")["steps"]}
}
WALK_MERGE_REPLAY_LIMIT = 50000


class WalkMergeTest(unittest.TestCase):
    def test_the_fast_walk_and_the_exhaustive_walk_credit_the_same_walks_on_the_shipped_verify_procedure(self):
        procedure = load(PROCEDURES, "verify")
        outcomes, schemas = step_outcomes(PROCEDURES, "verify"), reply_schemas(PROCEDURES, "verify")
        with mock.patch.object(engine_core, "replay", wraps=engine_core.replay) as spy:
            fast = walk_edges(procedure, SHIPPED_INPUTS, outcomes, schemas, WALK_MERGE_MEMBERS)
        fast_replays = spy.call_count
        with mock.patch.object(engine_core, "replay", wraps=engine_core.replay) as spy:
            reference = exhaustive_edges(
                procedure, SHIPPED_INPUTS, outcomes, schemas, WALK_MERGE_MEMBERS, limit=WALK_MERGE_REPLAY_LIMIT)
        self.assertEqual(
            [(walk.edge, walk.events, walk.transitions, walk.end) for walk in fast.walks],
            [(walk.edge, walk.events, walk.transitions, walk.end) for walk in reference.walks])
        self.assertEqual(fast.unwalked, reference.unwalked)
        credited = {(walk.edge.step, walk.edge.outcome) for walk in fast.walks}
        self.assertLessEqual({("retested", "cut"), ("retested", "committed")}, credited)
        self.assertLess(fast_replays, spy.call_count)


FIRST_AGENTS = {"direct": "implement", "default": "outline", "outline": "outline", "deliver": "plan"}


class ShippedProcedureTest(unittest.TestCase):
    def test_no_shipped_step_prompt_or_outline_record_reads_the_setup_details(self):
        from agent_tools.delivery import outline_record
        gone = ("start.details", "applies.details", "slice.details")
        for path in sorted(PROCEDURES.glob("*.json")):
            document = json.loads(path.read_text(encoding="utf-8"))
            for item in document.get("steps", ()) if isinstance(document, dict) else ():
                named = [*item.get("in", ()), *item.get("returns", ())]
                self.assertEqual([n for n in named if n in gone], [], f"{path.name}.{item.get('id')}")
        for path in sorted(PROCEDURES.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("{{start.details}}", text, path.name)
            self.assertNotIn("{{slice.details}}", text, path.name)
        self.assertEqual(outline_record.SNAPSHOT[0], ("start", ("merged_refs",)))

    def test_each_shipped_header_names_the_claim_renewal_as_its_keep_alive(self):
        for name in ("setup", "deliver", "direct", "verify"):
            with self.subTest(name=name):
                self.assertEqual(load(PROCEDURES, name)["keep_alive"], {
                    "command": "forge-claim", "subcommand": "renew",
                    "in": ["run.repo", "run.issue", "run.holder"]})

    def test_every_edge_of_the_shipped_procedures_is_walked_to_done_or_a_declared_stop(self):
        for name in ("setup", "deliver", "direct", "verify"):
            with self.subTest(name=name):
                coverage = shipped_coverage(name)
                self.assertEqual(sorted(coverage.unwalked), sorted(UNREACHABLE_EXHAUSTED.get(name, ())))  # in no order: the steps' own
                stops = load(PROCEDURES, name)["stops"]
                for walk in coverage.walks:
                    self.assertTrue(walk.end == "done" or walk.end in stops, (walk.edge, walk.end))

    def test_close_out_holds_in_the_programs_order_with_a_check_on_each_mutating_step(self):
        close_out = load(PROCEDURES, "close-out")
        steps = close_out["steps"]
        follow = ("merged", "green", "none", "open", "clear", "drafted", "ready", "met", "met", "valid", "none",
                  "posted", "labelled", "ran")
        visited, current, taken = [], "read", iter(follow)
        while current != "done":
            visited.append(current)
            on = step(close_out, current)["on"]
            outcome = next(taken, None)
            if outcome is None or outcome not in on:
                outcome = next(o for o in on if o not in ("error", "refused", "unmerged", "failed"))
            current = on[outcome]
            if current in close_out["stops"]:
                break
        self.assertEqual(visited, [
            "read", "main-run", "measures", "hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded",
            "hold-lint", "split", "hold-post", "hold-label", "once-run", "remove", "forward", "delete", "gone",
            "release", "close"])
        self.assertEqual([s["id"] for s in steps if s["id"] not in ("measure-read", "measured")], visited)
        self.assertEqual(step(close_out, "close")["on"]["open-criteria"], "done")
        self.assertEqual({s["id"]: s["check"]["subcommand"] for s in steps if s.get("mutates")},
                         {"split": "hold-split-check", "hold-post": "hold-posted",
                          "hold-label": "hold-labelled"})

    def test_every_close_out_hold_refusal_stops_hold_and_an_unmet_regrade_stops_code_unmet(self):
        close_out, deliver = load(PROCEDURES, "close-out"), load(PROCEDURES, "deliver")
        for gate in ("missing-checks", "human-checks", "unattended", "owner-checks",
                     "script-checks", "note-checks", "error", "refused"):
            self.assertEqual(step(close_out, "hold-gate")["on"][gate], "hold", gate)
        self.assertEqual(step(close_out, "hold-lint")["on"]["invalid"], "hold")
        for sid in ("hold-facts", "hold-look", "hold-gate", "hold-lint", "split", "hold-post",
                    "hold-label", "once-run"):
            on = step(close_out, sid)["on"]
            self.assertEqual((on["error"], on["refused"]), ("hold", "hold"), sid)
        for sid in ("hold-draft", "regrade"):
            on = step(close_out, sid)["on"]
            self.assertEqual((on["no-reply"], on["out-of-bounds"]), ("hold", "hold"), sid)
        self.assertEqual(step(close_out, "hold-draft")["on"]["blocked"], "hold")
        self.assertEqual(step(close_out, "hold-facts")["on"]["absent-merge"], "hold")
        self.assertEqual(step(close_out, "hold-look")["on"]["stale"], "hold")
        self.assertEqual(step(close_out, "regrade")["on"]["unmet"], "code-unmet")
        self.assertEqual(step(close_out, "regrade")["on"]["met"], "graded")
        graded = step(close_out, "graded")
        self.assertEqual((graded["on"]["unmet"], graded["on"]["met"]), ("code-unmet", "hold-lint"))
        self.assertEqual((graded["on"]["error"], graded["on"]["refused"]), ("hold", "hold"))
        self.assertEqual(graded["in"], ["regrade.verdict", "regrade.code_unmet", "regrade.acceptance",
                                         "hold-facts.criteria"])
        self.assertEqual(close_out["stops"]["code-unmet"],
                         {"need": "owner-decision", "reenter": "read", "answerable": False})
        self.assertEqual(step(deliver, "closing")["on"]["code-unmet"], "code-unmet")
        self.assertEqual(deliver["stops"]["code-unmet"],
                         {"need": "owner-decision", "reenter": "closing", "answerable": False, "pinned": True})

    def test_the_close_step_closes_by_the_criteria_the_hold_read_not_the_first_read(self):
        close = step(load(PROCEDURES, "close-out"), "close")
        self.assertEqual(close["in"], ["run.repo", "run.issue", "hold-facts.closes"])

    def test_each_hold_agent_prompt_meets_its_roles_brief(self):
        close_out = load(PROCEDURES, "close-out")
        self.assertEqual(step(close_out, "hold-draft")["role"], "reviewer")
        regrade = step(close_out, "regrade")
        self.assertEqual(regrade["role"], "reviewer-lite")
        prompt = (PROCEDURES / "hold-regrade.md").read_text(encoding="utf-8")
        self.assertEqual(prompt.splitlines()[0], "lane: direct.")
        self.assertIn("git diff {{read.merge_commit}}^1 {{read.merge_commit}}", prompt)
        self.assertIn("git show {{read.merge_commit}}",
                      (PROCEDURES / "hold-draft.md").read_text(encoding="utf-8"))

    def test_no_shipped_prompt_asks_for_a_forge_command(self):
        names = ["outline.md", "plan.md", "hold-draft.md", "hold-regrade.md"] + [
            f"direct-{kind}.md" for kind in (
                "implement", "review-lite", "review", "fix-lite", "fix-escalated", "fix-full",
                "rereview-lite", "rereview-escalated", "rereview-full")] + [
            f"verify-{kind}.md" for kind in ("fix", "fix-review", "retest")]
        for name in names:
            with self.subTest(name=name):
                self.assertNotIn("gh ", (PROCEDURES / name).read_text(encoding="utf-8"))

    def test_only_the_worktree_step_and_the_planner_sessions_mutate_and_the_worktree_step_names_its_check(self):
        setup = load(PROCEDURES, "setup")
        self.assertEqual([s["id"] for s in setup["steps"] if s.get("mutates")], ["worktree"])
        self.assertEqual(step(setup, "worktree")["check"],
                         {"command": "issue-setup", "subcommand": "worktree-check"})
        # the two planner sessions renew the claim before a long session and write no tracked file; `continue-sync` renews it
        # before the merge commit it makes in the worktree (issue 2301), its own command being its check
        self.assertEqual([s["id"] for s in load(PROCEDURES, "deliver")["steps"] if s.get("mutates")],
                         ["plan", "plan-revise", "continue-sync"])

    def test_each_setup_outcome_reaches_the_programs_stop(self):
        setup = load(PROCEDURES, "setup")
        for outcome in ("closed", "parked", "open-pr"):
            self.assertEqual(step(setup, "preflight")["on"][outcome], "setup")
        # a change already merged ends the run at `merged-already`, which asks no one, and every call of such a child maps it on by name
        preflights = {"setup": "preflight", "verify": "preflight", "restack": "preflight", "direct": "preflight",
                      "default": "plan-preflight", "deliver": "plan-preflight", "outline": "plan-preflight"}
        for name, preflight in preflights.items():
            procedure = load(PROCEDURES, name)
            self.assertEqual(step(procedure, preflight)["on"]["duplicate"], "merged-already", name)
            self.assertEqual(procedure["stops"]["merged-already"]["need"], "nothing", name)
            for outcome in ("closed", "parked", "open-pr"):
                self.assertEqual(step(procedure, preflight)["on"][outcome], "setup", (name, outcome))
        declaring = {path.stem for path in PROCEDURES.glob("*.json") if "merged-already" in load(PROCEDURES, path.stem).get("stops", {})}
        self.assertEqual(declaring, {"setup", "verify", "restack", "direct", "look", "default", "deliver", "outline"})
        for path in sorted(PROCEDURES.glob("*.json")):
            procedure = load(PROCEDURES, path.stem)
            for each in procedure.get("steps", []):
                if each.get("kind") == "call" and each["procedure"] in declaring:
                    self.assertEqual(each["on"].get("merged-already"), "merged-already", (path.stem, each["id"]))
                    self.assertEqual(procedure["stops"]["merged-already"]["need"], "nothing", (path.stem, each["id"]))
        self.assertEqual(step(setup, "existing")["on"]["mismatch"], "setup")
        self.assertEqual([step(setup, "existing")["on"][o] for o in ("absent", "adopted", "dirty")], ["acquire"] * 3)
        for name, first in FIRST_AGENTS.items():  # the route's first agent answers an issue that no longer applies
            procedure = load(PROCEDURES, name)
            self.assertEqual(step(procedure, first)["on"]["no-longer-applies"], "gone-note", name)
            self.assertEqual(step(procedure, "gone-note")["on"],
                             {"posted": "gone", "error": "setup", "refused": "setup"}, name)
        acquire = step(setup, "acquire")["on"]
        self.assertEqual((acquire["held_by"], acquire["lost_to"], acquire["error"]),
                         ("claimed", "claimed", "claim"))
        worktree = step(setup, "worktree")["on"]
        self.assertEqual((worktree["dirty"], worktree["mismatch"], worktree["error"]),
                         ("dirty", "setup", "claim"))
        self.assertEqual(step(setup, "look")["on"]["marked"], "done")
        self.assertEqual(step(setup, "review")["on"]["blocked"], "review-blocked")

    def test_the_lane_outcomes_and_the_setup_stops_map_to_their_deliver_stops(self):
        setup, deliver = load(PROCEDURES, "setup"), load(PROCEDURES, "deliver")
        self.assertEqual(step(deliver, "start")["on"]["done"], "issue")
        self.assertEqual(step(deliver, "issue")["on"],
                         {"read": "lane", "error": "no-lane", "refused": "no-lane"})
        self.assertEqual(step(deliver, "issue")["in"], ["run.repo_root", "run.repo", "run.issue"])
        self.assertEqual(step(deliver, "lane")["on"],
                         {"direct": "direct-lane", "standard": "plan-preflight"})
        for name in setup["stops"]:
            self.assertEqual(step(deliver, "start")["on"][name], name)
        for called, procedure in (("direct-lane", "direct"), ("verification", "verify")):
            mapped = step(deliver, called)["on"]
            self.assertEqual(step(deliver, called)["procedure"], procedure)
            for name in [n for n, s in load(PROCEDURES, procedure)["stops"].items() if "round" not in s]:
                self.assertEqual(mapped[name], name)
        self.assertEqual(step(deliver, "direct-lane")["on"]["done"], "stack-sync-verify")
        self.assertEqual(step(deliver, "stack-sync-verify")["on"]["free"], "verification")
        self.assertEqual(step(deliver, "verification")["on"]["done"], "look-gate")
        for name in ("ineligible", "task", "direct-review", "direct-fix", "codex-unavailable", "verify"):
            self.assertIn(name, deliver["stops"])
        self.assertNotIn("needs-design", deliver["stops"])
        for name in ("no-lane", "ineligible"):
            self.assertEqual(deliver["stops"][name]["reenter"], "issue", name)
        self.assertNotIn("standard-not-on-engine", deliver["stops"])

    def test_a_plan_review_is_graded_on_its_findings_and_the_plan_is_posted_by_reference(self):
        deliver = load(PROCEDURES, "deliver")
        for review, graded, clear, blocked, read in (
                ("plan-review", "plan-graded", "plan-note", "open-findings", "plan-read"),
                ("plan-rereview", "plan-regraded", "plan-revised-note", "plan-refused", "plan-reread")):
            with self.subTest(review=review):
                self.assertEqual(step(deliver, review)["on"]["pass"], graded)
                self.assertEqual(step(deliver, review)["on"]["findings"], graded)
                self.assertEqual(step(deliver, graded)["grader"], "plan-settled")
                self.assertEqual(step(deliver, graded)["on"],
                                 {"clean": clear, "findings": blocked, "unusable": blocked})
                # one snapshot: the review reads the text the read step took, the note posts that digest
                self.assertEqual(step(deliver, read)["subcommand"], "plan-read")
                self.assertEqual(step(deliver, read)["on"]["read"], review)
                self.assertIn(f"{read}.text", step(deliver, review)["in"])
                tasks = "plan.task_numbers" if review == "plan-review" else "plan-revise.task_numbers"  # no stale file
                self.assertEqual(step(deliver, read)["in"], ["run.issue", "plan-preflight.worktree_path", tasks])
                self.assertEqual(step(deliver, clear)["in"], ["run.repo", "run.issue", "plan-preflight.worktree_path",
                                                              "run.holder", f"{read}.digest", tasks])
        self.assertEqual([step(deliver, n)["subcommand"] for n in ("plan-note", "plan-revised-note")], ["plan-note"] * 2)
        self.assertEqual((step(deliver, "open-findings")["subcommand"], step(deliver, "open-findings")["on"]["read"]),
                         ("open-findings", "plan-revise"))
        self.assertEqual(deliver["stops"]["plan-refused"]["reenter"], "open-findings")

    def test_the_worktree_mismatch_is_read_before_the_claim(self):
        coverage = shipped_coverage("setup")
        for walk in coverage.walks:
            steps = [t.step for t in walk.transitions]
            if "acquire" in steps:
                self.assertIn("existing", steps)
                self.assertLess(steps.index("existing"), steps.index("acquire"))
        mismatch = next(w for w in coverage.walks if (w.edge.step, w.edge.outcome) == ("existing", "mismatch"))
        self.assertEqual(mismatch.end, "setup")
        self.assertNotIn("acquire", [t.step for t in mismatch.transitions])

    def test_the_route_first_agents_run_under_their_roles_and_the_lane_is_decided_by_the_rule(self):
        for name, first in FIRST_AGENTS.items():
            self.assertEqual(step(load(PROCEDURES, name), first)["role"],
                             "implementer" if name == "direct" else "planner", name)
        lane = step(load(PROCEDURES, "deliver"), "lane")
        self.assertEqual((lane["kind"], lane["grader"], lane["in"]),
                         ("decide", "lane-rule", ["issue.body", "issue.marked", "issue.lane_paths"]))


class DeclarationTest(unittest.TestCase):
    def test_the_declarations_name_every_command_table_row(self):
        self.assertIn("engine", table_rows())
        self.assertEqual(set(load_commands()), set(table_rows()) | set(LIFECYCLE_ARGV))

    def test_the_toy_commands_declare_their_verdicts(self):
        commands = load_commands()
        self.assertEqual(commands["forge-claim"], CommandDeclaration(None, {
            "acquire": ("acquired", "already_held", "held_by", "lost_to", "error"),
            "park": ("parked", "not_held", "error"),
            "release": ("released", "not_held", "error"),
            "renew": ("renewed", "not_held", "error"),
            "status": ("free", "held_by", "stale", "takeover-eligible", "error")}))
        self.assertEqual(commands["diff-scope"].outcomes(None), ("ok", "failed"))
        self.assertIsNone(commands["diff-scope"].outcomes("x"))
        self.assertEqual(commands["forge-claim"].outcomes("acquire"),
                         ("acquired", "already_held", "held_by", "lost_to", "error"))
        self.assertEqual(commands["look-approval"].outcomes("marked"),
                         ("marked", "unmarked", "error"))
        self.assertEqual(commands["resolve-project"].outcomes("resolve"), ("ok", "failed"))
        self.assertIsNone(commands["engine"])

    def test_a_malformed_declaration_is_refused(self):
        bad = ['{"x": {"verdicts": [], "subcommands": {"a": []}}}',
               '{"x": {"verdicts": ["a", "a"]}}',
               '{"x": {"subcommands": {}}}',
               '{"x": {"argv": ["a"]}}',
               '{"x": {"verdicts": ["ok", "exhausted"]}}',
               '{"x": {"subcommands": {"a": ["exhausted"]}}}',
               '{"x": {"verdicts": ["ok", "out-of-bounds"]}}',
               '{"x": {"subcommands": {"a": ["out-of-bounds"]}}}',
               '{"X": null}']
        with tempfile.TemporaryDirectory() as tmp:
            for index, text in enumerate(bad):
                with self.subTest(text):
                    path = Path(tmp) / f"declarations-{index}.json"
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaises(procedure_terms.DeclarationError):
                        load_commands(path)


if __name__ == "__main__":
    unittest.main()
