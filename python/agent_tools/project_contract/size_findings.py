"""Every size finding of a change as one list of records, and its GitHub annotations.

`size_findings(findings, breaches)` is the one function that turns the findings of a reporting
never-rise rule (`never_rise.Finding`, a verdict's `findings`) and the size-cap breaches of the
shipped procedures (`size_caps.Breach`) into `SizeFinding` records: the rule, or `engine`, the
path and line (an engine breach has neither), the base measure (a never-rise finding's) and the
branch measure or the cap, and the text a reviewer reads. A never-rise finding's text is
`Finding.text()`, an engine breach's `<thing> <size> of <cap> <unit>`.

`annotation` writes one record as a GitHub workflow command,
`::warning file=<path>,line=<line>,title=<rule> size finding::<text>`, a property escaping `%`,
CR, LF, `:` and `,` and a message escaping `%`, CR and LF, as GitHub's runner reads them; an
engine breach has no `file` or `line`. The count is not bounded here: GitHub shows the first ten
of a step, and the job log holds them all.

`worktree_size_findings(root, contract, timeout)` is the same list read over a worktree for
`landing prepare`: the reporting never-rise enforcers (`never_rise_enforcers` less the gating
ones) judged against the merge base with the contract's integration branch, then the size-cap
breaches of the shipped procedures. It raises `Unavailable` with the reason when the history,
an enforcer or the procedure check cannot be read.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol

from agent_tools.delivery import never_rise

ENGINE = "engine"


class SizeFinding(NamedTuple):
    rule: str
    path: str | None
    line: int | None
    base: int | None
    value: int
    text: str


class CapBreach(Protocol):
    """A `size_caps.Breach`: a thing over a cap, read by its fields only."""
    thing: str
    size: int
    cap: int
    unit: str


def breach_text(breach: CapBreach) -> str:
    return f"{breach.thing} {breach.size} of {breach.cap} {breach.unit}"


def size_findings(findings: Sequence[never_rise.Finding],
                  breaches: Sequence[CapBreach]) -> tuple[SizeFinding, ...]:
    """The never-rise findings, then the engine breaches, each as one record."""
    found = [SizeFinding(f.rule, f.path, f.line, f.base, f.branch, f.text()) for f in findings]
    found += [SizeFinding(ENGINE, None, None, None, b.cap, breach_text(b)) for b in breaches]
    return tuple(found)


def _escape(text: str, property_value: bool) -> str:
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if property_value else text


def annotation(finding: SizeFinding) -> str:
    """The `::warning` workflow command of one finding."""
    properties = []
    if finding.path is not None:
        properties.append(f"file={_escape(finding.path, True)}")
        properties.append(f"line={finding.line}")
    properties.append(f"title={_escape(f'{finding.rule} size finding', True)}")
    return f"::warning {','.join(properties)}::{_escape(finding.text, False)}"


class Unavailable(Exception):
    """The findings of a worktree could not be read; the reason is the message."""


def worktree_size_findings(root: Path, contract: Mapping, timeout: float) -> tuple[SizeFinding, ...]:
    """Every size finding of the worktree at `root` against its merge base; see the module docstring."""
    from agent_tools.delivery import engine_commands, procedure_check
    from agent_tools.project_contract import conformance_checks as checks
    branch = contract["bindings"]["vcs"]["integration_branch"]
    pair = never_rise.revisions(root, branch, timeout)
    if pair is None:
        raise Unavailable(f"no readable merge base with {branch}")
    reporting = tuple(e for e in checks.never_rise_enforcers(contract, pair)
                      if e.reports or e.reports_kinds)
    try:
        verdict = never_rise.judge(root, branch, reporting, timeout)
    except never_rise.EnforcerFailed as error:
        raise Unavailable(f"{error.enforcer} could not judge: {error.reason}") from None
    if verdict is None:
        raise Unavailable(f"the history of {branch} is unavailable")
    try:
        table = engine_commands.CommandTable(
            engine_commands.PLATFORM_MODULES, contract["bindings"]["commands"], str(root))
        _, breaches = procedure_check.verdict(checks.SHIPPED_PROCEDURES, table.project_ids())
    except (procedure_check.DeclarationError, ValueError, OSError) as error:
        raise Unavailable(f"the procedure check is unusable: {error}") from None
    return size_findings(verdict.findings, breaches)
