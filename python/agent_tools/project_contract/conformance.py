"""The conformance engine: judge a project against the closed check registry.

This module owns the `ConformanceReport` — its exact member sets and the
invariants a report must satisfy beyond its field shapes — and the CLI that
prints one. `validate-report` is the schema validator every consumer and every
test checks a report against, so the schema has exactly one executable
definition and no consumer re-derives it.

The engine is three modules of the `agent_tools` package: the vocabulary and
the registry in `agent_tools.project_contract.conformance_registry`, the evaluators in
`agent_tools.project_contract.conformance_checks`, and this entry module, which imports both
and the resolver `agent_tools.project_contract.resolve_project` by name (#177 D1, D2).

A schema refusal prints the resolver's refusal shape — one JSON object
carrying an `error` member — on stdout and exits 2. An argparse usage error
also exits 2 but prints no JSON, which is how a caller tells the two apart.

`run` exits 2 for a non-passing `workflow_entry`, 1 for a non-passing `ci`
(after printing the report, so a red CI job still carries its findings), and 0
for every other purpose, however its outcome reads.

No report member carries a timestamp or a time, and `FORBIDDEN_MEMBER_NAMES` is
validated at every object depth so none can be added later without the validator
refusing it. The one clock read is the opt-in `--lint-times` stopwatch, whose
line goes to stderr and never into the report.

A `ci` run (no other purpose) also writes one stderr line, `ADDED_RECORD_PREFIX`
and the path, for each decision record the never-rise check found the branch
adds, so the job log names every one whatever their number and length; control
characters and backslashes in a path are backslash-escaped to keep it one line,
and the report's facts keep their bounds and list at most `MAX_FACT_LIST` of them. A `ci`
run also writes one `size finding <rule> <path> <base>-><head>` line for each finding of a
reporting rule (`never_rise.Finding`), the full list the facts bound, and then one GitHub
`::warning` annotation for each of those findings and each size-cap breach of the shipped
procedures the merge base with the integration branch does not already carry
(`size_findings.change_breaches`; `size_findings.annotation`: the file and line, an engine
breach with none), all of them, so the job log carries every finding. The report's check keeps
every breach of the tree; only the change's own are annotated.

Doing log (issue 2642). When `VERIFY_SLOT_DOING` names a doing log (`agent_tools.delivery.bound_doing`, which
`verify-slot` gives a bounded command), each never-rise rule notes itself as the log's member, `running`, just
before its `find` starts (`rule_stopwatch`), so a bounded run that ends at its bound says which rule it was
checking. Nothing is noted, and no stopwatch is made without `--lint-times`, when the variable is unset.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
from pathlib import Path
import platform
import sys

from agent_tools.delivery import bound_doing, lint_time
from agent_tools.project_contract import conformance_checks as CHECKS_MODULE
from agent_tools.project_contract import conformance_registry as registry
from agent_tools.project_contract import resolve_project, size_findings
from agent_tools.project_contract.conformance_checks import bounded_run
from agent_tools.project_contract.conformance_registry import (
    CHECK_MEMBERS, Check, Context, DOMAINS, FORBIDDEN_MEMBER_NAMES,
    HEX_DIGITS, MAX_FACT_KEYS, MAX_FACT_LIST, MAX_FACT_STRING,
    OPERATION_MEMBERS, OUTCOME_MEMBERS, OUTCOME_STATUSES, Outcome,
    PLATFORM_MEMBERS, PURPOSES, REGISTRY, REGISTRY_BY_ID, REPAIRS,
    REPAIR_MEMBERS, REPAIR_MODULES, REPORT_MEMBERS, REQUEST_MEMBERS,
    REQUIREMENTS, REVISION_LENGTH, SAFETY_CLASSES, SCHEMA_VERSION,
    STATUSES, SUBJECT_KINDS, SUBJECT_MEMBERS, select,
)


ENGINE_FAILURE_MESSAGE = "the conformance engine failed unexpectedly"
ADDED_RECORD_PREFIX = "added record "


LINE_BREAKS = frozenset(
    chr(code) for code in (*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029))
NAMED_ESCAPES = {"\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def escape_line_breaks(path: str) -> str:
    """Contract: `path` with the backslash, each control character and each
    Unicode line separator written as a backslash escape, so one record is one
    stderr line and the text decodes back to the path."""
    return "".join(
        NAMED_ESCAPES.get(char, f"\\u{ord(char):04x}" if char in LINE_BREAKS else char)
        for char in path)


def load_resolver():
    """Contract: the resolver module, `agent_tools.project_contract.resolve_project` (D2)."""
    return resolve_project


class ReportError(Exception):
    """One schema refusal: ordered violations against a candidate report."""

    def __init__(self, violations: list[dict]) -> None:
        ordered = sorted(violations, key=lambda item: item["pointer"])
        super().__init__(f"{len(ordered)} violation(s)")
        self.violations = ordered


# --------------------------------------------------------------------------
# Violation collection
#
# The validator is one collecting pass: a helper appends what it can see and
# reports whether the value it judged is sound enough for its dependents, so
# one broken member never hides the rest of the report.
# --------------------------------------------------------------------------


def violation(pointer: str, message: str) -> dict:
    return {"pointer": pointer, "message": message}


def exact_members(value: object, pointer: str, expected: tuple[str, ...],
                  violations: list[dict]) -> bool:
    """Refuse a non-object, every absent member and every unexpected one.

    A member whose name is in FORBIDDEN_MEMBER_NAMES is refused here, so the
    rule holds at every object depth rather than only at the top.
    """
    if not isinstance(value, dict):
        violations.append(violation(pointer, "must be an object"))
        return False
    sound = True
    for name in expected:
        if name not in value:
            violations.append(violation(
                f"{pointer}/{name}", "required member is absent"))
            sound = False
    for name in sorted(value):
        if name in FORBIDDEN_MEMBER_NAMES:
            violations.append(violation(
                f"{pointer}/{name}", "this schema carries no timestamp"))
            sound = False
        elif name not in expected:
            violations.append(violation(
                f"{pointer}/{name}", "member is not part of this schema"))
            sound = False
    return sound


def closed_value(value: object, pointer: str, allowed: tuple[str, ...],
                 violations: list[dict]) -> bool:
    if isinstance(value, str) and value in allowed:
        return True
    violations.append(violation(
        pointer, "must be one of: " + ", ".join(allowed)))
    return False


def non_empty_string(value: object, pointer: str, violations: list[dict]) -> bool:
    if isinstance(value, str) and value:
        return True
    violations.append(violation(pointer, "must be a non-empty string"))
    return False


def nullable_string(value: object, pointer: str, violations: list[dict]) -> bool:
    if value is None or (isinstance(value, str) and value):
        return True
    violations.append(violation(pointer, "must be null or a non-empty string"))
    return False


def boolean(value: object, pointer: str, violations: list[dict]) -> bool:
    if isinstance(value, bool):
        return True
    violations.append(violation(pointer, "must be a boolean"))
    return False


def string_list(value: object, pointer: str, violations: list[dict]) -> bool:
    if not isinstance(value, list):
        violations.append(violation(pointer, "must be a list"))
        return False
    sound = True
    for index, entry in enumerate(value):
        if not isinstance(entry, str) or not entry:
            violations.append(violation(
                f"{pointer}/{index}", "must be a non-empty string"))
            sound = False
    return sound


# --------------------------------------------------------------------------
# Report validation
# --------------------------------------------------------------------------


def is_fact_value(value: object) -> bool:
    """A bool, an int, a bounded string, or a bounded list of bounded strings."""
    if isinstance(value, int):  # a bool is an int here, and both are facts
        return True
    if isinstance(value, str):
        return len(value) <= MAX_FACT_STRING
    if isinstance(value, list):
        return len(value) <= MAX_FACT_LIST and all(
            isinstance(entry, str) and len(entry) <= MAX_FACT_STRING
            for entry in value)
    return False


def validate_facts(facts: object, pointer: str, violations: list[dict]) -> None:
    """The whole no-secrets guarantee: a structural bound, no content heuristic (D9)."""
    if not isinstance(facts, dict):
        violations.append(violation(pointer, "must be an object"))
        return
    if len(facts) > MAX_FACT_KEYS:
        violations.append(violation(
            pointer, f"must carry at most {MAX_FACT_KEYS} keys"))
    for key in sorted(facts):
        key_pointer = f"{pointer}/{key}"
        if key in FORBIDDEN_MEMBER_NAMES:
            violations.append(violation(
                key_pointer, "this schema carries no timestamp"))
            continue
        if not is_fact_value(facts[key]):
            violations.append(violation(
                key_pointer,
                "must be a boolean, an integer, a string of at most "
                f"{MAX_FACT_STRING} characters, or a list of at most "
                f"{MAX_FACT_LIST} such strings"))


def validate_subject(subject: object, violations: list[dict]) -> None:
    exact_members(subject, "/subject", SUBJECT_MEMBERS, violations)
    if not isinstance(subject, dict):
        return
    if "project_id" in subject:
        value = subject["project_id"]
        if value is not None and not isinstance(value, str):
            violations.append(violation(
                "/subject/project_id", "must be null or a string"))
    if "root" in subject:
        non_empty_string(subject["root"], "/subject/root", violations)
    if "revision" in subject:
        value = subject["revision"]
        if not (value is None or (isinstance(value, str)
                                  and len(value) == REVISION_LENGTH
                                  and set(value) <= HEX_DIGITS)):
            violations.append(violation(
                "/subject/revision",
                f"must be null or {REVISION_LENGTH} lowercase hex characters"))
    if "platform" in subject:
        platform = subject["platform"]
        if exact_members(platform, "/subject/platform", PLATFORM_MEMBERS,
                         violations):
            for name in PLATFORM_MEMBERS:
                non_empty_string(
                    platform[name], f"/subject/platform/{name}", violations)


def validate_request(request: object, violations: list[dict]) -> None:
    exact_members(request, "/request", REQUEST_MEMBERS, violations)
    if not isinstance(request, dict):
        return
    if "purpose" in request:
        closed_value(request["purpose"], "/request/purpose", PURPOSES, violations)
    if "offline" in request:
        boolean(request["offline"], "/request/offline", violations)
    if "required_capabilities" in request:
        pointer = "/request/required_capabilities"
        names = request["required_capabilities"]
        # Membership in the resolver's CAPABILITY_NAMES is deliberately not
        # judged here: sourcing it would load the resolver and cost this
        # function its purity. The closed argparse `choices` is that gate.
        if string_list(names, pointer, violations):
            if list(names) != sorted(names):
                violations.append(violation(pointer, "must be sorted ascending"))
            elif len(set(names)) != len(names):
                violations.append(violation(pointer, "must not repeat a name"))
    if "platform_target" in request:
        non_empty_string(
            request["platform_target"], "/request/platform_target", violations)


def validate_check(check: object, pointer: str, violations: list[dict]) -> None:
    exact_members(check, pointer, CHECK_MEMBERS, violations)
    if not isinstance(check, dict):
        return
    if "id" in check:
        non_empty_string(check["id"], f"{pointer}/id", violations)
    if "domain" in check:
        closed_value(check["domain"], f"{pointer}/domain", DOMAINS, violations)
    if "subject_kind" in check:
        closed_value(check["subject_kind"], f"{pointer}/subject_kind",
                     SUBJECT_KINDS, violations)
    if "requirement" in check:
        closed_value(check["requirement"], f"{pointer}/requirement",
                     REQUIREMENTS, violations)
    known_status = "status" in check and closed_value(
        check["status"], f"{pointer}/status", STATUSES, violations)
    if "reason_code" in check:
        nullable_string(check["reason_code"], f"{pointer}/reason_code", violations)
    if "repair_id" in check:
        nullable_string(check["repair_id"], f"{pointer}/repair_id", violations)
    if "facts" in check:
        validate_facts(check["facts"], f"{pointer}/facts", violations)
    if known_status:
        validate_check_consistency(check, pointer, violations)


def validate_check_consistency(check: dict, pointer: str,
                               violations: list[dict]) -> None:
    """Status against reason code, repair and facts (D37)."""
    status = check["status"]
    if status in ("passed", "suppressed"):
        if check.get("reason_code") is not None:
            violations.append(violation(
                f"{pointer}/reason_code", f"must be null for a {status} check"))
        if check.get("repair_id") is not None:
            violations.append(violation(
                f"{pointer}/repair_id", f"must be null for a {status} check"))
    elif status in ("failed", "warning", "not_run"):
        if check.get("reason_code") is None:
            violations.append(violation(
                f"{pointer}/reason_code",
                f"must name a reason code for a {status} check"))
    else:
        raise ValueError(f"unknown check status: {status!r}")
    if status == "suppressed":
        facts = check.get("facts")
        if not (isinstance(facts, dict) and list(facts) == ["suppressed_by"]
                and isinstance(facts["suppressed_by"], str)
                and facts["suppressed_by"]):
            violations.append(violation(
                f"{pointer}/facts",
                "a suppressed check carries exactly a non-empty suppressed_by"))


def validate_operation(operation: object, pointer: str,
                       violations: list[dict]) -> None:
    if operation is None:
        return
    exact_members(operation, pointer, OPERATION_MEMBERS, violations)
    if not isinstance(operation, dict):
        return
    if "subcommand" in operation:
        non_empty_string(operation["subcommand"], f"{pointer}/subcommand", violations)
    if "args" in operation:
        string_list(operation["args"], f"{pointer}/args", violations)


def validate_repair(repair: object, pointer: str, violations: list[dict]) -> None:
    exact_members(repair, pointer, REPAIR_MEMBERS, violations)
    if not isinstance(repair, dict):
        return
    if "repair_id" in repair:
        non_empty_string(repair["repair_id"], f"{pointer}/repair_id", violations)
    if "module" in repair:
        closed_value(repair["module"], f"{pointer}/module", REPAIR_MODULES,
                     violations)
    if "safety_class" in repair:
        closed_value(repair["safety_class"], f"{pointer}/safety_class",
                     SAFETY_CLASSES, violations)
    if "operation" in repair:
        validate_operation(repair["operation"], f"{pointer}/operation", violations)


def ordered_unique(names: list[str], pointer: str, subject: str,
                   violations: list[dict]) -> None:
    if list(names) != sorted(names):
        violations.append(violation(pointer, f"must be sorted ascending by {subject}"))
    elif len(set(names)) != len(names):
        violations.append(violation(pointer, f"must not repeat a {subject}"))


def expected_outcome(checks: list[dict]) -> tuple[str, str | None]:
    """Outcome precedence over the emitted checks; a warning never counts."""
    for check in checks:
        if check["status"] == "failed":
            return "failed", check["id"]
    for check in checks:
        if check["status"] == "not_run" and check["requirement"] == "required":
            return "incomplete", check["id"]
    return "passed", None


def is_comparable(check: object) -> bool:
    """Whether a check is sound enough to take part in the outcome invariants."""
    return (isinstance(check, dict)
            and isinstance(check.get("id"), str)
            and check.get("status") in STATUSES
            and check.get("requirement") in REQUIREMENTS)


def validate_outcome(outcome: object, checks: object,
                     violations: list[dict]) -> None:
    exact_members(outcome, "/outcome", OUTCOME_MEMBERS, violations)
    if not isinstance(outcome, dict):
        return
    if "status" in outcome:
        known = closed_value(outcome["status"], "/outcome/status",
                             OUTCOME_STATUSES, violations)
    else:
        known = False
    if "primary_check_id" in outcome:
        nullable_string(
            outcome["primary_check_id"], "/outcome/primary_check_id", violations)
    if not known or "primary_check_id" not in outcome:
        return
    if not (isinstance(checks, list) and all(is_comparable(c) for c in checks)):
        # A check the field-shape pass already refused cannot be judged for
        # precedence; its own violation is the report the caller needs.
        return
    status, primary = expected_outcome(checks)
    if outcome["status"] != status:
        violations.append(violation(
            "/outcome/status",
            f"the emitted checks imply {status}"))
        return
    if outcome["primary_check_id"] != primary:
        violations.append(violation(
            "/outcome/primary_check_id",
            "must name the first failed check in emitted order, else the "
            "first required not_run check, else be null"))


def validate_closure(checks: object, repairs: object,
                     violations: list[dict]) -> None:
    """`repairs` and the repairs the checks name are the same set, both ways."""
    if not (isinstance(checks, list) and isinstance(repairs, list)):
        return
    named = set()
    for check in checks:
        if not isinstance(check, dict):
            return
        repair_id = check.get("repair_id")
        if repair_id is not None:
            if not isinstance(repair_id, str):
                return
            named.add(repair_id)
    declared = set()
    for repair in repairs:
        if not isinstance(repair, dict) or not isinstance(repair.get("repair_id"), str):
            return
        declared.add(repair["repair_id"])
    for repair_id in sorted(named - declared):
        violations.append(violation(
            "/repairs", f"a check names the absent repair {repair_id}"))
    for repair_id in sorted(declared - named):
        violations.append(violation(
            "/repairs", f"the repair {repair_id} is named by no check"))


def validate_report(report: object) -> None:
    """Contract: returns None for a schema-valid report; otherwise raises
    ReportError whose violations are sorted byte-wise ascending by pointer."""
    violations: list[dict] = []
    if not isinstance(report, dict):
        raise ReportError([violation("", "the report must be an object")])
    exact_members(report, "", REPORT_MEMBERS, violations)
    if "schema_version" in report:
        version = report["schema_version"]
        if isinstance(version, bool) or not isinstance(version, int) \
                or version != SCHEMA_VERSION:
            violations.append(violation(
                "/schema_version", f"must be the integer {SCHEMA_VERSION}"))
    if "subject" in report:
        validate_subject(report["subject"], violations)
    if "request" in report:
        validate_request(report["request"], violations)
    checks = report.get("checks")
    if "checks" in report:
        if isinstance(checks, list):
            for index, check in enumerate(checks):
                validate_check(check, f"/checks/{index}", violations)
            if all(isinstance(c, dict) and isinstance(c.get("id"), str)
                   for c in checks):
                ordered_unique([c["id"] for c in checks], "/checks", "id",
                               violations)
        else:
            violations.append(violation("/checks", "must be a list"))
    repairs = report.get("repairs")
    if "repairs" in report:
        if isinstance(repairs, list):
            for index, repair in enumerate(repairs):
                validate_repair(repair, f"/repairs/{index}", violations)
            if all(isinstance(r, dict) and isinstance(r.get("repair_id"), str)
                   for r in repairs):
                ordered_unique([r["repair_id"] for r in repairs], "/repairs",
                               "repair_id", violations)
        else:
            violations.append(violation("/repairs", "must be a list"))
    if "outcome" in report:
        validate_outcome(report["outcome"], checks, violations)
    validate_closure(checks, repairs, violations)
    if violations:
        raise ReportError(violations)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


def emit_json(value: object) -> int:
    json.dump(value, sys.stdout, sort_keys=True, separators=(",", ":"),
              allow_nan=False)
    sys.stdout.write("\n")
    return 0


def emit_error(code: str, repair_id: str, violations: list[dict]) -> int:
    emit_json({"error": {"code": code, "repair_id": repair_id,
                         "violations": violations}})
    return 2


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------


def evaluator(name: str):
    """The evaluator a check declares, resolved through the checks module.

    Looked up on `CHECKS_MODULE` at call time rather than bound at import, so a
    rebind made on that module under test is the function `evaluate` calls. The
    name is shouted because three functions here bind a local `checks` holding
    a list of check objects.
    """
    return getattr(CHECKS_MODULE, name)


def failed_ancestor(check: Check, results: dict, selected: set) -> str | None:
    """The first failed check in `check`'s dependency closure, REGISTRY order.

    The closure is taken over the *selected* set: a check a purpose does not
    run cannot suppress one it does.
    """
    seen: set = set()
    pending = [name for name in check.depends_on if name in selected]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        pending.extend(name for name in REGISTRY_BY_ID[current].depends_on
                       if name in selected)
    for ancestor in REGISTRY:
        if ancestor.id in seen and results[ancestor.id].status == "failed":
            return ancestor.id
    return None


def guard_finding(check: Check, outcome: Outcome) -> None:
    """Refuse an outcome the check's own `findings` does not declare (D31)."""
    if outcome.reason_code is None:
        if outcome.repair_id is not None:
            raise ValueError(
                f"{check.id} named repair {outcome.repair_id!r} with no reason code")
        return
    if (outcome.reason_code, outcome.repair_id) not in check.findings:
        raise ValueError(
            f"{check.id} emitted the undeclared finding "
            f"({outcome.reason_code!r}, {outcome.repair_id!r})")


def as_check(check: Check, outcome: Outcome) -> dict:
    return {
        "id": check.id,
        "domain": check.domain,
        "subject_kind": check.subject_kind,
        "requirement": check.requirement,
        "status": outcome.status,
        "reason_code": outcome.reason_code,
        "repair_id": outcome.repair_id,
        "facts": dict(outcome.facts) if outcome.facts else {},
    }


def evaluate(purpose: str, context: Context) -> list[dict]:
    """Contract: the check objects `purpose` emits, sorted by id.

    Evaluation walks REGISTRY order, which is topological, so every ancestor
    has a result before its dependent asks for one (D24). `workflow_entry`
    stops at the first `failed` or `not_run` and carries that one root cause;
    `suppressed` never stops it, because it names a step the ladder skipped
    rather than the cause (D3, D33). A network-flagged check is `not_run`
    whenever `context.offline` holds, decided before the dispatch (D7).
    """
    checks = select(purpose, context.required)
    selected = {check.id for check in checks}
    results: dict = {}
    emitted: list[dict] = []
    for check in checks:
        blocker = failed_ancestor(check, results, selected)
        if blocker is not None:
            outcome = Outcome("suppressed", facts={"suppressed_by": blocker})
        elif context.offline and check.network:
            # Before the dispatch, so a skipped probe can never become a pass.
            outcome = Outcome("not_run", "offline_constraint",
                              "conformance.rerun_online")
        else:
            outcome = evaluator(check.run)(context)
        guard_finding(check, outcome)
        results[check.id] = outcome
        emitted.append(as_check(check, outcome))
        if purpose == "workflow_entry" and outcome.status in ("failed", "not_run"):
            return [emitted[-1]]
    return sorted(emitted, key=lambda check: check["id"])


# --------------------------------------------------------------------------
# Report assembly
# --------------------------------------------------------------------------


def contract_project_id(contract) -> str | None:
    """The authored project id, or None when the ladder never parsed one.

    A parsed contract can still be invalid, so every step is checked: an
    explicit null beats a fabricated identity (D23).
    """
    if not isinstance(contract, dict):
        return None
    project = contract.get("project")
    if not isinstance(project, dict):
        return None
    value = project.get("id")
    return value if isinstance(value, str) else None


def head_revision(root: Path) -> str | None:
    """The checked-out commit, or None outside a repository (D19, D23)."""
    completed = bounded_run(["git", "-C", str(root), "rev-parse", "HEAD"], root)
    if completed is None or completed.returncode != 0:
        return None
    value = completed.stdout.strip()
    if len(value) == REVISION_LENGTH and set(value) <= HEX_DIGITS:
        return value
    return None


def build_report(purpose: str, context: Context, checks: list[dict]) -> dict:
    """Contract: the six-member report for `checks`, ready for validate_report.

    It runs after `evaluate` because `subject.root` is the root the ladder
    discovered, not the directory the caller stood in (D28).
    """
    repair_ids = sorted({check["repair_id"] for check in checks
                         if check["repair_id"] is not None})
    status, primary = expected_outcome(checks)
    return {
        "schema_version": SCHEMA_VERSION,
        "subject": {
            "project_id": contract_project_id(context.contract),
            "root": str(context.root),
            "revision": head_revision(context.root),
            "platform": {"system": platform.system(),
                         "machine": platform.machine()},
        },
        "request": {
            "purpose": purpose,
            "offline": context.offline,
            "required_capabilities": list(context.required),
            "platform_target": f"{platform.system()}/{platform.machine()}",
        },
        "outcome": {"status": status, "primary_check_id": primary},
        "checks": checks,
        "repairs": [{"repair_id": repair_id, **REPAIRS[repair_id]}
                    for repair_id in repair_ids],
    }


# --------------------------------------------------------------------------
# Subcommands
# --------------------------------------------------------------------------


class RuleNotes(lint_time.Stopwatch):
    """A stopwatch whose timed enforcers also note their rule in the doing log before they run."""

    def timed(self, enforcers):
        return super().timed(tuple(
            dataclasses.replace(enforcer, find=self._noting(enforcer)) for enforcer in enforcers))

    @staticmethod
    def _noting(enforcer):
        def find(snapshot):
            bound_doing.note(bound_doing.MEMBER, enforcer.rule, bound_doing.RUNNING)
            return enforcer.find(snapshot)

        return find


def rule_stopwatch(lint_times: bool):
    """The stopwatch of a run: `RuleNotes` when a doing log is named or times are asked, else `None`."""
    if lint_times or os.environ.get(bound_doing.ENV):
        return RuleNotes()
    return None


def command_run(args: argparse.Namespace) -> int:
    """Contract: prints one schema-valid report and returns 0, 2 for a
    non-passing workflow_entry, or 1 for a non-passing ci. It catches nothing:
    an unexpected exception reaches main's single boundary and becomes the D15
    refusal (D29)."""
    stopwatch = rule_stopwatch(args.lint_times)
    context = Context(
        root=(Path(args.repo_root).resolve() if args.repo_root
              else Path.cwd().resolve()),
        root_arg=args.repo_root,
        offline=args.offline,
        required=tuple(sorted(set(args.require))),
        resolver=load_resolver(),
        stopwatch=stopwatch,
    )
    report = build_report(args.purpose, context, evaluate(args.purpose, context))
    validate_report(report)
    emit_json(report)
    if args.purpose == "ci":
        for path in context.added_records:
            sys.stderr.write(ADDED_RECORD_PREFIX + escape_line_breaks(path) + "\n")
        for finding in context.findings:
            sys.stderr.write(finding.log_line() + "\n")
        engine = context.engine_findings
        if engine:
            commands = CHECKS_MODULE.engine_commands.CommandTable(
                CHECKS_MODULE.engine_commands.PLATFORM_MODULES, context.bindings["commands"],
                str(context.root))
            engine = size_findings.change_breaches(
                context.root, context.bindings["vcs"]["integration_branch"], engine,
                commands.project_ids(), size_findings.CHECK_SECONDS)
        for record in size_findings.size_findings(context.findings, engine):
            sys.stderr.write(size_findings.annotation(record) + "\n")
    record = stopwatch.record() if args.lint_times else None
    if record is not None:
        sys.stderr.write(lint_time.record_line(record) + "\n")
    if args.purpose == "workflow_entry" and report["outcome"]["status"] != "passed":
        return 2
    if args.purpose == "ci" and report["outcome"]["status"] != "passed":
        return 1
    return 0


def command_validate_report(args: argparse.Namespace) -> int:
    """Judge one candidate report file against the schema.

    The three ways the file itself can defeat the parser each become a single
    violation at the empty pointer, so a caller distinguishes an unusable file
    from a report the schema refused by reading the pointer, not the message.
    """
    try:
        text = Path(args.input).read_text(encoding="utf-8")
    except OSError:
        return emit_error("resolver_failure", "conformance.internal",
                          [violation("", "the report file could not be read")])
    except UnicodeDecodeError:
        return emit_error("resolver_failure", "conformance.internal",
                          [violation("", "the report file is not valid UTF-8")])
    try:
        report = json.loads(text)
    except json.JSONDecodeError:
        return emit_error("resolver_failure", "conformance.internal",
                          [violation("", "the report file is not valid JSON")])
    try:
        validate_report(report)
    except ReportError as error:
        return emit_error("resolver_failure", "conformance.internal",
                          error.violations)
    return emit_json({"valid": True})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="conformance",
        description="Judge a project against the closed conformance registry.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    judge = subparsers.add_parser(
        "run", help="judge a project and print one ConformanceReport")
    judge.add_argument(
        "--purpose", required=True, choices=PURPOSES,
        help="the declared purpose whose check ladder the engine selects")
    judge.add_argument(
        "--repo-root", default=None, metavar="PATH",
        help="the project root; omitted, the resolver discovers it (D28)")
    judge.add_argument(
        "--offline", action="store_true",
        help="declare the network unavailable; never inferred, never probed")
    judge.add_argument(
        "--require", action="append", default=[], metavar="CAPABILITY",
        choices=load_resolver().CAPABILITY_NAMES,
        help="a capability this run demands; repeatable")
    judge.add_argument(
        "--lint-times", action="store_true",
        help="print each never-rise lint's wall time as one line on stderr")
    validate = subparsers.add_parser(
        "validate-report",
        help="refuse unless the named file is a schema-valid ConformanceReport")
    validate.add_argument(
        "--input", required=True, metavar="PATH",
        help="the candidate report file, as UTF-8 JSON")
    return parser


def dispatch(args: argparse.Namespace) -> int:
    handlers = {"run": command_run, "validate-report": command_validate_report}
    handler = handlers.get(args.command)
    if handler is None:
        raise ValueError(f"unknown subcommand: {args.command!r}")
    return handler(args)


def main(argv: list[str] | None = None) -> int:
    """The engine's one exception boundary (D15, D29).

    Parser construction and dispatch both sit inside it. The violation is the
    fixed sentence, never the exception text, which can name a path. The one
    declared exception is the ladder's own catch (D17).
    """
    try:
        return dispatch(build_parser().parse_args(argv))
    except SystemExit:
        raise                      # argparse usage: exit 2, no JSON
    except Exception:
        return emit_error("resolver_failure", "conformance.internal",
                          [violation("", ENGINE_FAILURE_MESSAGE)])


if __name__ == "__main__":
    sys.exit(main())
