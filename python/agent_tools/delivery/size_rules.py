"""The registry of every fixed size, length or count rule of the conformance run and the engine check.

Each `SizeRule` names its bar rule, its constant (`module.NAME`), its measure, where it is enforced
(`check` id and `enforcer`: a never-rise rule id or a function), its treatment and its reason.
A treatment is `report` (a rise is a finding with the file, the count and its trend, and fails no
change), `contract` (the rule fails, for the reason written beside it) or `transitional` (the
engine check's caps, which report once the engine check does; only `ENGINE_MODULES` may hold one).

`tests/test_size_rules.py` reads this registry and fails when a cap constant of a lint module the
conformance check runs, a cap constant of the engine-check modules or a reporting never-rise
enforcer has no entry here, so no cap changes unlisted.
"""

from collections.abc import Sequence
from typing import NamedTuple

TREATMENTS = ("report", "contract", "transitional")
ENGINE_MODULES = ("size_caps", "procedure_check")
NEVER_RISE = "verification.violations.never_rise"
ENGINE_CHECK = "verification.procedures.engine_check"
SKILL_LINT = "skill-lint"

ONE_READ = "A file a model reads in one piece: past the cap it stops fitting one read."
REVIEWED_COMMENT = "A comment is judged by a reviewer, who reads the finding and its trend."
ROUTED = "A routed set is read by a model for one path, so its size is a measure to read."


class SizeRule(NamedTuple):
    rule: str | None
    constant: str | None
    measure: str
    check: str
    enforcer: str
    treatment: str
    reason: str


def _report(rule, constant, measure, reason, enforcer=None, check=NEVER_RISE):
    return SizeRule(rule, constant, measure, check, enforcer or rule, "report", reason)


def _engine(constant, measure, reason):
    return SizeRule(None, constant, measure, ENGINE_CHECK, "size_caps.breaches", "transitional", reason)


RULES: tuple[SizeRule, ...] = (
    _report("B17", "size_lint.BUDGET", "lines of a source or test file", ONE_READ),
    _report("B17", "size_lint.CONSOLE_PAGES", "gzip bytes of a console page",
            "The console page is one file served whole, so its compressed bytes report beside its lines."),
    _report("B18", None, "issue or pull request references in comments", REVIEWED_COMMENT),
    _report("B19", "comment_lint.MAX_BLOCK_LINES", "lines of a comment block", REVIEWED_COMMENT),
    _report("B19", "comment_lint.MAX_LINE_CHARS", "characters of a comment line", REVIEWED_COMMENT),
    _report("B21", "record_lint.RECORD_BYTES_CAP", "bytes of a decision record",
            "A decision record is read in one piece, so its growth reports."),
    _report("B21", "record_lint.MAX_SLUG_BYTES", "bytes of a record header's slug",
            "It bounds which header a moved record may carry; it adds no violation and fails nothing."),
    SizeRule("B25", "instruction_surface_lint.BUDGETS", "bytes of an instruction surface", NEVER_RISE,
             "B25", "contract",
             "The always-loaded instruction budget: every session pays these bytes in tokens before any "
             "work, so growth past a budget fails."),
    _report("B25", "skill_lint.BODY_MAX_LINES", "reflowed lines of a SKILL.md body", ONE_READ),
    _report("B25", "skill_lint.REFERENCE_MAX_LINES", "reflowed lines of a skill reference file", ONE_READ),
    SizeRule(None, "skill_lint.DESCRIPTION_MAX_CHARS", "characters of a skill description", SKILL_LINT,
             "skill_lint L1", "contract",
             "The Agent Skills specification, outside this repository, limits a description to 1024 characters."),
    _report("B26", "standards_lint.ROUTED_SET_BUDGET", "bytes of one path's routed set", ROUTED),
    _report("B26", "standards_lint.SHARD_MAX_BYTES", "bytes of a standards shard", ROUTED),
    _report("B26", "standards_lint.HEADING_MAX_CHARS",
            "characters of a standards heading (a planning rule title over it still fails the lint)",
            ROUTED),
    _report("B26", "standards_lint.INDEX_MAX_LINES", "lines of the standards index", ROUTED),
    _report("B26", "standards_lint.HINT_MAX_LINES", "lines of a hint file", ROUTED),
    _report("B26", "context_map_lint.MAP_BUDGET", "lines of the context map", ROUTED),
    _report("B26", "context_map_lint.AREA_BUDGET_DEFAULT",
            "lines of an area file with no `budget:` front-matter", ROUTED),
    _engine("size_caps.CORE_LINES", "lines of the engine core",
            "Not yet classified: slice 5 makes the engine check's caps report or states their contract."),
    _engine("size_caps.PACKAGE_LINES", "lines of the engine package",
            "The engine check reports its caps once it is changed to; until then it fails."),
    _engine("size_caps.PROCEDURE_STEPS", "steps of a shipped procedure",
            "The engine check reports its caps once it is changed to; until then it fails."),
    _engine("size_caps.GRADER_COUNT", "graders of the engine",
            "Not yet classified: slice 5 makes the engine check's caps report or states their contract."),
    _engine("size_caps.GRADER_LINES", "source lines of a grader",
            "Not yet classified: slice 5 makes the engine check's caps report or states their contract."),
    _engine("size_caps.PROMPT_BYTES", "bytes of a procedure prompt file",
            "Not yet classified: slice 5 makes the engine check's caps report or states their contract."),
)


def problems(rules: Sequence[SizeRule]) -> list[str]:
    """What is wrong with the entries: an unknown treatment, a blank reason, a transitional entry
    outside `ENGINE_MODULES`, a malformed or repeated constant."""
    found: list[str] = []
    seen: set[str] = set()
    for rule in rules:
        label = rule.constant or f"{rule.rule} {rule.measure}"
        if rule.treatment not in TREATMENTS:
            found.append(f"{label}: treatment {rule.treatment!r} is none of {TREATMENTS}")
        if not rule.reason.strip():
            found.append(f"{label}: no reason")
        if rule.constant is not None:
            module, _, name = rule.constant.partition(".")
            if not module or not name.isupper() or "." in name:
                found.append(f"{label}: constant is not module.NAME")
            if rule.constant in seen:
                found.append(f"{label}: listed twice")
            seen.add(rule.constant)
            if rule.treatment == "transitional" and module not in ENGINE_MODULES:
                found.append(f"{label}: transitional outside the engine-check modules")
        elif rule.treatment == "transitional":
            found.append(f"{label}: transitional outside the engine-check modules")
    return found
