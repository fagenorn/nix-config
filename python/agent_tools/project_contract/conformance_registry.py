"""The conformance registry: the vocabulary every other module reads.

This module is the engine's leaf (D40). It owns the closed vocabularies the
`ConformanceReport` schema is spelled in, the fact bound every authored value
passes through, the `Check` declarations that make up the registry, the
purpose table that selects from it, and the repair catalogue those checks name.
It declares no evaluator and imports no sibling, so the dependency order
`conformance_registry` -> `conformance_checks` -> `conformance` stays acyclic.

Nothing here reads a clock: no report member and no source line carries a
timestamp, and `FORBIDDEN_MEMBER_NAMES` is what the validator refuses at every
object depth so none can be added later.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path


SCHEMA_VERSION = 1
DOMAINS = ("repository", "compatibility", "host", "verification")
REQUIREMENTS = ("required", "optional")
STATUSES = ("passed", "warning", "failed", "not_run", "suppressed")
OUTCOME_STATUSES = ("passed", "failed", "incomplete")
SAFETY_CLASSES = ("read_only", "worktree", "user_action", "destructive")
PURPOSES = ("workflow_entry", "adoption", "local", "ci", "fleet", "doctor")
SUBJECT_KINDS = ("contract", "projection", "path", "capability", "host_tool",
                 "tracker", "release_profile", "residue", "command")
REPORT_MEMBERS = ("schema_version", "subject", "request", "outcome", "checks", "repairs")
SUBJECT_MEMBERS = ("project_id", "root", "revision", "platform")
PLATFORM_MEMBERS = ("system", "machine")
REQUEST_MEMBERS = ("purpose", "offline", "required_capabilities", "platform_target")
OUTCOME_MEMBERS = ("status", "primary_check_id")
CHECK_MEMBERS = ("id", "domain", "subject_kind", "requirement", "status",
                 "reason_code", "repair_id", "facts")
REPAIR_MEMBERS = ("repair_id", "module", "safety_class", "operation")
OPERATION_MEMBERS = ("subcommand", "args")
REPAIR_MODULES = ("conformance", "resolve-project", "promotion")
FORBIDDEN_MEMBER_NAMES = ("created_at", "generated_at", "time", "timestamp")
MAX_FACT_KEYS = 12
MAX_FACT_STRING = 200
MAX_FACT_LIST = 8

REVISION_LENGTH = 40
HEX_DIGITS = frozenset("0123456789abcdef")

# Every contract member naming policy a reader opens, plus each projection
# source. A projection target is generated and rewritten by the project, so
# it is not policy and is deliberately absent.
POLICY_PATH_MEMBERS = ("context", "standards", "architecture", "operations",
                       "hints", "rejections")
# The capability reason codes that mean "a helper is not on PATH". A
# capability blocked for any other code is not this check's subject.
TOOL_REASON_CODES = ("command_missing", "tracker_cli_missing")
NIX_STORE_PREFIX = "/nix/store/"

CHILD_TIMEOUT_SECONDS = 15

# The promotion-candidate vocabulary the promoted-duplicate check reads. These
# literals mirror the helper package's `promotion_schema` module and are pinned
# to it by test_conformance_registry.
PROMOTION_CANDIDATES_RELATIVE = (".agents", "knowledge", "promotions", "candidates")
PROMOTION_CANDIDATE_KIND = "promotion-candidate"
PROMOTION_PROMOTED_STATE = "promoted"
PROMOTION_DUPLICATES_MEMBER = "local_duplicates"
PROMOTION_DUPLICATE_MEMBERS = ("repository", "path", "sha256", "disposition")
PROMOTION_REMOVE_DISPOSITION = "remove"
PROMOTION_PROJECT_ONLY_RESIDUE = "project_only_residue"
PROMOTION_REPAIR_MODULE = "promotion"


# --------------------------------------------------------------------------
# Fact bounding
#
# The one route from an authored or filesystem-derived value into `facts`
# (D30). Only an engine-authored literal — a registry id, a closed-set member,
# a repair id — may become a fact without passing through here.
# --------------------------------------------------------------------------


def bound_fact(value: str) -> str:
    """Contract: `value` truncated to MAX_FACT_STRING characters."""
    return value[:MAX_FACT_STRING]


def bound_facts(values, limit: int = MAX_FACT_LIST) -> list[str]:
    """Contract: up to `limit` distinct `bound_fact` results, in sorted order.

    Each value is bounded *first* and de-duplicated afterwards, so no two
    entries are equal: offenders sharing a prefix longer than MAX_FACT_STRING
    truncate to the same string, and slicing before bounding spent the whole
    list naming one subject (D41). The companion `count` fact, never this
    list, reports the true total.
    """
    bounded: list[str] = []
    for value in sorted(values):
        if len(bounded) >= limit:
            break
        candidate = bound_fact(value)
        if candidate not in bounded:
            bounded.append(candidate)
    return bounded


# --------------------------------------------------------------------------
# The ladder's cached stages
#
# One stage per structural check the resolver ladder settles, in ladder order.
# `check_contract_resolvable` is the only writer; the five dependent
# evaluators are pure reads of the cache (D17).
# --------------------------------------------------------------------------


RESOLVABLE_CHECK_ID = "repository.contract.resolvable"
REQUIRED_CAPABILITY_CHECK_ID = "host.capability.required"
STAGE_CHECKS = {
    "present": "repository.contract.present",
    "schema_supported": "compatibility.contract.schema_supported",
    "valid": "repository.contract.valid",
    "projection_fresh": "repository.projection.fresh",
    "capability_required": REQUIRED_CAPABILITY_CHECK_ID,
}
STAGE_ORDER = tuple(STAGE_CHECKS)
# Which stage a resolver refusal names. The raising call site does not decide
# it: `load_contract` refuses `invalid_contract` before the schema stage has
# run, and `validate_projections` refuses it from a later call site (D33).
CODE_STAGES = {
    "not_onboarded": "present",
    "unsupported_schema": "schema_supported",
    "invalid_contract": "valid",
    "invalid_projection": "projection_fresh",
    "capability_unavailable": "capability_required",
}


# --------------------------------------------------------------------------
# Check declarations
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Check:
    """One check declaration: what it judges, what it needs, what it may emit.

    `findings` is the declaration-ordered `(reason_code, repair_id)` mapping
    and the single source for what this check may emit (D31): the evaluation
    guard, report construction and `repair_ids_for` all read it and none
    restates it. `run` names the evaluator, resolved with `getattr`.
    """

    id: str
    domain: str
    subject_kind: str
    requirement: str
    depends_on: tuple[str, ...]
    findings: tuple[tuple[str, str], ...]
    run: str
    network: bool = False

    @property
    def reason_codes(self) -> tuple[str, ...]:
        return tuple(code for code, _ in self.findings)


def repair_ids_for(check: Check) -> tuple[str, ...]:
    """Contract: the distinct repair ids `check` declares, sorted ascending."""
    return tuple(sorted({repair_id for _, repair_id in check.findings
                         if repair_id is not None}))


@dataclasses.dataclass(frozen=True)
class Outcome:
    """One evaluator's verdict, before it becomes a check object."""

    status: str
    reason_code: str | None = None
    repair_id: str | None = None
    facts: dict | None = None


@dataclasses.dataclass
class Context:
    """Everything an evaluator may read, and the ladder's one cache.

    `root_arg` is `--repo-root` verbatim — None when the flag was omitted, so
    the resolver's ancestor walk runs — while `root` starts at the caller's
    directory and is replaced by the discovered root (D28). `stopwatch` times the
    never-rise lints when `--lint-times` is given. `added_records` is every record
    the never-rise check found the branch adds, whole and unbounded, for the
    stderr listing the report's fact bounds cannot carry; `findings` is every finding of a
    reporting never-rise rule, whole, for the `size finding` stderr lines;
    `engine_findings` is every size-cap breach (`size_caps.Breach`) of the shipped procedures, whole;
    the `ci` run annotates every finding of both (`size_findings`).
    """

    root: Path
    root_arg: str | None
    offline: bool
    required: tuple[str, ...]
    resolver: object
    stages: dict = dataclasses.field(
        default_factory=lambda: {name: None for name in STAGE_ORDER})
    contract: dict | None = None
    bindings: dict | None = None
    capabilities: dict | None = None
    stopwatch: object | None = None
    added_records: list = dataclasses.field(default_factory=list)
    findings: tuple = ()
    engine_findings: tuple = ()


REPAIRS = {
    "conformance.internal": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "onboarding.contract.missing": {
        "module": "resolve-project", "safety_class": "user_action",
        "operation": None},
    "contract.schema.unsupported": {
        "module": "resolve-project", "safety_class": "user_action",
        "operation": None},
    "contract.invalid": {
        "module": "resolve-project", "safety_class": "user_action",
        "operation": None},
    "projection.regenerate": {
        "module": "resolve-project", "safety_class": "worktree",
        "operation": {"subcommand": "write-projections", "args": []}},
    "capability.required.unavailable": {
        "module": "resolve-project", "safety_class": "user_action",
        "operation": None},
    # No command materialises a store-linked policy file or installs a helper,
    # so both operations are null (D25).
    "host.policy_path.materialize": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "host.helper.install": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    # A rerun repeats the caller's own request without --offline, so no fixed
    # argv performs it and bare `run` is an argparse usage error (D25).
    "conformance.rerun_online": {
        "module": "conformance", "safety_class": "read_only",
        "operation": None},
    "host.tracker.authenticate": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    # The host declaration is authored policy: the fix is to author
    # `home/common/agent-skills/host-declaration.json` (or its installed copy)
    # and switch. No engine command writes it, so the operation is null (#150
    # D24).
    "host.admission.declare": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    # No engine subcommand admits a path into a class, edits an ignore file or
    # destructures a command, so all three operations are null (D25). Editing
    # an ignore file changes the working tree, which is why only the middle one
    # is `worktree`.
    "lifecycle.path.classify": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "lifecycle.ignore.repair": {
        "module": "conformance", "safety_class": "worktree",
        "operation": None},
    "contract.commands.destructure": {
        "module": "resolve-project", "safety_class": "user_action",
        "operation": None},
    "contract.workflow.screenshot_output": {
        "module": "resolve-project", "safety_class": "user_action",
        "operation": None},
    # v1 reports residue and executes nothing, so all three operations are null
    # and none is `destructive` (D10). Retaining is the reader's own call;
    # removing touches only the worktree the run directory lives in (D26).
    "lifecycle.residue.nested_ledger.retain": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "lifecycle.residue.nested_ledger.remove": {
        "module": "conformance", "safety_class": "worktree",
        "operation": None},
    "lifecycle.residue.root_scratch": {
        "module": "conformance", "safety_class": "worktree",
        "operation": None},
    # Every release-profile repair is an edit to an authored profile this
    # engine does not write, so all three are `user_action` with a null
    # operation (D25).
    # A promoted lesson's leftover local copy. Removing an unchanged copy
    # touches only the worktree; a drifted one needs the reader to reconcile
    # the edit with the promoted text first. Neither is executed here (D11).
    "promotion.duplicate.remove": {
        "module": PROMOTION_REPAIR_MODULE, "safety_class": "worktree",
        "operation": None},
    "promotion.duplicate.reconcile": {
        "module": PROMOTION_REPAIR_MODULE, "safety_class": "user_action",
        "operation": None},
    "release_profile.compensate.add": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "release_profile.materialize.add": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "release_profile.deadline.require": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "conformance.workflow.regenerate": {
        "module": "resolve-project", "safety_class": "worktree",
        "operation": None},
    # The lints judge authored documents and no engine command edits one, so
    # every repair here is the reader's own call with a null operation. The
    # declared repository lint is never run by the engine (#1452 D5).
    "docs.context_map.repair": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "docs.context_map.run_repository_lint": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "docs.standards.repair": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "platform.standards.install": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    # No engine command edits code, fetches history or installs a tool, so all
    # three repairs are the reader's own call.
    "violations.never_rise.reduce": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "violations.history.fetch": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    "violations.enforcer.repair": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
    # No engine command edits a shipped procedure or a contract's commands, so
    # the fix (repair the procedure in the platform, or declare the command id
    # in the contract) is the reader's own call.
    "procedures.engine_check.repair": {
        "module": "conformance", "safety_class": "user_action",
        "operation": None},
}


# --------------------------------------------------------------------------
# The residue findings
# --------------------------------------------------------------------------


LIVE_OWNER = "live_owner"
UNACKNOWLEDGED_RESIDUE = "unacknowledged_residue"
TERMINAL_RESIDUE = "terminal_residue"
# Declaration order is severity order, and this tuple is the check's own
# `findings` (D31): the evaluator reads the first class it counted, so a report
# naming a removable run while another is live never offers the removal repair.
NESTED_LEDGER_FINDINGS = (
    (LIVE_OWNER, "lifecycle.residue.nested_ledger.retain"),
    (UNACKNOWLEDGED_RESIDUE, "lifecycle.residue.nested_ledger.retain"),
    (TERMINAL_RESIDUE, "lifecycle.residue.nested_ledger.remove"),
)

PROMOTED_DUPLICATE_DRIFTED = "promoted_duplicate_drifted"
PROMOTED_DUPLICATE_PRESENT = "promoted_duplicate_present"
# Severity order again: a drifted copy outranks an unchanged one, so a report
# never offers the removal repair while an edited copy would be lost (D11).
PROMOTED_DUPLICATE_FINDINGS = (
    (PROMOTED_DUPLICATE_DRIFTED, "promotion.duplicate.reconcile"),
    (PROMOTED_DUPLICATE_PRESENT, "promotion.duplicate.remove"),
)


# --------------------------------------------------------------------------
# The registry
# --------------------------------------------------------------------------


REGISTRY: tuple[Check, ...] = (
    Check(RESOLVABLE_CHECK_ID, "repository", "contract", "required", (),
          (("resolver_failure", "conformance.internal"),),
          "check_contract_resolvable"),
    Check("repository.contract.present", "repository", "contract", "required",
          (RESOLVABLE_CHECK_ID,),
          (("not_onboarded", "onboarding.contract.missing"),),
          "check_contract_present"),
    Check("compatibility.contract.schema_supported", "compatibility", "contract",
          "required", ("repository.contract.present",),
          (("unsupported_schema", "contract.schema.unsupported"),),
          "check_schema_supported"),
    Check("repository.contract.valid", "repository", "contract", "required",
          ("compatibility.contract.schema_supported",),
          (("invalid_contract", "contract.invalid"),),
          "check_contract_valid"),
    Check("repository.projection.fresh", "repository", "projection", "required",
          ("repository.contract.valid",),
          (("invalid_projection", "projection.regenerate"),),
          "check_projection_fresh"),
    Check(REQUIRED_CAPABILITY_CHECK_ID, "host", "capability", "required",
          ("repository.contract.valid",),
          (("capability_unavailable", "capability.required.unavailable"),),
          "check_capability_required"),
    Check("host.policy_path.no_follow_readable", "host", "path", "required",
          ("repository.contract.valid",),
          (("policy_path_symlinked", "host.policy_path.materialize"),),
          "check_policy_path_no_follow_readable"),
    Check("host.executor.helper_on_path", "host", "host_tool", "required",
          ("repository.contract.valid",),
          (("helper_missing", "host.helper.install"),),
          "check_executor_helper_on_path"),
    Check("host.tracker.credential", "host", "tracker", "required",
          ("repository.contract.valid",),
          (("offline_constraint", "conformance.rerun_online"),
           ("unsupported_tracker_kind", "host.tracker.authenticate"),
           ("tracker_credential_missing", "host.tracker.authenticate")),
          "check_tracker_credential", network=True),
    # A host fact independent of the contract, so it depends on no check and a
    # broken contract never suppresses it (#150 D13, D24).
    Check("host.admission.declaration", "host", "capability", "optional", (),
          (("declaration_missing", "host.admission.declare"),
           ("declaration_invalid", "host.admission.declare")),
          "check_admission_declaration"),
    Check("repository.paths.classified", "repository", "path", "required",
          ("repository.contract.valid",),
          (("unclassified_path", "lifecycle.path.classify"),),
          "check_paths_classified"),
    Check("repository.ignore.runtime_sentinel", "repository", "path", "required",
          ("repository.contract.valid",),
          (("runtime_ignore_missing", "lifecycle.ignore.repair"),
           ("overbroad_ignore", "lifecycle.ignore.repair")),
          "check_ignore_runtime_sentinel"),
    Check("verification.commands.no_shell_indirection", "verification", "command",
          "required", ("repository.contract.valid",),
          (("shell_indirection", "contract.commands.destructure"),),
          "check_commands_no_shell_indirection"),
    Check("verification.screenshot.output_untracked", "verification", "path",
          "required", ("repository.contract.valid",),
          (("screenshot_output_tracked", "contract.workflow.screenshot_output"),
           ("screenshot_output_unreadable", "contract.workflow.screenshot_output")),
          "check_screenshot_output_untracked"),
    Check("verification.conformance_workflow.fresh", "verification", "projection",
          "required", ("repository.contract.valid",),
          (("conformance_workflow_stale", "conformance.workflow.regenerate"),),
          "check_conformance_workflow_fresh"),
    Check("verification.context_map.lint", "verification", "path", "required",
          ("repository.contract.valid",),
          (("context_map_lint_failed", "docs.context_map.repair"),
           ("context_map_unreadable", "docs.context_map.repair"),
           ("context_map_ambiguous", "docs.context_map.repair"),
           ("context_map_outside_root", "docs.context_map.repair"),
           ("context_map_lint_delegated", "docs.context_map.run_repository_lint")),
          "check_context_map_lint"),
    Check("verification.standards.lint", "verification", "path", "required",
          ("repository.contract.valid",),
          (("platform_standards_missing", "platform.standards.install"),
           ("standards_lint_failed", "docs.standards.repair"),
           ("standards_unreadable", "docs.standards.repair")),
          "check_standards_lint"),
    Check("verification.violations.never_rise", "verification", "path", "required",
          ("repository.contract.valid",),
          (("violation_count_rose", "violations.never_rise.reduce"),
           ("history_unavailable", "violations.history.fetch"),
           ("enforcer_failed", "violations.enforcer.repair")),
          "check_never_rise"),
    Check("verification.procedures.engine_check", "verification", "command", "required",
          ("repository.projection.fresh",),
          (("procedure_refused", "procedures.engine_check.repair"),
           ("procedure_check_unusable", "procedures.engine_check.repair")),
          "check_shipped_procedures"),
    Check("repository.residue.nested_ledger", "repository", "residue", "optional",
          ("repository.contract.valid",), NESTED_LEDGER_FINDINGS,
          "check_residue_nested_ledger"),
    # Its pattern set is a constant rather than contract-derived, so it still
    # reports on a repository whose contract is invalid.
    Check("repository.residue.root_scratch", "repository", "residue", "optional",
          ("repository.contract.present",),
          (("root_scratch_present", "lifecycle.residue.root_scratch"),),
          "check_residue_root_scratch"),
    Check("repository.residue.promoted_duplicate", "repository", "residue", "required",
          ("repository.contract.valid",), PROMOTED_DUPLICATE_FINDINGS,
          "check_residue_promoted_duplicate"),
    # Each release-profile row is a pair: `subject_absent` where the contract
    # declares `release: "unsupported"`, and the failure code, which is the
    # live verdict of the compiler rule the check runs (#124 D14).
    Check("repository.release_profile.rolled_back_reachable", "repository",
          "release_profile", "optional", ("repository.contract.valid",),
          (("subject_absent", "release_profile.compensate.add"),
           ("rolled_back_unreachable", "release_profile.compensate.add")),
          "check_release_profile_rolled_back_reachable"),
    Check("repository.release_profile.restore_anchor", "repository",
          "release_profile", "optional", ("repository.contract.valid",),
          (("subject_absent", "release_profile.materialize.add"),
           ("restore_anchor_destroyed", "release_profile.materialize.add")),
          "check_release_profile_restore_anchor"),
    Check("repository.release_profile.observation_deadline", "repository",
          "release_profile", "optional", ("repository.contract.valid",),
          (("subject_absent", "release_profile.deadline.require"),
           ("observation_deadline_optional", "release_profile.deadline.require")),
          "check_release_profile_observation_deadline"),
)
REGISTRY_BY_ID = {check.id: check for check in REGISTRY}


# --------------------------------------------------------------------------
# Purpose selection
# --------------------------------------------------------------------------


WORKFLOW_ENTRY_LADDER = (
    "repository.contract.resolvable", "repository.contract.present",
    "compatibility.contract.schema_supported", "repository.contract.valid",
    "repository.projection.fresh", "host.capability.required",
)
PURPOSE_DOMAINS = {
    "adoption": ("repository", "compatibility"),
    "ci":       ("repository", "compatibility", "verification"),
    "fleet":    ("repository", "compatibility"),
    "doctor":   DOMAINS,
}


def select(purpose: str, required: tuple[str, ...] = ()) -> tuple[Check, ...]:
    """Contract: the checks `purpose` runs, in REGISTRY (dependency) order.

    Every purpose but `workflow_entry` selects by domain rather than by a
    hand-maintained id list, so registering a check is enough for it to be
    picked up (D21). `local` is the entry ladder plus every host check.

    A non-empty `required` adds the capability check whatever the purpose's
    domains are (D38): `adoption`, `ci` and `fleet` carry no `host` domain, and
    without this union they would answer `passed` while a caller-declared
    required capability is unsupported or blocked.
    """
    if purpose == "workflow_entry":
        chosen = set(WORKFLOW_ENTRY_LADDER)
    elif purpose == "local":
        chosen = set(WORKFLOW_ENTRY_LADDER) | {
            check.id for check in REGISTRY if check.domain == "host"}
    elif purpose in PURPOSE_DOMAINS:
        chosen = {check.id for check in REGISTRY
                  if check.domain in PURPOSE_DOMAINS[purpose]}
    else:
        raise ValueError(f"unknown purpose: {purpose!r}")
    if required:
        chosen.add(REQUIRED_CAPABILITY_CHECK_ID)
    return tuple(check for check in REGISTRY if check.id in chosen)
